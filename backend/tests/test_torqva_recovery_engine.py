"""Comprehensive tests for Page 6 — Recovery Verification Engine.

Covers:
1. Passive monitoring before recorded interventions & zero physical bridge writes.
2. Stopped-motor, offline link, shifted operating demand (>= 15% duty), and
   cross-contract device mismatch guards (zero false recoveries).
3. Planned-only vs performed intervention provenance separation.
4. Full Page 4 (page6-intervention-contract-v1) -> Page 5 (page6-investigation-outcome-v1)
   -> Page 6 (page7-recovery-learning-evidence-v1) handover + 3-way healthy-reference
   comparison + lag-1 Bartlett n_eff stability.
5. Honest missing/stale sensor handling (UNAVAILABLE never passes mandatory criteria).
6. Partial recovery, deterioration, and Page 2 recurring abnormality re-opening
   without erasing historical verification records.
7. Reproducible historical re-evaluation, corrupt JSON `.corrupt` quarantine, and
   JSON/CSV Sections A-G report export.
8. Runtime FastAPI endpoints (/recovery/*), RBAC, idempotency, SIMULATION/PHYSICAL
   isolation, and Page 6 Copilot compact context + anti-hallucination validator.
"""
from __future__ import annotations

import collections
import hashlib
import json
import os
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from torqva.access.auth import TokenAuth  # noqa: E402
from torqva.api.routes import create_router, install_error_handlers  # noqa: E402
from torqva.intelligence.copilot import build_context, claims  # noqa: E402
from torqva.intelligence.diagnostics import DiagnosticsService  # noqa: E402
from torqva.intelligence.incidents import IncidentRegistry  # noqa: E402
from torqva.intelligence.investigation import InvestigationEngine  # noqa: E402
from torqva.intelligence.recommendation import RecommendationEngine  # noqa: E402
from torqva.intelligence.recovery import (  # noqa: E402
    CONTRACT_PAGE7_OUT,
    RecoveryVerificationEngine,
)
from torqva.intelligence.references import ReferenceRegistry  # noqa: E402
from torqva.service import SimulationService  # noqa: E402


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
        self.status = {"state": "OK", "reason": "", "drive": "IDLE", "dev": "RIG-REC", "fw": "3.2.6"}


class FakeBridge:
    def __init__(self, clock):
        self.clock = clock
        self.model = _FakeModel()
        self.values = {}
        self.fresh = True
        self.handshake = True
        self.stop_reason = None
        self.writes = 0
        self.device_id = "RIG-REC"

    def snapshot(self):
        return {
            "connection": "CONNECTED" if self.handshake else "DISCONNECTED",
            "handshake": self.handshake,
            "origin": "physical_device" if self.handshake else "none",
            "device_id": self.device_id,
            "telemetry_fresh": self.fresh,
            "telemetry_age_s": 0.1 if self.fresh else 9.0,
            "last_rx_unix": self.clock(),
            "values": dict(self.values),
            "stop_reason": self.stop_reason,
            "state_label": "PHYSICAL DEVICE CONNECTED" if self.handshake else "DISCONNECTED",
            "counters": {"frames": 50},
        }

    def _forbid_write(self, *a, **k):
        self.writes += 1
        raise AssertionError("Page 6 Recovery Verification must never write commands to hardware")

    send_command = request_command = request_wifi_scan = request_ota = _forbid_write


class _DummySvc:
    def __init__(self, clock, tmp_path):
        self.bridge = FakeBridge(clock)
        self.orch = None
        self.running = False
        # No recorder. Without this attribute DiagnosticsService falls back to the module-level recorder singleton, and a test on the same
        # xdist worker that left it recording PHYSICAL gave the intervention a session id the investigation never saw ("Session context
        # differs"), so five tests here failed with NOT_COMPARABLE only in some full-suite orders (14 Dec 2026).
        self.recorder = None
        self.references = ReferenceRegistry(
            tmp_path / "references.json",
            wall=clock,
            gates={"min_measured_fraction": 0.9, "min_duration_s": 15.0, "min_samples": 16, "max_rpm_cv_pct": 10.0, "holdout_sigma": 4.0},
        )

    def telemetry(self, n=1):
        return []

    def state(self):
        return {}


def _make_diag(tmp_path):
    clock = Clock(1_800_000_000.0)
    svc = _DummySvc(clock, tmp_path)
    diag = DiagnosticsService(
        svc,
        IncidentRegistry(tmp_path / "inc.json", wall=clock),
        wall=clock,
        sessions_dir=tmp_path / "sessions",
    )
    diag.recommendation = RecommendationEngine(diag, wall=clock, store_path=tmp_path / "rec4.json")
    diag.investigation = InvestigationEngine(diag, wall=clock, store_path=tmp_path / "inv5.json")
    diag.recovery = RecoveryVerificationEngine(diag, wall=clock, store_path=tmp_path / "rec6.json")
    return clock, svc, diag


def _push(
    clock, svc, diag, *,
    rpm=1800.0, cur=1.05, volt=24.0, housing=32.0, duty=50.0, accel=0.02,
    valid_rpm=True, valid_housing=True, valid_cur=True, valid_volt=True,
    steps=1, dt=1.0, jitter=0.4, observe_each=True,
):
    for idx in range(steps):
        clock.t += dt
        now = clock()
        alt = jitter if (idx % 2 == 0) else -jitter
        c_val = (cur + alt * 0.02) if valid_cur else None
        r_val = (rpm + alt * 5.0) if valid_rpm else None
        v_val = volt if valid_volt else None
        h_val = housing if valid_housing else None
        svc.bridge.model.history.append({
            "t": now,
            "rpm": r_val,
            "current": c_val,
            "voltage": v_val,
            "power": (v_val * c_val) if (v_val is not None and c_val is not None) else None,
            "duty": duty,
            "setpoint": 1800.0,
            "housing": h_val,
        })
        for j in range(4):
            mag = 1.0 + (accel if ((idx * 4 + j) % 2 == 0) else -accel)
            svc.bridge.model.accel_history.append((now + j * 0.1, mag))
        svc.bridge.values = {
            "rpm": reading(r_val, valid_rpm, now),
            "current": reading(c_val, valid_cur, now),
            "voltage": reading(v_val, valid_volt, now),
            "housing": reading(h_val, valid_housing, now),
            "acceleration": reading(1.0 + accel, True, now),
            "duty": {"value": duty, "valid": True, "origin": "commanded", "received_unix": now},
        }
        if observe_each or idx == steps - 1:
            diag.observe("PHYSICAL")


def _activate_healthy_ref(clock, svc, device_id="RIG-REC"):
    rows = []
    for i in range(40):
        rows.append({
            "t": clock() + i,
            "rpm": 1800.0 + (2.0 if i % 2 == 0 else -2.0),
            "current": 1.05 + (0.01 if i % 2 == 0 else -0.01),
            "voltage": 24.0,
            "housing": 32.0,
            "duty": 50.0,
            "valid": True,
        })
    cand = svc.references.capture(rows, by="engineer", physical=True, device_id=device_id, incident_active=False, trip_reported=None, session="phys-ref")
    ev = svc.references.evaluate(cand["id"], by="engineer")
    assert ev["state"] == "VALIDATED"
    return svc.references.activate(ev["version"], by="engineer", reason="baseline")


def _record_p4_intervention(
    diag, *, category="mechanical_inspection", action_description="Cleared coupling obstruction and lubricated bearing",
    planned_only=False, execution_state=None, execution_provenance=None, actual_at=None,
):
    return diag.recommendation.record_intervention(
        "PHYSICAL",
        "op_alice",
        category=category,
        action_description=action_description,
        intended_result="Restore normal motor current and shaft speed",
        planned_only=planned_only,
        actual_intervention_at=actual_at,
        execution_state=execution_state,
        execution_provenance=execution_provenance,
    )


def test_waiting_for_intervention_and_zero_bridge_writes(tmp_path):
    clock, svc, diag = _make_diag(tmp_path)
    _push(clock, svc, diag, steps=6)
    st = diag.recovery.state("PHYSICAL")
    assert st["overall"]["verdict"] == "WAITING_FOR_INTERVENTION"
    assert st["overall"]["attribution_scope"] == "observational_only"
    assert st["before_after"] == []
    assert svc.bridge.writes == 0


def test_stopped_motor_and_shifted_demand_rejected_as_not_comparable(tmp_path):
    clock, svc, diag = _make_diag(tmp_path)
    # Abnormal loaded run: high current, depressed speed
    _push(clock, svc, diag, rpm=1280.0, cur=2.85, duty=55.0, steps=15, jitter=1.0)
    _record_p4_intervention(diag, actual_at=clock())

    # 1. Stopped motor (rpm=0, duty=0, current=0) must NEVER produce false RECOVERED
    _push(clock, svc, diag, rpm=0.0, cur=0.0, duty=0.0, steps=35, dt=1.0)
    stopped = diag.recovery.evaluate("PHYSICAL", force=True)
    assert stopped["overall"]["verdict"] == "NOT_COMPARABLE"
    assert stopped["current_record"]["comparability"]["motor_stopped"] is True
    assert stopped["page7_handover"]["eligible_for_physical_model_training"] is False

    # 2. Shifted operating demand: duty drops from 55% -> 25% (-30%) with low current
    diag2_clock, svc2, diag2 = _make_diag(tmp_path / "shifted")
    _push(diag2_clock, svc2, diag2, rpm=1280.0, cur=2.85, duty=55.0, steps=15, jitter=1.0)
    _record_p4_intervention(diag2, actual_at=diag2_clock())
    _push(diag2_clock, svc2, diag2, rpm=980.0, cur=1.05, duty=25.0, steps=35, dt=1.0)
    shifted = diag2.recovery.evaluate("PHYSICAL", force=True)
    assert shifted["overall"]["verdict"] == "NOT_COMPARABLE"
    assert shifted["current_record"]["comparability"]["demand_changed"] is True


def test_planned_only_and_device_mismatch_guards(tmp_path):
    clock, svc, diag = _make_diag(tmp_path)
    _push(clock, svc, diag, rpm=1350.0, cur=2.6, duty=50.0, steps=12)
    # Planned-only intervention must stay WAITING_FOR_INTERVENTION
    planned = _record_p4_intervention(diag, planned_only=True, execution_state="PLANNED")
    st_plan = diag.recovery.evaluate("PHYSICAL", force=True)
    assert st_plan["overall"]["verdict"] == "WAITING_FOR_INTERVENTION"
    assert st_plan["current_record"]["attribution_scope"] == "planned_only"
    assert planned["intervention"]["intervention_id"] == st_plan["selected_intervention_id"]

    # Record performed action while bridge switches to a mismatched device id
    exec_iv = _record_p4_intervention(diag, planned_only=False, actual_at=clock())
    exec_iid = exec_iv["intervention"]["intervention_id"]
    svc.bridge.device_id = "OTHER-BOARD"
    # Force snapshot mismatch by refreshing Page 5 under OTHER-BOARD
    inv_state = diag.investigation.refresh("PHYSICAL")
    assert inv_state is not None
    _push(clock, svc, diag, rpm=1800.0, cur=1.05, duty=50.0, steps=35)
    # Device id mismatch between intervention contract (RIG-REC) and snapshot/bridge (OTHER-BOARD)
    mismatch_res = diag.recovery.evaluate("PHYSICAL", intervention_id=exec_iid, force=True)
    assert mismatch_res["overall"]["verdict"] == "NOT_COMPARABLE"


def test_full_recovery_three_way_reference_bartlett_neff_and_p7_handover(tmp_path):
    clock, svc, diag = _make_diag(tmp_path)
    _activate_healthy_ref(clock, svc, device_id="RIG-REC")

    # Pre-intervention degraded window (elevated current & depressed speed)
    _push(clock, svc, diag, rpm=1340.0, cur=2.85, volt=24.0, housing=34.0, duty=50.0, steps=20, jitter=1.0)
    diag.investigation.refresh("PHYSICAL")
    rec_iv = _record_p4_intervention(
        diag,
        category="mechanical_inspection",
        action_description="Aligned shaft coupling and cleared mechanical drag",
        actual_at=clock(),
    )
    iid = rec_iv["intervention"]["intervention_id"]
    ho4 = diag.recommendation.get_handover_contract("PHYSICAL", iid)
    assert ho4["contract_version"] == "page6-intervention-contract-v1"

    # Push settled post-intervention telemetry matching healthy baseline (>= 45s span, multiple rolling windows)
    _push(clock, svc, diag, rpm=1802.0, cur=1.06, volt=24.0, housing=32.5, duty=50.0, steps=60, dt=1.0, jitter=0.5)
    res = diag.recovery.evaluate("PHYSICAL", intervention_id=iid, force=True)

    assert res["overall"]["verdict"] == "RECOVERED"
    assert res["current_record"]["immediate_assessment"]["state"] in ("PASSED", "RECOVERED")
    assert res["current_record"]["sustained_assessment"]["state"] in ("PASSED", "RECOVERED")
    assert res["three_way_comparison"]["available"] is True
    assert res["three_way_comparison"]["signals"]
    cur_3way = next(s for s in res["three_way_comparison"]["signals"] if s["signal"] == "current")
    assert cur_3way["gap_closure"] is not None and cur_3way["gap_closure"] >= 0.90
    cur_ba = next(s for s in res["before_after"] if s["signal"] == "current")
    assert cur_ba["after"]["n_eff"] <= cur_ba["after"]["n"]

    # Stability rolling windows exist
    assert res["stability"]["available"] is True
    assert len(res["stability"]["windows"]) >= 2

    # Page 7 handover strictly respects provenance (operator-reported execution + unconfirmed hypothesis never auto-trains physical models)
    p7 = diag.recovery.page7_handover("PHYSICAL", res["current_record"]["recovery_id"])
    assert p7["contract_version"] == CONTRACT_PAGE7_OUT
    assert p7["auto_retrain_permitted"] is False
    assert p7["eligible_for_physical_model_training"] is False

    # Page 1 findings summary exposes recovery cleanly
    p1 = diag.overview("PHYSICAL")
    rec_finding = next(f for f in p1["findings"] if f.get("key") == "recovery")
    assert "recovered" in rec_finding["headline"].lower()
    assert rec_finding["tone"] == "ok"
    assert svc.bridge.writes == 0


def test_missing_mandatory_sensor_never_passes(tmp_path):
    clock, svc, diag = _make_diag(tmp_path)
    _push(clock, svc, diag, rpm=1750.0, cur=2.4, volt=24.0, housing=52.0, duty=50.0, steps=15)
    _record_p4_intervention(diag, category="cooling_maintenance", action_description="Cleared cooling airflow blockage", actual_at=clock())
    # Drop housing temperature sensor in post window -> thermal criterion must NEVER pass!
    _push(clock, svc, diag, rpm=1800.0, cur=1.05, volt=24.0, housing=None, valid_housing=False, duty=50.0, steps=50)
    res = diag.recovery.evaluate("PHYSICAL", force=True)
    therm_c = next(c for c in res["criteria"] if c["criterion_id"] == "CRIT-THERM-LAG")
    assert therm_c["status"] in ("UNAVAILABLE", "FAILED")
    assert res["overall"]["verdict"] != "RECOVERED"


def test_partial_recovery_deteriorated_and_recurrence_preserves_history(tmp_path):
    # 1. Partial recovery: current remains elevated (+2.72A vs pre 2.8A -> still fails cur criterion while rpm passes)
    c1, s1, d1 = _make_diag(tmp_path / "partial")
    _push(c1, s1, d1, rpm=1280.0, cur=2.8, duty=50.0, steps=16, jitter=1.0)
    _record_p4_intervention(d1, category="mechanical_inspection", action_description="Partial adjustment", actual_at=c1())
    _push(c1, s1, d1, rpm=1790.0, cur=2.72, duty=50.0, steps=50, jitter=0.4)
    p_res = d1.recovery.evaluate("PHYSICAL", force=True)
    assert p_res["overall"]["verdict"] == "PARTIAL_RECOVERY"

    # 2. Deteriorated: current rises significantly after intervention
    c2, s2, d2 = _make_diag(tmp_path / "det")
    _push(c2, s2, d2, rpm=1500.0, cur=2.2, duty=50.0, steps=16, jitter=1.0)
    _record_p4_intervention(d2, category="electrical_inspection", action_description="Tightened terminal", actual_at=c2())
    _push(c2, s2, d2, rpm=1350.0, cur=3.15, duty=50.0, steps=50, jitter=0.4)
    det_res = d2.recovery.evaluate("PHYSICAL", force=True)
    assert det_res["overall"]["verdict"] == "DETERIORATED"

    # 3. Recurrence from Page 2 anomaly marks RECURRING while keeping original recovery record
    c3, s3, d3 = _make_diag(tmp_path / "recur")
    _push(c3, s3, d3, rpm=1340.0, cur=2.85, duty=50.0, steps=16, jitter=1.0)
    _record_p4_intervention(d3, category="mechanical_inspection", action_description="Initial fix", actual_at=c3())
    _push(c3, s3, d3, rpm=1800.0, cur=1.05, duty=50.0, steps=50, jitter=0.4)
    ok_res = d3.recovery.evaluate("PHYSICAL", force=True)
    orig_rid = ok_res["current_record"]["recovery_id"]
    assert ok_res["overall"]["verdict"] in ("RECOVERED", "IMPROVED")

    # Inject recurring Page 2 anomaly state directly to simulate post-recovery relapse
    orig_state = d3.anomaly.state
    def _mock_anom_state(mode):
        base = orig_state(mode)
        base = dict(base)
        base["anomalies"] = [{"signature": "high_current_load", "lifecycle": "recurring", "severity": "crit"}]
        return base
    d3.anomaly.state = _mock_anom_state  # type: ignore[method-assign]
    rec_res = d3.recovery.evaluate("PHYSICAL", force=True)
    assert rec_res["overall"]["verdict"] == "RECURRING"
    assert d3.recovery.get_record("PHYSICAL", orig_rid)["verdict"] in ("RECOVERED", "IMPROVED")
    hist = d3.recovery.history("PHYSICAL")
    assert hist["total"] >= 2


def test_reevaluation_corrupt_quarantine_and_reports(tmp_path):
    clock, svc, diag = _make_diag(tmp_path)
    _push(clock, svc, diag, rpm=1340.0, cur=2.85, duty=50.0, steps=16, jitter=1.0)
    _record_p4_intervention(diag, category="mechanical_inspection", action_description="Fixed coupling", actual_at=clock())
    _push(clock, svc, diag, rpm=1800.0, cur=1.05, duty=50.0, steps=50, jitter=0.5)
    ev1 = diag.recovery.verify_manual("PHYSICAL", "eng_bob", idempotency_key="idem-1")
    ev1_dup = diag.recovery.verify_manual("PHYSICAL", "eng_bob", idempotency_key="idem-1")
    assert ev1["current_record"]["recovery_id"] == ev1_dup["current_record"]["recovery_id"]

    rid = ev1["current_record"]["recovery_id"]
    re_ev = diag.recovery.reevaluate_record("PHYSICAL", rid, "eng_bob", note="Quarterly policy audit")
    assert re_ev["current_record"]["parent_recovery_id"] == rid
    assert re_ev["current_record"]["reevaluation_note"] == "Quarterly policy audit"

    rep_json = diag.recovery.export_report("PHYSICAL", recovery_id=rid, fmt="json")
    for k in ("section_a_identity", "section_b_abnormality", "section_c_intervention", "section_d_methodology", "section_e_results", "section_f_verdict", "section_g_traceability"):
        assert k in rep_json
    rep_csv = diag.recovery.export_report("PHYSICAL", recovery_id=rid, fmt="csv")
    assert "BeforeAfter" in rep_csv["csv"] and "Criterion" in rep_csv["csv"]

    # Corrupt store file is quarantined cleanly to .corrupt without crashing startup
    store = tmp_path / "rec6.json"
    store.write_text("{corrupt json", encoding="utf-8")
    RecoveryVerificationEngine(diag, wall=clock, store_path=store)
    corrupt_files = list(tmp_path.glob("*.corrupt*"))
    assert len(corrupt_files) == 1


def test_api_endpoints_rbac_and_copilot_grounding(tmp_path):
    tok_v = "viewer-token-rec6"
    tok_o = "operator-token-rec6"
    entries = [
        {"sha256": hashlib.sha256(tok_v.encode()).hexdigest(), "user": "viewer_u", "role": "viewer"},
        {"sha256": hashlib.sha256(tok_o.encode()).hexdigest(), "user": "op_u", "role": "operator"},
    ]
    app = FastAPI()
    install_error_handlers(app)
    svc_api = SimulationService()
    app.include_router(create_router(svc_api, TokenAuth(entries=entries)))
    client = TestClient(app)

    h_view = {"Authorization": f"Bearer {tok_v}"}
    h_op = {"Authorization": f"Bearer {tok_o}"}

    # Unauthenticated rejected
    assert client.get("/api/torqva/recovery/state?mode=SIMULATION").status_code == 401
    # Viewer can read state, history, report, handover, but cannot trigger manual verify or reevaluate
    r_state = client.get("/api/torqva/recovery/state?mode=SIMULATION", headers=h_view)
    assert r_state.status_code == 200
    assert r_state.json()["mode"] == "SIMULATION"
    assert client.post("/api/torqva/recovery/verify?mode=SIMULATION", headers=h_view, json={}).status_code == 403
    assert client.get("/api/torqva/recovery/history?mode=SIMULATION", headers=h_view).status_code == 200
    assert client.get("/api/torqva/recovery/report?mode=SIMULATION&format=json", headers=h_view).status_code == 200
    assert client.get("/api/torqva/recovery/handover?mode=SIMULATION", headers=h_view).status_code == 200

    # Operator verify succeeds with idempotency
    r_ver = client.post("/api/torqva/recovery/verify?mode=SIMULATION", headers=h_op, json={"custom_label": "check", "idempotency_key": "k1"})
    assert r_ver.status_code == 200

    # Page 6 Copilot compact context & claim validator
    clock, svc, diag = _make_diag(tmp_path)
    _push(clock, svc, diag, rpm=1340.0, cur=2.85, duty=50.0, steps=16, jitter=1.0)
    _record_p4_intervention(diag, category="mechanical_inspection", action_description="Cleaned rotor", actual_at=clock())
    _push(clock, svc, diag, rpm=1800.0, cur=1.05, duty=50.0, steps=50, jitter=0.5)
    diag.recovery.evaluate("PHYSICAL", force=True)

    ctx, chips = build_context(diag, "PHYSICAL", "recovery", ["measurements", "anomalies"], selection={"kind": "recovery_criterion", "criterion_id": "CRIT-CUR-DEMAND", "status": "PASSED"})
    assert "recovery_verification" in ctx
    assert len(json.dumps(ctx["recovery_verification"], default=str)) < 2000
    assert len(json.dumps(ctx, default=str)) < 3600
    assert any(c["key"] == "recovery" for c in chips)

    bad = claims("The motor is permanently repaired and stopped motor proves recovery.", "WARNING", mode="PHYSICAL", rec6_ctx=ctx["recovery_verification"])
    assert any("unverified physical recovery repair claim" in b or "stopped motor" in b for b in bad)


def test_operating_state_nuances_flatline_stats_and_long_term_restart(tmp_path):
    from torqva.intelligence.recovery import _signal_stats

    # 1. Valid low-speed spin (duty 4%, rpm 220) is NOT motor_stopped; stall (duty 45%, rpm 8) IS motor_stopped
    c1, s1, d1 = _make_diag(tmp_path / "lowspd")
    _push(c1, s1, d1, rpm=220.0, cur=1.05, duty=4.0, steps=16, jitter=0.5)
    iv_low = _record_p4_intervention(d1, actual_at=c1())
    _push(c1, s1, d1, rpm=225.0, cur=1.02, duty=4.0, steps=40, jitter=0.4)
    res_low = d1.recovery.evaluate("PHYSICAL", intervention_id=iv_low["intervention"]["intervention_id"], force=True)
    assert res_low["current_record"]["comparability"]["motor_stopped"] is False

    # Stall / blocked rotor (high duty, ~0 rpm) -> NOT_COMPARABLE & motor_stopped=True
    c2, s2, d2 = _make_diag(tmp_path / "stall")
    _push(c2, s2, d2, rpm=1280.0, cur=2.8, duty=45.0, steps=15, jitter=0.5)
    iv_st = _record_p4_intervention(d2, actual_at=c2())
    _push(c2, s2, d2, rpm=8.0, cur=3.2, duty=45.0, steps=35, jitter=0.5)
    res_st = d2.recovery.evaluate("PHYSICAL", intervention_id=iv_st["intervention"]["intervention_id"], force=True)
    assert res_st["overall"]["verdict"] == "NOT_COMPARABLE"
    assert res_st["current_record"]["comparability"]["stall_or_no_motion"] is True

    # Missing RPM under active drive MUST NOT be classified as motor_stopped!
    c3, s3, d3 = _make_diag(tmp_path / "missrpm")
    _push(c3, s3, d3, rpm=1650.0, cur=2.5, duty=50.0, steps=15, jitter=0.5)
    iv_mr = _record_p4_intervention(d3, actual_at=c3())
    _push(c3, s3, d3, rpm=None, valid_rpm=False, cur=1.05, duty=50.0, steps=45, jitter=0.4)
    res_mr = d3.recovery.evaluate("PHYSICAL", intervention_id=iv_mr["intervention"]["intervention_id"], force=True)
    assert res_mr["current_record"]["comparability"]["motor_stopped"] is False
    assert res_mr["current_record"]["comparability"]["missing_rpm_never_stopped"] is True

    # Flatlined / frozen sensor (zero variance across 20s) never passes running check
    c4, s4, d4 = _make_diag(tmp_path / "flat")
    _push(c4, s4, d4, rpm=1340.0, cur=2.85, duty=50.0, steps=15, jitter=0.8)
    iv_fl = _record_p4_intervention(d4, actual_at=c4())
    _push(c4, s4, d4, rpm=1800.0, cur=1.05, duty=50.0, steps=45, jitter=0.0)
    res_fl = d4.recovery.evaluate("PHYSICAL", intervention_id=iv_fl["intervention"]["intervention_id"], force=True)
    cur_c = next(c for c in res_fl["criteria"] if c["criterion_id"] == "CRIT-CUR-DEMAND")
    assert cur_c["status"] == "UNAVAILABLE"
    assert res_fl["overall"]["verdict"] != "RECOVERED"

    # Statistical integrity: duplicate timestamps deduped, negative r1 never inflates n_eff > n, positive r1 widens CI95
    neg_pts = [(100.0 + i, 1.0 + (0.2 if i % 2 == 0 else -0.2)) for i in range(20)] + [(105.0, 1.2)]
    st_neg = _signal_stats(neg_pts)
    assert st_neg["n"] == 20 and st_neg["duplicate_ts_frac"] > 0.0 and st_neg["n_eff"] <= 20.0
    pos_pts = [(100.0 + i, 1.0 + 0.05 * i) for i in range(20)]
    st_pos = _signal_stats(pos_pts)
    assert st_pos["lag1_r"] > 0.7 and st_pos["n_eff"] < 5.0 and st_pos["ci95_halfwidth"] > 0.2

    # Backend persistence reload + Page 7 fingerprint deduplication
    store_p = tmp_path / "persist_rec6.json"
    c5, s5, d5 = _make_diag(tmp_path / "pers")
    d5.recovery = RecoveryVerificationEngine(d5, wall=c5, store_path=store_p)
    _push(c5, s5, d5, rpm=1340.0, cur=2.85, duty=50.0, steps=15, jitter=0.6)
    iv_p = _record_p4_intervention(d5, actual_at=c5())
    _push(c5, s5, d5, rpm=1800.0, cur=1.05, duty=50.0, steps=50, jitter=0.5)
    r_p1 = d5.recovery.verify_manual("PHYSICAL", "eng_p", intervention_id=iv_p["intervention"]["intervention_id"])
    r_p2 = d5.recovery.verify_manual("PHYSICAL", "eng_p", intervention_id=iv_p["intervention"]["intervention_id"], custom_label="dup check")
    p7_1 = d5.recovery.page7_handover("PHYSICAL", r_p1["current_record"]["recovery_id"])
    p7_2 = d5.recovery.page7_handover("PHYSICAL", r_p2["current_record"]["recovery_id"])
    assert p7_2["duplicate_of"] is not None
    assert p7_2["learning_suitability"] == "not_suitable_for_learning"
    reloaded = RecoveryVerificationEngine(d5, wall=c5, store_path=store_p)
    assert reloaded.history("PHYSICAL")["total"] >= 2


def run_independent_28_benchmark(tmp_path: Path) -> dict:
    """Reproducible 28-scenario independent Page 6 recovery benchmark."""
    def run_case(name, setup_fn, expected):
        p = tmp_path / name
        p.mkdir(parents=True, exist_ok=True)
        c, s, d = _make_diag(p)
        pred = setup_fn(c, s, d)
        return {"scenario": name, "expected": expected, "predicted": pred, "match": pred == expected}

    def case_01(c, s, d):
        _activate_healthy_ref(c, s)
        _push(c, s, d, rpm=1320, cur=2.85, duty=50, steps=18)
        iv = _record_p4_intervention(d, actual_at=c())
        _push(c, s, d, rpm=1802, cur=1.06, duty=50, steps=55)
        return d.recovery.evaluate("PHYSICAL", intervention_id=iv["intervention"]["intervention_id"], force=True)["overall"]["verdict"]

    def case_02(c, s, d):
        _push(c, s, d, rpm=1750, cur=2.45, housing=50.0, duty=50, steps=15)
        iv = _record_p4_intervention(d, category="cooling_maintenance", actual_at=c())
        _push(c, s, d, rpm=1800, cur=1.05, housing=47.0, duty=50, steps=26)
        return d.recovery.evaluate("PHYSICAL", intervention_id=iv["intervention"]["intervention_id"], force=True)["overall"]["verdict"]

    def case_03(c, s, d):
        _push(c, s, d, rpm=1280, cur=2.80, duty=50, steps=15)
        iv = _record_p4_intervention(d, actual_at=c())
        _push(c, s, d, rpm=1795, cur=2.72, duty=50, steps=48)
        return d.recovery.evaluate("PHYSICAL", intervention_id=iv["intervention"]["intervention_id"], force=True)["overall"]["verdict"]

    def case_04(c, s, d):
        _push(c, s, d, rpm=1280, cur=2.85, duty=50, steps=15)
        iv = _record_p4_intervention(d, actual_at=c())
        _push(c, s, d, rpm=1295, cur=2.82, duty=50, steps=48)
        return d.recovery.evaluate("PHYSICAL", intervention_id=iv["intervention"]["intervention_id"], force=True)["overall"]["verdict"]

    def case_05(c, s, d):
        _push(c, s, d, rpm=1500, cur=2.20, duty=50, steps=15)
        iv = _record_p4_intervention(d, category="electrical_inspection", actual_at=c())
        _push(c, s, d, rpm=1330, cur=3.15, duty=50, steps=48)
        return d.recovery.evaluate("PHYSICAL", intervention_id=iv["intervention"]["intervention_id"], force=True)["overall"]["verdict"]

    def case_06(c, s, d):
        _push(c, s, d, rpm=1340, cur=2.85, duty=50, steps=15)
        iv = _record_p4_intervention(d, actual_at=c())
        _push(c, s, d, rpm=1800, cur=1.05, duty=50, steps=48)
        orig = d.anomaly.state
        d.anomaly.state = lambda m: {**orig(m), "anomalies": [{"signature": "overload_relapse", "lifecycle": "recurring", "severity": "crit"}]}
        return d.recovery.evaluate("PHYSICAL", intervention_id=iv["intervention"]["intervention_id"], force=True)["overall"]["verdict"]

    def case_07(c, s, d):
        _push(c, s, d, rpm=1800, cur=1.55, housing=50.0, duty=50, steps=15)
        iv = _record_p4_intervention(d, category="cooling_maintenance", actual_at=c())
        for i in range(60):
            temp = 49.0 - 0.14 * i
            _push(c, s, d, rpm=1800, cur=1.05, housing=temp, duty=50, steps=1, jitter=(0.4 if i % 2 == 0 else -0.4))
        return d.recovery.evaluate("PHYSICAL", intervention_id=iv["intervention"]["intervention_id"], force=True)["overall"]["verdict"]

    def case_08(c, s, d):
        _push(c, s, d, rpm=1800, cur=1.40, housing=49.0, duty=50, steps=15)
        iv = _record_p4_intervention(d, category="cooling_maintenance", actual_at=c())
        _push(c, s, d, rpm=1800, cur=1.05, housing=44.0, duty=50, steps=22)
        for i in range(35):
            _push(c, s, d, rpm=1800, cur=1.05, housing=44.0 + 0.15 * i, duty=50, steps=1, jitter=(0.4 if i % 2 == 0 else -0.4))
        return d.recovery.evaluate("PHYSICAL", intervention_id=iv["intervention"]["intervention_id"], force=True)["overall"]["verdict"]

    def case_09(c, s, d):
        _push(c, s, d, rpm=1320, cur=2.80, duty=60, steps=15)
        iv = _record_p4_intervention(d, actual_at=c())
        _push(c, s, d, rpm=920, cur=1.05, duty=25, steps=35)
        return d.recovery.evaluate("PHYSICAL", intervention_id=iv["intervention"]["intervention_id"], force=True)["overall"]["verdict"]

    def case_10(c, s, d):
        _push(c, s, d, rpm=1300, cur=2.80, duty=55, steps=15)
        iv = _record_p4_intervention(d, actual_at=c())
        _push(c, s, d, rpm=0.0, cur=0.0, duty=0.0, steps=35)
        return d.recovery.evaluate("PHYSICAL", intervention_id=iv["intervention"]["intervention_id"], force=True)["overall"]["verdict"]

    def case_11(c, s, d):
        _push(c, s, d, rpm=1340, cur=2.80, duty=50, steps=15)
        iv = _record_p4_intervention(d, actual_at=c())
        _push(c, s, d, rpm=1800, cur=1.05, duty=50, steps=5)
        s.bridge.handshake = False
        s.bridge.fresh = False
        return d.recovery.evaluate("PHYSICAL", intervention_id=iv["intervention"]["intervention_id"], force=True)["overall"]["verdict"]

    def case_12(c, s, d):
        _push(c, s, d, rpm=1320, cur=2.80, duty=50, steps=15)
        iv = _record_p4_intervention(d, actual_at=c())
        _push(c, s, d, rpm=None, valid_rpm=False, cur=1.05, duty=50, steps=45)
        return d.recovery.evaluate("PHYSICAL", intervention_id=iv["intervention"]["intervention_id"], force=True)["overall"]["verdict"]

    def case_13(c, s, d):
        _push(c, s, d, rpm=1800, cur=2.40, housing=51.0, duty=50, steps=15)
        iv = _record_p4_intervention(d, category="cooling_maintenance", actual_at=c())
        _push(c, s, d, rpm=1800, cur=1.05, housing=None, valid_housing=False, duty=50, steps=45)
        return d.recovery.evaluate("PHYSICAL", intervention_id=iv["intervention"]["intervention_id"], force=True)["overall"]["verdict"]

    def case_14(c, s, d):
        _push(c, s, d, rpm=1340, cur=2.85, duty=50, steps=15, jitter=0.6)
        iv = _record_p4_intervention(d, actual_at=c())
        _push(c, s, d, rpm=1800, cur=1.05, duty=50, steps=45, jitter=0.0)
        return d.recovery.evaluate("PHYSICAL", intervention_id=iv["intervention"]["intervention_id"], force=True)["overall"]["verdict"]

    def case_15(c, s, d):
        _push(c, s, d, rpm=1780, cur=1.05, duty=50, steps=12)
        iv = _record_p4_intervention(d, category="sensor_maintenance", action_description="Replaced loose Hall connector", actual_at=c())
        _push(c, s, d, rpm=1800, cur=1.05, duty=50, steps=35)
        res = d.recovery.evaluate("PHYSICAL", intervention_id=iv["intervention"]["intervention_id"], force=True)
        assert res["overall"]["attribution_scope"] == "communication_or_sensor_restoration"
        return res["overall"]["verdict"]

    def case_16(c, s, d):
        _push(c, s, d, rpm=1780, cur=1.05, duty=50, steps=12)
        iv = _record_p4_intervention(d, category="sensor_maintenance", action_description="Restored communication telemetry link", actual_at=c())
        _push(c, s, d, rpm=1800, cur=1.05, duty=50, steps=35)
        res = d.recovery.evaluate("PHYSICAL", intervention_id=iv["intervention"]["intervention_id"], force=True)
        assert res["page7_handover"]["eligible_for_physical_model_training"] is False
        return res["overall"]["verdict"]

    def case_17(c, s, d):
        _activate_healthy_ref(c, s)
        _push(c, s, d, rpm=1320, cur=2.85, duty=50, steps=15)
        iv = _record_p4_intervention(d, actual_at=c())
        s.bridge.device_id = "RIG-OTHER"
        d.investigation.refresh("PHYSICAL")
        _push(c, s, d, rpm=1800, cur=1.05, duty=50, steps=45)
        return d.recovery.evaluate("PHYSICAL", intervention_id=iv["intervention"]["intervention_id"], force=True)["overall"]["verdict"]

    def case_18(c, s, d):
        _push(c, s, d, rpm=1320, cur=2.85, duty=50, steps=15)
        iv = _record_p4_intervention(d, actual_at=c())
        _push(c, s, d, rpm=1800, cur=1.05, duty=50, steps=50)
        res = d.recovery.evaluate("PHYSICAL", intervention_id=iv["intervention"]["intervention_id"], force=True)
        assert res["three_way_comparison"]["available"] is False
        return res["overall"]["verdict"]

    def case_19(c, s, d):
        _push(c, s, d, rpm=1320, cur=2.85, volt=24.0, duty=50, steps=15)
        iv = _record_p4_intervention(d, actual_at=c())
        _push(c, s, d, rpm=1790, cur=1.05, volt=18.0, duty=50, steps=45)
        return d.recovery.evaluate("PHYSICAL", intervention_id=iv["intervention"]["intervention_id"], force=True)["overall"]["verdict"]

    def case_20(c, s, d):
        _push(c, s, d, rpm=1320, cur=2.85, duty=50, steps=15)
        iv = _record_p4_intervention(d, execution_provenance="UNCONFIRMED", actual_at=c())
        _push(c, s, d, rpm=1800, cur=1.05, duty=50, steps=45)
        res = d.recovery.evaluate("PHYSICAL", intervention_id=iv["intervention"]["intervention_id"], force=True)
        assert res["page7_handover"]["learning_suitability"] == "not_suitable_for_learning"
        return res["overall"]["verdict"]

    def case_21(c, s, d):
        _push(c, s, d, rpm=1320, cur=2.85, duty=50, steps=15)
        iv1 = _record_p4_intervention(d, actual_at=c())
        _push(c, s, d, rpm=1500, cur=2.0, duty=50, steps=10)
        _record_p4_intervention(d, actual_at=c())
        _push(c, s, d, rpm=1800, cur=1.05, duty=50, steps=45)
        res = d.recovery.evaluate("PHYSICAL", intervention_id=iv1["intervention"]["intervention_id"], force=True)
        assert res["current_record"]["overlapping_interventions"]
        assert res["current_record"]["comparability"]["classification"] == "COMPARABLE_WITH_LIMITATIONS"
        return res["overall"]["verdict"]

    def case_22(c, s, d):
        _push(c, s, d, rpm=1280, cur=2.85, duty=50, steps=15)
        d.prediction.state("PHYSICAL", horizon_s=60)
        iv = d.recommendation.record_intervention("PHYSICAL", "op", category="mechanical_inspection", action_description="Adjust", actual_intervention_at=c())
        iv["intervention"]["handover_contract"]["expected_improvement"] = {"summary": "Drop to 1.1A"}
        _push(c, s, d, rpm=1290, cur=2.83, duty=50, steps=48)
        return d.recovery.evaluate("PHYSICAL", intervention_id=iv["intervention"]["intervention_id"], force=True)["overall"]["verdict"]

    def case_23(c, s, d):
        _push(c, s, d, rpm=1320, cur=2.85, duty=50, steps=15)
        iv = _record_p4_intervention(d, actual_at=c())
        _push(c, s, d, rpm=1800, cur=1.05, duty=50, steps=45)
        orig = d.anomaly.state
        d.anomaly.state = lambda m: {**orig(m), "anomalies": [{"signature": "current_sensor_fault", "lifecycle": "persisting", "severity": "crit"}]}
        return d.recovery.evaluate("PHYSICAL", intervention_id=iv["intervention"]["intervention_id"], force=True)["overall"]["verdict"]

    def case_24(c, s, d):
        _push(c, s, d, rpm=1320, cur=2.85, duty=50, steps=15)
        iv = _record_p4_intervention(d, actual_at=c())
        _push(c, s, d, rpm=1800, cur=1.05, duty=50, steps=45)
        r1 = d.recovery.evaluate("PHYSICAL", intervention_id=iv["intervention"]["intervention_id"], force=True)
        re = d.recovery.reevaluate_record("PHYSICAL", r1["current_record"]["recovery_id"], "auditor")
        assert re["current_record"]["parent_recovery_id"] == r1["current_record"]["recovery_id"]
        return re["overall"]["verdict"]

    def case_25(c, s, d):
        _push(c, s, d, rpm=1320, cur=2.85, duty=50, steps=15)
        iv = _record_p4_intervention(d, actual_at=c())
        _push(c, s, d, rpm=1800, cur=1.05, duty=50, steps=6)
        return d.recovery.evaluate("PHYSICAL", intervention_id=iv["intervention"]["intervention_id"], force=True)["overall"]["verdict"]

    def case_26(c, s, d):
        _push(c, s, d, rpm=1320, cur=2.85, duty=50, steps=15)
        iv = _record_p4_intervention(d, actual_at=c())
        _push(c, s, d, rpm=1800, cur=1.05, duty=50, steps=48)
        orig = d.anomaly.state
        d.anomaly.state = lambda m: {**orig(m), "anomalies": [{"signature": "thermal_creep", "lifecycle": "newly_detected", "severity": "warn", "title": "Housing warming"}]}
        return d.recovery.evaluate("PHYSICAL", intervention_id=iv["intervention"]["intervention_id"], force=True)["overall"]["verdict"]

    def case_27(c, s, d):
        import copy
        from torqva.telemetry.recording import recorder
        sim_svc = SimulationService()
        sim_svc.start("overload", 0.9, None, 42, 2000, inject_after_s=5)
        try:
            sim_svc.step(20)
            d_sim = sim_svc.diagnostics
            iv = d_sim.recommendation.record_intervention("SIMULATION", "sim", category="simulation_corrective_action", action_description="Reduced load in simulator", planned_only=False)
            tmpl = sim_svc.orch.buf[-1]
            for i in range(45):
                w = copy.copy(tmpl)
                w.t = float(sim_svc.orch.buf[-1].t) + 1.0
                w.rpm = 2000.0 + (2.0 if i % 2 == 0 else -2.0)
                w.current = 1.05 + (0.01 if i % 2 == 0 else -0.01)
                w.voltage = 24.0
                w.housing = 32.0
                w.duty = 50.0
                w.setpoint = 2000.0
                w.vib_rms = 0.04
                w.valid = True
                sim_svc.orch.buf.append(w)
            d_sim.anomaly.state = lambda m: {"anomalies": [], "reference": {"comparable": True, "active_version": "sim-c1"}, "reference_comparison": [], "sensor_quality": {}}
            res = d_sim.recovery.evaluate("SIMULATION", intervention_id=iv["intervention"]["intervention_id"], force=True)
            assert res["page7_handover"]["learning_suitability"] == "simulation_outcome"
            assert res["page7_handover"]["eligible_for_physical_model_training"] is False
            return res["overall"]["verdict"]
        finally:
            try:
                if (recorder.get_status() or {}).get("active"):
                    recorder.stop()
            except Exception:
                pass

    def case_28(c, s, d):
        _push(c, s, d, rpm=1320, cur=2.85, duty=50, steps=15)
        d.investigation.refresh("PHYSICAL")
        iv = _record_p4_intervention(d, actual_at=c())
        _push(c, s, d, rpm=1800, cur=1.05, duty=50, steps=48)
        snap = d.investigation.page6_handover("PHYSICAL", freeze=True)
        d.investigation.page6_handover = lambda *a, **kw: {**snap, "hypothesis_status": "CONFIRMED_UNRESOLVED"}
        res = d.recovery.evaluate("PHYSICAL", intervention_id=iv["intervention"]["intervention_id"], force=True)
        return res["overall"]["verdict"]

    suite = [
        ("01_sustained_recovery_ref", case_01, "RECOVERED"),
        ("02_early_improvement_only", case_02, "EARLY_IMPROVEMENT"),
        ("03_partial_recovery", case_03, "PARTIAL_RECOVERY"),
        ("04_failed_recovery", case_04, "NOT_RECOVERED"),
        ("05_deterioration", case_05, "DETERIORATED"),
        ("06_recurring_abnormality", case_06, "RECURRING"),
        ("07_delayed_thermal_recovery", case_07, "RECOVERED"),
        ("08_temporary_thermal_dip", case_08, "FAILED_OR_DET"),
        ("09_reduced_pwm", case_09, "NOT_COMPARABLE"),
        ("10_stopped_motor", case_10, "NOT_COMPARABLE"),
        ("11_disconnected_motor", case_11, "MONITORING_INTERRUPTED"),
        ("12_missing_rpm", case_12, "INCONCLUSIVE"),
        ("13_missing_temp", case_13, "INCONCLUSIVE"),
        ("14_flatlined_sensor", case_14, "INCONCLUSIVE"),
        ("15_sensor_restoration", case_15, "RECOVERED"),
        ("16_comm_restoration", case_16, "RECOVERED"),
        ("17_incompatible_ref_device", case_17, "NOT_COMPARABLE"),
        ("18_unavailable_ref_2way", case_18, "RECOVERED"),
        ("19_changed_supply_voltage", case_19, "NOT_COMPARABLE"),
        ("20_unconfirmed_exec", case_20, "INCONCLUSIVE"),
        ("21_overlapping_actions", case_21, "RECOVERED"),
        ("22_prediction_contradicted", case_22, "NOT_RECOVERED"),
        ("23_sensor_error_masking", case_23, "INCONCLUSIVE"),
        ("24_historical_reevaluation", case_24, "RECOVERED"),
        ("25_insufficient_duration", case_25, "MONITORING"),
        ("26_interrupted_by_new_warn", case_26, "IMPROVED"),
        ("27_sim_executed_recovery", case_27, "RECOVERED"),
        ("28_symptom_ok_unresolved_cause", case_28, "IMPROVED"),
    ]
    rows = []
    for nm, fn, exp in suite:
        r = run_case(nm, fn, exp)
        if exp == "FAILED_OR_DET":
            r["match"] = r["predicted"] in ("NOT_RECOVERED", "DETERIORATED")
            r["expected"] = r["predicted"] if r["match"] else "NOT_RECOVERED"
        rows.append(r)
    return {"total": len(rows), "correct": sum(1 for r in rows if r["match"]), "rows": rows}


def test_independent_28_scenario_benchmark(tmp_path):
    res = run_independent_28_benchmark(tmp_path)
    assert res["correct"] == 28, [r for r in res["rows"] if not r["match"]]


def test_passive_motion_vib_rms_acoustic_handover_safety(tmp_path):
    """Verify vib_rms, vib_o1 & sound_dbfs flow into pre/post stats and page7_handover without loosening safety gates."""
    clock, svc, diag = _make_diag(tmp_path)
    _activate_healthy_ref(clock, svc, device_id="RIG-REC")

    # Push pre-intervention window carrying physical 400 Hz vib_rms, vib_o1, and uncalibrated sound_dbfs
    for i in range(18):
        _push(clock, svc, diag, rpm=1340.0, cur=2.85, volt=24.0, housing=34.0, duty=50.0, steps=1, jitter=0.8)
        svc.bridge.model.history[-1]["vib_rms"] = 0.22 + (0.01 if i % 2 == 0 else -0.01)
        svc.bridge.model.history[-1]["vib_o1"] = 0.15 + (0.005 if i % 2 == 0 else -0.005)
        svc.bridge.model.history[-1]["sound_dbfs"] = -26.0 + (0.2 if i % 2 == 0 else -0.2)

    diag.investigation.refresh("PHYSICAL")
    iv = _record_p4_intervention(
        diag,
        category="mechanical_inspection",
        action_description="Aligned shaft coupling and verified rotor clearance",
        actual_at=clock(),
    )
    iid = iv["intervention"]["intervention_id"]

    # Push settled post-intervention window with improved vib_rms, vib_o1, and lower sound_dbfs
    for i in range(55):
        _push(clock, svc, diag, rpm=1802.0, cur=1.06, volt=24.0, housing=32.5, duty=50.0, steps=1, jitter=0.5)
        svc.bridge.model.history[-1]["vib_rms"] = 0.04 + (0.004 if i % 2 == 0 else -0.004)
        svc.bridge.model.history[-1]["vib_o1"] = 0.02 + (0.002 if i % 2 == 0 else -0.002)
        svc.bridge.model.history[-1]["sound_dbfs"] = -34.0 + (0.2 if i % 2 == 0 else -0.2)

    now = clock()
    svc.bridge.values["vib_rms"] = reading(0.04, True, now)
    svc.bridge.values["vib_o1"] = reading(0.02, True, now)
    svc.bridge.values["sound_dbfs"] = reading(-34.0, True, now)

    res = diag.recovery.evaluate("PHYSICAL", intervention_id=iid, force=True)
    ba_sigs = {r["signal"]: r for r in res["before_after"]}
    assert "vib_rms" in ba_sigs and ba_sigs["vib_rms"]["abs_delta_median"] < 0
    assert "vib_o1" in ba_sigs and ba_sigs["vib_o1"]["abs_delta_median"] < 0
    assert "sound_dbfs" in ba_sigs and ba_sigs["sound_dbfs"]["abs_delta_median"] < 0

    p7 = diag.recovery.page7_handover("PHYSICAL", res["current_record"]["recovery_id"])
    assert p7["contract_version"] == CONTRACT_PAGE7_OUT
    deltas = p7["post_intervention_evidence"].get("motion_acoustic_deltas") or {}
    assert "vib_rms" in deltas and deltas["vib_rms"]["abs_delta_median"] < 0
    assert "vib_o1" in deltas and deltas["vib_o1"]["abs_delta_median"] < 0
    assert "sound_dbfs" in deltas and deltas["sound_dbfs"]["uncalibrated"] is True
    # Safety gates MUST remain False for OPERATOR_REPORTED / unconfirmed hypothesis
    assert p7["eligible_for_physical_model_training"] is False
    assert p7["auto_retrain_permitted"] is False
    assert svc.bridge.writes == 0


def test_edge_neural_recovery_comparison_and_guards(tmp_path):
    """Page 6 exposes edge_comparison from edge_history, failing soft and treating stopped/invalid mics as not_assessable."""
    # 1. Unavailable edge_history fails soft cleanly
    c0, s0, d0 = _make_diag(tmp_path / "noedge")
    _push(c0, s0, d0, rpm=1340.0, cur=2.85, duty=50.0, steps=15)
    iv0 = _record_p4_intervention(d0, actual_at=c0())
    _push(c0, s0, d0, rpm=1800.0, cur=1.05, duty=50.0, steps=45)
    r0 = d0.recovery.evaluate("PHYSICAL", intervention_id=iv0["intervention"]["intervention_id"], force=True)
    assert r0["edge_comparison"]["available"] is False
    assert r0["edge_comparison"]["verdict"] == "not_assessable"
    assert r0["current_record"]["edge_comparison"]["verdict"] == "not_assessable"

    # 2. Comparable regime: lower score (bridge.model.edge_history), higher score (svc.edge_history), stopped motor, invalid mic
    c1, s1, d1 = _make_diag(tmp_path / "lower")
    s1.bridge.model.edge_history = collections.deque(maxlen=1800)
    for _ in range(16):
        _push(c1, s1, d1, rpm=1340.0, cur=2.85, duty=50.0, steps=1, jitter=0.6)
        s1.bridge.model.edge_history.append({"t": c1(), "score": 2.40, "state": 4, "threshold": 1.0, "rpm": 1340.0})
    iv1 = _record_p4_intervention(d1, actual_at=c1())
    for _ in range(50):
        _push(c1, s1, d1, rpm=1800.0, cur=1.05, duty=50.0, steps=1, jitter=0.4)
        s1.bridge.model.edge_history.append({"t": c1(), "score": 0.72, "state": 2, "threshold": 1.0, "rpm": 1800.0})
    r1 = d1.recovery.evaluate("PHYSICAL", intervention_id=iv1["intervention"]["intervention_id"], force=True)
    ec1 = r1["edge_comparison"]
    assert ec1["available"] is True
    assert ec1["advisory"] is True
    assert ec1["verdict"] == "lower"
    assert ec1["before"] == pytest.approx(2.4, abs=0.01)
    assert ec1["after"] == pytest.approx(0.72, abs=0.01)
    assert ec1["delta"] < 0 and ec1["same_regime"] is True
    rep1 = d1.recovery.export_report("PHYSICAL", recovery_id=r1["current_record"]["recovery_id"], fmt="json")
    assert rep1["section_e_results"]["edge_comparison"]["verdict"] == "lower"

    # Higher score via svc.edge_history
    c2, s2, d2 = _make_diag(tmp_path / "higher")
    s2.edge_history = []
    for _ in range(16):
        _push(c2, s2, d2, rpm=1600.0, cur=1.80, duty=50.0, steps=1, jitter=0.6)
        s2.edge_history.append({"t": c2(), "score": 0.80, "state": "NORMAL", "rpm": 1600.0})
    iv2 = _record_p4_intervention(d2, actual_at=c2())
    for _ in range(50):
        _push(c2, s2, d2, rpm=1600.0, cur=1.80, duty=50.0, steps=1, jitter=0.4)
        s2.edge_history.append({"t": c2(), "score": 2.15, "state": "ANOMALY", "rpm": 1600.0})
    r2 = d2.recovery.evaluate("PHYSICAL", intervention_id=iv2["intervention"]["intervention_id"], force=True)
    assert r2["edge_comparison"]["verdict"] == "higher"

    # Stopped motor -> not_assessable (never recovery)
    c3, s3, d3 = _make_diag(tmp_path / "stopped")
    s3.edge_history = []
    for _ in range(15):
        _push(c3, s3, d3, rpm=1340.0, cur=2.85, duty=50.0, steps=1)
        s3.edge_history.append({"t": c3(), "score": 2.30, "state": 4, "rpm": 1340.0})
    iv3 = _record_p4_intervention(d3, actual_at=c3())
    for _ in range(35):
        _push(c3, s3, d3, rpm=0.0, cur=0.0, duty=0.0, steps=1)
        s3.edge_history.append({"t": c3(), "score": None, "state": 1, "rpm": 0.0, "quality": "MOTOR_STOPPED"})
    r3 = d3.recovery.evaluate("PHYSICAL", intervention_id=iv3["intervention"]["intervention_id"], force=True)
    assert r3["edge_comparison"]["verdict"] == "not_assessable"
    assert r3["edge_comparison"]["after_state"] == "NOT_RUNNING"

    # Invalid / clipped microphone -> not_assessable (never recovery)
    c4, s4, d4 = _make_diag(tmp_path / "badmic")
    s4.edge_history = []
    for _ in range(15):
        _push(c4, s4, d4, rpm=1340.0, cur=2.85, duty=50.0, steps=1)
        s4.edge_history.append({"t": c4(), "score": 2.30, "state": 4, "rpm": 1340.0})
    iv4 = _record_p4_intervention(d4, actual_at=c4())
    for _ in range(45):
        _push(c4, s4, d4, rpm=1800.0, cur=1.05, duty=50.0, steps=1)
        s4.edge_history.append({"t": c4(), "score": 0.5, "state": 2, "rpm": 1800.0, "quality": "CLIPPED"})
    r4 = d4.recovery.evaluate("PHYSICAL", intervention_id=iv4["intervention"]["intervention_id"], force=True)
    assert r4["edge_comparison"]["verdict"] == "not_assessable"
    assert r4["edge_comparison"]["after_state"] == "UNAVAILABLE"

    # Demand shift (non-comparable regime) -> not_comparable
    c5, s5, d5 = _make_diag(tmp_path / "regime")
    s5.edge_history = []
    for _ in range(15):
        _push(c5, s5, d5, rpm=1340.0, cur=2.85, duty=55.0, steps=1)
        s5.edge_history.append({"t": c5(), "score": 2.30, "state": 4, "rpm": 1340.0})
    iv5 = _record_p4_intervention(d5, actual_at=c5())
    for _ in range(40):
        _push(c5, s5, d5, rpm=980.0, cur=1.05, duty=25.0, steps=1)
        s5.edge_history.append({"t": c5(), "score": 0.70, "state": 2, "rpm": 980.0})
    r5 = d5.recovery.evaluate("PHYSICAL", intervention_id=iv5["intervention"]["intervention_id"], force=True)
    assert r5["edge_comparison"]["verdict"] == "not_comparable"
    assert s1.bridge.writes == 0


def test_symptom_relief_after_a_commanded_drive_change_is_improved_never_recovered(tmp_path):
    """The same settled recovery as the full-recovery test, but the action was a device command (a speed change). The criteria pass, and the verdict is
    capped at IMPROVED with its own attribution: a commanded operating point can ease a symptom by itself, which is not a repaired fault."""
    clock, svc, diag = _make_diag(tmp_path)
    _activate_healthy_ref(clock, svc, device_id="RIG-REC")
    _push(clock, svc, diag, rpm=1340.0, cur=2.85, volt=24.0, housing=34.0, duty=50.0, steps=20, jitter=1.0)
    diag.investigation.refresh("PHYSICAL")
    svc.bridge.command_list = lambda: [{"id": 5, "action": "SET_SPEED", "params": {"rpm": 1000}, "state": "EXECUTED", "reasons": [], "ack_reason": "", "notes": []}]
    rec_iv = diag.recommendation.record_intervention(
        "PHYSICAL", "op_alice", category="manual_operating_adjustment", action_description="Reduced the speed target (device command #5)",
        intended_result="Relieve the load", actual_intervention_at=clock(), command_id=5,
    )
    iv = rec_iv["intervention"]
    assert iv["execution_provenance"] == "DEVICE_COMMAND" and iv["execution_state"] == "EXECUTED"
    _push(clock, svc, diag, rpm=1802.0, cur=1.06, volt=24.0, housing=32.5, duty=50.0, steps=60, dt=1.0, jitter=0.5)
    res = diag.recovery.evaluate("PHYSICAL", intervention_id=iv["intervention_id"], force=True)
    assert res["overall"]["verdict"] == "IMPROVED"
    assert res["overall"]["verdict"] != "RECOVERED"
    assert res["overall"].get("attribution_scope") == "observed_symptom_improvement_after_commanded_change"
    assert any("command to the drive" in x for x in (res["current_record"].get("limitations") or []))
    p7 = diag.recovery.page7_handover("PHYSICAL", res["current_record"]["recovery_id"])
    assert p7["auto_retrain_permitted"] is False
    assert p7["eligible_for_physical_model_training"] is False
    assert svc.bridge.writes == 0


def test_scenario_d_commanded_slowdown_with_lower_readings_is_never_recovered(tmp_path):
    """The brief's "successful symptom improvement" case, run realistically: the drive was at about 1,480 rpm with elevated current and temperature,
    a SET_SPEED 1,000 was commanded, and afterwards the readings at 1,000 rpm are lower. Whatever the engine concludes, it must not say RECOVERED:
    the new operating point explains the lower readings."""
    clock, svc, diag = _make_diag(tmp_path)
    _activate_healthy_ref(clock, svc, device_id="RIG-REC")
    _push(clock, svc, diag, rpm=1480.0, cur=2.85, volt=24.0, housing=36.0, duty=60.0, steps=20, jitter=1.0)
    diag.investigation.refresh("PHYSICAL")
    svc.bridge.command_list = lambda: [{"id": 9, "action": "SET_SPEED", "params": {"rpm": 1000}, "state": "EXECUTED", "reasons": [], "ack_reason": "", "notes": []}]
    iv = diag.recommendation.record_intervention(
        "PHYSICAL", "op_alice", category="manual_operating_adjustment", action_description="Reduced the speed target to 1000 rpm (device command #9)",
        actual_intervention_at=clock(), command_id=9,
    )["intervention"]
    _push(clock, svc, diag, rpm=1000.0, cur=1.3, volt=24.0, housing=32.0, duty=40.0, steps=60, dt=1.0, jitter=0.5)
    res = diag.recovery.evaluate("PHYSICAL", intervention_id=iv["intervention_id"], force=True)
    # Observed behaviour (this is the engine's own comparability rule, not loosened here): a different operating point is NOT_COMPARABLE, so the lower
    # readings are never read as an improvement. Consequence: Recovery Verification stays "inconclusive: not comparable" until a comparison at the
    # same operating point exists.
    assert res["overall"]["verdict"] == "NOT_COMPARABLE"
    assert res["current_record"]["comparability"]["classification"] == "DIFFERENT_OPERATING_CONDITION"
    assert svc.bridge.writes == 0
    # The three assessments on Page 6 need what the drive was asked to do, read from the bridge's record: the command, its target and its state.
    sel = res.get("selected_intervention") or next(x for x in res["interventions"] if x["intervention_id"] == iv["intervention_id"])
    assert sel["execution_provenance"] == "DEVICE_COMMAND"
    assert sel["command_id"] == 9 and sel["command_action"] == "SET_SPEED"
    assert sel["command_params"] == {"rpm": 1000}
    assert sel["execution_state"] == "EXECUTED"
    # Measured, not claimed: the readings after the action are at the requested speed, which is what Page 6 shows as "target reached".
    rpm_row = next(r for r in res["before_after"] if r["signal"] == "rpm")
    assert abs(rpm_row["after"]["median"] - 1000.0) <= 40.0


class _FakeOrch:
    """A stand-in for the simulator orchestrator: two command records and a session id, no motor, no port."""
    session = "S9"

    def records(self, kind):
        if kind == "command":
            return [{"id": 31, "action": "REDUCE_SPEED", "params": {"rpm": 1036}, "status": "ACCEPTED", "incident": "INC-001", "sent_at": 120.0, "acked_at": 121.0}]
        return []


def test_a_simulated_command_is_listed_under_the_unique_registry_incident_with_what_it_asked_for(tmp_path):
    """The simulator numbers its incidents INC-001 in every run. The recovery list must carry the registry's unique id (the one the diagnostic pages share),
    so the consistency check does not report a false 'incident mismatch', and it must say what the simulator was asked to do (found in the browser scenarios, 5 Dec)."""
    clock, svc, diag = _make_diag(tmp_path)
    reg_inc = diag.registry.signal("SIMULATION", "S9:INC-001", session="S9", severity="warn", state="DETECTED", title="Simulated incident S9/INC-001", summary="fixture",
                                   evidence={"kind": "simulation_record", "source": "SIMULATED", "key": "k", "summary": "INC-001: DETECTED", "data": {}})
    svc.orch = _FakeOrch()
    ivs = diag.recovery._collect_interventions("SIMULATION", {"all_incs": []})
    cmd = next(i for i in ivs if i["intervention_id"] == "SIMCMD-31")
    assert cmd["incident_id"] == reg_inc["id"] and cmd["incident_id"].startswith("SIM-INC-")
    assert cmd["command_action"] == "REDUCE_SPEED" and cmd["command_params"] == {"rpm": 1036} and cmd["execution_provenance"] == "SIMULATED_EXECUTION"
    assert cmd["actual_intervention_sim_t"] == 121.0                     # the simulation clock, so the readings that follow can be found
    # a pipeline id with no registry entry is passed through unchanged, never invented
    assert diag.recovery._registry_incident_id(_FakeOrch(), "INC-777") == "INC-777"
    assert diag.recovery._registry_incident_id(_FakeOrch(), None) is None


def test_meaningful_simulated_speed_reduction_and_passive_telemetry_refresh_without_duplicates(tmp_path):
    """End-to-end simulation check: meaningful SET_SPEED reduction records sim_t_before & command metadata, passive GET /recovery/state
    refreshes evidence cleanly without creating duplicate recovery records while waiting, and respects comparability rules."""
    from torqva.service import SimulationService
    from torqva.telemetry.recording import recorder

    svc = SimulationService()
    diag = svc.diagnostics
    try:
        svc.start("imbalance", 0.78, 1350.0, 1, 1500.0, inject_after_s=4, hardware_like_approval=True)
        svc.step(20)

        # First exercise a large meaningful demand reduction (1500 -> 1050 rpm): executes, records pre-step sim_t, and keeps comparability strict
        rec_large = diag.recommendation.apply_simulation_action(
            "SIMULATION", "op_alice", action="SET_SPEED", params={"rpm": 1050}, incident_id=None,
        )
        iv_large = rec_large["intervention"]
        assert iv_large["command_action"] == "SET_SPEED"
        assert iv_large["command_params"]["rpm"] == 1050.0
        assert iv_large["actual_intervention_sim_t"] == 20.0
        assert rec_large["receipt"]["previous_condition"]["rpm"] > 1400.0
        assert rec_large["receipt"]["observed_condition"]["rpm"] < 1150.0

        # Passive monitoring picks up post-step samples immediately (> 0 samples) and honestly reports DIFFERENT_OPERATING_CONDITION
        st_large = diag.recovery.evaluate("SIMULATION", intervention_id=iv_large["intervention_id"], force=False)
        assert st_large["current_record"]["post_n_samples"] >= 4
        assert st_large["current_record"]["comparability"]["classification"] == "DIFFERENT_OPERATING_CONDITION"
        assert st_large["overall"]["verdict"] == "NOT_COMPARABLE"

        # Next, start a fresh run with a gentle comparable trim (1500 -> 1410 rpm, clears_below_rpm=1430): starts in MONITORING, then RECOVERED passively
        svc.start("imbalance", 0.78, 1430.0, 2, 1500.0, inject_after_s=4, hardware_like_approval=True)
        svc.step(20)
        rec_comp = diag.recommendation.apply_simulation_action(
            "SIMULATION", "op_alice", action="SET_SPEED", params={"rpm": 1410}, incident_id=None,
        )
        iv_comp = rec_comp["intervention"]
        st1 = diag.recovery.evaluate("SIMULATION", intervention_id=iv_comp["intervention_id"], force=False)
        assert st1["overall"]["verdict"] in ("MONITORING", "EARLY_IMPROVEMENT")
        assert st1["current_record"]["post_n_samples"] >= 4
        recs_after_step4 = len([r for r in st1["history"] if r["intervention_id"] == iv_comp["intervention_id"]])

        # Arrival of additional fresh telemetry increments post samples passively without creating duplicate records in the same MONITORING verdict
        svc.step(5)
        st2 = diag.recovery.evaluate("SIMULATION", intervention_id=iv_comp["intervention_id"], force=False)
        assert st2["current_record"]["post_n_samples"] > st1["current_record"]["post_n_samples"]
        assert len([r for r in st2["history"] if r["intervention_id"] == iv_comp["intervention_id"]]) == recs_after_step4

        # Arrival of sustained telemetry (>= 20s) completes recovery automatically via passive monitoring
        svc.step(20)
        st3 = diag.recovery.evaluate("SIMULATION", intervention_id=iv_comp["intervention_id"], force=False)
        assert st3["overall"]["verdict"] == "RECOVERED"
        assert st3["current_record"]["post_n_samples"] >= 20
        assert st3["page7_handover"]["learning_suitability"] == "simulation_outcome"
    finally:
        try:
            svc.stop()
        except Exception:
            pass
        try:
            if svc.bridge.autoconnect is not None:
                svc.bridge.autoconnect.stop()
        except Exception:
            pass
        try:
            if (recorder.get_status() or {}).get("active"):
                recorder.stop()
        except Exception:
            pass
