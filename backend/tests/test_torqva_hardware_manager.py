"""Hardware Manager: registry, pin analysis, inventory evidence, change memory, calibration, diagnostics, saved networks, backup and routes.

No hardware, no serial port, no network. Snapshots are built by hand (the shape the bridge produces); the routes are exercised through a TestClient against a service
whose state files live in tmp_path.
"""
import hashlib
import json
import re
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent))

from torqva.access.auth import TokenAuth
from torqva.api.routes import create_router
from torqva.device import calibration as cal
from torqva.device import hardware_config as hcfg
from torqva.device import hardware_diag as hdiag
from torqva.device import hardware_registry as hr
from torqva.device.hardware_watch import HardwareWatch, pin_signature
from torqva.device.saved_networks import NetworkError, SavedNetworks
from torqva.service import SimulationService

PINMAP = (Path(__file__).resolve().parents[2] / "firmware" / "lib" / "torqva_core" / "drivers" / "pinmap.h").read_text()


def snap(**kw):
    """A handshaken physical device with fresh telemetry; override any key."""
    s = {"origin": "physical_device", "handshake": True, "connection": "CONNECTED", "telemetry_fresh": True, "device_id": "TORQVA-01", "firmware": "3.3.2",
         "wiring_id": "W2-V12-CH343-UNVERIFIED", "drive": "IDLE", "identity": "verified", "port": "COM7", "transport": {"kind": "usb", "port": "COM7"},
         "sensor_status": {"rpm": "valid", "current": "valid", "voltage": "valid", "housing": "valid", "acceleration": "valid", "microphone": "valid"},
         "sensor_health_leds": [1, 1, 1, 1, 1], "rfid": {"health": 1, "events": []}, "values": {}}
    s.update(kw)
    return s


def by_id(inv):
    return {i["id"]: i for i in inv["items"]}


# ------------------------------------------------------------------ pin table
def test_pin_table_is_parsed_from_pinmap_and_agrees_with_it():
    t = hr.pin_table()
    consts = {m.group(1): int(m.group(2)) for m in re.finditer(r"constexpr int (\w+) = (\d+);", PINMAP)}
    rows = {r["pin_name"]: r["gpio"] for r in t["rows"]}
    for name in ("HALL_INPUT", "RPWM", "OLED_SDA"):
        assert rows[name] == consts[name], name                       # the table is the pinmap, not a copy of it
    assert t["rows"], "no rows parsed"
    gpios = {r["gpio"] for r in t["rows"]}
    for name in ("HALL_INPUT", "RPWM", "LPWM", "R_EN", "L_EN", "BUZZER", "OLED_SDA", "INA_SDA"):
        assert consts[name] in gpios, name
    assert not [f for f in t["findings"] if f["level"] == "error"]


def test_pin_table_reports_not_fitted_and_reserved_gpios_and_no_fabricated_free_pins():
    t = hr.pin_table()
    names = {n["name"] for n in t["not_fitted"]}
    assert {"ESTOP_INPUT", "MOTOR_RELAY"} <= names
    assert t["free_gpios"] == []
    for g in (0, 45, 19, 20, 26, 33, 43, 44, 22):
        assert hr.reserved_reason(g), g
    assert t["board"]["development_board"]["status"] == "NOT_VERIFIED"


def test_pin_signature_changes_when_a_pin_changes():
    t = hr.pin_table()
    sig = pin_signature(t)
    t2 = json.loads(json.dumps(t))
    t2["rows"][0]["gpio"] = (t2["rows"][0]["gpio"] or 0) + 1
    assert pin_signature(t2) != sig


def test_pin_export_formats_and_no_secrets():
    for fmt in ("csv", "md", "json"):
        body, media, name = hr.export_pins(fmt)
        assert body and name.endswith(fmt)
    assert "password" not in hr.export_pins("json")[0].lower()


# ------------------------------------------------------------------ inventory evidence
def test_no_device_means_unavailable_never_detected():
    inv = hr.evaluate_inventory({"origin": "none"}, 1000.0, {}, {})
    states = {i["id"]: i["state"] for i in inv["items"]}
    assert states["a3144"] == "unavailable" and states["esp32"] == "unavailable"
    assert not any(s in ("detected", "responding", "signal_valid") for s in states.values())
    assert inv["device"]["live"] is False


def test_live_sensors_are_signal_valid_only_on_firmware_evidence():
    inv = by_id(hr.evaluate_inventory(snap(), 1000.0, {}, {}))
    for cid in ("ina219", "ds18b20", "adxl345", "inmp441"):
        assert inv[cid]["state"] in ("signal_valid", "responding"), (cid, inv[cid]["state"])
    # the Hall sensor with a stationary shaft is "awaiting motion", not valid and not faulty
    st = snap(sensor_status={**snap()["sensor_status"], "rpm": "unavailable"})
    assert by_id(hr.evaluate_inventory(st, 1000.0, {}, {}))["a3144"]["state"] in ("awaiting_motion", "awaiting_measurement")


def test_a_hall_input_toggling_with_the_shaft_still_is_not_reported_as_awaiting_motion():
    """Live evidence, 5 Dec 2026: motor supply off, drive idle, ~124 accepted pulses/s on GPIO 9. The firmware flagged the speed invalid and the Overview showed a critical Hall warning,
    while this page said 'the shaft is stationary: no pulses are expected'. The two pages must agree: a sustained invalid speed at idle is an invalid-readings fault of the sensor."""
    invalid = {**snap()["sensor_status"], "rpm": "invalid"}
    ctl = {"hall_acc": 460525, "hall_rej": 346241, "hall_rc": 2540779}
    failed = {"sensors": {"hall": {"state": "failed", "invalid_samples_60s": 200}}}
    a = by_id(hr.evaluate_inventory(snap(sensor_status=invalid, sensor_health=failed, ctl=ctl, sensor_health_leds=[0, 1, 1, 1, 1]), 1000.0, {}, {}))["a3144"]
    assert a["state"] == "invalid_readings" and a["data_quality"] == "invalid"
    text = " ".join(a["evidence"])
    assert "no pulses are expected" not in text and "stationary shaft cannot make" in text
    assert "460525 accepted pulses" in text and "346241 rejected edges" in text
    # the first invalid sample is not yet a failure: still 'awaiting', and it no longer claims that no pulses are expected
    brief = {"sensors": {"hall": {"state": "invalid_sample", "invalid_samples_60s": 1}}}
    b = by_id(hr.evaluate_inventory(snap(sensor_status=invalid, sensor_health=brief, sensor_health_leds=[0, 1, 1, 1, 1]), 1000.0, {}, {}))["a3144"]
    assert b["state"] == "awaiting_motion" and "no pulses are expected" not in " ".join(b["evidence"])
    # a quiet line at rest is a valid 0 rpm and stays signal_valid (the firmware's own verdict)
    ok = by_id(hr.evaluate_inventory(snap(), 1000.0, {}, {}))["a3144"]
    assert ok["state"] == "signal_valid"


def test_a_faulting_sensor_is_unresponsive_and_output_only_parts_are_never_claimed_working():
    s = snap(sensor_health_leds=[1, 1, 1, 2, 1], sensor_status={**snap()["sensor_status"], "current": "invalid"})
    inv = by_id(hr.evaluate_inventory(s, 1000.0, {}, {}))
    assert inv["ina219"]["state"] in ("unresponsive", "invalid_readings")
    for cid in ("sh1106", "leds", "buzzer", "bts7960"):
        assert inv[cid]["output_only"] is True
        assert inv[cid]["state"] == "configured" and inv[cid]["verification"]["status"] == "verification_required"


def test_device_loss_leaves_components_stale_not_removed():
    mem = {"a3144": {"last_good": 900.0}, "ina219": {"last_good": 900.0}}
    inv = hr.evaluate_inventory(snap(telemetry_fresh=False, connection="STALE"), 1000.0, mem, {})
    ids = {i["id"] for i in inv["items"]}
    assert {"a3144", "ina219", "esp32"} <= ids
    assert by_id(inv)["ina219"]["state"] == "stale"


def test_simulation_is_labelled_simulated_and_never_detected_hardware():
    inv = hr.evaluate_inventory(snap(origin="device_firmware_simulation"), 1000.0, {}, {})
    assert inv["device"]["simulated"] is True
    assert all(i["provenance"] == "SIMULATED" for i in inv["items"])             # a simulated sensor is never presented as measured hardware
    assert all(i["verification"]["status"] != "physically_verified" for i in inv["items"])


def test_discovery_section_states_limits():
    d = hr.evaluate_inventory({"origin": "none"}, 1000.0, {}, {})["discovery"]
    assert d["not_supported"] and d["supported"]


# ------------------------------------------------------------------ watch: debounce, stale, attestation
def test_watch_debounces_flicker_and_records_one_event_per_stable_change():
    t = [1000.0]
    w = HardwareWatch(None, clock=lambda: t[0], debounce_s=3.0)
    w.observe(snap(), now=t[0])
    for i in range(6):                                   # flicker: valid / invalid alternately every second
        t[0] += 1.0
        bad = i % 2 == 0
        w.observe(snap(sensor_status={**snap()["sensor_status"], "voltage": "invalid" if bad else "valid"}), now=t[0])
    n_flicker = len([e for e in w.events(500) if e["component"] == "ina219"])
    assert n_flicker <= 1                                # no stream of events from a flicker
    for _ in range(5):                                   # a held change is recorded once
        t[0] += 1.0
        w.observe(snap(sensor_status={**snap()["sensor_status"], "voltage": "invalid"}), now=t[0])
    inv_events = [e for e in w.events(500) if e["component"] == "ina219" and e["type"] == "invalid_readings"]
    assert len(inv_events) == 1


def test_device_loss_is_one_device_event_not_a_component_storm():
    t = [1000.0]
    w = HardwareWatch(None, clock=lambda: t[0], debounce_s=2.0)
    for _ in range(4):
        w.observe(snap(), now=t[0]); t[0] += 1.0
    for _ in range(6):
        w.observe(snap(telemetry_fresh=False, connection="STALE"), now=t[0]); t[0] += 1.0
    ev = w.events(500)
    assert len([e for e in ev if e["type"] == "device_offline"]) == 1
    assert not [e for e in ev if e["type"] in ("communication_lost", "invalid_readings")]


def test_attestation_makes_verified_and_lapses_when_pin_table_changes(tmp_path):
    w = HardwareWatch(str(tmp_path / "w.json"))
    w.attest("a3144", "adam", "looked at the connector", "W2-V12-CH343-UNVERIFIED")
    v = by_id(w.evaluate(snap()))["a3144"]["verification"]
    assert v["status"] == "physically_verified" and "adam" in json.dumps(v)
    # persisted
    assert by_id(HardwareWatch(str(tmp_path / "w.json")).evaluate(snap()))["a3144"]["verification"]["status"] == "physically_verified"
    # a different pin signature invalidates it
    data = json.loads((tmp_path / "w.json").read_text())
    data["attestations"]["a3144"]["pin_signature"] = "deadbeefdeadbeef"
    (tmp_path / "w.json").write_text(json.dumps(data))
    assert by_id(HardwareWatch(str(tmp_path / "w.json")).evaluate(snap()))["a3144"]["verification"]["status"] != "physically_verified"


def test_attesting_the_esp32_or_an_unknown_component_is_refused():
    w = HardwareWatch(None)
    with pytest.raises(ValueError):
        w.attest("nonsense", "adam", "", None)


# ------------------------------------------------------------------ calibration
def test_calibration_units_and_refusals():
    assert cal.to_channel_unit("ina219.voltage", 24000, "mV") == pytest.approx(24.0)
    assert cal.to_channel_unit("ds18b20.housing", 300.15, "K") == pytest.approx(27.0)
    assert cal.to_channel_unit("adxl345.z", 9.80665, "m/s²") == pytest.approx(1.0)
    for bad in (("ina219.voltage", 1, "A"), ("ina219.voltage", "x", "V"), ("ina219.voltage", float("nan"), "V")):
        with pytest.raises(cal.CalibrationError):
            cal.to_channel_unit(*bad)


def test_capture_refuses_simulated_stale_unavailable_and_unstable():
    series = [[i, 24.0 + 0.001 * (i % 3)] for i in range(40)]
    ok = cal.capture("ina219.voltage", snap(), series, 8.0)
    assert ok["provenance"] == "MEASURED" and ok["stable"] and ok["n"] == 40
    with pytest.raises(cal.CalibrationError) as e:
        cal.capture("ina219.voltage", snap(origin="simulation"), series, 8.0)
    assert e.value.code == "NOT_PHYSICAL"
    with pytest.raises(cal.CalibrationError) as e:
        cal.capture("ina219.voltage", snap(telemetry_fresh=False), series, 8.0)
    assert e.value.code == "STALE"
    with pytest.raises(cal.CalibrationError) as e:
        cal.capture("ina219.voltage", snap(sensor_status={"voltage": "invalid"}), series, 8.0)
    assert e.value.code == "SENSOR_UNAVAILABLE"
    with pytest.raises(cal.CalibrationError) as e:
        cal.capture("ina219.voltage", snap(), series[:3], 8.0)
    assert e.value.code == "TOO_FEW_SAMPLES"
    noisy = [[i, 24.0 + (3.0 if i % 2 else -3.0)] for i in range(40)]
    assert cal.capture("ina219.voltage", snap(), noisy, 8.0)["stable"] is False


def test_linear_calibration_passes_and_fails_honestly():
    good = cal.preview("ina219.voltage", [{"reference": 12.0, "measured": 12.2}, {"reference": 24.0, "measured": 24.3}])
    assert good["passed"] and good["applies_as"] == "DERIVED" and good["fit"]["gain"] == pytest.approx(0.9921, abs=0.01)
    assert good["after"]["rmse"] < good["before"]["rmse"]
    short = cal.preview("ina219.voltage", [{"reference": 12.0, "measured": 12.2}])
    assert not short["passed"] and short["reasons"]
    narrow = cal.preview("ina219.voltage", [{"reference": 12.0, "measured": 12.2}, {"reference": 12.5, "measured": 12.7}])
    assert not narrow["passed"]
    wild = cal.preview("ina219.voltage", [{"reference": 12.0, "measured": 24.0}, {"reference": 24.0, "measured": 48.0}])
    assert not wild["passed"]                                # a correction of 0.5x is not calibration: wrong reference or faulty part
    unstable = cal.preview("ina219.voltage", [{"reference": 12.0, "measured": 12.2, "stable": False}, {"reference": 24.0, "measured": 24.3}])
    assert not unstable["passed"]


def test_ppr_estimate_proposes_firmware_change_and_never_applies_it():
    pv = cal.preview("a3144.rpm", [{"reference": 1000, "measured": 2000}, {"reference": 2000, "measured": 4000}], source_facts={"hall_pulses_per_rev": 1.0})
    assert pv["passed"] and pv["fit"]["pulses_per_rev_integer"] == 2
    assert pv["firmware_proposal"] and "HALL_PULSES_PER_REV" in json.dumps(pv["firmware_proposal"])
    stationary = cal.preview("a3144.rpm", [{"reference": 0, "measured": 0}, {"reference": 1000, "measured": 1000}], source_facts={"hall_pulses_per_rev": 1.0})
    assert not stationary["passed"]


def test_current_calibration_requires_shunt_confirmation_and_baseline_has_no_spl_claim():
    base = cal.preview("ina219.current", [{"reference": 0.5, "measured": 0.52}, {"reference": 2.0, "measured": 2.05}])
    assert not base["passed"] and any("shunt" in r.lower() for r in base["reasons"])
    wrong = cal.preview("ina219.current", [{"reference": 0.5, "measured": 0.52}, {"reference": 2.0, "measured": 2.05}], {"shunt_ohm_confirmed": 0.05})
    assert not wrong["passed"]                                       # a different shunt is a firmware configuration change, never absorbed into a gain
    ok = cal.preview("ina219.current", [{"reference": 0.5, "measured": 0.52}, {"reference": 2.0, "measured": 2.05}], {"shunt_ohm_confirmed": 0.1})
    assert ok["passed"]
    mic = cal.preview("inmp441.baseline", [{"measured": -62.0, "std": 0.4}])
    assert mic["passed"] and "not claimed" in mic["fit"]["sound_pressure_level"]
    assert not cal.preview("inmp441.baseline", [{"measured": -120.0}])["passed"]


def test_store_keeps_history_refuses_failed_validation_and_restores(tmp_path):
    st = cal.CalibrationStore(str(tmp_path / "c.json"))
    pv1 = cal.preview("ina219.voltage", [{"reference": 12.0, "measured": 12.2}, {"reference": 24.0, "measured": 24.3}])
    r1 = st.save("ina219.voltage", pv1, "adam", "TORQVA-01", "3.3.2")
    bad = cal.preview("ina219.voltage", [{"reference": 12.0, "measured": 12.2}])
    with pytest.raises(cal.CalibrationError):
        st.save("ina219.voltage", bad, "adam", "TORQVA-01", "3.3.2")
    assert st.active("ina219.voltage")["id"] == r1["id"]            # a failed save leaves the previous calibration active
    pv2 = cal.preview("ina219.voltage", [{"reference": 12.0, "measured": 12.1}, {"reference": 24.0, "measured": 24.1}])
    r2 = st.save("ina219.voltage", pv2, "adam", "TORQVA-01", "3.3.2")
    assert st.active("ina219.voltage")["id"] == r2["id"] and len(st.history("ina219.voltage")) == 2
    back = st.restore("ina219.voltage", r1["id"], "adam")
    assert st.active("ina219.voltage")["id"] == back["id"] and back["restored_from"] == r1["id"]
    again = cal.CalibrationStore(str(tmp_path / "c.json"))
    assert again.active("ina219.voltage")["id"] == back["id"]
    with pytest.raises(cal.CalibrationError):
        st.restore("ina219.voltage", "ffffffff", "adam")


def test_applicability_follows_device_and_corrected_value_is_derived_only(tmp_path):
    st = cal.CalibrationStore(None)
    pv = cal.preview("ina219.voltage", [{"reference": 12.0, "measured": 12.2}, {"reference": 24.0, "measured": 24.3}])
    rec = st.save("ina219.voltage", pv, "adam", "TORQVA-01", "3.3.2")
    facts = hr.firmware_source_facts()
    assert st.applicability("ina219.voltage", "TORQVA-01", "3.3.2", facts)["status"] == "applicable"
    assert st.applicability("ina219.voltage", "TORQVA-02", "3.3.2", facts)["status"] == "not_applicable"
    assert st.applicability("ina219.voltage", "TORQVA-01", "9.9.9", facts)["status"] in ("review", "not_applicable")
    raw = 24.3
    assert cal.corrected(rec, raw) == pytest.approx(24.0, abs=0.1)
    assert cal.corrected(None, raw) is None


# ------------------------------------------------------------------ diagnostics
def test_hardware_check_without_a_device_is_not_pass_and_sends_nothing():
    inv = hr.evaluate_inventory({"origin": "none"}, 1000.0, {}, {})
    res = hdiag.run_check({"origin": "none"}, inv, hr.pin_table(), hdiag.comms_health({"origin": "none"}), None)
    assert res["overall"] == "not_tested"
    assert res["motor_started"] is False and res["traffic_sent"] is False
    assert [s["name"] for s in res["stages"]] == ["Checking connection", "Checking components", "Evaluating results"]
    assert res["not_verified"]


def test_hardware_check_reports_what_it_sees():
    s = snap(sensor_health_leds=[1, 1, 1, 2, 1], sensor_status={**snap()["sensor_status"], "current": "invalid"})
    inv = hr.evaluate_inventory(s, 1000.0, {}, {})
    res = hdiag.run_check(s, inv, hr.pin_table(), hdiag.comms_health(s), None)
    assert res["overall"] in ("warn", "fail")
    assert any(c["id"] == "sensors" and c["status"] in ("warn", "fail") for c in res["checks"])


def test_comms_metrics_name_their_source_and_unsupported_is_none_not_zero():
    c = hdiag.comms_health(snap())
    for key, m in c.items():
        assert m.get("how"), key                                      # every metric names where it comes from
    assert c["latency_ms"]["value"] is None                           # no link_quality in this snapshot: "not reported", not 0
    assert c["telemetry_loss_pct"]["value"] is None and c["wifi_rssi_dbm"]["value"] is None
    s = snap(link_quality={"heartbeat_rtt_ms": {"median": 12.0, "p95": 20.0, "max": 25.0, "samples": 30}, "heartbeats_sent": 40, "heartbeats_acked": 39},
             counters={"frames": 990, "missing": 10, "gaps": 2, "restarts": 0})
    c = hdiag.comms_health(s)
    assert c["latency_ms"]["value"]["median"] == 12.0 and c["latency_ms"]["samples"] == 30
    assert c["telemetry_loss_pct"]["value"] == pytest.approx(1.0)
    assert c["heartbeat_loss_pct"]["value"] == 0.0                    # the newest heartbeat may still be in flight: not counted as lost
    gone = hdiag.comms_health({"origin": "none", "counters": {"gaps": 3, "restarts": 2}})
    assert gone["sequence_gaps"]["value"] is None and gone["device_restarts"]["value"] is None      # counters of a device that is not connected are not presented as live


def test_redaction_removes_secrets():
    for text in ("password=hunter2 failed", "PSK: abcdefgh", "Authorization: Bearer abcdefabcdef", "token=abc123 key=zzz", "wifi pass: hunter2"):
        out = hdiag.redact(text)
        assert "hunter2" not in out and "abcdefgh" not in out and "abcdefabcdef" not in out and "abc123" not in out and "zzz" not in out, (text, out)


def test_log_export_is_redacted_and_bounded():
    rows = [{"at": 1.0, "type": "x", "source": "hardware", "device_id": None, "transport": None, "component": None, "text": "password=hunter2 set", "error": None, "recovery": None}]
    body, media, name = hdiag.export_logs(rows, "csv")
    assert "hunter2" not in body and name.endswith(".csv")
    body, media, name = hdiag.export_logs(rows, "jsonl")
    assert "hunter2" not in body


def test_recovery_plan_is_truthful_without_a_device():
    plan = hdiag.recovery_plan({"origin": "none", "connection": "DISCONNECTED"}, None, None)
    assert plan["needed"] and plan["steps"]
    assert "flash" not in json.dumps(plan["steps"]).lower()                      # no step flashes or replaces firmware
    assert any("flash" in n for n in plan["never"]) and any("motion" in n for n in plan["never"])
    assert not hdiag.recovery_plan(snap(), {"ready": True, "state": "READY"}, None)["needed"]


# ------------------------------------------------------------------ saved networks
def test_saved_networks_never_expose_the_password(tmp_path):
    sn = SavedNetworks(str(tmp_path / "n.json"), tmp_path / "sec")
    pub = sn.save("Lab Hotspot", "s3cret-pass")
    assert "s3cret-pass" not in json.dumps(pub) and pub["has_password"] is True
    raw = (tmp_path / "n.json").read_text()
    assert "s3cret-pass" not in raw                                   # encrypted at rest
    assert "s3cret-pass" not in json.dumps(sn.list()) and "s3cret-pass" not in json.dumps(sn.view(None, []))
    assert sn.credentials(pub["id"]) == ("Lab Hotspot", "s3cret-pass")
    assert SavedNetworks(str(tmp_path / "n.json"), tmp_path / "sec").credentials(pub["id"])[1] == "s3cret-pass"
    upd = sn.save("Lab Hotspot", None)                                # updating without a password keeps the stored one
    assert upd["id"] == pub["id"] and sn.credentials(pub["id"])[1] == "s3cret-pass"
    assert sn.remove(pub["id"]) and not sn.list()


def test_saved_network_validation():
    from torqva.device.saved_networks import validate_ssid
    for bad in ("", "x" * 33, "bad\x00name"):
        with pytest.raises(NetworkError):
            validate_ssid(bad)
    assert validate_ssid("Lab Hotspot 5G") == "Lab Hotspot 5G"


def test_saved_network_view_marks_active_and_last_result(tmp_path):
    sn = SavedNetworks(str(tmp_path / "n.json"), tmp_path / "sec")
    a, b = sn.save("A", "password-a1"), sn.save("B", "password-b1")
    sn.note_attempt(b["id"], "job1")
    view = {v["ssid"]: v for v in sn.view("A", [{"id": "job1", "state": "FAILED", "ssid": "B"}])}
    assert view["A"]["active"] is True and view["B"]["active"] is False
    assert "password" not in json.dumps(view).lower().replace("has_password", "")


# ------------------------------------------------------------------ backup / restore
def test_backup_excludes_secrets_and_plan_validates_compatibility(tmp_path):
    w = HardwareWatch(None)
    st = cal.CalibrationStore(None)
    pv = cal.preview("ina219.voltage", [{"reference": 12.0, "measured": 12.2}, {"reference": 24.0, "measured": 24.3}])
    st.save("ina219.voltage", pv, "adam", "TORQVA-01", "3.3.2")
    w.attest("a3144", "adam", "ok", "W2")
    doc = hcfg.make_backup(snap(), w, st, ["LabNet"], {"max_current_a": 3.0})
    text = json.dumps(doc)
    for forbidden in ("password\":", "psk", "token\":", "BEGIN", "secret"):
        assert forbidden not in text.lower() or forbidden == "secret" and False
    assert doc["format"] == hcfg.BACKUP_FORMAT and doc["device"]["device_id"] == "TORQVA-01"
    plan = hcfg.plan_restore(doc, snap(), pin_signature())
    assert plan["valid"] and plan["sections"]["calibration"]["applicable"] and plan["sections"]["operating_limits"]["applicable"] is False
    other = hcfg.plan_restore(doc, snap(device_id="TORQVA-02"), pin_signature())
    assert not other["sections"]["calibration"]["applicable"] and other["sections"]["calibration"]["skipped"]
    changed = hcfg.plan_restore(doc, snap(), "0000000000000000")
    assert not changed["sections"]["calibration"]["applicable"] and not changed["sections"]["wiring_inspections"]["applicable"]
    assert not hcfg.plan_restore({"format": "other"}, snap(), pin_signature())["valid"]
    assert not hcfg.plan_restore({**doc, "version": 99}, snap(), pin_signature())["valid"]


def test_restore_adds_to_history_and_changes_nothing_else(tmp_path):
    w, st = HardwareWatch(None), cal.CalibrationStore(None)
    pv = cal.preview("ina219.voltage", [{"reference": 12.0, "measured": 12.2}, {"reference": 24.0, "measured": 24.3}])
    first = st.save("ina219.voltage", pv, "adam", "TORQVA-01", "3.3.2")
    doc = hcfg.make_backup(snap(), w, st, [], None)
    pv2 = cal.preview("ina219.voltage", [{"reference": 12.0, "measured": 12.1}, {"reference": 24.0, "measured": 24.1}])
    st.save("ina219.voltage", pv2, "adam", "TORQVA-01", "3.3.2")
    plan = hcfg.plan_restore(doc, snap(), pin_signature())
    done = hcfg.apply_restore(doc, plan, w, st, "adam")
    assert done["calibration"] == ["ina219.voltage"]
    assert st.active("ina219.voltage")["restored_from"] == first["id"] and len(st.history("ina219.voltage")) == 3


# ------------------------------------------------------------------ motor and peripherals
def test_motor_view_keeps_four_kinds_of_value_apart_and_reads_the_source():
    m = hcfg.motor_config(snap(), None, None)
    keys = {r["key"] for r in m["rows"]}
    assert {"voltage", "rpm", "pwm", "ppr", "shunt"} <= keys
    for r in m["rows"]:
        assert {"rated", "firmware", "effective", "validated"} <= set(r)
    adv = m["advanced"]["pi"]
    main = (Path(__file__).resolve().parents[2] / "firmware" / "src" / "main.cpp").read_text()
    assert f"cfg.kp = {adv['kp']:g}f" in main and f"cfg.ki = {adv['ki']:g}f" in main        # the view equals the source: no copied constants
    assert m["advanced"]["live_controller"] is None
    off = hcfg.motor_config({"origin": "none"}, None, None)
    assert off["live"] is False and off["advanced"]["live_controller"] is None                  # live values only when a device is connected
    live = hcfg.motor_config(snap(ctl={"ff_pct": 40.0, "p_pct": 1.0, "i_pct": 0.5, "fresh": True}), None, None)
    assert live["live"] is True and live["advanced"]["live_controller"]["ff_pct"] == 40.0
    assert "START" not in json.dumps(m) and "STOP" not in json.dumps(m).replace("STOPS", "")


def test_peripherals_offer_no_test_the_firmware_cannot_do():
    inv = hr.evaluate_inventory(snap(), 1000.0, {}, {})
    p = hcfg.peripheral_config(snap(), inv)
    for k in ("oled", "leds", "buzzer"):
        assert "No " in p[k]["test"] and "command exists" in p[k]["test"]
    assert p["leds"]["mirror"] and len(p["leds"]["mirror"]) == 5


# ------------------------------------------------------------------ routes
def _entry(token, user, role):
    return {"sha256": hashlib.sha256(token.encode()).hexdigest(), "user": user, "role": role}


@pytest.fixture()
def api(tmp_path, monkeypatch):
    for k, f in (("TORQVA_HARDWARE_FILE", "hw.json"), ("TORQVA_CALIBRATION_FILE", "cal.json"), ("TORQVA_NETWORKS_FILE", "net.json"), ("TORQVA_SECRETS_DIR", "sec"),
                 ("TORQVA_DEVICE_CONFIG_FILE", "dc.json"), ("TORQVA_DEVICE_KEYS_FILE", "keys.json"), ("TORQVA_PROVISIONING_HISTORY", "ph.json")):
        monkeypatch.setenv(k, str(tmp_path / f))
    svc = SimulationService()
    app = FastAPI()
    app.include_router(create_router(svc, TokenAuth([_entry("a", "adam", "admin"), _entry("o", "olga", "operator"), _entry("v", "vera", "viewer")])))
    return svc, TestClient(app)


A = {"Authorization": "Bearer a"}
O = {"Authorization": "Bearer o"}
V = {"Authorization": "Bearer v"}
P = "/api/torqva"


def test_every_read_route_answers_and_requires_a_token(api):
    svc, c = api
    for path in ("/hardware/descriptor", "/hardware/states", "/hardware/pins", "/hardware/events", "/hardware/calibration", "/hardware/motor", "/hardware/peripherals", "/hardware/comms",
                 "/hardware/logs", "/hardware/recovery", "/hardware/pins/export?format=csv"):
        assert c.get(P + path).status_code in (401, 403), path
        assert c.get(P + path, headers=V).status_code == 200, path
    assert c.post(P + "/hardware/check", headers=V).status_code == 200


def test_admin_only_routes_refuse_lower_roles(api):
    svc, c = api
    for method, path in (("get", "/hardware/backup"), ("get", "/device/networks"), ("get", "/device/networks/laptop"), ("post", "/hardware/recovery"),
                         ("post", "/hardware/verification"), ("post", "/hardware/restore"), ("post", "/device/networks")):
        for h in (V, O):
            r = getattr(c, method)(P + path, headers=h, **({"json": {}} if method == "post" else {}))
            assert r.status_code == 403, (path, h)


def test_hardware_check_route_sends_no_frame_and_does_not_touch_the_bridge(api, monkeypatch):
    svc, c = api
    sent = []
    for name in ("send_command", "send_line", "_send", "send"):
        if hasattr(svc.bridge, name):
            monkeypatch.setattr(svc.bridge, name, lambda *a, **k: sent.append(a) or None)
    r = c.post(P + "/hardware/check", headers=V).json()
    assert r["traffic_sent"] is False and r["motor_started"] is False and r["overall"] == "not_tested"
    assert not sent


def test_pins_route_marks_verification_and_never_calls_wiring_verified_by_default(api):
    svc, c = api
    j = c.get(P + "/hardware/pins", headers=V).json()
    assert j["rows"] and all(r["verification"] != "physically_verified" for r in j["rows"])
    assert "NOT VERIFIED" in j["notice"]
    assert c.post(P + "/hardware/verification", headers=A, json={"component": "a3144", "note": "checked"}).status_code == 200
    j = c.get(P + "/hardware/pins", headers=V).json()
    assert any(r["component"] == "a3144" and r["verification"] == "physically_verified" for r in j["rows"])
    assert c.delete(P + "/hardware/verification/a3144", headers=A).json()["withdrawn"] is True
    assert c.post(P + "/hardware/verification", headers=A, json={"component": "nope", "note": ""}).status_code == 404


def test_calibration_routes_refuse_without_a_physical_device(api):
    svc, c = api
    assert c.post(P + "/hardware/calibration/ina219.voltage/capture", headers=O, json={"seconds": 8}).status_code in (409, 422)
    assert c.post(P + "/hardware/calibration/nope/capture", headers=O, json={"seconds": 8}).status_code == 404
    pts = {"points": [{"reference": 12, "measured": 12.2}, {"reference": 24, "measured": 24.3}]}
    pv = c.post(P + "/hardware/calibration/ina219.voltage/preview", headers=O, json=pts)
    assert pv.status_code == 200 and pv.json()["passed"]
    # saving needs an admin AND a connected, identified device
    assert c.post(P + "/hardware/calibration/ina219.voltage/save", headers=O, json=pts).status_code == 403
    assert c.post(P + "/hardware/calibration/ina219.voltage/save", headers=A, json=pts).status_code == 409
    assert c.post(P + "/hardware/calibration/ina219.voltage/preview", headers=O, json={"points": [{"reference": 1, "unit": "A", "measured": 1}]}).status_code == 422


def test_saved_network_routes_never_return_or_log_the_password(api, caplog):
    svc, c = api
    r = c.post(P + "/device/networks", headers=A, json={"ssid": "LabNet", "password": "hunter2-secret"})
    assert r.status_code == 200 and "hunter2-secret" not in r.text
    lst = c.get(P + "/device/networks", headers=A)
    assert "hunter2-secret" not in lst.text and lst.json()["networks"][0]["ssid"] == "LabNet"
    audit = json.dumps(svc.store.audit_log("device_network_saved"))
    assert "device_network_saved" in audit and "hunter2-secret" not in audit
    assert "hunter2-secret" not in caplog.text
    bk = c.get(P + "/hardware/backup", headers=A).text
    assert "hunter2-secret" not in bk and "LabNet" in bk
    nid = r.json()["id"]
    assert c.delete(P + f"/device/networks/{nid}", headers=A).status_code == 200
    assert c.delete(P + "/device/networks/zzzz", headers=A).status_code == 422


def test_connect_saved_network_goes_through_the_staged_switch_and_needs_a_device(api):
    svc, c = api
    nid = c.post(P + "/device/networks", headers=A, json={"ssid": "LabNet", "password": "hunter2-secret"}).json()["id"]
    r = c.post(P + f"/device/networks/{nid}/connect", headers=A)
    assert r.status_code in (409, 422) and "hunter2-secret" not in r.text   # the staged switch refuses (here: no trust anchor / no device); a refusal never echoes the credential
    nopw = c.post(P + "/device/networks", headers=A, json={"ssid": "NoPw"}).json()["id"]
    r = c.post(P + f"/device/networks/{nopw}/connect", headers=A)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "PASSWORD_NEEDED"


def test_restore_route_plans_before_applying(api):
    svc, c = api
    doc = json.loads(c.get(P + "/hardware/backup", headers=A).text)
    r = c.post(P + "/hardware/restore", headers=A, json={"document": doc}).json()
    assert r["applied"] is False and r["plan"]["valid"]
    r = c.post(P + "/hardware/restore", headers=A, json={"document": doc, "apply": True}).json()
    assert r["applied"] is False and "nothing" in r.get("message", "").lower()
    assert c.post(P + "/hardware/restore", headers=A, json={"document": {"format": "x"}}).json()["plan"]["valid"] is False


def test_wifi_link_hold_refuses_inbound_links_until_released(api):
    svc, c = api
    from torqva.device.device_link import DeviceLinkManager
    svc.bridge.link = DeviceLinkManager(svc.bridge)
    assert c.post(P + "/device/wifi-link/hold", headers=A).json()["held"] is True
    ok, why = svc.bridge.link.admit("10.0.0.5")
    assert ok is False and why.startswith("HELD_BY_OPERATOR")
    assert c.post(P + "/device/wifi-link/release", headers=A).json()["held"] is False
    ok, why = svc.bridge.link.admit("10.0.0.6")
    assert ok is True


def test_bridge_link_quality_and_authentication_retry_guard():
    from torqva.telemetry.device_state import Conn
    svc = SimulationService()
    b = svc.bridge
    lq = b.snapshot()["link_quality"]
    assert lq["heartbeat_rtt_ms"] is None and lq["heartbeats_sent"] == 0 and lq["heartbeats_acked"] == 0   # nothing measured: nothing invented
    ok, why = b.retry_authentication()
    assert ok is False and "no connected link" in why                           # not connected: refused, state untouched
    b.model.conn, b._transport = Conn.CONNECTED, object()
    b.model.status = {"drive": "PWM"}
    b._auth = {"state": "failed"}
    ok, why = b.retry_authentication()
    assert ok is False and "not idle" in why and b._auth == {"state": "failed"}   # a running drive is never put at risk by a new session
    b.model.status = {"drive": "IDLE"}
    b._auth = {"state": "active"}
    assert b.retry_authentication()[0] is False and b._auth == {"state": "active"}
    b._auth = {"state": "wait_ok"}
    assert b.retry_authentication()[0] is False
    b._auth, b._auth_next = {"state": "failed"}, 999.0
    assert b.retry_authentication()[0] is True and b._auth == {"state": "none"} and b._auth_next == 0.0
    b.model.conn, b._transport = Conn.DISCONNECTED, None


# ------------------------------------------------------------------ the inventory is two views: a static descriptor and small dynamic states
def _compose(desc, st):
    """What the page does with the two responses (frontend/src/hardware/hwUtil.js useInventory): the descriptor's fields plus the states'."""
    sv = {i["id"]: i for i in st["items"]}
    items = []
    for d in desc["items"]:
        s = sv[d["id"]]
        meas = {m["signal"]: m for m in s["measurements"]}
        it = {**{k: v for k, v in d.items() if k != "measures"}, **{k: v for k, v in s.items() if k != "measurements"}}
        it["measurements"] = [{**m, **meas[m["signal"]]} for m in d["measures"]]
        items.append(it)
    return items


@pytest.mark.parametrize("snapshot", [snap(), snap(sensor_status={"rpm": "valid", "current": "invalid", "voltage": "invalid", "housing": "valid", "acceleration": "valid", "microphone": "valid"}),
                                      snap(handshake=False, telemetry_fresh=False, connection="DISCONNECTED"), snap(origin="device_firmware_simulation")])
def test_descriptor_plus_states_carry_exactly_what_the_full_evaluation_carries(snapshot):
    full = hr.evaluate_inventory(snapshot, 1000.0)
    desc, st = hr.descriptor(), hr.states_view(full)
    assert _compose(desc, st) == full["items"]                                  # nothing lost, nothing invented by the split
    assert st["counts"] == full["counts"] and st["device"] == full["device"] and st["descriptor_revision"] == desc["revision"]
    assert desc["board"] == full["board"] and desc["discovery"] == full["discovery"]
    assert [g["name"] for g in full["groups"]] == desc["group_order"]


def test_the_descriptor_does_not_depend_on_the_device_and_the_states_are_much_smaller():
    a = hr.descriptor()
    hr.evaluate_inventory(snap(), 5.0)
    hr.evaluate_inventory(snap(handshake=False, connection="DISCONNECTED"), 6.0)
    assert hr.descriptor() == a and hr.descriptor()["revision"] == a["revision"]
    full = hr.evaluate_inventory(snap(), 7.0)
    n = lambda o: len(json.dumps(o, separators=(",", ":")))
    assert n(hr.states_view(full)) < n(full) / 3                                # the part that is read often is a fraction of the whole
    assert n(full) > n(hr.states_view(full)) + n(a) - 2000                      # and the groups copy of the items is gone


def test_descriptor_route_revalidates_with_its_content_hash_and_states_names_the_revision(api):
    svc, c = api
    r = c.get(P + "/hardware/descriptor", headers=V)
    assert r.status_code == 200 and r.headers["etag"] == f'"{r.json()["revision"]}"' and "no-cache" in r.headers["cache-control"]
    again = c.get(P + "/hardware/descriptor", headers={**V, "If-None-Match": r.headers["etag"]})
    assert again.status_code == 304 and again.content == b"" and again.headers["etag"] == r.headers["etag"]
    assert c.get(P + "/hardware/descriptor", headers={**V, "If-None-Match": '"stale"'}).status_code == 200
    st = c.get(P + "/hardware/states", headers=V).json()
    assert st["descriptor_revision"] == r.json()["revision"] and "groups" not in st and "history_count" in st
    assert c.get(P + "/hardware/inventory", headers=V).status_code == 404       # the combined payload was replaced, not kept beside the new routes


def test_a_hardware_change_reaches_the_browser_stream_as_an_event(tmp_path):
    from torqva.telemetry.events import EventHub
    hub = EventHub()
    client = hub.subscribe()
    w = HardwareWatch(None, publish=hub.publish, debounce_s=2.0)
    gone = snap(handshake=False, telemetry_fresh=False, connection="DISCONNECTED")
    for t, sn in ((100.0, snap()), (400.0, gone), (410.0, gone)):               # the change must be stable for the debounce time before it is an event
        w.observe(sn, now=t)
    names = [e["name"] for e in client.drain(include_telemetry=True)]
    assert "hardware_change" in names                                           # the page refreshes its states when this arrives instead of polling quickly


# ------------------------------------------------------------------ the catalog's claims are checked against the firmware source, not trusted
ROOT = Path(__file__).resolve().parents[2]


def test_every_driver_file_the_catalog_names_exists_in_the_firmware():
    named = [(c["id"], m.group(0)) for c in hr.CATALOG for m in [re.match(r"firmware/[\w./-]+?\.(?:cpp|h)\b|firmware/[\w./-]+", c.get("driver", ""))] if m]
    assert len(named) >= 6
    for cid, path in named:
        assert (ROOT / path).exists(), (cid, path)


def test_microphone_and_rfid_detection_text_matches_what_the_firmware_actually_checks():
    acoustic = (ROOT / "firmware" / "lib" / "torqva_core" / "sensors" / "acoustic.cpp").read_text(encoding="utf-8")
    assert "ACOUSTIC_ALL_ZERO" in acoustic and "count < 64" in acoustic          # what makes a microphone window invalid
    mic = next(c for c in hr.CATALOG if c["id"] == "inmp441")["detection"]
    assert "all zero" in mic and "non-constant" not in mic                       # the text names those two conditions and claims nothing more
    rc = (ROOT / "firmware" / "src" / "sensors" / "rc522_driver.cpp").read_text(encoding="utf-8")
    assert "kVersionReg = 0x37" in rc and "v != 0x00 && v != 0xFF" in rc          # the RC522 probe is a VersionReg read, 0x00 and 0xFF rejected
    assert "VersionReg" in next(c for c in hr.CATALOG if c["id"] == "rc522")["detection"]
    for pin in ("MIC_BCLK", "MIC_WS", "MIC_DIN", "RFID_SS", "RFID_SCK", "RFID_MOSI", "RFID_MISO", "RFID_RST"):
        assert re.search(rf"constexpr int {pin} = \d+;", PINMAP), pin             # every signal the catalog lists exists in the firmware pin map
    rows = {r["pin_name"] for r in hr.pin_table()["rows"]}
    assert {"MIC_BCLK", "MIC_WS", "MIC_DIN", "RFID_SS", "RFID_SCK", "RFID_MOSI", "RFID_MISO", "RFID_RST"} <= rows


def test_no_physical_header_position_is_drawn_while_the_board_is_unverified():
    b = hr.BOARD["development_board"]
    assert b["status"] == "NOT_VERIFIED"
    t = hr.pin_table()
    assert all("header" not in json.dumps(r).lower() for r in t["rows"])         # logical GPIO numbers only


def test_an_unreadable_calibration_file_is_kept_aside_and_reported_not_overwritten(tmp_path):
    f = tmp_path / "c.json"
    st = cal.CalibrationStore(str(f))
    st.save("ina219.voltage", cal.preview("ina219.voltage", [{"reference": 12.0, "measured": 12.2}, {"reference": 24.0, "measured": 24.3}]), "adam", "TORQVA-01", "3.3.2")
    good = f.read_text(encoding="utf-8")
    f.write_text(good[: len(good) // 2], encoding="utf-8")                      # a torn write
    again = cal.CalibrationStore(str(f))
    assert again.active("ina219.voltage") is None and again.load_problem and "kept as" in again.load_problem
    kept = list(tmp_path.glob("c.json.unreadable-*"))
    assert len(kept) == 1 and kept[0].read_text(encoding="utf-8") == good[: len(good) // 2]   # the damaged bytes are preserved for recovery
    again.save("ina219.voltage", cal.preview("ina219.voltage", [{"reference": 12.0, "measured": 12.1}, {"reference": 24.0, "measured": 24.1}]), "adam", "TORQVA-01", "3.3.2")
    assert kept[0].exists()                                                    # a later save does not touch it
    assert cal.CalibrationStore(str(f)).load_problem is None


def test_calibration_overview_reports_a_load_problem_and_keeps_raw_values_labelled(api):
    svc, c = api
    svc.calibration.load_problem = "x"
    body = c.get(P + "/hardware/calibration", headers=V).json()
    assert body["load_problem"] == "x" and body["applies_as"] == "DERIVED"
    for ch in body["channels"]:
        assert ch["corrected"] is None or ch["corrected"]["provenance"] == "DERIVED"
        assert ch["live"]["provenance"] in (None, "MEASURED")


def test_needs_firmware_list_names_only_commands_the_firmware_lacks():
    proto = (ROOT / "firmware" / "lib" / "torqva_core" / "communication" / "protocol.cpp").read_text(encoding="utf-8")
    names = set(re.findall(r'case CmdType::(\w+): return "\1";', proto))
    assert names == set(hcfg.FIRMWARE_COMMANDS)                                  # a new firmware command fails this: review the list below, then update both
    assert not [c for c in names if re.search(r"OLED|LED|BUZZER|MIC|GAIN|SHUNT|PPR|DISPLAY", c)]   # nothing in the table configures the parts the list says cannot be configured
    assert re.search(r"constexpr int ESTOP_INPUT = UNCONFIGURED;", PINMAP) and re.search(r"constexpr int MOTOR_RELAY = UNCONFIGURED;", PINMAP)
    areas = {n["area"] for n in hcfg.NEEDS_FIRMWARE}
    assert {"OLED display", "Indicator LEDs", "Buzzer", "RC522 reader", "INMP441 microphone", "Motor controller", "Physical emergency stop"} <= areas
    inv = hr.evaluate_inventory(snap(), 1000.0, {}, {})
    assert hcfg.peripheral_config(snap(), inv)["needs_firmware"] == hcfg.NEEDS_FIRMWARE
    assert {n["area"] for n in hcfg.motor_config(snap(), None, None)["needs_firmware"]} == {"Motor controller", "Hall sensor", "Current sense", "Physical emergency stop"}

def test_the_motor_page_shows_what_the_motor_build_sets_and_claims_no_protection():
    """The motor build overrides the compiled defaults (main.cpp), and the firmware source evaluates no protective trip (docs/architecture/OPERATING_LIMITS.md)."""
    main = hr.MAIN_CPP.read_text(encoding="utf-8")
    s = hcfg.motor_source_facts()
    for name in ("ramp_pct_per_s", "max_duty_pct", "volt_min_v", "volt_max_v"):
        assert f"lim.{name} = {s[name]:.1f}f;" in main, name
    assert s["rpm_loss_ms"] == 3000 and "lim.rpm_loss_ms = HALL_FAULT_MS;" in main                       # config_pins.h, not the compiled default of 1000
    m = hcfg.motor_config(snap(), None, None)
    rows = {r["key"]: r["firmware"] for r in m["rows"]}
    assert rows["duty"]["value"] == s["max_duty_pct"] and rows["ramp"]["value"] == s["ramp_pct_per_s"]
    assert "evaluates no protective trip" in m["protections"]["effective_text"]
    assert all("not evaluated" in p["note"] for p in m["protections"]["source"])
