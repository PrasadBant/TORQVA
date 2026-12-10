"""The Firmware Manager's Code Editor workspace (studio.py): an overlay on the real firmware tree, never a second copy of the repository, never a write into git.
No serial port, no network, no PlatformIO run: only the workspace logic."""
import json
import os
from pathlib import Path

import pytest

from torqva.device.firmware.studio import (REPO_FIRMWARE, Studio, StudioError, compute_src_hash, extend_lib_deps, safe_rel_path, source_problems, validate_deps, validate_flags)

TEMPLATE = Path(__file__).resolve().parents[1] / "torqva" / "device" / "firmware" / "templates" / "experiment"


@pytest.fixture()
def studio(tmp_path):
    return Studio(tmp_path / "ws", REPO_FIRMWARE, None)


def paths(tree):
    return {f["path"]: f for f in tree["files"]}


def test_the_explorer_shows_the_real_firmware_tree_and_only_device_sources_are_editable(studio):
    t = studio.tree()
    p = paths(t)
    assert "src/main.cpp" in p and p["src/main.cpp"]["editable"] is True
    assert any(k.startswith("lib/torqva_core/") for k in p)
    assert any(k.startswith("test/") for k in p) and all(not f["editable"] for k in p if k.startswith("test/") for f in [p[k]])     # host tests are shown, never built into the image
    assert "platformio.ini" not in p and "platformio.ini" in t["build_files"]                                                       # the build configuration is the repository's own
    assert "src/ota_pubkey.h" not in p                                                                                              # generated from the trusted key, not source
    assert t["revision"] == 0 and t["changed"] == []


def test_a_save_is_an_overlay_the_repository_is_untouched_and_a_stale_revision_is_refused(studio):
    repo_text = (REPO_FIRMWARE / "src" / "main.cpp").read_text(encoding="utf-8").replace("\r\n", "\n")
    out = studio.save("adam", {"src/main.cpp": repo_text + "\n// edited\n"})
    assert out["revision"] == 1 and out["changed"] == ["src/main.cpp"]
    assert studio.read("src/main.cpp")["origin"] == "workspace" and studio.read("src/main.cpp")["text"].endswith("// edited\n")
    assert (REPO_FIRMWARE / "src" / "main.cpp").read_text(encoding="utf-8").replace("\r\n", "\n") == repo_text          # git working tree never written
    with pytest.raises(StudioError) as e:
        studio.save("eve", {"src/main.cpp": "// another tab\n"}, expect_revision=0)
    assert e.value.code == "STALE_REVISION" and e.value.status == 409
    assert studio.tree()["revision"] == 1                                                                                # refused, never merged
    studio.save("adam", {"src/main.cpp": repo_text})                                                                     # editing back to the repository text is no overlay at all
    assert studio.tree()["changed"] == []


@pytest.mark.parametrize("path,text,code", [
    ("platformio.ini", "x", "READ_ONLY"),
    ("test/test_ota/test_main.cpp", "x", "READ_ONLY"),
    ("src/new.py", "x", "UNSUPPORTED_FILE"),
    ("../etc/passwd", "x", "BAD_PATH"),
    ("src/../../x.cpp", "x", "BAD_PATH"),
    ("/abs/x.cpp", "x", "BAD_PATH"),
    ("src/a.cpp", '#include "/etc/passwd"\n', "SOURCE_POLICY"),
    ("src/a.cpp", '#include "../../../outside.h"\n', "SOURCE_POLICY"),
    ("src/a.cpp", '__asm__(".incbin \\"secret\\"");\n', "SOURCE_POLICY"),
])
def test_unsafe_or_unsupported_saves_are_refused_with_a_reason(studio, path, text, code):
    with pytest.raises(StudioError) as e:
        studio.save("adam", {path: text})
    assert e.value.code == code
    assert studio.tree()["revision"] == 0                                                                                # nothing partially applied


def test_a_file_over_the_size_limit_is_refused(studio):
    with pytest.raises(StudioError) as e:
        studio.save("adam", {"src/a.cpp": "x" * (600 * 1024)})
    assert e.value.code == "FILE_TOO_LARGE" and e.value.status == 413


def test_includes_that_stay_inside_the_project_are_allowed(studio):
    assert source_problems("src/sub/a.cpp", '#include "../../lib/torqva_core/x.h"\n#include <Arduino.h>\n') == []
    assert source_problems("src/a.cpp", '#include "../../lib/torqva_core/x.h"\n')                                       # from src/ that leaves the firmware folder
    assert source_problems("src/sub/a.cpp", '#include "../b.h"\n') == []
    assert source_problems("src/a.cpp", '#include <../a.h>\n')                                                           # climbing out of an include path


def test_main_cpp_cannot_be_deleted_and_new_files_deleted_again_leave_no_trace(studio):
    studio.save("adam", {"src/helper.cpp": "// helper\n"})
    assert "src/helper.cpp" in paths(studio.tree())
    studio.save("adam", {"src/helper.cpp": None})
    assert "src/helper.cpp" not in paths(studio.tree())
    with pytest.raises(StudioError) as e:
        studio.save("adam", {"src/main.cpp": None})
    assert e.value.code == "REQUIRED_FILE"


def test_the_workspace_and_its_revision_log_survive_a_restart(tmp_path):
    a = Studio(tmp_path / "ws", REPO_FIRMWARE, None)
    a.save("adam", {"src/helper.cpp": "// helper\n"})
    a.set_config("adam", ["bblanchon/ArduinoJson@^7.0.0"], ["-DMY_FLAG=3"])
    b = Studio(tmp_path / "ws", REPO_FIRMWARE, None)
    assert b.read("src/helper.cpp")["text"] == "// helper\n" and b.tree()["deps"] == ["bblanchon/ArduinoJson@^7.0.0"] and b.tree()["flags"] == ["-DMY_FLAG=3"]
    log = b.revisions()
    assert [x["by"] for x in log] == ["adam", "adam"] and log[0]["revision"] == 2 and "platformio configuration" in log[0]["paths"]


def test_a_corrupt_workspace_file_is_set_aside_not_overwritten_and_the_repository_is_shown(tmp_path):
    (tmp_path / "ws").mkdir()
    (tmp_path / "ws" / "workspace.json").write_text("{not json", encoding="utf-8")
    s = Studio(tmp_path / "ws", REPO_FIRMWARE, None)
    assert s.load_problem and "set aside" in s.load_problem
    assert list((tmp_path / "ws").glob("workspace.json.unreadable-*")) and s.tree()["changed"] == []


def test_dependencies_are_registry_specs_only_and_definitions_cannot_override_identity(studio):
    assert validate_deps(["bblanchon/ArduinoJson@^7.0.0", "adafruit/Adafruit BusIO"[:0] or "adafruit/Adafruit_BusIO"]) == ["bblanchon/ArduinoJson@^7.0.0", "adafruit/Adafruit_BusIO"]
    for bad in ("https://example.com/x.zip", "git+https://github.com/a/b", "file:///c/x", "../local", "a b/c", "x"):
        with pytest.raises(StudioError) as e:
            validate_deps([bad])
        assert e.value.code == "BAD_DEPENDENCY", bad
    assert validate_flags(["-DMY_FLAG=3", '-DNAME=\\"abc\\"']) == ["-DMY_FLAG=3", '-DNAME=\\"abc\\"']
    for bad in ("-O3", "-DTORQVA_FW_VERSION=\\\"9.9.9\\\"", "-DTORQVA_SRC_HASH=abc", "-DTORQVA_OTA_LED_BENCH=1", "-DTORQVA_CONTROL_ENABLED=1", "-DTORQVA_TRANSPORT_SECURED=0", "-I/etc", "-Wl,--defsym=x=1", "-DX=$(whoami)"):
        with pytest.raises(StudioError):
            validate_flags([bad])


def test_declared_libraries_extend_the_lib_deps_block_without_dropping_the_repository_ones():
    ini = "[env:esp32s3]\nplatform = x\nlib_deps =\n    a/b@1\n    c/d@2\nbuild_flags = -DX\n\n[env:other]\nlib_deps =\n    z/z\n"
    out = extend_lib_deps(ini, ["e/f@^3"])
    assert out.index("a/b@1") < out.index("c/d@2") < out.index("e/f@^3") < out.index("build_flags")
    assert out.count("e/f@^3") == 1 and out.split("[env:other]")[1].count("e/f") == 0
    with pytest.raises(StudioError):
        extend_lib_deps(ini, ["e/f"], "env:missing")


def test_a_snapshot_is_immutable_and_carries_exactly_what_the_build_uses(tmp_path, studio):
    studio.save("adam", {"src/helper.cpp": "// v1\n"})
    snap = studio.snapshot()
    studio.save("adam", {"src/helper.cpp": "// v2\n"})                                                                   # a save after the snapshot never changes it
    assert snap["files"]["src/helper.cpp"] == b"// v1\n" and snap["revision"] == 1 and snap["changed"] == ["src/helper.cpp"]
    assert "platformio.ini" in snap["files"] and "tools/src_hash.py" in snap["files"] and not any(k.startswith("test/") for k in snap["files"])
    assert studio.snapshot()["overlay"] != snap["overlay"]


def test_the_trusted_public_key_header_is_generated_into_the_snapshot_never_the_private_key(tmp_path):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    key = ec.generate_private_key(ec.SECP256R1())
    pub = tmp_path / "pub.pem"
    pub.write_bytes(key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
    snap = Studio(tmp_path / "ws", REPO_FIRMWARE, str(pub)).snapshot()
    assert snap["trusted_key_header"] is True and b"PRIVATE" not in snap["files"]["src/ota_pubkey.h"]


def test_materialising_twice_rewrites_nothing_so_the_second_build_is_incremental(tmp_path, studio):
    snap = studio.snapshot()
    proj = tmp_path / "proj"
    first = Studio.materialise(proj, snap)
    stamp = (proj / "src" / "main.cpp").stat().st_mtime_ns
    second = Studio.materialise(proj, snap)
    assert first[0] > 0 and second == (0, 0) and (proj / "src" / "main.cpp").stat().st_mtime_ns == stamp
    studio.save("adam", {"src/helper.cpp": "// new\n"})
    third = Studio.materialise(proj, studio.snapshot())
    assert third == (1, 0)
    studio.save("adam", {"src/helper.cpp": None})
    assert Studio.materialise(proj, studio.snapshot()) == (0, 1) and not (proj / "src" / "helper.cpp").exists()           # a removed source leaves the build too


def test_the_source_fingerprint_is_the_firmwares_own_and_changes_with_the_source(tmp_path, studio):
    proj = tmp_path / "proj"
    Studio.materialise(proj, studio.snapshot())
    h1 = compute_src_hash(proj)
    assert len(h1) == 12 and all(c in "0123456789abcdef" for c in h1)
    studio.save("adam", {"src/helper.cpp": "// change\n"})
    Studio.materialise(proj, studio.snapshot())
    h2 = compute_src_hash(proj)
    assert h2 != h1
    studio.save("adam", {"src/helper.cpp": None})
    Studio.materialise(proj, studio.snapshot())
    assert compute_src_hash(proj) == h1                                                                                  # identical source, identical fingerprint


def test_the_experiment_project_is_separate_has_no_motor_firmware_and_no_trusted_key(tmp_path):
    ex = Studio(tmp_path / "ex", TEMPLATE, None, build_files=("platformio.ini",), trusted_key=False, deps_section=None)
    p = paths(ex.tree())
    assert set(p) == {"src/main.cpp"} and "TORQVA" not in ex.read("src/main.cpp")["text"].upper().replace("TORQVA MOTOR FIRMWARE", "")
    snap = ex.snapshot()
    assert "src/ota_pubkey.h" not in snap["files"] and snap["trusted_key_header"] is False and b"esp32-s3-devkitc-1" in snap["files"]["platformio.ini"]
    ex.set_config("adam", ["bblanchon/ArduinoJson@^7.0.0"], [])
    with pytest.raises(StudioError) as e:
        ex.snapshot()
    assert e.value.code == "NO_DEPENDENCIES"
    assert not (tmp_path / "ex" / "src").exists()                                                                        # the template folder is never copied into the workspace


def test_safe_paths():
    assert safe_rel_path("src/a/b.cpp") == "src/a/b.cpp"
    for bad in ("", "..", "src/../..", "src//x", "C:\\x.cpp", "src/x\0.cpp", "src/.hidden/x.cpp"):
        with pytest.raises(StudioError):
            safe_rel_path(bad)


# ------------------------------------------------------------------------------------------------ a file must never be saved incomplete
def test_a_large_real_source_file_is_saved_and_read_back_byte_for_byte_with_its_size_and_hash(studio):
    import hashlib
    text = studio.read("src/main.cpp")["text"]
    assert len(text.encode()) > 40_000                                                      # the real board entry point, not a toy
    edited = text.replace('"TORQVA %s %s"', '"TQ TEST %s %s"')
    assert edited != text and edited.count("\n") == text.count("\n")
    out = studio.save("adam", {"src/main.cpp": edited}, studio.state["revision"], {"src/main.cpp": len(edited.encode())})
    assert studio.read("src/main.cpp")["text"] == edited
    assert out["stored"]["src/main.cpp"] == {"bytes": len(edited.encode()), "lines": edited.count("\n") + 1, "sha256": hashlib.sha256(edited.encode()).hexdigest()}      # the stored identity gained `lines`
    assert out["changed"] == ["src/main.cpp"]
    assert studio.read("src/main.cpp")["origin"] == "workspace"


def test_a_file_that_arrives_with_another_length_than_the_sender_holds_is_refused_and_nothing_is_saved(studio):
    text = studio.read("src/main.cpp")["text"]
    rev = studio.state["revision"]
    with pytest.raises(StudioError) as e:
        studio.save("adam", {"src/main.cpp": text[:9000]}, rev, {"src/main.cpp": len(text.encode())})
    assert e.value.code == "INCOMPLETE_TRANSFER" and studio.state["revision"] == rev and studio.state["files"] == {}


def test_a_save_that_cuts_a_large_file_to_under_half_is_refused_until_the_operator_confirms_it(studio):
    text = studio.read("src/main.cpp")["text"]
    cut = text[: len(text) // 8]                                                            # what a cut-off editor buffer looks like: a clean prefix
    with pytest.raises(StudioError) as e:
        studio.save("adam", {"src/main.cpp": cut}, studio.state["revision"])
    assert e.value.code == "LARGE_SHRINK" and e.value.status == 409 and studio.state["files"] == {}
    studio.save("adam", {"src/main.cpp": cut}, studio.state["revision"], None, ["src/main.cpp"])       # a deliberate large deletion is still possible
    assert studio.read("src/main.cpp")["text"] == cut


def test_ordinary_edits_and_small_files_are_not_held_back_by_the_shrink_check(studio):
    text = studio.read("src/main.cpp")["text"]
    studio.save("adam", {"src/main.cpp": text[: int(len(text) * 0.6)]}, studio.state["revision"])      # 40 % smaller is a normal edit
    studio.save("adam", {"src/tiny.cpp": "// a\n" * 100}, studio.state["revision"])
    studio.save("adam", {"src/tiny.cpp": "// a\n"}, studio.state["revision"])                          # small files may shrink freely
