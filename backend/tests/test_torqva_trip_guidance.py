"""Protective-trip explanation (backend/torqva/safety/trip_guidance.py): complete against the firmware's trip list, honest about what it knows, and carried by the snapshot.

The firmware is the only authority that trips and clears; these tests check the words the operator reads, not the protection."""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from torqva.device.serial_bridge import DeviceBridge
from torqva.device.wire_protocol import parse_frame
from torqva.safety.trip_guidance import TRIP_BITS, decode_fault_mask, explain_trip
from torqva.telemetry.device_state import Conn

ROOT = Path(__file__).resolve().parents[2]


def _firmware_trip_reasons() -> dict:
    """NAME = value pairs of enum class TripReason in safety.h (the numeric values are part of the wire)."""
    src = (ROOT / "firmware/lib/torqva_core/safety/safety.h").read_text(encoding="utf-8")
    body = src[src.index("enum class TripReason"):]
    body = body[:body.index("};")]
    body = re.sub(r"//[^\n]*", "", body)
    return {n: int(v) for n, v in re.findall(r"([A-Z_]+)\s*=\s*(\d+)", body) if n != "NONE"}


def test_every_trip_the_firmware_can_latch_has_an_explanation_and_the_bit_values_match():
    fw = _firmware_trip_reasons()
    assert fw, "the firmware reason list could not be read"
    assert fw == TRIP_BITS, "trip_guidance.TRIP_BITS must follow firmware safety.h exactly (the fault mask carries 1 << value)"
    for name in fw:
        e = explain_trip(name, 1 << fw[name], "IDLE")
        assert e and e["title"] and e["what_happened"] and e["why"] and e["how_to_resolve"] and e["recovery"], name
        assert not e["title"].startswith("Protective trip:"), f"{name} fell through to the unknown-reason text"


def test_nothing_latched_gives_no_explanation_and_an_unknown_reason_is_shown_as_it_came():
    assert explain_trip(None, 0, "IDLE") is None and explain_trip("NONE", 0, "IDLE") is None
    e = explain_trip("SOMETHING_NEW", None, "IDLE")
    assert e["reason"] == "SOMETHING_NEW" and "SOMETHING_NEW" in e["what_happened"] and e["how_to_resolve"] == []


def test_the_fault_mask_names_every_cause_and_the_first_cause_is_not_repeated():
    assert decode_fault_mask((1 << 6) | (1 << 10)) == ["RPM_LOSS", "SENSOR_INVALID"]
    assert decode_fault_mask(0) == [] and decode_fault_mask(None) == [] and decode_fault_mask(True) == []
    e = explain_trip("RPM_LOSS", (1 << 6) | (1 << 10), "IDLE")
    assert e["other_causes"] == ["SENSOR_INVALID"]


def test_rpm_loss_says_what_it_knows_and_does_not_claim_a_cause_it_cannot_see():
    e = explain_trip("RPM_LOSS", 1 << 6, "IDLE", {"hall_acc": 0, "hall_age_ms": 0, "hall_rc": 13500})
    text = " ".join([e["what_happened"], e["why"]])
    assert "no recent Hall pulse" in e["what_happened"] and "15 %" in e["what_happened"] and "3 s" in e["what_happened"]
    assert "cannot say which" in text or "cannot say" in text                     # the three possible causes are listed as possibilities
    assert "stalled" in e["why"] and "Hall signal does not reach" in e["why"]
    assert any("no Hall pulse since it started" in x for x in e["evidence"])
    assert not any(" A." in x or "current" in x.lower() for x in e["evidence"])      # no live current reading is quoted as if it described the drive
    assert e["never_restarts"] is True and "does not restart" not in e["recovery"] and "Neither restarts the motor" in e["recovery"]
    steps = " ".join(e["how_to_resolve"])
    assert "GPIO 9" in steps and "4.5 V to 24 V" in steps and "South pole" in steps and "not 5 V tolerant" in steps
    assert e["motor_condition"].startswith("The motor is stopped")


def test_evidence_with_pulses_reports_their_count_and_age():
    e = explain_trip("RPM_LOSS", 1 << 6, "IDLE", {"hall_acc": 531, "hall_age_ms": 154349, "hall_rc": 0})
    joined = " ".join(e["evidence"])
    assert "531 Hall pulses" in joined and "154.3 s" in joined


def test_over_current_evidence_never_quotes_a_reading_taken_after_the_stop():
    e = explain_trip("OVER_CURRENT_INSTANT", 1 << 2, "IDLE", {"hall_acc": 5, "hall_age_ms": 10, "hall_rc": 0})
    assert e["evidence"] == []                                                     # Hall counters are not evidence for an over-current trip; the idle current reading would mislead


def test_a_drive_that_is_not_idle_tells_the_operator_to_press_stop():
    e = explain_trip("OVER_CURRENT_INSTANT", 1 << 2, "OPEN_LOOP")
    assert "press STOP" in e["motor_condition"]


def test_output_init_fault_does_not_promise_that_it_clears_by_itself():
    assert "does not clear by itself" in explain_trip("OUTPUT_INIT_FAULT", 1 << 13, "IDLE")["recovery"]


# ------------------------------------------------------------------------------------------------ the snapshot carries it
def _bridge(state: str, reason: str, fm: int, drive: str = "IDLE") -> DeviceBridge:
    b = DeviceBridge()
    b.model.conn = Conn.CONNECTED
    s = {"t": "status", "seq": 1, "ts": 0, "fw": "3.3.0", "wiring": "W", "limits_v": 1, "state": state, "reason": reason, "mode": "HW", "drive": drive, "ctl": 1,
         "hb_age": 10, "test": 0, "proto": 1, "dev": "RIG-1", "blk": "", "fm": fm}
    now = time.monotonic()
    b.model.ingest(parse_frame(json.dumps(s)), now, time.time())
    b.model.status_rx_wall = time.time()
    return b


def test_the_snapshot_explains_a_latched_rpm_loss_from_the_devices_own_report():
    b = _bridge("EMERGENCY_STOP", "RPM_LOSS", 1 << 6)
    snap = b.snapshot()
    assert snap["safety_state"] == "EMERGENCY_STOP" and snap["trip_reason"] == "RPM_LOSS"
    t = snap["protective_trip"]
    assert t["reason"] == "RPM_LOSS" and t["title"] == "Speed feedback lost" and t["authority"] == "firmware safety monitor"
    assert t["evidence"] == []                                                     # no controller frame yet: the page shows no Hall facts it does not have


def test_the_snapshot_adds_fresh_hall_counters_to_the_explanation():
    b = _bridge("EMERGENCY_STOP", "RPM_LOSS", 1 << 6)
    now = time.monotonic()
    b.model.ingest_ctl({"t": "ctl", "acc": 0, "rej": 0, "rc": 100, "ag": 0, "rr": 0.0, "rw": 0.0, "rf": 0.0}, now, time.time())
    snap = b.snapshot()
    assert any("no Hall pulse since it started" in x for x in snap["protective_trip"]["evidence"])


def test_no_explanation_when_nothing_is_latched_or_the_link_is_down():
    assert _bridge("OK", "NONE", 0).snapshot()["protective_trip"] is None
    assert DeviceBridge().snapshot()["protective_trip"] is None
