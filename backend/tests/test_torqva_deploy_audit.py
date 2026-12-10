"""Deployment audit of the Firmware Manager (Build & Flash, signing, lifecycle truthfulness, restart, duplicates, history, preflight). It runs in the flashing workflow's own
harness (test_torqva_firmware_flash.World): a fake board, a fake esptool and a fake PlatformIO. Nothing opens a serial port, flashes a board, starts the OTA server against a
device or commands the motor.

The rule under test is the honesty rule of the whole product: a state is reported from device evidence only. DONE needs the board's own CONFIRMED plus an identity proven from
frames that arrived after the restart; a stale frame never makes a false FAILED, and a board that did not restart, rolled back or fell silent is never a success."""
import re
import threading
import time
from pathlib import Path

import pytest

from torqva.device.firmware import signing
from torqva.device.firmware.builder import BuildError
from torqva.device.firmware.firmware import FirmwareManager
from torqva.device.firmware.flash import FlashError, FlashService
from torqva.device.firmware.history import build_history
from torqva.device.firmware.jobs import JobBook
from torqva.device.operation_lock import DEVICE_OPERATIONS

from test_torqva_firmware import esp_image, sign
from test_torqva_firmware_flash import BASE, OTA_STATES, history, keys, w  # noqa: F401  (w and keys are fixtures)
from test_torqva_firmware_build import pem


def finish(w):
    """The board's side of a Build & Flash: the new image's identity, then the whole update ending in the board's own CONFIRMED."""
    def go():
        rel = next(j["release"] for j in w.jobs.recent(5) if j.get("release"))
        w.board.src = rel["source_hash"]
        w.device_frames(rel["id"], rel["version"], *OTA_STATES)
    return go


def env_of(cmd):
    return cmd[cmd.index("-e") + 1]


# ================================================================================================ 1. Build & Flash
def test_build_flash_records_the_snapshot_revision_and_the_source_fingerprint_of_what_it_flashed(w):
    rev = w.studio.snapshot()["revision"]
    w.hooks = [finish(w)]
    done = w.run(w.flash.start_build_flash("adam", "", "ota", "RIG-1")["id"], 120)
    assert done["state"] == "DONE"
    rec = w.fm.release(done["release_id"])
    assert done["revision"] == rev and done["snapshot"]["revision"] == rev
    assert re.fullmatch(r"[0-9a-f]{12}", done["source_hash"]) and done["source_hash"] == rec["source_hash"] == done["release"]["source_hash"]
    assert done["artifact"]["sha256"] == rec["sha256"] and rec["workspace_revision"] == rev
    assert w.board.commands[0][1] == done["release_id"]                                   # the release that was sent is the one this job made


def test_the_selected_environment_is_kept_from_the_request_to_the_release_that_is_deployed(w):
    env = "esp32s3_wireless"
    w.hooks = [finish(w)]
    done = w.run(w.flash.start_build_flash("adam", env, "ota", "RIG-1")["id"], 120)
    rec = w.fm.release(done["release_id"])
    assert done["state"] == "DONE" and done["env"] == env and rec["build_env"] == env and env_of(w.builds[0]) == env
    assert w.board.commands == [("ota", rec["id"], rec["version"], False)]


def test_an_identical_build_is_reused_only_for_the_same_source_and_the_same_environment(w):
    one = w.builder.wait(w.builder.start("adam", env="esp32s3_uart_wireless")["id"], 60)
    again = w.builder.wait(w.builder.start("adam", env="esp32s3_uart_wireless")["id"], 60)
    other_env = w.builder.wait(w.builder.start("adam", env="esp32s3_wireless")["id"], 60)
    assert one["state"] == again["state"] == other_env["state"] == "BUILT"
    assert len(w.builds) == 2                                                             # the second request was the first release; the other environment compiled
    assert again["release"]["id"] == one["release"]["id"] and other_env["release"]["id"] != one["release"]["id"]
    assert other_env["release"]["build_env"] == "esp32s3_wireless" and other_env["release"]["version"] != one["release"]["version"]


def test_a_release_that_is_not_the_one_this_job_made_is_never_flashed(w, monkeypatch):
    """Whatever the build says it stored, the release that is deployed must carry the job's source, environment, version and bytes."""
    other = w.release("3.7.0", src="cccccccccccc")
    real = w.builder._brief
    monkeypatch.setattr(type(w.builder), "_brief", staticmethod(lambda rel: {**real(rel), "id": other["id"]}))
    done = w.run(w.flash.start_build_flash("adam", "", "ota", "RIG-1")["id"], 120)
    assert done["state"] == "FAILED" and "RELEASE_MISMATCH" in done["error"] and "not the one this job built" in done["detail"]
    assert w.board.commands == [] and w.esptool.commands == [] and not done.get("release_id")


def test_release_problem_compares_environment_source_version_bytes_flags_dependencies_and_the_build_key():
    job = {"env": "e1", "source_hash": "a" * 12, "version": "3.0.2", "artifact": {"sha256": "s1"}, "snapshot": {"flags": ["-DX=1"], "deps": []}}
    rec = {"build_env": "e1", "source_hash": "a" * 12, "version": "3.0.2", "sha256": "s1", "flags": ["-DX=1"], "deps": []}
    assert FlashService._release_problem(job, rec) == ""
    assert "environment" in FlashService._release_problem(job, {**rec, "build_env": "e2"})
    assert "source fingerprint" in FlashService._release_problem(job, {**rec, "source_hash": "b" * 12})
    assert "version" in FlashService._release_problem(job, {**rec, "version": "3.0.3"})
    assert "bytes" in FlashService._release_problem(job, {**rec, "sha256": "s2"})
    no_flags = {k: v for k, v in rec.items() if k != "flags"}
    assert "flags" in FlashService._release_problem(job, no_flags)                        # a record without flags was built without any
    assert FlashService._release_problem({**job, "snapshot": {"flags": [], "deps": []}}, no_flags) == ""
    assert "dependencies" not in FlashService._release_problem(job, rec) and "deps" in FlashService._release_problem(job, {**rec, "deps": ["lib/x"]})
    assert "build key" in FlashService._release_problem({**job, "build_key": "k1"}, {**rec, "build_key": "k2"})
    assert FlashService._release_problem({**job, "build_key": "k1"}, {**rec, "build_key": "k1"}) == ""


def test_a_failed_build_leaves_no_release_and_never_flashes_a_stale_one_of_the_same_environment(w):
    older = w.release("3.0.5", src="0123456789ab")
    w.mode = "fail"
    before = set(w.fm.store.releases)
    done = w.run(w.flash.start_build_flash("adam", "esp32s3_uart_wireless", "ota", "RIG-1")["id"], 120)
    assert done["state"] == "FAILED" and set(w.fm.store.releases) == before and w.board.commands == [] and not done.get("release_id")
    assert older["id"] in w.fm.store.releases and w.jobs.active() == []                    # the job ended: nothing is left holding the board's queue


# ================================================================================================ 2. Signing
def _bad_key(tmp_path, monkeypatch, keys, how):
    if how == "NOT_CONFIGURED":
        monkeypatch.delenv("TORQVA_OTA_SIGNING_KEY")
    elif how == "KEY_MISSING":
        monkeypatch.setenv("TORQVA_OTA_SIGNING_KEY", str(tmp_path / "absent.pem"))
    elif how == "KEY_MISMATCH":
        (tmp_path / "other.pem").write_bytes(pem(keys["other"]))
        monkeypatch.setenv("TORQVA_OTA_SIGNING_KEY", str(tmp_path / "other.pem"))
    elif how == "PASSPHRASE_REQUIRED":
        (tmp_path / "enc.pem").write_bytes(pem(keys["good"], b"secret"))
        monkeypatch.delenv("TORQVA_OTA_SIGNING_PASSPHRASE", raising=False)
        monkeypatch.delenv("TORQVA_OTA_SIGNING_PASSPHRASE_FILE", raising=False)
        monkeypatch.setenv("TORQVA_OTA_SIGNING_KEY", str(tmp_path / "enc.pem"))
    elif how == "WRONG_PASSPHRASE":
        (tmp_path / "enc.pem").write_bytes(pem(keys["good"], b"secret"))
        monkeypatch.setenv("TORQVA_OTA_SIGNING_PASSPHRASE", "not-the-passphrase")
        monkeypatch.setenv("TORQVA_OTA_SIGNING_KEY", str(tmp_path / "enc.pem"))


@pytest.mark.parametrize("how,advice", [("NOT_CONFIGURED", "TORQVA_OTA_SIGNING_KEY"), ("KEY_MISSING", "does not exist"), ("KEY_MISMATCH", "not the pair"),
                                        ("PASSPHRASE_REQUIRED", "passphrase"), ("WRONG_PASSPHRASE", "does not open")])
def test_a_signing_state_that_is_not_ready_ends_build_flash_as_not_deployable_with_the_actionable_reason(w, tmp_path, monkeypatch, keys, how, advice):
    _bad_key(tmp_path, monkeypatch, keys, how)
    assert signing.signing_status(w.fm.verifier.fingerprint)["state"] == how
    done = w.run(w.flash.start_build_flash("adam", "", "ota", "RIG-1")["id"], 120)
    assert done["state"] == "FAILED" and done["error"].startswith("NOT_DEPLOYABLE") and advice in done["error"]
    assert done["signing"]["state"] == how and not done["release"]["deployable"]
    assert w.board.commands == [] and w.esptool.commands == [] and DEVICE_OPERATIONS.active is None


def test_the_build_process_never_receives_the_signing_credentials(w, monkeypatch):
    monkeypatch.setenv("TORQVA_OTA_SIGNING_PASSPHRASE", "hunter2")
    monkeypatch.setenv("TORQVA_OTA_SIGNING_PASSPHRASE_FILE", "C:/secret/pass.txt")
    seen = []
    real = w.builder._popen

    def spy(cmd, **kw):
        seen.append(dict(kw["env"]))
        return real(cmd, **kw)
    w.builder._popen = spy
    w.builder.wait(w.builder.start("adam")["id"], 60)
    assert seen and all(not (set(e) & signing.SECRET_ENV_NAMES) for e in seen)
    assert all("hunter2" not in v for e in seen for v in e.values())


@pytest.mark.parametrize("fault,code", [("version", "VERSION_MISMATCH"), ("source", "SOURCE_MISMATCH")])
def test_an_image_whose_embedded_version_or_source_differs_from_the_job_is_rejected_before_any_flash(w, fault, code):
    from torqva.device.firmware.studio import compute_src_hash
    from test_torqva_firmware_build import FakeProc
    real = w.pio

    def lying(cmd, **kw):
        good = real(cmd, **kw)
        cwd = Path(kw["cwd"])
        flags = kw["env"]["PLATFORMIO_BUILD_FLAGS"]
        version = flags.split('TORQVA_FW_VERSION=\\"')[1].split('\\"')[0]
        out = cwd / ".pio" / "build" / env_of(cmd) / "firmware.bin"
        out.write_bytes(esp_image("9.9.9" if fault == "version" else version, extra=compute_src_hash(cwd).encode() if fault == "version" else b"000000000000"))
        return good
    w.builder._popen = lying
    done = w.run(w.flash.start_build_flash("adam", "", "ota", "RIG-1")["id"], 120)
    assert done["state"] == "FAILED" and code in done["error"] and w.board.commands == [] and w.esptool.commands == [] and not done.get("release_id")


def test_the_stored_image_is_validated_again_with_the_public_key_before_anything_is_sent(w):
    rec = w.release("3.1.0")
    w.fm.store.releases[rec["id"]]["signature"] = "AAAA"                                   # the stored signature no longer verifies (the record still says deployable)
    done = w.run(w.flash.start_flash("adam", rec["id"], "ota", "RIG-1")["id"])
    assert done["state"] == "FAILED" and "NOT_DEPLOYABLE" in done["error"] and "signature" in done["error"] and w.board.commands == []


def test_an_image_that_carries_another_source_fingerprint_than_its_release_is_not_flashed(w):
    data = esp_image("3.1.0", src="aaaaaaaaaaaa")
    rec = w.fm.upload(data, sign(w.keys["good"], data), "adam", provenance={"source_hash": "bbbbbbbbbbbb", "build_env": "esp32s3_uart_wireless", "source": "built"})
    assert rec["deployable"]
    done = w.run(w.flash.start_flash("adam", rec["id"], "ota", "RIG-1")["id"])
    assert done["state"] == "FAILED" and "SOURCE_MISMATCH" in done["error"] and w.board.commands == []


# ================================================================================================ 3. Lifecycle truthfulness
def test_a_board_that_reports_the_new_version_without_confirming_it_is_never_done(w):
    rec = w.release("3.1.0")

    def go():
        w.device_frames(rec["id"], "3.1.0", *OTA_STATES, confirm=False)
        w.board.fw = "3.1.0"                                                               # the version string alone is not the board's confirmation
    w.hooks = [go]
    done = w.run(w.flash.start_flash("adam", rec["id"], "ota", "RIG-1")["id"])
    assert done["state"] == "VERIFICATION_PENDING" and done["result"]["outcome"] == "VERIFICATION_PENDING" and w.notes == []
    assert not [h for h in w.fm.store.history() if h["kind"] == "flash_result" and h["result"] == "INSTALLED_VERIFIED"]


def test_a_confirmation_frame_from_before_the_restart_is_not_taken_for_this_update(w):
    rec = w.release("3.1.0")

    def go():
        w.device_frames(rec["id"], "3.1.0", "AUTHORIZED", "PREPARING", "WIFI", "MANIFEST", "DOWNLOADING", confirm=False)
        w.fm.on_device_frame({"t": "ota", "st": "CONFIRMED", "rel": "", "ver": "3.1.0", "b": 0, "n": 0, "why": ""})       # stale: the update has not even been installed
    w.hooks = [go]
    done = w.run(w.flash.start_flash("adam", rec["id"], "ota", "RIG-1")["id"])
    assert done["state"] != "DONE" and w.notes == []


def test_a_board_that_never_restarts_ends_as_verification_pending_with_what_it_reports(w):
    rec = w.release("3.1.0")
    w.hooks = [lambda: w.device_frames(rec["id"], "3.1.0", *OTA_STATES, confirm=False)]    # READY and REBOOTING were reported, but the old image keeps running and connected
    done = w.run(w.flash.start_flash("adam", rec["id"], "ota", "RIG-1")["id"])
    assert done["state"] == "VERIFICATION_PENDING" and done["result"]["reported"] == "3.0.1" and done["result"]["expected"] == "3.1.0"
    assert "reports firmware 3.0.1" in done["detail"] and "not the new version" in done["detail"] and w.notes == []


def test_a_board_that_comes_back_on_the_old_firmware_without_saying_why_is_pending_with_the_evidence_not_a_success(w):
    rec = w.release("3.1.0")

    def go():
        w.device_frames(rec["id"], "3.1.0", *OTA_STATES, confirm=False)
        w.fm.on_device_frame({"t": "link", "connected": False})
        w.board.connected = False
    w.hooks = [go, lambda: setattr(w.board, "connected", True)]                           # it reconnects on 3.0.1 and reports nothing about the attempt
    done = w.run(w.flash.start_flash("adam", rec["id"], "ota", "RIG-1")["id"])
    assert done["state"] == "VERIFICATION_PENDING" and done["result"]["reported"] == "3.0.1" and "not the new version" in done["detail"]


def test_a_new_image_that_failed_its_self_test_and_rolled_back_is_rolled_back_with_the_old_version_running(w):
    rec = w.release("3.1.0")

    def go():
        w.device_frames(rec["id"], "3.1.0", *OTA_STATES, confirm=False)
        w.fm.on_device_frame({"t": "ota", "st": "ROLLBACK", "rel": "", "ver": "3.1.0", "b": 0, "n": 0, "why": "sensor self-test failed"})
        w.fm.on_device_frame({"t": "ota_info", "cap": 1, "why": "", "run": "ota_0", "psz": 3342336, "pend": 0, "last": "ROLLED_BACK", "lver": "3.1.0", "blk": "", "busy": 0})
    w.hooks = [go]
    done = w.run(w.flash.start_flash("adam", rec["id"], "ota", "RIG-1")["id"])
    assert done["state"] == "ROLLED_BACK" and done["result"]["running"] == "3.0.1" and w.notes == []


def test_a_link_lost_during_the_download_that_returns_on_the_old_version_ends_failed_with_the_true_reason(w):
    rec = w.release("3.1.0")

    def drop():
        w.device_frames(rec["id"], "3.1.0", "AUTHORIZED", "PREPARING", "WIFI", "MANIFEST", confirm=False)
        w.device_frames(rec["id"], "3.1.0", "DOWNLOADING", b=rec["size"] // 3, confirm=False)
        w.fm.on_device_frame({"t": "link", "connected": False})
        w.board.connected = False
    w.hooks = [drop, lambda: setattr(w.board, "connected", True)]                         # it comes back, still the old image, and the download never resumes
    done = w.run(w.flash.start_flash("adam", rec["id"], "ota", "RIG-1")["id"])
    assert done["state"] == "FAILED" and "link was lost during the transfer" in done["error"] and "reports firmware 3.0.1" in done["error"]
    assert "the update did not take effect" in done["error"] and w.board.fw == "3.0.1" and w.notes == []
    assert DEVICE_OPERATIONS.active is None
    assert [h for h in w.fm.store.history() if h["kind"] == "flash_result"][-1]["result"] == "FAILED"


def test_a_link_that_never_returns_during_the_download_does_not_hang_the_job(w):
    rec = w.release("3.1.0")

    def drop():
        w.device_frames(rec["id"], "3.1.0", "AUTHORIZED", "PREPARING", "WIFI", "MANIFEST", "DOWNLOADING", b=10, confirm=False)
        w.fm.on_device_frame({"t": "link", "connected": False})
        w.board.connected = False
    w.hooks = [drop]
    done = w.run(w.flash.start_flash("adam", rec["id"], "ota", "RIG-1")["id"])
    assert done["state"] == "FAILED" and "not connected, so what it runs now is not known" in done["error"] and w.t[0] < 600
    assert DEVICE_OPERATIONS.active is None


def test_a_wall_clock_step_during_the_update_is_never_a_false_failure_nor_a_verified_source(w):
    """The identity frame's freshness is judged from wall-clock timestamps; after a clock step it cannot be, so the result says the source was not verified."""
    rec = w.release("3.1.0", src="a1b2c3d4e5f6")
    w.board.src = "0000000000aa"

    def go():
        w.flash.wall = lambda: BASE + w.t[0] + 3600                                       # the computer's clock jumps forward an hour during the transfer
        w.device_frames(rec["id"], "3.1.0", *OTA_STATES)
        w.board.src = "ffffffffffff"                                                      # a frame whose time can no longer be ordered against the restart
    w.hooks = [go]
    done = w.run(w.flash.start_flash("adam", rec["id"], "ota", "RIG-1")["id"])
    assert done["state"] == "DONE" and done["result"]["identity"]["source_matches"] is None and "clock was changed" in done["detail"]


def test_done_records_the_drive_state_the_board_reported_and_says_when_it_had_not_reported_one(w):
    rec = w.release("3.1.0")
    w.board.drive = None
    w.hooks = [lambda: w.device_frames(rec["id"], "3.1.0", *OTA_STATES)]
    w.board.drive = "IDLE"

    def after():
        w.board.drive = None
    w.hooks = [lambda: (w.device_frames(rec["id"], "3.1.0", *OTA_STATES), after())]
    done = w.run(w.flash.start_flash("adam", rec["id"], "ota", "RIG-1")["id"])
    assert done["state"] == "DONE" and done["result"]["essential"]["drive_state"] is None and "not yet reported the state of the drive" in done["detail"]


def test_a_usb_flash_is_done_only_when_the_boards_self_test_is_cleared(w):
    rec = w.release("3.1.0")
    w.board.cap = 0

    def new_image():
        w.board.fw, w.board.pend = "3.1.0", 1                                             # it runs the new image but its first-boot self-test is still pending
    w.on_reconnect = new_image
    done = w.run(w.flash.start_flash("adam", rec["id"], "usb", "RIG-1")["id"])
    assert done["state"] == "VERIFICATION_PENDING" and done["result"]["self_test_pending"] is True and w.notes == []

    w2 = w.release("3.2.0", size=4100)
    w.board.pend, w.board.fw = 0, "3.0.1"
    w.on_reconnect = lambda: setattr(w.board, "fw", "3.2.0")
    again = w.run(w.flash.start_flash("adam", w2["id"], "usb", "RIG-1")["id"])
    assert again["state"] == "DONE"


# ================================================================================================ 4. Restart of the backend
def _restarted(w):
    """A new backend process over the same state directories: new Firmware Manager, job book and flash service."""
    fm2 = FirmwareManager(w.board, root=str(w.fm.store.root), public_key=w.keys["pub"], base_url="https://ota.bench.lan", clock=lambda: w.t[0], wall=lambda: BASE + w.t[0])
    jobs2 = JobBook(w.jobs.path.parent, wall=lambda: BASE + w.t[0])
    flash2 = FlashService(fm2, w.builder, jobs2, bridge=w.board, notify=lambda v, d, text: w.notes.append((v, d, text)), popen=w.esptool_popen, sleep=w.sleep,
                          clock=lambda: w.t[0], wall=lambda: BASE + w.t[0], esptool_available=lambda: True, reconnect=w.reconnect)
    return fm2, jobs2, flash2


def test_a_build_and_flash_that_was_compiling_when_the_backend_restarted_is_interrupted_and_says_nothing_was_sent(w):
    bf = w.jobs.create("build_flash", "adam", device_id="RIG-1", env="esp32s3_uart_wireless")
    w.jobs.stage(bf, "COMPILING", "PlatformIO")
    b = w.jobs.create("build", "adam", env="esp32s3_uart_wireless")
    w.jobs.stage(b, "COMPILING", "PlatformIO")
    fm2, jobs2, flash2 = _restarted(w)
    assert sorted(flash2.resume()) == sorted([bf["id"], b["id"]])
    j = jobs2.get(bf["id"])
    assert j["state"] == "INTERRUPTED" and "at COMPILING" in j["detail"] and "nothing was sent to the board" in j["detail"] and jobs2.get(b["id"])["state"] == "INTERRUPTED"
    assert jobs2.active() == []                                                            # the queue is free again


def test_a_usb_flash_cut_short_by_a_restart_says_the_slot_may_be_incomplete(w):
    rec = w.release("3.1.0")
    j = w.jobs.create("flash", "adam", release_id=rec["id"], version="3.1.0", device_id="RIG-1", method="usb")
    w.jobs.stage(j, "TRANSFERRING", "writing")
    fm2, jobs2, flash2 = _restarted(w)
    flash2.resume()
    assert jobs2.get(j["id"])["state"] == "INTERRUPTED" and "may be incomplete" in jobs2.get(j["id"])["detail"]


def test_an_over_the_air_job_survives_a_backend_restart_and_ends_from_the_boards_own_confirmation(w):
    rec = w.release("3.1.0", src="a1b2c3d4e5f6")
    dep = w.fm.deploy(rec["id"], "RIG-1", "adam")
    j = w.jobs.create("flash", "adam", release_id=rec["id"], version="3.1.0", device_id="RIG-1", method="ota", deployment_id=dep["id"], source_hash="a1b2c3d4e5f6", cfgx_ts_before=0)
    w.jobs.stage(j, "TRANSFERRING", "downloading")
    w.device_frames(rec["id"], "3.1.0", "AUTHORIZED", "PREPARING", "WIFI", "MANIFEST", "DOWNLOADING", b=10, confirm=False)
    w.fm._held.pop(dep["id"]).release()                                                    # the old process is gone with its lock
    fm2, jobs2, flash2 = _restarted(w)
    assert fm2.deployments[dep["id"]]["state"] == "WAITING_FOR_RECONNECTION"
    assert flash2.resume() == []                                                           # followed, not interrupted

    def board_is_back():
        w.board.fw = "3.1.0"
        w.board.src = "a1b2c3d4e5f6"
        fm2.on_device_frame({"t": "ota", "st": "CONFIRMED", "rel": "", "ver": "3.1.0", "b": 0, "n": 0, "why": ""})
    w.hooks = [board_is_back]
    done = flash2.wait(j["id"], 60)
    assert done["state"] == "DONE" and done["result"]["identity"]["source_matches"] is True
    assert w.notes and w.notes[-1][0] == "3.1.0"
    w.fm.deployments[dep["id"]]["state"] = "FAILED"                                        # (teardown of the old process's copy)


def _interrupted_install(w, **fields):
    rec = w.release("3.1.0", src="a1b2c3d4e5f6")
    j = w.jobs.create("flash", "adam", release_id=rec["id"], version="3.1.0", device_id="RIG-1", method="usb", from_version="3.0.1", from_source_hash="0000000000aa",
                      source_hash="a1b2c3d4e5f6", cfgx_ts_before=0, **fields)
    w.jobs.stage(j, "TRANSFERRING", "writing")
    w.flash.resume()
    assert w.jobs.get(j["id"])["state"] == "INTERRUPTED"
    return rec, j


def _board_confirms(w, version="3.1.0", src="a1b2c3d4e5f6", **ota):
    w.board.fw, w.board.src = version, src
    w.board.last, w.board.lver, w.board.pend = ota.get("last", "CONFIRMED"), ota.get("lver", version), ota.get("pend", 0)


def test_an_interrupted_install_is_reconciled_from_the_board_that_now_reports_it_confirmed(w):
    rec, j = _interrupted_install(w)
    assert w.flash.reconcile() == []                                                       # the board still runs 3.0.1: nothing is claimed
    _board_confirms(w)
    assert w.flash.reconcile() == [j["id"]]
    done = w.jobs.get(j["id"])
    assert done["state"] == "DONE" and done["error"] is None and done["result"]["outcome"] == "INSTALLED_VERIFIED"
    ev = done["result"]["reconciled"]
    assert ev["from_state"] == "INTERRUPTED" and ev["evidence"]["ota_last"] == "CONFIRMED" and ev["evidence"]["source"] == "a1b2c3d4e5f6" and ev["evidence"]["identity_frame_after_connect"]
    assert [h for h in w.fm.store.history() if h["kind"] == "flash_result"][-1]["result"] == "INSTALLED_VERIFIED"
    row = next(r for r in build_history(w.fm, w.jobs, w.flash, w.fm.device(), w.board.snapshot())["rows"] if r["id"] == rec["id"])
    assert row["status"] == "INSTALLED" and row["attempts"][-1]["reconciled"] is True and w.flash.reconcile() == []     # once only


@pytest.mark.parametrize("change", [
    {"last": ""}, {"last": "ROLLED_BACK"}, {"lver": "3.0.9"}, {"pend": 1}, {"version": "3.0.1", "lver": "3.0.1"}, {"src": "ffffffffffff"},
])
def test_reconciliation_needs_every_piece_of_evidence_and_never_settles_on_less(w, change):
    rec, j = _interrupted_install(w)
    _board_confirms(w, **change)
    assert w.flash.reconcile() == [] and w.jobs.get(j["id"])["state"] == "INTERRUPTED"


def test_reconciliation_refuses_another_device_and_a_stale_identity_frame_and_a_reinstall_it_cannot_tell_apart(w):
    rec, j = _interrupted_install(w)
    _board_confirms(w)
    w.board.device_id = "RIG-2"
    assert w.flash.reconcile() == []
    w.board.device_id = "RIG-1"
    w.board.cfgx_ts = 0                                                                    # the frame is the one held before the job: not proof of the new image
    assert w.flash.reconcile() == []
    w.board.cfgx_ts = 1
    w.jobs.update(j, from_version="3.1.0", from_source_hash="a1b2c3d4e5f6")              # a reinstall of the very same build: the old image looks identical
    assert w.flash.reconcile() == []


def test_a_verification_pending_install_is_reconciled_when_the_board_later_confirms(w):
    rec = w.release("3.1.0")
    w.hooks = [lambda: w.device_frames(rec["id"], "3.1.0", *OTA_STATES, confirm=False)]
    done = w.run(w.flash.start_flash("adam", rec["id"], "ota", "RIG-1")["id"])
    assert done["state"] == "VERIFICATION_PENDING"
    assert w.flash.reconcile() == []
    _board_confirms(w, src="a1b2c3d4e5f6")
    assert w.flash.reconcile() == [done["id"]] and w.jobs.get(done["id"])["state"] == "DONE"


# ================================================================================================ 5. Duplicates and one operation at a time
def _gated_builder(w):
    gate, real = threading.Event(), w.builder._popen

    def slow(cmd, **kw):
        gate.wait(10)
        return real(cmd, **kw)
    w.builder._popen = slow
    return gate


def test_a_double_click_and_a_concurrent_double_post_of_build_flash_are_one_job(w):
    gate = _gated_builder(w)
    first = w.flash.start_build_flash("adam", "", "ota", "RIG-1")
    second = w.flash.start_build_flash("adam", "", "ota", "RIG-1")
    assert second["id"] == first["id"] and second["duplicate"] is True
    out = []
    ts = [threading.Thread(target=lambda: out.append(w.flash.start_build_flash("eve", "", "ota", "RIG-1")["id"])) for _ in range(4)]
    [t.start() for t in ts]
    [t.join(10) for t in ts]
    assert out == [first["id"]] * 4 and len(w.jobs.recent(10, {"build_flash"})) == 1
    w.hooks = [finish(w)]
    gate.set()
    assert w.run(first["id"], 120)["state"] == "DONE" and len(w.builds) == 1


def test_another_environment_while_a_build_flash_runs_is_busy_not_the_running_job(w):
    gate = _gated_builder(w)
    first = w.flash.start_build_flash("adam", "esp32s3_uart_wireless", "ota", "RIG-1")
    with pytest.raises(FlashError) as e:
        w.flash.start_build_flash("adam", "esp32s3_wireless", "ota", "RIG-1")
    assert e.value.code == "BUSY"
    rec = w.release("3.5.0", size=4100)
    with pytest.raises(FlashError) as e2:
        w.flash.start_flash("adam", rec["id"], "ota", "RIG-1")                              # a flash request while a Build & Flash runs
    assert e2.value.code == "BUSY"
    w.hooks = [finish(w)]
    gate.set()
    assert w.run(first["id"], 120)["state"] == "DONE"


def test_a_flash_request_while_a_plain_build_runs_is_busy(w):
    gate = _gated_builder(w)
    build = w.builder.start("adam")
    rec = w.release("3.5.0", size=4100)
    with pytest.raises(FlashError) as e:
        w.flash.start_flash("adam", rec["id"], "ota", "RIG-1")
    assert e.value.code == "BUSY" and build["id"] in e.value.detail
    with pytest.raises(FlashError) as e2:
        w.flash.start_build_flash("adam", "", "ota", "RIG-1")
    assert e2.value.code == "BUSY"
    gate.set()
    w.builder.wait(build["id"], 60)
    assert w.board.commands == []


def test_a_build_flash_request_while_a_usb_flash_runs_is_busy_and_a_concurrent_double_post_of_the_flash_is_one_job(w):
    rec = w.release("3.1.0")
    w.board.cap = 0
    w.esptool.gate = threading.Event()
    out = []
    ts = [threading.Thread(target=lambda: out.append(w.flash.start_flash("adam", rec["id"], "usb", "RIG-1")["id"])) for _ in range(3)]
    [t.start() for t in ts]
    [t.join(10) for t in ts]
    assert len(set(out)) == 1 and len(w.jobs.recent(10, {"flash"})) == 1
    deadline = time.time() + 5
    while not w.esptool.commands and time.time() < deadline:
        time.sleep(0.01)
    with pytest.raises(FlashError) as e:
        w.flash.start_build_flash("adam", "", "usb", "RIG-1")
    assert e.value.code == "BUSY" and w.builds == []
    w.on_reconnect = lambda: setattr(w.board, "fw", "3.1.0")
    w.esptool.gate.set()
    assert w.run(out[0])["state"] == "DONE"


def test_a_build_that_cannot_start_ends_its_job_instead_of_holding_the_queue_forever(w, monkeypatch):
    with pytest.raises(BuildError) as e:
        w.flash.start_build_flash("adam", "no_such_env", "ota", "RIG-1")
    assert e.value.code == "BAD_ENVIRONMENT" and w.jobs.recent() == []

    def refuse(*a, **k):
        raise BuildError("NO_PLATFORMIO", "PlatformIO Core is not available", 503)
    real_start = w.builder.start
    monkeypatch.setattr(w.builder, "start", refuse)
    with pytest.raises(BuildError):
        w.flash.start_build_flash("adam", "", "ota", "RIG-1")
    job = w.jobs.recent(1)[0]
    assert job["state"] == "FAILED" and "NO_PLATFORMIO" in job["error"] and w.jobs.active() == []
    monkeypatch.setattr(w.builder, "start", real_start)
    w.hooks = [finish(w)]
    last = w.run(w.flash.start_build_flash("adam", "", "ota", "RIG-1")["id"], 120)
    assert last["state"] == "DONE", (last["state"], last["detail"], last["logs"][-4:])      # the queue is free


# ================================================================================================ 6. Historical records
def rows(w):
    return {r["version"]: r for r in build_history(w.fm, w.jobs, w.flash, w.fm.device(), w.board.snapshot())["rows"]}


def test_history_of_a_failed_build_invents_no_release_and_changes_no_other_row(w):
    old = w.release("3.0.5", src="0123456789ab", source="built")
    before = rows(w)
    w.mode = "fail"
    job = w.run(w.flash.start_build_flash("adam", "", "ota", "RIG-1")["id"], 120)
    after = rows(w)
    assert job["state"] == "FAILED" and set(after) == set(before) == {"3.0.5"} and after["3.0.5"]["status"] == before["3.0.5"]["status"] == "BUILT"
    assert after["3.0.5"]["attempts"] == [] and old["id"]


def test_history_of_a_built_but_not_flashed_release_is_built_with_its_source_and_environment(w):
    job = w.builder.wait(w.builder.start("adam", env="esp32s3_wireless")["id"], 60)
    row = rows(w)[job["release"]["version"]]
    assert row["status"] == "BUILT" and row["attempts"] == [] and row["last_result"] is None
    assert row["source_hash"] == job["source_hash"] and row["build_env"] == "esp32s3_wireless" and row["signing"] == "READY"


def test_history_of_a_flashed_and_confirmed_build_is_installed_with_the_verified_identity(w):
    w.hooks = [finish(w)]
    done = w.run(w.flash.start_build_flash("adam", "", "ota", "RIG-1")["id"], 120)
    row = rows(w)[done["version"]]
    assert row["status"] == "INSTALLED" and row["installed"] is True and row["attempts"][-1]["result"] == "INSTALLED_VERIFIED"
    assert row["attempts"][-1]["identity"]["source_matches"] is True and row["attempts"][-1]["source_hash"] == done["source_hash"]


def test_history_of_an_interrupted_install_is_not_an_installed_release(w):
    rec, j = _interrupted_install(w)
    row = rows(w)["3.1.0"]
    assert row["installed"] is False and row["last_result"] == "INTERRUPTED" and row["attempts"][-1]["state"] == "INTERRUPTED" and "INTERRUPTED" in row["attempts"][-1]["reason"]


def test_history_of_an_install_the_validation_could_not_confirm_is_pending_until_the_board_reports_it(w):
    rec = w.release("3.1.0")
    w.hooks = [lambda: w.device_frames(rec["id"], "3.1.0", *OTA_STATES, confirm=False)]
    done = w.run(w.flash.start_flash("adam", rec["id"], "ota", "RIG-1")["id"])
    row = rows(w)["3.1.0"]
    assert done["state"] == "VERIFICATION_PENDING" and row["status"] == "VERIFICATION_PENDING" and row["installed"] is False
    w.board.fw = "3.1.0"                                                                   # later the board itself reports the version: the row follows the board, the attempt stays as recorded
    row = rows(w)["3.1.0"]
    assert row["status"] == "INSTALLED" and row["attempts"][-1]["result"] == "VERIFICATION_PENDING"


def test_the_false_failed_job_pattern_of_10_dec_cannot_be_recorded_again(w):
    """babb17ea8540: the old image re-sent an identity frame during the download and a correct install was recorded FAILED. Now the install is DONE, the history says so, and
    no FAILED result is written for it anywhere."""
    rec = w.release("3.1.0", src="a1b2c3d4e5f6")
    w.board.src = "0000000000aa"
    w.board.cfgx_ts = 1000
    w.board.transport = {"kind": "wifi", "since": 900.0}

    def restarted():
        w.board.cfgx_ts = 1005                                                             # the old image's fresh-looking frame, old fingerprint
        w.device_frames(rec["id"], "3.1.0", *OTA_STATES)
        w.board.transport = {"kind": "wifi", "since": 1010.0}
    w.hooks = [restarted, lambda: (setattr(w.board, "cfgx_ts", 1010), setattr(w.board, "src", "a1b2c3d4e5f6"))]
    done = w.run(w.flash.start_flash("adam", rec["id"], "ota", "RIG-1")["id"])
    assert done["state"] == "DONE"
    assert not [h for h in w.fm.store.history() if h["kind"] == "flash_result" and h["result"] == "FAILED"]
    row = rows(w)["3.1.0"]
    assert row["status"] == "INSTALLED" and [a["result"] for a in row["attempts"]] == ["INSTALLED_VERIFIED"]


# ================================================================================================ 7. Preflight (the existing protections, before compile or transfer)
GATES = [("drive", lambda b: setattr(b, "drive", "RUNNING"), "motor drive is not idle"),
         ("no session", lambda b: setattr(b, "session", False), "no authenticated session"),
         ("motor supply (device block)", lambda b: setattr(b, "blk", "motor supply present"), "motor supply present"),
         ("safety trip", lambda b: setattr(b, "safety", "EMERGENCY_STOP"), "safety trip is latched"),
         ("not connected", lambda b: setattr(b, "connected", False), "not connected")]


@pytest.mark.parametrize("name,setup,expect", GATES, ids=[g[0] for g in GATES])
def test_the_existing_equipment_protections_refuse_before_any_compile_or_transfer(w, name, setup, expect):
    rec = w.release("3.1.0")
    setup(w.board)
    with pytest.raises(FlashError) as e:
        w.flash.start_flash("adam", rec["id"], "ota", "RIG-1")
    assert expect in e.value.detail
    with pytest.raises(FlashError) as e2:
        w.flash.start_build_flash("adam", "", "ota", "RIG-1", ) if name != "not connected" else w.flash.start_build_flash("adam", "", "ota", "RIG-1")
    assert expect in e2.value.detail
    assert w.jobs.recent() == [] and w.builds == [] and w.board.commands == [] and w.esptool.commands == []


def test_a_wrong_device_and_a_supply_on_the_usb_path_are_refused_before_compiling(w):
    w.board.cap = 0
    w.board.volt = 12.0
    with pytest.raises(FlashError) as e:
        w.flash.start_build_flash("adam", "", "usb", "RIG-1")
    assert "motor supply is present" in e.value.detail
    w.board.volt = 0.0
    with pytest.raises(FlashError) as e2:
        w.flash.start_build_flash("adam", "", "usb", "RIG-9")
    assert "not 'RIG-9'" in e2.value.detail and w.builds == [] and w.esptool.commands == [] and w.jobs.recent() == []


# ================================================================================================ 8. The capability warning is advisory
def test_the_capability_warning_never_blocks_and_is_persisted_in_the_job_record(w):
    w.board.edge_model = {"model_loaded": True}                                            # the board has the Edge AI model; the chosen environment does not contain it
    w.hooks = [finish(w)]
    done = w.run(w.flash.start_build_flash("adam", "esp32s3_uart_wireless", "ota", "RIG-1")["id"], 120)
    assert done["state"] == "DONE" and "WARNING" in done["env_reason"] and "Edge Neural AI" in done["env_reason"]
    reread = JobBook(w.jobs.path.parent).get(done["id"])
    assert reread["env_reason"] == done["env_reason"] and reread["env"] == "esp32s3_uart_wireless"
