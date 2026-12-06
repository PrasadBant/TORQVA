"""Diagnostic Workflow coordinator, shared measurements, incident registry and Copilot.

Every device input here is an explicitly labelled SYNTHETIC FIXTURE (a fake bridge), except the recorded-session test, which reads real files from
backend/sessions when they exist. Nothing here is powered-motor validation.
"""
import collections
import json
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import hashlib

from torqva.access.auth import TokenAuth
from torqva.api.routes import create_router, install_error_handlers
from torqva.intelligence import measurements as M
from torqva.intelligence.copilot import Copilot, DocIndex, deterministic_answer, grounding, redact
from torqva.intelligence.diagnostics import DiagnosticsService, analyze_readings
from torqva.intelligence.incidents import IncidentError, IncidentRegistry
from torqva.service import SimulationService

ROOT = Path(__file__).resolve().parents[2]


# ------------------------------------------------------------------------------------------------ synthetic fixture: a fake bridge
class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def reading(value, valid=True, at=None, stale=False, origin="device_measurement"):
    return {"value": value if valid else None, "valid": valid, "stale": stale, "origin": origin, "received_unix": at}


class FakeModel:
    def __init__(self):
        self.history = collections.deque(maxlen=3600)
        self.accel_history = collections.deque(maxlen=1800)
        self.status = {"state": "OK", "reason": "", "drive": "IDLE", "dev": "FIXTURE-1", "fw": "fixture"}


class FakeBridge:
    """SYNTHETIC FIXTURE. Any write path raises, so a test fails if the coordinator ever tries to send to the device."""

    def __init__(self, clock):
        self.clock = clock
        self.model = FakeModel()
        self.values = {}
        self.fresh = True
        self.handshake = True
        self.stop_reason = None
        self.writes = 0

    def snapshot(self):
        return {"connection": "CONNECTED" if self.handshake else "DISCONNECTED", "handshake": self.handshake, "origin": "physical_device" if self.handshake else "none",
                "device_id": "FIXTURE-1", "telemetry_fresh": self.fresh, "telemetry_age_s": 0.1, "last_rx_unix": self.clock(), "values": dict(self.values),
                "stop_reason": self.stop_reason, "state_label": "PHYSICAL DEVICE CONNECTED" if self.handshake else "DISCONNECTED", "counters": {}}

    def _send_line(self, *a, **k):
        self.writes += 1
        raise AssertionError("the coordinator must never write to the device")

    send_command = request_wifi_scan = request_ota = _send_line

    def fill(self, seconds, rpm=0.0, duty=0.0, volt=24.0, cur=0.5, housing=None, hz=10):
        t0 = self.clock() - seconds
        for n in range(int(seconds * hz) + 1):
            t = t0 + n / hz
            h = housing(t - t0) if callable(housing) else housing
            self.model.history.append({"t": t, "rpm": rpm, "current": cur, "voltage": volt, "power": None if volt is None or cur is None else volt * cur,
                                       "duty": duty, "setpoint": 0.0, "housing": h})
        now = self.clock()
        self.values = {"rpm": reading(rpm, rpm is not None, now), "current": reading(cur, cur is not None, now), "voltage": reading(volt, volt is not None, now),
                       "housing": reading(housing(seconds) if callable(housing) else housing, housing is not None, now),
                       "duty": {"value": duty, "valid": True, "stale": False, "origin": "device_command_state", "received_unix": now},
                       "setpoint": {"value": 0.0, "valid": True, "stale": False, "origin": "device_command_state", "received_unix": now}}


class FakeService:
    def __init__(self, clock):
        self.bridge = FakeBridge(clock)
        self.orch = None
        self.running = False
        from torqva.intelligence.references import ReferenceRegistry
        self.references = ReferenceRegistry(None)

    def telemetry(self, n):
        return []


@pytest.fixture
def rig():
    clock = Clock()
    svc = FakeService(clock)
    diag = DiagnosticsService(svc, IncidentRegistry(None, wall=clock), wall=clock)
    return clock, svc, diag


# ------------------------------------------------------------------------------------------------ shared measurements
def test_power_is_derived_from_measured_voltage_and_current_with_its_inputs(rig):
    clock, svc, diag = rig
    svc.bridge.fill(10, volt=24.0, cur=0.5, housing=25.0)
    v = diag.measurements("PHYSICAL")["values"]
    assert v["power"]["source"] == M.DERIVED and v["power"]["inputs"] == ["voltage", "current"] and v["power"]["value"] == pytest.approx(12.0)
    assert v["rpm"]["source"] == M.MEASURED and v["duty"]["source"] == M.COMMANDED


def test_invalid_sensor_is_unavailable_never_zero_and_power_names_the_missing_input(rig):
    clock, svc, diag = rig
    svc.bridge.fill(10, cur=None, housing=25.0)
    v = diag.measurements("PHYSICAL")["values"]
    assert v["current"]["source"] == M.UNAVAILABLE and v["current"]["value"] is None and "invalid" in v["current"]["reason"]
    assert v["current"]["fallback"]["available"] is False
    assert v["power"]["source"] == M.UNAVAILABLE and "current" in v["power"]["reason"]


def test_stale_reading_keeps_its_old_value_labelled_stale_with_its_age(rig):
    clock, svc, diag = rig
    svc.bridge.fill(5, housing=25.0)
    svc.bridge.values["rpm"] = reading(1000.0, True, clock() - 7.0)
    v = diag.measurements("PHYSICAL")["values"]
    assert v["rpm"]["source"] == M.STALE and v["rpm"]["value"] == 1000.0 and v["rpm"]["age_s"] == pytest.approx(7.0)


def test_rpm_has_no_estimate_and_duty_is_never_used_as_speed(rig):
    clock, svc, diag = rig
    svc.bridge.fill(5, rpm=None, duty=40.0, housing=25.0)
    v = diag.measurements("PHYSICAL")["values"]
    assert v["rpm"]["source"] == M.UNAVAILABLE and "PWM duty is a command" in v["rpm"]["fallback"]["reason"]
    assert all(m["source"] != M.ESTIMATED for m in v.values())


def test_energy_integral_never_bridges_a_gap():
    pts = [(0, 10.0), (1, 10.0), (2, 10.0), (10, 10.0), (11, 10.0), (12, None), (13, 10.0), (14, 10.0)]
    e = M.integrate_energy(pts)
    assert e["energy_j"] == pytest.approx(40.0) and e["covered_s"] == pytest.approx(4.0) and e["gaps"] == 2


def test_heating_rate_uses_one_sample_per_second_and_reports_its_standard_error():
    pts = [(t / 10, 25.0 + 0.01 * int(t / 10)) for t in range(0, 600)]       # 1 °C per 100 s, repeated at 10 Hz
    hr = M.heating_rate(pts)
    assert hr["available"] and hr["value"] == pytest.approx(0.6, rel=1e-3) and hr["n"] == 60 and hr["stderr"] >= 0
    assert not M.heating_rate(pts[:50])["available"]


def test_speed_stability_needs_a_turning_shaft():
    assert not M.speed_stability([(t / 10, 0.0) for t in range(100)])["available"]
    s = M.speed_stability([(t / 10, 1000.0 + (5 if t % 2 else -5)) for t in range(100)])
    assert s["available"] and s["value"] == pytest.approx(0.5, rel=1e-3)


def test_simulated_values_are_labelled_simulated():
    v = M.normalize_simulated({"t": 5, "rpm": 1200.0, "current": 1.0, "voltage": 24.0, "housing": 30.0, "vib_rms": 0.1, "duty": 30.0, "setpoint": 1200.0})
    assert {v[k]["source"] for k in ("rpm", "current", "voltage", "housing", "vib_rms", "power")} == {M.SIMULATED}
    assert v["duty"]["source"] == M.COMMANDED


# ------------------------------------------------------------------------------------------------ incident registry
def test_registry_deduplicates_and_a_cleared_condition_does_not_resolve(tmp_path):
    clock = Clock()
    reg = IncidentRegistry(tmp_path / "inc.json", wall=clock)
    ev = {"kind": "x", "summary": "a"}
    a = reg.signal("PHYSICAL", "SIG", title="t", summary="s", severity="warn", evidence=ev)
    b = reg.signal("PHYSICAL", "SIG", title="t", summary="s", severity="warn", evidence=ev)
    assert a["id"] == b["id"] == "PHY-INC-0001" and len(reg.get("PHYSICAL", a["id"])["events"]) == 1
    reg.cleared("PHYSICAL", "SIG", "gone")
    inc = reg.get("PHYSICAL", a["id"])
    assert inc["open"] and not inc["condition_active"] and inc["state"] == "DETECTED"
    reg.signal("PHYSICAL", "SIG", title="t", summary="s", severity="warn", evidence=ev)
    assert reg.get("PHYSICAL", a["id"])["events"][-1]["kind"] == "observed_again"
    again = IncidentRegistry(tmp_path / "inc.json", wall=clock)                   # persisted
    assert again.get("PHYSICAL", a["id"])["title"] == "t"
    assert again.signal("PHYSICAL", "OTHER", title="t2", summary="s", severity="info", evidence=ev)["id"] == "PHY-INC-0002"


def test_physical_and_simulation_incidents_never_mix():
    reg = IncidentRegistry(None)
    p = reg.signal("PHYSICAL", "SIG", title="t", summary="s", severity="warn", evidence={"summary": "a"})
    s = reg.signal("SIMULATION", "SIG", title="t", summary="s", severity="warn", evidence={"summary": "a"})
    assert p["id"].startswith("PHY-") and s["id"].startswith("SIM-") and p["id"] != s["id"]
    with pytest.raises(IncidentError):
        reg.get("SIMULATION", p["id"])
    assert [i["id"] for i in reg.list("PHYSICAL")] == [p["id"]]


def test_operator_notes_record_decisions_and_an_intervention_moves_the_lifecycle():
    reg = IncidentRegistry(None)
    i = reg.signal("PHYSICAL", "SIG", title="t", summary="s", severity="warn", evidence={"summary": "a"})
    out = reg.add_note("PHYSICAL", i["id"], "intervention", "Re-seated the motor supply connector", "alice")
    assert out["state"] == "ACTION_RECORDED" and out["notes"][0]["by"] == "alice"
    with pytest.raises(IncidentError):
        reg.close("PHYSICAL", i["id"], "alice", "")
    assert not reg.close("PHYSICAL", i["id"], "alice", "fixed")["open"]
    assert reg.reopen("PHYSICAL", i["id"], "alice")["open"]


# ------------------------------------------------------------------------------------------------ deterministic rule checks (synthetic fixture)
def test_sensor_dropout_while_driving_opens_an_incident_and_restoration_is_recorded(rig):
    clock, svc, diag = rig
    svc.bridge.fill(5, rpm=None, duty=30.0, housing=25.0)
    diag.observe("PHYSICAL")
    incs = diag.registry.list("PHYSICAL")
    assert [i["signature"] for i in incs] == ["SENSOR_RPM"] and incs[0]["severity"] == "crit"
    clock.t += 1
    svc.bridge.fill(5, rpm=900.0, duty=30.0, housing=25.0)
    diag._meas_cache.clear()
    diag.observe("PHYSICAL")
    inc = diag.registry.get("PHYSICAL", incs[0]["id"])
    assert inc["open"] and not inc["condition_active"] and "measured data restored" in inc["events"][-1]["summary"]


def test_commanded_drive_without_shaft_response_names_the_low_bus_voltage(rig):
    clock, svc, diag = rig
    svc.bridge.fill(6, rpm=0.0, duty=50.0, volt=0.34, cur=0.0, housing=24.5)
    diag.observe("PHYSICAL")
    inc = next(i for i in diag.registry.list("PHYSICAL") if i["signature"] == "NO_SHAFT_RESPONSE")
    assert "0.34 V" in inc["summary"] and "20.0 V" in inc["summary"]


def test_a_sustained_condition_does_not_flood_the_incident_history(rig):
    clock, svc, diag = rig
    for _ in range(300):                                                       # 300 monitoring ticks, one per simulated second
        clock.t += 1
        svc.bridge.fill(6, rpm=0.0, duty=50.0, volt=0.34, cur=0.0, housing=24.5)
        diag._meas_cache.clear()
        diag.observe("PHYSICAL")
    (summary,) = diag.registry.list("PHYSICAL")
    inc = diag.registry.get("PHYSICAL", summary["id"])
    assert len(inc["events"]) <= 3 and len(inc["evidence"]) <= 2 and inc["events"][0]["kind"] == "detected"
    assert inc["observed_for_s"] >= 290


def test_idle_motor_opens_nothing_and_telemetry_loss_never_closes_an_incident(rig):
    clock, svc, diag = rig
    svc.bridge.fill(5, rpm=0.0, duty=0.0, housing=25.0)
    diag.observe("PHYSICAL")
    assert diag.registry.list("PHYSICAL") == []
    svc.bridge.stop_reason = "SESSION_LOST"
    diag.observe("PHYSICAL")
    (inc,) = diag.registry.list("PHYSICAL")
    svc.bridge.fresh = False
    diag._meas_cache.clear()
    diag.observe("PHYSICAL")
    inc = diag.registry.get("PHYSICAL", inc["id"])
    assert inc["open"] and inc["events"][-1]["kind"] == "telemetry_lost"


def test_firmware_trips_are_read_from_the_raw_status_frame(rig):
    clock, svc, diag = rig
    svc.bridge.fill(3, housing=25.0)
    svc.bridge.model.status.update({"state": "EMERGENCY_STOP", "reason": "TEMP_STOP"})
    diag.observe("PHYSICAL")
    (inc,) = diag.registry.list("PHYSICAL")
    assert inc["signature"] == "FIRMWARE_EMERGENCY_STOP" and "TEMP_STOP" in inc["summary"] and inc["severity"] == "crit"
    assert inc["title"] == "Firmware reports a protective fault"


def test_with_no_captured_reference_the_condition_is_never_normal(rig):
    clock, svc, diag = rig
    svc.bridge.fill(5, housing=25.0)
    ref = next(r for r in diag.readiness("PHYSICAL") if r["key"] == "reference")
    assert ref["state"] == "REFERENCE_UNAVAILABLE" and "no reference has been captured" in ref["detail"]
    # stopped drive: neither a fault nor demonstrated health
    assert diag.overview("PHYSICAL")["condition"]["state"] == "IDLE_NOT_ASSESSED"
    # driven at a normal speed without any validated reference: still never "normal"
    clock.t += 2.0
    svc.bridge.fill(5, rpm=1500.0, duty=50.0, cur=1.0, housing=25.0)
    assert diag.overview("PHYSICAL")["condition"]["state"] == "INSUFFICIENT_EVIDENCE"


def test_analyze_now_records_timestamped_stages_and_never_writes_to_the_device(rig):
    clock, svc, diag = rig
    svc.bridge.fill(5, rpm=0.0, duty=50.0, volt=0.3, cur=0.0, housing=25.0)
    out = diag.analyze("PHYSICAL", "tester")
    a = out["assessment"]
    assert [s["stage"] for s in a["stages"]][0] == "Read telemetry" and all(s["finished_at"] >= s["started_at"] for s in a["stages"])
    assert "NO_SHAFT_RESPONSE" in a["fired"] and svc.bridge.writes == 0


def test_disconnected_device_gives_an_honest_waiting_state(rig):
    clock, svc, diag = rig
    svc.bridge.handshake = False
    ov = diag.overview("PHYSICAL")
    assert ov["condition"]["state"] == "TELEMETRY_UNAVAILABLE" and ov["measurements"]["values"] == {}
    assert all(r["state"] == "WAITING_FOR_TELEMETRY" for r in ov["readiness"] if r["key"] != "copilot")


def test_simulation_before_its_first_sample_is_unavailable_not_normal(rig):
    clock, svc, diag = rig
    svc.running = True
    svc.telemetry = lambda _n: []
    ov = diag.overview("SIMULATION")
    assert ov["measurements"]["running"] is False
    assert ov["condition"]["state"] == "TELEMETRY_UNAVAILABLE"
    assert ov["readiness"][0]["state"] == "WAITING_FOR_TELEMETRY"


# ------------------------------------------------------------------------------------------------ historical diagnosis
FIXTURE_HEADER = "time_s,rpm[rpm],rpm_valid,current[A],current_valid,voltage[V],voltage_valid,power[W],power_valid,housing_temp[C],housing_temp_valid,ambient_temp[C],ambient_temp_valid,duty[%],duty_valid,vib_rms[g],vib_rms_valid,score,score_status\n"


def test_recorded_session_analysis_on_a_labelled_synthetic_fixture(tmp_path):
    rows = [FIXTURE_HEADER] + [f"{1000 + i * 0.1:.3f},0.0,1,0.010,1,0.34,1,0.003,1,24.5,1,,0,50.00,1,,0,,\n" for i in range(100)]
    rows += [f"{1010 + i * 0.1:.3f},,0,0.010,1,0.34,1,0.003,1,24.5,1,,0,50.00,1,,0,,\n" for i in range(10)]
    (tmp_path / "readings.csv").write_text("".join(rows), encoding="utf-8")
    res = analyze_readings(tmp_path / "readings.csv")
    assert res["samples"] == 110 and res["signals"]["rpm"]["valid_fraction"] == pytest.approx(100 / 110, abs=1e-3)
    assert any("speed was invalid in 10" in f["summary"] for f in res["findings"])


def test_a_recording_that_mixes_time_bases_is_flagged_and_never_spans_both(tmp_path):
    rows = [FIXTURE_HEADER] + [f"{1 + i:.3f},1800.0,1,1.3,1,23.6,1,30.0,1,22.0,1,,0,40.00,1,,0,,\n" for i in range(50)]
    rows += [f"{1795871947.83 + i:.3f},0.0,1,0.0,1,24.0,1,0.0,1,22.0,1,,0,0.00,1,,0,,\n" for i in range(3)]
    (tmp_path / "readings.csv").write_text("".join(rows), encoding="utf-8")
    res = analyze_readings(tmp_path / "readings.csv")
    assert res["samples"] == 50 and res["duration_s"] == 49.0
    assert "mixes two time bases" in res["findings"][0]["summary"] and "seconds since start" in res["findings"][0]["summary"]


def test_the_test_suite_records_sessions_outside_the_real_sessions_folder():
    from torqva.telemetry.recording import recorder
    assert Path(recorder.base_dir).resolve() != (ROOT / "backend" / "sessions").resolve()


def test_session_ids_that_could_leave_the_sessions_directory_are_refused(tmp_path):
    """A drive-relative id such as "D:x" replaces the base directory when joined on Windows, so the old separator-and-dots check let it through."""
    (tmp_path / "20260101_000000_physical").mkdir()
    diag = DiagnosticsService(FakeService(Clock()), IncidentRegistry(None), sessions_dir=tmp_path)
    for bad in ("D:x", "C:..", "x:y", "..", "../x", "a/b", "a\b", "", "a b", "x" + chr(0)):
        with pytest.raises(IncidentError):
            diag.analyze_session("PHYSICAL", bad, "tester")
        with pytest.raises(ValueError):
            diag.anomaly._resolve_session_dir("PHYSICAL", bad)
        with pytest.raises(ValueError):
            diag.prediction.analyze_session("PHYSICAL", bad)


def test_real_recorded_sessions_are_listed_and_analysed_when_present():
    base = ROOT / "backend" / "sessions"
    if not base.exists() or not any(base.glob("*/readings.csv")):
        pytest.skip("no recorded sessions on this machine")
    diag = DiagnosticsService(FakeService(Clock()), IncidentRegistry(None), sessions_dir=base)
    ss = diag.sessions("PHYSICAL")
    assert ss and all(s["mode"] == "PHYSICAL" for s in ss)
    rec = diag.analyze_session("PHYSICAL", ss[-1]["id"], "tester")
    # Rewritten: this asserted source == "MEASURED". Real recordings made before provenance was stored carry no device identity, so they are
    # labelled UNVERIFIED_RECORDING (never MEASURED) until a recording with a provenance block exists.
    assert rec["kind"] == "historical" and rec["source"] in ("UNVERIFIED_RECORDING", "MEASURED") and rec["samples"] > 0 and rec["classification"]["class"] in ("PHYSICAL_UNVERIFIED", "VERIFIED_PHYSICAL")
    with pytest.raises(IncidentError):
        diag.analyze_session("SIMULATION", ss[-1]["id"], "tester")
    with pytest.raises(IncidentError):
        diag.analyze_session("PHYSICAL", "../secrets", "tester")


# ------------------------------------------------------------------------------------------------ Copilot
def test_grounding_rejects_invented_numbers_and_accepts_copied_ones():
    ctx = json.dumps({"rpm": 1234.5, "current": 0.42})
    assert grounding("Speed is 1234.5 rpm and current 0.42 A.", ctx)["ok"]
    bad = grounding("Speed is 1234.5 rpm; health is 87%.", ctx)
    assert not bad["ok"] and bad["unsupported"] == ["87"]
    assert grounding("1. Check wiring\n2. Re-run", ctx)["ok"]


def test_normality_claims_are_rejected_unless_the_condition_is_normal():
    from torqva.intelligence.copilot import claims
    assert claims("The motor is operating within normal ranges.", "ABNORMAL_BEHAVIOR_DETECTED") == ["within normal ranges"]
    assert claims("Abnormal behaviour detected; no abnormality elsewhere.", "ABNORMAL_BEHAVIOR_DETECTED") == []
    assert claims("Behaviour looks normal.", "NORMAL_OBSERVED") == []
    assert claims("**Limitations**\nNone, this is simulated data.", "NORMAL_OBSERVED", "SIMULATION") == ["simulation described as having no limitations"]


def test_copilot_falls_back_when_the_model_calls_an_abnormal_motor_healthy(rig):
    clock, svc, diag = rig
    svc.bridge.fill(6, rpm=0.0, duty=50.0, volt=0.34, cur=0.0, housing=24.5)
    diag.observe("PHYSICAL")
    evs = list(Copilot(diag, ROOT, client=FakeOllama("**Answer** The motor is healthy.")).chat(mode="PHYSICAL", page="workflow", question="?", include=["measurements"]))
    assert evs[-1]["fallback"] and "healthy" in evs[-1]["reason"]


def test_redaction_removes_credentials_recursively():
    out = redact({"ssid": "lab", "password": "x", "nested": [{"token": "t", "value": 3}], "note": "Bearer abcdefghijkl"})
    assert out == {"ssid": "lab", "nested": [{"value": 3}], "note": "Bearer [redacted]"}


def test_document_retrieval_cites_file_and_heading():
    hits = DocIndex(ROOT).search("INA219 shunt high-side current", k=2)
    assert hits and all(h["path"].endswith(".md") and h["heading"] for h in hits)


class FakeOllama:
    """SYNTHETIC FIXTURE standing in for a local model."""

    def __init__(self, text):
        import threading
        self.text, self.model, self.closed = text, "fixture-model", False
        self.busy = threading.Semaphore(1)

    def status(self):
        return {"available": True, "model": self.model}

    def stream(self, messages, **k):
        try:
            for w in self.text.split(" "):
                yield w + " "
        finally:
            self.closed = True


def test_copilot_falls_back_to_evidence_when_the_model_invents_a_number(rig):
    clock, svc, diag = rig
    svc.bridge.fill(5, rpm=900.0, duty=30.0, housing=25.0)
    cop = Copilot(diag, ROOT, client=FakeOllama("**Answer** The motor health is 93 percent."))
    evs = list(cop.chat(mode="PHYSICAL", page="workflow", question="How healthy is it?", include=["measurements", "readiness"]))
    assert evs[0]["type"] == "meta" and evs[-1]["type"] == "final"
    assert evs[-1]["fallback"] and evs[-1]["validation"]["unsupported"] == ["93"] and "**Answer**" in evs[-1]["text"]


def test_copilot_streams_a_grounded_answer_and_closing_cancels_the_model(rig):
    clock, svc, diag = rig
    svc.bridge.fill(5, rpm=900.0, duty=30.0, housing=25.0)
    fake = FakeOllama("**Answer** Measured speed is 900 rpm while duty 30 % is commanded.")
    cop = Copilot(diag, ROOT, client=fake)
    evs = list(cop.chat(mode="PHYSICAL", page="workflow", question="Explain the measured speed", include=["measurements"]))
    assert evs[-1]["fallback"] is False and any(e["type"] == "token" for e in evs)
    fake2 = FakeOllama("one two three four five six")
    gen = Copilot(diag, ROOT, client=fake2).chat(mode="PHYSICAL", page="workflow", question="x", include=[])
    next(gen); next(gen)
    gen.close()
    assert fake2.closed and fake2.busy.acquire(blocking=False)


def test_copilot_context_refuses_an_incident_of_the_other_mode(rig):
    clock, svc, diag = rig
    s = diag.registry.signal("SIMULATION", "X", title="t", summary="s", severity="warn", evidence={"summary": "a"})
    cop = Copilot(diag, ROOT, client=FakeOllama("x"))
    with pytest.raises(IncidentError):
        list(cop.chat(mode="PHYSICAL", page="workflow", question="?", include=["incident"], incident=s["id"]))


def test_deterministic_answer_copies_values_from_the_context():
    ctx = {"situation": {"what": "No live telemetry", "why": "device disconnected", "next": "Connect it"}, "measurements": {"rpm": {"label": "Shaft speed", "value": 812.0, "unit": "rpm", "source": "MEASURED"}}}
    txt = deterministic_answer(ctx, "?")
    assert "812" in txt and grounding(txt, json.dumps(ctx))["ok"]


# ------------------------------------------------------------------------------------------------ API (real service, simulation stack)
TOKEN = "diag-test-token"


@pytest.fixture(scope="module")
def api():
    service = SimulationService()
    app = FastAPI()
    app.include_router(create_router(service, TokenAuth([{"sha256": hashlib.sha256(TOKEN.encode()).hexdigest(), "user": "tester", "role": "operator"}])))
    install_error_handlers(app)
    c = TestClient(app)
    c.headers.update({"Authorization": f"Bearer {TOKEN}"})
    yield service, c
    if service.bridge.autoconnect is not None:
        service.bridge.autoconnect.stop()


def test_api_overview_both_modes_and_bad_mode(api):
    service, c = api
    for m in ("PHYSICAL", "SIMULATION"):
        ov = c.get(f"/api/torqva/diagnostics/overview?mode={m}").json()
        assert ov["mode"] == m and {"condition", "readiness", "lifecycle", "findings", "next_steps", "situation"} <= set(ov)
        assert [s["key"] for s in ov["lifecycle"]] == ["collect", "detect", "predict", "investigate", "recommend", "intervene", "verify", "learn"]
    assert c.get("/api/torqva/diagnostics/overview?mode=BOTH").status_code == 400


def test_api_passive_routes_never_write_to_the_device(api, monkeypatch):
    service, c = api
    calls = []
    monkeypatch.setattr(service.bridge, "_send_line", lambda *a, **k: calls.append(a) or False)
    for m in ("PHYSICAL", "SIMULATION"):
        assert c.get(f"/api/torqva/diagnostics/overview?mode={m}").status_code == 200
        assert c.post(f"/api/torqva/diagnostics/analyze?mode={m}").status_code == 200
        assert c.get(f"/api/torqva/diagnostics/sessions?mode={m}").status_code == 200
        assert c.get(f"/api/torqva/diagnostics/timeline?mode={m}").status_code == 200
    assert calls == []


def test_api_simulation_incident_is_linked_and_isolated_from_physical(api):
    service, c = api
    service.start("overload", 0.8, None, 7, 1300.0, 20, False)
    service.step(150)
    service.diagnostics.observe("SIMULATION")
    sims = c.get("/api/torqva/diagnostics/incidents?mode=SIMULATION").json()
    assert sims and sims[0]["id"].startswith("SIM-INC-") and sims[0]["links"]["simulation_incident"].endswith("INC-001")
    assert all(i["mode"] == "PHYSICAL" for i in c.get("/api/torqva/diagnostics/incidents?mode=PHYSICAL").json())
    assert c.get(f"/api/torqva/diagnostics/incidents/{sims[0]['id']}?mode=PHYSICAL").status_code == 404
    detail = c.get(f"/api/torqva/diagnostics/incidents/{sims[0]['id']}?mode=SIMULATION").json()
    assert detail["evidence"][0]["source"] == "SIMULATED"
    ov = c.get("/api/torqva/diagnostics/overview?mode=SIMULATION").json()
    assert ov["active_incidents"] >= 1 and ov["condition"]["state"] in ("ABNORMAL_BEHAVIOR_DETECTED", "INVESTIGATION_ONGOING")


def test_api_copilot_without_a_model_streams_the_evidence_answer(api):
    service, c = api
    r = c.post("/api/torqva/copilot/chat", json={"mode": "SIMULATION", "question": "What is happening?"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/x-ndjson")
    evs = [json.loads(x) for x in r.text.splitlines() if x.strip()]
    assert evs[0]["type"] == "meta" and evs[0]["model"] is None and evs[-1]["type"] == "final" and evs[-1]["fallback"]
    assert c.get("/api/torqva/copilot/status").json()["available"] is False
    assert c.post("/api/torqva/copilot/feedback", json={"mode": "SIMULATION", "rating": "up"}).json() == {"recorded": True}


# ------------------------------------------------------------------------------------------------ authoritative device status (device_status.py)
def test_device_status_is_never_a_hard_coded_ok():
    from torqva.telemetry.device_status import device_status
    assert device_status(None, None, 100.0, True)["state"] == "UNKNOWN"
    assert device_status({"state": "OK", "mode": "HW"}, 99.0, 100.0, False)["state"] == "UNKNOWN"          # no link
    old = device_status({"state": "EMERGENCY_STOP", "reason": "TEMP_STOP", "mode": "SIM"}, 80.0, 100.0, True)
    assert old["state"] == "STALE" and old["reported_state"] == "EMERGENCY_STOP" and "20 s old" in old["note"]
    trip = device_status({"state": "EMERGENCY_STOP", "reason": "OVER_CURRENT_INSTANT", "fm": 1, "mode": "SIM"}, 99.5, 100.0, True)
    assert (trip["state"], trip["reason"], trip["fault_mask"], trip["trip_evaluation"]) == ("EMERGENCY_STOP", "OVER_CURRENT_INSTANT", 1, "EVALUATED")
    assert "estop_input" not in trip and "blocked_reason" not in trip
    hw = device_status({"state": "OK", "mode": "HW"}, 99.5, 100.0, True)
    # The firmware evaluates trips in direct mode too (device_telemetry.cpp reports safety_.state()), so a hardware-mode OK is the device's own report, not "not evaluated".
    assert hw["state"] == "OK" and hw["trip_evaluation"] == "REPORTED_BY_DEVICE" and "does not mean no fault" not in hw["note"]
    hw_trip = device_status({"state": "EMERGENCY_STOP", "reason": "RPM_LOSS", "fm": 64, "mode": "HW"}, 99.5, 100.0, True)
    assert (hw_trip["state"], hw_trip["reason"], hw_trip["trip_evaluation"]) == ("EMERGENCY_STOP", "RPM_LOSS", "REPORTED_BY_DEVICE")


def test_snapshot_without_a_device_reports_unknown_safety_state():
    from torqva.device.serial_bridge import DeviceBridge
    snap = DeviceBridge().snapshot()
    assert snap["safety_state"] == "UNKNOWN" and snap["device_status"]["trip_evaluation"] == "UNKNOWN" and snap["direct_mode"] is None


# ------------------------------------------------------------------------------------------------ healthy references (SYNTHETIC FIXTURE windows)
def _rows(n=400, hz=10, rpm=1500.0, duty=40.0, jitter=5.0, t0=1_800_000_000.0, **over):
    out = []
    for i in range(n):
        base = rpm(i) if callable(rpm) else rpm
        r = {"t": t0 + i / hz, "rpm": None if base is None else base + (jitter if i % 2 else -jitter), "current": 0.8, "voltage": 23.9, "housing": 31.0, "duty": duty}
        r.update({k: (v(i) if callable(v) else v) for k, v in over.items()})
        out.append(r)
    return out


def _reg():
    from torqva.intelligence.references import ReferenceRegistry
    return ReferenceRegistry(None, wall=Clock())


def test_reference_lifecycle_requires_eligibility_held_out_evidence_and_a_named_operator():
    from torqva.intelligence.references import ReferenceError
    reg = _reg()
    assert reg.readiness()["state"] == "NO_REFERENCE"
    reg.start_collecting("olga")
    assert reg.readiness()["state"] == "COLLECTING"
    c = reg.capture(_rows(), by="olga", physical=True, device_id="RIG-1", incident_active=False, trip_reported="OK")
    assert c["state"] == "CANDIDATE_PREPARED" and reg.readiness()["state"] == "CANDIDATE_PREPARED"
    v = reg.evaluate(c["id"], "olga")
    assert v["state"] == "VALIDATED" and v["validation"]["passed"] and v["version"] == 1 and reg.readiness()["state"] == "VALIDATED"
    with pytest.raises(ReferenceError):
        reg.activate(1, "")
    assert reg.activate(1, "olga")["state"] == "ACTIVE" and reg.readiness()["state"] == "ACTIVE"
    assert reg.rollback("olga")["active_version"] is None and reg.readiness()["state"] == "VALIDATED"


@pytest.mark.parametrize("why,kw,rows", [
    ("motor stopped", {}, _rows(duty=0.0, rpm=0.0, jitter=0.0)),
    ("mostly missing or stale", {}, _rows(rpm=lambda i: None if i % 3 else 1500.0)),
    ("too short", {}, _rows(n=100)),
    ("not steady", {}, _rows(jitter=200.0)),
    ("firmware simulation or fixture", {"physical": False}, _rows()),
    ("incident observed", {"incident_active": True}, _rows()),
    ("device reported a trip", {"trip_reported": "EMERGENCY_STOP"}, _rows()),
    ("status unknown", {"trip_reported": "UNKNOWN"}, _rows()),
])
def test_ineligible_windows_never_become_references(why, kw, rows):
    reg = _reg()
    args = {"physical": True, "device_id": "RIG-1", "incident_active": False, "trip_reported": "OK", **kw}
    c = reg.capture(rows, by="olga", **args)
    assert c["state"] == "REJECTED" and c["rejected_because"], why
    assert reg.readiness()["state"] == "NO_REFERENCE"


def test_a_drifting_window_fails_held_out_validation():
    reg = _reg()
    c = reg.capture(_rows(housing=lambda i: 30.0 + i * 0.05), by="olga", physical=True, device_id="RIG-1", incident_active=False, trip_reported="OK")
    assert c["state"] == "CANDIDATE_PREPARED"
    v = reg.evaluate(c["id"], "olga")
    assert v["state"] == "REJECTED" and not v["validation"]["signals"]["housing"]["passed"]


def test_references_persist_without_their_raw_window_in_reads(tmp_path):
    from torqva.intelligence.references import ReferenceRegistry
    reg = ReferenceRegistry(tmp_path / "refs.json", wall=Clock())
    c = reg.capture(_rows(), by="olga", physical=True, device_id="RIG-1", incident_active=False, trip_reported="OK")
    again = ReferenceRegistry(tmp_path / "refs.json", wall=Clock())
    got = again.get(c["id"])
    assert got["state"] == "CANDIDATE_PREPARED" and "window" not in got and got["summary"]["rpm"]["n"] == 400


# ------------------------------------------------------------------------------------------------ recording provenance, classification and exclusion (SYNTHETIC FIXTURES)
def _make_session(base, name, mode, rows, provenance=None, extra_meta=None):
    d = base / name
    d.mkdir(parents=True)
    (d / "readings.csv").write_text(FIXTURE_HEADER + "".join(rows), encoding="utf-8")
    (d / "events.csv").write_text("time_s,timestamp_iso,event_type,level,details\n", encoding="utf-8")
    meta = {"session_id": name, "mode": mode, "started_at_unix": 1.8e9, "stopped_at_unix": 1.8e9 + 5, "sample_count": len(rows), "duration_s": 5.0, "config_snapshot": {}}
    if provenance is not None:
        meta["provenance"] = provenance
    meta.update(extra_meta or {})
    if provenance and provenance.get("identity") == "verified":
        if not meta.get("config_snapshot"):
            meta["config_snapshot"] = {"device_build": {"elf": "0123456789abcdef", "src": "0123456789ab"},
                                       "runtime_config": {"confirmed": True, "device_version": 12}, "supply_profile": "12V", "calibration_id": "fixture:cfg12"}
        meta.setdefault("checksums", {"readings_sha256": hashlib.sha256((d / "readings.csv").read_bytes()).hexdigest(),
                                      "events_sha256": hashlib.sha256((d / "events.csv").read_bytes()).hexdigest()})
    (d / "session.json").write_text(json.dumps(meta), encoding="utf-8")
    return d


def _row(t, rpm=1500.0):
    return f"{t:.3f},{rpm},1,0.8,1,23.9,1,19.1,1,31.0,1,,0,40.00,1,,0,,\n"


def test_recordings_are_classified_by_evidence_and_never_assumed_verified(tmp_path):
    from torqva.intelligence.recordings import classify_session
    unix = [_row(1.8e9 + i / 10) for i in range(50)]
    rel = [_row(float(i + 1)) for i in range(50)]
    prov = {"origin": "physical_device", "device_id": "RIG-1", "firmware": "3.2.6", "transport": "usb", "handshake": True, "identity": "verified"}
    cases = {
        "20261201_000000_physical": ("PHYSICAL", unix, prov, "VERIFIED_PHYSICAL"),
        "20261201_000001_physical": ("PHYSICAL", unix, None, "PHYSICAL_UNVERIFIED"),
        "20261201_000002_physical": ("PHYSICAL", unix, {"origin": "firmware_simulation", "device_id": "FITL-1", "handshake": True}, "PHYSICAL_UNVERIFIED"),
        "20261201_000003_physical": ("PHYSICAL", rel, None, "TEST_GENERATED_PHYSICAL"),
        "20261201_000004_physical": ("PHYSICAL", rel + unix, prov, "TEST_GENERATED_PHYSICAL"),
        "20261201_000005_simulation": ("SIMULATION", rel, None, "SIMULATION"),
        "20261201_000006_physical": ("PHYSICAL", [], prov, "UNKNOWN"),
        "20261201_000007_other": ("MAINTENANCE", unix, None, "UNKNOWN"),
    }
    for name, (mode, rows, p, want) in cases.items():
        got = classify_session(_make_session(tmp_path, name, mode, rows, p))
        assert got["class"] == want, (name, got["class"], got["reason"])
        assert got["evidence"] and got["files"]["readings.csv"]["sha256"]
    ver = classify_session(tmp_path / "20261201_000000_physical")
    assert ver["allowed"] == {"history": True, "physical_learning": True, "diagnostic_evaluation": True, "benchmarking": True}
    unv = classify_session(tmp_path / "20261201_000001_physical")
    assert unv["allowed"]["history"] and not unv["allowed"]["physical_learning"] and not unv["allowed"]["benchmarking"]
    assert not any(classify_session(tmp_path / "20261201_000003_physical")["allowed"].values())


def test_manifest_records_paths_hashes_reasons_and_detects_later_changes_without_touching_files(tmp_path):
    from torqva.intelligence.recordings import RecordingAudit
    d = _make_session(tmp_path / "s", "20261201_000003_physical", "PHYSICAL", [_row(float(i + 1)) for i in range(30)])
    before = {p.name: p.read_bytes() for p in d.iterdir()}
    audit = RecordingAudit(tmp_path / "manifest.json", [tmp_path / "s"], wall=Clock())
    m = audit.write()
    (e,) = m["sessions"]
    assert e["class"] == "TEST_GENERATED_PHYSICAL" and e["path"].endswith("20261201_000003_physical") and "seconds since start" in e["reason"] and e["excluded_from"]
    assert {p.name: p.read_bytes() for p in d.iterdir()} == before and audit.changed_since_manifest() == []
    (d / "readings.csv").write_text("tampered", encoding="utf-8")
    assert audit.changed_since_manifest() == ["20261201_000003_physical/readings.csv: changed or missing"]


def test_excluded_recordings_stay_out_of_history_unless_asked_and_unverified_ones_are_labelled(tmp_path):
    base = tmp_path / "s"
    _make_session(base, "20261201_000001_physical", "PHYSICAL", [_row(1.8e9 + i / 10) for i in range(50)])
    _make_session(base, "20261201_000003_physical", "PHYSICAL", [_row(float(i + 1)) for i in range(50)])
    diag = DiagnosticsService(FakeService(Clock()), IncidentRegistry(None), sessions_dir=base)
    assert [s["id"] for s in diag.sessions("PHYSICAL")] == ["20261201_000001_physical"]
    assert diag.last_sessions_excluded == 1
    assert {s["class"] for s in diag.sessions("PHYSICAL", include_excluded=True)} == {"PHYSICAL_UNVERIFIED", "TEST_GENERATED_PHYSICAL"}
    with pytest.raises(IncidentError) as e:
        diag.analyze_session("PHYSICAL", "20261201_000003_physical", "tester")
    assert e.value.status == 409
    ok = diag.analyze_session("PHYSICAL", "20261201_000001_physical", "tester")
    assert ok["source"] == "UNVERIFIED_RECORDING" and ok["classification"]["class"] == "PHYSICAL_UNVERIFIED"      # never labelled MEASURED
    forced = diag.analyze_session("PHYSICAL", "20261201_000003_physical", "tester", include_excluded=True)
    assert forced["classification"]["class"] == "TEST_GENERATED_PHYSICAL"


def test_a_new_recording_stores_who_produced_it_and_never_a_guess(tmp_path):
    from torqva.telemetry.recording import SessionRecorder
    rec = SessionRecorder(tmp_path / "s")
    sid = rec.start_session("PHYSICAL")
    rec.stop_session()
    assert json.loads((tmp_path / "s" / sid / "session.json").read_text())["provenance"] == {"origin": "unknown", "device_id": None, "firmware": None, "transport": None, "handshake": False}
    rec2 = SessionRecorder(tmp_path / "t")
    rec2.provenance_provider = lambda mode: {"origin": "physical_device", "device_id": "RIG-1", "firmware": "3.2.6", "transport": "usb", "handshake": True}
    sid2 = rec2.start_session("PHYSICAL")
    rec2.stop_session()
    assert json.loads((tmp_path / "t" / sid2 / "session.json").read_text())["provenance"]["device_id"] == "RIG-1"


def test_sessions_dir_setting_redirects_the_recorder_and_an_explicit_directory_wins(tmp_path, monkeypatch):
    from torqva.telemetry.recording import SessionRecorder
    monkeypatch.setenv("TORQVA_SESSIONS_DIR", str(tmp_path / "elsewhere"))
    assert SessionRecorder().base_dir == tmp_path / "elsewhere"
    assert SessionRecorder(tmp_path / "explicit").base_dir == tmp_path / "explicit"


def test_inflated_hall_sessions_are_reclassified_non_destructively(tmp_path):
    from torqva.intelligence.recordings import classify_session
    base = tmp_path / "s"
    d = _make_session(base, "20261201_170459_physical", "PHYSICAL", [_row(1.8e9 + i / 10) for i in range(40)])
    # Add valid device provenance so only Hall reclassification demotes it
    meta = json.loads((d / "session.json").read_text(encoding="utf-8"))
    meta["provenance"] = {"origin": "physical_device", "device_id": "RIG-1", "firmware": "3.2.6", "transport": "usb", "handshake": True}
    (d / "session.json").write_text(json.dumps(meta), encoding="utf-8")
    before = (d / "readings.csv").read_bytes()
    res = classify_session(d)
    assert res["class"] == "PHYSICAL_UNVERIFIED"
    assert res["hall_qualified"] is False
    assert res["qualification_flag"] == "UNQUALIFIED_INFLATED_HALL"
    assert res["allowed"] == {"history": True, "physical_learning": False, "diagnostic_evaluation": False, "benchmarking": False}
    assert (d / "readings.csv").read_bytes() == before

    # Generic ratio trigger catches any future session where Hall >= 1.75x ADXL345 fundamental
    d2 = base / "20261202_000001_physical"
    d2.mkdir(parents=True)
    (d2 / "session.json").write_text(json.dumps({"mode": "PHYSICAL", "provenance": meta["provenance"]}), encoding="utf-8")
    rows = ["time_s,rpm[rpm],duty[%],rpm_valid,vib_dom_freq[Hz],vib_rms[g]"]
    for i in range(25):
        rows.append(f"{1.8e9 + i / 10:.3f},4800.0,55.0,1,32.0,0.42")
    (d2 / "readings.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")
    res2 = classify_session(d2)
    assert res2["class"] == "PHYSICAL_UNVERIFIED" and res2["qualification_flag"] == "UNQUALIFIED_INFLATED_HALL"
    assert res2["time_base"]["hall_vib_ratio"] > 1.75


def test_overview_surfaces_sensor_health_and_optional_edge_digest(tmp_path):
    clock = Clock(1000.0)
    svc = FakeService(clock)
    svc.bridge.fill(12.0, rpm=2500.0, duty=60.0, volt=24.0, cur=1.4, housing=34.0)
    orig_snap = svc.bridge.snapshot

    def rich_snap():
        snap = orig_snap()
        snap["sensor_health"] = {
            "essential_ok": True,
            "warnings": [{"sensor": "inmp441", "label": "INMP441 mic", "severity": "warn", "message": "INMP441 acoustic frame stale"}],
            "sensors": {},
        }
        snap["audio"] = {"clipping": True}
        snap["vib"] = {"overruns": 2}
        return snap

    svc.bridge.snapshot = rich_snap
    diag = DiagnosticsService(svc, IncidentRegistry(tmp_path / "inc.json"), wall=clock)
    ov = diag.overview("PHYSICAL")
    assert svc.bridge.writes == 0
    assert ov["edge_digest"] is None
    assert ov["measurements"]["sensor_health"]["warnings"][0]["sensor"] == "inmp441"
    assert any("clipped" in lim.lower() for lim in ov["situation"]["limitations"])
    assert any("overrun" in lim.lower() for lim in ov["situation"]["limitations"])
    assert ov["operating_envelope"]["regular_rpm_max"] == 2400.0
    assert ov["operating_envelope"]["nominal_rpm_max"] == 3000.0
    assert ov["operating_classification"]["zone"] == "HIGH"

    class _FakeEdgeAI:
        def __init__(self, fail=False):
            self.fail = fail
            self.svc = svc

        def overview(self, mode):
            if self.fail:
                raise RuntimeError("edge unavailable")
            return {
                "available": True,
                "execution_source": "esp32s3",
                "label": "normal",
                "reading": {"edge_state_code": 1, "edge_anomaly_score": 0.4, "edge_severity": 0, "edge_input_quality": "OK", "edge_model_version": "m1", "edge_rpm": 2500.0},
            }

        def acoustic_summary(self, mode):
            return {"mode": mode, "levels": {"L1": {"label": "Presence"}}}

    svc.edge_ai = _FakeEdgeAI(fail=False)
    ov_edge = diag.overview("PHYSICAL")
    assert ov_edge["edge_digest"]["evidence"]["available"] is True
    assert ov_edge["edge_digest"]["acoustic"]["levels"]["L1"]["label"] == "Presence"

    svc.edge_ai = _FakeEdgeAI(fail=True)
    assert diag.overview("PHYSICAL")["edge_digest"] is None
