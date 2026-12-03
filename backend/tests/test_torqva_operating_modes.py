"""Two operating modes: REGULAR (default, 0-2400 rpm, PWM 0-70 %) and EXTENDED (up to 3000 rpm, PWM options to 100 %).

The displayed PWM capability is separate from the validated effective protection limit (70 %), which is never raised. Switching modes is a plain
authenticated command with no approval gate and never starts or accelerates the motor. Wire-level behaviour of the firmware itself is covered by the
firmware tests; these tests cover the backend contract (parse, validate, clamp, snapshot, classification)."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from torqva.control.commands import validate_motion_parameters  # noqa: E402
from torqva.device.serial_bridge import DeviceBridge  # noqa: E402
from torqva.device.transport import MemoryTransport  # noqa: E402
from torqva.device.wire_protocol import FrameError, parse_frame  # noqa: E402
from torqva.models.schemas import Role  # noqa: E402
from torqva.safety.operating_policy import (  # noqa: E402
    EFFECTIVE_PWM_LIMIT_PCT, PhysicalControlPolicy, clamp_pwm_request, mode_limits, normalize_operating_mode,
)
from torqva.telemetry.device_state import classify_operating_severity  # noqa: E402

STATUS = {"t": "status", "seq": 1, "ts": 1, "fw": "3.3.0", "wiring": "W", "limits_v": 1, "state": "OK", "reason": "NONE", "mode": "HW", "drive": "IDLE", "ctl": 1,
          "hb_age": 0, "test": 0, "proto": 1, "dev": "RIG-1", "blk": "NONE", "fm": 0}


def _bridge(opm=None):
    b = DeviceBridge()
    tr = MemoryTransport()
    b.connect(tr)
    if opm is not None:
        tr.feed(json.dumps({**STATUS, "opm": opm}))
        deadline = time.time() + 3
        while time.time() < deadline and b.model.operating_mode() != opm:
            time.sleep(0.02)
    return b, tr


# ------------------------------------------------------------------------------------------------ wire
def test_status_frame_parses_opm_and_rejects_unknown_values():
    assert parse_frame(json.dumps({**STATUS, "opm": "EXTENDED"}))["opm"] == "EXTENDED"
    assert "opm" not in parse_frame(json.dumps(STATUS))                       # an older image reports nothing: never guessed
    with pytest.raises(FrameError):
        parse_frame(json.dumps({**STATUS, "opm": "TURBO"}))


def test_set_opmode_is_encoded_as_a_numeric_mac_input_and_needs_no_gating():
    b, tr = _bridge()
    try:
        rec = b.request_command("SET_OPMODE", {"mode": "EXTENDED"}, "op", Role.OPERATOR)
        assert rec.state.value == "SENT" and not rec.reasons
        msg = json.loads(tr.written[-1])
        assert msg["type"] == "SET_OPMODE" and msg["p"] == 1.0 and msg["mode"] == "EXTENDED"
        b.request_command("SET_OPMODE", {"mode": "REGULAR"}, "op", Role.OPERATOR)
        assert json.loads(tr.written[-1])["p"] == 0.0
        assert b.request_command("SET_OPMODE", {"mode": "TURBO"}, "op", Role.OPERATOR).state.value == "REJECTED"
        assert b.request_command("SET_OPMODE", {"mode": "EXTENDED"}, "v", Role.VIEWER).reasons == ["OPERATOR_REQUIRED"]
    finally:
        b.disconnect()


# ------------------------------------------------------------------------------------------------ host validation
def test_regular_mode_rejects_speed_above_2400_extended_allows_to_3000_and_nothing_above():
    pol = PhysicalControlPolicy()
    assert validate_motion_parameters("SET_SPEED", {"rpm": 2400}, pol, "REGULAR") is None
    assert validate_motion_parameters("SET_SPEED", {"rpm": 2401}, pol, "REGULAR").startswith("EXTENDED_MODE_REQUIRED")
    assert validate_motion_parameters("SET_SPEED", {"rpm": 3000}, pol, "EXTENDED") is None
    assert validate_motion_parameters("SET_SPEED", {"rpm": 3001}, pol, "EXTENDED").startswith("INVALID_PARAMETER")
    assert validate_motion_parameters("SET_SPEED", {"rpm": 3001}, pol, "REGULAR") is not None


def test_default_mode_is_regular_and_a_speed_command_above_2400_is_refused_before_the_wire():
    b, tr = _bridge()                                                          # no opm reported: REGULAR
    try:
        assert b.model.operating_mode() == "REGULAR"
        n = len(tr.written)
        rec = b.request_command("SET_SPEED", {"rpm": 2800}, "op", Role.OPERATOR)
        assert rec.state.value == "REJECTED" and rec.reasons[0].startswith("EXTENDED_MODE_REQUIRED")
        assert len(tr.written) == n
    finally:
        b.disconnect()


def test_extended_mode_sends_a_speed_above_2400():
    b, tr = _bridge("EXTENDED")
    try:
        rec = b.request_command("SET_SPEED", {"rpm": 2800}, "op", Role.OPERATOR)
        assert rec.state.value == "SENT"
        assert json.loads(tr.written[-1])["p"] == 2800
    finally:
        b.disconnect()


def test_pwm_request_above_the_effective_limit_is_clamped_honestly_never_forwarded():
    assert clamp_pwm_request(70) == (70, None) and clamp_pwm_request(100, "EXTENDED") == (100, None)
    applied, note = clamp_pwm_request(100, "REGULAR")
    assert applied == EFFECTIVE_PWM_LIMIT_PCT == 70.0 and "REGULAR mode limit is 70%" in note
    b, tr = _bridge("REGULAR")
    try:
        rec = b.request_command("SET_PWM", {"duty_pct": 100}, "op", Role.OPERATOR)
        assert rec.state.value == "SENT"
        assert json.loads(tr.written[-1])["p"] == 70.0
        pub = rec.public()
        assert pub["params"]["duty_pct"] == 70.0 and pub["params"]["requested_duty_pct"] == 100 and "70%" in pub["notes"][0]
    finally:
        b.disconnect()
    b, tr = _bridge("EXTENDED")
    try:
        rec = b.request_command("SET_PWM", {"duty_pct": 100}, "op", Role.OPERATOR)
        assert rec.state.value == "SENT" and json.loads(tr.written[-1])["p"] == 100.0 and not rec.public()["notes"]
    finally:
        b.disconnect()


# ------------------------------------------------------------------------------------------------ snapshot
def test_snapshot_reports_mode_capability_and_the_separate_effective_limit():
    b, _ = _bridge()
    try:
        s = b.snapshot()
        assert s["operating_mode"] == "REGULAR" and s["operating_mode_reported"] is False
        for blk in (s["control_limits"], s["operating_range"], s["hardware_inventory"]["operating_range"]):
            assert blk["operating_mode"] == "REGULAR" and blk["pwm_capability_pct"] == 70.0 and blk["effective_pwm_limit_pct"] == 70.0
            assert blk["pwm_options_pct"][-1] == 70 and blk["regular_rpm_range"] == [0.0, 2400.0] and blk["extended_rpm_range"] == [0.0, 3000.0]
    finally:
        b.disconnect()
    b, _ = _bridge("EXTENDED")
    try:
        s = b.snapshot()
        cl = s["control_limits"]
        assert s["operating_mode"] == "EXTENDED" and s["operating_mode_reported"] is True
        assert cl["pwm_capability_pct"] == 100.0 and cl["effective_pwm_limit_pct"] == 100.0 and cl["max_duty_pct"] == 100.0
        assert {80, 90, 100} <= set(cl["pwm_options_pct"]) and cl["mode_max_rpm"] == 3000.0
        assert "duty up to 100%" in cl["pwm_capability_note"] and cl["regular_pwm_limit_pct"] == 70.0
        assert s["operating_range"]["active_max_duty_pct"] == 100.0
    finally:
        b.disconnect()


def test_unknown_mode_normalises_to_regular():
    assert normalize_operating_mode(None) == "REGULAR" and normalize_operating_mode("x") == "REGULAR"
    assert mode_limits("EXTENDED")["pwm_options_pct"][-3:] == [80, 90, 100]


# ------------------------------------------------------------------------------------------------ classification
def _cls(rpm, mode, **kw):
    base = dict(rpm=rpm, requested_rpm=rpm, drive_on=True, duty_pct=60, voltage_v=12.5, current_a=1.0, temp_c=30.0, safety_state="OK", operating_mode=mode)
    base.update(kw)
    return classify_operating_severity(**base)


def test_classification_is_by_measured_rpm_and_computed_from_live_values():
    assert _cls(1500, "REGULAR")["tier"] == "NORMAL" and _cls(2000, "REGULAR")["tier"] == "NORMAL" and _cls(1100, "REGULAR")["tier"] == "NORMAL"
    lo = _cls(900, "REGULAR")
    assert lo["tier"] == "WARNING" and lo["zone"] == "LOW" and lo["zone_label"] == "Low speed (<1100 rpm)" and "Shaft speed below 1100 rpm" in lo["reasons"]
    hi = _cls(2100, "REGULAR")
    assert hi["tier"] == "CRITICAL" and "Shaft speed above 2000 rpm" in hi["reasons"]
    assert _cls(2700, "EXTENDED")["tier"] == "CRITICAL" and _cls(3200, "EXTENDED")["tier"] == "CRITICAL" and _cls(3600, "EXTENDED")["tier"] == "CRITICAL"
    env = hi["envelope"]
    assert env["low_rpm_below"] == 1100.0 and env["critical_rpm_above"] == 2000.0
    idle = classify_operating_severity(rpm=0, requested_rpm=None, drive_on=False, operating_mode="REGULAR", safety_state="OK")
    assert idle["tier"] == "NORMAL" and idle["zone"] == "IDLE"
    assert _cls(0, "EXTENDED", requested_rpm=2800)["tier"] == "CRITICAL"                        # stall
    assert _cls(1500, "REGULAR", voltage_v=9.0)["tier"] == "CRITICAL"                           # sag while driving
    assert _cls(1500, "REGULAR", pwm_saturated=True)["tier"] == "WARNING"
    assert _cls(1500, "REGULAR", stop_reason="MOTOR_POWER_LOST")["tier"] == "CRITICAL"
    assert _cls(1500, "REGULAR", temp_c=70)["tier"] == "CRITICAL"
    assert _cls(1500, "REGULAR", temp_c=58)["tier"] == "WARNING"
    assert _cls(1500, "REGULAR", duty_pct=85)["tier"] == "WARNING" and _cls(1500, "EXTENDED", duty_pct=85)["tier"] == "NORMAL"


def test_snapshot_classification_follows_the_reported_mode():
    b, tr = _bridge("REGULAR")
    try:
        tr.feed(json.dumps({"t": "fast", "seq": 2, "ts": 2, "rpm": 2700, "sp": 2700, "duty": 60, "v": 12.5, "i": 1.0, "p": 12.5, "q": 55}))
        deadline = time.time() + 3
        while time.time() < deadline and b.snapshot()["values"]["rpm"] is None:
            time.sleep(0.02)
        c = b.snapshot()["operating_classification"]
        assert c["operating_mode"] == "REGULAR" and c["tier"] == "CRITICAL"
    finally:
        b.disconnect()
