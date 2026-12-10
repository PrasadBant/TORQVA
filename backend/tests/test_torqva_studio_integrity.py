"""Code Editor source integrity: what is saved is what comes back, byte for byte, and a revision keeps its CONTENT.

Covers the whole save path of the Studio workspace (studio.py, source_integrity.py): UTF-8, line endings, BOM, NUL, size limits, atomic all-or-nothing saves, the
bytes/lines/sha256 identity checks, stale revisions for save / reset / config / restore, serialised concurrent saves, restart persistence, crash safety, revision snapshots
(list, show, file, diff, restore) and corrupt or missing snapshots. No serial port, no network, no PlatformIO: only the workspace logic and its HTTP routes."""
import hashlib
import json
import threading

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from torqva.access.auth import TokenAuth
from torqva.api.routes import create_router, install_error_handlers
from torqva.device.firmware import studio as studio_mod
from torqva.device.firmware.source_integrity import normalise_text, prepare_text, text_stats, unified_diff
from torqva.device.firmware.studio import MAX_FILE_BYTES, MAX_OVERLAY_FILES, REPO_FIRMWARE, Studio, StudioError
from torqva.service import SimulationService
from test_torqva_p16_serial import ENTRIES, H


@pytest.fixture()
def studio(tmp_path):
    return Studio(tmp_path / "ws", REPO_FIRMWARE, None)


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def code_of(fn, *a, **kw):
    with pytest.raises(StudioError) as e:
        fn(*a, **kw)
    return e.value


def main_text(studio):
    return studio.read("src/main.cpp")["text"]


# ------------------------------------------------------------------------------------------------ the identity of a text
def test_the_identity_of_a_text_is_bytes_lines_and_sha256_of_its_lf_form():
    assert text_stats("") == {"bytes": 0, "lines": 1, "sha256": sha("")}
    assert text_stats("a\n")["lines"] == 2 and text_stats("a\nb")["lines"] == 2 and text_stats("a\n\n")["lines"] == 3
    assert text_stats("é\U0001F600")["bytes"] == 2 + 4
    assert normalise_text("a\r\nb\rc\n") == "a\nb\nc\n" and normalise_text(normalise_text("a\r\r\nb")) == normalise_text("a\r\r\nb")
    assert prepare_text("﻿a\r\nb") == ("a\nb", True, True) and prepare_text("a\n") == ("a\n", False, False)


def test_a_difference_in_the_final_newline_alone_is_a_change_in_a_diff():
    assert unified_diff("a\n", "a", "x", "y")["status"] == "changed" and unified_diff("a\n", "a\n", "x", "y")["status"] == "same"


def test_read_returns_the_identity_of_the_text(studio):
    r = studio.read("src/main.cpp")
    assert (r["bytes"], r["lines"], r["sha256"]) == (len(r["text"].encode()), r["text"].count("\n") + 1, sha(r["text"]))
    assert studio.read("platformio.ini")["sha256"] == sha(studio.read("platformio.ini")["text"])         # a build file too


# ------------------------------------------------------------------------------------------------ a real 60 kB file, three line-ending variants
@pytest.mark.parametrize("eol", ["\n", "\r\n", "\r"])
def test_a_real_main_cpp_round_trips_with_every_line_ending_and_the_numbers_agree(studio, eol):
    lf = main_text(studio)
    assert len(lf.encode()) > 40_000
    edited_lf = lf.replace('"TORQVA %s %s"', '"TQ TEST %s %s"') + "// é ✓ \U0001F680 end\n"
    sent = edited_lf.replace("\n", eol)
    want = text_stats(edited_lf)
    out = studio.save("adam", {"src/main.cpp": sent}, studio.state["revision"], {"src/main.cpp": want["bytes"]}, None, {"src/main.cpp": want["lines"]}, {"src/main.cpp": want["sha256"]})
    assert out["stored"]["src/main.cpp"] == want                                                          # stored identity is that of the LF text
    assert out["eol_converted"] == ([] if eol == "\n" else ["src/main.cpp"])
    back = studio.read("src/main.cpp")
    assert back["text"] == edited_lf and (back["bytes"], back["lines"], back["sha256"]) == (want["bytes"], want["lines"], want["sha256"])
    assert "\r" not in back["text"]
    assert Studio(studio.root, REPO_FIRMWARE, None).read("src/main.cpp")["sha256"] == want["sha256"]    # and after a restart


def test_line_counts_are_the_same_for_lf_crlf_and_lone_cr_input(studio):
    counts = set()
    for i, eol in enumerate(("\n", "\r\n", "\r")):
        text = f"// a{eol}// b{eol}{eol}int x;{eol}"
        counts.add(studio.save("adam", {f"src/e{i}.cpp": text})["stored"][f"src/e{i}.cpp"]["lines"])
    assert counts == {5}


# ------------------------------------------------------------------------------------------------ mismatches: nothing saved, all or none
@pytest.mark.parametrize("which", ["bytes", "lines", "sha"])
def test_any_announced_value_that_differs_refuses_the_whole_save_and_changes_nothing(studio, which):
    rev = studio.state["revision"]
    good = "// ok\nint a;\n"
    bad = main_text(studio)[:9000]
    kw = {"expect_bytes": {"src/main.cpp": text_stats(bad)["bytes"]}, "expect_lines": {"src/main.cpp": text_stats(bad)["lines"]}, "expect_sha256": {"src/main.cpp": sha(bad)}}
    kw[{"bytes": "expect_bytes", "lines": "expect_lines", "sha": "expect_sha256"}[which]] = {"src/main.cpp": {"bytes": 1, "lines": 1, "sha": "0" * 64}[which]}
    e = code_of(studio.save, "adam", {"src/new_ok.cpp": good, "src/main.cpp": bad}, rev, allow_shrink=["src/main.cpp"], **kw)
    assert e.code == "INCOMPLETE_TRANSFER" and e.status == 422
    assert studio.state["revision"] == rev and studio.state["files"] == {} and not list((studio.root / "revisions").glob("rev-*.json"))      # the good file was not saved either
    assert "src/new_ok.cpp" not in {f["path"] for f in studio.tree()["files"]}


def test_expectations_may_be_keyed_by_the_normalised_path_and_are_checked_on_the_normalised_text(studio):
    text = "// x\r\nint y;\r\n"
    norm = normalise_text(text)
    studio.save("adam", {"src\\x.cpp": text}, expect_bytes={"src/x.cpp": len(norm.encode())}, expect_sha256={"src/x.cpp": sha(norm)})
    e = code_of(studio.save, "adam", {"src/y.cpp": text}, expect_bytes={"src/y.cpp": len(text.encode())})                      # the CRLF byte count is NOT the stored text
    assert e.code == "INCOMPLETE_TRANSFER"


def test_duplicate_paths_in_one_save_are_refused(studio):
    assert code_of(studio.save, "adam", {"src/a.cpp": "a", "src\\a.cpp": "b"}).code == "DUPLICATE_PATH"
    assert studio.state["revision"] == 0


# ------------------------------------------------------------------------------------------------ the content rules
def test_non_ascii_comments_and_emoji_are_preserved_exactly(studio):
    text = "// café üñî 中文 \U0001F680 →\nint x = 1;\n"
    out = studio.save("adam", {"src/u.cpp": text})
    assert out["stored"]["src/u.cpp"] == text_stats(text) and studio.read("src/u.cpp")["text"] == text
    assert json.loads((studio.root / "workspace.json").read_text(encoding="utf-8"))["files"]["src/u.cpp"] == text


def test_a_utf8_bom_is_stored_without_the_bom_and_the_reply_says_so(studio):
    out = studio.save("adam", {"src/b.cpp": "﻿int a;\n"})
    assert out["bom_stripped"] == ["src/b.cpp"] and any("byte order mark" in w for w in out["warnings"])
    assert studio.read("src/b.cpp")["text"] == "int a;\n" and out["stored"]["src/b.cpp"]["bytes"] == 7
    ok = studio.save("adam", {"src/c.cpp": "﻿int a;\n"}, expect_bytes={"src/c.cpp": 10})                                  # a sender that counted the BOM it sent is not corrupted
    assert ok["bom_stripped"] == ["src/c.cpp"]


def test_nul_bytes_and_lone_surrogates_are_refused(studio):
    e = code_of(studio.save, "adam", {"src/n.cpp": "int a;\x00\n"})
    assert e.code == "BINARY_CONTENT" and e.status == 422
    e = code_of(studio.save, "adam", {"src/s.cpp": "// \ud800 broken\n"})
    assert e.code == "INVALID_TEXT" and e.status == 422
    assert studio.state["revision"] == 0 and studio.state["files"] == {}


@pytest.mark.parametrize("text", ["a", "a\n", "a\n\n", "\n", "a\n\n\n"])
def test_the_trailing_newline_is_preserved_exactly(studio, text):
    studio.save("adam", {"src/t.cpp": text})
    assert studio.read("src/t.cpp")["text"] == text


def test_an_empty_new_file_is_allowed_and_an_empty_large_existing_file_needs_confirmation(studio):
    out = studio.save("adam", {"src/empty.cpp": ""})
    assert out["stored"]["src/empty.cpp"] == {"bytes": 0, "lines": 1, "sha256": sha("")} and studio.read("src/empty.cpp")["text"] == ""
    assert code_of(studio.save, "adam", {"src/main.cpp": ""}).code == "LARGE_SHRINK"


def test_the_size_limit_is_512_kib_of_stored_text(studio):
    studio.save("adam", {"src/limit.cpp": "a" * MAX_FILE_BYTES})
    e = code_of(studio.save, "adam", {"src/limit2.cpp": "a" * (MAX_FILE_BYTES + 1)})
    assert e.code == "FILE_TOO_LARGE" and e.status == 413
    studio.save("adam", {"src/crlf.cpp": "a\r\n" * 150_000})                                                                    # 450 kB sent, 300 kB stored
    assert len(studio.read("src/crlf.cpp")["text"].encode()) == 300_000


def test_the_number_of_modified_or_new_files_is_limited_and_a_refused_save_stores_nothing(studio):
    studio.save("adam", {f"src/f{i}.cpp": f"// {i}\n" for i in range(MAX_OVERLAY_FILES)})
    rev = studio.state["revision"]
    assert code_of(studio.save, "adam", {"src/one_too_many.cpp": "// x\n"}).code == "TOO_MANY_FILES"
    assert studio.state["revision"] == rev and len(studio.state["files"]) == MAX_OVERLAY_FILES


# ------------------------------------------------------------------------------------------------ create / delete / read-only / reset
def test_deleting_a_repository_file_records_a_deletion_and_deleting_a_new_file_leaves_no_trace(studio):
    victim = next(f["path"] for f in studio.tree()["files"] if f["editable"] and f["path"] != "src/main.cpp" and f["path"].endswith((".h", ".cpp")))
    studio.save("adam", {victim: None})
    assert studio.state["files"] == {victim: None} and {f["path"]: f for f in studio.tree()["files"]}[victim]["state"] == "deleted"
    assert code_of(studio.read, victim).code == "NO_SUCH_FILE"
    studio.reset("adam", victim)                                                                                                # reset brings the repository file back
    assert studio.state["files"] == {} and studio.read(victim)["origin"] == "repository"
    studio.save("adam", {"src/tmp_new.cpp": "// n\n"})
    studio.save("adam", {"src/tmp_new.cpp": None})
    studio.save("adam", {"src/never_existed.cpp": None})
    assert studio.state["files"] == {} and studio.tree()["changed"] == []


def test_main_cpp_cannot_be_deleted_even_when_modified(studio):
    studio.save("adam", {"src/main.cpp": main_text(studio) + "// x\n"})
    assert code_of(studio.save, "adam", {"src/main.cpp": None}).code == "REQUIRED_FILE"


@pytest.mark.parametrize("path", ["test/test_ota/test_main.cpp", "platformio.ini", "tools/src_hash.py", "src/ota_pubkey.h"])
def test_read_only_roots_cannot_be_saved_or_deleted(studio, path):
    assert code_of(studio.save, "adam", {path: "x"}).code in ("READ_ONLY", "UNSUPPORTED_FILE")
    assert code_of(studio.save, "adam", {path: None}).code in ("READ_ONLY", "UNSUPPORTED_FILE")
    assert studio.state["revision"] == 0


def test_a_save_that_equals_the_repository_still_reports_its_stored_identity(studio):
    repo = main_text(studio)
    out = studio.save("adam", {"src/main.cpp": repo + "\n"})
    out = studio.save("adam", {"src/main.cpp": repo})
    assert out["stored"]["src/main.cpp"] == text_stats(repo) and studio.state["files"] == {}


def test_reset_to_the_repository_and_stale_revisions(studio):
    repo = main_text(studio)
    studio.save("adam", {"src/main.cpp": repo + "// x\n"})
    assert code_of(studio.reset, "adam", "src/main.cpp", expect_revision=0).code == "STALE_REVISION"
    assert studio.state["files"]
    assert studio.reset("adam", "src/main.cpp", expect_revision=1)["revision"] == 2 and main_text(studio) == repo
    assert code_of(studio.reset, "adam", "src/main.cpp").code == "NOT_MODIFIED"
    assert code_of(studio.set_config, "adam", ["a/b"], [], expect_revision=0).code == "STALE_REVISION"
    assert studio.set_config("adam", ["a/b"], [], expect_revision=2)["revision"] == 3


# ------------------------------------------------------------------------------------------------ concurrency, restart, crash safety
def test_concurrent_saves_with_the_same_expected_revision_exactly_one_wins(studio):
    for round_ in range(8):
        rev = studio.state["revision"]
        results = []
        barrier = threading.Barrier(2)

        def go(name):
            barrier.wait()
            try:
                studio.save(name, {f"src/race_{name}.cpp": f"// {name} {round_}\n"}, expect_revision=rev)
                results.append("ok")
            except StudioError as e:
                results.append(e.code)
        ts = [threading.Thread(target=go, args=(n,)) for n in ("a", "b")]
        [t.start() for t in ts]
        [t.join() for t in ts]
        assert sorted(results) == ["STALE_REVISION", "ok"]
        assert studio.state["revision"] == rev + 1                                                                              # no lost update, no double revision
    assert len(list((studio.root / "revisions").glob("rev-*.json"))) == 8


def test_many_threads_saving_without_an_expectation_all_land_with_distinct_revisions(studio):
    ts = [threading.Thread(target=lambda i=i: studio.save("adam", {f"src/m{i}.cpp": f"// {i}\n"})) for i in range(12)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert studio.state["revision"] == 12 and sorted(e["revision"] for e in studio.state["log"]) == list(range(1, 13)) and len(studio.state["files"]) == 12


def test_workspace_and_revisions_survive_a_restart(tmp_path):
    a = Studio(tmp_path / "ws", REPO_FIRMWARE, None)
    a.save("adam", {"src/helper.cpp": "// one\n"})
    a.save("adam", {"src/helper.cpp": "// two\n"})
    a.set_config("adam", ["bblanchon/ArduinoJson@^7.0.0"], ["-DX=1"])
    b = Studio(tmp_path / "ws", REPO_FIRMWARE, None)
    assert b.state["revision"] == 3 and [r["restorable"] for r in b.revisions()] == [True, True, True]
    assert b.revision_file(1, "src/helper.cpp")["text"] == "// one\n" and b.revision(3)["deps"] == ["bblanchon/ArduinoJson@^7.0.0"]
    assert b.restore("adam", 1, expect_revision=3)["revision"] == 4 and b.read("src/helper.cpp")["text"] == "// one\n" and b.tree()["deps"] == []


def test_a_leftover_temp_file_is_ignored_and_removed_and_never_read_as_a_revision(tmp_path):
    a = Studio(tmp_path / "ws", REPO_FIRMWARE, None)
    a.save("adam", {"src/h.cpp": "// h\n"})
    (tmp_path / "ws" / ".workspace.json.dead.tmp").write_bytes(b"{half")
    (tmp_path / "ws" / "revisions" / ".rev-000002.json.dead.tmp").write_bytes(b"{half")
    b = Studio(tmp_path / "ws", REPO_FIRMWARE, None)
    assert b.load_problem == "" and b.state["revision"] == 1 and b.revisions()[0]["restorable"]
    assert not list((tmp_path / "ws").glob(".*.tmp")) and not list((tmp_path / "ws" / "revisions").glob(".*.tmp"))


def test_a_failed_write_leaves_the_workspace_exactly_as_it_was(studio, monkeypatch):
    studio.save("adam", {"src/h.cpp": "// h\n"})
    before = json.dumps(studio.state, sort_keys=True)
    monkeypatch.setattr(Studio, "_persist", lambda self, state: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        studio.save("adam", {"src/h.cpp": "// changed\n"})
    with pytest.raises(OSError):
        studio.set_config("adam", ["a/b"], [])
    assert json.dumps(studio.state, sort_keys=True) == before
    assert [p.name for p in (studio.root / "revisions").glob("rev-*.json")] == ["rev-000001.json"]                             # no snapshot of a change that did not happen
    monkeypatch.undo()
    assert studio.save("adam", {"src/h.cpp": "// changed\n"})["revision"] == 2                                                  # no revision gap


def test_snapshots_of_a_workspace_that_was_set_aside_are_not_mixed_into_the_new_one(tmp_path):
    a = Studio(tmp_path / "ws", REPO_FIRMWARE, None)
    a.save("adam", {"src/h.cpp": "// old\n"})
    (tmp_path / "ws" / "workspace.json").write_text("{broken", encoding="utf-8")
    b = Studio(tmp_path / "ws", REPO_FIRMWARE, None)
    assert b.load_problem and b.state["revision"] == 0 and b.revisions() == []
    b.save("adam", {"src/h.cpp": "// new\n"})
    assert b.revision_file(1, "src/h.cpp")["text"] == "// new\n" and list((tmp_path / "ws" / "revisions" / "orphaned").glob("rev-000001.json"))


# ------------------------------------------------------------------------------------------------ revisions keep their content
def test_every_change_writes_a_revision_with_its_content_and_the_list_says_what_is_restorable(studio):
    studio.save("adam", {"src/h.cpp": "// v1\n"})
    studio.set_config("adam", ["a/b@1"], ["-DK=2"])
    studio.save("adam", {"src/h.cpp": "// v2\n", "src/i.cpp": "// i\n"})
    studio.reset("adam", "src/i.cpp")
    rows = studio.revisions()
    assert [r["revision"] for r in rows] == [4, 3, 2, 1] and all(r["restorable"] for r in rows)
    assert set(rows[0]) == {"revision", "at", "by", "what", "paths", "restorable"} and rows[0]["what"] == "reset to the repository" and rows[3]["paths"] == ["src/h.cpp"]
    r1, r3 = studio.revision(1), studio.revision(3)
    assert r1["files"] == {"src/h.cpp": {**text_stats("// v1\n"), "state": "new"}} and r1["deps"] == [] and r1["flags"] == []
    assert set(r3["files"]) == {"src/h.cpp", "src/i.cpp"} and r3["deps"] == ["a/b@1"] and r3["flags"] == ["-DK=2"]
    assert {"revision", "at", "by", "what", "deps", "flags", "files"} <= set(r3)
    assert studio.revision_file(1, "src/h.cpp") == {"path": "src/h.cpp", "text": "// v1\n", **text_stats("// v1\n")}
    assert code_of(studio.revision_file, 1, "src/i.cpp").code == "NO_SUCH_FILE"


def test_revision_state_is_modified_new_or_deleted_against_the_repository(studio):
    victim = next(f["path"] for f in studio.tree()["files"] if f["editable"] and f["path"] != "src/main.cpp" and f["path"].endswith(".h"))
    studio.save("adam", {"src/main.cpp": main_text(studio) + "// m\n", "src/n.cpp": "// n\n", victim: None})
    f = studio.revision(1)["files"]
    assert f["src/main.cpp"]["state"] == "modified" and f["src/n.cpp"]["state"] == "new" and f[victim] == {"bytes": 0, "lines": 0, "sha256": None, "state": "deleted"}


def test_the_content_of_an_old_revision_survives_later_changes_and_a_deletion_in_the_overlay(studio):
    studio.save("adam", {"src/h.cpp": "// v1\n"})
    studio.save("adam", {"src/h.cpp": None})
    assert studio.revision_file(1, "src/h.cpp")["text"] == "// v1\n" and code_of(studio.read, "src/h.cpp").code == "NO_SUCH_FILE"


def test_diff_between_a_revision_and_the_current_workspace_or_another_revision(studio):
    studio.save("adam", {"src/h.cpp": "a\nb\nc\n", "src/gone.cpp": "g\n"})
    studio.save("adam", {"src/h.cpp": "a\nB\nc\nd\n", "src/gone.cpp": None, "src/added.cpp": "x\n"})
    d = studio.revision_diff(1, "current")
    assert d["revision"] == 1 and d["against"] == "current"
    h = d["files"]["src/h.cpp"]
    assert h["status"] == "changed" and (h["added"], h["removed"]) == (2, 1) and "-b" in h["patch"] and "+B" in h["patch"] and "+d" in h["patch"]
    assert d["files"]["src/gone.cpp"]["status"] == "removed" and d["files"]["src/added.cpp"]["status"] == "added"
    assert studio.revision_diff(2, "current")["files"]["src/h.cpp"]["status"] == "same"
    assert studio.revision_diff(1, "2")["files"]["src/h.cpp"]["added"] == 2 and studio.revision_diff(2, "1")["files"]["src/h.cpp"]["removed"] == 2          # direction: old -> new
    assert code_of(studio.revision_diff, 1, "nonsense").code == "BAD_REQUEST" and code_of(studio.revision_diff, 1, "99").code == "NO_SUCH_REVISION"


def test_restore_returns_overlay_deps_and_flags_exactly_as_a_new_revision(studio):
    studio.save("adam", {"src/h.cpp": "// v1\n", "src/k.cpp": "// k\n"})
    studio.set_config("adam", ["a/b@1"], ["-DK=2"])
    studio.save("adam", {"src/h.cpp": "// v2\n", "src/k.cpp": None, "src/z.cpp": "// z\n"})
    studio.set_config("adam", [], [])
    snap_before = json.dumps(studio.state["files"], sort_keys=True)
    out = studio.restore("eve", 2, expect_revision=4)
    assert out["revision"] == 5 and out["restored_from"] == 2
    assert {f: studio.read(f)["text"] for f in ("src/h.cpp", "src/k.cpp")} == {"src/h.cpp": "// v1\n", "src/k.cpp": "// k\n"}
    assert code_of(studio.read, "src/z.cpp").code == "NO_SUCH_FILE" and studio.tree()["deps"] == ["a/b@1"] and studio.tree()["flags"] == ["-DK=2"]
    assert studio.state["files"] == studio._load_snapshot(2)["files"] and snap_before != json.dumps(studio.state["files"], sort_keys=True)
    top = studio.revisions()[0]
    assert top["revision"] == 5 and top["what"] == "restore of revision 2" and top["by"] == "eve"
    assert studio.revision(5)["files"] == studio.revision(2)["files"]                                                             # history was not rewritten
    assert studio.revision(2)["files"]["src/h.cpp"]["sha256"] == sha("// v1\n")


def test_restore_refuses_a_stale_revision_and_an_unknown_one_and_zero_is_the_repository(studio):
    studio.save("adam", {"src/h.cpp": "// v1\n"})
    assert code_of(studio.restore, "adam", 1, expect_revision=0).code == "STALE_REVISION"
    e = code_of(studio.restore, "adam", 42, expect_revision=1)
    assert e.code == "NO_SUCH_REVISION" and e.status == 404
    assert studio.restore("adam", 0, expect_revision=1)["revision"] == 2 and studio.state["files"] == {}


def test_revisions_beyond_the_limit_are_pruned_together_with_their_snapshots(tmp_path, monkeypatch):
    monkeypatch.setattr(studio_mod, "MAX_REVISIONS", 5)
    s = Studio(tmp_path / "ws", REPO_FIRMWARE, None)
    for i in range(9):
        s.save("adam", {"src/h.cpp": f"// {i}\n"})
    assert [r["revision"] for r in s.revisions()] == [9, 8, 7, 6, 5]
    assert sorted(p.name for p in (tmp_path / "ws" / "revisions").glob("rev-*.json")) == [f"rev-{n:06d}.json" for n in (5, 6, 7, 8, 9)]
    assert code_of(s.revision, 2).code == "NO_SUCH_REVISION"


@pytest.mark.parametrize("damage", ["garbage", "tampered", "missing"])
def test_a_damaged_or_missing_snapshot_is_reported_and_never_breaks_the_tree(studio, damage):
    studio.save("adam", {"src/h.cpp": "// v1\n"})
    studio.save("adam", {"src/h.cpp": "// v2\n"})
    snap = studio.root / "revisions" / "rev-000001.json"
    if damage == "garbage":
        snap.write_bytes(b"\x00\x01 not json")
    elif damage == "tampered":
        snap.write_text(snap.read_text(encoding="utf-8").replace("// v1", "// vX"), encoding="utf-8")
    else:
        snap.unlink()
    fresh = Studio(studio.root, REPO_FIRMWARE, None)
    rows = {r["revision"]: r for r in fresh.revisions()}
    assert rows[1]["restorable"] is False and rows[2]["restorable"] is True
    assert fresh.tree()["revision"] == 2 and fresh.read("src/h.cpp")["text"] == "// v2\n"
    for call in (lambda: fresh.revision(1), lambda: fresh.revision_file(1, "src/h.cpp"), lambda: fresh.revision_diff(1), lambda: fresh.restore("adam", 1)):
        e = code_of(call)
        assert e.code == "SNAPSHOT_UNAVAILABLE" and e.status == 410 and "revision 1" in e.detail
    if damage != "missing":
        assert list(snap.parent.glob("rev-000001.json.unreadable-*")) and not snap.exists()                                     # set aside, kept for inspection
    assert fresh.restore("adam", 2, expect_revision=2)["revision"] == 3                                                          # the others still work
    assert fresh.snapshot_problems[1]


def test_a_revision_from_before_snapshots_existed_is_listed_but_not_restorable(tmp_path):
    (tmp_path / "ws").mkdir()
    (tmp_path / "ws" / "workspace.json").write_text(json.dumps({"revision": 1, "files": {"src/h.cpp": "// old\n"}, "deps": [], "flags": [],
                                                                "log": [{"revision": 1, "at": 1.0, "by": "adam", "what": "save", "paths": ["src/h.cpp"]}]}), encoding="utf-8")
    s = Studio(tmp_path / "ws", REPO_FIRMWARE, None)
    assert s.revisions()[0]["restorable"] is False and s.read("src/h.cpp")["text"] == "// old\n"
    assert code_of(s.restore, "adam", 1).code == "SNAPSHOT_UNAVAILABLE"
    assert s.save("adam", {"src/h.cpp": "// new\n"})["revision"] == 2 and s.revisions()[0]["restorable"] is True


def test_the_repository_base_is_cached_by_mtime_and_size_and_follows_a_change(tmp_path):
    fw = tmp_path / "fw"
    (fw / "src").mkdir(parents=True)
    (fw / "src" / "main.cpp").write_text("// one\n", encoding="utf-8")
    (fw / "platformio.ini").write_text("[env:x]\n", encoding="utf-8")
    s = Studio(tmp_path / "ws", fw, None)
    assert s.read("src/main.cpp")["text"] == "// one\n"
    assert s._read_base("src/main.cpp") is s._read_base("src/main.cpp")                                                          # served from the cache (same object)
    (fw / "src" / "main.cpp").write_text("// two!\n", encoding="utf-8")                                                          # different size: the cache is not trusted
    assert s.read("src/main.cpp")["text"] == "// two!\n"
    (fw / "src" / "main.cpp").write_bytes(b"// a\r// b\r\n")
    assert s.read("src/main.cpp")["text"] == "// a\n// b\n"


# ------------------------------------------------------------------------------------------------ the HTTP surface
@pytest.fixture()
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("TORQVA_FIRMWARE_DIR", str(tmp_path / "fw"))
    svc = SimulationService()
    app = FastAPI()
    app.include_router(create_router(svc, TokenAuth(ENTRIES)))
    install_error_handlers(app)
    c = TestClient(app, raise_server_exceptions=False)
    c.svc = svc
    yield c
    svc.firmware_flash.shutdown()
    svc.bridge.disconnect()


BASE = "/api/torqva/firmware/studio/torqva"


def test_http_save_read_revisions_diff_restore_and_roles(api):
    rd = api.get(f"{BASE}/file", params={"path": "src/main.cpp"}, headers=H("v")).json()
    assert {"bytes", "lines", "sha256", "text"} <= set(rd)
    text = rd["text"] + "// é\r\n"
    norm = normalise_text(text)
    st = text_stats(norm)
    body = {"files": {"src/main.cpp": text}, "expect_revision": 0, "expect_bytes": {"src/main.cpp": st["bytes"]}, "expect_lines": {"src/main.cpp": st["lines"]},
            "expect_sha256": {"src/main.cpp": st["sha256"]}}
    assert api.put(f"{BASE}/files", json=body, headers=H("o")).status_code == 403                                                   # operator cannot save
    r = api.put(f"{BASE}/files", json=body, headers=H("a"))
    assert r.status_code == 200 and r.json()["revision"] == 1 and r.json()["stored"]["src/main.cpp"] == st and r.json()["eol_converted"] == ["src/main.cpp"]
    bad = api.put(f"{BASE}/files", json={**body, "expect_revision": 1, "expect_sha256": {"src/main.cpp": "0" * 64}}, headers=H("a"))
    assert bad.status_code == 422 and bad.json()["detail"]["code"] == "INCOMPLETE_TRANSFER"
    assert api.put(f"{BASE}/files", json={**body, "expect_revision": 0}, headers=H("a")).status_code == 409
    assert api.put(f"{BASE}/files", json={"files": {"src/n.cpp": "a\x00b"}}, headers=H("a")).status_code == 422
    api.put(f"{BASE}/files", json={"files": {"src/main.cpp": norm + "// two\n"}, "expect_revision": 1}, headers=H("a"))
    rows = api.get(f"{BASE}/revisions", headers=H("v")).json()["revisions"]
    assert [x["revision"] for x in rows] == [2, 1] and all(x["restorable"] for x in rows)
    one = api.get(f"{BASE}/revisions/1", headers=H("v")).json()
    assert one["files"]["src/main.cpp"] == {**st, "state": "modified"} and one["deps"] == [] and one["flags"] == []
    f1 = api.get(f"{BASE}/revisions/1/file", params={"path": "src/main.cpp"}, headers=H("v")).json()
    assert f1["text"] == norm and f1["sha256"] == st["sha256"]
    d = api.get(f"{BASE}/revisions/1/diff", params={"against": "current"}, headers=H("v")).json()
    assert d["files"]["src/main.cpp"]["status"] == "changed" and d["files"]["src/main.cpp"]["added"] == 1 and "+// two" in d["files"]["src/main.cpp"]["patch"]
    assert api.get(f"{BASE}/revisions/1/diff", headers=H("v")).json()["against"] == "current"
    assert api.get(f"{BASE}/revisions/9", headers=H("v")).status_code == 404
    assert api.post(f"{BASE}/revisions/1/restore", json={"expect_revision": 2}, headers=H("v")).status_code == 403
    assert api.post(f"{BASE}/revisions/1/restore", json={"expect_revision": 2}, headers=H("o")).status_code == 403
    assert api.post(f"{BASE}/revisions/1/restore", json={}, headers=H("a")).status_code == 422
    assert api.post(f"{BASE}/revisions/1/restore", json={"expect_revision": 1}, headers=H("a")).status_code == 409
    ok = api.post(f"{BASE}/revisions/1/restore", json={"expect_revision": 2}, headers=H("a"))
    assert ok.status_code == 200 and ok.json()["revision"] == 3 and ok.json()["changed"] == ["src/main.cpp"]
    assert api.get(f"{BASE}/file", params={"path": "src/main.cpp"}, headers=H("v")).json()["sha256"] == st["sha256"]
    assert api.post(f"{BASE}/reset", json={"path": "src/main.cpp", "expect_revision": 0}, headers=H("a")).status_code == 409
    assert api.post(f"{BASE}/reset", json={"path": "src/main.cpp", "expect_revision": 3}, headers=H("a")).status_code == 200


def test_http_a_missing_snapshot_answers_410_and_is_not_restorable(api):
    api.put(f"{BASE}/files", json={"files": {"src/h.cpp": "// v1\n"}}, headers=H("a"))
    api.put(f"{BASE}/files", json={"files": {"src/h.cpp": "// v2\n"}}, headers=H("a"))
    next(api.svc.firmware_studio.root.joinpath("revisions").glob("rev-000001.json")).unlink()
    rows = {x["revision"]: x for x in api.get(f"{BASE}/revisions", headers=H("v")).json()["revisions"]}
    assert rows[1]["restorable"] is False and rows[2]["restorable"] is True
    r = api.post(f"{BASE}/revisions/1/restore", json={"expect_revision": 2}, headers=H("a"))
    assert r.status_code == 410 and r.json()["detail"]["code"] == "SNAPSHOT_UNAVAILABLE"
    assert api.get(f"{BASE}/revisions/1", headers=H("v")).status_code == 410 and api.get(f"{BASE}/tree", headers=H("v")).status_code == 200


def test_what_the_explorer_offers_as_editable_is_exactly_what_save_accepts(tmp_path):
    from torqva.device.firmware.studio import REPO_FIRMWARE, Studio, StudioError
    s = Studio(tmp_path / "ws", REPO_FIRMWARE, None)
    tree = s.tree()
    offered = [f["path"] for f in tree["files"] if f["editable"]]
    assert offered and "lib/torqva_core/library.json" in [f["path"] for f in tree["files"]]
    assert "lib/torqva_core/library.json" not in offered and not any(p.endswith((".json", ".md", ".txt")) for p in offered)
    for f in tree["files"]:
        assert s.read(f["path"])["editable"] == f["editable"]
    for p in offered[:5]:                                                                       # every offered file really saves
        s.save("adam", {p: s.read(p)["text"] + "// x\n"}, s.state["revision"])
    with pytest.raises(StudioError):
        s.save("adam", {"lib/torqva_core/library.json": "{}"}, s.state["revision"])


def test_a_saved_file_that_looks_cut_off_is_saved_with_a_warning_and_the_real_file_has_none(tmp_path):
    from torqva.device.firmware.source_integrity import structure_warnings
    from torqva.device.firmware.studio import REPO_FIRMWARE, Studio
    s = Studio(tmp_path / "ws", REPO_FIRMWARE, None)
    full = s.read("src/main.cpp")["text"]
    assert structure_warnings("src/main.cpp", full) == []                                           # the real 60 KB file: no false alarm
    cut = "\n".join(full.split("\n")[:96])                                                          # what the owner saved: a clean prefix ending inside an #if chain
    w = structure_warnings("src/main.cpp", cut)
    assert any("#endif" in x for x in w) and any("setup() and loop()" in x for x in w)
    out = s.save("adam", {"src/main.cpp": cut}, s.state["revision"], None, ["src/main.cpp"])         # advisory only: saved
    assert out["stored"]["src/main.cpp"]["bytes"] == len(cut.encode()) and any("main.cpp" in x for x in out["warnings"])
    assert structure_warnings("src/a.cpp", 'void f() { const char* s = "}"; /* { */ } // {\n') == []   # braces in strings and comments are not counted
    assert structure_warnings("src/a.cpp", "void f() {\n")[0].endswith("the file may be incomplete")
