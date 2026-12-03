"""RFID key management: wire frame, device model, command plumbing, roles and the guarantee that key commands never reach the motor path."""
import hashlib
import json
import os
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

os.environ.setdefault("PYTEST_CURRENT_TEST", "x")
sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent))

from torqva.access.auth import TokenAuth  # noqa: E402
from torqva.api.routes import create_router  # noqa: E402
from torqva.device.transport import MemoryTransport  # noqa: E402
from torqva.device.wire_protocol import FrameError, parse_frame  # noqa: E402
from torqva.service import SimulationService  # noqa: E402
from torqva.telemetry.device_state import Conn, DeviceModel  # noqa: E402
from test_torqva_p16_serial import status, wait  # noqa: E402

H1, H2 = "795860dc1264b03e", "00000000abcdef01"


def keys_frame(seq=1, keys=(H1,), enr=0, left=0, sv=1):
    return json.dumps({"t": "rfid_keys", "seq": seq, "ts": seq * 1000, "n": len(keys), "max": 8, "enr": enr, "left": left, "sv": sv, "keys": list(keys)})


def test_keys_frame_accepts_only_pseudonymous_hashes():
    f = parse_frame(keys_frame(keys=(H1, H2), enr=1, left=12))
    assert f["keys"] == [H1, H2] and f["enr"] == 1 and f["left"] == 12
    for bad in (keys_frame(keys=("04a1b2c3",)), keys_frame(keys=("ZZ5860dc1264b03e",)), json.dumps({"t": "rfid_keys", "seq": 1, "ts": 1, "n": 9, "max": 8, "enr": 0, "left": 0, "keys": [H1] * 9})):
        with pytest.raises(FrameError):
            parse_frame(bad)


def test_device_model_exposes_registered_keys_enrolment_and_persistence_state():
    m = DeviceModel(); m.conn = Conn.CONNECTED
    assert m.snapshot(1.0)["rfid"]["keys"] is None
    m.ingest(parse_frame(keys_frame(keys=(H1,), enr=1, left=14)), 1.0, 100.0)
    k = m.snapshot(1.5)["rfid"]["keys"]
    assert k["keys"] == [H1] and k["enrolling"] is True and k["left_s"] == 14 and k["persisted"] is True and k["stale"] is False
    m.ingest(parse_frame(keys_frame(seq=2, keys=(H1,), sv=0)), 2.0, 101.0)
    assert m.snapshot(2.1)["rfid"]["keys"]["persisted"] is False
    assert m.snapshot(30.0)["rfid"]["keys"]["stale"] is True


def test_enrol_tap_events_are_decoded():
    m = DeviceModel(); m.conn = Conn.CONNECTED
    ev = json.dumps({"t": "rfid", "seq": 1, "ts": 5, "ev": "TAP", "rdr": 1, "auth": 0, "tag": H1, "act": "ENROLL", "rsn": "KEY_ENROLLED"})
    m.ingest(parse_frame(ev), 1.0, 100.0)
    e = m.snapshot(1.1)["rfid"]["events"][-1]
    assert e["action"] == "ENROLL" and e["reason"] == "KEY_ENROLLED" and e["tag_hash"] == H1


@pytest.fixture
def api():
    svc = SimulationService()
    auth = TokenAuth([{"sha256": hashlib.sha256(t.encode()).hexdigest(), "user": u, "role": r} for t, u, r in (("a", "adm", "admin"), ("o", "op", "operator"), ("v", "vw", "viewer"))])
    app = FastAPI(); app.include_router(create_router(svc, auth))
    tr = MemoryTransport(); tr.kind = "usb"
    svc.bridge.connect(tr)
    tr.feed(status(0, blk=""))
    wait(lambda: svc.bridge.model.status is not None)
    yield svc, TestClient(app), tr
    svc.bridge.disconnect("test end")


def H(t):
    return {"Authorization": f"Bearer {t}"}


def last_written(tr):
    lines = [json.loads(x) for x in tr.written_lines()] if hasattr(tr, "written_lines") else [json.loads(x) for x in (tr.written if isinstance(tr.written, list) else [])]
    return lines[-1] if lines else None


def test_roles_and_parameter_validation(api):
    svc, c, tr = api
    P = "/api/torqva/device/rfid/"
    assert c.post(P + "enroll", json={"window_s": 20}, headers=H("v")).status_code == 403
    assert c.post(P + "enroll", json={"window_s": 2}, headers=H("o")).status_code == 422
    assert c.post(P + "enroll", json={"window_s": 61}, headers=H("o")).status_code == 422
    assert c.post(P + "remove", json={"slot": 9}, headers=H("o")).status_code == 422
    assert c.post(P + "remove", json={"slot": 1}, headers=H("v")).status_code == 403


def test_key_commands_use_the_command_path_but_never_the_drive_log_or_motor_parameters(api):
    svc, c, tr = api
    from torqva.telemetry import recording as R
    seen = []
    orig = R.recorder.notify_drive_command
    R.recorder.notify_drive_command = lambda *a, **k: seen.append(a)
    try:
        r = c.post("/api/torqva/device/rfid/enroll", json={"window_s": 20}, headers=H("o")).json()
        assert r["action"] == "RFID_ENROLL" and r["params"] == {"window_s": 20}
        r2 = c.post("/api/torqva/device/rfid/remove", json={"slot": 2}, headers=H("o")).json()
        assert r2["action"] == "RFID_REMOVE" and r2["params"] == {"slot": 2}
        r3 = c.post("/api/torqva/device/rfid/cancel", headers=H("o")).json()
        assert r3["action"] == "RFID_ENROLL" and r3["params"] == {"window_s": 0}
    finally:
        R.recorder.notify_drive_command = orig
    assert seen == []                                          # not a drive command
    lines = [json.loads(x) for x in b"".join(tr.written).decode().splitlines() if x.startswith("{")]
    sent = [(l["type"], l["p"]) for l in lines if l.get("type", "").startswith("RFID_")]
    assert sent == [("RFID_ENROLL", 20.0), ("RFID_REMOVE", 2.0), ("RFID_ENROLL", 0.0)]
    assert not any(l.get("type") in ("START", "SET_SPEED", "SET_PWM") for l in lines)


def test_rfid_1500_rpm_command_status_and_website_sync(api):
    from torqva.safety.operating_policy import RFID_DEFAULT_TARGET_RPM

    assert RFID_DEFAULT_TARGET_RPM == 1500.0
    svc, c, tr = api
    # RFID START (1500 RPM closed-loop) while Hall RPM feedback is unavailable (q omits RPM bit 16)
    tr.feed(json.dumps({"t": "rfid", "seq": 10, "ts": 1000, "ev": "TAP", "rdr": 1, "auth": 1, "tag": H1, "act": "START", "rsn": "LOCAL_RFID_START", "sp": 1500.0}))
    tr.feed(json.dumps({"t": "status", "seq": 11, "ts": 1020, "fw": "3.3.0", "wiring": "W2-V12-CH343-UNVERIFIED", "limits_v": 3, "state": "OK", "reason": "NONE", "mode": "HW", "drive": "CLOSED_LOOP", "ctl": 1, "hb_age": 10, "test": 0, "proto": 1, "dev": "RIG-1", "blk": "", "fm": 0, "cfg": 3, "es": 0}))
    tr.feed(json.dumps({"t": "fast", "seq": 12, "ts": 1050, "rpm": 0.0, "sp": 1500.0, "duty": 18.0, "v": 12.2, "i": 0.25, "p": 3.05, "q": 3, "pwm_req": 0.0, "ramp_up": 120.0, "ramp_down": 120.0, "stop_reason": "NONE"}))
    wait(lambda: svc.bridge.model.status and svc.bridge.model.status.get("drive") == "CLOSED_LOOP")
    snap = c.get("/api/torqva/device/status", headers=H("o")).json()
    cs = snap["command_status"]
    assert cs["channel"] == "rfid" and H1 in cs["source"]
    assert cs["action"] == "START" and cs["control_mode"] == "CLOSED_LOOP"
    assert cs["requested_rpm"] == 1500.0
    assert cs["measured_rpm"] is None and cs["rpm_feedback_available"] is False
    assert cs["applied_pwm_pct"] == 18.0
    assert cs["acknowledgement"] == "ACCEPTED"
    assert cs["feedback_limitation"] is not None and "Hall" in cs["feedback_limitation"]

    # Website adjusts target speed while running -> command source switches to Website
    r = c.post("/api/torqva/device/commands", json={"action": "SET_SPEED", "rpm": 2100}, headers=H("o")).json()
    assert r["action"] == "SET_SPEED"
    snap2 = c.get("/api/torqva/device/status", headers=H("o")).json()
    assert snap2["command_status"]["channel"] == "website" and snap2["command_status"]["action"] == "SET_SPEED"

    # Next RFID tap stops the motor -> command_status switches to RFID STOP
    tr.feed(json.dumps({"t": "rfid", "seq": 13, "ts": 1500, "ev": "TAP", "rdr": 1, "auth": 1, "tag": H1, "act": "STOP", "rsn": "LOCAL_RFID_STOP"}))
    tr.feed(json.dumps({"t": "status", "seq": 14, "ts": 1520, "fw": "3.3.0", "wiring": "W2-V12-CH343-UNVERIFIED", "limits_v": 3, "state": "OK", "reason": "NONE", "mode": "HW", "drive": "IDLE", "ctl": 1, "hb_age": 10, "test": 0, "proto": 1, "dev": "RIG-1", "blk": "", "fm": 0, "cfg": 3, "es": 0}))
    tr.feed(json.dumps({"t": "fast", "seq": 15, "ts": 1550, "rpm": 0.0, "sp": 0.0, "duty": 0.0, "v": 12.2, "i": 0.0, "p": 0.0, "q": 3, "pwm_req": 0.0, "ramp_up": 120.0, "ramp_down": 120.0, "stop_reason": "LOCAL_RFID_STOP"}))
    wait(lambda: svc.bridge.model.status.get("drive") == "IDLE")
    snap3 = c.get("/api/torqva/device/status", headers=H("o")).json()
    assert snap3["command_status"]["channel"] == "rfid" and snap3["command_status"]["action"] == "STOP"
    assert snap3["command_status"]["reason"] == "LOCAL_RFID_STOP"
