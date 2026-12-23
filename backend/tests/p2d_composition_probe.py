"""Subprocess probe for test_torqva_p2d_composition.py: import the real backend/main.py with its real data directory replaced by a temporary one, and report where every store landed.

The order matters: a store built before main.py registers the directory would silently use a throw-away folder. Any write inside the repository is refused and reported.
Usage: python p2d_composition_probe.py <repo root> <scratch dir>
"""
import json
import os
import sys
from pathlib import Path

ROOT, SCRATCH = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
for k in list(os.environ):
    if k.startswith("TORQVA_") or k in ("PYTEST_CURRENT_TEST", "PYTEST_VERSION"):
        os.environ.pop(k)
os.environ.update(TORQVA_AUTOCONNECT="0", TORQVA_COPILOT="0", TORQVA_SECRETS_DIR=str(SCRATCH / "secrets"), TORQVA_DEVICE_KEYS_FILE=str(SCRATCH / "keys.json"))
backend = SCRATCH / "backend"
(backend / "data").mkdir(parents=True)
os.chdir(backend)                                                                  # the application runs from backend/, so ./sessions is backend/sessions
sys.path.insert(0, str(ROOT / "backend"))
sys.dont_write_bytecode = True
violations = []


def hook(event, args):
    p = args[0] if event in ("os.mkdir", "os.remove", "os.rename") else args[0] if event == "open" and any(c in str(args[1] or "") for c in "wax+") else None
    if isinstance(p, (str, os.PathLike)) and os.path.normcase(os.path.abspath(p)).startswith(os.path.normcase(str(ROOT)) + os.sep):
        violations.append([event, str(p)])
        raise PermissionError("probe: write inside the repository refused")


sys.addaudithook(hook)
from torqva import storage_paths as sp                                             # noqa: E402

sp.REAL_DATA_DIR = backend / "data"
import main                                                                       # noqa: E402

svc = main._torqva_service
from torqva.device.firmware.firmware import FirmwareManager                        # noqa: E402
from torqva.telemetry.recording import recorder                                   # noqa: E402

ws = recorder.workspace()
out = {"firmware": FirmwareManager(None).store.root, "capture": svc.edge_ai.capture_store.root, "device_config": svc.bridge.operating_config._path,
       "learning": svc.diagnostics.continuous.store_path, "recovery": svc.diagnostics.recovery.store_path, "prediction": svc.diagnostics.prediction.store_path,
       "copilot_selection": sp.default_store("copilot_selection.json"), "datasets": svc.sim_datasets_dir, "recordings": recorder.write_dir().resolve(),
       "recording_index": sp.recording_metadata_store("recording_index.json"), "recording_annotations": sp.recording_metadata_store("recording_annotations.json")}
print(json.dumps({"paths": {k: str(v) for k, v in out.items()}, "scratch_used": str(sp._scratch_root) if sp._scratch_root else None, "violations": violations, "backend": str(backend)}))
