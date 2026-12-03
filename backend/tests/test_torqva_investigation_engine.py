"""Comprehensive tests for Page 5 — Diagnostic Investigation Engine.

Covers:
1. Dynamic multi-category hypothesis generation across mechanical, electrical, thermal,
   sensor, communication, unfamiliar regime, concurrent multi-fault, and unknown cases.
2. Evidence dependency grouping (voltage + current + derived power never triple-counted).
3. Bayesian reasoning (SIMULATION calibrated posteriors + OOD/conflict honesty vs PHYSICAL
   qualitative evidence support with zero fabricated probabilities).
4. Temporal precedence cues (voltage dip before speed drop, current surge before heating).
5. Historical incident & session similarity (feature normalization, min >= 3 overlap, mode &
   provenance isolation, temporal leakage prevention).
6. Hypothesis revision history & initial-vs-current tracking, documented independent confirmation
   guard, operator observation provenance (sound_reported never measured audio telemetry),
   corrupt JSON quarantine recovery.
7. Simulation diagnostic experiments (T1/T3/T4/ADAPTIVE) strictly isolated to simulator copy
   and refused in PHYSICAL mode; passive zero bridge writes verified.
8. Cross-page integration (Page 1 findings, Page 4 page5-investigation-evidence-v1 & feedback,
   Page 6 page6-investigation-outcome-v1) & Page 5 Copilot compact context + claim validation.
9. Independent 12-scenario synthetic investigation quality benchmark (top-1, top-3, MRR,
   unsupported confirmation rate, false alarm / abstention, latency).
"""
from __future__ import annotations

import collections
import hashlib
import json
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from torqva.intelligence.copilot import Copilot, build_context, claims  # noqa: E402
from torqva.intelligence.diagnostics import DiagnosticsService  # noqa: E402
from torqva.intelligence.incidents import IncidentRegistry  # noqa: E402
from torqva.intelligence.investigation import (  # noqa: E402
    CONTRACT_PAGE6_OUT,
    InvestigationEngine,
    InvestigationError,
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
        self.status = {"state": "OK", "reason": "", "drive": "IDLE", "dev": "RIG-TEST", "fw": "3.2.6"}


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
            "device_id": "RIG-TEST",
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
        raise AssertionError("Page 5 Diagnostic Investigation must never send commands to the physical device")

    send_command = request_command = request_wifi_scan = request_ota = _forbid_write

    def command_list(self):
        return []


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
    diag = DiagnosticsService(svc, IncidentRegistry(inc_p, wall=clock), wall=clock, sessions_dir=(tmp_path / "sessions") if tmp_path else None)
    if tmp_path:
        diag.investigation = InvestigationEngine(diag, wall=clock, store_path=tmp_path / "inv.json")
    return clock, svc, diag


def _push(clock, svc, diag, *, rpm=1800.0, cur=1.0, volt=24.0, housing=32.0, duty=50.0, accel=0.02, valid_rpm=True, valid_housing=True, valid_cur=True, valid_volt=True, steps=1):
    for step_idx in range(steps):
        clock.t += 1.0
        now = clock()
        svc.bridge.model.history.append({
            "t": now,
            "rpm": rpm if valid_rpm else None,
            "current": cur if valid_cur else None,
            "voltage": volt if valid_volt else None,
            "power": (volt * cur) if (valid_volt and valid_cur) else None,
            "duty": duty,
            "setpoint": 1800.0,
            "housing": housing if valid_housing else None,
        })
        for j in range(4):
            mag = 1.0 + (accel if ((step_idx * 4 + j) % 2 == 0) else -accel)
            svc.bridge.model.accel_history.append((now + j * 0.1, mag))
        svc.bridge.values = {
            "rpm": reading(rpm, valid_rpm, now),
            "current": reading(cur, valid_cur, now),
            "voltage": reading(volt, valid_volt, now),
            "housing": reading(housing, valid_housing, now),
            "acceleration": reading(1.0 + accel, True, now),
            "duty": {"value": duty, "valid": True, "origin": "commanded", "received_unix": now},
        }
        diag.observe("PHYSICAL")


def test_dynamic_hypotheses_and_sensor_honesty_in_physical_mode(tmp_path):
    clock, svc, diag = _make_diag(tmp_path)
    # 1. Offline device -> communication/telemetry leading cleanly with zero bridge writes
    svc.bridge.handshake = False
    off = diag.investigation.refresh("PHYSICAL")
    assert off["hypotheses"][0]["category"] == "communication_telemetry_issue"
    assert off["overall"]["state"] == "WAITING_FOR_TELEMETRY"
    assert off["bayesian_inference"]["probability_calibrated"] is False
    assert svc.bridge.writes == 0

    # 2. Live normal baseline -> retains benign unknown/baseline status without inventing faults
    svc.bridge.handshake = True
    _push(clock, svc, diag, rpm=1800.0, cur=1.0, volt=24.0, housing=32.0, accel=0.02, steps=8)
    norm = diag.investigation.refresh("PHYSICAL")
    assert norm["hypotheses"][0]["category"] == "unknown_insufficient_evidence"

    # 3. Physical high motion variability -> must withhold imbalance vs looseness harmonic claims
    _push(clock, svc, diag, rpm=1790.0, cur=1.2, volt=24.0, housing=33.0, accel=0.22, steps=4)
    mot = diag.investigation.refresh("PHYSICAL")
    cats = [h["category"] for h in mot["hypotheses"]]
    assert "mechanical_imbalance" in cats
    assert "mechanical_mounting_looseness" in cats
    imb = next(h for h in mot["hypotheses"] if h["category"] == "mechanical_imbalance")
    assert "total acceleration variability only" in " ".join(imb["limitations"]).lower()
    assert imb["calibrated_probability"] is None
    assert svc.bridge.writes == 0


def test_dependency_grouping_prevents_derived_power_triple_counting(tmp_path):
    clock, svc, diag = _make_diag(tmp_path)
    _push(clock, svc, diag, rpm=1800.0, cur=1.0, volt=24.0, housing=32.0, steps=8)
    # High current + depressed RPM + normal voltage
    _push(clock, svc, diag, rpm=940.0, cur=3.4, volt=24.0, housing=35.0, steps=5)
    st = diag.investigation.refresh("PHYSICAL")
    mech = next(h for h in st["hypotheses"] if h["category"] == "mechanical_resistance_demand")
    # Derived power appears in context_and_neutral_evidence under same electrical_demand group (never extra independent group)
    assert any(e["signal"] == "power" and e["relation"] == "NEUTRAL" for e in mech["context_and_neutral_evidence"])
    assert mech["independent_evidence_groups"].count("electrical_demand") == 1
    assert "not a confirmed bearing failure" in mech["explanation"].lower()


def test_temporal_precedence_and_voltage_supply_vs_mechanical(tmp_path):
    clock, svc, diag = _make_diag(tmp_path)
    _push(clock, svc, diag, rpm=1800.0, cur=1.1, volt=24.0, housing=32.0, steps=6)
    # Voltage drops FIRST (4 steps before speed drops materially)
    _push(clock, svc, diag, rpm=1700.0, cur=1.2, volt=18.8, housing=32.2, steps=4)
    _push(clock, svc, diag, rpm=1150.0, cur=1.3, volt=18.6, housing=32.4, steps=4)
    st = diag.investigation.refresh("PHYSICAL")
    assert st["hypotheses"][0]["category"] == "power_supply_instability"
    assert st["temporal_analysis"]["available"] is True
    assert any("voltage" in c.lower() for c in st["temporal_analysis"]["cues"])
    assert "not independently prove causation" in st["temporal_analysis"]["note"].lower() or "never independently proves causation" in st["temporal_analysis"]["note"].lower()


def test_missing_sensor_fallback_recovery_and_revision_history(tmp_path):
    clock, svc, diag = _make_diag(tmp_path)
    _push(clock, svc, diag, rpm=1800.0, cur=1.0, volt=24.0, housing=32.0, steps=8)
    # Initial anomaly: high current + low RPM
    _push(clock, svc, diag, rpm=920.0, cur=3.3, volt=24.0, housing=34.0, steps=4)
    st1 = diag.investigation.refresh("PHYSICAL")
    init_cat = st1["initial_vs_current"]["initial_leading"]

    # Now RPM sensor drops out completely -> rpm_sensor_issue enters and revision history tracks evolution
    _push(clock, svc, diag, rpm=0.0, cur=1.2, volt=24.0, housing=34.5, valid_rpm=False, steps=4)
    st2 = diag.investigation.refresh("PHYSICAL")
    cats2 = [h["category"] for h in st2["hypotheses"]]
    assert "rpm_sensor_issue" in cats2
    # Missing RPM in matrix is None (not treated as contradicting)
    mat = st2["evidence_matrix"]
    rpm_idx = mat["columns"].index("RPM")
    assert all(row[rpm_idx] is None for row in mat["values"])
    assert len(st2["revisions"]) >= 1

    # Sensor recovers automatically -> clears rpm_sensor_issue priority cleanly
    _push(clock, svc, diag, rpm=1800.0, cur=1.0, volt=24.0, housing=33.0, valid_rpm=True, steps=6)
    st3 = diag.investigation.refresh("PHYSICAL")
    assert st3["hypotheses"][0]["category"] != "rpm_sensor_issue"


def test_historical_similarity_provenance_and_regime_isolation(tmp_path):
    clock, svc, diag = _make_diag(tmp_path)
    sdir = tmp_path / "sessions"
    sdir.mkdir(parents=True, exist_ok=True)
    # Compatible physical unverified session (older than clock)
    s1 = sdir / "20261128_100000_phys_ok"
    s1.mkdir()
    (s1 / "session.json").write_text(json.dumps({
        "session_id": "S-PHYS-01",
        "mode": "PHYSICAL",
        "started_at_unix": clock() - 5000,
        "stopped_at_unix": clock() - 4800,
        "summary": {"rpm_mean": 1750.0, "current_mean": 1.15, "voltage_mean": 23.9, "housing_mean": 33.0, "duty_mean": 50.0, "headline": "Prior unverified drag episode"},
    }), encoding="utf-8")
    # Incompatible SIMULATION session -> must NEVER appear in PHYSICAL mode similarity!
    s2 = sdir / "20261128_110000_sim_fault"
    s2.mkdir()
    (s2 / "session.json").write_text(json.dumps({
        "session_id": "S-SIM-99",
        "mode": "SIMULATION",
        "started_at_unix": clock() - 4000,
        "stopped_at_unix": clock() - 3800,
        "summary": {"rpm_mean": 1750.0, "current_mean": 1.15, "voltage_mean": 23.9, "housing_mean": 33.0, "duty_mean": 50.0},
    }), encoding="utf-8")
    # Future timestamp session -> excluded (temporal leakage prevention)
    s3 = sdir / "20261129_999999_future"
    s3.mkdir()
    (s3 / "session.json").write_text(json.dumps({
        "session_id": "S-PHYS-FUTURE",
        "mode": "PHYSICAL",
        "started_at_unix": clock() + 9999,
        "stopped_at_unix": clock() + 10100,
        "summary": {"rpm_mean": 1750.0, "current_mean": 1.15, "voltage_mean": 23.9, "housing_mean": 33.0},
    }), encoding="utf-8")

    _push(clock, svc, diag, rpm=1780.0, cur=1.2, volt=24.0, housing=33.0, steps=6)
    sim = diag.investigation.similar_cases("PHYSICAL")
    cids = [c["case_id"] for c in sim["cases"]]
    assert "S-PHYS-01" in cids
    assert "S-SIM-99" not in cids
    assert "S-PHYS-FUTURE" not in cids
    assert sim["verified_physical_available"] is False


def test_operator_observations_documented_confirmation_and_corrupt_recovery(tmp_path):
    clock, svc, diag = _make_diag(tmp_path)
    _push(clock, svc, diag, rpm=1800.0, cur=1.0, volt=24.0, housing=32.0, steps=8)
    _push(clock, svc, diag, rpm=920.0, cur=3.5, volt=24.0, housing=35.5, steps=4)
    st = diag.investigation.refresh("PHYSICAL")
    mech = next(h for h in st["hypotheses"] if h["category"] == "mechanical_resistance_demand")

    # Recording sound_reported observation never fabricates acoustic telemetry or CONFIRMED status
    obs_res = diag.investigation.record_observation(
        "PHYSICAL", "engineer",
        category="sound_reported",
        observation="Audible intermittent mechanical rubbing near coupling",
        target_hypothesis_id=mech["hypothesis_id"],
    )
    assert obs_res["observation"]["provenance"] == "OPERATOR_REPORTED"
    assert "never promotes subjective notes into sensor readings" in obs_res["observation"]["limitation"].lower()
    st_after = obs_res["investigation"]
    mech_after = next(h for h in st_after["hypotheses"] if h["hypothesis_id"] == mech["hypothesis_id"])
    assert mech_after["status"] != "CONFIRMED"

    # Confirmation without independent verification_source / evidence_ref fails cleanly
    with pytest.raises(InvestigationError):
        diag.investigation.confirm_hypothesis("PHYSICAL", mech["hypothesis_id"], "engineer", verification_source="x", evidence_ref="")

    # Documented independent confirmation succeeds and persists
    conf = diag.investigation.confirm_hypothesis(
        "PHYSICAL", mech["hypothesis_id"], "engineer",
        verification_source="Bench disassembly inspection",
        evidence_ref="Log #2026-11-29-B",
    )
    assert conf["hypothesis"]["status"] == "CONFIRMED"
    assert diag.investigation.page6_handover("PHYSICAL")["contract_version"] == CONTRACT_PAGE6_OUT

    # Corrupt store quarantine
    cpath = tmp_path / "broken_inv.json"
    cpath.write_text("{corrupt", encoding="utf-8")
    reloaded = InvestigationEngine(diag, wall=clock, store_path=cpath)
    assert reloaded.state("PHYSICAL")["mode"] == "PHYSICAL"
    assert (tmp_path / "broken_inv.corrupt").exists()


def test_physical_blocks_experiments_and_simulation_runs_isolated_copy_and_http_rbac():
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
        # Physical experiment strictly refused
        r_phys_exp = client.post("/api/torqva/investigation/experiments?mode=PHYSICAL", json={"pattern": "T1"}, headers=oh)
        assert r_phys_exp.status_code == 400

        # Simulation imbalance scenario -> Page 5 Bayesian + knowledge graph + experiment T1
        assert client.post("/api/torqva/simulation/start", json={"fault": "imbalance", "severity": 0.55, "inject_after_s": 5, "seed": 7, "setpoint_rpm": 1800, "require_human_approval": True}, headers=oh).status_code == 200
        client.post("/api/torqva/simulation/step", json={"seconds": 12}, headers=oh)

        r_run = client.post("/api/torqva/investigation/run?mode=SIMULATION", json={"method": "multisensor_dependency", "objective": "Inspect simulated overload"}, headers=vh)
        assert r_run.status_code == 200
        body = r_run.json()
        assert body["mode"] == "SIMULATION"
        assert len(body["hypotheses"]) >= 2
        assert len(body["knowledge_graph"]["nodes"]) >= 4
        assert body["page6_handover"]["contract_version"] == CONTRACT_PAGE6_OUT

        # Viewer forbidden from operator mutations
        assert client.post("/api/torqva/investigation/observations?mode=SIMULATION", json={"category": "visual_inspection", "observation": "Check coupling"}, headers=vh).status_code == 403
        assert client.post("/api/torqva/investigation/experiments?mode=SIMULATION", json={"pattern": "T1"}, headers=vh).status_code == 403

        # Operator runs simulation experiment T1 on copied simulator
        t_before = svc.orch.now
        r_exp = client.post("/api/torqva/investigation/experiments?mode=SIMULATION", json={"pattern": "T1"}, headers=oh)
        assert r_exp.status_code == 200
        assert svc.orch.now == t_before  # live simulator time untouched!
        assert r_exp.json()["experiment"]["status"] in ("COMPLETED", "INCONCLUSIVE")
    finally:
        if svc.bridge.autoconnect is not None:
            svc.bridge.autoconnect.stop()


def test_copilot_tests_page_context_size_and_claim_guards(tmp_path):
    clock, svc, diag = _make_diag(tmp_path)
    _push(clock, svc, diag, rpm=1800.0, cur=1.0, volt=24.0, housing=32.0, steps=8)
    _push(clock, svc, diag, rpm=920.0, cur=3.5, volt=24.0, housing=35.5, steps=4)
    diag.investigation.refresh("PHYSICAL")

    ctx, chips = build_context(
        diag, "PHYSICAL", "tests",
        ("condition", "measurements", "readiness", "findings"),
        selection={"kind": "graph_node", "id": "sig:current", "label": "Motor current: 3.5 A", "type": "sensor_measurement"},
    )
    raw = json.dumps(ctx, ensure_ascii=False, default=str)
    assert len(raw.encode("utf-8")) < 3600
    assert any(c["key"] == "investigation" for c in chips)
    assert ctx["investigation"]["selected_graph"]["id"] == "sig:current"

    bad1 = claims("This is a confirmed root cause with 100% certain fault.", "ABNORMAL_BEHAVIOR_DETECTED", "PHYSICAL", inv_ctx=ctx["investigation"])
    assert "unverified root-cause confirmation claim" in bad1
    bad2 = claims("Temporal precedence proves causation directly.", "ABNORMAL_BEHAVIOR_DETECTED", "PHYSICAL", inv_ctx=ctx["investigation"])
    assert "unsupported causal proof claim" in bad2
    bad3 = claims("The calibrated physical Bayesian probability is 0.9.", "ABNORMAL_BEHAVIOR_DETECTED", "PHYSICAL", inv_ctx=ctx["investigation"])
    assert "uncalibrated physical Bayesian claim" in bad3


def test_independent_synthetic_investigation_quality_benchmark(tmp_path):
    """Independent 10-scenario engineering quality benchmark measuring Top-1, Top-3, MRR,
    unsupported confirmation rate, abstention on unknown/missing, and evaluation latency."""
    scenarios = [
        ("offline", dict(handshake=False, expect="communication_telemetry_issue")),
        ("normal", dict(rpm=1800.0, cur=1.0, volt=24.0, housing=32.0, accel=0.02, expect="unknown_insufficient_evidence")),
        ("mech_drag", dict(rpm=920.0, cur=3.5, volt=24.0, housing=35.0, accel=0.04, expect="mechanical_resistance_demand")),
        ("supply_low", dict(rpm=1350.0, cur=1.2, volt=18.9, housing=32.5, accel=0.03, expect="power_supply_instability")),
        ("supply_high", dict(rpm=1920.0, cur=1.1, volt=26.1, housing=32.5, accel=0.03, expect="power_supply_instability")),
        ("thermal_cooling", dict(rpm=1800.0, cur=1.3, volt=24.0, housing=52.0, accel=0.02, expect="insufficient_cooling_thermal")),
        ("rpm_sensor", dict(rpm=0.0, cur=1.3, volt=24.0, housing=32.5, valid_rpm=False, expect="rpm_sensor_issue")),
        ("ina219_sensor", dict(rpm=1800.0, cur=0.0, volt=0.0, housing=32.5, valid_cur=False, valid_volt=False, expect="electrical_sensor_issue")),
        ("temp_sensor", dict(rpm=1800.0, cur=1.1, volt=24.0, housing=0.0, valid_housing=False, expect="temperature_sensor_issue")),
        ("multi_concurrent", dict(rpm=900.0, cur=3.5, volt=18.9, housing=52.5, accel=0.22, expect="multiple_concurrent_abnormalities")),
    ]
    top1_hits = 0
    top3_hits = 0
    mrr_sum = 0.0
    unsupported_confirmed = 0
    latencies_ms = []

    for name, sp in scenarios:
        sdir = tmp_path / name
        sdir.mkdir(parents=True, exist_ok=True)
        clock, svc, diag = _make_diag(sdir)
        svc.bridge.handshake = sp.get("handshake", True)
        if svc.bridge.handshake:
            _push(clock, svc, diag, rpm=1800.0, cur=1.0, volt=24.0, housing=32.0, accel=0.02, steps=6)
            _push(
                clock, svc, diag,
                rpm=sp.get("rpm", 1800.0), cur=sp.get("cur", 1.0), volt=sp.get("volt", 24.0),
                housing=sp.get("housing", 32.0), accel=sp.get("accel", 0.02),
                valid_rpm=sp.get("valid_rpm", True), valid_cur=sp.get("valid_cur", True),
                valid_volt=sp.get("valid_volt", True), valid_housing=sp.get("valid_housing", True),
                steps=4,
            )
        t0 = time.perf_counter()
        st = diag.investigation.refresh("PHYSICAL")
        latencies_ms.append((time.perf_counter() - t0) * 1000.0)
        cats = [h["category"] for h in st["hypotheses"]]
        if cats[0] == sp["expect"]:
            top1_hits += 1
        if sp["expect"] in cats[:3]:
            top3_hits += 1
        if sp["expect"] in cats:
            mrr_sum += 1.0 / (cats.index(sp["expect"]) + 1)
        if any(h["status"] == "CONFIRMED" for h in st["hypotheses"]):
            unsupported_confirmed += 1
        assert svc.bridge.writes == 0

    assert top1_hits >= 8
    assert top3_hits == len(scenarios)
    assert (mrr_sum / len(scenarios)) >= 0.85
    assert unsupported_confirmed == 0
    assert max(latencies_ms) < 250.0


def test_multi_label_concurrent_reasoning_and_dependency_dedup(tmp_path):
    clock, svc, diag = _make_diag(tmp_path)
    _push(clock, svc, diag, rpm=1800.0, cur=1.0, volt=24.0, housing=32.0, accel=0.02, steps=6)
    _push(clock, svc, diag, rpm=900.0, cur=3.6, volt=18.8, housing=52.5, accel=0.22, steps=5)
    st = diag.investigation.refresh("PHYSICAL")
    cfa = st["concurrent_fault_analysis"]
    assert cfa["multi_label_applicable"] is True
    assert cfa["coexisting_count"] >= 2
    assert cfa["single_fault_exclusivity_holds"] is False

    # Repeated observations of the same category never stack weights past single category cap
    mech_id = next(h["hypothesis_id"] for h in st["hypotheses"] if h["category"] == "mechanical_resistance_demand")
    s0 = next(h["support_score"] for h in st["hypotheses"] if h["hypothesis_id"] == mech_id)
    for k in range(3):
        res = diag.investigation.record_observation(
            "PHYSICAL", "engineer", category="sound_reported",
            observation=f"Grinding sound check #{k}", target_hypothesis_id=mech_id,
        )
    s1 = next(h["support_score"] for h in res["investigation"]["hypotheses"] if h["hypothesis_id"] == mech_id)
    # Repeating the exact same observation category 3x yields at most one operator_observation contribution
    res_dup = res["investigation"]
    mech_h = next(h for h in res_dup["hypotheses"] if h["hypothesis_id"] == mech_id)
    op_items = [e for e in mech_h["supporting_evidence"] if e.get("evidence_group") == "operator_observation"]
    assert len(op_items) == 1
    assert s1 >= s0


def test_similarity_rejects_nominal_setpoint_illusion_and_handover_freezes(tmp_path):
    clock, svc, diag = _make_diag(tmp_path)
    sess_dir = tmp_path / "sessions" / "20261129_120000_physical"
    sess_dir.mkdir(parents=True, exist_ok=True)
    # Healthy prior session sharing identical nominal RPM/voltage/duty but low current/temp/motion
    (sess_dir / "session.json").write_text(json.dumps({
        "session_id": "20261129_120000_physical",
        "mode": "PHYSICAL",
        "device_id": "RIG-TEST",
        "ended_at": clock() - 120.0,
        "summary": {"mean_rpm": 1800.0, "mean_current": 1.0, "mean_voltage": 24.0, "housing_mean": 31.0, "duty_mean": 50.0, "accel_var_mean": 0.02},
    }), encoding="utf-8")
    diag.sessions = lambda mode, include_excluded=True: [{"id": "20261129_120000_physical", "mode": "PHYSICAL", "end": clock() - 120.0, "device_id": "RIG-TEST"}]

    _push(clock, svc, diag, rpm=1800.0, cur=1.0, volt=24.0, housing=32.0, accel=0.02, steps=6)
    _push(clock, svc, diag, rpm=1790.0, cur=1.1, volt=24.0, housing=54.0, accel=0.02, steps=4)
    st = diag.investigation.refresh("PHYSICAL")
    sim = st["similar_cases"]["cases"]
    # Current/voltage/RPM/duty overlap exists, ensure healthy comparison with dissimilar thermal channel isn't ranked High >=0.80
    if sim:
        assert sim[0]["similarity_score"] < 0.80

    # Frozen Page 6 handover survives revision + JSON reload without being rewritten
    lead_id = st["hypotheses"][0]["hypothesis_id"]
    ho1 = diag.investigation.page6_handover("PHYSICAL", freeze=True)
    assert ho1["snapshot_id"] is not None
    assert ho1["confirmation_provenance"] == "UNCONFIRMED_SUSPECTED_ONLY"
    assert ho1["recovery_verdict_computed"] is False
    assert ho1["model_applicability"]["eligible_learning_evidence"] is False

    # Later confirmation revises active state, while earlier frozen snapshot stays untouched on reload
    diag.investigation.confirm_hypothesis("PHYSICAL", lead_id, "engineer", verification_source="Thermal IR probe", evidence_ref="IR-99")
    reloaded = InvestigationEngine(diag, wall=clock, store_path=tmp_path / "inv.json")
    old_snap = reloaded.page6_handover("PHYSICAL", snapshot_id=ho1["snapshot_id"])
    assert old_snap["confirmation_provenance"] == "UNCONFIRMED_SUSPECTED_ONLY"
    assert old_snap["hypothesis_status"] != "CONFIRMED"


def test_sensor_fallback_recovery_and_copilot_offline_fastpath(tmp_path):
    clock, svc, diag = _make_diag(tmp_path)
    _push(clock, svc, diag, rpm=1800.0, cur=1.0, volt=24.0, housing=32.0, accel=0.02, steps=6)
    # Hall RPM dropout -> missing signal neutral, rpm_sensor_issue generated
    _push(clock, svc, diag, rpm=0.0, cur=1.1, volt=24.0, housing=32.5, valid_rpm=False, steps=3)
    st_drop = diag.investigation.refresh("PHYSICAL")
    assert "rpm" in st_drop["sensor_quality"]["missing_signals"]
    assert st_drop["bayesian_inference"]["probability_calibrated"] is False

    # Sensor restoration clears missing RPM
    _push(clock, svc, diag, rpm=1800.0, cur=1.0, volt=24.0, housing=32.0, valid_rpm=True, steps=5)
    diag.anomaly.evaluate("PHYSICAL")
    st_rec = diag.investigation.refresh("PHYSICAL")
    assert "rpm" not in st_rec["sensor_quality"]["missing_signals"]

    # Disconnected physical fast-path answers immediately with validation.ok=True
    svc.bridge.handshake = False
    diag.investigation.refresh("PHYSICAL")
    cp = Copilot(diag, ROOT)
    evs = list(cp.chat(mode="PHYSICAL", page="tests", question="Why is no fault confirmed?", include=("condition", "measurements", "readiness", "findings"), use_model=True))
    assert evs[-1]["fast_path"] == "deterministic_offline_authoritative"
    assert evs[-1]["fallback"] is False
    assert evs[-1]["validation"]["ok"] is True


def test_400hz_vibration_orders_and_uncorroborated_acoustic_abstention(tmp_path):
    clock, svc, diag = _make_diag(tmp_path)
    _push(clock, svc, diag, rpm=1800.0, cur=1.0, volt=24.0, housing=32.0, accel=0.02, steps=8)

    # 1. Uncorroborated INMP441 acoustic spike + clipping must remain strictly contextual / insufficient
    now = clock()
    svc.bridge.snapshot = lambda: {
        "connection": "CONNECTED",
        "handshake": True,
        "origin": "physical_device",
        "device_id": "RIG-TEST",
        "telemetry_fresh": True,
        "telemetry_age_s": 0.1,
        "last_rx_unix": clock(),
        "values": dict(svc.bridge.values),
        "audio": {"valid": True, "clipping": True, "cal_status": "UNCCALIBRATED_DBFS"},
        "stop_reason": None,
        "state_label": "PHYSICAL DEVICE CONNECTED",
        "counters": {"frames": 60},
    }
    for _ in range(5):
        clock.t += 1.0
        t_now = clock()
        svc.bridge.model.history.append({
            "t": t_now, "rpm": 1800.0, "current": 1.0, "voltage": 24.0,
            "power": 24.0, "duty": 50.0, "setpoint": 1800.0, "housing": 32.0,
            "sound_dbfs": -12.0, "sound_dom_freq": 420.0, "sound_centroid": 680.0,
        })
        svc.bridge.values.update({
            "rpm": reading(1800.0, True, t_now),
            "current": reading(1.0, True, t_now),
            "voltage": reading(24.0, True, t_now),
            "housing": reading(32.0, True, t_now),
            "acceleration": reading(1.02, True, t_now),
            "duty": {"value": 50.0, "valid": True, "origin": "commanded", "received_unix": t_now},
            "sound_dbfs": reading(-12.0, True, t_now),
            "sound_dom_freq": reading(420.0, True, t_now),
            "sound_centroid": reading(680.0, True, t_now),
        })
        diag.observe("PHYSICAL")

    st_aud = diag.investigation.refresh("PHYSICAL")
    assert st_aud["hypotheses"][0]["category"] == "unknown_insufficient_evidence"
    assert not any(h["status"] in ("SUPPORTED", "STRONGLY_SUPPORTED", "CONFIRMED") for h in st_aud["hypotheses"])
    assert st_aud["sensor_quality"]["audio_clipping"] is True
    assert st_aud["calibration_readiness"]["probability_calibrated"] is False
    assert len(st_aud["calibration_readiness"]["future_physical_learning_requirements"]) >= 2

    # 2. 400 Hz ADXL345 FIFO vib_rms + vib_o1 shaft-order dominance feeds mechanical hypotheses cleanly
    clock.t += 1.0
    t_v = clock()
    svc.bridge.values.update({
        "vib_rms": reading(0.28, True, t_v),
        "vib_peak": reading(0.65, True, t_v),
        "vib_dom_freq": reading(30.0, True, t_v),
        "vib_o1": reading(0.21, True, t_v),
        "vib_o2": reading(0.04, True, t_v),
        "vib_o3": reading(0.02, True, t_v),
    })
    st_vib = diag.investigation.refresh("PHYSICAL")
    assert st_vib["sensor_quality"]["motion_signal"] == "vib_rms"
    imb = next(h for h in st_vib["hypotheses"] if h["category"] == "mechanical_imbalance")
    assert any(e.get("signal") == "vib_o1" for e in imb["supporting_evidence"])
    assert any(e.get("signal") == "vib_rms" for e in imb["supporting_evidence"])
    assert imb["independent_evidence_groups"].count("vibration_motion") == 1
    assert not any(h["status"] == "CONFIRMED" for h in st_vib["hypotheses"])


def test_stale_sensors_and_degraded_telemetry_surface_in_investigation(tmp_path):
    clock, svc, diag = _make_diag(tmp_path)
    _push(clock, svc, diag, rpm=1800.0, cur=1.2, volt=24.0, housing=32.0, accel=0.08, steps=6)
    orig_snap = svc.bridge.snapshot

    def stale_snap():
        snap = orig_snap()
        snap["connection"] = "CONNECTED"
        snap["handshake"] = True
        snap["origin"] = "physical_device"
        snap["device_id"] = "RIG-STALE"
        snap["telemetry_fresh"] = True
        snap["telemetry_age_s"] = 0.2
        snap["last_rx_unix"] = clock()
        snap["vib"] = {"overruns": 2}
        snap["audio"] = {"clipping": True}
        return snap

    svc.bridge.snapshot = stale_snap
    clock.t += 1.0
    t_now = clock()
    svc.bridge.values = {
        "rpm": reading(1800.0, True, t_now),
        "current": {"value": 1.2, "valid": True, "stale": True, "age_s": 14.0, "origin": "physical_device", "received_unix": t_now - 14.0},
        "voltage": reading(24.0, True, t_now),
        "housing": reading(32.0, True, t_now),
        "acceleration": reading(0.08, True, t_now),
        "duty": {"value": 50.0, "valid": True, "origin": "commanded", "received_unix": t_now},
    }
    res = diag.investigation.refresh("PHYSICAL")
    assert res["edge_digest"] is None
    assert "current" in res["sensor_quality"]["stale_signals"]
    assert res["sensor_quality"]["vib_overruns"] == 2
    assert res["sensor_quality"]["audio_clipping"] is True
    assert res["overall"]["state"] == "LIMITED_BY_MISSING_SENSORS"
    assert any(h["category"] == "electrical_sensor_issue" for h in res["hypotheses"])
