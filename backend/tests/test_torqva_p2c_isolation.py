"""Task B (Phase 2 final corrections): an engine built without an explicit store path persists NOTHING; only the application composition root names the real
backend/data. Found 21 Dec 2026: six engines fell back to backend/data/*.json whenever PYTEST_CURRENT_TEST was unset, so a scratch script that built a bench rig
(fixture clock 2027-01-15, device FIXTURE-1) loaded and rewrote the physical recovery, investigation, recommendation and prediction stores, and an earlier bench
ablation activated a bench model in the physical partition of continuous_intelligence.json.

The subprocess tests run WITHOUT PYTEST_CURRENT_TEST (the condition that hid the bug) and refuse any write under the repository's backend/data."""
import ast
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROBE = ROOT / "backend" / "tests" / "p2c_isolation_probe.py"
REAL = ROOT / "backend" / "data"
REAL_DIRS = [REAL, ROOT / "backend" / "torqva" / "data", ROOT / "backend" / "sessions", ROOT / "sessions"]
ENGINE_FILES = {"recovery.py": "recovery_verifications.json", "investigation.py": "diagnostic_investigations.json", "recommendation.py": "action_recommendations.json",
                "prediction.py": "prediction_history.json", "learning_hub.py": "continuous_intelligence.json", "benchmark.py": "benchmark_runs.json"}


def _snapshot():
    """sha256 of every top-level JSON store, and (path, size, mtime) of everything else under backend/data (hashing 500 MB per test would be slow)."""
    if not REAL.exists():
        return {}
    snap = {}
    for p in sorted(REAL.rglob("*")):
        if p.is_file():
            st = p.stat()
            if p.parent == REAL and p.suffix == ".json":
                snap[str(p.relative_to(REAL))] = hashlib.sha256(p.read_bytes()).hexdigest()
            else:
                snap[str(p.relative_to(REAL))] = (st.st_size, st.st_mtime_ns)
    return snap


def _under_real(p):
    return any(Path(p).resolve().is_relative_to(d.resolve()) for d in REAL_DIRS)


def _run(tmp_path, *extra):
    r = subprocess.run([sys.executable, str(PROBE), str(ROOT), str(tmp_path), *extra], capture_output=True, text=True, timeout=300,
                       env={k: v for k, v in os.environ.items() if k not in ("PYTEST_CURRENT_TEST", "PYTEST_VERSION")} | {"PYTHONUTF8": "1", "PYTHONPATH": ""}, cwd=str(tmp_path))
    assert r.returncode == 0, r.stderr[-1500:]
    return json.loads(r.stdout.strip().splitlines()[-1])


def test_without_pytest_no_engine_rig_or_service_touches_the_real_data_directory(tmp_path):
    before = _snapshot()
    out = _run(tmp_path)
    assert out["violations"] == [], f"writes under backend/data: {out['violations'][:5]}"
    assert _snapshot() == before, "backend/data changed"
    assert not out["errors"], out["errors"]
    files = {k: v for k, v in out["paths"].items() if k.startswith("files.")}
    assert len(files) == 8 and all(files.values()) and not [k for k, v in files.items() if _under_real(v)], files
    persisted = {k: v for k, v in out["paths"].items() if v and not k.startswith(("isolated_rig.", "files."))}
    assert not persisted, f"engines built with no path persisted by default: {persisted}"
    assert out["paths"]["unprotected_rig.recovery"] is None and out["paths"]["service.recovery"] is None
    assert all(Path(v).resolve().is_relative_to(tmp_path.resolve()) for k, v in out["paths"].items() if v and k.startswith("isolated_rig.")), "the isolated rig keeps its own folder"


def test_with_a_relocated_data_root_the_stores_go_to_the_copy_and_never_to_the_real_directory(tmp_path):
    before = _snapshot()
    out = _run(tmp_path, "relocated")
    assert out["violations"] == [] and _snapshot() == before
    persisted = {k: v for k, v in out["paths"].items() if v and not k.startswith("isolated_rig.")}
    assert persisted and len(persisted) >= 12, "TORQVA_DATA_DIR must give the engines a store"
    assert all(Path(v).resolve().is_relative_to((tmp_path / "data").resolve()) for v in persisted.values()), persisted
    assert (tmp_path / "data" / "recovery_verifications.json").exists()


def test_no_engine_module_resolves_its_default_store_from_the_repository_data_directory():
    """The old pattern: `Path(__file__).resolve().parents[2] / "data" / "<store>.json"` guarded by PYTEST_CURRENT_TEST. A source-level guard for the six stores."""
    for fn, store in ENGINE_FILES.items():
        src = (ROOT / "backend" / "torqva" / "intelligence" / fn).read_text(encoding="utf-8")
        assert f'"data" / "{store}"' not in src and f"data/{store}" not in src, f"{fn} resolves {store} from backend/data"
        assert "default_store" in src, f"{fn} must resolve its default through torqva.storage_paths"


# Every remaining `/ "data"` path in the backend, and why it is not learning state. Adding one needs a reason here (No-Legacy policy: no silent leftovers).
def test_parallel_processes_with_no_configuration_share_nothing_and_touch_nothing_real(tmp_path):
    before = _snapshot()
    from concurrent.futures import ThreadPoolExecutor
    dirs = [tmp_path / "a", tmp_path / "b"]
    for d in dirs:
        d.mkdir()
    with ThreadPoolExecutor(2) as ex:
        a, b = ex.map(_run, dirs)
    assert a["violations"] == b["violations"] == [] and not a["errors"] and not b["errors"] and _snapshot() == before
    shared = {k for k, v in a["paths"].items() if v and k.startswith("files.") and v == b["paths"][k]}
    assert not shared, f"two processes write the same files: {shared}"


KNOWN_DATA_PATHS = {
    "storage_paths.py": "the single definition of the real data directory (REAL_DATA_DIR)",
    "intelligence/recordings.py": "the audit command line (python -m torqva.intelligence.recordings), run by an operator on the real recordings",
    "intelligence/diagnostics.py": "recording manifest used by historical diagnosis (read-mostly audit file)",
}


def _data_path_users():
    users = {}
    for p in (ROOT / "backend" / "torqva").rglob("*.py"):
        text = p.read_text(encoding="utf-8")
        tree = ast.parse(text)
        for node in ast.walk(tree):
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div) and isinstance(node.right, ast.Constant) and node.right.value == "data":
                users.setdefault(p.relative_to(ROOT / "backend" / "torqva").as_posix(), []).append(node.lineno)
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value == "data" and False:
                pass
    return users


def test_every_remaining_data_directory_path_is_a_documented_operator_driven_exception():
    users = _data_path_users()
    unexpected = {k: v for k, v in users.items() if k not in KNOWN_DATA_PATHS}
    assert not unexpected, f"new code resolves backend/data on its own (use torqva.storage_paths): {unexpected}"
    assert set(KNOWN_DATA_PATHS) == set(users), "a documented exception that no longer exists must be removed from the list"
    assert not any(k.startswith("service.py") for k in users), "SimulationService must take every path from the composition root"
    assert "intelligence/recovery.py" not in users and "intelligence/learning_hub.py" not in users


def test_no_script_builds_a_diagnostics_service_outside_the_isolated_environment():
    for p in list((ROOT / "scripts").rglob("*.py")):
        t = p.read_text(encoding="utf-8")
        if "DiagnosticsService(" in t:
            assert "_isolated_env" in t or "store_path" in t, f"{p.relative_to(ROOT)} builds a DiagnosticsService with default store paths"


def test_the_composition_root_is_the_only_caller_of_set_app_data_dir():
    callers = []
    for base in (ROOT / "backend", ROOT / "scripts"):
        for p in base.rglob("*.py"):
            if "tests" in p.parts or p.name == "storage_paths.py":
                continue
            if "set_app_data_dir(" in p.read_text(encoding="utf-8"):
                callers.append(p.relative_to(ROOT).as_posix())
    assert callers == ["backend/main.py"], callers


def test_the_application_keeps_its_existing_locations_and_a_relocated_root_gets_its_own(monkeypatch, tmp_path):
    from torqva import storage_paths as sp
    monkeypatch.delenv("TORQVA_DATA_DIR", raising=False)
    monkeypatch.delenv("PYTEST_VERSION", raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)                       # under pytest the resolver refuses the real directory; this test only reads paths
    monkeypatch.setattr(sp, "_app_data_dir", sp.REAL_DATA_DIR)                     # what backend/main.py registers (set_app_data_dir refuses it under pytest)
    assert sp.recording_metadata_store("recording_index.json") == ROOT / "backend" / "torqva" / "data" / "recording_index.json"
    assert sp.recordings_dir() is None and sp.store_or_scratch("device_config.json") == REAL / "device_config.json"
    monkeypatch.setenv("TORQVA_DATA_DIR", str(tmp_path))
    assert sp.recording_metadata_store("recording_index.json") == tmp_path / "recording_index.json" and sp.recordings_dir() == tmp_path / "sessions"


def test_between_two_tests_the_real_directory_is_still_refused(monkeypatch):
    """pytest clears PYTEST_CURRENT_TEST between the phases of a test. A thread or hook that runs then must not get the real stores, whoever registered them."""
    from torqva import storage_paths as sp
    monkeypatch.delenv("TORQVA_DATA_DIR", raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setattr(sp, "_app_data_dir", sp.REAL_DATA_DIR)
    assert sp.app_data_dir() is None and sp.default_store("prediction_history.json") is None


def test_the_resolver_defaults_to_no_persistence(monkeypatch):
    from torqva import storage_paths as sp
    monkeypatch.delenv("TORQVA_DATA_DIR", raising=False)
    monkeypatch.setattr(sp, "_app_data_dir", None)
    assert sp.app_data_dir() is None and sp.default_store("x.json") is None
    monkeypatch.setenv("TORQVA_DATA_DIR", "/tmp/elsewhere")
    assert sp.default_store("x.json") == Path("/tmp/elsewhere") / "x.json"
    monkeypatch.delenv("TORQVA_DATA_DIR")
    sp.set_app_data_dir(Path("/tmp/root"))
    try:
        assert sp.default_store("x.json") == Path("/tmp/root") / "x.json"
    finally:
        sp.set_app_data_dir(None)
