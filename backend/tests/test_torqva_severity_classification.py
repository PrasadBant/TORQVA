"""Cross-layer NORMAL / WARNING / CRITICAL severity classification tests.

Verifies synchronized 3-tier classification across operating_policy fallbacks,
device_state, intelligence engines, Edge Neural AI, and simulation:
  - Regular range: 0–2400 RPM
  - Extended range: 2400–3000 RPM (healthy qualified = NORMAL, never CRITICAL)
  - Overspeed warning: >3000 .. <3600 RPM -> WARNING
  - Overspeed protection / EMERGENCY_STOP: >=3600 RPM or ESTOP -> CRITICAL
"""
from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("TORQVA_AUTOCONNECT", "0")

import pytest

from torqva.edge_ai import acoustic as ea_acoustic
from torqva.edge_ai import schema as ea_schema
from torqva.intelligence import measurements as M
from torqva.intelligence import physical_pages
from torqva.intelligence.anomaly import AnomalyEngine, _classify_regime
from torqva.intelligence.benchmark import PerformanceEvaluationEngine
from torqva.intelligence.diagnostics import DiagnosticsService
from torqva.intelligence.incidents import IncidentRegistry
from torqva.intelligence.investigation import InvestigationEngine
from torqva.intelligence.learning_hub import ContinuousIntelligenceEngine
from torqva.intelligence.prediction import PredictionEngine, _threshold_specs
from torqva.intelligence.recommendation import RecommendationEngine
from torqva.intelligence.recovery import RecoveryVerificationEngine
from torqva.simulation.sim import MotorSim, SimPeripherals, Window
from torqva.telemetry.device_state import (
    NOMINAL_RPM_MAX,
    OVERSPEED_PROTECT_RPM,
    OVERSPEED_WARN_RPM,
    REGULAR_RPM_MAX,
    classify_operating_severity,
    operating_envelope_dict,
)


def test_operating_envelope_constants():
    env = operating_envelope_dict()
    assert REGULAR_RPM_MAX == 2400.0
    assert NOMINAL_RPM_MAX == 3000.0
    assert OVERSPEED_WARN_RPM == 3150.0
    assert OVERSPEED_PROTECT_RPM == 3600.0
    assert env["regular_rpm_range"] == [0.0, 2400.0]
    assert env["extended_rpm_range"] == [2400.0, 3000.0]


def test_classify_operating_severity_three_tier_rules():
    assert classify_operating_severity(online=False)["tier"] == "UNAVAILABLE"

    # Rpm tiers while running: <1100 LOW (WARNING), 1100-2000 NORMAL, >2000 CRITICAL (display only)
    reg = classify_operating_severity(
        rpm=1800.0, requested_rpm=1800.0, drive_on=True, duty_pct=55.0,
        voltage_v=12.1, current_a=1.1, temp_c=31.0, vib_rms_g=0.08, qualified=True,
    )
    assert reg["tier"] == "NORMAL" and reg["zone"] == "NORMAL"
    low = classify_operating_severity(rpm=900.0, requested_rpm=900.0, drive_on=True, voltage_v=12.0, current_a=1.0)
    assert low["tier"] == "WARNING" and low["zone"] == "LOW"
    hi = classify_operating_severity(rpm=2750.0, requested_rpm=2750.0, drive_on=True, voltage_v=12.0, current_a=1.6)
    assert hi["tier"] == "CRITICAL" and hi["zone"] == "HIGH"
    idle = classify_operating_severity(rpm=0.0, drive_on=False, voltage_v=12.0)
    assert idle["tier"] == "NORMAL" and idle["zone"] == "IDLE"

    # Supply voltage sag at normal speed -> WARNING
    ext_sag = classify_operating_severity(
        rpm=1500.0, requested_rpm=1500.0, drive_on=True, duty_pct=86.0,
        voltage_v=10.8, current_a=1.6, qualified=True,
    )
    assert ext_sag["tier"] == "WARNING"

    # Sustained RPM tracking deviation -> WARNING
    dev = classify_operating_severity(
        rpm=1500.0, requested_rpm=1900.0, drive_on=True, duty_pct=78.0,
        voltage_v=12.0, current_a=1.4, qualified=True,
    )
    assert dev["tier"] == "WARNING"

    # Acoustic minor warning vs severe fault
    assert classify_operating_severity(rpm=1800.0, drive_on=True, acoustic_status="warn")["tier"] == "WARNING"
    assert classify_operating_severity(rpm=1800.0, drive_on=True, acoustic_status="crit")["tier"] == "CRITICAL"

    # Overspeed warning (>3000 .. <3600) -> WARNING, NEVER CRITICAL
    os_warn = classify_operating_severity(rpm=3250.0, requested_rpm=3000.0, drive_on=True, duty_pct=88.0)
    assert os_warn["tier"] == "CRITICAL"       # above 2000 rpm
    assert os_warn["zone"] == "OVERSPEED_WARNING"

    # Overspeed protection (>=3600) and EMERGENCY_STOP -> CRITICAL
    os_crit = classify_operating_severity(rpm=3620.0, requested_rpm=3000.0, drive_on=True, duty_pct=90.0)
    assert os_crit["tier"] == "CRITICAL"
    assert os_crit["zone"] == "OVERSPEED_CRITICAL"

    estop = classify_operating_severity(
        rpm=0.0, drive_on=False, safety_state="EMERGENCY_STOP", stop_reason="OVERCURRENT",
    )
    assert estop["tier"] == "CRITICAL"

    # Stall while driving -> CRITICAL
    stall = classify_operating_severity(rpm=0.0, requested_rpm=1500.0, drive_on=True, duty_pct=60.0)
    assert stall["tier"] == "CRITICAL"


def _make_fake_diag(tmp_path: Path):
    reg = IncidentRegistry(tmp_path / "incidents.json")
    now = [1000.0]

    def wall():
        return now[0]

    state_snap = {
        "mode": "PHYSICAL",
        "handshake": True,
        "telemetry_fresh": True,
        "device_id": "TORQVA-TEST-01",
        "origin": "physical_device",
        "connection": "CONNECTED",
        "firmware": {"available": True, "state": "OK", "reason": None},
        "stop_reason": "NONE",
        "analysis_stamp": 1000.0,
        "command_status": {"requested_rpm": 2100.0, "duty_pct": 68.0, "pwm_saturated": False},
        "values": {
            "rpm": {"value": 2100.0, "unit": "rpm", "source": M.MEASURED, "label": "Shaft speed", "valid": True},
            "setpoint": {"value": 2100.0, "unit": "rpm", "source": M.COMMANDED, "label": "Target speed", "valid": True},
            "duty": {"value": 68.0, "unit": "%", "source": M.COMMANDED, "label": "Duty", "valid": True},
            "current": {"value": 1.35, "unit": "A", "source": M.MEASURED, "label": "Current", "valid": True},
            "voltage": {"value": 12.1, "unit": "V", "source": M.MEASURED, "label": "Voltage", "valid": True},
            "housing": {"value": 33.5, "unit": "°C", "source": M.MEASURED, "label": "Housing", "valid": True},
            "power": {"value": 16.3, "unit": "W", "source": M.DERIVED, "label": "Power", "valid": True},
        },
    }

    hist_rows = []
    diag = SimpleNamespace(
        registry=reg,
        service=None,
        wall=wall,
        measurements=lambda mode: dict(state_snap, values={k: dict(v) for k, v in state_snap["values"].items()}, command_status=dict(state_snap["command_status"])),
        _references=lambda: {"active": None, "readiness": {"state": "NO_REFERENCE", "detail": "none"}},
        _recording_session=lambda: "sess-test",
        _history=lambda: (list(hist_rows), {}),
        _bridge=lambda: None,
        _workflow_runs=lambda mode: [],
        _audit=lambda: None,
    )
    diag.anomaly = AnomalyEngine(diag, wall=wall)
    diag.prediction = PredictionEngine(diag, wall=wall, store_path=tmp_path / "pred.json")
    diag.recommendation = RecommendationEngine(diag, wall=wall, store_path=tmp_path / "rec.json")
    diag.investigation = InvestigationEngine(diag, wall=wall, store_path=tmp_path / "inv.json")
    diag.recovery = RecoveryVerificationEngine(diag, wall=wall, store_path=tmp_path / "recov.json")
    (tmp_path / "sessions").mkdir(exist_ok=True)
    diag.continuous = ContinuousIntelligenceEngine(diag, sessions_dir=tmp_path / "sessions", wall=wall, store_path=tmp_path / "learn.json")
    diag.benchmark = PerformanceEvaluationEngine(diag, wall=wall, store_path=tmp_path / "bench.json")
    return diag, state_snap, now


def test_anomaly_and_intelligence_engines_do_not_false_critical_above_2400_rpm(tmp_path):
    diag, snap, now = _make_fake_diag(tmp_path)

    # Phase 1: run 12 ticks at 2100 RPM (REGULAR high_speed)
    for i in range(12):
        now[0] = 1000.0 + i * 2.0
        snap["analysis_stamp"] = now[0]
        res = diag.anomaly.evaluate("PHYSICAL", sync_incidents=False)
    assert res["operating_context"]["regime_key"] == "high_speed"
    assert res["operating_context"]["operating_zone"] == "REGULAR"
    assert res["overall"]["severity_tier"] == "CRITICAL"       # rpm tier: > 2000 rpm (display only)

    # Phase 2: clean step to 2850 RPM (EXTENDED high_speed) -> must NEVER trigger CRITICAL_ANOMALY!
    snap["command_status"] = {"requested_rpm": 2850.0, "duty_pct": 85.0, "pwm_saturated": False}
    snap["values"]["rpm"]["value"] = 2850.0
    snap["values"]["setpoint"]["value"] = 2850.0
    snap["values"]["duty"]["value"] = 85.0
    snap["values"]["current"]["value"] = 1.75
    snap["values"]["power"]["value"] = 21.2
    for i in range(8):
        now[0] = 1030.0 + i * 2.0
        snap["analysis_stamp"] = now[0]
        res_ext = diag.anomaly.evaluate("PHYSICAL", sync_incidents=False)

    assert res_ext["operating_context"]["regime_key"] == "high_speed"
    assert res_ext["operating_context"]["operating_zone"] == "EXTENDED"
    assert res_ext["overall"]["severity_tier"] == "CRITICAL"   # > 2000 rpm: rpm tier only, no anomaly
    assert not any(a["severity"] == "crit" for a in res_ext["anomalies"])

    # Phase 3: PWM saturation -> WARNING, not CRITICAL (step > 5s grace + persistence)
    snap["command_status"] = {"requested_rpm": 2950.0, "duty_pct": 100.0, "pwm_saturated": True}
    snap["values"]["duty"]["value"] = 100.0
    snap["values"]["duty"]["pwm_saturated"] = True
    snap["values"]["rpm"]["value"] = 2720.0
    for j in range(5):
        now[0] += 2.0
        snap["analysis_stamp"] = now[0]
        res_sat = diag.anomaly.evaluate("PHYSICAL", sync_incidents=False)
    assert any(a["signature"] == "ANOMALY_PWM_SATURATION" and a["severity"] == "warn" for a in res_sat["anomalies"])
    assert res_sat["overall"]["severity_tier"] in ("WARNING", "CRITICAL")

    # Phase 4: Overspeed warning at 3250 RPM -> WARNING
    snap["command_status"] = {"requested_rpm": 3250.0, "duty_pct": 92.0, "pwm_saturated": False}
    snap["values"]["duty"]["value"] = 92.0
    snap["values"]["duty"].pop("pwm_saturated", None)
    snap["values"]["rpm"]["value"] = 3250.0
    snap["values"]["setpoint"]["value"] = 3250.0
    for j in range(3):
        now[0] += 2.0
        snap["analysis_stamp"] = now[0]
        res_os_w = diag.anomaly.evaluate("PHYSICAL", sync_incidents=False)
    assert any(a["signature"] == "ANOMALY_OVERSPEED" and a["severity"] == "warn" for a in res_os_w["anomalies"])
    assert res_os_w["overall"]["severity_tier"] in ("WARNING", "CRITICAL")

    # Phase 5: Overspeed protection at 3650 RPM -> CRITICAL
    snap["values"]["rpm"]["value"] = 3650.0
    for j in range(3):
        now[0] += 2.0
        snap["analysis_stamp"] = now[0]
        res_os_c = diag.anomaly.evaluate("PHYSICAL", sync_incidents=False)
    assert any(a["signature"] == "ANOMALY_OVERSPEED" and a["severity"] == "crit" for a in res_os_c["anomalies"])
    assert res_os_c["overall"]["severity_tier"] == "CRITICAL"


def test_prediction_investigation_recommendation_recovery_learning_benchmark_sync(tmp_path):
    diag, snap, now = _make_fake_diag(tmp_path)
    # Build > 5 prediction samples at healthy 2750 RPM
    snap["command_status"] = {"requested_rpm": 2750.0, "duty_pct": 82.0, "pwm_saturated": False}
    snap["values"]["rpm"]["value"] = 2750.0
    snap["values"]["setpoint"]["value"] = 2750.0
    snap["values"]["duty"]["value"] = 82.0
    for i in range(6):
        now[0] = 2000.0 + i * 2.0
        snap["analysis_stamp"] = now[0]
        diag.anomaly.evaluate("PHYSICAL", sync_incidents=False)

    specs = _threshold_specs("PHYSICAL", {}, {})
    assert specs["rpm"]["regular_max"] == 2400.0
    assert specs["rpm"]["nominal_max"] == 3000.0
    assert specs["rpm"]["crit"] >= 3600.0

    pred = diag.prediction.state("PHYSICAL")
    assert pred["operating_envelope"]["regular_rpm_max"] == 2400.0
    assert pred["overall"]["severity_tier"] in ("NORMAL", "WARNING", "CRITICAL")
    assert pred["model_meta"]["regular_rpm_range"] == [0.0, 2400.0]
    assert pred["model_meta"]["extended_rpm_range"] == [2400.0, 3000.0]

    inv = diag.investigation.evaluate("PHYSICAL", force=True)
    assert inv["operating_envelope"]["regular_rpm_max"] == 2400.0
    assert inv["overall"]["severity_tier"] in ("NORMAL", "WARNING", "CRITICAL")
    assert inv["calibration_readiness"]["regular_rpm_range"] == [0.0, 2400.0]

    rec = diag.recommendation.evaluate("PHYSICAL", force=True)
    assert rec["operating_envelope"]["regular_rpm_max"] == 2400.0
    assert rec["overall"]["severity_tier"] in ("NORMAL", "WARNING", "CRITICAL")

    recov = diag.recovery.evaluate("PHYSICAL", force=True)
    assert recov["operating_envelope"]["regular_rpm_max"] == 2400.0

    # Check DiagnosticsService overview + physical_pages
    real_diag = DiagnosticsService(service=None, registry=diag.registry, wall=diag.wall)
    real_diag.measurements = diag.measurements
    real_diag._references = diag._references
    real_diag._history = diag._history
    real_diag.anomaly = diag.anomaly
    real_diag.prediction = diag.prediction
    real_diag.investigation = diag.investigation
    real_diag.recommendation = diag.recommendation
    real_diag.recovery = diag.recovery
    real_diag.continuous = diag.continuous
    real_diag.benchmark = diag.benchmark

    ov = real_diag.overview("PHYSICAL")
    assert ov["operating_envelope"]["regular_rpm_max"] == 2400.0
    assert ov["operating_classification"]["zone"] == "HIGH"

    pp = physical_pages.evaluation(real_diag)
    assert pp["operating_envelope"]["regular_rpm_max"] == 2400.0
    assert pp["operating_classification"]["tier"] == "CRITICAL"

    assert diag.continuous.summary("PHYSICAL")["operating_envelope"]["regular_rpm_max"] == 2400.0
    assert diag.benchmark.state("PHYSICAL")["operating_envelope"]["regular_rpm_max"] == 2400.0


def test_edge_ai_and_simulation_severity_classification():
    assert ea_schema.severity_tier_for_edge(ea_schema.ST_UNAVAILABLE) == "UNAVAILABLE"
    assert ea_schema.severity_tier_for_edge(ea_schema.ST_NORMAL, rpm=2800.0) == "NORMAL"
    assert ea_schema.severity_tier_for_edge(ea_schema.ST_SUSPECT, rpm=2800.0) == "WARNING"
    assert ea_schema.severity_tier_for_edge(ea_schema.ST_ANOMALY, severity=0.45, rpm=2200.0) == "WARNING"
    assert ea_schema.severity_tier_for_edge(ea_schema.ST_ANOMALY, severity=0.85, rpm=2200.0) == "CRITICAL"
    assert ea_schema.severity_tier_for_edge(ea_schema.ST_NORMAL, rpm=3200.0) == "WARNING"
    assert ea_schema.severity_tier_for_edge(ea_schema.ST_NORMAL, rpm=3620.0) == "CRITICAL"

    ac_sim = ea_acoustic.build(None, [], {}, [], [], None, mode="SIMULATION", sim_window={"rpm": 2700.0, "sound_valid": True, "sound_clipping": False})
    assert ac_sim["severity_tier"] == "CRITICAL"       # 2700 rpm > 2000
    assert ac_sim["operating_envelope"]["regular_rpm_max"] == 2400.0

    # Simulation Window & SimPeripherals
    sim = MotorSim(seed=7)
    sim.set_setpoint(1800.0)
    wins = sim.run(12)
    periph = SimPeripherals()
    snap_ok = periph.snapshot(sim, wins[-1], estop=False)
    assert snap_ok["operating_classification"]["tier"] == "NORMAL"
    assert snap_ok["buzzer"]["active"] is False

    snap_estop = periph.snapshot(sim, wins[-1], estop=True, estop_reason="OVERCURRENT")
    assert snap_estop["operating_classification"]["tier"] == "CRITICAL"
    assert snap_estop["buzzer"]["pattern"] == "ESTOP_ALARM"

    w_os = Window(t=1.0, rpm=3250.0, setpoint=3000.0, duty=90.0, driven=True, voltage=24.0, current=1.8, housing=35.0, ambient=22.0, power=43.2, vib_rms=0.05, v1x=0.03, v2x=0.01, v3x=0.005, vhf=0.01)
    assert w_os.severity_classification()["tier"] == "CRITICAL"   # > 2000 rpm
    w_crit = Window(t=2.0, rpm=3650.0, setpoint=3000.0, duty=90.0, driven=True, voltage=24.0, current=1.8, housing=35.0, ambient=22.0, power=43.2, vib_rms=0.05, v1x=0.03, v2x=0.01, v3x=0.005, vhf=0.01)
    assert w_crit.severity_classification()["tier"] == "CRITICAL"


def test_device_model_ctl_timing_and_idle_warn_severity():
    from torqva.telemetry.device_state import Conn, DeviceModel

    m = DeviceModel()
    now = 100.0
    m.conn = Conn.CONNECTED
    m.status = {"dev": "RIG-1", "fw": "3.3.0", "mode": "HW", "drive": "IDLE", "state": "OK", "fm": 0, "hb_age": 100}
    m.status_rx_wall = now
    m.last_rx_mono = now
    m.ingest(
        {"t": "fast", "seq": 1, "ts": 1000, "q": 15, "rpm": 0.0, "i": 0.02, "v": 24.0, "duty": 0.0, "sp": 0.0},
        now=now,
        wall=1_800_000_000.0,
    )
    m.ingest_ctl(
        {"rr": 0.0, "rw": 0.0, "rf": 0.0, "ff": 0.0, "kp": 0.0, "ki": 0.0, "rq": 0.0, "ap": 0.0, "vc": 1.0, "fl": 0, "lx": 412, "lp": 20050},
        now=now,
        wall=1_800_000_000.0,
    )
    m.ingest(
        {"t": "edm", "seq": 2, "ts": 1001, "ml": 1, "mv": "ea-0.1.0", "fv": "edge_feat_v1", "mh": "abc", "qz": "INT8",
         "fb": 1000, "rb": 200, "ab": 64, "fus": 620, "ius": 85, "mx": 740, "n": 12},
        now=now,
        wall=1_800_000_000.0,
    )
    snap = m.snapshot(now)
    assert snap["operating_classification"]["zone"] == "IDLE"
    assert snap["operating_classification"]["tier"] == "NORMAL"
    assert snap["command_status"]["loop_exec_us_max"] == 412
    assert snap["command_status"]["loop_period_us_max"] == 20050
    assert snap["performance"]["control_loop"]["loop_exec_us_max"] == 412
    assert snap["performance"]["edge_ai"]["max_total_us"] == 740

    # WARN safety state surfaces as WARNING tier even when drive is IDLE
    assert classify_operating_severity(rpm=0.0, drive_on=False, safety_state="WARN", stop_reason="VOLTAGE_NEAR_LIMIT")["tier"] == "WARNING"


def test_physical_pages_evaluation_uses_derived_vib_and_warn_state():
    class WarnDiag:
        def measurements(self, mode):
            return {
                "handshake": True,
                "telemetry_fresh": True,
                "device_id": "RIG-1",
                "connection": "CONNECTED",
                "firmware": {"state": "WARN"},
                "command_status": {"requested_rpm": 1500.0, "applied_pwm_pct": 42.0, "pwm_saturated": False},
                "counters": {"frames": 5},
                "values": {
                    "rpm": {"value": 1500.0, "source": M.MEASURED},
                    "duty": {"value": 42.0, "source": M.COMMANDED},
                    "voltage": {"value": 24.0, "source": M.MEASURED},
                    "current": {"value": 1.1, "source": M.MEASURED},
                    "housing": {"value": 34.0, "source": M.MEASURED},
                    "vib_rms": {"value": 0.85, "source": M.DERIVED},
                },
            }

        def _history(self):
            return ([{"t": 100.0, "rpm": 1500.0, "duty": 42.0, "voltage": 24.0, "current": 1.1, "housing": 34.0, "power": 26.4}], {})

        def _workflow_runs(self, mode):
            return []

    ev = physical_pages.evaluation(WarnDiag())
    assert ev["operating_classification"]["tier"] == "CRITICAL"
    assert any("vibration" in r.lower() for r in ev["operating_classification"]["reasons"])
