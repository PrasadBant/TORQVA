"""Start the real application (backend/main.py) for reliability work on throw-away storage, and REFUSE any write to the owner's data.

    python scripts/testing/reliability/isolated_backend.py --port 8042 --state <empty dir> [--repo <checkout>]

Two independent protections:
  1. every store is redirected into --state (the data root, recordings, simulation model cache, secrets, firmware library, device files);
  2. an audit hook refuses every file write, rename, delete and SQLite connection below the real backend/data, backend/sessions, backend/torqva/data
     and ./sessions, and logs it to <state>/violations.log. A run with a non-empty violations.log has failed.
The serial auto-connect is off (TORQVA_AUTOCONNECT=0) and serial.Serial.open is replaced by a refusal, so no port can be opened.

A sampler thread appends the process's own view (threads, queues, clients, jobs, clock) to <state>/internals.jsonl every --sample-s seconds.
--repo runs another checkout (for example a worktree of an older commit) with this same launcher, which is how before/after numbers are produced.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
TOKEN = "reliability-run-token"                                      # valid only for the throw-away backend started here (127.0.0.1)
FORBIDDEN_PORTS = {8000, 5173, 8012, 5181}


def isolated_env(state: Path, copilot: str = "0") -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("TORQVA_") and k != "PYTEST_CURRENT_TEST"}
    p = lambda n: str(state / n)                                     # noqa: E731
    env.update({
        "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1",
        "TORQVA_TOKENS": json.dumps([{"sha256": hashlib.sha256(TOKEN.encode()).hexdigest(), "user": "reliability", "role": "admin"}]),
        "TORQVA_AUTOCONNECT": "0", "TORQVA_COPILOT": copilot,
        "TORQVA_DATA_DIR": p("data"), "TORQVA_SESSIONS_DIR": p("sessions"), "TORQVA_SIM_MODEL_CACHE": p("sim_model_cache"), "TORQVA_SIM_DATASETS_DIR": p("datasets"),
        "TORQVA_SECRETS_DIR": p("secrets"), "TORQVA_FIRMWARE_DIR": p("firmware"), "TORQVA_DEVICE_KEYS_FILE": p("device_keys.json"),
        "TORQVA_DEVICE_CONFIG_FILE": p("device_config.json"), "TORQVA_PROVISIONING_HISTORY": p("wifi_history.json"), "TORQVA_HARDWARE_FILE": p("hardware_state.json"),
        "TORQVA_CALIBRATION_FILE": p("calibration.json"), "TORQVA_NETWORKS_FILE": p("networks.json"), "TORQVA_LINK_LOG": p("link_log"), "TORQVA_LAN_ADAPTER_FILE": p("lan.json"),
    })
    return env


def install_guard(state: Path, repos) -> None:
    protected = []
    for r in repos:
        protected += [os.path.normcase(str(Path(r).resolve() / d)) for d in ("backend/data", "backend/sessions", "backend/torqva/data", "sessions")]
    log = str(state / "violations.log")
    busy = threading.local()

    def inside(p) -> bool:
        if not isinstance(p, (str, bytes, os.PathLike)):
            return False
        a = os.path.normcase(os.path.abspath(os.fsdecode(p)))
        return any(a == d or a.startswith(d + os.sep) for d in protected)

    def hook(event, args):
        if getattr(busy, "on", False):
            return
        if event == "open":
            mode, flags = args[1], args[2] if len(args) > 2 else 0
            write = any(c in mode for c in "wax+") if isinstance(mode, str) else bool((flags or 0) & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC))
            targets = [args[0]] if write else []
        elif event in ("os.mkdir", "os.remove", "os.rmdir", "os.truncate", "sqlite3.connect", "shutil.rmtree"):
            targets = [args[0]]
        elif event == "os.rename":
            targets = [args[0], args[1]]
        else:
            return
        busy.on = True
        try:
            for t in targets:
                if inside(t):
                    with open(log, "a", encoding="utf-8") as fh:
                        fh.write(f"{time.time():.3f} {event} {os.fsdecode(t)}\n")
                    raise PermissionError(f"isolated backend: write to real data refused ({event}): {t}")
        finally:
            busy.on = False

    sys.addaudithook(hook)
    import serial

    def refuse(self, *a, **k):
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(f"{time.time():.3f} serial.open {getattr(self, 'port', None)}\n")
        raise serial.SerialException("isolated backend: opening a serial port is refused")
    serial.Serial.open = refuse


def sampler(svc, recorder, path: Path, every: float) -> None:
    def g(f):
        try:
            return f()
        except Exception as e:                                       # noqa: BLE001 - a sample must never disturb the run
            return f"!{type(e).__name__}"
    while True:
        names: dict = {}
        for t in threading.enumerate():
            k = t.name.rstrip("0123456789").rstrip("-_ ")
            names[k] = names.get(k, 0) + 1
        row = {"at": time.time(), "threads": threading.active_count(), "thread_names": names, "ws_clients": g(lambda: svc.bridge.hub.client_count),
               "rec_queue": g(lambda: recorder._write_q.qsize() if recorder._write_q is not None else 0), "rec_active": g(recorder.is_active),
               "jobs": g(lambda: len(svc.jobs.list())), "clock": g(lambda: {k: svc.clock_status().get(k) for k in ("state", "t", "achieved_rate", "lagging", "error")})}
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")
        time.sleep(every)


def publisher(svc, hz: float) -> None:
    """Synthetic telemetry events, published straight to the event hub of THIS isolated process: without a device the hub is silent and a WebSocket load test
    would measure idle sockets. Nothing reaches the device model, a recording or a store."""
    values = {f"channel_{i}": {"value": i * 1.25, "valid": True, "unit": "x"} for i in range(24)}
    k, t0 = 0, time.time()
    while True:
        k += 1
        svc.bridge.hub.publish("telemetry", {"sent_at": time.time(), "seq": k, "synthetic": True, "values": values})
        if k % 5 == 0:
            svc.bridge.hub.publish("log", {"sent_at": time.time(), "synthetic": True, "message": "reliability load"})
        time.sleep(max(0.0, t0 + k / hz - time.time()))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--state", required=True)
    ap.add_argument("--repo", default=str(ROOT))
    ap.add_argument("--sample-s", type=float, default=5.0)
    ap.add_argument("--copilot", default="0")
    ap.add_argument("--publish-hz", type=float, default=float(os.environ.get("RELIABILITY_PUBLISH_HZ", "0")))
    a = ap.parse_args()
    if a.port in FORBIDDEN_PORTS:
        print(f"refusing port {a.port}: reserved for the owner's stacks")
        return 2
    state, repo = Path(a.state).resolve(), Path(a.repo).resolve()
    for d in ("data", "sessions", "datasets"):
        (state / d).mkdir(parents=True, exist_ok=True)
    env = isolated_env(state, a.copilot)
    os.environ.clear()
    os.environ.update(env)
    install_guard(state, {ROOT, repo})
    sys.dont_write_bytecode = True
    os.chdir(repo / "backend")
    sys.path.insert(0, str(repo / "backend"))
    import uvicorn

    import main as app_module
    from torqva.telemetry.recording import recorder
    threading.Thread(target=sampler, args=(app_module._torqva_service, recorder, state / "internals.jsonl", a.sample_s), daemon=True, name="reliability-sampler").start()
    if a.publish_hz > 0:
        threading.Thread(target=publisher, args=(app_module._torqva_service, a.publish_hz), daemon=True, name="reliability-publisher").start()
    uvicorn.run(app_module.app, host="127.0.0.1", port=a.port, log_level="warning")
    return 0


if __name__ == "__main__":
    sys.exit(main())
