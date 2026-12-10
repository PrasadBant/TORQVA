"""The build pipeline behind the Code Editor's Build button: exactly the saved text is compiled, a build is reused only when it really is the same build, a stale file or a
stale image can never reach a release, and a cancelled, failed or interrupted build leaves the next one unharmed. PlatformIO is a fake process (see Rig); nothing is flashed."""
import hashlib
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from torqva.device.firmware import builder as builder_mod
from torqva.device.firmware.builder import BuildError, compute_build_key
from torqva.device.firmware.jobs import MAX_LOG_LINES, JobBook
from torqva.device.firmware.studio import REPO_FIRMWARE, Studio, compute_src_hash, extend_lib_deps, file_stats

from test_torqva_firmware import H, api, esp_image, keys as _keys  # noqa: F401  (the module-scoped key fixture, the API fixture)
from test_torqva_firmware_build import FakeProc, Rig, build

keys = _keys


@pytest.fixture()
def rig(tmp_path, keys, monkeypatch):
    return Rig(tmp_path, keys, monkeypatch)


def stats(text):
    return file_stats(text.encode("utf-8"))


# ------------------------------------------------------------------------------------------------ 1. exactly the saved text
def test_the_job_records_what_was_saved_and_what_the_workspace_holds_and_they_are_equal(rig):
    text = rig.studio.read("src/main.cpp")["text"]
    edited = text.replace("TORQVA", "TORQVA", 1) + "\n// one more comment line\n"
    rig.studio.save("adam", {"src/main.cpp": edited, "src/helper.cpp": "// new helper\n"})
    j = build(rig)
    assert j["state"] == "BUILT"
    snap = j["snapshot"]
    assert set(snap["files"]) == {"src/main.cpp", "src/helper.cpp"} == set(snap["changed"])
    assert snap["files"] == snap["workspace"]
    assert snap["files"]["src/main.cpp"] == stats(edited) and snap["files"]["src/main.cpp"]["sha256"] == hashlib.sha256(edited.encode()).hexdigest()
    ws = rig.calls[0]["cwd"]
    assert file_stats((ws / "src" / "main.cpp").read_bytes()) == snap["workspace"]["src/main.cpp"]
    assert j["source_hash"] == compute_src_hash(ws)                                            # the firmware fingerprint is still the job's source_hash


def test_a_workspace_that_differs_from_the_saved_source_fails_before_anything_is_compiled(rig, monkeypatch):
    rig.studio.save("adam", {"src/main.cpp": rig.studio.read("src/main.cpp")["text"] + "\n// edit\n"})
    real = Studio.materialise

    def corrupting(project_dir, snap):
        out = real(project_dir, snap)
        p = Path(project_dir) / "src" / "main.cpp"
        p.write_bytes(p.read_bytes()[:-9])                                                      # a truncated write
        return out
    monkeypatch.setattr(Studio, "materialise", staticmethod(corrupting))
    j = build(rig)
    assert j["state"] == "FAILED" and "WORKSPACE_MISMATCH" in j["error"] and "src/main.cpp" in j["error"]
    assert rig.calls == [] and rig.fm.store.releases == {}
    assert j["snapshot"]["files"]["src/main.cpp"] != j["snapshot"]["workspace"]["src/main.cpp"]   # the evidence stays on the job


def test_a_file_left_in_a_reused_workspace_is_removed_or_the_build_refuses(rig, monkeypatch):
    rig.studio.save("adam", {"src/extra.cpp": "// extra\n"})
    first = build(rig)
    ws = rig.calls[0]["cwd"]
    assert first["state"] == "BUILT" and (ws / "src" / "extra.cpp").exists()
    rig.studio.save("adam", {"src/extra.cpp": None})                                            # the new file is removed again
    (ws / "src" / "leftover.cpp").write_text("int stale;\n", encoding="utf-8")                  # and something the build once wrote and nobody owns
    (ws / "lib" / "torqva_core" / "orphan.h").write_text("// stale\n", encoding="utf-8")
    second = build(rig)
    assert second["state"] == "BUILT" and second["snapshot"]["files_removed"] >= 3
    assert not (ws / "src" / "extra.cpp").exists() and not (ws / "src" / "leftover.cpp").exists() and not (ws / "lib" / "torqva_core" / "orphan.h").exists()


def test_a_deleted_repository_file_is_not_compiled_and_a_missed_removal_fails_loudly(rig, monkeypatch):
    victim = "src/ota_flash.cpp" if (REPO_FIRMWARE / "src" / "ota_flash.cpp").exists() else sorted(p.relative_to(REPO_FIRMWARE).as_posix() for p in (REPO_FIRMWARE / "src").rglob("*.cpp") if p.name != "main.cpp")[0]
    assert build(rig)["state"] == "BUILT"
    ws = rig.calls[0]["cwd"]
    assert (ws / victim).exists()
    rig.studio.save("adam", {victim: None})
    j = build(rig)
    assert j["state"] == "BUILT" and not (ws / victim).exists() and victim in j["snapshot"]["changed"]
    monkeypatch.setattr(Studio, "materialise", staticmethod(lambda project_dir, snap: (0, 0)))   # a materialiser that forgets to remove
    (ws / "src" / "ghost.cpp").write_text("// ghost\n", encoding="utf-8")
    rig.studio.save("adam", {"src/other.cpp": "// o\n"})
    bad = build(rig)
    assert bad["state"] == "FAILED" and "WORKSPACE_MISMATCH" in bad["error"] and "ghost.cpp" in bad["error"] and len(rig.calls) == 2


def test_an_unchanged_file_that_differs_from_the_repository_is_caught(rig, monkeypatch):
    real = Studio.materialise

    def corrupting(project_dir, snap):
        out = real(project_dir, snap)
        target = Path(project_dir) / "lib" / "torqva_core" / "shared" / "device.h"
        target.write_bytes(target.read_bytes() + b"// tampered\n")
        return out
    monkeypatch.setattr(Studio, "materialise", staticmethod(corrupting))
    j = build(rig)
    assert j["state"] == "FAILED" and "WORKSPACE_MISMATCH" in j["error"] and rig.calls == []


# ------------------------------------------------------------------------------------------------ 2. environment and version
def test_an_explicit_environment_and_version_are_honoured_and_the_automatic_version_is_above_everything_known(rig):
    j = build(rig, env="esp32s3", version="3.9.1")
    assert j["release"]["version"] == "3.9.1" and j["env"] == "esp32s3"
    call = rig.calls[0]
    assert call["cmd"][call["cmd"].index("-e") + 1] == "esp32s3" and call["cwd"] == rig.builder.work_root / "esp32s3" / "project"
    assert 'TORQVA_FW_VERSION=\\"3.9.1\\"' in call["env"]["PLATFORMIO_BUILD_FLAGS"]
    rig.studio.save("adam", {"src/helper.cpp": "// c\n"})
    rig.fm.device = lambda: {"firmware": "3.9.4"}                                                 # the board runs something newer than any release
    assert build(rig)["release"]["version"] == "3.9.5"


def test_a_version_that_is_an_immutable_release_is_refused_before_compiling_and_names_the_next_one(rig):
    first = build(rig)
    assert first["release"]["version"] == "3.3.3"
    rig.studio.save("adam", {"src/helper.cpp": "// something else\n"})
    with pytest.raises(BuildError) as e:
        rig.builder.start("adam", version="3.3.3")
    assert e.value.code == "DUPLICATE_VERSION" and e.value.status == 409 and "3.3.4" in e.value.detail and len(rig.calls) == 1
    with pytest.raises(BuildError) as e2:
        rig.builder.start("adam", env="esp32s3", version="3.3.3")                                     # the same number in another environment is still taken
    assert e2.value.code == "DUPLICATE_VERSION"
    assert build(rig, version="3.3.4")["release"]["version"] == "3.3.4"


def test_the_same_build_asked_for_by_its_own_version_is_reused_and_a_reuse_never_changes_a_version(rig):
    first = build(rig)
    again = build(rig, version="3.3.3")
    assert again["release"]["id"] == first["release"]["id"] and len(rig.calls) == 1
    newer = build(rig, version="3.3.9")                                                            # the same source under another explicit version: a new, separate release
    assert newer["release"]["version"] == "3.3.9" and newer["release"]["id"] != first["release"]["id"] and len(rig.calls) == 2
    assert rig.fm.release(first["release"]["id"])["version"] == "3.3.3"
    auto = build(rig)
    assert auto["release"]["version"] == "3.3.9" and len(rig.calls) == 2                            # highest reusable release of that build, no compile


# ------------------------------------------------------------------------------------------------ 3. safe reuse
def test_the_build_key_covers_definitions_libraries_environment_and_files_the_fingerprint_does_not(rig):
    base = build(rig)
    assert len(rig.calls) == 1
    rig.studio.set_config("adam", [], ["-DTORQVA_TEST_FLAG=1"])
    flagged = build(rig)
    assert len(rig.calls) == 2 and flagged["release"]["id"] != base["release"]["id"] and flagged["build_key"] != base["build_key"]
    assert "-DTORQVA_TEST_FLAG=1" in rig.calls[1]["env"]["PLATFORMIO_BUILD_FLAGS"]
    assert build(rig)["release"]["id"] == flagged["release"]["id"] and len(rig.calls) == 2         # same everything: reused, no compile
    rig.studio.set_config("adam", ["bar/foo@1.2.3"], [])
    libs = build(rig)
    assert len(rig.calls) == 3 and libs["build_key"] not in (base["build_key"], flagged["build_key"])
    assert (rig.calls[2]["cwd"] / "platformio.ini").read_text(encoding="utf-8").count("bar/foo@1.2.3") == 1
    rig.studio.set_config("adam", [], [])
    assert build(rig)["release"]["id"] == base["release"]["id"] and len(rig.calls) == 3             # back to the first configuration: its release again
    other = build(rig, env="esp32s3")
    assert len(rig.calls) == 4 and other["release"]["id"] != base["release"]["id"]                  # another environment is another build


def test_a_header_outside_the_firmware_fingerprint_still_makes_a_new_build(rig):
    first = build(rig)
    rig.studio.save("adam", {"include/extra_config.h": "#pragma once\n#define EXTRA 1\n"})
    second = build(rig)
    assert second["source_hash"] == first["source_hash"]                                            # tools/src_hash.py does not see include/
    assert len(rig.calls) == 2 and second["build_key"] != first["build_key"] and second["release"]["id"] != first["release"]["id"]


def test_a_release_without_a_build_key_is_reused_only_for_a_plain_build_with_no_libraries_or_definitions(rig):
    first = build(rig)
    rig.fm.store.update_release(first["release"]["id"], {"build_key": None})                         # as stored before build keys existed
    assert build(rig)["release"]["id"] == first["release"]["id"] and len(rig.calls) == 1
    rig.studio.set_config("adam", [], ["-DTORQVA_X=1"])
    assert build(rig)["release"]["id"] != first["release"]["id"] and len(rig.calls) == 2
    rig.studio.set_config("adam", [], [])
    rig.studio.save("adam", {"include/extra_config.h": "#pragma once\n"})                            # a change the old fingerprint cannot see
    assert build(rig)["release"]["id"] != first["release"]["id"] and len(rig.calls) == 3


def test_declared_libraries_extend_only_the_workspace_ini_once_and_conflicts_are_loud(rig):
    repo_ini = (REPO_FIRMWARE / "platformio.ini").read_bytes()
    rig.studio.set_config("adam", ["bar/foo@1.2.3", "olikraus/U8g2@^2.35.19"], [])
    for _ in range(2):
        rig.studio.save("adam", {"src/helper.cpp": f"// {time.time()}\n"})
        assert build(rig)["state"] == "BUILT"
    ini = (rig.calls[-1]["cwd"] / "platformio.ini").read_text(encoding="utf-8")
    assert ini.count("bar/foo@1.2.3") == 1 and ini.count("olikraus/U8g2@^2.35.19") == 1               # the repository's own entry is not repeated
    assert (REPO_FIRMWARE / "platformio.ini").read_bytes() == repo_ini
    with pytest.raises(Exception) as e:
        extend_lib_deps("[env:esp32s3]\nlib_deps =\n    olikraus/U8g2@^2.35.19\n", ["olikraus/U8g2@2.36.0"])
    assert getattr(e.value, "code", "") == "DEPENDENCY_CONFLICT"


def test_the_build_command_matches_the_terminal_build_apart_from_jobs_and_the_version_define(rig):
    build(rig)
    cmd = rig.calls[0]["cmd"]
    assert cmd[1:5] == ["-m", "platformio", "run", "-e"] and cmd[5] == "esp32s3_uart_wireless" and cmd[cmd.index("-d") + 1] == str(rig.calls[0]["cwd"])
    assert cmd[cmd.index("-j") + 1].isdigit() and int(cmd[cmd.index("-j") + 1]) >= 1
    env = rig.calls[0]["env"]
    assert "PLATFORMIO_CORE_DIR" not in env or env["PLATFORMIO_CORE_DIR"] == __import__("os").environ.get("PLATFORMIO_CORE_DIR")      # the global package and library cache is the host's, shared by every workspace


# ------------------------------------------------------------------------------------------------ 4. stale binaries
def _no_output(rig):
    rig.builder._popen = lambda cmd, **kw: (rig.calls.append({"cmd": cmd, "env": kw["env"], "cwd": Path(kw["cwd"])}), FakeProc(["Compiling a.o"], 0))[1]


def test_an_image_left_by_an_earlier_build_is_never_taken_for_this_one(rig):
    good = build(rig)
    ws = rig.calls[0]["cwd"]
    old = ws / ".pio" / "build" / "esp32s3_uart_wireless" / "firmware.bin"
    assert old.exists()
    rig.studio.save("adam", {"src/helper.cpp": "// next\n"})
    _no_output(rig)                                                                                 # PlatformIO exits 0 and writes nothing
    j = build(rig)
    assert j["state"] == "FAILED" and "BUILD_FAILED" in j["error"] and not old.exists() and len(rig.fm.store.releases) == 1
    assert good["release"]["version"] == "3.3.3"


def test_an_image_from_another_environment_is_never_picked_up(rig):
    assert build(rig)["state"] == "BUILT"
    _no_output(rig)
    j = build(rig, env="esp32s3")
    assert j["state"] == "FAILED" and "BUILD_FAILED" in j["error"] and len(rig.fm.store.releases) == 1
    a = rig.calls[0]["cwd"] / ".pio" / "build" / "esp32s3_uart_wireless" / "firmware.bin"
    b = rig.calls[1]["cwd"] / ".pio" / "build" / "esp32s3" / "firmware.bin"
    assert a.exists() and not b.exists() and rig.calls[0]["cwd"] != rig.calls[1]["cwd"]


def test_an_image_without_the_fingerprint_or_with_the_wrong_one_or_version_never_becomes_a_release(rig):
    def writer(extra, ver_override=None):
        def popen(cmd, **kw):
            cwd = Path(kw["cwd"])
            version = kw["env"]["PLATFORMIO_BUILD_FLAGS"].split('TORQVA_FW_VERSION=\\"')[1].split('\\"')[0]
            out = cwd / ".pio" / "build" / cmd[cmd.index("-e") + 1] / "firmware.bin"
            rig.calls.append({"cmd": cmd, "env": kw["env"], "cwd": cwd})

            def write():
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(esp_image(ver_override or version, extra=extra(cwd)))
            return FakeProc(["Compiling x.o"], 0, write)
        return popen
    for extra, ver, code in ((lambda cwd: b"", None, "SOURCE_MISMATCH"), (lambda cwd: b"f" * 12, None, "SOURCE_MISMATCH"), (lambda cwd: compute_src_hash(cwd).encode(), "9.9.9", "VERSION_MISMATCH")):
        rig.builder._popen = writer(extra, ver)
        rig.studio.save("adam", {"src/helper.cpp": f"// {code}{ver}\n"})
        j = build(rig)
        assert j["state"] == "FAILED" and code in j["error"], j["error"]
    assert rig.fm.store.releases == {}


# ------------------------------------------------------------------------------------------------ 5. progress and the log
def test_progress_is_a_count_of_what_was_printed_never_a_percentage_and_the_stages_are_the_real_ones(rig):
    j = build(rig)
    assert j["progress"] is None and j["compiled_files"] == 1
    assert [s["state"] for s in j["stages"]] == ["QUEUED", "SAVING", "COMPILING", "SIGNING", "VERIFYING", "BUILT"]
    assert all("progress" not in s for s in j["stages"])


def test_the_complete_output_is_kept_and_returned_beyond_the_record_tail(rig):
    n = 3000
    lines = [f"Compiling .pio/build/e/src/f{i}.cpp.o" for i in range(n)] + ["Linking .pio/build/e/firmware.elf"]
    inner = rig.popen

    rig.builder._popen = lambda cmd, **kw: _Chain(inner(cmd, **kw), lines)
    j = build(rig)
    assert j["state"] == "BUILT" and j["compiled_files"] == n + 1                                  # the one line of the fake image writer plus the generated ones
    assert len(j["logs"]) == MAX_LOG_LINES == 400                                                  # the record keeps a bounded tail
    full = rig.jobs.full_log(j["id"]).splitlines()
    assert len(full) > 3000 and full[0] == "Compiling .pio/build/e/src/f0.cpp.o" and "\r" not in rig.jobs.full_log(j["id"])
    assert sum(1 for x in full if x.startswith("Compiling ")) == j["compiled_files"]


class _Chain:
    """A process whose output is some extra lines followed by the wrapped process's output."""
    def __init__(self, real, lines):
        self.stdout = iter([x + "\n" for x in lines] + list(real.stdout))
        self.returncode, self.pid = real.returncode, real.pid

    def wait(self, timeout=None):
        return self.returncode

    def kill(self):
        pass


def test_a_very_large_log_is_cut_from_the_front_and_says_so(tmp_path, monkeypatch):
    from torqva.device.firmware import jobs as jobs_mod
    monkeypatch.setattr(jobs_mod, "MAX_FULL_LOG_BYTES", 1000)
    book = JobBook(tmp_path)
    job = book.create("build", "adam")
    for i in range(500):
        book.append_full_log(job["id"], f"line {i}\n")
    out = book.full_log(job["id"])
    assert out.startswith("[... the first") and out.rstrip().endswith("line 499")


def test_an_old_job_takes_its_log_file_with_it_when_it_leaves_the_history(tmp_path):
    book = JobBook(tmp_path)
    ids = []
    for i in range(130):
        j = book.create("build", "adam", n=i)
        book.append_full_log(j["id"], "x\n")
        ids.append(j["id"])
        book.update(j, state="BUILT")
    assert len(book.jobs) == 100 and not (book.logs / f"{ids[0]}.log").exists() and (book.logs / f"{ids[-1]}.log").exists()


def test_the_log_endpoint_serves_more_than_two_thousand_lines(api):
    svc, c = api
    job = svc.firmware_jobs.create("build", "adam")
    svc.firmware_jobs.append_full_log(job["id"], "".join(f"line {i}\n" for i in range(5000)))
    r = c.get(f"/api/torqva/firmware/jobs/{job['id']}/log", headers=H("v"))
    assert r.status_code == 200 and len(r.text.splitlines()) == 5000 and r.text.splitlines()[0] == "line 0"
    listing = c.get("/api/torqva/firmware/jobs", headers=H("v")).json()["jobs"]
    assert all("logs" not in x for x in listing)


# ------------------------------------------------------------------------------------------------ 6. cancel, retry, restart, busy
def _sleeper(rig, procs, started, spawn_child=None):
    code = "import time; print('x', flush=True); time.sleep(120)"
    if spawn_child:
        code = ("import subprocess, sys, time; c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)']); "
                f"open({str(spawn_child)!r}, 'w').write(str(c.pid)); print('x', flush=True); time.sleep(120)")

    def popen(cmd, **kw):
        p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, cwd=kw["cwd"])
        procs.append(p)
        started.set()
        return p
    return popen


def test_a_cancel_kills_the_whole_process_tree_and_the_next_build_succeeds(rig, tmp_path):
    psutil = pytest.importorskip("psutil")
    real_popen = rig.builder._popen
    procs, started = [], threading.Event()
    pidfile = tmp_path / "child.pid"
    rig.builder._popen = _sleeper(rig, procs, started, pidfile)
    j = rig.builder.start("adam")
    assert started.wait(30)
    deadline = time.time() + 20
    while not pidfile.exists() and time.time() < deadline:
        time.sleep(0.05)
    child = int(pidfile.read_text())
    ws = rig.builder.work_root / "esp32s3_uart_wireless" / "project"
    objs = ws / ".pio" / "build" / "esp32s3_uart_wireless"
    objs.mkdir(parents=True, exist_ok=True)
    (objs / "half_written.o").write_bytes(b"\x7fELF")
    rig.builder.cancel(j["id"])
    done = rig.builder.wait(j["id"], 60)
    assert done["state"] == "CANCELLED" and rig.fm.store.releases == {}
    time.sleep(0.5)
    assert procs[0].poll() is not None and not psutil.pid_exists(child)                             # the grandchild (the compiler) is gone too
    assert not objs.exists() and "object files were removed" in "\n".join(done["logs"])             # nothing half-written survives for the next build to trust
    rig.builder._popen = real_popen                                                                 # retry: a new job, same workspace
    again = build(rig)
    assert again["state"] == "BUILT" and again["id"] != j["id"] and again["release"]["deployable"]
    assert (ws / "src" / "main.cpp").exists()


def test_a_cancel_that_arrives_before_the_process_exists_still_stops_it(rig):
    procs, started = [], threading.Event()
    gate = threading.Event()
    sleeper = _sleeper(rig, procs, started)

    def late(cmd, **kw):
        gate.wait(30)                                                                                # the cancel lands while the worker is about to start PlatformIO
        return sleeper(cmd, **kw)
    rig.builder._popen = late
    j = rig.builder.start("adam")
    deadline = time.time() + 20
    while rig.jobs.get(j["id"])["state"] != "COMPILING" and time.time() < deadline:
        time.sleep(0.02)
    rig.builder.cancel(j["id"])
    gate.set()
    done = rig.builder.wait(j["id"], 60)
    assert done["state"] == "CANCELLED" and procs and procs[0].poll() is not None


def test_a_failed_compile_does_not_poison_the_next_build(rig):
    assert build(rig)["state"] == "BUILT"
    ws = rig.calls[0]["cwd"]
    img = ws / ".pio" / "build" / "esp32s3_uart_wireless" / "firmware.bin"
    rig.studio.save("adam", {"src/helper.cpp": "// broken\n"})
    rig.mode = "fail"
    bad = build(rig)
    assert bad["state"] == "FAILED" and not img.exists() and len(rig.fm.store.releases) == 1       # the earlier image was removed, not left to be mistaken
    rig.mode = "ok"
    good = build(rig)
    assert good["state"] == "BUILT" and good["release"]["version"] == "3.3.4"


def test_a_job_running_when_the_backend_stops_becomes_interrupted_and_keeps_its_partial_output(rig):
    gate = threading.Event()

    class Slow:
        def __init__(self):
            self.returncode, self.pid = 0, 0
            self.stdout = self._gen()

        def _gen(self):
            yield "Compiling .pio/build/e/src/a.cpp.o\n"
            yield "Compiling .pio/build/e/src/b.cpp.o\n"
            gate.wait(30)

        def wait(self, timeout=None):
            return 0

        def kill(self):
            pass
    rig.builder._popen = lambda cmd, **kw: Slow()
    j = rig.builder.start("adam")
    deadline = time.time() + 20
    while rig.jobs.full_log(j["id"]).count("Compiling") < 2 and time.time() < deadline:
        time.sleep(0.02)
    # a browser refresh: the status lists the active job and the job by id carries its logs
    assert [a["id"] for a in rig.builder.status()["active"]] == [j["id"]]
    assert rig.jobs.public(rig.jobs.get(j["id"]))["state"] == "COMPILING" and len(rig.jobs.get(j["id"])["logs"]) == 2
    reborn = JobBook(rig.jobs.path.parent)                                                           # the backend restarts: a new book over the same directory
    assert reborn.get(j["id"])["state"] == "COMPILING"
    assert reborn.interrupt_orphans() == [j["id"]]
    got = reborn.get(j["id"])
    assert got["state"] == "INTERRUPTED" and got["error"] == "INTERRUPTED" and got["finished_at"]
    assert [x for x in got["logs"] if x.startswith("Compiling")] == ["Compiling .pio/build/e/src/a.cpp.o", "Compiling .pio/build/e/src/b.cpp.o"]
    assert reborn.full_log(j["id"]).count("Compiling") == 2
    assert JobBook(rig.jobs.path.parent).get(j["id"])["state"] == "INTERRUPTED"
    gate.set()
    rig.builder.wait(j["id"], 30)


def test_a_different_request_while_a_build_runs_is_refused_with_busy_and_build_and_flash_cannot_run_a_second_compile(rig):
    gate = threading.Event()
    real = rig.popen

    def slow(cmd, **kw):
        gate.wait(30)
        return real(cmd, **kw)
    rig.builder._popen = slow
    a = rig.builder.start("adam")
    with pytest.raises(BuildError) as e:
        rig.builder.start("adam", env="esp32s3")
    assert e.value.code == "BUSY" and e.value.status == 409 and a["id"] in e.value.detail
    flash_job = rig.jobs.create("build_flash", "adam", device_id="RIG-1")
    with pytest.raises(BuildError) as e2:
        rig.builder.start("adam", env="esp32s3", register=True, kind="build_flash", job=flash_job)
    assert e2.value.code == "BUSY" and rig.jobs.get(flash_job["id"])["state"] == "FAILED"            # the job the caller created does not stay queued forever
    same_flash = rig.jobs.create("build_flash", "adam", device_id="RIG-1")
    dup = rig.builder.start("adam", kind="build_flash", job=same_flash)
    assert dup["id"] == a["id"] and dup["duplicate"] is True and rig.jobs.get(same_flash["id"])["state"] == "FAILED"
    gate.set()
    assert rig.builder.wait(a["id"], 60)["state"] == "BUILT" and len(rig.calls) == 1
    assert rig.builder.wait(rig.builder.start("adam", env="esp32s3")["id"], 60)["state"] == "BUILT"   # and once it is done another request is accepted


def test_a_retry_of_a_failed_build_is_a_new_job(rig):
    rig.mode = "fail"
    first = build(rig)
    rig.mode = "ok"
    second = build(rig)
    assert first["state"] == "FAILED" and second["state"] == "BUILT" and first["id"] != second["id"]
    assert rig.jobs.get(first["id"])["state"] == "FAILED"                                          # the failed record is history, never reused or rewritten
