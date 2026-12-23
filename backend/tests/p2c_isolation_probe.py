"""Subprocess probe for test_torqva_p2c_isolation.py (not a test itself).

Runs WITHOUT PYTEST_CURRENT_TEST, exactly the condition under which scratch scripts, benchmark helpers and subprocesses used to read and rewrite the operator's
real backend/data. It builds every engine the bad way (no store path, no environment redirect), drives them, forces every flush, and reports:
  * every write-mode open / rename / mkdir / remove under <root>/backend/data (the audit hook records it and then refuses it),
  * the store path each engine resolved.
Usage: python p2c_isolation_probe.py <repo root> <scratch dir> [relocated]
"""
import json
import os
import sys
from pathlib import Path

ROOT = Path(sys.argv[1]).resolve()
SCRATCH = Path(sys.argv[2]).resolve()
RELOCATED = len(sys.argv) > 3 and sys.argv[3] == "relocated"
REAL_DIRS = [(ROOT / d).resolve() for d in ("backend/data", "backend/torqva/data", "backend/sessions", "sessions")]     # stores, recording index and annotations, recordings

os.environ.pop("PYTEST_CURRENT_TEST", None)
os.environ.pop("PYTEST_VERSION", None)
for k in list(os.environ):
    if k.startswith("TORQVA_") and k.endswith(("_FILE", "_DIR", "_CACHE")):
        os.environ.pop(k)
os.environ["TORQVA_AUTOCONNECT"] = "0"
os.environ["TORQVA_COPILOT"] = "0"
os.environ["TORQVA_DEVICE_KEYS_FILE"] = str(SCRATCH / "keys.json")                  # secrets and device records are not what this probe is about
os.environ["TORQVA_PROVISIONING_HISTORY"] = str(SCRATCH / "wifi.json")
os.environ["TORQVA_SECRETS_DIR"] = str(SCRATCH / "secrets")
if RELOCATED:
    (SCRATCH / "data").mkdir(parents=True, exist_ok=True)
    os.environ["TORQVA_DATA_DIR"] = str(SCRATCH / "data")
sys.path.insert(0, str(ROOT / "backend"))

violations = []
_real = [os.path.normcase(str(d)) for d in REAL_DIRS]


def _under(p):
    q = os.path.normcase(os.path.abspath(p))
    return any(q == r or q.startswith(r + os.sep) for r in _real)


def hook(event, args):
    try:
        if event == "open" and isinstance(args[0], (str, bytes, os.PathLike)) and any(c in str(args[1] or "") for c in "wax+") and _under(args[0]):
            violations.append(["open:" + str(args[1]), str(args[0])])
            raise PermissionError("probe: write to the real backend/data refused")
        if event in ("os.rename", "os.replace") and (_under(args[1]) or _under(args[0])):
            violations.append([event, str(args[1])])
            raise PermissionError("probe: rename in the real backend/data refused")
        if event in ("os.mkdir", "os.remove", "os.rmdir") and isinstance(args[0], (str, bytes, os.PathLike)) and _under(args[0]):
            violations.append([event, str(args[0])])
            raise PermissionError("probe: change of the real backend/data refused")
    except (TypeError, ValueError):
        pass


sys.addaudithook(hook)
errors, paths = [], {}


def step(name, fn):
    try:
        fn()
    except PermissionError:
        pass                                                                       # recorded as a violation above
    except Exception as e:                                                         # noqa: BLE001 - a broken step must not hide the others
        errors.append(f"{name}: {type(e).__name__}: {e}")


def flush_all(diag, tag):
    for nm in ("recovery", "investigation", "recommendation", "prediction", "continuous", "benchmark"):
        eng = getattr(diag, nm, None)
        paths[f"{tag}.{nm}"] = str(eng.store_path) if getattr(eng, "store_path", None) else None
        fl = getattr(eng, "_flush", None)
        if fl:
            try:
                fl(force=True) if nm == "prediction" else fl()
            except PermissionError:
                pass
            except TypeError:
                fl()
            except Exception as e:                                                 # noqa: BLE001
                errors.append(f"flush {nm}: {type(e).__name__}: {e}")


def unprotected_bench_rig():
    """The exact way the 21 Dec contamination happened: the bench rig's fake bridge and T0 clock, engines built with no path and no environment redirect."""
    from torqva.intelligence.bench_harness import Clock, Rig, Svc
    from torqva.intelligence.diagnostics import DiagnosticsService
    from torqva.intelligence.incidents import IncidentRegistry
    tmp = SCRATCH / "unprotected"
    tmp.mkdir(parents=True, exist_ok=True)
    r = Rig.__new__(Rig)
    r.tmp, r.clock = tmp, Clock()
    r.svc = Svc(r.clock, tmp)
    r.diag = DiagnosticsService(r.svc, IncidentRegistry(None, wall=r.clock), wall=r.clock, sessions_dir=tmp / "sessions")
    r.push(steps=50, rpm=1500.0, cur=2.8)
    flush_all(r.diag, 'unprotected_rig')


def isolated_bench_rig():
    from torqva.intelligence.bench_harness import Rig
    r = Rig(SCRATCH / "rig")
    r.push(steps=50)
    flush_all(r.diag, 'isolated_rig')


def service():
    from torqva.service import SimulationService
    svc = SimulationService(store=str(SCRATCH / "svc.db"))
    svc.diagnostics.observe("PHYSICAL")
    flush_all(svc.diagnostics, 'service')


def continuous_with_no_path():
    from torqva.intelligence.bench_harness import Clock, Rig
    from torqva.intelligence import learning_hub as LH
    r = Rig(SCRATCH / "rig2")
    e = LH.ContinuousIntelligenceEngine(r.diag)                                  # no store_path: the class of bug behind the 11 Dec contamination
    paths["continuous_default"] = str(e.store_path) if e.store_path else None
    e._flush()


def file_stores():
    """Stores that must be real files: model ledger, captures, firmware library, commissioning record, recordings, dataset generation, Copilot model selection. Built with no path and written."""
    from torqva.device.firmware.firmware import FirmwareManager
    from torqva.edge_ai.capture import CaptureStore
    from torqva.edge_ai.lifecycle import ModelLedger
    from torqva.intelligence.copilot import Copilot
    from torqva.safety.device_config import OperatingConfigManager
    from torqva.service import SimulationService
    from torqva.telemetry.recording import SessionRecorder
    os.chdir(ROOT / "backend")                                                     # where the real ./sessions is: the worst case for a relative default
    try:
        led = ModelLedger()
        led.append("candidate", "probe-1", "probe")
        paths["files.ledger"] = str(led.path)
        paths["files.capture"] = str(CaptureStore().root)
        paths["files.firmware"] = str(FirmwareManager(None).store.root)
        cfg = OperatingConfigManager(auto_init=True)
        paths["files.device_config"] = str(cfg._path)
        rec = SessionRecorder()
        rec.start_session("SIMULATION")
        rec.stop_session()
        paths["files.recordings"] = str(Path(rec.base_dir).resolve())
        ws = rec.workspace()
        ws._save_index({"version": 1, "entries": {}})
        paths["files.recording_index"], paths["files.recording_annotations"] = str(ws._index_path()), str(ws._annotations_path())
        paths["files.datasets"] = str(SimulationService(store=":memory:").sim_datasets_dir)
        sel = Copilot(None, ROOT).manager.state_path
        paths["copilot_selection"] = str(sel) if sel else None
    finally:
        os.chdir(SCRATCH)


step("file_stores", file_stores)
step("unprotected_bench_rig", unprotected_bench_rig)
step("isolated_bench_rig", isolated_bench_rig)
step("service", service)
step("continuous_with_no_path", continuous_with_no_path)
print(json.dumps({"violations": violations, "errors": errors, "paths": paths, "relocated": RELOCATED}))
