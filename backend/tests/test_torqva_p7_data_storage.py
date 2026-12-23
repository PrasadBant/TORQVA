"""An instance with its own data root: the guard arms itself and its recordings stay under that root. Children run in temporary folders only; nothing writes a real folder."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from torqva import write_guard

BACKEND = Path(__file__).resolve().parents[1]

CHILD = """
import json, sys
sys.path.insert(0, sys.argv[1])
from torqva import storage_paths, write_guard
from torqva.telemetry.recording import recorder
print(json.dumps({"hooked": write_guard._hooked, "protected": write_guard._protected, "base": str(recorder.base_dir), "dirs": [str(d) for d in recorder.all_dirs()]}))
"""


def child(cwd, data_dir):
    env = {k: v for k, v in os.environ.items() if k not in (write_guard.ENV_LOG, "TORQVA_DATA_DIR", "TORQVA_SESSIONS_DIR", "PYTEST_CURRENT_TEST", "PYTEST_VERSION")}
    if data_dir is not None:
        env["TORQVA_DATA_DIR"] = str(data_dir)
    r = subprocess.run([sys.executable, "-c", CHILD, str(BACKEND)], cwd=str(cwd), env=env, capture_output=True, text=True, timeout=90)
    assert r.returncode == 0, r.stderr[-1500:]
    return json.loads(r.stdout)


def test_a_relocated_instance_guards_the_real_folders_and_records_under_its_root(tmp_path):
    got = child(tmp_path, tmp_path / "data")
    assert got["hooked"] and len(got["protected"]) == len(write_guard.REAL_FOLDERS)
    assert got["base"] == str(tmp_path / "data" / "sessions") and got["dirs"] == [got["base"]]


@pytest.mark.parametrize("data_dir", [None, "", write_guard.REPO / "backend" / "data", write_guard.REPO / "backend" / "data" / "sub", write_guard.REPO])
def test_the_application_on_its_own_data_is_never_guarded(tmp_path, data_dir):
    got = child(tmp_path, data_dir)
    assert not got["hooked"] and got["protected"] == []


def test_a_refusal_is_a_permission_error_even_when_nothing_can_be_logged_and_is_recorded(tmp_path):
    code = """
import sys
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from torqva import write_guard
from torqva.access import security_log
repo = Path(sys.argv[2])
assert write_guard.install_if_isolated(str(repo / "gone" / "data"), [repo])          # the log's folder does not exist
try:
    open(repo / "backend" / "data" / "x.json", "w")
except PermissionError:
    print(security_log.LOG.snapshot(0)["totals"].get("storage_refused"))
"""
    (tmp_path / "backend" / "data").mkdir(parents=True)
    env = {k: v for k, v in os.environ.items() if k != write_guard.ENV_LOG}
    r = subprocess.run([sys.executable, "-c", code, str(BACKEND), str(tmp_path)], env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-1500:]
    assert r.stdout.strip() == "1" and not list((tmp_path / "backend" / "data").iterdir())
