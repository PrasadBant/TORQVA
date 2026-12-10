"""Signing, the build worker and the job book of the Firmware Manager. PlatformIO itself is replaced by a fake process that writes a synthetic image carrying the source
fingerprint the build must carry; the timeout and cancellation tests use a real (sleeping) child process so the whole-process-tree kill is exercised. No serial port, no
network, no flashing."""
import base64
import io
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from torqva.device.firmware import builder as builder_mod
from torqva.device.firmware import signing
from torqva.device.firmware.builder import ENVIRONMENTS, BuildError, Builder, build_environment, parse_diagnostics, parse_memory
from torqva.device.firmware.firmware import FirmwareManager
from torqva.device.firmware.jobs import JobBook
from torqva.device.firmware.studio import REPO_FIRMWARE, Studio, compute_src_hash

from test_torqva_firmware import esp_image, keys as _keys  # noqa: F401  (the module-scoped key fixture)

keys = _keys


# ------------------------------------------------------------------------------------------------ signing
def pem(key, password=None):
    enc = serialization.BestAvailableEncryption(password) if password else serialization.NoEncryption()
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, enc)


def fingerprint(key):
    return signing._fingerprint_of_public(key.public_key())


def test_signing_reports_every_state_with_an_actionable_reason_and_never_a_secret(tmp_path, keys):
    good = keys["good"]
    fp = fingerprint(good)
    assert signing.signing_status(fp, {})["state"] == "NOT_CONFIGURED"
    assert signing.signing_status(fp, {"TORQVA_OTA_SIGNING_KEY": str(tmp_path / "missing.pem")})["state"] == "KEY_MISSING"
    plain = tmp_path / "plain.pem"
    plain.write_bytes(pem(good))
    ok = signing.signing_status(fp, {"TORQVA_OTA_SIGNING_KEY": str(plain)})
    assert ok["state"] == "READY" and ok["ready"] and ok["key_fingerprint"] == fp
    enc = tmp_path / "enc.pem"
    enc.write_bytes(pem(good, b"correct horse"))
    need = signing.signing_status(fp, {"TORQVA_OTA_SIGNING_KEY": str(enc)})
    assert need["state"] == "PASSPHRASE_REQUIRED" and "TORQVA_OTA_SIGNING_PASSPHRASE" in need["detail"]
    assert signing.signing_status(fp, {"TORQVA_OTA_SIGNING_KEY": str(enc), "TORQVA_OTA_SIGNING_PASSPHRASE": "wrong"})["state"] == "WRONG_PASSPHRASE"
    assert signing.signing_status(fp, {"TORQVA_OTA_SIGNING_KEY": str(enc), "TORQVA_OTA_SIGNING_PASSPHRASE": "correct horse"})["state"] == "READY"
    pf = tmp_path / "pass.txt"
    pf.write_text("correct horse\r\n", encoding="utf-8")
    assert signing.signing_status(fp, {"TORQVA_OTA_SIGNING_KEY": str(enc), "TORQVA_OTA_SIGNING_PASSPHRASE_FILE": str(pf)})["state"] == "READY"
    other = tmp_path / "other.pem"
    other.write_bytes(pem(keys["other"]))
    assert signing.signing_status(fp, {"TORQVA_OTA_SIGNING_KEY": str(other)})["state"] == "KEY_MISMATCH"             # a key the device does not trust is not "ready"
    junk = tmp_path / "junk.pem"
    junk.write_text("not a key", encoding="utf-8")
    assert signing.signing_status(fp, {"TORQVA_OTA_SIGNING_KEY": str(junk)})["state"] == "KEY_UNUSABLE"
    for st in (need, ok):                                                                                            # no field of any answer carries key material or a passphrase
        text = repr(st)
        assert "PRIVATE" not in text and "correct horse" not in text


def test_a_signature_made_here_verifies_with_the_release_public_key(tmp_path, keys):
    plain = tmp_path / "k.pem"
    plain.write_bytes(pem(keys["good"]))
    fm = FirmwareManager(None, root=str(tmp_path / "fw"), public_key=keys["pub"], base_url="https://ota.bench.lan")
    data = esp_image("4.0.0")
    res = signing.sign_image("4.0.0", data, fm.verifier.fingerprint, {"TORQVA_OTA_SIGNING_KEY": str(plain)})
    assert res["state"] == "READY" and res["signature"]
    rec = fm.upload(data, res["signature"], "tester")
    assert rec["deployable"] is True and rec["checks"]["signature"]["status"] == "VERIFIED"
    nope = signing.sign_image("4.0.0", data, fm.verifier.fingerprint, {})
    assert nope["signature"] == "" and nope["state"] == "NOT_CONFIGURED"                                              # no key: no signature, and the reason is returned


def test_builds_never_receive_signing_credentials_or_any_torqva_setting(monkeypatch):
    for name in ("TORQVA_OTA_SIGNING_KEY", "TORQVA_OTA_SIGNING_PASSPHRASE", "TORQVA_OTA_SIGNING_PASSPHRASE_FILE", "TORQVA_API_TOKEN", "SOME_API_KEY", "MY_SECRET", "GITHUB_TOKEN"):
        monkeypatch.setenv(name, "x")
    env = build_environment()
    assert not [k for k in env if any(w in k.upper() for w in ("SIGNING", "PASSPHRASE", "SECRET", "TOKEN", "API_KEY")) or k.upper().startswith("TORQVA_")]
    assert env["PLATFORMIO_SETTING_ENABLE_TELEMETRY"] == "false" and "PATH" in {k.upper() for k in env}


# ------------------------------------------------------------------------------------------------ parsers
def test_compiler_diagnostics_and_memory_are_parsed_with_project_relative_clickable_paths(tmp_path):
    proj = str(tmp_path / "project")
    lines = [f"{proj}/src/main.cpp:42:13: error: 'foo' was not declared in this scope", f"{proj}/lib/torqva_core/shared/x.h:7:1: warning: unused variable 'y'",
             "RAM:   [==        ]  17.4% (used 57048 bytes from 327680 bytes)", "Flash: [===       ]  30.6% (used 1021553 bytes from 3342336 bytes)"]
    d = parse_diagnostics(lines, proj)
    assert [(x["file"], x["line"], x["col"], x["severity"]) for x in d] == [("src/main.cpp", 42, 13, "error"), ("lib/torqva_core/shared/x.h", 7, 1, "warning")]
    m = parse_memory("\n".join(lines))
    assert m["ram_pct"] == 17.4 and m["flash_used_bytes"] == 1021553 and m["flash_total_bytes"] == 3342336


# ------------------------------------------------------------------------------------------------ the job book
def test_jobs_persist_and_an_unfinished_job_becomes_interrupted_after_a_restart(tmp_path):
    book = JobBook(tmp_path)
    done = book.create("build", "adam", env="x")
    book.stage(done, "BUILT", "ok")
    running = book.create("flash", "adam")
    book.stage(running, "TRANSFERRING", "x", progress=40.0)
    again = JobBook(tmp_path)
    assert again.get(done["id"])["state"] == "BUILT" and again.get(done["id"])["duration_s"] is not None
    assert again.interrupt_orphans() == [running["id"]]
    j = again.get(running["id"])
    assert j["state"] == "INTERRUPTED" and "restarted" in j["detail"] and j["finished_at"]
    assert JobBook(tmp_path).get(running["id"])["state"] == "INTERRUPTED"                                             # and it stays so


def test_a_corrupt_job_file_is_set_aside_not_overwritten(tmp_path):
    (tmp_path / "jobs.json").write_text("{broken", encoding="utf-8")
    book = JobBook(tmp_path)
    assert book.load_problem and list(tmp_path.glob("jobs.json.unreadable-*"))


# ------------------------------------------------------------------------------------------------ the build worker
class FakeProc:
    """A PlatformIO that compiled (or failed to): output lines, an exit code, and optionally the image it leaves behind."""
    def __init__(self, lines, code, write=None):
        self.stdout, self.returncode, self.pid = iter(l + "\n" for l in lines), code, 0
        if write is not None:
            write()

    def wait(self, timeout=None):
        return self.returncode

    def kill(self):
        pass


class Rig:
    """A Builder over the real firmware tree with a fake PlatformIO. ``calls`` records every compile started."""
    def __init__(self, tmp_path, keys, monkeypatch, sign=True):
        self.tmp, self.keys = tmp_path, keys
        monkeypatch.setenv("TORQVA_OTA_PUBLIC_KEY", keys["pub"])
        if sign:
            (tmp_path / "sign.pem").write_bytes(pem(keys["good"]))
            monkeypatch.setenv("TORQVA_OTA_SIGNING_KEY", str(tmp_path / "sign.pem"))
        else:
            monkeypatch.delenv("TORQVA_OTA_SIGNING_KEY", raising=False)
        self.fm = FirmwareManager(None, root=str(tmp_path / "fw"), public_key=keys["pub"], base_url="https://ota.bench.lan")
        self.studio = Studio(tmp_path / "fw" / "studio", REPO_FIRMWARE, keys["pub"])
        self.jobs = JobBook(tmp_path / "fw" / "jobs")
        self.calls = []
        self.mode = "ok"
        self.builder = Builder(self.fm, self.studio, self.jobs, tmp_path / "build", popen=self.popen, runner=self.run)

    def run(self, cmd, **kw):
        if cmd[0] == "docker":
            return SimpleNamespace(returncode=1, stdout="", stderr="Cannot connect to the Docker daemon")
        return SimpleNamespace(returncode=0, stdout="PlatformIO Core, version 6.2.0\n", stderr="")

    def popen(self, cmd, **kw):
        cwd = Path(kw["cwd"])
        env = kw["env"]
        self.calls.append({"cmd": cmd, "env": env, "cwd": cwd})
        flags = env.get("PLATFORMIO_BUILD_FLAGS", "")
        version = flags.split('TORQVA_FW_VERSION=\\"')[1].split('\\"')[0]
        env_name = cmd[cmd.index("-e") + 1]
        out = cwd / ".pio" / "build" / env_name / "firmware.bin"
        if self.mode == "fail":
            return FakeProc(["Compiling .pio/build/x/src/main.cpp.o", f"{cwd}/src/main.cpp:10:5: error: expected ';' before '}}' token", "*** [x] Error 1"], 1)

        if self.mode == "link_fail":
            return FakeProc(LINK_FAILURE_LOG, 1)

        def write():
            out.parent.mkdir(parents=True, exist_ok=True)
            src = compute_src_hash(cwd).encode()
            hash_in_image = src if self.mode != "wrong_hash" else b"0" * 12
            ver = version if self.mode != "wrong_version" else "9.9.9"
            out.write_bytes(esp_image(ver, extra=hash_in_image))
        return FakeProc(["Compiling .pio/build/x/src/main.cpp.o", "Linking .pio/build/x/firmware.elf", "RAM:   [==        ]  17.4% (used 57048 bytes from 327680 bytes)",
                         "Flash: [===       ]  30.6% (used 1021553 bytes from 3342336 bytes)"], 0, write)


@pytest.fixture()
def rig(tmp_path, keys, monkeypatch):
    return Rig(tmp_path, keys, monkeypatch)


def build(rig, **kw):
    j = rig.builder.start("adam", **kw)
    return rig.builder.wait(j["id"], 120)


def test_a_build_compiles_signs_verifies_and_stores_an_immutable_release_with_its_provenance(rig):
    j = build(rig)
    assert j["state"] == "BUILT" and j["error"] is None and j["signing"]["state"] == "READY"
    assert [s["state"] for s in j["stages"]] == ["QUEUED", "SAVING", "COMPILING", "SIGNING", "VERIFYING", "BUILT"]
    rel = j["release"]
    assert rel["deployable"] is True and rel["version"] == "3.3.3" and rel["build_env"] == "esp32s3_uart_wireless"
    stored = rig.fm.release(rel["id"])
    assert stored["source"] == "built" and stored["source_hash"] == j["source_hash"] and stored["workspace_revision"] == 0 and stored["built_by"] == "adam"
    assert stored["checks"]["signature"]["status"] == "VERIFIED"
    assert rig.fm.store.read_image(stored)                                                                              # checksum-verified read of the artifact
    assert j["memory"]["flash_used_bytes"] == 1021553 and j["diagnostics"] == []
    call = rig.calls[0]
    assert call["cmd"][-4:-2] == ["-d", str(call["cwd"])] or "-d" in call["cmd"]
    assert 'TORQVA_FW_VERSION=\\"3.3.3\\"' in call["env"]["PLATFORMIO_BUILD_FLAGS"]
    assert not [k for k in call["env"] if "SIGNING" in k or "PASSPHRASE" in k]                                         # the build never sees the signing credentials


def test_the_same_source_in_the_same_environment_is_reused_not_compiled_or_stored_again(rig):
    first = build(rig)
    second = build(rig)
    assert len(rig.calls) == 1 and second["state"] == "BUILT" and second["release"]["id"] == first["release"]["id"]
    assert len(rig.fm.store.releases) == 1
    rig.studio.save("adam", {"src/helper.cpp": "// changed\n"})
    third = build(rig)
    assert len(rig.calls) == 2 and third["release"]["version"] == "3.3.4" and third["source_hash"] != first["source_hash"]


def test_a_failed_build_registers_no_release_and_reports_the_error_at_file_and_line(rig):
    rig.mode = "fail"
    j = build(rig)
    assert j["state"] == "FAILED" and "BUILD_FAILED" in j["error"] and "src/main.cpp:10" in j["error"]
    assert [(d["file"], d["line"], d["severity"]) for d in j["diagnostics"]] == [("src/main.cpp", 10, "error")]
    assert rig.fm.store.releases == {} and not j.get("release")
    rig.mode = "ok"
    assert build(rig)["state"] == "BUILT"                                                                              # and the next build is unaffected


@pytest.mark.parametrize("mode,code", [("wrong_hash", "SOURCE_MISMATCH"), ("wrong_version", "VERSION_MISMATCH")])
def test_an_image_that_does_not_carry_the_built_source_or_version_is_never_used(rig, mode, code):
    rig.mode = mode
    j = build(rig)
    assert j["state"] == "FAILED" and code in j["error"] and rig.fm.store.releases == {}


def test_without_a_usable_signing_key_the_build_is_stored_not_deployable_and_says_why(tmp_path, keys, monkeypatch):
    r = Rig(tmp_path, keys, monkeypatch, sign=False)
    j = build(r)
    assert j["state"] == "BUILT" and j["release"]["deployable"] is False
    assert j["signing"]["state"] == "NOT_CONFIGURED" and "TORQVA_OTA_SIGNING_KEY" in j["signing"]["detail"]
    assert r.fm.release(j["release"]["id"])["checks"]["signature"]["status"] == "FAILED"


def test_an_identical_request_while_a_build_runs_returns_that_job(rig):
    gate = threading.Event()
    real = rig.popen

    def slow(cmd, **kw):
        gate.wait(10)
        return real(cmd, **kw)
    rig.builder._popen = slow
    a = rig.builder.start("adam")
    b = rig.builder.start("eve")
    assert b["id"] == a["id"] and b["duplicate"] is True
    gate.set()
    assert rig.builder.wait(a["id"], 60)["state"] == "BUILT" and len(rig.calls) == 1


def test_environments_and_versions_are_validated(rig):
    with pytest.raises(BuildError) as e:
        rig.builder.start("adam", env="esp32s3; rm -rf /")
    assert e.value.code == "BAD_ENVIRONMENT"
    with pytest.raises(BuildError) as e:
        rig.builder.start("adam", version="banana")
    assert e.value.code == "BAD_VERSION"
    with pytest.raises(BuildError) as e:
        rig.builder.start("adam", project="elsewhere")
    assert e.value.code == "BAD_PROJECT"
    assert rig.calls == []


def test_the_environment_follows_what_the_board_runs_or_how_it_is_connected(rig):
    assert rig.builder.choose_environment({"profile": "ota_led_bench"})[0] == "esp32s3_ota_led_v112"
    assert rig.builder.choose_environment({"profile": ""}, "esp32s3_wireless")[0] == "esp32s3_wireless"
    env, why = rig.builder.choose_environment({"profile": "", "transport": {"kind": "wifi"}})
    assert env == "esp32s3_uart_wireless" and ENVIRONMENTS[env]["wifi"] and "Wi-Fi" in why


def test_the_experiment_environment_name_is_validated_before_it_reaches_a_shell_command(tmp_path, keys, monkeypatch):
    r = Rig(tmp_path, keys, monkeypatch)
    r.builder.experiment = Studio(tmp_path / "ex", Path(builder_mod.__file__).parent / "templates" / "experiment", None, build_files=("platformio.ini",), trusted_key=False, deps_section=None)
    for bad in ("x; touch /tmp/pwned", "../../escape", "a b", "$(id)", "x`id`", "a" * 41):
        with pytest.raises(BuildError) as e:
            r.builder.start("adam", project="experiment", env=bad, register=False)
        assert e.value.code == "BAD_ENVIRONMENT", bad
    assert r.calls == []


def test_the_experiment_project_is_built_only_in_the_isolated_image(tmp_path, keys, monkeypatch):
    r = Rig(tmp_path, keys, monkeypatch)
    r.builder.experiment = Studio(tmp_path / "ex", Path(builder_mod.__file__).parent / "templates" / "experiment", None, build_files=("platformio.ini",), trusted_key=False, deps_section=None)
    j = r.builder.wait(r.builder.start("adam", project="experiment", register=False)["id"], 60)
    assert j["state"] == "FAILED" and "NO_DOCKER" in j["error"] and "isolated" in j["error"]                          # Docker is not available here: never falls back to the host
    assert r.calls == [] and r.fm.store.releases == {}


def test_a_hung_build_is_stopped_at_the_timeout_and_nothing_is_registered(rig, monkeypatch):
    monkeypatch.setattr(builder_mod, "BUILD_TIMEOUT_S", 1)
    rig.builder._popen = lambda cmd, **kw: subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, cwd=kw["cwd"])
    t0 = time.time()
    j = build(rig)
    assert j["state"] == "FAILED" and "BUILD_TIMEOUT" in j["error"] and time.time() - t0 < 30 and rig.fm.store.releases == {}


def test_a_build_can_be_cancelled_and_its_process_is_killed(rig):
    started = threading.Event()
    procs = []

    def sleeper(cmd, **kw):
        p = subprocess.Popen([sys.executable, "-c", "import time; print('x', flush=True); time.sleep(120)"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, cwd=kw["cwd"])
        procs.append(p)
        started.set()
        return p
    rig.builder._popen = sleeper
    j = rig.builder.start("adam")
    assert started.wait(30)
    rig.builder.cancel(j["id"])
    done = rig.builder.wait(j["id"], 30)
    assert done["state"] == "CANCELLED" and rig.fm.store.releases == {}
    assert procs[0].poll() is not None                                                                                # the child is gone
    with pytest.raises(BuildError) as e:
        rig.builder.cancel(j["id"])
    assert e.value.code == "NOT_CANCELLABLE"


def test_docker_and_platformio_facts_are_reported_not_assumed(rig):
    st = rig.builder.status()
    assert st["torqva"]["available"] and st["torqva"]["version"] == "6.2.0"
    assert st["experiment"]["available"] is False and "Docker" in st["experiment"]["error"]
    assert st["timeout_s"] == builder_mod.BUILD_TIMEOUT_S


# ------------------------------------------------------------------------------------------------ what the Problems panel is told (10 Dec 2026)
# The real output of a build that failed at the LINK step: the only lines in the "file:line:col:" form were two warnings of a third-party library, so the panel showed
# those and no error.
LINK_FAILURE_LOG = [
    "Compiling .pio\\build\\esp32s3_uart_wireless\\lib5db\\OneWire\\OneWire.cpp.o",
    ".pio/libdeps/esp32s3_uart_wireless/OneWire/OneWire.cpp:599:22: warning: extra tokens at end of #undef directive",
    " #  undef noInterrupts() {portMUX_TYPE mux = portMUX_INITIALIZER_UNLOCKED;portENTER_CRITICAL(&mux)",
    ".pio/libdeps/esp32s3_uart_wireless/OneWire/OneWire.cpp:600:20: warning: extra tokens at end of #undef directive",
    "c:/users/vishu/.platformio/packages/toolchain-xtensa-esp32s3/bin/../lib/gcc/xtensa-esp32s3-elf/8.4.0/../../../../xtensa-esp32s3-elf/bin/ld.exe: .pio/build/esp32s3_uart_wireless/libFrameworkArduino.a(main.cpp.o):(.literal._Z8loopTaskPv+0x4): undefined reference to `setup()'",
    "C:/Users/vishu/.platformio/packages/framework-arduinoespressif32/cores/esp32/main.cpp:42: undefined reference to `setup()'",
    "c:/users/vishu/.platformio/packages/toolchain-xtensa-esp32s3/bin/../lib/gcc/xtensa-esp32s3-elf/8.4.0/../../../../xtensa-esp32s3-elf/bin/ld.exe: C:/Users/vishu/.platformio/packages/framework-arduinoespressif32/cores/esp32/main.cpp:48: undefined reference to `loop()'",
    "collect2.exe: error: ld returned 1 exit status",
    "*** [.pio\\build\\esp32s3_uart_wireless\\firmware.elf] Error 1",
]


def test_a_link_failure_is_reported_as_the_error_it_is_and_library_warnings_stay_warnings():
    d = parse_diagnostics(LINK_FAILURE_LOG, "C:/proj")
    assert [(x["severity"], x["origin"]) for x in d] == [("error", "framework"), ("error", "framework"), ("error", "project"), ("warning", "library"), ("warning", "library")]
    assert [x["message"] for x in d[:2]] == ["undefined reference to `setup()'", "undefined reference to `loop()'"]
    assert d[2]["message"] == "linking failed: ld returned 1 exit status"
    assert "src/main.cpp is probably incomplete" in d[0]["hint"]
    assert all(x["origin"] == "library" and x["file"].endswith("OneWire.cpp") for x in d[3:])
    err = builder_mod.first_error(d)
    assert err["severity"] == "error" and "setup()" in err["message"]


def test_an_error_without_a_column_is_an_error_and_a_flood_of_warnings_never_pushes_it_past_the_cap():
    flood = [f"/proj/lib/x/y.cpp:{i}:1: warning: unused variable 'v{i}'" for i in range(150)] + ["/proj/src/main.cpp:94: error: unterminated #elif"]
    d = parse_diagnostics(flood, "/proj")
    assert len(d) == 100 and d[0] == {"file": "src/main.cpp", "line": 94, "col": 1, "severity": "error", "message": "unterminated #elif", "origin": "project"}
    assert sum(1 for x in d if x["severity"] != "warning") == 1


def test_a_failed_build_names_the_actual_error_not_a_library_warning(rig, monkeypatch):
    rig.mode = "link_fail"
    j = build(rig)
    assert j["state"] == "FAILED" and "BUILD_FAILED" in j["error"] and "undefined reference to `setup()'" in j["error"] and "OneWire" not in j["error"]
    assert "probably incomplete" in j["error"]
    assert [x["severity"] for x in j["diagnostics"]][:3] == ["error", "error", "error"] and rig.fm.store.releases == {}


def test_the_code_editor_workflow_save_build_sign_verify_with_one_small_oled_change(rig):
    """Save (complete file, size and hash echoed) -> build workspace holds exactly the saved bytes -> source fingerprint -> build -> signed, verified, deployable release."""
    import hashlib
    text = rig.studio.read("src/main.cpp")["text"]
    edited = text.replace('"TORQVA %s %s"', '"TQ TEST %s %s"')
    assert edited.count("TQ TEST") == 1 and len(edited.encode()) == len(text.encode()) + 1
    saved = rig.studio.save("adam", {"src/main.cpp": edited}, rig.studio.state["revision"], {"src/main.cpp": len(edited.encode())})
    assert saved["changed"] == ["src/main.cpp"] and saved["stored"]["src/main.cpp"]["sha256"] == hashlib.sha256(edited.encode()).hexdigest()
    j = build(rig)
    assert j["state"] == "BUILT" and j["snapshot"]["changed"] == ["src/main.cpp"] and j["snapshot"]["revision"] == saved["revision"]
    ws = rig.calls[0]["cwd"]
    assert (ws / "src" / "main.cpp").read_bytes() == edited.encode()                                                    # the build workspace holds exactly what was saved
    assert j["source_hash"] == compute_src_hash(ws)
    other = {p.relative_to(ws).as_posix() for p in (ws / "src").rglob("*.cpp")} - {"src/main.cpp"}
    for rel in other:                                                                                                   # every other file is the repository's, untouched
        assert (ws / rel).read_bytes().replace(b"\r\n", b"\n") == (REPO_FIRMWARE / rel).read_bytes().replace(b"\r\n", b"\n")
    rel = rig.fm.release(j["release"]["id"])
    assert rel["deployable"] is True and rel["checks"]["signature"]["status"] == "VERIFIED" and rel["source_hash"] == j["source_hash"]
    assert "src/new_file.cpp" not in {p.relative_to(ws).as_posix() for p in ws.rglob("*.cpp")}                           # the editor's input placeholder is never a file


# ------------------------------------------------------------------------------------------------ the environment follows what the board has
EDGE_BOARD = {"profile": "", "transport": {"kind": "wifi"}, "capabilities": {"edge_ai": True, "wifi": True}}


def test_a_board_that_runs_the_edge_model_is_offered_the_edge_ai_environment_with_the_reason(rig):
    env, why = rig.builder.choose_environment(EDGE_BOARD, "")
    assert env == "esp32s3_uart_wireless_edge_ai" and "Edge AI" in why and "Wi-Fi" in why
    assert rig.builder.choose_environment(EDGE_BOARD, "esp32s3_uart_wireless")[0] == "esp32s3_uart_wireless_edge_ai"       # an installed non-edge record does not outvote the board
    assert rig.builder.choose_environment(EDGE_BOARD, "esp32s3_uart_wireless_edge_ai")[1] == "the environment the installed firmware was built with"
    assert rig.builder.choose_environment({"profile": "", "transport": {"kind": "usb"}, "capabilities": {"edge_ai": True, "wifi": False}}, "esp32s3_uart")[0] == "esp32s3_uart_wireless_edge_ai"


def test_an_unknown_edge_state_follows_the_installed_record_and_never_drops_the_model(rig):
    fresh_boot = {"profile": "", "transport": {"kind": "wifi"}, "capabilities": {"edge_ai": None, "wifi": True}}
    assert rig.builder.choose_environment(fresh_boot, "esp32s3_uart_wireless_edge_ai")[0] == "esp32s3_uart_wireless_edge_ai"
    assert rig.builder.choose_environment(fresh_boot, "")[0] == "esp32s3_uart_wireless"                                    # nothing shows the model: the plain default


def test_the_features_a_build_would_remove_are_named_and_nothing_is_named_for_a_matching_build(rig):
    assert rig.builder.feature_loss("esp32s3_uart_wireless", EDGE_BOARD) == ["the on-device Edge Neural AI model"]
    assert rig.builder.feature_loss("esp32s3_uart", EDGE_BOARD) == ["the on-device Edge Neural AI model", "the Wi-Fi link (and with it wireless OTA and gateway rediscovery)"]
    assert rig.builder.feature_loss("esp32s3_uart_wireless_edge_ai", EDGE_BOARD) == []
    assert rig.builder.feature_loss("esp32s3_ota_led_v112", EDGE_BOARD)[-1].startswith("all motor-controller firmware")
    assert rig.builder.feature_loss("esp32s3_uart", {"capabilities": {"edge_ai": None, "wifi": False}}) == []
