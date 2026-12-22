"""The real composition root (backend/main.py) keeps every store in the application's own folders: nothing is built before the data directory is registered (Phase 2 approval)."""
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_importing_the_application_puts_every_store_in_its_data_directory_and_none_in_a_throw_away_one(tmp_path):
    r = subprocess.run([sys.executable, str(ROOT / "backend" / "tests" / "p2d_composition_probe.py"), str(ROOT), str(tmp_path)], capture_output=True, text=True, timeout=300,
                       env={**os.environ, "PYTHONUTF8": "1", "PYTHONPATH": ""}, cwd=str(tmp_path))
    assert r.returncode == 0, r.stderr[-2000:]
    out = json.loads(r.stdout.strip().splitlines()[-1])
    assert out["violations"] == [] and out["scratch_used"] is None, out
    data = Path(out["backend"]) / "data"
    want = {"firmware": data / "firmware", "capture": data / "edge_ai" / "capture", "device_config": data / "device_config.json", "learning": data / "continuous_intelligence.json",
            "recovery": data / "recovery_verifications.json", "prediction": data / "prediction_history.json", "copilot_selection": data / "copilot_selection.json",
            "recordings": Path(out["backend"]) / "sessions", "recording_index": Path(out["backend"]) / "torqva" / "data" / "recording_index.json",
            "recording_annotations": Path(out["backend"]) / "torqva" / "data" / "recording_annotations.json"}
    got = {k: Path(v).resolve() for k, v in out["paths"].items()}
    assert {k: got[k] for k in want} == {k: v.resolve() for k, v in want.items()}
    assert got["datasets"].is_relative_to(data.resolve())
