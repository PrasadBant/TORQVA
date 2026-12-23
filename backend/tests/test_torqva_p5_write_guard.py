"""The barrier in front of the real data (torqva/write_guard.py). Nothing here writes to a real folder: refusals are provoked in temporary folders, and for the real ones only the
audit event is raised, which is what the interpreter does before it touches the file system."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from torqva import storage_paths, write_guard

BACKEND = Path(__file__).resolve().parents[1]

OPERATIONS = """
import json, os, shutil, sqlite3, sys, threading
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from torqva import write_guard
repo = Path(sys.argv[2]); real = repo / "backend" / "data"; out = repo / "elsewhere"
write_guard.install(repo / "log.txt", [repo])
ops = {
    "open_w": lambda: open(real / "s.json", "w"), "open_a": lambda: open(real / "s.json", "a"), "open_update": lambda: open(real / "s.json", "r+"),
    "new_file": lambda: (real / "new.json").write_text("x"), "os_open": lambda: os.open(real / "s.json", os.O_WRONLY), "replace_into": lambda: os.replace(out / "t.json", real / "s.json"),
    "rename_away": lambda: os.rename(real / "s.json", out / "gone.json"), "remove": lambda: os.remove(real / "s.json"), "mkdir": lambda: os.mkdir(real / "d"),
    "rmtree": lambda: shutil.rmtree(real), "copy": lambda: shutil.copy(out / "t.json", real / "s.json"), "copy2": lambda: shutil.copy2(out / "t.json", real / "s.json"),
    "sqlite": lambda: sqlite3.connect(real / "e.db"), "dotted_path": lambda: open(out / ".." / "backend" / "data" / "s.json", "w"),
}
res = {}
for name, op in ops.items():
    try: op(); res[name] = "ALLOWED"
    except PermissionError as e: res[name] = "refused" if "real data refused" in str(e) else repr(e)
def threaded():
    try: open(real / "s.json", "w"); res["thread"] = "ALLOWED"
    except PermissionError: res["thread"] = "refused"
t = threading.Thread(target=threaded); t.start(); t.join()
(out / "ok.json").write_text("x"); shutil.copy(real / "s.json", out / "copied.json"); os.makedirs(real, exist_ok=True)
res["read"] = (real / "s.json").read_text()
print(json.dumps(res))
"""


def test_every_kind_of_write_is_refused_and_logged_while_reads_and_other_folders_work(tmp_path):
    (tmp_path / "backend" / "data").mkdir(parents=True)
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "backend" / "data" / "s.json").write_text("original")
    (tmp_path / "elsewhere" / "t.json").write_text("other")
    r = subprocess.run([sys.executable, "-c", OPERATIONS, str(BACKEND), str(tmp_path)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-1500:]
    res = json.loads(r.stdout)
    assert res.pop("read") == "original"
    assert {k: v for k, v in res.items() if v != "refused"} == {}
    assert sorted(p.name for p in (tmp_path / "backend" / "data").iterdir()) == ["s.json"]
    assert (tmp_path / "elsewhere" / "copied.json").read_text() == "original"
    assert len(write_guard.refusals(tmp_path / "log.txt")) >= len(res)


def test_this_test_process_and_its_children_protect_the_four_real_folders(tmp_path, monkeypatch):
    log = tmp_path / "provoked.log"                                                # these refusals are intended: they must not fail the run
    monkeypatch.setattr(write_guard, "_log", str(log))
    for folder in write_guard.REAL_FOLDERS:
        with pytest.raises(PermissionError, match="real data refused"):
            sys.audit("open", str(write_guard.REPO / folder / "x.json"), "w", 0)
    assert len(write_guard.refusals(log)) == 4
    code = "import sys; sys.path.insert(0, sys.argv[1])\nfrom torqva import storage_paths as s\ntry: sys.audit('open', str(s.REAL_DATA_DIR / 'x.json'), 'w', 0); print('ALLOWED')\nexcept PermissionError: print('refused')"
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST_")} | {write_guard.ENV_LOG: str(tmp_path / "child.log")}
    r = subprocess.run([sys.executable, "-c", code, str(BACKEND)], capture_output=True, text=True, timeout=60, env=env)
    assert r.stdout.strip() == "refused", r.stderr[-800:]


def test_a_plugin_that_writes_between_two_tests_is_refused_and_fails_the_run(tmp_path):
    """The incident of 23 Dec 2026: a hook runs after pytest cleared PYTEST_CURRENT_TEST and swallows the error the way the engines do."""
    repo = tmp_path / "repo"
    (repo / "backend" / "data").mkdir(parents=True)
    conftest = (BACKEND / "tests" / "conftest.py").read_text(encoding="utf-8")
    hooks = conftest[conftest.index("def pytest_sessionfinish"):conftest.index("# The session recorder is a module-level singleton")]
    (repo / "conftest.py").write_text(
        f"import sys, pytest\nfrom pathlib import Path\nsys.path.insert(0, {str(BACKEND)!r})\nfrom torqva import write_guard\n"
        f"_GUARD_LOG = {str(tmp_path / 'refused.log')!r}\nwrite_guard.install(_GUARD_LOG, [Path({str(repo)!r})])\n\n{hooks}", encoding="utf-8")
    (repo / "leaky.py").write_text(
        "import os, pytest\n@pytest.hookimpl(hookwrapper=True)\ndef pytest_runtest_teardown(item):\n    yield\n    os.environ.pop('PYTEST_CURRENT_TEST', None)\n"
        f"    try: open({str(repo / 'backend' / 'data' / 'prediction_history.json')!r}, 'w')\n    except OSError: pass\n", encoding="utf-8")
    (repo / "test_one.py").write_text("def test_a(): pass\ndef test_b(): pass\n", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTEST_", "TORQVA_"))} | {"PYTHONPATH": str(repo)}
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "leaky", "-p", "no:cacheprovider", "--rootdir", str(repo), str(repo)],
                       capture_output=True, text=True, timeout=120, env=env, cwd=repo)
    assert r.returncode == 1 and "2 passed" in r.stdout and "WRITE TO REAL DATA REFUSED" in r.stdout, r.stdout[-1500:] + r.stderr[-800:]
    assert list((repo / "backend" / "data").iterdir()) == []


def test_the_application_does_not_install_the_guard():
    """backend/main.py must be able to save: only an armed parent process or a test installs it."""
    assert "write_guard" not in (BACKEND / "main.py").read_text(encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTEST_", "TORQVA_"))}
    r = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); from torqva import storage_paths, write_guard; print(write_guard._hooked)", str(BACKEND)],
                       capture_output=True, text=True, timeout=60, env=env)
    assert r.stdout.strip() == "False", r.stderr[-800:]
    assert write_guard._hooked and storage_paths.write_guard is write_guard
