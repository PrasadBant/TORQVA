"""Comprehensive backend verification for Page 2 — Adaptive Anomaly Detection Engine, API & Copilot integration.

Note: all physical device snapshots here use an explicit SYNTHETIC FIXTURE (`FakeBridge`) that raises immediately on any
device-write attempt; real hardware is never contacted or operated.
"""
import collections
import json
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from torqva.access.auth import TokenAuth
from torqva.api.routes import create_router, install_error_handlers
from torqva.intelligence.copilot import Copilot, deterministic_answer
from torqva.intelligence.diagnostics import DiagnosticsService
from torqva.intelligence.incidents import IncidentRegistry
from torqva.intelligence.references import ReferenceRegistry
from torqva.service import SimulationService

ROOT = Path(__file__).resolve().parents[2]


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
        self.status = {"state": "OK", "reason": "", "drive": "IDLE", "dev": "FIXTURE-ANOM", "fw": "fixture-2"}


class FakeBridge:
    def __init__(self, clock):
        self.clock = clock
        self.model = FakeModel()
        self.values = {}
        self.fresh = True
        self.handshake = True
        self.stop_reason = None
        self.writes = 0

    def snapshot(self):
        return {
            "connection": "CONNECTED" if self.handshake else "DISCONNECTED",
            "handshake": self.handshake,
            "origin": "physical_device" if self.handshake else "none",
            "device_id": "FIXTURE-ANOM",
            "telemetry_fresh": self.fresh,
            "telemetry_age_s": 0.1,
            "last_rx_unix": self.clock(),
            "values": dict(self.values),
            "stop_reason": self.stop_reason,
            "state_label": "PHYSICAL DEVICE CONNECTED" if self.handshake else "DISCONNECTED",
            "counters": {},
        }

    def _forbid(self, *a, **k):
        self.writes += 1
        raise AssertionError("Page 2 Anomaly Detection must never write to the device")

    send_command = request_wifi_scan = request_ota = _forbid

    def push(self, *, rpm=1200.0, duty=40.0, volt=24.0, cur=1.2, housing=28.0, vib=0.05):
        t = self.clock()
        self.model.history.append({
            "t": t,
            "rpm": rpm,
            "current": cur,
            "voltage": volt,
            "power": None if (volt is None or cur is None) else volt * cur,
            "duty": duty,
            "setpoint": rpm if rpm is not None else 0.0,
            "housing": housing,
        })
        if vib is not None:
            self.model.accel_history.append((t, vib))
        self.values = {
            "rpm": reading(rpm, rpm is not None, t),
            "current": reading(cur, cur is not None, t),
            "voltage": reading(volt, volt is not None, t),
            "housing": reading(housing, housing is not None, t),
            "acceleration": reading(vib, vib is not None, t),
            "vibration": reading(vib, vib is not None, t),
            "duty": {"value": duty, "valid": True, "stale": False, "origin": "device_command_state", "received_unix": t},
            "setpoint": {"value": rpm or 0.0, "valid": True, "stale": False, "origin": "device_command_state", "received_unix": t},
        }


class FakeService:
    def __init__(self, clock):
        self.bridge = FakeBridge(clock)
        self.orch = None
        self.running = False
        self.references = ReferenceRegistry(None, wall=clock)

    def telemetry(self, n):
        return []


@pytest.fixture
def engine():
    clock = Clock()
    svc = FakeService(clock)
    diag = DiagnosticsService(svc, IncidentRegistry(None, wall=clock), wall=clock)
    return clock, svc, diag


def _activate_physical_reference(svc, clock, rpm=1200.0, cur=1.2, volt=24.0, housing=28.0):
    summary = {
        "rpm": {"mean": rpm, "std": 15.0, "min": rpm - 30, "max": rpm + 30, "n": 250},
        "current": {"mean": cur, "std": 0.06, "min": cur - 0.1, "max": cur + 0.1, "n": 250},
        "voltage": {"mean": volt, "std": 0.15, "min": volt - 0.3, "max": volt + 0.3, "n": 250},
        "housing": {"mean": housing, "std": 0.4, "min": housing - 1.0, "max": housing + 1.0, "n": 250},
        "power": {"mean": volt * cur, "std": 1.5, "min": volt * cur - 3.0, "max": volt * cur + 3.0, "n": 250},
    }
    svc.references.candidates["REF-0001"] = {
        "id": "REF-0001",
        "version": 1,
        "state": "ACTIVE",
        "device_id": "FIXTURE-ANOM",
        "operating_point": {"rpm_mean": rpm, "duty_mean": 40.0, "voltage_mean": volt, "current_mean": cur},
        "summary": summary,
        "window": [],
    }
    svc.references.active_version = 1


# ------------------------------------------------------------------------------------------------ Layer A–D & core invariants

def test_idle_and_zero_speed_when_stopped_is_never_a_fault(engine):
    clock, svc, diag = engine
    for _ in range(10):
        clock.t += 1.0
        svc.push = None
        svc.bridge.push(rpm=0.0, duty=0.0, volt=24.0, cur=0.1, housing=24.0)
        res = diag.anomaly.evaluate("PHYSICAL")
    assert res["operating_context"]["operating_state"] == "IDLE_STOPPED"
    assert res["anomalies"] == []
    assert svc.bridge.writes == 0


def test_startup_transient_grace_suppresses_false_statistical_alerts(engine):
    clock, svc, diag = engine
    _activate_physical_reference(svc, clock)
    # Ramp-up during first 3 seconds should stay inside startup grace
    for i, r in enumerate((100.0, 450.0, 900.0)):
        clock.t += 1.0
        svc.bridge.push(rpm=r, duty=40.0, volt=23.9, cur=2.1, housing=28.0)
        res = diag.anomaly.evaluate("PHYSICAL")
    assert res["operating_context"]["in_startup_grace"] is True
    assert not any(a["layer"].startswith("Layer B") for a in res["anomalies"])


def test_layer_a_detects_overcurrent_flatline_and_implausible_sensor(engine):
    clock, svc, diag = engine
    # Steady spin with completely identical current across 16 samples -> flatline
    for i in range(16):
        clock.t += 1.0
        svc.bridge.push(rpm=1200.0, duty=40.0, volt=24.0, cur=1.25, housing=28.0, vib=1.0)
        res = diag.anomaly.evaluate("PHYSICAL")
    assert any(a["signature"] == "ANOMALY_FLATLINE_CURRENT" for a in res["anomalies"])

    # Push implausible housing temp & high overcurrent
    clock.t += 1.0
    svc.bridge.push(rpm=1150.0, duty=40.0, volt=24.0, cur=9.5, housing=260.0)
    res = diag.anomaly.evaluate("PHYSICAL")
    sigs = {a["signature"] for a in res["anomalies"]}
    assert "ANOMALY_OVERCURRENT" in sigs
    assert "ANOMALY_IMPLAUSIBLE_HOUSING" in sigs


def test_calibrated_reference_unlocks_multivariate_and_catches_unfamiliar_condition(engine):
    clock, svc, diag = engine
    _activate_physical_reference(svc, clock, rpm=1200.0, cur=1.2, volt=24.0, housing=28.0)
    # 1. Comparable healthy speed -> multivariate active and below threshold
    for _ in range(8):
        clock.t += 1.0
        svc.bridge.push(rpm=1205.0, duty=40.0, volt=24.0, cur=1.21, housing=28.1, vib=1.0)
        res = diag.anomaly.evaluate("PHYSICAL")
    assert res["multivariate"]["available"] is True
    assert res["multivariate"]["anomalous"] is False
    assert res["overall"]["state"] == "NOMINAL"

    # 2. Inject subtle multisensor fault: current rises & rpm drops
    for _ in range(4):
        clock.t += 1.0
        svc.bridge.push(rpm=1080.0, duty=40.0, volt=23.7, cur=1.95, housing=30.0)
        res = diag.anomaly.evaluate("PHYSICAL")
    sigs = {a["signature"] for a in res["anomalies"]}
    assert "ANOMALY_MULTIVARIATE_SHIFT" in sigs or "ANOMALY_ELECTRO_MECH_COUPLE" in sigs
    assert res["contributions"][0]["signal"] in ("current", "power", "rpm")

    # 3. Switch to 2400 rpm (outside reference operating band) -> unfamiliar condition, no score fabricated
    clock.t += 1.0
    svc.bridge.push(rpm=2400.0, duty=80.0, volt=24.0, cur=2.5, housing=31.0)
    res_unfam = diag.anomaly.evaluate("PHYSICAL")
    assert res_unfam["reference"]["state"] == "UNFAMILIAR_OPERATING_CONDITION"
    assert res_unfam["multivariate"]["available"] is False and res_unfam["multivariate"]["score"] is None


def test_sensor_fallback_never_crashes_or_fabricates_vibration_rms(engine):
    clock, svc, diag = engine
    _activate_physical_reference(svc, clock)
    clock.t += 1.0
    svc.bridge.push(rpm=1200.0, duty=40.0, volt=24.0, cur=1.2, housing=None, vib=None)
    res = diag.anomaly.evaluate("PHYSICAL")
    assert "acceleration" in [u["signal"] for u in res["sensor_quality"]["unavailable"]]
    assert "housing" in [u["signal"] for u in res["sensor_quality"]["unavailable"]]
    # accel_variability must never claim to be vib_rms
    assert res["signals"].get("vib_rms", {}).get("value") is None and res["signals"].get("vib_rms", {}).get("source") == "UNAVAILABLE"   # no vibration window: unavailable, never filled from accel_variability
    assert any("vibration RMS" in l for l in res["sensor_quality"]["limitations"])


def test_gradual_drift_detected_and_marked_as_trend_only(engine):
    clock, svc, diag = engine
    for i in range(40):
        clock.t += 1.0
        # Gradual housing heating (+0.05 C/s = +3 C/min) & slight current increase while duty held at 45%
        svc.bridge.push(rpm=1300.0 + (i % 3), duty=45.0, volt=24.0 + (i % 2) * 0.02, cur=1.2 + i * 0.012, housing=25.0 + i * 0.05)
        res = diag.anomaly.evaluate("PHYSICAL")
    drifts = [a for a in res["anomalies"] if a.get("gradual_indicator")]
    assert drifts
    assert all("trend" in d["summary"].lower() for d in drifts)


def test_persistence_clearing_recurrence_and_acknowledgement(engine):
    clock, svc, diag = engine
    _activate_physical_reference(svc, clock)
    # Trigger persistent anomaly over 4 samples
    for _ in range(4):
        clock.t += 1.0
        svc.bridge.push(rpm=1200.0, duty=40.0, volt=24.0, cur=6.0, housing=28.0)
        res = diag.anomaly.evaluate("PHYSICAL")
    over = next(a for a in res["anomalies"] if a["signature"] == "ANOMALY_OVERCURRENT")
    assert over["lifecycle"] == "persistent"
    assert over["incident_id"] is not None

    # Acknowledge it
    ack = diag.anomaly.acknowledge("PHYSICAL", over["id"], "operator1", "inspecting load")
    assert ack["ok"] is True

    # Clear for 3 healthy samples
    for _ in range(4):
        clock.t += 1.0
        svc.bridge.push(rpm=1200.0, duty=40.0, volt=24.0, cur=1.2, housing=28.0)
        res_clean = diag.anomaly.evaluate("PHYSICAL")
    assert not any(a["signature"] == "ANOMALY_OVERCURRENT" for a in res_clean["anomalies"])

    # Recur -> recurring lifecycle & episodes == 2
    clock.t += 1.0
    svc.bridge.push(rpm=1200.0, duty=40.0, volt=24.0, cur=6.2, housing=28.0)
    res_rec = diag.anomaly.evaluate("PHYSICAL")
    over2 = next(a for a in res_rec["anomalies"] if a["signature"] == "ANOMALY_OVERCURRENT")
    assert over2["recurring"] is True and over2["episodes"] == 2 and over2["lifecycle"] == "recurring"


def test_historical_session_analysis_and_mixed_clock_guard(tmp_path):
    clock = Clock()
    svc = FakeService(clock)
    sid = "20261128_000100_physical"
    sdir = tmp_path / sid
    sdir.mkdir()
    hdr = "time_s,rpm[rpm],rpm_valid,current[A],current_valid,voltage[V],voltage_valid,power[W],power_valid,housing_temp[C],housing_temp_valid,duty[%],duty_valid\n"
    rows = [hdr] + [f"{1_800_000_000 + i},{1200 if i < 20 else 950},1,{1.2 if i < 20 else 6.0},1,24.0,1,30.0,1,28.0,1,40.0,1\n" for i in range(30)]
    (sdir / "readings.csv").write_text("".join(rows), encoding="utf-8")
    (sdir / "events.csv").write_text("time_s,timestamp_iso,event_type,level,details\n", encoding="utf-8")
    import hashlib
    # A finalized recording with the full qualification context: identity via an authenticated key session, firmware fingerprints, confirmed config.
    (sdir / "session.json").write_text(json.dumps({
        "session_id": sid, "mode": "PHYSICAL", "stopped_at_unix": 1_800_000_030,
        "provenance": {"origin": "physical_device", "device_id": "RIG-1", "handshake": True, "identity": "unverified",
                       "session": {"authenticated": True, "key_provisioned": True, "sid": "s1", "device_id": "RIG-1"}},
        "config_snapshot": {"device_build": {"elf": "80535b8345171848", "src": "a5ac8101bf53"}, "runtime_config": {"confirmed": True, "device_version": 12},
                            "supply_profile": "20V", "calibration_id": "a5ac8101bf53:cfg12"},
        "checksums": {"readings_sha256": hashlib.sha256((sdir / "readings.csv").read_bytes()).hexdigest(),
                      "events_sha256": hashlib.sha256((sdir / "events.csv").read_bytes()).hexdigest()}}))

    diag = DiagnosticsService(svc, IncidentRegistry(None, wall=clock), wall=clock, sessions_dir=tmp_path)
    out = diag.anomaly.analyze_session("PHYSICAL", sid)
    assert out["classification"]["class"] == "VERIFIED_PHYSICAL"
    assert out["samples"] == 30
    assert any(a["signature"] == "ANOMALY_OVERCURRENT" for a in out["anomalies"])
    with pytest.raises(ValueError):
        diag.anomaly.analyze_session("SIMULATION", sid)


def test_latency_and_caching_performance(engine):
    clock, svc, diag = engine
    _activate_physical_reference(svc, clock)
    for i in range(30):
        clock.t += 1.0
        svc.bridge.push(rpm=1200.0 + (i % 5), duty=40.0, volt=24.0, cur=1.2 + (i % 3) * 0.01, housing=28.0)
        diag.anomaly.evaluate("PHYSICAL")
    t0 = time.perf_counter()
    diag.anomaly.state("PHYSICAL")  # cached read
    cached_ms = (time.perf_counter() - t0) * 1000.0
    clock.t += 1.0
    svc.bridge.push(rpm=1202.0, duty=40.0, volt=24.0, cur=1.22, housing=28.0)
    t1 = time.perf_counter()
    diag.anomaly.evaluate("PHYSICAL")
    uncached_ms = (time.perf_counter() - t1) * 1000.0
    assert cached_ms < 25.0
    assert uncached_ms < 100.0


# ------------------------------------------------------------------------------------------------ API & Copilot integration
def test_anomaly_api_routes_and_simulation_mode():
    import hashlib
    service = SimulationService()
    app = FastAPI()
    install_error_handlers(app)
    auth = TokenAuth([{"sha256": hashlib.sha256(b"anom-tok").hexdigest(), "user": "tester", "role": "operator"}])
    app.include_router(create_router(service, auth))
    hdr = {"Authorization": "Bearer anom-tok"}
    with TestClient(app) as client:
        # Offline simulation state
        r = client.get("/api/torqva/anomaly/state?mode=SIMULATION", headers=hdr)
        assert r.status_code == 200 and r.json()["online"] is False

        # Start simulation with fault after ramp settles and step forward
        assert client.post("/api/torqva/simulation/start", headers=hdr, json={"fault": "imbalance", "severity": 0.7, "inject_after_s": 15, "seed": 42}).status_code == 200
        assert client.post("/api/torqva/simulation/step", headers=hdr, json={"seconds": 25}).status_code == 200

        an = client.post("/api/torqva/anomaly/analyze?mode=SIMULATION", headers=hdr)
        assert an.status_code == 200
        body = an.json()
        assert body["online"] is True
        assert body["multivariate"]["available"] is True
        assert len(body["contributions"]) >= 5
        assert len(body["correlation"]["matrix"]) >= 4
        assert len(body["series"]) >= 20

        # Physical mode stays strictly isolated from simulated fault
        ph = client.get("/api/torqva/anomaly/state?mode=PHYSICAL", headers=hdr)
        assert ph.status_code == 200 and ph.json()["online"] is False


def test_copilot_context_includes_page2_anomaly_and_respects_grounding(engine):
    clock, svc, diag = engine
    _activate_physical_reference(svc, clock)
    clock.t += 1.0
    svc.bridge.push(rpm=1180.0, duty=40.0, volt=24.0, cur=6.4, housing=30.0)
    diag.anomaly.evaluate("PHYSICAL")
    cop = Copilot(diag, ROOT)
    evs = list(cop.chat(mode="PHYSICAL", page="diagnostics", question="Why is current high?", include=["measurements", "findings"], use_model=False))
    final = evs[-1]
    assert final["type"] == "final" and "6.4" in final["text"]
    assert final["validation"]["ok"] is True


def test_stopping_or_disconnecting_never_closes_or_clears_incident_as_recovered(engine):
    clock, svc, diag = engine
    _activate_physical_reference(svc, clock)
    for _ in range(4):
        clock.t += 1.0
        svc.bridge.push(rpm=1200.0, duty=40.0, volt=24.0, cur=6.0, housing=28.0)
        diag.observe("PHYSICAL")
    open_incs = diag.registry.list("PHYSICAL", open_only=True)
    assert len(open_incs) == 1
    iid = open_incs[0]["id"]

    # 1. Operator stops the motor (duty=0, rpm=0) -> lifecycle becomes inconclusive, NOT returned_to_expected_behavior, incident stays open!
    for _ in range(5):
        clock.t += 1.0
        svc.bridge.push(rpm=0.0, duty=0.0, volt=24.0, cur=0.1, housing=28.0)
        res_stop = diag.anomaly.evaluate("PHYSICAL")
    sig_info = diag.anomaly._modes["PHYSICAL"].sig_state["ANOMALY_OVERCURRENT"]
    assert sig_info["lifecycle"] == "inconclusive"
    assert diag.registry.get("PHYSICAL", iid)["open"] is True
    assert res_stop["anomalies"] == []

    # 2. Disconnecting hardware also leaves incident open and transitions to monitoring_interrupted
    svc.bridge.handshake = False
    res_off = diag.anomaly.evaluate("PHYSICAL")
    assert res_off["online"] is False
    assert diag.registry.get("PHYSICAL", iid)["open"] is True
    assert diag.anomaly._modes["PHYSICAL"].sig_state["ANOMALY_OVERCURRENT"]["lifecycle"] == "monitoring_interrupted"


def test_automatic_sensor_recovery_and_rate_of_change_same_clock(engine):
    clock, svc, diag = engine
    _activate_physical_reference(svc, clock)
    clock.t += 1.0
    svc.bridge.push(rpm=1200.0, duty=40.0, volt=24.0, cur=1.2, housing=None)
    r1 = diag.anomaly.evaluate("PHYSICAL")
    assert "housing" in [u["signal"] for u in r1["sensor_quality"]["unavailable"]]

    # Housing sensor comes back cleanly across >= 3 ticks
    for i in range(4):
        clock.t += 1.0
        svc.bridge.push(rpm=1200.0, duty=40.0, volt=24.0, cur=1.2, housing=28.0 + i * 0.2)
        r2 = diag.anomaly.evaluate("PHYSICAL")
    assert not r2["sensor_quality"]["unavailable"]
    assert r2["signals"]["housing"]["source"] == "MEASURED"
    assert r2["signals"]["housing"]["rate_of_change"] == pytest.approx(0.2, abs=0.02)
    assert r2["signals"]["housing"]["dt_median_s"] == pytest.approx(1.0, abs=0.05)


def test_simulation_mahalanobis_precision_contribution_distinguished_from_z2_rank():
    from torqva.service import SimulationService
    svc = SimulationService()
    svc.start("imbalance", 0.8, None, 42, setpoint_rpm=1800, inject_after_s=15)
    svc.step(22)
    res = svc.diagnostics.anomaly.evaluate("SIMULATION", sync_incidents=False)
    contribs = res["contributions"]
    assert contribs
    first = contribs[0]
    assert "share_pct" in first and "mahalanobis_share_pct" in first
    # Exact signed precision shares sum close to 100% of z^T P z
    m_sum = sum(c["mahalanobis_share_pct"] for c in contribs if c.get("mahalanobis_share_pct") is not None)
    assert m_sum == pytest.approx(100.0, abs=1.5)


def test_copilot_receives_exact_selected_heatmap_and_correlation_cell(engine):
    from torqva.intelligence.copilot import build_context
    clock, svc, diag = engine
    _activate_physical_reference(svc, clock)
    clock.t += 1.0
    svc.bridge.push(rpm=1200.0, duty=40.0, volt=24.0, cur=1.2, housing=28.0)
    sel = {"kind": "heatmap_cell", "label": "Motor current @ t=12s", "signal": "Motor current", "window": "t=12s", "z_score": 4.1, "summary": "Motor current standardized deviation: 4.1σ"}
    ctx, chips = build_context(diag, "PHYSICAL", "diagnostics", ["measurements", "evidence"], selection=sel)
    assert ctx["selected_item"]["z_score"] == 4.1
    assert any(c["key"] == "evidence" and "Motor current" in c["label"] for c in chips)


def test_clean_healthy_speed_step_1800_to_2950_produces_no_false_statistical_alarms(engine):
    clock, svc, diag = engine
    # 12 ticks steady at 1800 rpm (mid_speed)
    for idx in range(12):
        clock.t += 1.0
        j = 0.4 if idx % 2 == 0 else -0.4
        svc.bridge.push(rpm=1800.0 + j * 4.0, duty=50.0, volt=24.0 + j * 0.02, cur=1.05 + j * 0.02, housing=30.0, vib=1.0 + j * 0.02)
        svc.bridge.values["sound_dbfs"] = reading(-44.0 + j, True, clock())
        svc.bridge.values["sound_dom_freq"] = reading(180.0 + j * 3.0, True, clock())
        res_mid = diag.anomaly.evaluate("PHYSICAL")
    assert res_mid["operating_context"]["regime_key"] == "mid_speed"
    assert not any(a["severity"] in ("warn", "crit") for a in res_mid["anomalies"])

    # Step cleanly to 2950 rpm (high_speed, still within 0-3000 RPM nominal operating range) for 6 ticks (< MIN_STAT_SAMPLES)
    for idx in range(6):
        clock.t += 1.0
        j = 0.4 if idx % 2 == 0 else -0.4
        svc.bridge.push(rpm=2950.0 + j * 4.0, duty=50.0, volt=24.0 + j * 0.02, cur=1.65 + j * 0.02, housing=30.5, vib=1.0 + j * 0.03)
        svc.bridge.values["sound_dbfs"] = reading(-37.0 + j, True, clock())
        svc.bridge.values["sound_dom_freq"] = reading(295.0 + j * 4.0, True, clock())
        res_high = diag.anomaly.evaluate("PHYSICAL")

    assert res_high["operating_context"]["regime_key"] == "high_speed"
    assert not any(a["severity"] in ("warn", "crit") for a in res_high["anomalies"])
    for sig_key in ("rpm", "current", "power", "accel_variability", "sound_dbfs", "sound_dom_freq"):
        assert res_high["signals"][sig_key]["z_basis"] == "unfamiliar_operating_regime"
        assert res_high["signals"][sig_key]["robust_z"] is None
        assert res_high["signals"][sig_key]["cusum"] == 0.0

    # Overspeed (> 3000 RPM) still triggers Layer A engineering limit
    clock.t += 1.0
    svc.bridge.push(rpm=3200.0, duty=95.0, volt=24.0, cur=2.0, housing=31.0, vib=1.02)
    res_over = diag.anomaly.evaluate("PHYSICAL")
    assert any(a["signature"] == "ANOMALY_OVERSPEED" and a["layer"] == "Layer A (Engineering)" for a in res_over["anomalies"])


def test_page7_optional_acoustic_and_vibration_bins_consumed_when_active(engine):
    clock, svc, diag = engine
    bin_id = str(int(1800.0 // 250.0))  # bin "7"
    p7_model = {
        "id": "MDL-PHY-0009",
        "version": 3,
        "digest": "abcdef1234567890",
        "mode": "PHYSICAL",
        "scope": "PHYSICAL",
        "device_ids": ["FIXTURE-ANOM"],
        "feature_schema": {"signals": ["current", "voltage", "power"], "bin_rpm": 250.0},
        "fit": {
            "bin_rpm": 250.0,
            "bins": {
                bin_id: {
                    "n": 30,
                    "current": {"median": 1.1, "sigma": 0.05},
                    "voltage": {"median": 24.0, "sigma": 0.1},
                    "power": {"median": 26.4, "sigma": 1.2},
                }
            },
            "optional_acoustic_bins": {
                bin_id: {
                    "n": 30,
                    "sound_dbfs": {"median": -44.0, "sigma": 1.5},
                    "sound_dom_freq": {"median": 180.0, "sigma": 25.0},
                }
            },
            "optional_vibration_bins": {
                bin_id: {
                    "n": 30,
                    "vib_rms": {"median": 0.015, "sigma": 0.005},
                    "vib_peak": {"median": 0.045, "sigma": 0.015},
                }
            },
        },
    }
    diag.continuous.active_reference = lambda mode: p7_model if mode == "PHYSICAL" else None

    # Settle past startup grace (STARTUP_GRACE_S = 5s) with steady healthy operation
    for _ in range(6):
        clock.t += 1.0
        svc.bridge.push(rpm=1800.0, duty=50.0, volt=24.0, cur=1.1, housing=30.0, vib=1.0)
        svc.bridge.values["vib_rms"] = reading(0.015, True, clock(), origin="derived_on_device_from_fifo")
        svc.bridge.values["vib_peak"] = reading(0.045, True, clock(), origin="derived_on_device_from_fifo")
        svc.bridge.values["sound_dbfs"] = reading(-44.0, True, clock())
        svc.bridge.values["sound_dom_freq"] = reading(180.0, True, clock())
        diag.anomaly.evaluate("PHYSICAL")

    # 1. Uncorroborated loud ambient acoustic shift against active Page 7 bin -> severity stays "info"
    clock.t += 1.0
    svc.bridge.push(rpm=1800.0, duty=50.0, volt=24.0, cur=1.1, housing=30.0, vib=1.0)
    svc.bridge.values["vib_rms"] = reading(0.015, True, clock(), origin="derived_on_device_from_fifo")
    svc.bridge.values["vib_peak"] = reading(0.045, True, clock(), origin="derived_on_device_from_fifo")
    svc.bridge.values["sound_dbfs"] = reading(-20.0, True, clock())  # +24 dBFS shift -> > 4 sigma
    svc.bridge.values["sound_dom_freq"] = reading(185.0, True, clock())
    res_ac = diag.anomaly.evaluate("PHYSICAL")

    assert res_ac["signals"]["sound_dbfs"]["z_basis"] == "page7_model_MDL-PHY-0009"
    assert res_ac["signals"]["sound_dbfs"]["model_used"] == "MDL-PHY-0009"
    assert res_ac["signals"]["vib_rms"]["z_basis"] == "page7_model_MDL-PHY-0009"
    ac_hit = next(a for a in res_ac["anomalies"] if a["signature"] == "ANOMALY_STAT_SOUND_DBFS")
    assert ac_hit["severity"] == "info"
    assert ac_hit["reference_model"] == "MDL-PHY-0009"

    # 2. High 400 Hz FIFO vibration against active Page 7 optional_vibration_bins -> detected as warn
    clock.t += 1.0
    svc.bridge.push(rpm=1800.0, duty=50.0, volt=24.0, cur=1.1, housing=30.0, vib=1.0)
    svc.bridge.values["vib_rms"] = reading(0.12, True, clock(), origin="derived_on_device_from_fifo")
    svc.bridge.values["vib_peak"] = reading(0.32, True, clock(), origin="derived_on_device_from_fifo")
    svc.bridge.values["sound_dbfs"] = reading(-44.0, True, clock())
    svc.bridge.values["sound_dom_freq"] = reading(180.0, True, clock())
    res_vib = diag.anomaly.evaluate("PHYSICAL")

    assert res_vib["signals"]["vib_rms"]["z_basis"] == "page7_model_MDL-PHY-0009"
    assert res_vib["signals"]["vib_peak"]["z_basis"] == "page7_model_MDL-PHY-0009"
    assert any(a["signature"] == "ANOMALY_STAT_VIB_RMS" and a["severity"] in ("warn", "crit") for a in res_vib["anomalies"])


def test_diagnostics_overview_preserves_calibration_readiness_and_analysis_stamp(engine):
    clock, svc, diag = engine
    clock.t += 1.0
    svc.bridge.push(rpm=1800.0, duty=50.0, volt=24.0, cur=1.1, housing=30.0)
    diag.continuous.summary = lambda mode: {
        "readiness": "INSUFFICIENT_EVIDENCE",
        "scope": mode,
        "active_model": None,
        "eligible_sessions": 2,
        "required_sessions": 4,
        "verified_physical_sessions": 2,
        "calibration_readiness": {"state": "COLLECTING", "detail": "2 of 4 sessions verified"},
    }
    ov = diag.overview("PHYSICAL")
    assert ov["measurements"]["analysis_stamp"] == int(clock())
    assert ov["learning"]["calibration_readiness"] == {"state": "COLLECTING", "detail": "2 of 4 sessions verified"}
    assert svc.bridge.writes == 0


def test_acoustic_dropout_and_restore_in_live_and_recorded_session(engine, tmp_path):
    clock, svc, diag = engine
    for idx in range(6):
        clock.t += 1.0
        svc.bridge.push(rpm=1800.0, duty=50.0, volt=24.0, cur=1.1, housing=30.0, vib=1.0)
        svc.bridge.values["sound_dbfs"] = reading(-44.0, True, clock())
        svc.bridge.values["sound_dom_freq"] = reading(180.0, True, clock())
        diag.anomaly.evaluate("PHYSICAL")

    # Microphone drops out -> warning/info only, no critical missing sensor blocker, monitoring stays online
    clock.t += 1.0
    svc.bridge.push(rpm=1800.0, duty=50.0, volt=24.0, cur=1.1, housing=30.0, vib=1.0)
    svc.bridge.values["sound_dbfs"] = reading(0.0, False, clock())
    svc.bridge.values["sound_dom_freq"] = reading(0.0, False, clock())
    drop_res = diag.anomaly.evaluate("PHYSICAL")
    assert drop_res["online"] is True
    assert drop_res["sensor_quality"]["critical_missing_count"] == 0
    assert not any(a["signature"].startswith("SENSOR_SOUND") for a in drop_res["anomalies"])

    # Microphone resumes -> live measurement auto-restores
    clock.t += 1.0
    svc.bridge.push(rpm=1800.0, duty=50.0, volt=24.0, cur=1.1, housing=30.0, vib=1.0)
    svc.bridge.values["sound_dbfs"] = reading(-43.8, True, clock())
    svc.bridge.values["sound_dom_freq"] = reading(182.0, True, clock())
    restored_res = diag.anomaly.evaluate("PHYSICAL")
    assert restored_res["signals"]["sound_dbfs"]["value"] == pytest.approx(-43.8)
    assert restored_res["signals"]["sound_dom_freq"]["value"] == pytest.approx(182.0)

    # Recorded CSV with sound_valid=0 during dropout and sound_valid=1 afterward
    sdir = tmp_path / "sess_ac_drop"
    sdir.mkdir(parents=True)
    (sdir / "session.json").write_text('{"session_id":"sess_ac_drop","mode":"PHYSICAL"}', encoding="utf-8")
    lines = [
        "time_s,rpm[rpm],rpm_valid,current[A],current_valid,voltage[V],voltage_valid,housing_temp[C],housing_temp_valid,duty[%],duty_valid,sound_dbfs[dBFS],sound_dom_freq[Hz],sound_valid"
    ]
    t0 = 1700000000.0
    for i in range(24):
        j = 0.4 if i % 2 == 0 else -0.4
        sv = 0 if 16 <= i <= 18 else 1
        sdb = -99.0 if sv == 0 else (-44.0 + j * 0.2 if i < 19 else -20.0 + j * 0.2)
        lines.append(
            f"{t0 + i},{1800.0 + j * 4.0},1,{1.1 + j * 0.02},1,{24.0 + j * 0.02},1,{30.0 + j * 0.02},1,50.0,1,{sdb},{180.0 + j},{sv}"
        )
    (sdir / "readings.csv").write_text("\n".join(lines), encoding="utf-8")
    diag.sessions_dir = tmp_path
    out = diag.anomaly.analyze_session("PHYSICAL", "sess_ac_drop")
    # Dropped acoustic rows must have None (not -99.0) and uncorroborated sound shifts never exceed info severity
    for row in out["series"]:
        if 16.0 <= row["rel_t"] <= 18.0:
            assert row["sound_dbfs"] is None
    assert out["series"][-1]["sound_dbfs"] == pytest.approx(-20.0, abs=0.2)
    assert not any(f["severity"] in ("warn", "crit") for f in out["anomalies"]), out["anomalies"]
    assert any(f["signature"] == "ANOMALY_STAT_SOUND_DBFS" and f["severity"] == "info" for f in out["anomalies"])


def test_degraded_sensors_block_healthy_learning_and_high_rpm_plausibility(tmp_path):
    clock = Clock(1000.0)
    svc = FakeService(clock)
    orig_snap = svc.bridge.snapshot

    def degraded_snap():
        snap = orig_snap()
        snap["sensor_health"] = {
            "essential_ok": True,
            "warnings": [{"sensor": "adxl345", "label": "ADXL345", "severity": "warn", "message": "ADXL345 FIFO sample overruns detected"}],
        }
        snap["audio"] = {"clipping": True}
        snap["vib"] = {"overruns": 3}
        return snap

    svc.bridge.snapshot = degraded_snap
    diag = DiagnosticsService(svc, IncidentRegistry(tmp_path / "inc_deg.json"), wall=clock)
    clock.t += 1.0
    svc.bridge.push(rpm=2500.0, duty=60.0, volt=24.0, cur=1.3, housing=31.0, vib=0.08)
    svc.bridge.values["housing"] = {"value": 31.0, "valid": True, "stale": True, "age_s": 12.0, "origin": "physical_device", "received_unix": clock() - 12.0}
    res = diag.anomaly.evaluate("PHYSICAL")
    assert svc.bridge.writes == 0
    assert res["edge_digest"] is None
    assert res["operating_context"]["operating_zone"] == "EXTENDED"
    assert res["sensor_quality"]["audio_clipping"] is True
    assert res["sensor_quality"]["vib_overruns"] == 3
    kinds = {d["kind"] for d in res["sensor_quality"]["degraded"]}
    assert {"stale", "clipping", "fifo_overrun"}.issubset(kinds)
    assert res["healthy_reference_gate"]["eligible_for_healthy_learning"] is False

    # 25,000 RPM measurement must stay within EXTENDED_MEASUREMENT_MAX_RPM (30,000 RPM) plausibility ceiling
    clock.t += 1.0
    svc.bridge.push(rpm=25000.0, duty=60.0, volt=24.0, cur=1.3, housing=31.0, vib=0.08)
    res_hi = diag.anomaly.evaluate("PHYSICAL")
    assert not any(a["signature"] == "SENSOR_PLAUSIBILITY_RPM" for a in res_hi["anomalies"])
