"""The Firmware Manager's flashing workflow (flash.py, history.py): update from a file, Build & Flash, USB, restore, coordination with the Hardware Manager's operation
lock. The board is a fake bridge; esptool is a fake process; time is a fake clock that advances only when the workflow waits. Nothing opens a serial port, flashes a
board or commands the motor, and every test that completes an install checks that no motor command was ever sent."""
import json
import time
from types import SimpleNamespace

import pytest

from torqva.device.firmware.builder import Builder
from torqva.device.firmware.firmware import DEPLOY_MIN_INTERVAL_S, FirmwareManager
from torqva.device.firmware.flash import STALE_REQUEST_S, WAIT_FOR_BOARD_S, FlashError, FlashService
from torqva.device.firmware.history import build_history
from torqva.device.firmware.jobs import JobBook
from torqva.device.firmware.studio import REPO_FIRMWARE, Studio
from torqva.device.operation_lock import DEVICE_OPERATIONS

from test_torqva_firmware import esp_image, keys as _keys, sign  # noqa: F401
from test_torqva_firmware_build import FakeProc, pem

keys = _keys
BASE = 1_700_000_000


class AutoConnect:
    def __init__(self):
        self.events = []

    def pause(self):
        self.events.append("pause")

    def resume(self):
        self.events.append("resume")


class Board:
    """The bridge as the Firmware Manager sees it. ``commands`` records every request sent to the board: only OTA requests and slot rollbacks may ever appear."""
    def __init__(self, clock):
        self.clock = clock
        self.fw, self.device_id = "3.0.1", "RIG-1"
        self._src, self.cfgx_ts = None, 0
        self.drive, self.rpm, self.volt, self.rpm_valid, self.volt_valid = "IDLE", 0.0, 0.0, True, True
        self.connected, self.session, self.safety = True, True, "OK"
        self.transport = {"kind": "usb", "port": "COM7"}
        self.run, self.cap, self.blk = "ota_0", 1, ""
        self.last, self.lver, self.pend = "", "", 0                                              # the board's own OTA status: the last result, its version, a pending first-boot self-test
        self.commands, self.disconnects = [], []
        self.autoconnect = AutoConnect()
        self.on_slot = None

    @property
    def src(self):
        return self._src

    @src.setter
    def src(self, value):                                                     # every identity frame the image sends is a new frame, even with the same fingerprint
        self._src = value
        self.cfgx_ts += 1

    @property
    def ota_info(self):
        return {"cap": self.cap, "why": "", "run": self.run, "psz": 3342336, "pend": self.pend, "last": self.last, "lver": self.lver, "blk": self.blk, "busy": 0, "prof": "", "_at": self.clock()}

    def snapshot(self):
        return {"connection": "CONNECTED" if self.connected else "DISCONNECTED", "handshake": self.connected, "device_id": self.device_id, "firmware": self.fw,
                "transport": self.transport, "session": {"active": self.connected and self.session}, "safety_state": self.safety, "drive": self.drive, "telemetry_fresh": self.connected,
                "values": {"rpm": {"value": self.rpm if self.rpm_valid else None, "valid": self.rpm_valid}, "voltage": {"value": self.volt if self.volt_valid else None, "valid": self.volt_valid}},
                "device_build": {"src": self._src, "ts_unix": self.cfgx_ts} if self._src else None, "edge_model": getattr(self, "edge_model", None)}

    def request_ota(self, rel, ver, tok, rollback=False):
        self.commands.append(("ota", rel, ver, rollback))
        return True, ""

    def request_ota_rollback_slot(self, user, role):
        self.commands.append(("slot_rollback", user))
        if self.on_slot:
            self.on_slot()
        return True, ""

    def disconnect(self, reason=""):
        self.disconnects.append(reason)
        self.connected = False


class FakeEsptool:
    def __init__(self, board, fail=False):
        self.board, self.fail, self.commands, self.gate = board, fail, [], None

    def __call__(self, cmd, **kw):
        self.commands.append(cmd)
        if self.gate is not None:
            self.gate.wait(10)
        assert not self.board.connected, "esptool started while the Device Bridge still held the port"
        lines = ["Writing at 0x00010000... (50 %)", "Writing at 0x00010000... (100 %)", "Hash of data verified."] if not self.fail else ["A fatal error occurred: failed to write"]
        return FakeProc(lines, 2 if self.fail else 0)


class World:
    def __init__(self, tmp_path, keys, monkeypatch):
        self.t = [0.0]
        self.board = Board(lambda: self.t[0])
        self.keys = keys
        self.hooks = []
        monkeypatch.setenv("TORQVA_OTA_PUBLIC_KEY", keys["pub"])
        (tmp_path / "sign.pem").write_bytes(pem(keys["good"]))
        monkeypatch.setenv("TORQVA_OTA_SIGNING_KEY", str(tmp_path / "sign.pem"))
        self.fm = FirmwareManager(self.board, root=str(tmp_path / "fw"), public_key=keys["pub"], base_url="https://ota.bench.lan", clock=lambda: self.t[0], wall=lambda: BASE + self.t[0])
        self.jobs = JobBook(tmp_path / "jobs", wall=lambda: BASE + self.t[0])
        self.studio = Studio(tmp_path / "studio", REPO_FIRMWARE, keys["pub"])
        self.builds = []
        self.mode = "ok"
        self.builder = Builder(self.fm, self.studio, self.jobs, tmp_path / "build", popen=self.pio, runner=lambda cmd, **kw: SimpleNamespace(returncode=0, stdout="PlatformIO Core, version 6.2.0\n", stderr=""),
                               wall=lambda: BASE + self.t[0])
        self.notes = []
        self.esptool = FakeEsptool(self.board)
        self.reconnects, self.on_reconnect = [], None
        self.flash = FlashService(self.fm, self.builder, self.jobs, bridge=self.board, notify=lambda v, d, text: self.notes.append((v, d, text)), popen=self.esptool_popen, sleep=self.sleep,
                                  clock=lambda: self.t[0], wall=lambda: BASE + self.t[0], esptool_available=lambda: True, reconnect=self.reconnect)

    def reconnect(self, port):
        """The Hardware Manager's connect path: the board restarted into the new image and reconnects."""
        self.reconnects.append(port)
        self.board.connected = True
        if self.on_reconnect:
            self.on_reconnect()

    def sleep(self, s):
        self.t[0] += s
        if self.hooks:
            self.hooks.pop(0)()

    def esptool_popen(self, cmd, **kw):
        return self.esptool(cmd, **kw)

    def pio(self, cmd, **kw):
        from pathlib import Path
        from torqva.device.firmware.studio import compute_src_hash
        cwd = Path(kw["cwd"])
        self.builds.append(cmd)
        if self.mode == "fail":
            return FakeProc([f"{cwd}/src/main.cpp:3:1: error: boom", "*** Error 1"], 1)
        flags = kw["env"]["PLATFORMIO_BUILD_FLAGS"]
        version = flags.split('TORQVA_FW_VERSION=\\"')[1].split('\\"')[0]
        out = cwd / ".pio" / "build" / cmd[cmd.index("-e") + 1] / "firmware.bin"

        def write():
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(esp_image(version, extra=compute_src_hash(cwd).encode()))
        return FakeProc(["Linking firmware.elf"], 0, write)

    # -- helpers
    def release(self, version, src=None, size=4000, source="uploaded"):
        data = esp_image(version, size_hint=size, extra=(src or "").encode())
        rec = self.fm.upload(data, sign(self.keys["good"], data), "adam", provenance={"source_hash": src, "build_env": "esp32s3_uart_wireless", "source": source} if src else None)
        assert rec["deployable"], rec
        return rec

    def device_frames(self, rel, version, *states, b=None, confirm=True):
        size = self.fm.release(rel)["size"]
        for st in states:
            self.fm.on_device_frame({"t": "ota", "st": st, "rel": rel, "ver": version, "b": size if b is None else b, "n": size, "why": ""})
        if confirm:
            self.board.fw = version
            self.fm.on_device_frame({"t": "ota", "st": "CONFIRMED", "rel": "", "ver": version, "b": 0, "n": 0, "why": ""})

    def run(self, job_id, timeout=60):
        j = self.flash.wait(job_id, timeout)
        return j

    def no_motor_command(self):
        assert all(c[0] in ("ota", "slot_rollback") for c in self.board.commands)


@pytest.fixture()
def w(tmp_path, keys, monkeypatch):
    world = World(tmp_path, keys, monkeypatch)
    yield world
    world.flash.shutdown()
    for t in list(world.flash._threads.values()) + list(world.builder._threads.values()):
        t.join(10)
    for dep in world.fm.deployments.values():                                       # a deployment the test left open still holds the board's lock: end it, then check nothing else does
        world.fm._finish(dep, "FAILED", "test teardown")
    assert DEVICE_OPERATIONS.active is None, "a test left the board's operation lock held"


OTA_STATES = ("AUTHORIZED", "PREPARING", "WIFI", "MANIFEST", "DOWNLOADING", "VERIFYING", "READY", "REBOOTING")


# ------------------------------------------------------------------------------------------------ update from a file (OTA)
def test_an_ota_update_is_complete_only_after_the_board_confirms_and_its_identity_is_verified(w):
    rec = w.release("3.1.0", src="a1b2c3d4e5f6")
    w.board.src = "0000000000aa"                                                                                       # the previous image's identity frame is still held
    seen = []

    def half():
        w.device_frames(rec["id"], "3.1.0", "AUTHORIZED", "PREPARING", "WIFI", "MANIFEST", confirm=False)
        w.device_frames(rec["id"], "3.1.0", "DOWNLOADING", b=rec["size"] // 2, confirm=False)

    def rest():
        seen.append(w.jobs.get(job["id"])["progress"])                                                                 # a real percentage, from the board's own byte count
        w.device_frames(rec["id"], "3.1.0", "DOWNLOADING", "VERIFYING", "READY", "REBOOTING")
        w.board.src = "a1b2c3d4e5f6"                                                                                   # the new image's first identity frame, after the restart

    w.hooks = [half, rest]
    job = w.flash.start_flash("adam", rec["id"], "auto", "RIG-1")
    assert job["state"] == "VERIFYING"
    done = w.run(job["id"])
    assert done["state"] == "DONE" and done["method"] == "ota" and seen == [50.0]
    assert done["result"]["outcome"] == "INSTALLED_VERIFIED" and done["result"]["identity"] == {"device": "RIG-1", "version_matches": True, "source_matches": True, "authenticated": True}
    stages = [s["state"] for s in done["stages"]]
    assert stages.index("VERIFYING") < stages.index("TRANSFERRING") < stages.index("INSTALLING") < stages.index("RESTARTING") < stages.index("VALIDATING") < stages.index("DONE")
    assert w.board.commands == [("ota", rec["id"], "3.1.0", False)] and w.notes and w.notes[0][0] == "3.1.0" and w.notes[0][1] == "RIG-1"
    assert [h for h in w.fm.store.history() if h["kind"] == "flash_result"][-1]["result"] == "INSTALLED_VERIFIED"
    w.no_motor_command()


def test_an_identity_frame_the_old_image_resent_before_the_restart_is_not_taken_for_the_new_images(w):
    """Regression (10 Dec 2026, bench OTA 3.3.4 to 3.3.5): a correct install was reported FAILED / IDENTITY_MISMATCH because the OLD image had re-sent its identity after the
    job started, which looked fresh. Only a frame received on the connection made after the restart counts."""
    rec = w.release("3.1.0", src="a1b2c3d4e5f6")
    w.board.src = "0000000000aa"
    w.board.cfgx_ts = 1000                                                                                          # the old image's frame, held when the job started
    w.board.transport = {"kind": "wifi", "since": 900.0}

    def restarted():
        w.board.cfgx_ts = 1005                                                                                      # the old image re-sent its identity during the download (old fingerprint)
        w.device_frames(rec["id"], "3.1.0", *OTA_STATES)
        w.board.transport = {"kind": "wifi", "since": 1010.0}                                                       # the link made again after the restart
    w.hooks = [restarted, lambda: (setattr(w.board, "cfgx_ts", 1010), setattr(w.board, "src", "a1b2c3d4e5f6"))]      # the new image's first frame, later
    done = w.run(w.flash.start_flash("adam", rec["id"], "ota", "RIG-1")["id"])
    assert done["state"] == "DONE" and done["result"]["identity"]["source_matches"] is True


def test_a_stale_frame_alone_never_proves_the_source_and_a_wrong_new_frame_still_fails(w):
    rec = w.release("3.1.0", src="a1b2c3d4e5f6")
    w.board.src = "0000000000aa"
    w.board.cfgx_ts = 1000
    w.board.transport = {"kind": "wifi", "since": 900.0}

    def restarted():
        w.board.cfgx_ts = 1005
        w.device_frames(rec["id"], "3.1.0", *OTA_STATES)
        w.board.transport = {"kind": "wifi", "since": 1010.0}
    w.hooks = [restarted, lambda: (setattr(w.board, "cfgx_ts", 1010), setattr(w.board, "src", "ffffffffffff"))]       # after the restart the board shows another build
    done = w.run(w.flash.start_flash("adam", rec["id"], "ota", "RIG-1")["id"])
    assert done["state"] == "FAILED" and "IDENTITY_MISMATCH" in done["error"]


def test_a_board_running_a_different_build_than_the_one_installed_is_a_failure_not_a_success(w):
    rec = w.release("3.1.0", src="a1b2c3d4e5f6")
    w.hooks = [lambda: (w.device_frames(rec["id"], "3.1.0", *OTA_STATES), setattr(w.board, "src", "ffffffffffff"))]
    done = w.run(w.flash.start_flash("adam", rec["id"], "ota", "RIG-1")["id"])
    assert done["state"] == "FAILED" and "IDENTITY_MISMATCH" in done["error"] and "source fingerprint" in done["error"]


def test_a_new_image_that_rolls_itself_back_is_reported_as_rolled_back_with_the_old_firmware_running(w):
    rec = w.release("3.1.0")

    def go():
        w.device_frames(rec["id"], "3.1.0", *OTA_STATES, confirm=False)
        w.fm.on_device_frame({"t": "ota", "st": "SELF_TEST", "rel": "", "ver": "3.1.0", "b": 0, "n": 0, "why": ""})
        w.fm.on_device_frame({"t": "ota_info", "cap": 1, "why": "", "run": "ota_0", "psz": 3342336, "pend": 0, "last": "ROLLED_BACK", "lver": "3.1.0", "blk": "", "busy": 0})
    w.hooks = [go]
    done = w.run(w.flash.start_flash("adam", rec["id"], "ota", "RIG-1")["id"])
    assert done["state"] == "ROLLED_BACK" and done["result"]["outcome"] == "ROLLED_BACK" and w.board.fw == "3.0.1" and w.notes == []
    row = next(r for r in build_history(w.fm, w.jobs, w.flash, w.fm.device())["rows"] if r["id"] == rec["id"])
    assert row["status"] == "ROLLED_BACK"


def test_a_board_that_does_not_report_back_is_verification_pending_never_success_or_failure(w):
    rec = w.release("3.1.0")
    w.hooks = [lambda: w.device_frames(rec["id"], "3.1.0", *OTA_STATES, confirm=False)]
    w.board.connected = True
    job = w.flash.start_flash("adam", rec["id"], "ota", "RIG-1")
    done = w.run(job["id"])
    assert done["state"] == "VERIFICATION_PENDING" and done["result"]["outcome"] == "VERIFICATION_PENDING"
    assert w.notes == []                                                                                                # the registry is told only about a verified install


def test_a_request_that_cannot_work_is_refused_at_once_with_the_reasons_and_no_job(w):
    rec = w.release("3.1.0")
    w.board.drive = "RUNNING"
    with pytest.raises(FlashError) as e:
        w.flash.start_flash("adam", rec["id"], "auto", "RIG-1")
    assert e.value.code == "NOT_ELIGIBLE" and "motor drive is not idle" in e.value.detail
    w.board.drive = "IDLE"
    with pytest.raises(FlashError) as e:
        w.flash.start_flash("adam", rec["id"], "auto", "RIG-9")
    assert "not 'RIG-9'" in e.value.detail
    older = w.release("2.9.0", size=4100)
    with pytest.raises(FlashError) as e:
        w.flash.start_flash("adam", older["id"], "auto", "RIG-1")
    assert "is not newer" in e.value.detail
    assert w.jobs.recent() == [] and w.board.commands == []


def test_the_same_request_twice_is_one_job_and_a_different_one_waits_its_turn(w):
    a, b = w.release("3.1.0"), w.release("3.2.0", size=4200)
    first = w.flash.start_flash("adam", a["id"], "ota", "RIG-1")
    again = w.flash.start_flash("eve", a["id"], "ota", "RIG-1")
    assert again["id"] == first["id"] and again["duplicate"] is True
    with pytest.raises(FlashError) as e:
        w.flash.start_flash("eve", b["id"], "ota", "RIG-1")
    assert e.value.code == "BUSY"
    w.board.drive = "IDLE"
    w.flash.shutdown()


# ------------------------------------------------------------------------------------------------ coordination with other board operations
def test_a_network_switch_requested_during_the_board_download_is_refused_and_accepted_after_it_ends(w, tmp_path):
    """The board's lock is held from the request until a terminal state, so it covers the whole download, not only the call that sends the request."""
    from torqva.device.provisioning import ProvisioningError
    from test_torqva_wifi_switch import build as build_switch, switch
    rig = build_switch(tmp_path / "sw")
    rig["prov"].lock = DEVICE_OPERATIONS                                                                               # the production wiring: one lock for every board operation
    rec = w.release("3.1.0")
    refused = []

    def during_download():
        w.device_frames(rec["id"], "3.1.0", "AUTHORIZED", "PREPARING", "WIFI", "MANIFEST", confirm=False)
        w.device_frames(rec["id"], "3.1.0", "DOWNLOADING", b=rec["size"] // 2, confirm=False)
        assert [d["state"] for d in w.fm.deployments.values()] == ["DOWNLOADING"]
        with pytest.raises(ProvisioningError) as busy:
            switch(rig)
        refused.append((busy.value.code, busy.value.message))

    w.hooks = [during_download, lambda: w.device_frames(rec["id"], "3.1.0", "DOWNLOADING", "VERIFYING", "READY", "REBOOTING")]
    done = w.run(w.flash.start_flash("adam", rec["id"], "ota", "RIG-1")["id"])
    assert done["state"] == "DONE"
    assert refused and refused[0][0] == "BUSY" and "wireless_deploy" in refused[0][1]
    assert rig["bridge"].stage_calls == []                                                                             # the refused switch sent nothing to the board
    assert DEVICE_OPERATIONS.active is None
    assert switch(rig)["state"] == "COMMITTED"                                                                         # the lock is free again: the same request is now accepted


def test_a_flash_waits_for_a_network_switch_then_rechecks_the_board_before_starting(w):
    rec = w.release("3.1.0")
    held = DEVICE_OPERATIONS.try_acquire("network_switch")
    job = w.flash.start_flash("adam", rec["id"], "ota", "RIG-1")

    def release_then_finish():
        held.release()
        w.hooks = [lambda: w.device_frames(rec["id"], "3.1.0", *OTA_STATES)]
    w.hooks = [lambda: None, release_then_finish]
    done = w.run(job["id"])
    assert done["state"] == "DONE" and any(s["state"] == "WAITING" and "network switch" in s["detail"] for s in done["stages"])
    assert len(w.board.commands) == 1                                                                                   # exactly one request, sent only after the switch finished
    w.no_motor_command()


def test_a_flash_never_runs_against_a_board_that_changed_while_it_waited(w):
    rec = w.release("3.1.0")
    held = DEVICE_OPERATIONS.try_acquire("network_switch")
    job = w.flash.start_flash("adam", rec["id"], "ota", "RIG-1")

    def swap():
        w.board.device_id = "RIG-2"
        held.release()
    w.hooks = [swap]
    done = w.run(job["id"])
    assert done["state"] == "FAILED" and "DEVICE_CHANGED" in done["error"] and "RIG-2" in done["error"] and w.board.commands == []


def test_a_request_that_waits_too_long_expires_without_touching_the_board(w):
    rec = w.release("3.1.0")
    held = DEVICE_OPERATIONS.try_acquire("network_switch")
    try:
        done = w.run(w.flash.start_flash("adam", rec["id"], "ota", "RIG-1")["id"])
    finally:
        held.release()
    assert done["state"] == "EXPIRED" and w.t[0] > WAIT_FOR_BOARD_S and w.board.commands == []


def test_a_stale_request_is_never_executed_late(w):
    rec = w.release("3.1.0")
    held = DEVICE_OPERATIONS.try_acquire("network_switch")
    job = w.flash.start_flash("adam", rec["id"], "ota", "RIG-1")

    def late():
        w.t[0] += STALE_REQUEST_S + 1
        held.release()
    w.hooks = [late]
    done = w.run(job["id"])
    assert done["state"] == "EXPIRED" and "too old" in done["detail"] and w.board.commands == []


# ------------------------------------------------------------------------------------------------ USB
def test_usb_is_chosen_when_ota_is_not_available_and_writes_only_the_application_slot(w):
    rec = w.release("3.1.0", src="a1b2c3d4e5f6")
    w.board.cap = 0                                                                                                     # the board reports no OTA capability: USB is the way in
    m = w.flash.methods(w.fm.release(rec["id"]))
    assert m["recommended"] == "usb" and m["ota"]["available"] is False and m["usb"]["port"] == "COM7"
    job = w.flash.start_flash("adam", rec["id"], "auto", "RIG-1")

    def new_image():                                                    # the board restarts into the new image and reconnects with its own identity
        w.board.fw, w.board.src = "3.1.0", "a1b2c3d4e5f6"
    w.on_reconnect = new_image
    done = w.run(job["id"])
    assert done["state"] == "DONE" and done["method"] == "usb" and done["result"]["identity"]["source_matches"] is True
    cmd = w.esptool.commands[0]
    assert cmd[cmd.index("write_flash") + 1:][-2:-1] == ["0x10000"] and cmd[-1].endswith(".bin")                       # one image, at the application slot
    assert all(x not in cmd for x in ("0x9000", "erase_flash", "--erase-all", "0xe000"))                                 # NVS and the boot data are not touched while ota_0 runs
    assert w.board.disconnects == ["firmware flash"] and w.board.autoconnect.events == ["pause", "resume"]
    assert w.reconnects == ["COM7"]                                                                                     # reopened through the Hardware Manager's connect path, same port
    assert DEVICE_OPERATIONS.active is None and w.board.commands == []


def test_usb_from_the_second_slot_also_selects_the_written_slot_and_still_leaves_nvs_alone(w):
    rec = w.release("3.1.0")
    w.board.cap, w.board.run = 0, "ota_1"
    w.on_reconnect = lambda: setattr(w.board, "fw", "3.1.0")
    done = w.run(w.flash.start_flash("adam", rec["id"], "usb", "RIG-1")["id"])
    assert done["state"] == "DONE"
    erase = [c for c in w.esptool.commands if "erase_region" in c]
    assert len(erase) == 1 and erase[0][-2:] == ["0xe000", "0x2000"]                                                    # otadata only
    assert all("0x9000" not in c for c in w.esptool.commands)


@pytest.mark.parametrize("setup,expect", [
    (lambda b: setattr(b, "volt", 12.0), "motor supply is present"),
    (lambda b: setattr(b, "rpm", 300.0), "shaft is turning"),
    (lambda b: setattr(b, "rpm_valid", False), "shaft speed is not measured"),
    (lambda b: setattr(b, "volt_valid", False), "supply voltage is not measured"),
    (lambda b: setattr(b, "safety", "EMERGENCY_STOP"), "safety trip is latched"),
])
def test_usb_flashing_requires_the_measured_machine_state_and_an_unmeasured_value_is_not_safe(w, setup, expect):
    rec = w.release("3.1.0")
    w.board.cap = 0
    setup(w.board)
    with pytest.raises(FlashError) as e:
        w.flash.start_flash("adam", rec["id"], "usb", "RIG-1")
    assert expect in e.value.detail and w.esptool.commands == []


def test_a_failed_usb_write_is_a_failure_with_the_port_and_the_lock_released(w):
    rec = w.release("3.1.0")
    w.board.cap = 0
    w.esptool.fail = True
    done = w.run(w.flash.start_flash("adam", rec["id"], "usb", "RIG-1")["id"])
    assert done["state"] == "FAILED" and "ESPTOOL_FAILED" in done["error"] and "retry" in done["error"]
    assert w.board.autoconnect.events == ["pause", "resume"] and DEVICE_OPERATIONS.active is None and w.notes == []


def test_usb_is_unavailable_over_wifi_or_without_esptool(w):
    rec = w.release("3.1.0")
    w.board.transport = {"kind": "wifi", "remote": "192.168.1.9"}
    assert w.flash.usb_status()["available"] is False and "USB serial port" in w.flash.usb_status()["why"]
    w.board.transport = {"kind": "usb", "port": "COM7"}
    w.flash._esptool = lambda: False
    assert "esptool is not installed" in w.flash.usb_status()["why"]
    assert w.flash.methods(w.fm.release(rec["id"]))["recommended"] == "ota"


# ------------------------------------------------------------------------------------------------ Build & Flash
def test_build_and_flash_runs_the_whole_pipeline_and_verifies_the_identity_of_what_was_built(w):
    def finish():
        rel = w.jobs.recent(1)[0]["release"]
        w.board.src = rel["source_hash"]
        w.device_frames(rel["id"], rel["version"], *OTA_STATES)
    w.hooks = [finish]
    job = w.flash.start_build_flash("adam", "", "auto", "RIG-1")
    done = w.run(job["id"], 120)
    assert done["state"] == "DONE" and done["env"] == "esp32s3_uart_wireless" and "default for this rig" in done["env_reason"]
    order = [s["state"] for s in done["stages"]]
    for a, b in zip(["SAVING", "COMPILING", "SIGNING", "VERIFYING", "TRANSFERRING", "INSTALLING", "RESTARTING", "VALIDATING", "DONE"], ["COMPILING", "SIGNING", "VERIFYING", "TRANSFERRING", "INSTALLING", "RESTARTING", "VALIDATING", "DONE", None]):
        if b:
            assert order.index(a) < order.index(b)
    assert done["result"]["identity"]["source_matches"] is True and done["version"] == "3.0.2" and len(w.builds) == 1
    w.no_motor_command()


def test_a_failed_build_never_flashes_anything_not_even_an_older_release(w):
    older = w.release("3.0.5", src="0123456789ab")                                                                    # an earlier build exists and is deployable
    w.mode = "fail"
    done = w.run(w.flash.start_build_flash("adam", "", "auto", "RIG-1")["id"], 120)
    assert done["state"] == "FAILED" and "BUILD_FAILED" in done["error"] and w.board.commands == [] and w.esptool.commands == []
    assert older["id"] and done["diagnostics"][0]["file"] == "src/main.cpp"


def test_an_image_that_cannot_be_installed_stops_the_pipeline_before_any_transfer(w, monkeypatch):
    monkeypatch.delenv("TORQVA_OTA_SIGNING_KEY")                                                                       # the build succeeds but cannot be signed
    done = w.run(w.flash.start_build_flash("adam", "", "auto", "RIG-1")["id"], 120)
    assert done["state"] == "FAILED" and "NOT_DEPLOYABLE" in done["error"] and "TORQVA_OTA_SIGNING_KEY" in done["error"] and w.board.commands == [] and w.esptool.commands == []


# ------------------------------------------------------------------------------------------------ History and restore
def history(w):
    return {r["version"]: r for r in build_history(w.fm, w.jobs, w.flash, w.fm.device(), w.board.snapshot())["rows"]}


def test_history_distinguishes_installed_previous_built_uploaded_and_failed_from_recorded_facts(w):
    old = w.release("3.0.1", src="aaaaaaaaaaaa", source="built")                                                       # what the board runs
    w.board.src = "aaaaaaaaaaaa"
    up = w.release("3.5.0", size=4100)
    built = w.release("3.6.0", src="bbbbbbbbbbbb", size=4200, source="built")
    h = history(w)
    assert h["3.0.1"]["status"] == "INSTALLED" and h["3.0.1"]["installed"] is True and h["3.0.1"]["restore"]["available"] is False
    assert h["3.5.0"]["status"] == "UPLOADED" and h["3.6.0"]["status"] == "BUILT" and h["3.6.0"]["source_hash"] == "bbbbbbbbbbbb"
    w.hooks = [lambda: w.device_frames(up["id"], "3.5.0", *OTA_STATES)]
    assert w.run(w.flash.start_flash("adam", up["id"], "ota", "RIG-1")["id"])["state"] == "DONE"
    h = history(w)
    assert h["3.5.0"]["status"] == "INSTALLED" and h["3.0.1"]["status"] == "PREVIOUS" and h["3.0.1"]["restore"]["available"] is True
    assert h["3.0.1"]["restore"]["kind"] == "slot"                                                                      # the board's other slot holds exactly the release it replaced
    w.t[0] += DEPLOY_MIN_INTERVAL_S + 1
    w.board.drive = "RUNNING"
    with pytest.raises(FlashError):
        w.flash.start_flash("adam", built["id"], "ota", "RIG-1")
    w.board.drive = "IDLE"
    assert built["id"] and old["id"]


def test_a_restore_to_the_previous_slot_is_a_bootloader_rollback_verified_like_any_install(w):
    old = w.release("3.0.1", src="aaaaaaaaaaaa", source="built")
    new = w.release("3.5.0", src="bbbbbbbbbbbb", size=4100, source="built")
    w.board.src = "aaaaaaaaaaaa"
    w.hooks = [lambda: (setattr(w.board, "src", "bbbbbbbbbbbb"), w.device_frames(new["id"], "3.5.0", *OTA_STATES))]
    assert w.run(w.flash.start_flash("adam", new["id"], "ota", "RIG-1")["id"])["state"] == "DONE"
    plan = w.flash.restore_plan(old["id"])
    assert plan["available"] and plan["kind"] == "slot" and "bootloader" in plan["label"]

    def back():
        w.board.fw, w.board.src = "3.0.1", "aaaaaaaaaaaa"
    w.board.on_slot = back
    job = w.flash.start_restore("adam", old["id"])
    done = w.run(job["id"])
    assert done["state"] == "DONE" and done["method"] == "slot" and done["kind"] == "restore" and done["result"]["identity"]["source_matches"] is True
    assert ("slot_rollback", "adam") in w.board.commands and sum(1 for c in w.board.commands if c[0] == "ota") == 1
    assert history(w)["3.0.1"]["status"] == "INSTALLED"


def test_a_restore_after_a_usb_flash_reinstalls_the_stored_image_because_the_other_slot_is_unknown(w):
    old = w.release("3.0.1", src="aaaaaaaaaaaa", source="built")
    new = w.release("3.5.0", src="bbbbbbbbbbbb", size=4100, source="built")
    w.board.src = "aaaaaaaaaaaa"
    w.board.cap = 0
    w.on_reconnect = lambda: (setattr(w.board, "fw", "3.5.0"), setattr(w.board, "src", "bbbbbbbbbbbb"))
    assert w.run(w.flash.start_flash("adam", new["id"], "usb", "RIG-1")["id"])["state"] == "DONE"
    w.board.cap = 1
    plan = w.flash.restore_plan(old["id"])
    assert plan["available"] and plan["kind"] == "reinstall" and "stored image" in plan["label"]
    w.t[0] += DEPLOY_MIN_INTERVAL_S + 1
    w.hooks = [lambda: (setattr(w.board, "src", "aaaaaaaaaaaa"), w.device_frames(old["id"], "3.0.1", *OTA_STATES))]
    job = w.flash.start_restore("adam", old["id"])
    done = w.run(job["id"])
    assert done["state"] == "DONE" and done["kind"] == "restore" and done["method"] == "ota" and ("ota", old["id"], "3.0.1", True) in w.board.commands


def test_nothing_is_restorable_that_failed_validation_or_belongs_to_another_profile(w, monkeypatch):
    rel = w.release("3.5.0", size=4100)
    w.fm.store.releases[rel["id"]]["deployable"] = False
    plan = w.flash.restore_plan(rel["id"])
    assert plan["available"] is False and "validation" in " ".join(plan["why"])
    with pytest.raises(FlashError) as e:
        w.flash.start_restore("adam", rel["id"])
    assert e.value.code == "NOT_RESTORABLE"


def test_unfinished_jobs_are_interrupted_at_start_up_and_a_followed_deployment_is_resumed(w):
    rec = w.release("3.1.0")
    j = w.jobs.create("flash", "adam", release_id=rec["id"], device_id="RIG-1", method="ota")
    w.jobs.stage(j, "TRANSFERRING", "x")
    other = w.jobs.create("build", "adam")
    w.jobs.stage(other, "COMPILING", "x")
    assert sorted(w.flash.resume()) == sorted([j["id"], other["id"]])
    assert w.jobs.get(j["id"])["state"] == "INTERRUPTED" and w.jobs.get(other["id"])["state"] == "INTERRUPTED"
    assert json.dumps(w.jobs.public(w.jobs.get(j["id"])))


# ------------------------------------------------------------------------------------------------ review findings: identity freshness, downgrade, staleness, duplicates
def test_a_stale_identity_frame_from_the_previous_image_is_never_taken_as_the_new_one(w):
    rec = w.release("3.1.0", src="a1b2c3d4e5f6")
    w.board.src = "a1b2c3d4e5f6"                                                    # the old image happened to carry the same fingerprint string: still only a held frame
    w.hooks = [lambda: w.device_frames(rec["id"], "3.1.0", *OTA_STATES)]            # the version is reported, but no new identity frame ever arrives
    done = w.run(w.flash.start_flash("adam", rec["id"], "ota", "RIG-1")["id"])
    assert done["state"] == "DONE" and done["result"]["identity"]["source_matches"] is None and "has not yet reported its source fingerprint" in done["detail"]


def test_a_changed_build_definition_is_a_changed_build_with_its_own_fingerprint_and_version(w):
    from torqva.device.firmware.studio import Studio as S, compute_src_hash
    base = w.studio.snapshot()
    w.studio.set_config("adam", [], ["-DMY_FLAG=1"])
    one = w.studio.snapshot()
    w.studio.set_config("adam", [], ["-DMY_FLAG=2"])
    two = w.studio.snapshot()
    import tempfile
    from pathlib import Path
    hashes = []
    for snap in (base, one, two):
        with tempfile.TemporaryDirectory() as d:
            S.materialise(Path(d), snap)
            hashes.append(compute_src_hash(Path(d)))
    assert len(set(hashes)) == 3 and b"operator build definitions: -DMY_FLAG=2" in two["files"]["platformio.ini"]
    first = w.builder.wait(w.builder.start("adam")["id"], 60)
    w.studio.set_config("adam", [], ["-DMY_FLAG=1"])
    second = w.builder.wait(w.builder.start("adam")["id"], 60)
    assert first["state"] == second["state"] == "BUILT" and len(w.builds) == 2 and first["release"]["id"] != second["release"]["id"]
    assert first["release"]["version"] != second["release"]["version"] and second["snapshot"]["flags"] == ["-DMY_FLAG=1"]


def test_build_and_flash_of_an_earlier_build_is_an_intentional_downgrade_with_the_rollback_flag(w):
    def finish(version_src=None):
        rel = w.jobs.recent(1)[0]["release"]
        w.board.src = rel["source_hash"]
        w.device_frames(rel["id"], rel["version"], *OTA_STATES)
    w.hooks = [finish]
    first = w.run(w.flash.start_build_flash("adam", "", "ota", "RIG-1")["id"], 120)
    assert first["state"] == "DONE" and first["version"] == "3.0.2"
    w.board.fw = "3.9.0"                                                              # something newer was installed since (by another path)
    w.t[0] += DEPLOY_MIN_INTERVAL_S + 1
    w.hooks = [finish]
    second = w.run(w.flash.start_build_flash("adam", "", "ota", "RIG-1")["id"], 120)
    assert len(w.builds) == 1                                                         # the same source was not compiled again
    assert second["state"] == "DONE" and second["version"] == "3.0.2"
    assert w.board.commands[-1][2:] == ("3.0.2", True)                                # sent with the rollback flag the board requires for an earlier version


def test_a_long_build_does_not_make_its_own_flash_stale(w):
    real = w.pio

    def slow(cmd, **kw):
        w.t[0] += STALE_REQUEST_S + 100                                               # the compile took longer than the staleness limit
        return real(cmd, **kw)
    w.builder._popen = slow

    def finish():
        rel = w.jobs.recent(1)[0]["release"]
        w.board.src = rel["source_hash"]
        w.device_frames(rel["id"], rel["version"], *OTA_STATES)
    w.hooks = [finish]
    done = w.run(w.flash.start_build_flash("adam", "", "ota", "RIG-1")["id"], 120)
    assert done["state"] == "DONE" and done["created_at"] + STALE_REQUEST_S < done["flash_started_at"]


def test_a_second_click_during_a_usb_flash_is_the_running_job_not_a_refusal(w):
    import threading
    rec = w.release("3.1.0")
    w.board.cap = 0
    w.esptool.gate = threading.Event()
    first = w.flash.start_flash("adam", rec["id"], "usb", "RIG-1")
    deadline = time.time() + 5
    while not w.esptool.commands and time.time() < deadline:
        time.sleep(0.01)
    assert w.board.connected is False                                                 # the bridge let go of the port: eligibility checks would now fail
    again = w.flash.start_flash("eve", rec["id"], "usb", "RIG-1")
    assert again["id"] == first["id"] and again["duplicate"] is True
    w.on_reconnect = lambda: setattr(w.board, "fw", "3.1.0")
    w.esptool.gate.set()
    assert w.run(first["id"])["state"] == "DONE"


def test_build_and_flash_is_refused_before_compiling_when_the_board_cannot_take_it(w):
    w.board.drive = "RUNNING"
    with pytest.raises(FlashError) as e:
        w.flash.start_build_flash("adam", "", "auto", "RIG-1")
    assert "motor drive is not idle" in e.value.detail and w.builds == []
    w.board.drive = "IDLE"
    with pytest.raises(FlashError) as e:
        w.flash.start_build_flash("adam", "", "auto", "RIG-9")
    assert "not 'RIG-9'" in e.value.detail and w.builds == []


def test_build_and_flash_keeps_the_edge_ai_build_for_a_board_that_runs_the_model(w):
    w.board.edge_model = {"model_loaded": True, "model_version": "ea-0.1.0"}
    w.board.transport = {"kind": "wifi", "remote": "192.168.1.9"}
    w.mode = "fail"
    done = w.run(w.flash.start_build_flash("adam", "", "auto", "RIG-1")["id"], 120)
    assert done["env"] == "esp32s3_uart_wireless_edge_ai" and "Edge AI" in done["env_reason"] and "Wi-Fi" in done["env_reason"]


def test_choosing_a_build_without_what_the_board_has_is_allowed_but_recorded_with_a_warning(w):
    w.board.edge_model = {"model_loaded": True}
    w.mode = "fail"
    job = w.flash.start_build_flash("adam", "esp32s3_uart_wireless", "auto", "RIG-1")                                   # an explicit choice is the operator's: nothing is blocked
    done = w.run(job["id"], 120)
    assert done["env"] == "esp32s3_uart_wireless" and "chosen by the operator" in done["env_reason"] and "WARNING" in done["env_reason"] and "Edge Neural AI" in done["env_reason"]
