"""Isolated, software-only backend for the Code Editor browser reviews (``frontend/e2e/codeeditor-*.e2e.mjs``).

Every state file lives in a throw-away temp directory (never ``backend/data``, never the owner's stack), the firmware library / studio workspace / build workspace are
under ``TORQVA_FIRMWARE_DIR=<temp>/firmware``, and a throw-away ECDSA P-256 key pair is generated into the temp directory (``TORQVA_OTA_SIGNING_KEY`` and the matching
``TORQVA_OTA_PUBLIC_KEY``): the owner's release key is never read. It listens on 127.0.0.1 only and opens no serial port or network device.

    python scripts/development/code_editor_review_env.py                      # port 8013 (or --port N / TORQVA_REVIEW_PORT)
    python scripts/development/code_editor_review_env.py --simulated-board    # adds a SIMULATED connected board (test only), see below
    (in frontend/)  TORQVA_VITE_PROXY_TARGET=http://127.0.0.1:8013 node node_modules/vite/bin/vite.js --port 5182 --host 127.0.0.1

``--simulated-board`` is TEST-ONLY and never imported by production code. It replaces the backend's ``DeviceBridge`` (the USB serial bridge, which never connects by
itself) by a subclass that REPORTS a connected, authenticated, idle board and, when the Firmware Manager asks it to install an image over OTA, REPLAYS the confirmed
restart sequence the real firmware produces (AUTHORIZED ... DOWNLOADING ... VERIFYING, READY, REBOOTING, the new image's identity frame, CONFIRMED). The board never
downloads anything (there is no board): the image transfer, the restart and the confirmation are SIMULATED, so a green browser run in this mode proves the UI -> save ->
build -> sign -> release -> deploy-request wiring, NOT that a real board accepts the image. The backend harness (backend/tests/test_torqva_firmware_flash.py) remains the
evidence for transfer, restart and confirmation logic; nothing here replaces a bench run. Every log line of this mode starts with ``SIMULATED``.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import logging
import os
import shutil
import signal
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"

TOKEN = os.environ.get("TORQVA_DEV_TOKEN", "torqva-local-dev-token")
VIEWER_TOKEN = os.environ.get("TORQVA_REVIEW_VIEWER_TOKEN", "torqva-review-viewer-token")


def _sha(t: str) -> str:
    return hashlib.sha256(t.encode()).hexdigest()


def make_keys(root: Path) -> dict:
    """A throw-away ECDSA P-256 key pair for this run only (the owner's key is never read or copied)."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    keys = root / "keys"
    keys.mkdir(parents=True, exist_ok=True)
    if (keys / "test_release_signing.pem").exists() and (keys / "test_release_public.pem").exists():     # a restart on the same state directory keeps its key
        return {"sign": str(keys / "test_release_signing.pem"), "pub": str(keys / "test_release_public.pem")}
    key = ec.generate_private_key(ec.SECP256R1())
    (keys / "test_release_signing.pem").write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    (keys / "test_release_public.pem").write_bytes(key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
    return {"sign": str(keys / "test_release_signing.pem"), "pub": str(keys / "test_release_public.pem")}


def build_env(root: Path, port: int, origins: str) -> dict:
    sessions = root / "sessions"
    sessions.mkdir(exist_ok=True)
    k = make_keys(root)
    env = dict(os.environ)
    for stale in ("PYTEST_CURRENT_TEST", "TORQVA_OTA_SIGNING_PASSPHRASE", "TORQVA_OTA_SIGNING_PASSPHRASE_FILE"):
        env.pop(stale, None)
    env.update({
        "TORQVA_TOKENS": json.dumps([{"sha256": _sha(TOKEN), "user": "reviewer", "role": "admin"}, {"sha256": _sha(VIEWER_TOKEN), "user": "viewer", "role": "viewer"}]),
        "TORQVA_ALLOW_PUBLIC_DEV_TOKEN": "1",                         # 127.0.0.1 only: the one case where the published development token is honoured
        "TORQVA_AUTOCONNECT": "0", "TORQVA_COPILOT": "0",
        "TORQVA_SESSIONS_DIR": str(sessions),
        "TORQVA_CONTINUOUS_FILE": str(root / "continuous.json"), "TORQVA_BENCHMARK_FILE": str(root / "benchmark.json"),
        "TORQVA_INCIDENTS_FILE": str(root / "incidents.json"), "TORQVA_REFERENCES_FILE": str(root / "references.json"),
        "TORQVA_RECOVERY_FILE": str(root / "recovery.json"), "TORQVA_PREDICTIONS_FILE": str(root / "predictions.json"),
        "TORQVA_INTERVENTIONS_FILE": str(root / "interventions.json"), "TORQVA_INVESTIGATIONS_FILE": str(root / "investigations.json"),
        "TORQVA_DEVICE_KEYS_FILE": str(root / "device_keys.json"),
        "TORQVA_DEVICE_CONFIG_FILE": str(root / "device_config.json"), "TORQVA_PROVISIONING_HISTORY": str(root / "wifi_history.json"),
        "TORQVA_HARDWARE_FILE": str(root / "hardware_state.json"), "TORQVA_CALIBRATION_FILE": str(root / "hardware_calibration.json"), "TORQVA_NETWORKS_FILE": str(root / "saved_networks.json"),
        "TORQVA_LINK_LOG": str(root / "link_log"), "TORQVA_SECRETS_DIR": str(root / "secrets"),
        "TORQVA_FIRMWARE_DIR": str(root / "firmware"),
        "TORQVA_OTA_SIGNING_KEY": k["sign"], "TORQVA_OTA_PUBLIC_KEY": k["pub"], "TORQVA_OTA_PUBLIC_BASE_URL": "https://ota.bench.lan",
        "TORQVA_CORS_ORIGINS": origins,
        "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1",
    })
    return env


# ------------------------------------------------------------------------------------------------ the SIMULATED board (test only)
def install_simulated_board(edge_model: bool, step_s: float) -> None:
    """Replace ``torqva.service.DeviceBridge`` by a bridge that reports a SIMULATED connected board. Must run before ``main`` is imported."""
    import torqva.service as service_mod
    from torqva.device.serial_bridge import DeviceBridge
    log = logging.getLogger("torqva.simulated_board")

    class SimulatedBridge(DeviceBridge):
        """SIMULATED board. Nothing here talks to hardware; see the module docstring for what is and is not evidenced by running against it."""
        sim_fm = None

        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            self._sim_connected = True
            self._sim_fw, self._sim_src, self._sim_cfgx = "3.0.1", "0000000000aa", 1
            self.sim_commands = []

        @property
        def connected(self) -> bool:
            return self._sim_connected

        def disconnect(self, reason: str = "") -> None:
            log.info("SIMULATED board: disconnect(%s) ignored (there is no port)", reason)

        @property
        def ota_info(self):                                              # the real bridge keeps the latest "ota_info" frame here; the simulated board always reports itself ready
            now = self.sim_fm.clock() if self.sim_fm is not None else time.monotonic()
            return {"cap": 1, "why": "", "run": "ota_0", "psz": 3342336, "pend": 0, "last": "", "lver": "", "blk": "", "busy": 0, "prof": "", "_at": now}

        @ota_info.setter
        def ota_info(self, value):
            pass

        def snapshot(self):
            s = super().snapshot()
            s.update({
                "connection": "CONNECTED", "handshake": True, "device_id": "SIM-RIG", "firmware": self._sim_fw, "transport": {"kind": "usb", "port": "SIMULATED"},
                "session": {"active": True}, "safety_state": "OK", "drive": "IDLE", "telemetry_fresh": True,
                "values": {"rpm": {"value": 0.0, "valid": True}, "voltage": {"value": 24.0, "valid": True}},
                "device_build": {"src": self._sim_src, "ts_unix": self._sim_cfgx},
                "edge_model": {"model_loaded": True} if edge_model else None, "simulated_board": True,
            })
            return s

        def request_ota(self, rel, ver, tok, rollback=False):
            self.sim_commands.append(("ota", rel, ver, rollback))
            log.info("SIMULATED board: OTA requested for release %s version %s (no download will happen; the restart sequence is replayed)", rel, ver)
            threading.Thread(target=self._replay, args=(rel, ver), name="simulated-board-ota", daemon=True).start()
            return True, ""

        def request_ota_rollback_slot(self, user, role):
            return False, "SIMULATED board: slot rollback is not simulated"

        def _replay(self, rel, ver):
            fm = self.sim_fm
            rec = fm.release(rel)
            size = rec["size"]

            def frame(st, b=0):
                fm.on_device_frame({"t": "ota", "st": st, "rel": rel, "ver": ver, "b": b, "n": size, "why": ""})
                time.sleep(step_s)
            for st in ("AUTHORIZED", "PREPARING", "WIFI", "MANIFEST"):
                frame(st)
            for b in (0, size // 2, size):
                frame("DOWNLOADING", b)
            for st in ("VERIFYING", "READY", "REBOOTING"):
                frame(st, size)
            self._sim_src, self._sim_cfgx = (rec.get("source_hash") or "ffffffffffff"), self._sim_cfgx + 1       # the new image's first identity frame, after the restart
            self._sim_fw = ver
            time.sleep(step_s)
            fm.on_device_frame({"t": "ota", "st": "CONFIRMED", "rel": "", "ver": ver, "b": 0, "n": 0, "why": ""})
            log.info("SIMULATED board: replayed a confirmed restart into version %s (NOT a real board)", ver)

    service_mod.DeviceBridge = SimulatedBridge


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--port", type=int, default=int(os.environ.get("TORQVA_REVIEW_PORT", "8013")))
    ap.add_argument("--ui-port", type=int, default=int(os.environ.get("TORQVA_REVIEW_UI_PORT", "5182")), help="the Vite port allowed by CORS (default 5182)")
    ap.add_argument("--simulated-board", action="store_true", help="TEST ONLY: report a SIMULATED connected board that replays a confirmed OTA restart")
    ap.add_argument("--no-edge-model", action="store_true", help="with --simulated-board: the board does not report the Edge AI model")
    ap.add_argument("--sim-step", type=float, default=0.4, help="seconds between replayed OTA frames")
    ap.add_argument("--keep", action="store_true", help="keep the temp directory when stopping")
    ap.add_argument("--state-dir", default="", help="reuse an existing state directory of an earlier run (a backend restart); it is never removed on exit")
    a = ap.parse_args()
    root = Path(a.state_dir) if a.state_dir else Path(tempfile.mkdtemp(prefix="torqva-codeeditor-review-"))
    root.mkdir(parents=True, exist_ok=True)
    origins = os.environ.get("TORQVA_REVIEW_ORIGINS", f"http://127.0.0.1:{a.ui_port},http://localhost:{a.ui_port}")
    env = build_env(root, a.port, origins)
    os.environ.update(env)
    banner = "SIMULATED-BOARD MODE (test only)" if a.simulated_board else "software-only (no board)"
    print(f"[code-editor-review] {banner}; port {a.port}; isolated state: {root}", flush=True)
    print(f"[code-editor-review] TORQVA_FIRMWARE_DIR={env['TORQVA_FIRMWARE_DIR']}", flush=True)
    sys.path.insert(0, str(BACKEND))
    os.chdir(BACKEND)
    if a.simulated_board:
        install_simulated_board(not a.no_edge_model, a.sim_step)
    import uvicorn
    import main as backend_main                                         # builds the service with the environment above (FirmwareManager lives in the temp dir)
    if a.simulated_board:
        bridge = backend_main._torqva_service.bridge
        bridge.sim_fm = backend_main._torqva_service.firmware
        pre = "SIMULATED "
        for h in logging.getLogger().handlers:
            h.setFormatter(logging.Formatter(pre + "%(levelname)s:%(name)s:%(message)s"))
        log_config = copy.deepcopy(uvicorn.config.LOGGING_CONFIG)
        for f in log_config["formatters"].values():
            f["fmt"] = pre + f["fmt"]
        print("[code-editor-review] SIMULATED board attached: device SIM-RIG, firmware 3.0.1, drive IDLE, session active; the OTA transfer and restart are replayed, not real", flush=True)
    else:
        log_config = uvicorn.config.LOGGING_CONFIG
    server = uvicorn.Server(uvicorn.Config(backend_main.app, host="127.0.0.1", port=a.port, log_config=log_config))

    def stop(*_):
        server.should_exit = True
    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, stop)
    try:
        server.run()
    finally:
        if not a.keep and not a.state_dir:
            shutil.rmtree(root, ignore_errors=True)
            print(f"[code-editor-review] removed {root}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
