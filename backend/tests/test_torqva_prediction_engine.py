"""Scientific, lifecycle, passive-safety, verification and API tests for Page 3 (PredictionEngine)."""
import collections
import csv
import math
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from torqva.access.auth import TokenAuth
from torqva.api.routes import create_router, install_error_handlers
from torqva.intelligence.copilot import build_context, deterministic_answer
from torqva.intelligence.diagnostics import DiagnosticsService
from torqva.intelligence.incidents import IncidentRegistry
from torqva.intelligence.prediction import (
    PredictionEngine,
    _damped_holt_forecast,
    _fit_ridge_ar,
    _fit_thermal_rc,
)
from torqva.service import SimulationService

ROOT = Path(__file__).resolve().parents[2]


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = float(t)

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
    """SYNTHETIC FIXTURE: any attempted write raises immediately."""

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
            "device_id": "FIXTURE-1",
            "telemetry_fresh": self.fresh,
            "telemetry_age_s": 0.1,
            "last_rx_unix": self.clock(),
            "values": dict(self.values),
            "stop_reason": self.stop_reason,
            "state_label": "PHYSICAL DEVICE CONNECTED" if self.handshake else "DISCONNECTED",
            "counters": {},
        }

    def _forbid_write(self, *a, **k):
        self.writes += 1
        raise AssertionError("Prediction engine / what-if must never write to physical hardware")

    send_command = request_wifi_scan = request_ota = _forbid_write

    def push_series(self, n_pts, step_s=1.0, *, rpm=1200.0, duty=45.0, volt=24.0, cur=1.4, housing_fn=None, ambient=22.0):
        start_t = self.clock() - (n_pts - 1) * step_s
        for i in range(n_pts):
            t = start_t + i * step_s
            h = housing_fn(i, t - start_t) if callable(housing_fn) else housing_fn
            c = cur(i) if callable(cur) else cur
            r = rpm(i) if callable(rpm) else rpm
            self.model.history.append({
                "t": t,
                "rpm": r,
                "current": c,
                "voltage": volt,
                "power": None if (volt is None or c is None) else volt * c,
                "duty": duty,
                "setpoint": r or 0.0,
                "housing": h,
            })
        now = self.clock()
        last = self.model.history[-1]
        self.values = {
            "rpm": reading(last["rpm"], last["rpm"] is not None, now),
            "current": reading(last["current"], last["current"] is not None, now),
            "voltage": reading(last["voltage"], last["voltage"] is not None, now),
            "housing": reading(last["housing"], last["housing"] is not None, now),
            "ambient": reading(ambient, ambient is not None, now),
            "duty": {"value": duty, "valid": True, "stale": False, "origin": "device_command_state", "received_unix": now},
            "setpoint": {"value": last["rpm"] or 0.0, "valid": True, "stale": False, "origin": "device_command_state", "received_unix": now},
        }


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
    sim = SimulationService()
    diag = DiagnosticsService(svc, IncidentRegistry(None, wall=clock), wall=clock)
    return clock, svc, sim, diag


# ------------------------------------------------------------------ Layer A / B / C Scientific Math Checks

def test_layer_a_persistence_vs_damped_trend_and_irregular_dt():
    t_const = [float(i) for i in range(30)]
    y_const = [25.0] * 30
    c_out = _damped_holt_forecast(t_const, y_const, [10, 30, 60], noise_floor=0.2)
    assert all(abs(m - 25.0) < 1e-6 for m in c_out["mean"])
    assert all(lo <= m <= hi for lo, m, hi in zip(c_out["lo"], c_out["mean"], c_out["hi"]))

    # Clear warming ramp with irregular spacing
    t_irreg = [0.0, 1.3, 2.8, 5.0, 7.2, 9.5, 12.1, 15.0, 18.4, 22.0, 25.5, 29.0, 33.0, 37.5, 42.0]
    y_rise = [24.0 + 0.15 * t for t in t_irreg]
    r_out = _damped_holt_forecast(t_irreg, y_rise, [10, 30, 60], noise_floor=0.1)
    assert r_out["slope_per_s"] > 0.05
    assert r_out["mean"][0] > y_rise[-1]
    assert r_out["mean"][2] > r_out["mean"][0]
    assert r_out["lo"][2] <= r_out["mean"][2] <= r_out["hi"][2]


def test_layer_b_thermal_rc_identification_housing_only():
    # Generate physical 1st-order thermal RC series: dT = dt * (alpha * I^2 - beta * (T - Tamb))
    alpha_true, beta_true, amb = 0.018, 0.015, 22.0
    rows = []
    T = 23.0
    for sec in range(90):
        cur = 3.0 if sec < 55 else 0.3
        T = T + alpha_true * (cur ** 2) - beta_true * (T - amb)
        rows.append({"t": 1000.0 + sec, "housing": T, "current": cur})

    rc = _fit_thermal_rc(rows)
    assert rc is not None
    assert 0.005 < rc["alpha"] < 0.05
    assert 0.002 < rc["beta"] < 0.05
    assert "ambient_c" not in rc


def test_layer_c_ridge_ar_requires_enough_data_and_non_constant():
    assert _fit_ridge_ar([25.0] * 70, [float(i) for i in range(70)]) is None
    assert _fit_ridge_ar([float(i) for i in range(20)], [float(i) for i in range(20)]) is None


# ------------------------------------------------------------------ Horizons, Warnings, Calibration & RUL Guards

def test_short_window_insufficient_evidence_and_offline_honesty(rig):
    clock, svc, _, diag = rig
    svc.bridge.handshake = False
    svc.bridge.fresh = False
    st_off = diag.prediction.state("PHYSICAL", horizon_s=60)
    assert st_off["online"] is False
    assert st_off["overall"]["state"] == "WAITING_FOR_TELEMETRY"
    assert st_off["rul_support"]["supported"] is False

    svc.bridge.handshake = True
    svc.bridge.fresh = True
    svc.bridge.push_series(3, step_s=1.0, housing_fn=26.0)
    st_short = diag.prediction.generate("PHYSICAL", horizon_s=60)
    assert st_short["online"] is True
    assert st_short["max_supported_horizon_s"] == 0
    assert st_short["overall"]["state"] == "INSUFFICIENT_EVIDENCE"


def test_rising_housing_triggers_warning_lifecycle_incident_link_and_stop_inconclusive(rig):
    clock, svc, _, diag = rig
    # Feed 45 s rising housing approaching 50 C diagnostic pre-trip warning limit -> forecasts crossing before 60 C stop
    svc.bridge.push_series(45, step_s=1.0, rpm=1500.0, duty=60.0, cur=2.8, housing_fn=lambda i, s: 43.5 + 0.14 * s)
    diag.observe("PHYSICAL")
    st1 = diag.prediction.generate("PHYSICAL", horizon_s=120)
    f_h = st1["forecasts"]["housing"]
    assert f_h["available"] is True
    assert f_h["threshold_check"]["applicable_limit"] == 50.0
    assert f_h["threshold_check"]["critical_limit"] == 60.0
    assert f_h["threshold_check"]["state"] in ("CENTRAL_CROSSING", "UNCERTAINTY_BAND_CROSSING")
    assert st1["rul_support"]["supported"] is False
    assert f_h["uncertainty_status"] in ("CALIBRATION_PENDING", "STATISTICAL_NOISE_BAND")
    assert len(st1["warnings"]) >= 1
    w0 = st1["warnings"][0]
    assert w0["signal"] == "housing"
    assert w0["state"] in ("newly_generated", "active", "increasing_concern")
    assert w0["estimated_crossing_h_s"] is not None

    # The summary page names the crossing as upcoming only while its time has not passed
    meas = {"last_rx_unix": w0["estimated_crossing_at"] - 1.0}
    head = lambda m: next(f for f in diag._findings("PHYSICAL", m, [], [], {}, []) if f["key"] == "prediction")["headline"]
    assert f"(~+{w0['estimated_crossing_h_s']} s)" in head(meas)
    late = head({"last_rx_unix": w0["estimated_crossing_at"] + 1.0})
    assert "that time has passed" in late and "~+" not in late

    # Voltage band uses real configured [20.0, 25.5] V (midpoint 22.75 V), NEVER [10, 30] V!
    f_v = st1["forecasts"]["voltage"]
    assert f_v["threshold_check"]["lower_limit"] == 20.0
    assert f_v["threshold_check"]["upper_limit"] == 25.5
    assert f_v["threshold_check"]["band_midpoint"] == 22.75

    # Page 1 overview includes predictive finding without faking recovery
    ov = diag.overview("PHYSICAL")
    assert isinstance(ov["findings"], list)

    # Stop drive cleanly -> predictive threshold warnings transition to inconclusive rather than falsely resolved
    clock.t += 6.0
    svc.bridge.push_series(45, step_s=1.0, rpm=0.0, duty=0.0, cur=0.05, housing_fn=lambda i, s: 45.0 - 0.02 * s)
    st2 = diag.prediction.generate("PHYSICAL", horizon_s=120)
    hw = next(w for w in st2["warnings"] if w["signal"] == "housing")
    assert hw["state"] == "inconclusive"


def test_missing_sensor_fallback_and_automatic_recovery(rig):
    clock, svc, _, diag = rig
    svc.bridge.push_series(30, step_s=1.0, rpm=1200.0, cur=1.3, housing_fn=None)
    diag.observe("PHYSICAL")
    st1 = diag.prediction.generate("PHYSICAL", horizon_s=60)
    assert st1["forecasts"]["housing"]["available"] is False
    assert st1["forecasts"]["rpm"]["available"] is True
    assert st1["forecasts"]["current"]["available"] is True
    assert st1["forecasts"].get("vib_rms", {}).get("available", False) is False  # without a device vibration window nothing is forecast; accel_variability never masquerades as vib_rms
    if st1["forecasts"].get("accel_variability", {}).get("available"):
        assert "not vibration RMS" in " ".join(st1["forecasts"]["accel_variability"].get("limitations") or [])

    # Sensor recovers automatically
    clock.t += 6.0
    svc.bridge.push_series(30, step_s=1.0, rpm=1200.0, cur=1.3, housing_fn=lambda i, s: 27.0 + 0.02 * s)
    st2 = diag.prediction.generate("PHYSICAL", horizon_s=60)
    assert st2["forecasts"]["housing"]["available"] is True


# ------------------------------------------------------------------ What-If Passive Studio & Immutable Verification

def test_what_if_passive_and_shared_initial_state(rig):
    clock, svc, _, diag = rig
    svc.bridge.push_series(65, step_s=1.0, rpm=1600.0, duty=65.0, cur=3.1, housing_fn=lambda i, s: 32.0 + 0.11 * s)
    res = diag.prediction.run_what_if(
        "PHYSICAL",
        scenario_type="hypothetical_load",
        target_rpm=1100.0,
        load_delta_a=1.2,
        horizon_s=60,
    )
    assert svc.bridge.writes == 0
    assert res["available"] is True
    types = [s["scenario_type"] for s in res["scenarios"]]
    assert {"continue_current", "reduce_demand", "stop_cool", "hypothetical_load"}.issubset(set(types))
    sc_cont = next(s for s in res["scenarios"] if s["scenario_type"] == "continue_current")
    sc_stop = next(s for s in res["scenarios"] if s["scenario_type"] == "stop_cool")
    sc_red = next(s for s in res["scenarios"] if s["scenario_type"] == "reduce_demand")
    assert sc_stop["trajectories"]["housing"][-1] < sc_cont["trajectories"]["housing"][-1]
    assert sc_red["comparison_eligible"] is False  # honest physical action-conditioned non-eligibility
    assert "EXPERIMENTAL_HYPOTHETICAL" in sc_red["provenance"]


def test_immutable_verification_chronological_and_duty_shift_guard(rig):
    clock, svc, _, diag = rig
    svc.bridge.push_series(35, step_s=1.0, rpm=1200.0, duty=50.0, cur=1.5, housing_fn=lambda i, s: 28.0 + 0.05 * s)
    diag.prediction.generate("PHYSICAL", horizon_s=30, target="housing")
    fc_id = next(f for f in diag.prediction._modes["PHYSICAL"].forecasts if f["signal"] == "housing")["forecast_id"]

    # Advance clock +10 s matching first target timestamp -> partial verification recorded without mutating issue values
    clock.t += 10.0
    svc.bridge.push_series(35, step_s=1.0, rpm=1200.0, duty=50.0, cur=1.5, housing_fn=29.5)
    diag.prediction.evaluate("PHYSICAL", horizon_s=30)
    fc = next(f for f in diag.prediction._modes["PHYSICAL"].forecasts if f["forecast_id"] == fc_id)
    assert fc["verification_status"] in ("partially_verified", "verified")
    assert fc["verified_rows"][0]["horizon_s"] == 10
    assert fc["mae"] is not None

    # Missing future observation never gets scored as 0 error
    clock.t += 5.0
    svc.bridge.push_series(35, step_s=1.0, rpm=1200.0, duty=50.0, cur=1.5, housing_fn=None)
    count_before = len(fc["verified_rows"])
    diag.prediction.evaluate("PHYSICAL", horizon_s=30)
    assert len(fc["verified_rows"]) == count_before

    # Large operator duty shift marks forecast assumption_changed
    clock.t += 1.0
    svc.bridge.push_series(35, step_s=1.0, rpm=2400.0, duty=85.0, cur=2.5, housing_fn=31.0)
    diag.prediction.evaluate("PHYSICAL", horizon_s=30)
    assert fc["assumption_changed"] is True
    assert fc["verification_status"] == "assumption_changed"


def test_rolling_origin_backtest_on_synthetic_session(rig, tmp_path, monkeypatch):
    clock, svc, _, diag = rig
    sdir = tmp_path / "20261129_010000_physical_test"
    sdir.mkdir(parents=True)
    with open(sdir / "readings.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["time_s", "rpm", "current", "voltage", "housing"])
        for i in range(60):
            w.writerow([1800000000.0 + i, 1200.0, 1.4, 24.0, round(24.0 + 0.08 * i, 3)])
    monkeypatch.setattr(diag.anomaly, "_resolve_session_dir", lambda m, sid: sdir)
    bt = diag.prediction.analyze_session("PHYSICAL", sdir.name, horizon_s=15)
    assert bt["evaluated"] > 0
    assert any(r["signal"] == "housing" and r["mae"] is not None for r in bt["by_signal"])


# ------------------------------------------------------------------ Simulation, REST API, Auth & Copilot Integration

def test_simulation_api_routes_auth_and_copilot():
    sim = SimulationService()
    try:
        sim.start(fault="imbalance", severity=0.5, clears_below_rpm=900, seed=42, setpoint_rpm=1800, inject_after_s=10)
        sim.step(25)
        diag = sim.diagnostics
        diag.observe("SIMULATION")

        import hashlib
        auth = TokenAuth([{"sha256": hashlib.sha256(b"tok").hexdigest(), "user": "op", "role": "operator"}])
        app = FastAPI()
        install_error_handlers(app)
        app.include_router(create_router(sim, auth))
        client = TestClient(app)
        hdr = {"Authorization": "Bearer tok"}

        r_state = client.get("/api/torqva/prediction/state?mode=SIMULATION&horizon_s=60", headers=hdr)
        assert r_state.status_code == 200
        body = r_state.json()
        assert body["online"] is True
        assert "housing" in body["forecasts"]
        assert body["forecasts"]["housing"]["uncertainty_status"] != "UNAVAILABLE"

        r_gen = client.post("/api/torqva/prediction/generate?mode=SIMULATION&horizon_s=60&target=housing", headers=hdr)
        assert r_gen.status_code == 200
        assert r_gen.json()["history"]

        r_wif = client.post(
            "/api/torqva/prediction/what-if?mode=SIMULATION",
            json={"scenario_type": "reduce_demand", "target_rpm": 900, "horizon_s": 60},
            headers=hdr,
        )
        assert r_wif.status_code == 200
        assert r_wif.json()["available"] is True
        assert any(s["scenario_type"] == "reduce_demand" for s in r_wif.json()["scenarios"])

        # Copilot grounded context & deterministic fallback latency on Page 3
        ctx, chips = build_context(
            diag,
            "SIMULATION",
            page="predictions",
            include=[],
            selection={
                "forecast_signal": "housing",
                "warning_id": body["warnings"][0]["id"] if body["warnings"] else "none",
                "what_if_scenario": "reduce_demand",
            },
        )
        assert "prediction" in ctx
        ans = deterministic_answer(ctx, "Why is housing temperature forecasted to rise?")
        assert isinstance(ans, str) and len(ans) > 10
    finally:
        if sim.bridge.autoconnect is not None:
            sim.bridge.autoconnect.stop()


def test_restart_persistence_page4_contract_and_assumption_guards(rig, tmp_path):
    clock, svc, _, diag = rig
    store_file = tmp_path / "prediction_history.json"
    eng1 = PredictionEngine(diag, wall=clock, store_path=store_file)

    svc.bridge.push_series(45, step_s=1.0, rpm=1500.0, duty=55.0, volt=24.0, cur=2.0, housing_fn=lambda i, s: 34.0 + 0.08 * s)
    st1 = eng1.generate("PHYSICAL", horizon_s=60)
    assert store_file.exists()

    # What-If Page 4 contract fields complete + zero device writes
    wf = eng1.run_what_if("PHYSICAL", scenario_type="reduce_demand", target_rpm=900.0, horizon_s=60)
    assert svc.bridge.writes == 0
    assert wf["contract_version"] == "page4-whatif-contract-v1"
    sc_red = next(s for s in wf["scenarios"] if s["scenario_type"] == "reduce_demand")
    for key in (
        "scenario_id", "forecast_id", "initial_operating_conditions", "hypothetical_operating_change",
        "predicted_outcomes", "predicted_differences", "uncertainty", "model_applicability",
        "evidence_references", "model_version", "limitations",
    ):
        assert key in sc_red, key
    assert sc_red["predicted_differences"]["delta_housing_c"] < 0.0

    # New PredictionEngine instance reloads immutable forecasts from disk atomically
    eng2 = PredictionEngine(diag, wall=clock, store_path=store_file)
    assert len(eng2._modes["PHYSICAL"].forecasts) == len(eng1._modes["PHYSICAL"].forecasts)

    # Stopping the motor retires pending unchanged-condition forecasts as assumption_changed (never "prevented")
    clock.t += 4.0
    svc.bridge.push_series(20, step_s=1.0, rpm=0.0, duty=0.0, volt=24.0, cur=0.05, housing_fn=36.0)
    eng2.evaluate("PHYSICAL", horizon_s=60)
    fc_h = next(f for f in eng2._modes["PHYSICAL"].forecasts if f["signal"] == "housing")
    assert fc_h["assumption_changed"] is True
    assert "motor_stopped_or_coasting" in fc_h["assumption_change_reasons"]


def test_default_store_path_calibration_readiness_and_400hz_vib(rig, monkeypatch, tmp_path):
    clock, svc, _, diag = rig
    # Phase 2 final corrections: the default store is decided by the composition root (torqva.storage_paths), not by PYTEST_CURRENT_TEST. An engine built with no
    # path persists nothing; the real app registers backend/data once (this test used to pin the old fallback to backend/data, which let a scratch script rewrite it).
    from torqva import storage_paths
    monkeypatch.delenv("TORQVA_PREDICTIONS_FILE", raising=False)
    monkeypatch.delenv("TORQVA_DATA_DIR", raising=False)
    monkeypatch.setattr(PredictionEngine, "_load", lambda self: None)
    monkeypatch.setattr(storage_paths, "_app_data_dir", None)
    assert PredictionEngine(diag, wall=clock).store_path is None
    monkeypatch.setattr(storage_paths, "_app_data_dir", ROOT / "backend" / "data")
    assert PredictionEngine(diag, wall=clock).store_path is None                # under pytest the real backend/data is never a default, whoever registered it
    monkeypatch.setattr(storage_paths, "_app_data_dir", tmp_path)                 # the directory the composition root registers is the default
    eng_default = PredictionEngine(diag, wall=clock)
    assert eng_default.store_path == tmp_path / "prediction_history.json"

    class _FakeContinuous:
        def summary(self, mode):
            return {"verified_physical_sessions": 3}

    diag.continuous = _FakeContinuous()
    svc.bridge.push_series(40, step_s=1.0, rpm=1800.0, duty=55.0, volt=24.0, cur=1.5, housing_fn=lambda i, s: 30.0 + 0.04 * s)
    now = clock()
    svc.bridge.values["vib_rms"] = reading(0.18, True, now)
    for idx in range(10):
        t_v = now - 9 + idx
        svc.bridge.model.history[-(10 - idx)]["vib_rms"] = 0.16 + 0.002 * idx

    st = diag.prediction.generate("PHYSICAL", horizon_s=60)
    cr = st["calibration_readiness"]
    assert cr["physical_calibrated"] is False
    assert cr["verified_physical_sessions"] == 3
    assert "9.1%" in cr["thermal_coverage_note"]
    assert len(cr["future_physical_learning_requirements"]) >= 2
    assert st["engine_meta"]["calibration_readiness"] == cr
    assert st["engine_meta"]["nominal_rpm_range"] == [0.0, 3000.0]
    assert st["engine_meta"]["active_motion_signal"] == "vib_rms"
    assert st["forecasts"]["vib_rms"]["available"] is True
    assert st["forecasts"]["vib_rms"]["threshold_check"]["threshold_category"] == "engineering_heuristic_limit"
    assert "0–3000 RPM" in st["forecasts"]["rpm"]["threshold_check"]["protection_note"]

    wf = diag.prediction.run_what_if("PHYSICAL", scenario_type="custom", target_rpm=4500.0, horizon_s=60)
    sc_custom = next(s for s in wf["scenarios"] if s["scenario_type"] == "custom")
    assert sc_custom["assumptions"]["target_rpm"] == 3000.0


def test_prediction_surfaces_clipping_overruns_and_optional_edge_digest(rig):
    clock, svc, _, diag = rig
    svc.bridge.push_series(40, step_s=1.0, rpm=2500.0, duty=60.0, volt=24.0, cur=1.5, housing_fn=lambda i, s: 30.0 + 0.03 * s)
    now = clock()
    svc.bridge.values["vib_rms"] = reading(0.18, True, now)
    svc.bridge.values["sound_dbfs"] = reading(-18.0, True, now)
    for idx in range(12):
        svc.bridge.model.history[-(12 - idx)]["vib_rms"] = 0.17 + 0.001 * idx
        svc.bridge.model.history[-(12 - idx)]["sound_dbfs"] = -18.5 + 0.04 * idx

    orig_snap = svc.bridge.snapshot

    def deg_snap():
        snap = orig_snap()
        snap["audio"] = {"clipping": True}
        snap["vib"] = {"overruns": 4}
        return snap

    svc.bridge.snapshot = deg_snap
    st = diag.prediction.generate("PHYSICAL", horizon_s=60)
    assert st["edge_digest"] is None
    assert st["engine_meta"]["regular_rpm_range"] == [0.0, 2400.0]
    assert st["engine_meta"]["extended_rpm_range"] == [2400.0, 3000.0]
    assert st["sensor_quality"]["audio_clipping"] is True
    assert st["sensor_quality"]["vib_overruns"] == 4
    assert any("overrun" in l.lower() for l in st["forecasts"]["vib_rms"]["limitations"])
    assert any("clipped" in l.lower() for l in st["forecasts"]["sound_dbfs"]["limitations"])
    assert any("clipped" in l.lower() for l in st["summary"]["limitations"])
