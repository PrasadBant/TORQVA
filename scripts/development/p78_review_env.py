"""Isolated backend for the Page 7 / Page 8 browser reviews (``frontend/e2e/page7-visual-review.mjs`` and ``page8-visual-review.mjs``).

Starts a software-only backend on port 8012 whose EVERY state file and recording folder lives in a throw-away directory, so a review can never write
to the operator's real recordings, references, incidents or model registry. The recordings it creates are SYNTHETIC FIXTURES (clean simulation runs
produced by the benchmark's independent generator); they are labelled in their session.json and are never physical evidence.

    python scripts/development/p78_review_env.py            # serves until Ctrl+C; prints the fixture folder
    TORQVA_VITE_PROXY_TARGET=http://127.0.0.1:8012 npx vite --port 5180 --host 127.0.0.1     (in frontend/)
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))

TOKEN = os.environ.get("TORQVA_DEV_TOKEN", "torqva-local-dev-token")


def fixture_sessions(sessions: Path, n_ok: int = 6) -> None:
    from torqva.intelligence.benchmark import write_session
    for i in range(n_ok):                                   # steady, driven, fully measured: qualify for simulation research learning
        rnd = random.Random(500 + i)
        rows = []
        for k in range(300):
            rpm = 1625.0 + rnd.gauss(0, 8)
            cur = 0.4 + rpm / 2500.0 + rnd.gauss(0, 0.02)
            volt = 24.0 + rnd.gauss(0, 0.05)
            rows.append({"t": 1_795_000_000.0 + k * 0.25, "rpm": rpm, "current": cur, "voltage": volt, "power": cur * volt, "housing": 30 + k * 0.0015, "duty": 40.0})
        write_session(sessions, f"fixture_steady_{i:02d}_simulation", rows, mode="SIMULATION")
    rows = [{"t": 1_795_000_000.0 + k * 0.25, "rpm": 1625.0, "current": 1.0, "voltage": 24.0, "power": 24.0, "housing": 30.0, "duty": 40.0} for k in range(40)]
    write_session(sessions, "fixture_short_simulation", rows, mode="SIMULATION")                  # too short: rejected with a reason
    write_session(sessions, "fixture_physical_unverified_physical", rows, mode="PHYSICAL")        # labelled physical, no provenance: PHYSICAL_UNVERIFIED


def main() -> None:
    root = Path(tempfile.mkdtemp(prefix="torqva-p78-review-"))
    sessions = root / "sessions"
    sessions.mkdir()
    fixture_sessions(sessions)
    env = dict(os.environ)
    env.update({
        "TORQVA_TOKENS": json.dumps([{"sha256": hashlib.sha256(TOKEN.encode()).hexdigest(), "user": "reviewer", "role": "admin"}]),
        "TORQVA_ALLOW_PUBLIC_DEV_TOKEN": "1",                            # this backend listens on 127.0.0.1 only, which is the one case where the published development token is honoured
        "TORQVA_AUTOCONNECT": "0", "TORQVA_COPILOT": os.environ.get("TORQVA_COPILOT", "1"),        # the local model is used when Ollama is running (set TORQVA_COPILOT=0 to disable)
        "TORQVA_SESSIONS_DIR": str(sessions),
        "TORQVA_CONTINUOUS_FILE": str(root / "continuous.json"), "TORQVA_BENCHMARK_FILE": str(root / "benchmark.json"),
        "TORQVA_INCIDENTS_FILE": str(root / "incidents.json"), "TORQVA_REFERENCES_FILE": str(root / "references.json"),
        "TORQVA_RECOVERY_FILE": str(root / "recovery.json"), "TORQVA_PREDICTIONS_FILE": str(root / "predictions.json"),
        "TORQVA_INTERVENTIONS_FILE": str(root / "interventions.json"), "TORQVA_INVESTIGATIONS_FILE": str(root / "investigations.json"),
        "TORQVA_DEVICE_KEYS_FILE": str(root / "device_keys.json"),
        "TORQVA_DEVICE_CONFIG_FILE": str(root / "device_config.json"), "TORQVA_PROVISIONING_HISTORY": str(root / "wifi_history.json"),
        "TORQVA_HARDWARE_FILE": str(root / "hardware_state.json"), "TORQVA_CALIBRATION_FILE": str(root / "hardware_calibration.json"), "TORQVA_NETWORKS_FILE": str(root / "saved_networks.json"),
        "TORQVA_LINK_LOG": str(root / "link_log"), "TORQVA_SECRETS_DIR": str(root / "secrets"),
        "TORQVA_FIRMWARE_DIR": str(root / "firmware"),                  # the review backend never shares the owner's release library, job history or source workspace
        # Every store without its own variable resolves under the data root (torqva/storage_paths.py), and the simulation model cache lives there too:
        # point both at the throw-away folder so a review run writes nothing into the owner's backend/data (Phase 2 final corrections).
        "TORQVA_DATA_DIR": str(root / "data"), "TORQVA_SIM_MODEL_CACHE": str(root / "sim_model_cache"),
        # The review UI is served by Vite on :5181 (the owner's own dev UI is on :5173). The browser sends Origin http://127.0.0.1:5181 on the /ws handshake and
        # Vite's changeOrigin rewrites Host to :8012, so the origin check (device_routes.ws) only accepts it when it is listed. Production validation is unchanged.
        "TORQVA_CORS_ORIGINS": os.environ.get("TORQVA_REVIEW_ORIGINS", "http://127.0.0.1:5181,http://localhost:5181"),
    })
    print(f"[p78-review] isolated state: {root}", flush=True)
    subprocess.run([sys.executable, "-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", "8012"], cwd=str(BACKEND), env=env)


if __name__ == "__main__":
    main()
