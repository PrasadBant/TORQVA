"""Direct operator control on the device link: STOP is never held back by recording, the session identity proof, idle-only session renewal, sensor fault
tolerance (optional sensors warn and recover; essential sensors distinguish isolated invalid samples from sustained failure), stale fault states and new frames.
No serial port, no hardware: MemoryTransport and DeviceModel only."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from torqva.control import manual
from torqva.control.commands import CmdState
from torqva.device import readiness
from torqva.device.serial_bridge import DeviceBridge
from torqva.device.transport import MemoryTransport
from torqva.device.wire_protocol import parse_frame
from torqva.models.schemas import Role
from torqva.telemetry.device_state import Conn, DeviceModel


class _Keys:
    def __init__(self, key=b"k" * 32):
        self.key = key

    def get(self, dev):
        return self.key


def _status(**kw):
    s = {"t": "status", "seq": 0, "ts": 0, "fw": "3.3.0", "wiring": "W", "limits_v": 1, "state": "OK", "reason": "NONE", "mode": "HW", "drive": "IDLE", "ctl": 1,
         "hb_age": 10, "test": 0, "proto": 1, "dev": "RIG-1", "blk": "", "fm": 0}
    s.update(kw)
    return parse_frame(json.dumps(s))


def _bridge(clock):
    b = DeviceBridge(clock=lambda: clock[0], wall=lambda: 1.7e9 + clock[0])
    t = MemoryTransport(); t.open()
    b._transport = t
    b.model.conn = Conn.CONNECTED
    b.model.ingest(_status(), clock[0], 1.7e9)
    b.model.status_rx_wall = 1.7e9 + clock[0]
    return b, t


def _active(b, now, established=None):
    b._auth = {"state": "active", "sid": "a" * 16, "sk": b"s" * 32, "expires": now + 599.0, "restarts": b.model.counters["restarts"], "dev": "RIG-1",
               "established": now if established is None else established}


def _sent(t):
    return [json.loads(x.decode()) for x in t.written]


# ------------------------------------------------------------------------------------------ STOP and recording
def test_stop_reaches_the_wire_even_when_recording_raises(monkeypatch):
    clock = [100.0]
    b, t = _bridge(clock)

    def boom(*a, **k):
        raise RuntimeError("recorder broken")
    monkeypatch.setattr(manual.recorder, "notify_drive_command", boom)
    rec = b.request_command("STOP", {}, "vera", Role.VIEWER)
    assert rec.state == CmdState.SENT and _sent(t)[-1]["type"] == "STOP"
    _active(b, clock[0])
    rec = b.request_command("START", {"duty_pct": 20}, "olga", Role.OPERATOR)         # recording is advisory: a broken recorder never blocks motion either
    assert rec.state == CmdState.SENT and _sent(t)[-1]["type"] == "START" and _sent(t)[-1]["m"]


def test_motion_commands_have_no_application_gate_but_keep_role_and_limits():
    clock = [100.0]
    b, t = _bridge(clock)
    _active(b, clock[0])
    assert b.request_command("START", {"duty_pct": 20}, "v", Role.VIEWER).reasons == ["OPERATOR_REQUIRED"]
    too_fast = b.request_command("SET_SPEED", {"rpm": b.policy.max_rpm + 1}, "o", Role.OPERATOR)
    assert too_fast.state == CmdState.REJECTED and too_fast.reasons[0].startswith("INVALID_PARAMETER")
    for action, params in (("START", {"duty_pct": 20}), ("SET_SPEED", {"rpm": 1200}), ("SET_PWM", {"duty_pct": 25}), ("RESET_ESTOP", {})):
        assert b.request_command(action, params, "o", Role.OPERATOR).state == CmdState.SENT, action
    assert [m["type"] for m in _sent(t)] == ["START", "SET_SPEED", "SET_PWM", "RESET_ESTOP"]
    assert all(m.get("sid") == "a" * 16 and len(m.get("m", "")) == 32 for m in _sent(t))      # every non-STOP frame is session-bound


# ------------------------------------------------------------------------------------------ session: heartbeat, renewal, identity
def test_a_new_session_heartbeats_on_the_next_tick_and_without_a_session_nothing_is_sent():
    clock = [100.0]
    b, t = _bridge(clock)
    b._heartbeat_tick(clock[0])
    assert t.written == []                                                            # no session: no (unauthenticated) heartbeat
    _active(b, clock[0])
    b._hb_last = clock[0] - 0.1                                                       # a heartbeat of the previous session was just sent
    b._hb_last = -1e9                                                                 # what auth_ok does
    b._heartbeat_tick(clock[0])
    hb = _sent(t)
    assert len(hb) == 1 and hb[0]["type"] == "HEARTBEAT" and hb[0]["sid"] == "a" * 16


def test_an_idle_session_is_renewed_early_but_a_running_drive_is_never_interrupted():
    clock = [1000.0]
    b, t = _bridge(clock)
    b.keystore = _Keys()
    _active(b, clock[0], established=clock[0] - (b.SESSION_RENEW_IDLE_AFTER_S + 1))
    b.model.status = {**b.model.status, "drive": "CLOSED_LOOP"}
    b._auth_tick(clock[0])
    assert t.written == []                                                            # a hello would end the device session and stop the motor
    b.model.status = {**b.model.status, "drive": "IDLE"}
    b._auth_tick(clock[0])
    assert _sent(t)[-1]["t"] == "hello" and b._auth["state"] == "wait_challenge"
    b2, t2 = _bridge(clock); b2.keystore = _Keys()
    _active(b2, clock[0], established=clock[0] - 10)
    b2._auth_tick(clock[0])
    assert t2.written == []                                                           # a young idle session is left alone


def test_session_expiry_is_exposed():
    clock = [50.0]
    b, _ = _bridge(clock)
    assert b.session_expires_in_s() is None
    _active(b, clock[0])
    assert 590 <= b.session_expires_in_s() <= 600


def test_identity_is_verified_by_the_authenticated_handshake_and_reverts():
    clock = [10.0]
    b, _ = _bridge(clock)
    assert b.model.snapshot(clock[0])["identity"] == "unverified"
    b.model.auth_verified_dev, b.model.auth_verified_until = "RIG-1", clock[0] + 600
    s = b.model.snapshot(clock[0])
    assert s["identity"] == "verified" and s["identity_source"] == "authenticated_session"
    assert b.model.snapshot(clock[0] + 601)["identity"] == "unverified"              # the proof expires with its session
    b.model.ingest(_status(seq=1, dev="OTHER-2"), clock[0], 1.7e9)
    assert b.model.snapshot(clock[0])["identity"] == "unverified"                    # proven for a different board: not this one
    b.model.ingest(_status(seq=2), clock[0], 1.7e9)
    b._auth_fail("x")
    assert b.model.snapshot(clock[0])["identity"] == "unverified"
    m = DeviceModel(); m.conn = Conn.CONNECTED; m.ingest(_status(dev="UNPROVISIONED"), 1.0, 1.0)
    m.auth_verified_dev, m.auth_verified_until = "UNPROVISIONED", 1e9
    assert m.snapshot(1.0)["identity"] == "unverified"


def test_usb_readiness_requires_the_authenticated_session():
    snap = {"connection": "CONNECTED", "handshake": True, "transport": {"kind": "usb"}, "telemetry_fresh": True, "hb_age_ms": 20,
            "session": {"state": "none", "active": False}, "direct_mode": None, "host_direct_control_enabled": True}
    r = readiness.compute(snap, 0.0)
    assert r["ready"] is False and any("session" in x for x in r["reasons"])


# ------------------------------------------------------------------------------------------ stale fault state
def test_a_latch_rejection_is_history_once_the_device_reports_the_fault_cleared():
    clock = [100.0]
    b, _ = _bridge(clock)
    b.model.record_host_command(7, "START", {"duty_pct": 20}, "o", "FAILED", "PROTECTIVE_TRIP_LATCHED", wall=1.7e9 + 100)
    b.model.ingest(_status(seq=1, state="EMERGENCY_STOP", reason="OVER_CURRENT_INSTANT", fm=2), clock[0], 1.7e9 + 100.5)
    b.model.status_rx_wall = 1.7e9 + 100.5
    assert "PROTECTIVE_TRIP_LATCHED" in b.model.snapshot(clock[0])["command_status"]["execution_status"]
    b.model.ingest(_status(seq=2), clock[0], 1.7e9 + 101)
    b.model.status_rx_wall = 1.7e9 + 101
    assert b.model.snapshot(clock[0])["command_status"]["execution_status"].startswith("Stopped (IDLE)")


# ------------------------------------------------------------------------------------------ sensor fault tolerance
Q_ALL = 1 | 2 | 4 | 16


def _fast(m, seq, now, q=Q_ALL):
    m.ingest(parse_frame(json.dumps({"t": "fast", "seq": seq, "ts": seq * 100, "rpm": 1200.0, "sp": 1200.0, "duty": 30.0, "v": 12.0, "i": 1.0, "p": 12.0, "q": q})), now, 1.7e9 + now)


def _slow(m, seq, now, q=4):
    m.ingest(parse_frame(json.dumps({"t": "slow", "seq": seq, "ts": seq * 100, "housing": 30.0, "q": q})), now, 1.7e9 + now)


def _model():
    m = DeviceModel(); m.conn = Conn.CONNECTED; m.ingest(_status(), 0.0, 1.7e9)
    return m


def _health(m, now):
    return m.snapshot(now)["sensor_health"]


def _sensor(h, name):
    return h["sensors"][name]["state"]


def test_essential_sensors_separate_an_isolated_invalid_sample_from_a_sustained_failure_and_recover():
    for name, bit in (("hall", 16), ("ina219", 1), ("ina219", 2)):
        m = _model(); seq = 1
        _fast(m, seq, 0.0); _slow(m, seq + 100, 0.0)
        _fast(m, seq + 1, 0.1, q=Q_ALL & ~bit)
        h = _health(m, 0.1)
        assert _sensor(h, name) == "invalid_sample" and h["essential_ok"] and h["sensors"][name]["invalid_samples_60s"] == 1
        assert m.snapshot(0.1)["values"]["rpm" if bit == 16 else ("current" if bit == 1 else "voltage")]["value"] is None     # never shown as a number
        t = 0.1
        for k in range(15):
            t += 0.1; _fast(m, seq + 2 + k, t, q=Q_ALL & ~bit)
        h = _health(m, t)
        assert _sensor(h, name) == "failed" and not h["essential_ok"]
        assert any(w["sensor"] == name and w["level"] == "critical" for w in h["warnings"])
        t += 0.1; _fast(m, seq + 30, t)                                               # valid data again: restored with no operator action
        h = _health(m, t)
        assert _sensor(h, name) == "valid" and h["essential_ok"] and h["sensors"][name]["invalid_samples_60s"] > 1


def test_housing_probe_failure_window_is_longer_than_the_fast_signals():
    m = _model(); _fast(m, 1, 0.0); _slow(m, 2, 0.0)
    _slow(m, 3, 1.0, q=0); _fast(m, 4, 1.0)
    assert _sensor(_health(m, 1.0), "ds18b20_housing") == "invalid_sample"
    t = 1.0
    for k in range(5):
        t += 1.0; _slow(m, 5 + k, t, q=0); _fast(m, 50 + k, t)
    assert _sensor(_health(m, t), "ds18b20_housing") == "failed"
    t += 1.0; _slow(m, 60, t); _fast(m, 61, t)
    assert _sensor(_health(m, t), "ds18b20_housing") == "valid"


def test_optional_sensor_failures_warn_by_name_keep_other_analytics_and_auto_restore():
    m = _model(); _fast(m, 1, 0.0); _slow(m, 2, 0.0)
    m.ingest(parse_frame(json.dumps({"t": "audio", "seq": 3, "ts": 300, "ok": 1, "rms": 0.01, "dbfs": -40.0, "pk": 0.05, "cf": 3.0, "f0": 120.0, "fc": 900.0,
                                     "bl": 30, "bm": 40, "bh": 30})), 0.0, 1.7e9)
    m.ingest(parse_frame(json.dumps({"t": "accel", "seq": 4, "ts": 400, "ok": 1, "ax": 0.0, "ay": 0.0, "az": 1.0, "mag": 1.0})), 0.0, 1.7e9)
    m.ingest(parse_frame(json.dumps({"t": "hw", "seq": 5, "ts": 500, "sens": [1, 1, 1, 1, 1], "rfid": 1, "wifi": 0, "caps": 255, "rpm_nom": 3000})), 0.0, 1.7e9)
    h = _health(m, 0.0)
    assert [_sensor(h, n) for n in ("adxl345", "inmp441", "rc522_rfid")] == ["valid", "valid", "valid"] and "ambient_probe" not in h["sensors"]
    # every optional sensor fails at once
    m.ingest(parse_frame(json.dumps({"t": "audio", "seq": 6, "ts": 600, "ok": 0})), 0.5, 1.7e9)
    m.ingest(parse_frame(json.dumps({"t": "accel", "seq": 7, "ts": 700, "ok": 0})), 0.5, 1.7e9)
    m.ingest(parse_frame(json.dumps({"t": "hw", "seq": 8, "ts": 800, "sens": [1, 1, 2, 1, 2], "rfid": 2, "wifi": 0, "caps": 255, "rpm_nom": 3000})), 0.5, 1.7e9)
    _slow(m, 9, 0.5, q=4); _fast(m, 10, 0.5)
    h = _health(m, 0.5)
    for name, label in (("adxl345", "ADXL345"), ("inmp441", "INMP441"), ("rc522_rfid", "RC522")):
        assert _sensor(h, name) == "invalid", name
        assert any(w["sensor"] == name and label in w["message"] and w["level"] == "warning" for w in h["warnings"]), name
    assert not any("ambient" in str(w).lower() for w in h["warnings"])             # the ambient probe is not part of the system
    s = m.snapshot(0.5)
    assert h["essential_ok"] and s["values"]["rpm"]["valid"] and s["values"]["current"]["valid"] and s["values"]["housing"]["valid"]   # everything else continues
    assert s["values"]["sound_dbfs"]["value"] is None and "ambient" not in s["values"]
    # recovery
    m.ingest(parse_frame(json.dumps({"t": "audio", "seq": 11, "ts": 1100, "ok": 1, "rms": 0.01, "dbfs": -41.0, "pk": 0.05, "cf": 3.0, "f0": 120.0, "fc": 900.0,
                                     "bl": 30, "bm": 40, "bh": 30})), 1.0, 1.7e9)
    m.ingest(parse_frame(json.dumps({"t": "accel", "seq": 12, "ts": 1200, "ok": 1, "ax": 0.0, "ay": 0.0, "az": 1.0, "mag": 1.0})), 1.0, 1.7e9)
    m.ingest(parse_frame(json.dumps({"t": "hw", "seq": 13, "ts": 1300, "sens": [1, 1, 1, 1, 1], "rfid": 1, "wifi": 0, "caps": 255, "rpm_nom": 3000})), 1.0, 1.7e9)
    _slow(m, 14, 1.0); _fast(m, 15, 1.0)
    h = _health(m, 1.0)
    assert all(_sensor(h, n) == "valid" for n in ("adxl345", "inmp441", "rc522_rfid"))
    assert not [w for w in h["warnings"] if w["level"] in ("warning", "critical")]


def test_optional_sensor_state_never_reaches_the_command_path():
    clock = [100.0]
    b, t = _bridge(clock)
    _active(b, clock[0])
    b.model.ingest(parse_frame(json.dumps({"t": "audio", "seq": 3, "ts": 300, "ok": 0})), clock[0], 1.7e9)
    b.model.ingest(parse_frame(json.dumps({"t": "hw", "seq": 4, "ts": 400, "sens": [1, 1, 2, 1, 2], "rfid": 2, "wifi": 0, "caps": 255, "rpm_nom": 3000})), clock[0], 1.7e9)
    assert "control_blockers" not in b.snapshot()
    assert b.request_command("START", {"duty_pct": 20}, "o", Role.OPERATOR).state == CmdState.SENT


# ------------------------------------------------------------------------------------------ frames and evidence boundaries
def test_audio_calibration_label_spelling_and_history_is_per_session():
    m = _model(); _fast(m, 1, 0.0)
    m.ingest(parse_frame(json.dumps({"t": "audio", "seq": 2, "ts": 200, "ok": 1, "rms": 0.01, "dbfs": -40.0, "pk": 0.05, "cf": 3.0, "f0": 120.0, "fc": 900.0,
                                     "bl": 30, "bm": 40, "bh": 30, "clip": 1})), 0.0, 1.7e9)
    assert m.audio["cal_status"] == "UNCALIBRATED_DBFS"
    row = m.audio_history[-1]
    assert row["sound_peak"] == 0.05 and row["band_mid_pct"] == 40 and row["clipping"] is True and row["rpm"] == 1200.0
    m.reset_session()
    assert len(m.audio_history) == 0 and m.audio_spectrum is None


def test_acoustic_spectrum_frame_and_edge_footprint_fields():
    import pytest
    from torqva.device.wire_protocol import FrameError
    m = _model()
    m.ingest(parse_frame(json.dumps({"t": "asp", "seq": 1, "ts": 100, "f1": 46.875, "df": 46.875, "db": [-60.0, -55.5, -70]})), 0.0, 1.7e9)
    sp = m.snapshot(0.0)
    assert sp["audio"] is None                                                         # a spectrum alone is not an audio summary
    m.ingest(parse_frame(json.dumps({"t": "audio", "seq": 2, "ts": 200, "ok": 0})), 0.0, 1.7e9)
    spec = m.snapshot(0.0)["audio"]["spectrum"]
    assert spec["db"] == [-60.0, -55.5, -70.0] and spec["unit"] == "uncalibrated dBFS" and spec["f1"] == 46.875
    m.ingest(parse_frame(json.dumps({"t": "asp", "seq": 5, "ts": 2, "f1": 62.5, "df": 187.5, "fs": 16000, "nfft": 1024, "db": [-120] * 40})), 0.1, 1.7e9)
    spec = m.snapshot(0.1)["audio"]["spectrum"]
    assert spec["fs"] == 16000 and spec["nfft"] == 1024 and len(spec["db"]) == 40
    m.ingest(parse_frame(json.dumps({"t": "edm", "seq": 6, "ts": 3, "ml": 1, "mv": "m2", "fv": "f2", "mh": "0123456789abcdef", "qz": "int8",
                                     "fb": 9000, "rb": 4000, "ab": 3000, "fus": 100, "ius": 200, "mx": 400, "n": 7})), 0.1, 1.7e9)
    em = m.snapshot(0.1)["edge_model"]
    assert em["model_loaded"] and em["model_hash"] == "0123456789abcdef" and em["arena_bytes"] == 3000
    with pytest.raises(FrameError):
        parse_frame(json.dumps({"t": "edm", "seq": 7, "ts": 3, "ml": 1, "mv": "m", "fv": "f", "mh": "XYZ", "qz": "i", "fb": 1, "rb": 1, "ab": 1,
                                "fus": 1, "ius": 1, "mx": 1, "n": 1}))
    for bad in ({"db": [1e9]}, {"mag": [1.0], "db": [-1.0]}, {}, {"db": []}):
        with pytest.raises(FrameError):
            parse_frame(json.dumps({"t": "asp", "seq": 3, "ts": 1, "f1": 1, "df": 1, **bad}))
    e = parse_frame(json.dumps({"t": "edge", "seq": 4, "ts": 1, "ok": 0, "st": 1, "q": 1, "drop": 0, "n": 0, "wts": 0, "mv": "m1", "fv": "f1",
                                "model_hash": "ab12", "quantization": "int8", "ram_bytes": 1000, "flash_bytes": 2000, "arena_bytes": 300, "parity": "ok"}))
    m.ingest(e, 0.0, 1.7e9)
    assert {k: m.edge[k] for k in ("model_hash", "quantization", "ram_bytes", "flash_bytes", "arena_bytes", "parity")} == \
        {"model_hash": "ab12", "quantization": "int8", "ram_bytes": 1000, "flash_bytes": 2000, "arena_bytes": 300, "parity": "ok"}


# ------------------------------------------------------------------------------------------ in-session renewal (firmware auth_ok "rn":1)
import hashlib as _hl
import hmac as _hm


def _rn_bridge(rn, drive="CLOSED_LOOP"):
    clock = [1000.0]
    b, t = _bridge(clock)
    b.keystore = _Keys()
    b.model.status = {**b.model.status, "drive": drive}
    _active(b, clock[0], established=clock[0])
    b._auth.update({"rn": rn, "ttl_s": 600.0, "renew": None})
    return b, t, clock


def test_renew_while_running_extends_the_session_and_the_heartbeat_keeps_going():
    b, t, clock = _rn_bridge(True)
    b._auth_tick(clock[0] + 100)
    assert t.written == []                                                            # not yet due (50 % of the ttl)
    now = clock[0] + 301
    b._heartbeat_tick(now)
    b._auth_tick(now)
    sent = _sent(t)
    rn = [m for m in sent if m.get("t") == "renew"]
    assert len(rn) == 1 and not [m for m in sent if m.get("t") == "hello"]           # no hello: the drive is never interrupted
    r = rn[0]
    assert r["m"] == _hm.new(b"s" * 32, f"renew|{r['id']}|{r['seq']}|{'a' * 16}|600000".encode(), _hl.sha256).hexdigest()[:32]
    clock[0] = now
    b._on_ack({"id": r["id"], "status": "ACCEPTED", "reason": "OK"})
    assert b._auth["sid"] == "a" * 16 and b._auth["expires"] > now + 590 and b.session_active()
    b._heartbeat_tick(now + 1)
    assert _sent(t)[-1]["type"] == "HEARTBEAT" and _sent(t)[-1]["sid"] == "a" * 16
    assert b.snapshot()["session"]["rn"] is True and b.snapshot()["session"]["expires_in_s"] > 590


def test_a_failed_renew_is_reported_and_never_touches_the_drive_or_session():
    b, t, clock = _rn_bridge(True)
    ev = b.hub.subscribe()
    exp = b._auth["expires"]
    b._auth_tick(clock[0] + 301)
    r = [m for m in _sent(t) if m.get("t") == "renew"][0]
    b._on_ack({"id": r["id"], "status": "REJECTED", "reason": "BAD_MAC"})
    assert b._auth["state"] == "active" and b._auth["expires"] == exp and b._auth["renew"]["last_result"] == "BAD_MAC"
    assert "session_renew_failed" in [e["name"] for e in ev.drain(False)]
    assert all(m.get("type") not in ("STOP", "START") and m.get("t") != "hello" for m in _sent(t))


def test_firmware_without_rn_falls_back_to_idle_hello_only():
    b, t, clock = _rn_bridge(False)
    b._auth_tick(clock[0] + 301)
    assert t.written == []                                                            # running: nothing (a hello would stop the motor)
    b.model.status = {**b.model.status, "drive": "IDLE"}
    b._auth_tick(clock[0] + 301)
    assert _sent(t)[-1]["t"] == "hello"
    assert parse_frame(json.dumps({"t": "auth_ok", "sid": "0123456789abcdef", "ttl": 1000, "rn": 1}))["rn"] == 1


def test_open_recordings_are_finalized_on_backend_shutdown(monkeypatch):
    import main
    from torqva.telemetry import recording
    calls = []
    monkeypatch.setattr(recording.recorder, "is_active", lambda: True)
    monkeypatch.setattr(recording.recorder, "stop_session", lambda: calls.append(1))
    main.finalize_open_recordings()
    assert calls == [1]
    monkeypatch.setattr(recording.recorder, "stop_session", lambda: (_ for _ in ()).throw(RuntimeError("x")))
    main.finalize_open_recordings()                                                   # never raises


# ------------------------------------------------------------------------------------------ STOP priority and superseded motion
# The earlier design pinned here (test_stop_queues_behind_a_command_waiting_for_session_renewal_for_a_bounded_time) made a STOP wait on the same lock as a command that
# was waiting for a session renewal: measured 1.39 s behind one command and 4.37 s behind three. That design was removed on purpose: the firmware honours STOP with no
# session, so the wait bought nothing. These tests pin the replacement: STOP is not queued behind motion commands, and it supersedes the ones that arrived before it.
# All of it is software behaviour on an in-process MemoryTransport; physical STOP timing is NOT VERIFIED.
import threading
import time

_MOTION = (("SET_SPEED", {"rpm": 1000}), ("START", {"duty_pct": 10}), ("SET_PWM", {"duty_pct": 12}))


def _renewing_bridge():
    clock = [100.0]
    b, t = _bridge(clock)
    _active(b, time.monotonic())
    b._auth["state"] = "wait_challenge"                                   # an idle renewal is in flight and does not complete in this test
    return b, t


def _queue_motion(b, n):
    results, ths = [], []
    for i in range(n):
        action, params = _MOTION[i % len(_MOTION)]
        th = threading.Thread(target=lambda a=action, p=params: results.append(b.request_command(a, p, "o", Role.OPERATOR)), daemon=True)
        th.start(); ths.append(th); time.sleep(0.03)
    time.sleep(0.1)
    return ths, results


def _types(t):
    return [m["type"] for m in _sent(t)]


def test_stop_is_not_delayed_by_commands_waiting_for_session_renewal_and_supersedes_them():
    b, t = _renewing_bridge()
    ths, results = _queue_motion(b, 3)
    t0 = time.perf_counter()
    rec = b.request_command("STOP", {}, "o", Role.OPERATOR)
    waited = time.perf_counter() - t0
    for th in ths:
        th.join(timeout=5)
    assert rec.state == CmdState.SENT
    assert waited < 0.25, waited                                          # it used to be 1.4 s behind one command and 4.4 s behind three
    assert _types(t) == ["STOP"], _types(t)                               # no motion line reached the wire, before or after it
    assert [r.state for r in results] == [CmdState.REJECTED] * 3
    assert all(r.reasons == [manual.SUPERSEDED] for r in results)


def test_a_superseded_command_stops_waiting_at_once_so_the_next_deliberate_command_is_not_held_up():
    b, t = _renewing_bridge()
    ths, results = _queue_motion(b, 1)
    b.request_command("STOP", {}, "o", Role.OPERATOR)
    t0 = time.perf_counter()
    ths[0].join(timeout=5)
    assert time.perf_counter() - t0 < 0.3                                 # not the 1.5 s renewal wait
    b._auth["state"] = "active"                                           # the renewal finished; the operator starts again on purpose
    b._hb_last = time.monotonic() + 1
    rec = b.request_command("START", {"duty_pct": 10}, "o", Role.OPERATOR)
    assert rec.state == CmdState.SENT and _types(t) == ["STOP", "START"]  # a command submitted after the STOP is an ordinary command


def test_a_motion_command_that_is_already_at_the_wire_lock_when_stop_arrives_never_follows_it():
    clock = [100.0]
    b, t = _bridge(clock); _active(b, time.monotonic())
    results = []
    b._command_wire_lock.acquire()                                        # the single writer is busy (a heartbeat, a slow write)
    try:
        th = threading.Thread(target=lambda: results.append(b.request_command("SET_SPEED", {"rpm": 1000}, "o", Role.OPERATOR)), daemon=True); th.start()
        time.sleep(0.1)                                                   # the motion command is now past every other check and queued for the wire
        stop = []
        sth = threading.Thread(target=lambda: stop.append(b.request_command("STOP", {}, "o", Role.OPERATOR)), daemon=True); sth.start()
        time.sleep(0.1)                                                   # the STOP has raised the epoch and queues for the same wire
    finally:
        b._command_wire_lock.release()
    th.join(timeout=5); sth.join(timeout=5)
    assert _types(t) == ["STOP"], _types(t)
    assert results[0].state == CmdState.REJECTED and results[0].reasons == [manual.SUPERSEDED]
    assert stop[0].state == CmdState.SENT


def test_motion_that_was_already_on_the_wire_before_the_stop_is_followed_by_it():
    b, t = _bridge([100.0]); _active(b, time.monotonic())
    assert b.request_command("SET_SPEED", {"rpm": 1000}, "o", Role.OPERATOR).state == CmdState.SENT
    assert b.request_command("STOP", {}, "o", Role.OPERATOR).state == CmdState.SENT
    assert _types(t) == ["SET_SPEED", "STOP"]
    seqs = [m["seq"] for m in _sent(t)]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)           # the single writer keeps the device's sequence order


def test_a_stop_that_is_not_authorised_or_not_sent_supersedes_nothing():
    b, t = _renewing_bridge()
    ths, results = _queue_motion(b, 1)
    epoch = b._stop_epoch
    b._transport = None                                                   # no link: the STOP is rejected before it is authorised
    assert b.request_command("STOP", {}, "o", Role.OPERATOR).reasons == ["DEVICE NOT CONNECTED"]
    assert b._stop_epoch == epoch                                         # so the waiting command is not cancelled by a STOP that never happened
    b._transport = t
    b._auth["state"] = "active"; b._hb_last = time.monotonic() + 1
    ths[0].join(timeout=5)
    assert results[0].state == CmdState.SENT


def test_stop_during_renewal_reports_a_failed_write_to_the_caller_and_still_supersedes():
    b, t = _renewing_bridge()
    ths, results = _queue_motion(b, 2)
    t.fail_writes = True                                                  # communication failure
    t0 = time.perf_counter()
    rec = b.request_command("STOP", {}, "o", Role.OPERATOR)
    assert time.perf_counter() - t0 < 0.25
    for th in ths:
        th.join(timeout=5)
    assert rec.state == CmdState.FAILED and rec.reasons and "write failed" in rec.reasons[0]     # never reported as sent
    assert all(r.reasons == [manual.SUPERSEDED] for r in results)         # and the waiting motion is still not sent after it


def test_an_operator_stop_cancels_diagnostic_steps_but_a_diagnostic_steps_own_stop_does_not():
    b, t = _bridge([100.0]); _active(b, time.monotonic())
    g = b.diagnostic_guard()
    assert b.request_command("STOP", {}, "diag", Role.OPERATOR, diagnostic_guard=g).state == CmdState.SENT
    assert b.request_command("SET_SPEED", {"rpm": 500}, "diag", Role.OPERATOR, diagnostic_guard=g).state == CmdState.SENT      # the diagnostic continues
    b.request_command("STOP", {}, "operator", Role.OPERATOR)                                                                    # an operator STOP ends it
    late = b.request_command("SET_SPEED", {"rpm": 500}, "diag", Role.OPERATOR, diagnostic_guard=g)
    assert late.state == CmdState.REJECTED and late.reasons == ["DIAGNOSTIC_INTERRUPTED"]


def test_a_stop_still_waits_for_the_single_writer_it_never_writes_concurrently():
    clock = [100.0]
    b, t = _bridge(clock); _active(b, time.monotonic())
    stop = []
    b._command_wire_lock.acquire()
    sth = threading.Thread(target=lambda: stop.append(b.request_command("STOP", {}, "o", Role.OPERATOR)), daemon=True); sth.start()
    time.sleep(0.15)
    assert stop == [] and t.written == []                                 # blocked on the one writer, not writing past it
    b._command_wire_lock.release()
    sth.join(timeout=5)
    assert stop[0].state == CmdState.SENT and _types(t) == ["STOP"]


def test_a_command_superseded_while_it_waits_is_not_recorded_as_a_drive_command(monkeypatch):
    """The drive recorder auto-starts a recording on the first non-zero drive command. A command superseded during the renewal wait never reaches the recording step.
    (One superseded in the few milliseconds between the recording and the wire lock still is: the recording is advisory, see control/manual.py.)"""
    seen = []
    monkeypatch.setattr(manual.recorder, "notify_drive_command", lambda mode, action, params, config=None: seen.append(action))
    b, t = _renewing_bridge()
    ths, results = _queue_motion(b, 2)
    b.request_command("STOP", {}, "o", Role.OPERATOR)
    for th in ths:
        th.join(timeout=5)
    assert all(r.reasons == [manual.SUPERSEDED] for r in results)
    assert seen == ["STOP"], seen                                         # no START / SET_SPEED for motion that did not happen
    b._auth["state"] = "active"; b._hb_last = time.monotonic() + 1
    assert b.request_command("SET_SPEED", {"rpm": 900}, "o", Role.OPERATOR).state == CmdState.SENT
    assert seen == ["STOP", "SET_SPEED"], seen
