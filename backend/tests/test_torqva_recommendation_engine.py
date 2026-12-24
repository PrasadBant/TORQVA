"""Tests for Page 4 — Action Recommendations & Intervention Engine (backend).

Covers dynamic multi-layer evidence generation (normal, disconnected, missing RPM,
mechanical couple, weak thermal calibration), deterministic ranking & weight sensitivity,
Page 3 What-If contract reuse, operator decisions, recommendation versioning,
actual intervention execution states, restart persistence, Page 6 handover contract,
passive hardware safety (zero bridge writes), cross-mode isolation, Page 1 integration,
and Page 4 Copilot grounding.
"""
from __future__ import annotations

import collections
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from torqva.intelligence.copilot import Copilot  # noqa: E402
from torqva.intelligence.diagnostics import DiagnosticsService  # noqa: E402
from torqva.intelligence.incidents import IncidentRegistry  # noqa: E402
from torqva.intelligence.recommendation import (  # noqa: E402
    CONTRACT_PAGE6,
    CONTRACT_WHATIF,
    RANK_WEIGHTS,
    RecommendationEngine,
    RecommendationError,
)


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def reading(value, valid=True, at=None, stale=False, origin="device_measurement"):
    return {"value": value if valid else None, "valid": valid, "stale": stale, "origin": origin, "received_unix": at}


class _FakeModel:
    def __init__(self):
        self.history = collections.deque(maxlen=3600)
        self.accel_history = collections.deque(maxlen=1800)
        self.status = {"state": "OK", "reason": "", "drive": "IDLE", "dev": "FIXTURE-1", "fw": "fixture"}


class FakeBridge:
    def __init__(self, clock):
        self.clock = clock
        self.model = _FakeModel()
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

    def _send_line(self, *a, **k):
        self.writes += 1
        raise AssertionError("Page 4 must never write to the device")

    send_command = request_command = request_wifi_scan = request_ota = _send_line

    def command_list(self):
        return []

    def fill(self, seconds, rpm=0.0, duty=0.0, volt=24.0, cur=0.5, housing=None, hz=10):
        t0 = self.clock() - seconds
        for n in range(int(seconds * hz) + 1):
            t = t0 + n / hz
            h = housing(t - t0) if callable(housing) else housing
            self.model.history.append({
                "t": t, "rpm": rpm, "current": cur, "voltage": volt,
                "power": None if volt is None or cur is None else volt * cur,
                "duty": duty, "setpoint": 0.0, "housing": h,
            })
        now = self.clock()
        self.values = {
            "rpm": reading(rpm, rpm is not None, now),
            "current": reading(cur, cur is not None, now),
            "voltage": reading(volt, volt is not None, now),
            "housing": reading(housing(seconds) if callable(housing) else housing, housing is not None, now),
            "acceleration": reading(0.02, True, now),
            "duty": {"value": duty, "valid": True, "origin": "commanded", "received_unix": now},
        }


class _DummySvc:
    def __init__(self, clock):
        self.bridge = FakeBridge(clock)
        self.orch = None
        self.running = False
        self.references = None

    def telemetry(self, n=1):
        return []

    def state(self):
        return {}


def _make_diag(tmp_path=None):
    clock = Clock(1_800_000_000.0)
    svc = _DummySvc(clock)
    inc_p = (tmp_path / "inc.json") if tmp_path else None
    diag = DiagnosticsService(svc, IncidentRegistry(inc_p, wall=clock), wall=clock)
    if tmp_path:
        diag.recommendation = RecommendationEngine(diag, wall=clock, store_path=tmp_path / "rec.json")
    return clock, svc, diag


def test_normal_and_disconnected_scenarios_never_fabricate_faults():
    clock, svc, diag = _make_diag()
    # 1. Offline / disconnected physical device
    svc.bridge.handshake = False
    offline = diag.recommendation.refresh("PHYSICAL")
    assert offline["online"] is False
    assert offline["overall"]["state"] == "WAITING_FOR_TELEMETRY"
    keys_off = [r["key"] for r in offline["recommendations"]]
    assert keys_off == ["restore_communication"]
    assert svc.bridge.writes == 0

    # 2. Online normal healthy physical operation
    svc.bridge.handshake = True
    svc.bridge.fresh = True
    svc.bridge.fill(40, rpm=1500.0, duty=40.0, volt=24.0, cur=0.8, housing=30.0, hz=2)
    clock.t += 2.0
    diag.observe("PHYSICAL")
    norm = diag.recommendation.refresh("PHYSICAL")
    assert norm["online"] is True
    assert any(r["key"] == "continue_monitoring" for r in norm["recommendations"])
    assert not any(r["key"] in ("inspect_mechanical_resistance", "inspect_missing_sensors") for r in norm["recommendations"])
    assert svc.bridge.writes == 0


def test_missing_rpm_sensor_recommends_hall_inspection_without_fabricating_speed():
    clock, svc, diag = _make_diag()
    svc.bridge.fill(30, rpm=1500.0, duty=40.0, volt=24.0, cur=0.9, housing=32.0, hz=2)
    clock.t += 2.0
    now = clock()
    # Inject RPM dropout while current and voltage remain MEASURED
    svc.bridge.values["rpm"] = reading(None, valid=False, at=now)
    diag.observe("PHYSICAL")

    st = diag.recommendation.refresh("PHYSICAL")
    top_keys = [r["key"] for r in st["recommendations"]]
    assert "inspect_missing_sensors" in top_keys
    rec = next(r for r in st["recommendations"] if r["key"] == "inspect_missing_sensors")
    assert "Hall" in rec["title"]
    assert rec["signal_provenance"]["rpm"] == "UNAVAILABLE"
    assert rec["signal_provenance"]["current"] == "MEASURED"
    assert rec["model_applicability"] == "SUPPORTED_INSPECTION"
    assert svc.bridge.writes == 0


def test_weak_thermal_calibration_limits_whatif_reliance_and_prioritizes_inspection(tmp_path):
    clock, svc, diag = _make_diag(tmp_path)
    # Ramp current and heating monotonically to create thermal rise + prediction horizon
    for idx in range(45):
        clock.t += 1.0
        temp = 35.0 + 0.38 * idx
        svc.bridge.model.history.append({
            "t": clock(), "rpm": 1480.0, "current": 3.4, "voltage": 24.0,
            "power": 81.6, "duty": 55.0, "setpoint": 1500.0, "housing": temp,
        })
    now = clock()
    svc.bridge.values = {
        "rpm": reading(1480.0, True, now),
        "current": reading(3.4, True, now),
        "voltage": reading(24.0, True, now),
        "housing": reading(51.8, True, now),
        "acceleration": reading(0.03, True, now),
        "duty": {"value": 55.0, "valid": True, "origin": "commanded", "received_unix": now},
    }
    diag.anomaly.evaluate("PHYSICAL", sync_incidents=True)
    diag.prediction.evaluate("PHYSICAL", horizon_s=60, force=True)

    # Inject weakly-calibrated empirical residual metrics into verified forecasts (simulating 9.1% thermal coverage)
    pst = diag.prediction._modes["PHYSICAL"]
    pst.forecasts.clear()
    for i in range(11):
        pst.forecasts.append({
            "forecast_id": f"PRED-PHY-HIST-{i:02d}",
            "signal": "housing",
            "unit": "°C",
            "verification_status": "verified",
            "verified_rows": [{"abs_error": 0.435, "error": 0.435, "persistence_abs_error": 1.213, "covered": (i == 0), "lo": 50.0, "hi": 50.6}],
        })

    rs = diag.recommendation.refresh("PHYSICAL")
    assert rs["calibration"]["calibration_insufficient"] is True
    assert rs["calibration"]["observed_thermal_coverage"] == pytest.approx(1.0 / 11.0, abs=0.01)
    assert rs["whatif_comparison"]["contract"] == CONTRACT_WHATIF

    # Verify weak calibration keeps supported cooling inspection ranked cleanly above uncalibrated hypothetical adjustments
    by_key = {r["key"]: r for r in rs["recommendations"]}
    assert "inspect_cooling_thermal" in by_key
    cool = by_key["inspect_cooling_thermal"]
    assert cool["execution_eligibility"] == "PASSIVE_SAFE"
    hyp = by_key.get("hypothetical_reduce_demand")
    if hyp:
        assert hyp["execution_eligibility"] == "PHYSICAL_EXECUTION_NOT_VALIDATED"
        assert hyp["expected_benefit"]["calibrated"] is False
        assert cool["rank"] <= hyp["rank"]

    # Deterministic weight sensitivity check (±20% perturbation keeps cooling inspection ahead of unvalidated physical adjust)
    for k in RANK_WEIGHTS:
        orig = RANK_WEIGHTS[k]
        try:
            RANK_WEIGHTS[k] = round(orig * 1.2, 4)
            perturbed = diag.recommendation.refresh("PHYSICAL")
            p_map = {r["key"]: r for r in perturbed["recommendations"]}
            if "hypothetical_reduce_demand" in p_map:
                assert p_map["inspect_cooling_thermal"]["rank"] <= p_map["hypothetical_reduce_demand"]["rank"]
        finally:
            RANK_WEIGHTS[k] = orig
    assert svc.bridge.writes == 0


def test_decisions_versioning_restart_persistence_and_page6_handover(tmp_path):
    clock, svc, diag = _make_diag(tmp_path)
    svc.bridge.fill(35, rpm=1200.0, duty=55.0, volt=24.0, cur=3.3, housing=49.0, hz=2)
    clock.t += 2.0
    diag.observe("PHYSICAL")
    rs1 = diag.recommendation.refresh("PHYSICAL")
    rec1 = rs1["recommendations"][0]
    rid1 = rec1["recommendation_id"]

    # Idempotent accept
    dec1 = diag.recommendation.decide_recommendation("PHYSICAL", rid1, "accept", "olga", reason="Verified high temp", idempotency_key="dec-k1")
    dec_dup = diag.recommendation.decide_recommendation("PHYSICAL", rid1, "accept", "olga", reason="Duplicate click", idempotency_key="dec-k1")
    assert dec1["receipt"]["decision_id"] == dec_dup["receipt"]["decision_id"]
    assert dec1["recommendation"]["status"] == "accepted"
    assert svc.bridge.writes == 0

    # Record actual operator intervention -> builds page6-intervention-contract-v1
    iv_out = diag.recommendation.record_intervention(
        "PHYSICAL",
        "olga",
        category="cooling_maintenance",
        action_description="Cleared cooling vent obstruction and verified airflow",
        intended_result="Stabilize housing below 50 C",
        recommendation_id=rid1,
        observations="Dust accumulated at rear vents",
        idempotency_key="iv-k1",
    )
    iv = iv_out["intervention"]
    hc = iv_out["handover_contract"]
    assert iv["execution_state"] == "OPERATOR_REPORTED"
    assert hc["contract_version"] == CONTRACT_PAGE6
    assert hc["pre_intervention_window"]["sample_count"] > 0
    assert hc["learning_eligible"] is False
    assert svc.bridge.writes == 0

    # Physical mode forbids claiming fabricated EXECUTED device state on manual intervention
    with pytest.raises(RecommendationError) as exc_info:
        diag.recommendation.record_intervention(
            "PHYSICAL", "olga", category="operator_inspection",
            action_description="Pretend sent command", execution_state="EXECUTED",
        )
    assert exc_info.value.code == "PHYSICAL_EXECUTION_FORBIDDEN"

    # Cross-mode isolation check: SIMULATION cannot access PHYSICAL records
    with pytest.raises(RecommendationError):
        diag.recommendation.get_handover_contract("SIMULATION", iv["intervention_id"])

    # Trigger material evidence change (missing voltage sensor) -> updates version while preserving accepted decision receipt
    clock.t += 5.0
    svc.bridge.values["voltage"] = reading(None, valid=False, at=clock())
    diag.observe("PHYSICAL")
    diag.recommendation.refresh("PHYSICAL")

    # Restart persistence check with fresh RecommendationEngine on same store_path
    rec2 = RecommendationEngine(diag, wall=clock, store_path=tmp_path / "rec.json")
    hist = rec2.history("PHYSICAL")
    assert len(hist["decisions"]) == 1
    assert hist["decisions"][0]["decision_id"] == dec1["receipt"]["decision_id"]
    assert any(i["intervention_id"] == iv["intervention_id"] for i in hist["interventions"])
    reloaded_hc = rec2.get_handover_contract("PHYSICAL", iv["intervention_id"])
    assert reloaded_hc["contract_version"] == CONTRACT_PAGE6

    # Page 1 overview integration + Copilot grounding check
    ov = diag.overview("PHYSICAL")
    rec_finding = next(f for f in ov["findings"] if f["key"] == "recommendation")
    assert rec_finding["page"] == "interventions"
    assert rec_finding["source"] == "DERIVED"

    cop = Copilot(diag, Path(__file__).resolve().parents[2])
    ans = "".join(
        ev.get("text", "")
        for ev in cop.chat(
            mode="PHYSICAL",
            page="interventions",
            question="Why is this option ranked first and what limitations apply?",
            include=["measurements", "readiness", "findings"],
            selection={"kind": "recommendation", "recommendation_id": rid1},
            use_model=False,
        )
        if ev["type"] == "final"
    )
    assert "Action recommendations" in ans or "Calibration" in ans or "PASSIVE" in ans or "OPERATOR_REPORTED" in ans
    assert svc.bridge.writes == 0


def test_coupled_current_increase_and_rpm_drop_suggests_mechanical_inspection():
    clock, svc, diag = _make_diag()
    svc.bridge.fill(30, rpm=1800.0, duty=50.0, volt=24.0, cur=1.0, housing=32.0, hz=2)
    for _ in range(15):
        clock.t += 1.0
        now = clock()
        svc.bridge.model.history.append({
            "t": now, "rpm": 1800.0, "current": 1.0, "voltage": 24.0,
            "power": 24.0, "duty": 50.0, "setpoint": 1800.0, "housing": 32.0,
        })
        svc.bridge.values = {
            "rpm": reading(1800.0, True, now),
            "current": reading(1.0, True, now),
            "voltage": reading(24.0, True, now),
            "housing": reading(32.0, True, now),
            "acceleration": reading(0.02, True, now),
            "duty": {"value": 50.0, "valid": True, "origin": "commanded", "received_unix": now},
        }
        diag.observe("PHYSICAL")
    for _ in range(4):
        clock.t += 1.0
        svc.bridge.model.history.append({
            "t": clock(), "rpm": 950.0, "current": 3.4, "voltage": 24.0,
            "power": 81.6, "duty": 50.0, "setpoint": 1800.0, "housing": 34.0,
        })
        now = clock()
        svc.bridge.values = {
            "rpm": reading(950.0, True, now),
            "current": reading(3.4, True, now),
            "voltage": reading(24.0, True, now),
            "housing": reading(34.0, True, now),
            "acceleration": reading(0.18, True, now),
            "duty": {"value": 50.0, "valid": True, "origin": "commanded", "received_unix": now},
        }
        diag.observe("PHYSICAL")
    st = diag.recommendation.refresh("PHYSICAL")
    keys = [r["key"] for r in st["recommendations"]]
    assert "inspect_mechanical_resistance" in keys
    mech = next(r for r in st["recommendations"] if r["key"] == "inspect_mechanical_resistance")
    assert "suspected" in mech["explanation"].lower()
    assert "confirmed bearing failure" in mech["explanation"].lower()  # qualified explicitly as "not a confirmed bearing failure"
    assert svc.bridge.writes == 0


def test_http_routes_auth_and_simulation_integration():
    import hashlib
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from torqva.access.auth import TokenAuth
    from torqva.api.routes import create_router, install_error_handlers
    from torqva.service import SimulationService

    entries = [
        {"sha256": hashlib.sha256(b"v-tok").hexdigest(), "user": "vera", "role": "viewer"},
        {"sha256": hashlib.sha256(b"o-tok").hexdigest(), "user": "olga", "role": "operator"},
    ]
    svc = SimulationService()
    app = FastAPI()
    app.include_router(create_router(svc, TokenAuth(entries)))
    install_error_handlers(app)
    client = TestClient(app)
    vh = {"Authorization": "Bearer v-tok"}
    oh = {"Authorization": "Bearer o-tok"}

    try:
        # Start a faulted simulation scenario cleanly
        r_start = client.post("/api/torqva/simulation/start", json={"fault": "overload", "severity": 0.9, "inject_after_s": 5, "seed": 7, "setpoint_rpm": 1800}, headers=oh)
        assert r_start.status_code == 200
        client.post("/api/torqva/simulation/step", json={"seconds": 25}, headers=oh)
        client.post("/api/torqva/diagnostics/analyze?mode=SIMULATION", headers=vh)

        # Refresh recommendations via HTTP (viewer permitted, passive)
        r_ref = client.post("/api/torqva/recommendations/refresh?mode=SIMULATION", headers=vh)
        assert r_ref.status_code == 200
        body = r_ref.json()
        assert body["mode"] == "SIMULATION"
        assert len(body["recommendations"]) >= 1
        rec_id = body["recommendations"][0]["recommendation_id"]

        # What-If endpoint reuses page4-whatif-contract-v1
        r_wf = client.post("/api/torqva/recommendations/what-if?mode=SIMULATION", json={"target_rpm": 1200, "horizon_s": 60}, headers=vh)
        assert r_wf.status_code == 200 and r_wf.json()["contract"] == CONTRACT_WHATIF

        # Viewer forbidden from accepting or recording interventions (403)
        assert client.post(f"/api/torqva/recommendations/{rec_id}/decide?mode=SIMULATION", json={"action": "accept"}, headers=vh).status_code == 403
        assert client.post("/api/torqva/recommendations/interventions?mode=SIMULATION", json={"category": "operator_inspection", "action_description": "Check load"}, headers=vh).status_code == 403

        # Operator accept + record intervention -> builds page6-intervention-contract-v1
        r_acc = client.post(f"/api/torqva/recommendations/{rec_id}/decide?mode=SIMULATION", json={"action": "accept", "reason": "Confirmed high current"}, headers=oh)
        assert r_acc.status_code == 200 and r_acc.json()["recommendation"]["status"] == "accepted"

        r_iv = client.post("/api/torqva/recommendations/interventions?mode=SIMULATION", json={
            "category": "simulation_corrective_action",
            "action_description": "Verified simulated overload reduction",
            "recommendation_id": rec_id,
        }, headers=oh)
        assert r_iv.status_code == 200
        int_id = r_iv.json()["intervention"]["intervention_id"]
        r_hc = client.get(f"/api/torqva/recommendations/handover/{int_id}?mode=SIMULATION", headers=vh)
        assert r_hc.status_code == 200 and r_hc.json()["contract_version"] == CONTRACT_PAGE6
    finally:
        if svc.bridge.autoconnect is not None:
            svc.bridge.autoconnect.stop()


def _push_step(clock, svc, diag, *, rpm=1800.0, cur=1.0, volt=24.0, housing=32.0, duty=50.0, accel=0.02, valid_rpm=True, valid_housing=True, dt=1.0, steps=1):
    for _ in range(steps):
        clock.t += dt
        now = clock()
        svc.bridge.model.history.append({
            "t": now, "rpm": rpm if valid_rpm else None, "current": cur, "voltage": volt,
            "power": None if cur is None or volt is None else volt * cur,
            "duty": duty, "setpoint": 1800.0, "housing": housing if valid_housing else None,
        })
        svc.bridge.values = {
            "rpm": reading(rpm, valid_rpm, now),
            "current": reading(cur, True, now),
            "voltage": reading(volt, True, now),
            "housing": reading(housing, valid_housing, now),
            "acceleration": reading(accel, True, now),
            "duty": {"value": duty, "valid": True, "origin": "commanded", "received_unix": now},
        }
        diag.observe("PHYSICAL")


def test_electrical_supply_instability_and_thermal_forecast_gating(tmp_path):
    clock, svc, diag = _make_diag(tmp_path)
    _push_step(clock, svc, diag, rpm=1800.0, cur=1.1, volt=24.0, housing=32.0, steps=8)
    # Inject voltage drop outside nominal [20.5, 25.0] V band and verify supply inspection appears
    _push_step(clock, svc, diag, rpm=1750.0, cur=1.2, volt=19.2, housing=33.0, steps=4)
    st = diag.recommendation.refresh("PHYSICAL")
    keys = [r["key"] for r in st["recommendations"]]
    assert "inspect_electrical_supply" in keys
    sup = next(r for r in st["recommendations"] if r["key"] == "inspect_electrical_supply")
    assert sup["ranking_breakdown"]["forecast_reliability"]["score"] is None  # non-forecast option does not get penalized/padded by forecast weights
    assert "confirmed" not in sup["explanation"].lower() or "not a confirmed" in sup["explanation"].lower()

    # Now restore nominal voltage and verify sensor/condition shift + thermal ramp
    for i in range(18):
        _push_step(clock, svc, diag, rpm=1800.0, cur=1.3, volt=24.0, housing=34.0 + i * 1.4, steps=1)
    st_th = diag.recommendation.refresh("PHYSICAL")
    assert st_th["investigation_context"]["contract"] == "page5-investigation-evidence-v1"
    assert st_th["investigation_context"]["suspected_only"] is True
    assert svc.bridge.writes == 0


def test_sensor_dropout_recovery_stale_and_recurring_contradictions(tmp_path):
    clock, svc, diag = _make_diag(tmp_path)
    _push_step(clock, svc, diag, rpm=1800.0, cur=1.0, volt=24.0, housing=32.0, steps=8)
    # 1. Sensor dropout on RPM
    _push_step(clock, svc, diag, rpm=0.0, cur=1.4, volt=24.0, housing=33.5, valid_rpm=False, steps=3)
    st_drop = diag.recommendation.refresh("PHYSICAL")
    drop_keys = [r["key"] for r in st_drop["recommendations"]]
    assert "inspect_missing_sensors" in drop_keys
    # Missing RPM recovers automatically
    _push_step(clock, svc, diag, rpm=1800.0, cur=1.0, volt=24.0, housing=32.2, valid_rpm=True, steps=8)
    st_rec = diag.recommendation.refresh("PHYSICAL")
    rec_top = st_rec["recommendations"][0]["key"]
    assert rec_top != "inspect_missing_sensors"

    # 2. Stale telemetry warning triggers offline/staleness recovery check
    svc.bridge.fresh = False
    st_stale = diag.recommendation.refresh("PHYSICAL")
    assert st_stale["online"] is False
    assert any(r["key"] == "restore_communication" for r in st_stale["recommendations"])
    svc.bridge.fresh = True

    # 3. Contradictory + recurring evidence triggers deeper evidence collection / Page 5 handoff
    diag.registry.signal("PHYSICAL", "sig:cur_rec_1", title="Prior recurring current anomaly", summary="fixture", severity="WARN", evidence={"rule": "cur", "signal": "current", "key": "cur1"})
    diag.registry.signal("PHYSICAL", "sig:thm_rec_2", title="Second recurring thermal warning", summary="fixture", severity="WARN", evidence={"rule": "thm", "signal": "housing", "key": "thm2"})
    _push_step(clock, svc, diag, rpm=900.0, cur=3.3, volt=24.0, housing=36.0, valid_housing=False, steps=4)
    st_mix = diag.recommendation.refresh("PHYSICAL")
    keys_mix = [r["key"] for r in st_mix["recommendations"]]
    assert "collect_diagnostic_evidence" in keys_mix
    ev_rec = next(r for r in st_mix["recommendations"] if r["key"] == "collect_diagnostic_evidence")
    assert st_mix["investigation_context"]["contract"] == "page5-investigation-evidence-v1"
    assert ev_rec["investigation_handoff"]["suspected_only"] is True
    assert ev_rec["investigation_handoff"]["contradicting_observations"]


def test_missing_history_neutral_exclusion_vs_historical_precedent(tmp_path):
    clock, svc, diag = _make_diag(tmp_path)
    _push_step(clock, svc, diag, rpm=1800.0, cur=1.0, volt=24.0, housing=32.0, steps=8)
    _push_step(clock, svc, diag, rpm=950.0, cur=3.4, volt=24.0, housing=35.0, accel=0.2, steps=4)

    # Zero prior interventions -> historical_support must be None (neither penalized at 0 nor biased)
    st0 = diag.recommendation.refresh("PHYSICAL")
    mech0 = next(r for r in st0["recommendations"] if r["key"] == "inspect_mechanical_resistance")
    assert mech0["ranking_breakdown"]["historical_support"]["score"] is None
    assert "expected_improvement" in mech0["ranking_breakdown"]

    # Record a verified recovered intervention matching mechanical_inspection -> historical_support becomes numeric > 0.5
    iv_res = diag.recommendation.record_intervention(
        "PHYSICAL",
        "engineer",
        category="mechanical_inspection",
        action_description="Cleared coupling friction on fixture",
        recommendation_id=mech0["recommendation_id"],
    )
    iv = iv_res["intervention"]
    assert iv["execution_state"] == "OPERATOR_REPORTED"
    st_m = diag.recommendation._modes["PHYSICAL"]
    for row in st_m.interventions:
        if row["intervention_id"] == iv["intervention_id"]:
            row["referenced_recovery_verdict"] = "RECOVERED"
    diag.recommendation._flush()

    st1 = diag.recommendation.refresh("PHYSICAL")
    mech1 = next(r for r in st1["recommendations"] if r["key"] == "inspect_mechanical_resistance")
    hs = mech1["ranking_breakdown"]["historical_support"]["score"]
    assert isinstance(hs, float) and hs > 0.5


def test_whatif_initial_condition_drift_invalidation_and_corrupt_store_recovery(tmp_path):
    clock, svc, diag = _make_diag(tmp_path)
    _push_step(clock, svc, diag, rpm=1800.0, cur=1.0, volt=24.0, housing=32.0, steps=10)
    wf1 = diag.recommendation.evaluate_what_if("PHYSICAL", target_rpm=1200.0, horizon_s=60)
    assert wf1["available"] is True
    # Drift >= 150 RPM should invalidate previous cache entry on refresh
    _push_step(clock, svc, diag, rpm=1500.0, cur=2.5, volt=24.0, housing=35.5, steps=4)
    st = diag.recommendation.refresh("PHYSICAL")
    hyp = next((r for r in st["recommendations"] if r["key"] == "hypothetical_adjustment"), None)
    if hyp:
        assert hyp["ranking_breakdown"]["practical_feasibility"]["score"] is None  # physical feasibility not proven

    # Corrupt store quarantine check (with_suffix(".corrupt") -> corrupt_rec.corrupt)
    corrupt_path = tmp_path / "corrupt_rec.json"
    corrupt_path.write_text("{bad json", encoding="utf-8")
    rec_reloaded = RecommendationEngine(diag, wall=clock, store_path=corrupt_path)
    st_clean = rec_reloaded.state("PHYSICAL")
    assert st_clean["mode"] == "PHYSICAL"
    assert (tmp_path / "corrupt_rec.corrupt").exists()


def test_multi_scenario_sensitivity_and_page6_state_rules(tmp_path):
    clock, svc, diag = _make_diag(tmp_path)
    assert abs(sum(RANK_WEIGHTS.values()) - 1.0) < 1e-9

    # Test sensitivity to +-20% weight perturbation across 3 distinct regimes
    regimes = [
        dict(rpm=920.0, cur=3.5, volt=24.0, housing=36.0, accel=0.22),
        dict(rpm=1750.0, cur=1.2, volt=19.2, housing=33.0, accel=0.03),
        dict(rpm=1800.0, cur=1.3, volt=24.0, housing=52.0, accel=0.03),
    ]
    for reg in regimes:
        _push_step(clock, svc, diag, rpm=1800.0, cur=1.0, volt=24.0, housing=32.0, steps=6)
        _push_step(clock, svc, diag, steps=4, **reg)
        st_r = diag.recommendation.refresh("PHYSICAL")
        recs = st_r["recommendations"]
        assert len(recs) >= 2
        top_key = recs[0]["key"]
        for crit in RANK_WEIGHTS:
            for mult in (0.8, 1.2):
                mod_w = {k: (w * mult if k == crit else w) for k, w in RANK_WEIGHTS.items()}
                rescaled = []
                for rec in recs:
                    bd = rec["ranking_breakdown"]
                    num_w = sum(mod_w[k] * bd[k]["score"] for k in mod_w if bd[k]["score"] is not None)
                    den_w = sum(mod_w[k] for k in mod_w if bd[k]["score"] is not None)
                    base = (num_w / den_w) if den_w > 0 else 0.0
                    rescaled.append((round(base + float(rec.get("tier_adjustment") or 0.0), 4), rec["key"]))
                rescaled.sort(key=lambda x: (-x[0], x[1]))
                assert rescaled[0][1] in ({top_key} | set(recs[0].get("comparable_with") or []))

    # Physical mode must forbid COMMAND_SENT or EXECUTED autonomy claims
    with pytest.raises(RecommendationError):
        diag.recommendation.record_intervention(
            "PHYSICAL",
            "engineer",
            category="speed_reduction_advice",
            action_description="Must fail in physical mode",
            execution_state="EXECUTED",
        )


def test_copilot_interventions_compact_context_and_claims(tmp_path):
    from torqva.intelligence.copilot import claims
    clock, svc, diag = _make_diag(tmp_path)
    _push_step(clock, svc, diag, rpm=1800.0, cur=1.0, volt=24.0, housing=32.0, steps=8)
    _push_step(clock, svc, diag, rpm=950.0, cur=3.4, volt=24.0, housing=34.0, steps=4)
    diag.recommendation.refresh("PHYSICAL")

    import json
    from torqva.intelligence.copilot import build_context
    ctx, chips = build_context(
        diag, "PHYSICAL", "interventions",
        ("condition", "measurements", "readiness", "findings"),
        selection={"kind": "decision_matrix_cell", "row": "Mechanical resistance", "column": "Evidence", "value": 0.85},
    )
    raw = json.dumps(ctx, ensure_ascii=False, default=str)
    assert len(raw.encode("utf-8")) < 3500
    assert ctx["recommendation"]["selected_cell"]["row"] == "Mechanical resistance"
    assert any(c["key"] == "recommendation" for c in chips)

    # Claim checks reject overstatement of unproven recovery or autonomous physical execution
    bad1 = claims("This confirms recovery and proves motor recovery immediately.", "ANOMALOUS_OBSERVED", "PHYSICAL", rec_ctx=ctx["recommendation"])
    assert "unverified recovery proof claim" in bad1
    bad2 = claims("The command was executed directly on the physical motor.", "ANOMALOUS_OBSERVED", "PHYSICAL", rec_ctx=ctx["recommendation"])
    assert "autonomous physical actuation claim" in bad2


def test_synthetic_recommendation_quality_benchmark(tmp_path):
    """Independent 8-scenario engineering quality benchmark checking coverage, unsupported claims, duplicates, and abstention."""
    clock, svc, diag = _make_diag(tmp_path)
    cases = [
        ("offline", dict(handshake=False, fresh=True, expect_any={"restore_communication"})),
        ("normal", dict(rpm=1800.0, cur=1.0, volt=24.0, housing=32.0, accel=0.02, expect_any={"continue_monitoring"})),
        ("stale", dict(rpm=1800.0, cur=1.0, volt=24.0, housing=32.0, fresh=False, expect_any={"restore_communication", "collect_diagnostic_evidence"})),
        ("missing_rpm", dict(rpm=0.0, cur=1.3, volt=24.0, housing=33.0, valid_rpm=False, expect_any={"inspect_missing_sensors"})),
        ("missing_housing", dict(rpm=1800.0, cur=1.2, volt=24.0, housing=0.0, valid_housing=False, expect_any={"inspect_missing_sensors"})),
        ("mech_couple", dict(rpm=920.0, cur=3.5, volt=24.0, housing=36.0, accel=0.22, expect_any={"inspect_mechanical_resistance"})),
        ("undervoltage", dict(rpm=1650.0, cur=1.4, volt=18.8, housing=33.0, expect_any={"inspect_electrical_supply"})),
        ("overvoltage", dict(rpm=1900.0, cur=1.2, volt=26.2, housing=33.0, expect_any={"inspect_electrical_supply"})),
    ]
    matched = 0
    unsupported = 0
    duplicates = 0
    for _, spec in cases:
        svc.bridge.handshake = spec.get("handshake", True)
        svc.bridge.fresh = spec.get("fresh", True)
        if spec.get("handshake", True):
            _push_step(clock, svc, diag, rpm=1800.0, cur=1.0, volt=24.0, housing=32.0, steps=6)
            _push_step(
                clock, svc, diag,
                rpm=spec.get("rpm", 1800.0), cur=spec.get("cur", 1.0), volt=spec.get("volt", 24.0),
                housing=spec.get("housing", 32.0), accel=spec.get("accel", 0.02),
                valid_rpm=spec.get("valid_rpm", True), valid_housing=spec.get("valid_housing", True),
                steps=4,
            )
        st = diag.recommendation.refresh("PHYSICAL")
        recs = st["recommendations"]
        keys = [r["key"] for r in recs]
        if len(keys) != len(set(keys)):
            duplicates += 1
        if any(r.get("execution_eligibility") == "SIMULATION_ONLY_EXECUTION" for r in recs):
            unsupported += 1
        if set(keys) & spec["expect_any"]:
            matched += 1
    assert matched == len(cases)
    assert unsupported == 0
    assert duplicates == 0
    assert svc.bridge.writes == 0


def test_fifo_vibration_acoustic_context_and_calibration_readiness(tmp_path):
    """Verify 400 Hz FIFO vib_rms + vib_o1 distinction, non-triggering dBFS audio context, and Page 7 calibration_readiness."""
    clock, svc, diag = _make_diag(tmp_path)
    _push_step(clock, svc, diag, rpm=1800.0, cur=1.0, volt=24.0, housing=32.0, steps=10)

    # 1. Acoustic shift alone under healthy electrical/speed/vibration must NOT trigger mechanical inspection
    now = clock()
    svc.bridge.values["sound_dbfs"] = reading(-25.0, True, now)
    svc.bridge.values["sound_dom_freq"] = reading(220.0, True, now)
    orig_anom = diag.anomaly.state
    diag.anomaly.state = lambda m: {
        **orig_anom(m),
        "anomalies": [{"id": "AN-AUD-1", "signal": "sound_dbfs", "signature": "ACOUSTIC_SHIFT", "severity": "info", "lifecycle": "newly_detected"}],
        "signals": {**((orig_anom(m) or {}).get("signals") or {}), "sound_dbfs": {"robust_z": 5.0}},
    }
    st_aud = diag.recommendation.refresh("PHYSICAL")
    assert "inspect_mechanical_resistance" not in [r["key"] for r in st_aud["recommendations"]]
    diag.anomaly.state = orig_anom

    # 2. Coupled drag with live 400 Hz FIFO vib_rms + vib_o1 + uncalibrated sound_dbfs
    _push_step(clock, svc, diag, rpm=940.0, cur=3.45, volt=24.0, housing=34.0, accel=0.05, steps=5)
    clock.t += 1.0
    now = clock()
    svc.bridge.values["vib_rms"] = reading(0.24, True, now)
    svc.bridge.values["vib_o1"] = reading(0.18, True, now)
    svc.bridge.values["sound_dbfs"] = reading(-24.5, True, now)
    svc.bridge.values["sound_dom_freq"] = reading(185.0, True, now)
    diag.observe("PHYSICAL")
    orig_anom2 = diag.anomaly.state
    diag.anomaly.state = lambda m: {
        **orig_anom2(m),
        "anomalies": [
            {"id": "AN-MECH-1", "signal": "vib_rms", "signature": "ELECTRO_MECH_COUPLE", "severity": "warn", "lifecycle": "persisting"},
            {"id": "AN-AUD-2", "signal": "sound_dbfs", "signature": "ACOUSTIC_SHIFT", "severity": "info", "lifecycle": "persisting"},
        ],
        "signals": {
            **((orig_anom2(m) or {}).get("signals") or {}),
            "vib_rms": {"robust_z": 4.2},
            "sound_dbfs": {"robust_z": 4.5},
        },
    }
    st = diag.recommendation.refresh("PHYSICAL")
    mech = next(r for r in st["recommendations"] if r["key"] == "inspect_mechanical_resistance")
    assert "400 Hz" in mech["explanation"]
    assert any("400 Hz ADXL345 FIFO vibration RMS" in s for s in mech["supporting_evidence"])
    assert any("1x=0.18 g" in s for s in mech["supporting_evidence"])
    assert any("uncalibrated" in s and "not a standalone action trigger" in s for s in mech["supporting_evidence"])
    assert mech["signal_provenance"].get("vib_rms") == "DERIVED"

    # Calibration readiness metadata is exposed in both payload and engine_meta; expected_benefit stays hypothetical/uncalibrated
    for container in (st["calibration_readiness"], st["engine_meta"]["calibration_readiness"]):
        assert container["page7_family"] == "recommendation_outcomes"
        assert container["ready"] is False
        assert container["expected_benefit_hypothetical_only"] is True
        assert container["expected_benefit_calibrated"] is False
        assert "VERIFIED_PHYSICAL" in container["reason"]
    for rec in st["recommendations"]:
        eb = rec.get("expected_benefit")
        if eb is not None:
            assert eb["hypothetical_only"] is True
            assert eb["calibrated"] is False
    assert svc.bridge.writes == 0


def _cmd(cid, action, state, **params):
    return {"id": cid, "action": action, "params": params, "requested_by": "olga", "state": state, "reasons": [], "created_unix": 1_800_000_000.0, "ack_reason": "", "notes": []}


def test_device_command_receipt_state_comes_from_the_bridge_not_the_caller():
    """A corrective action that was sent as a device command is linked by id. The record takes its execution state and provenance from the bridge's
    own record: a forged id is refused, a simulation record cannot link a device command, and an acknowledgement is never promoted to EXECUTED."""
    clock, svc, diag = _make_diag()
    svc.bridge.fill(20, rpm=1480.0, duty=55.0, volt=24.0, cur=2.0, housing=40.0, hz=2)
    clock.t += 2.0
    diag.observe("PHYSICAL")
    commands = [_cmd(7, "SET_SPEED", "ACKNOWLEDGED", rpm=1000), _cmd(8, "SET_OPMODE", "EXECUTED", mode="EXTENDED")]
    svc.bridge.command_list = lambda: list(commands)
    rec = diag.recommendation

    # a command id the bridge never issued
    with pytest.raises(RecommendationError) as e:
        rec.record_intervention("PHYSICAL", "olga", category="manual_operating_adjustment", action_description="Reduce speed to 1000 rpm", command_id=999)
    assert e.value.code == "BAD_COMMAND"
    # a command that is not a motion command
    with pytest.raises(RecommendationError) as e:
        rec.record_intervention("PHYSICAL", "olga", category="manual_operating_adjustment", action_description="Reduce speed to 1000 rpm", command_id=8)
    assert e.value.code == "BAD_COMMAND_ACTION"
    # a simulation record never links a device command
    with pytest.raises(RecommendationError) as e:
        rec.record_intervention("SIMULATION", "olga", category="simulation_corrective_action", action_description="Reduce speed to 1000 rpm", command_id=7)
    assert e.value.code == "COMMAND_MODE_MISMATCH"

    # a valid id: the caller's own claim of EXECUTED is ignored, the bridge says ACKNOWLEDGED
    out = rec.record_intervention("PHYSICAL", "olga", category="manual_operating_adjustment", action_description="Reduce speed to 1000 rpm",
                                  execution_state="EXECUTED", command_id=7)
    iv = out["intervention"]
    assert iv["execution_state"] == "ACKNOWLEDGED"
    assert iv["execution_provenance"] == "DEVICE_COMMAND"
    assert iv["command_id"] == 7 and iv["command_action"] == "SET_SPEED" and iv["command_params"] == {"rpm": 1000}
    assert out["handover_contract"]["command_id"] == 7
    assert out["handover_contract"]["learning_eligible"] is False

    # the bridge later reports the outcome: the stored record follows it, in both directions, and a timeout is never shown as executed
    commands[0] = _cmd(7, "SET_SPEED", "EXECUTED", rpm=1000)
    st = rec.refresh("PHYSICAL")
    assert next(x for x in st["interventions"] if x["intervention_id"] == iv["intervention_id"])["execution_state"] == "EXECUTED"
    commands[0] = _cmd(7, "SET_SPEED", "TIMED_OUT", rpm=1000)
    st = rec.refresh("PHYSICAL")
    assert next(x for x in st["interventions"] if x["intervention_id"] == iv["intervention_id"])["execution_state"] == "EXECUTION_UNCONFIRMED"
    assert svc.bridge.writes == 0


def test_an_operator_report_still_cannot_claim_device_execution():
    clock, svc, diag = _make_diag()
    svc.bridge.fill(10, rpm=1200.0, duty=40.0, hz=2)
    clock.t += 2.0
    diag.observe("PHYSICAL")
    with pytest.raises(RecommendationError) as e:
        diag.recommendation.record_intervention("PHYSICAL", "olga", category="manual_operating_adjustment", action_description="I reduced the speed", execution_state="ACKNOWLEDGED")
    assert e.value.code == "PHYSICAL_EXECUTION_FORBIDDEN"



def test_a_new_incident_reattaches_the_options_even_when_the_telemetry_stamp_has_not_moved(tmp_path):
    """The registry opens an incident lazily. A recommendation state read before the new incident opened must not keep every option attached to the
    previous incident once it does, on a paused run where the telemetry stamp does not change (found in the browser scenarios, 5 Dec)."""
    clock, svc, diag = _make_diag(tmp_path)
    _push_step(clock, svc, diag, rpm=1800.0, cur=1.0, volt=24.0, housing=32.0, steps=8)
    diag.registry.signal("PHYSICAL", "sig:first_case", title="First anomaly", summary="fixture", severity="WARN", evidence={"rule": "cur", "signal": "current", "key": "first"})
    first = diag.recommendation.state("PHYSICAL")
    first_inc = first["active_incident_id"]
    assert first_inc
    # read again with nothing moved: cached, same incident
    assert diag.recommendation.state("PHYSICAL")["active_incident_id"] == first_inc
    # a different incident opens; no telemetry arrives, so the stamp is unchanged
    diag.registry.signal("PHYSICAL", "sig:second_case", title="Second anomaly", summary="fixture", severity="CRIT", evidence={"rule": "thm", "signal": "housing", "key": "second"})
    open_ids = [i["id"] for i in diag.registry.list("PHYSICAL", open_only=True)]
    assert len(open_ids) >= 2
    second = diag.recommendation.state("PHYSICAL")
    assert second["active_incident_id"] == open_ids[0]
    assert second["active_incident_id"] in open_ids


def test_simulation_isolated_action_execution_and_physical_refusal(tmp_path):
    """Page 5 executes STOP/SET_SPEED/SET_PWM/SET_RAMP in SIMULATION only, preserves distinct command keys, and refuses PHYSICAL mode."""
    from torqva.service import SimulationService
    from torqva.telemetry.recording import recorder

    sim_svc = SimulationService()
    sim_svc.start("overload", 0.9, None, 42, 2000, inject_after_s=2)
    try:
        sim_svc.step(16)
        diag = sim_svc.diagnostics
        st = diag.recommendation.refresh("SIMULATION")
        keys = [r["key"] for r in st["recommendations"]]
        assert len(keys) == len(set(keys))
        assert any(r.get("simulation_action") for r in st["recommendations"])

        # Physical mode is strictly forbidden from apply_simulation_action
        with pytest.raises(RecommendationError) as exc:
            diag.recommendation.apply_simulation_action("PHYSICAL", "op", action="STOP")
        assert exc.value.status == 403 and exc.value.code == "PHYSICAL_SIM_EXEC_FORBIDDEN"

        # SET_SPEED, SET_PWM, SET_RAMP, and STOP execute cleanly in SIMULATION
        r_spd = diag.recommendation.apply_simulation_action("SIMULATION", "op", action="SET_SPEED", params={"rpm": 1400})
        assert r_spd["receipt"]["execution_status"] == "EXECUTED"
        assert r_spd["receipt"]["requested_condition"]["rpm"] == 1400.0
        assert r_spd["intervention"]["execution_provenance"] == "SIMULATED_EXECUTION"

        r_pwm = diag.recommendation.apply_simulation_action("SIMULATION", "op", action="SET_PWM", params={"duty_pct": 35.0})
        assert r_pwm["receipt"]["command_action"] == "SET_PWM"
        assert r_pwm["receipt"]["requested_condition"]["duty_pct"] == 35.0

        r_ramp = diag.recommendation.apply_simulation_action("SIMULATION", "op", action="SET_RAMP", params={"ramp_up": 400, "ramp_down": 500})
        assert r_ramp["receipt"]["command_action"] == "SET_RAMP"
        said = json.dumps(r_ramp)                                   # the value is stored, not sent to the simulator: the text must say so
        assert "Not sent to the simulator" in said and "Configured simulated ramp" not in said

        r_stop = diag.recommendation.apply_simulation_action("SIMULATION", "op", action="STOP")
        assert r_stop["receipt"]["command_action"] == "STOP"
        assert r_stop["receipt"]["observed_condition"]["rpm"] <= r_spd["receipt"]["previous_condition"]["rpm"]
    finally:
        try:
            sim_svc.stop()
        except Exception:
            pass
        try:
            if (recorder.get_status() or {}).get("active"):
                recorder.stop()
        except Exception:
            pass


def test_physical_online_situations_produce_distinct_options_with_command_previews(tmp_path):
    """Online PHYSICAL states always yield distinct situation-adapted Options (SET_SPEED/SET_PWM/SET_RAMP/STOP when driving; supply/START/SET_RAMP when IDLE)."""
    clock, svc, diag = _make_diag(tmp_path)
    # 1. Active normal run: continue_monitoring + SET_SPEED, SET_PWM, SET_RAMP, STOP
    _push_step(clock, svc, diag, rpm=1600.0, cur=1.1, volt=20.0, housing=32.0, steps=12)
    st_active = diag.recommendation.refresh("PHYSICAL")
    cmds_active = {r.get("command_preview", {}).get("action") for r in st_active["recommendations"] if r.get("command_preview")}
    assert {"SET_SPEED", "SET_PWM", "SET_RAMP", "STOP"}.issubset(cmds_active)
    assert len(st_active["recommendations"]) >= 4

    # 2. IDLE with supply present (20 V): START low-duty + SET_RAMP available alongside continue_monitoring
    _push_step(clock, svc, diag, rpm=0.0, duty=0.0, cur=0.0, volt=20.0, housing=30.0, steps=10)
    svc.bridge.model.status["drive"] = "IDLE"
    st_idle_pwr = diag.recommendation.refresh("PHYSICAL")
    cmds_idle = {r.get("command_preview", {}).get("action") for r in st_idle_pwr["recommendations"] if r.get("command_preview")}
    assert {"START", "SET_RAMP"}.issubset(cmds_idle)

    # 3. IDLE with motor supply off (< 2 V): supply inspection emitted, no spurious START offered
    _push_step(clock, svc, diag, rpm=0.0, duty=0.0, cur=0.0, volt=0.5, housing=30.0, steps=10)
    st_idle_nopwr = diag.recommendation.refresh("PHYSICAL")
    keys_nopwr = [r["key"] for r in st_idle_nopwr["recommendations"]]
    assert "inspect_electrical_supply" in keys_nopwr
    assert "start_controlled_duty" not in keys_nopwr


def test_situation_specific_speed_below_target_and_critical_stop_safety(tmp_path):
    """Situations D & G: safe target adjustment requires healthy supply/feedback/load/PWM; critical stress elevates STOP."""
    clock, svc, diag = _make_diag(tmp_path)
    # Situation D1: safe speed deficit (setpoint=1800, measured=1600, healthy supply/current/Hall) -> adjust_speed_target offered + control_limits present
    _push_step(clock, svc, diag, rpm=1600.0, cur=1.1, volt=24.0, housing=31.0, steps=10)
    svc.bridge.model.status["setpoint_rpm"] = 1800.0
    st_safe_def = diag.recommendation.refresh("PHYSICAL")
    assert st_safe_def["control_limits"]["rpm_max"] >= 1800
    assert any(r["key"] == "adjust_speed_target" for r in st_safe_def["recommendations"])

    # Situation D2: supply sag while below target -> must NOT propose increasing target speed
    _push_step(clock, svc, diag, rpm=1350.0, cur=1.2, volt=18.5, housing=32.0, steps=8)
    st_sag = diag.recommendation.refresh("PHYSICAL")
    keys_sag = [r["key"] for r in st_sag["recommendations"]]
    assert "inspect_electrical_supply" in keys_sag
    assert "adjust_speed_target" not in keys_sag

    # Situation G: near-trip thermal emergency -> STOP elevated cleanly among top options
    _push_step(clock, svc, diag, rpm=1600.0, cur=1.4, volt=24.0, housing=58.0, steps=8)
    st_crit = diag.recommendation.refresh("PHYSICAL")
    stop_rec = next(r for r in st_crit["recommendations"] if r["key"] == "hypothetical_stop_cool")
    assert stop_rec["rank"] <= 2
