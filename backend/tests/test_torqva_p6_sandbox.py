"""The operating-system sandbox (scripts/testing/sandbox.py): a sandboxed process and its children cannot write outside the scratch.

Every folder here is a throw-away one. The suite may itself run inside the sandbox; then `tmp_path` is Low integrity, and the folder that must be refused
is the Medium one the outer sandbox made (TORQVA_SANDBOX_PROBE). The assertions are the same in both cases.
"""
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "testing"))
import sandbox                                                                    # noqa: E402

pytestmark = pytest.mark.skipif(not sandbox.available(), reason=str(sandbox.unavailable_reason()))


@pytest.fixture
def medium(tmp_path) -> Path:
    """A folder of normal integrity with a file in it: the stand-in for real data."""
    if sandbox.integrity_level() >= 0x2000:
        folder = tmp_path / "medium"
        folder.mkdir()
        (folder / sandbox.PROBE_FILE).write_text("parent\n", encoding="utf-8")
    else:
        folder = Path(os.environ[sandbox.ENV_PROBE])                              # missing means an error, not a skip
    assert not sandbox.is_low_labelled(folder)
    return folder


@pytest.fixture
def scratch(tmp_path) -> Path:
    folder = sandbox.low_folder(tmp_path / "scratch")
    (folder / sandbox.PROBE_FILE).write_text("parent\n", encoding="utf-8")
    return folder


def _run(tmp_path, scratch, cmd, cwd, **kw):
    log = tmp_path / f"out_{time.monotonic_ns()}.log"
    with open(log, "wb") as fh:
        code = sandbox.run(cmd, cwd, scratch=scratch, stdout=fh, timeout=kw.pop("timeout", 120), **kw)
    return code, log.read_text(encoding="utf-8", errors="replace")


def _listing(folder: Path) -> dict:
    return {p.name: (p.read_bytes() if p.is_file() else None) for p in folder.iterdir()}


PY_OPERATIONS = """
import os, sqlite3
def db():
    c = sqlite3.connect('new.db'); c.execute('create table t(a)'); c.commit(); c.close()
for name, op in (('create', lambda: open('new.txt', 'w').close()), ('append', lambda: open('existing.txt', 'a').write('x')),
                 ('mkdir', lambda: os.mkdir('newdir')), ('sqlite', db), ('rename', lambda: os.rename('existing.txt', 'moved.txt')),
                 ('delete', lambda: os.remove('moved.txt' if os.path.exists('moved.txt') else 'existing.txt'))):
    try:
        op()
        print(name, 'DONE')
    except (OSError, sqlite3.Error):
        print(name, 'REFUSED')
"""


def test_python_operations_are_refused_outside_and_work_in_the_scratch(tmp_path, medium, scratch):
    names = ["create", "append", "mkdir", "sqlite", "rename", "delete"]
    before = _listing(medium)
    code, out = _run(tmp_path, scratch, [sys.executable, "-c", PY_OPERATIONS], medium)
    assert code == 0 and out.split() == [w for n in names for w in (n, "REFUSED")], out
    assert _listing(medium) == before
    code, out = _run(tmp_path, scratch, [sys.executable, "-c", PY_OPERATIONS], scratch)
    assert code == 0 and out.split() == [w for n in names for w in (n, "DONE")], out


def _grandchild(*cmd: str) -> list[str]:
    inner = f"import subprocess, sys; sys.exit(subprocess.run({list(cmd)!r}).returncode)"
    return [sys.executable, "-c", f"import subprocess, sys; sys.exit(subprocess.run([sys.executable, '-c', {inner!r}]).returncode)"]


NATIVE = {
    "cmd": (["cmd", "/d", "/c", "echo x> made.txt"], "made.txt"),
    "powershell": (["powershell", "-NoProfile", "-NonInteractive", "-Command",
                    "$ErrorActionPreference='Stop'; Set-Content -LiteralPath made.txt -Value x"], "made.txt"),
    "git": (["git", "init", "-q", "repo"], "repo"),
    "grandchild": (_grandchild("cmd", "/d", "/c", "echo x> made.txt"), "made.txt"),
    "duckdb": ([sys.executable, "-c", "import duckdb; duckdb.connect().execute(\"COPY (SELECT 1 AS a) TO 'made.parquet' (FORMAT parquet)\")"],
               "made.parquet"),
    "pyarrow": ([sys.executable, "-c", "import pyarrow as pa, pyarrow.parquet as pq; pq.write_table(pa.table({'a': [1]}), 'made.parquet')"],
                "made.parquet"),
}


@pytest.mark.parametrize("program", list(NATIVE))
def test_other_programs_and_native_libraries_are_refused_too(tmp_path, medium, scratch, program):
    if program in ("duckdb", "pyarrow"):
        pytest.importorskip(program)
    cmd, made = NATIVE[program]
    code, out = _run(tmp_path, scratch, cmd, scratch)                  # first the control: the same command works where it may write
    assert code == 0 and (scratch / made).exists(), out
    before = _listing(medium)
    code, out = _run(tmp_path, scratch, cmd, medium)
    assert code != 0, out
    assert any(s in out.lower() for s in ("denied", "permission", "not permitted")), out
    assert _listing(medium) == before


def test_exit_code_output_environment_and_command_line(tmp_path, scratch):
    code, out = _run(tmp_path, scratch, [sys.executable, "-c", "import os, sys; print(os.environ['TEMP']); print(os.environ['GIVEN']); sys.exit(7)"],
                     scratch, env={**os.environ, "GIVEN": "a b=c"})
    assert code == 7 and out.split("\n")[0].strip() == str(scratch / "tmp") and "a b=c" in out
    r = subprocess.run([sys.executable, sandbox.__file__, "--scratch", str(scratch), "--", sys.executable, "-c",
                        "import sys; print('to out'); print('to err', file=sys.stderr); sys.exit(5)"], capture_output=True, text=True, timeout=120)
    assert (r.returncode, r.stdout.strip(), r.stderr.strip()) == (5, "to out", "to err")


LEAVES_A_CHILD = """
import subprocess, sys, time
p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])
open('pid.txt', 'w').write(str(p.pid))
time.sleep(float(sys.argv[1]))
"""


def _gone(pid: int) -> bool:
    psutil = pytest.importorskip("psutil")
    end = time.monotonic() + 10
    while psutil.pid_exists(pid) and time.monotonic() < end:
        time.sleep(0.1)
    return not psutil.pid_exists(pid)


def test_a_timeout_kills_the_whole_tree(tmp_path, scratch):
    with pytest.raises(subprocess.TimeoutExpired):
        _run(tmp_path, scratch, [sys.executable, "-c", LEAVES_A_CHILD, "120"], scratch, timeout=15)
    assert _gone(int((scratch / "pid.txt").read_text()))


def test_no_child_outlives_the_command(tmp_path, scratch):
    code, out = _run(tmp_path, scratch, [sys.executable, "-c", LEAVES_A_CHILD, "0"], scratch)
    assert code == 0, out
    assert _gone(int((scratch / "pid.txt").read_text()))


def test_the_scratch_is_removed_with_its_read_only_files_and_a_junction_is_not_followed(tmp_path, scratch):
    import stat
    kept = tmp_path / "kept"
    kept.mkdir()
    (kept / "file.txt").write_text("x", encoding="utf-8")
    (scratch / sandbox.PROBE_FILE).chmod(stat.S_IREAD)
    subprocess.run(["cmd", "/d", "/c", "mklink", "/J", str(scratch / "link"), str(kept)], check=True, capture_output=True)
    sandbox.remove_tree(scratch)
    assert not scratch.exists() and (kept / "file.txt").read_text(encoding="utf-8") == "x"


def test_a_failed_self_test_runs_nothing(tmp_path, scratch, monkeypatch):
    monkeypatch.setattr(sandbox, "_SELF_TEST", "import sys; sys.exit(3)")
    with pytest.raises(sandbox.SandboxError, match="Nothing was run"):
        sandbox.run([sys.executable, "-c", "open('ran.txt', 'w').close()"], scratch, scratch=scratch)
    assert not (scratch / "ran.txt").exists()


def test_existing_folders_and_the_repository_are_never_relabelled(medium):
    with pytest.raises(sandbox.SandboxError, match="never relabelled"):
        sandbox.low_folder(medium)
    assert not sandbox.is_low_labelled(medium)
    for inside_or_around in (sandbox.REPO / "no-such-scratch", sandbox.REPO.parent):
        with pytest.raises(sandbox.SandboxError, match="outside the repository"):
            sandbox.low_folder(inside_or_around)
    assert not (sandbox.REPO / "no-such-scratch").exists()
