"""Phase 2 corrections, anomaly detection: one stated authority per operating context, and Layer B (the statistical layer) stays because PHYSICAL mode has no other detector.

The audit behind this file (docs/reports/ai-intelligence-v2): the page's statistical layer is part of `AnomalyEngine`, which is the only anomaly detector of PHYSICAL mode (the C1
detector and the hypothesis stack do not run on physical telemetry). In SIMULATION the operational result is the active simulation detector's plus the engineering rules (Phase 2
approval: no contradictory verdicts from several detectors); Layers B to D are supporting observations, and an unsupported condition gives insufficient evidence.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from torqva.intelligence.anomaly import AnomalyEngine, operational_contributions, operational_signals            # noqa: E402
from torqva.intelligence.bench_harness import Rig            # noqa: E402
from torqva.service import SimulationService            # noqa: E402

SRC = (ROOT / "backend/torqva/intelligence/anomaly.py").read_text(encoding="utf-8")
PAGE = (ROOT / "frontend/src/pages/diagnostics/AnomalyDetectionPage.jsx").read_text(encoding="utf-8")


def test_physical_mode_names_the_engine_as_its_only_detector():
    a = AnomalyEngine._authority("PHYSICAL", {"rpm": {"z_basis": "regime_rolling"}, "current": {"z_basis": "rolling_window"}}, {"available": False}, online=True)
    assert a["detector"] == "page2_layers_a_to_d" and a["mode"] == "PHYSICAL"
    assert "only anomaly detector" in a["explanation"]
    assert a["layer_b_bases"] == {"regime_rolling": 1, "rolling_window": 1}


def test_simulation_mode_has_one_operational_detector_and_says_the_other_layers_are_supporting():
    a = AnomalyEngine._authority("SIMULATION", {"rpm": {"z_basis": "simulation_c1_bin"}}, {"available": True}, online=True)
    assert a["detector"] == "simulation_c1" and a["multivariate_source"] == "simulation_c1" and a["verdict"] == "assessed"
    assert "not independent" in a["explanation"] and "supporting observations" in a["explanation"] and "not promoted" in a["explanation"]
    none = AnomalyEngine._authority("SIMULATION", {}, {"available": False}, online=True, insufficient="no score")
    assert none["detector"] == "simulation_c1" and none["multivariate_source"] is None and none["verdict"] == "insufficient_evidence"


B_FINDING = {"signature": "ANOMALY_STAT_RPM", "layer": "Layer B (Statistical)", "method": "robust z", "title": "Speed deviates", "severity": "warn", "affected_signals": ["rpm"],
             "deviation": "6.0 sigma", "summary": "speed deviates", "evidence": ["z = 6.0"]}


def _with_statistical_finding(engine, monkeypatch):
    """Layer B fires on every window, whatever the active detector says: the contradiction the page must not present."""
    real = engine._layer_b_stats

    def fake(*a, **k):
        stats, found = real(*a, **k)
        for v in stats.values():
            v["robust_z"] = 6.0
        return stats, [*found, dict(B_FINDING)]
    monkeypatch.setattr(engine, "_layer_b_stats", fake)


def _sim(fault, sev, steps, **kw):
    svc = SimulationService(store=":memory:")
    svc.start(fault, sev, None, 7, 1500.0, 30, False, params_override={"bus_voltage_mode": "bench_12v"}, **kw)
    svc.step(steps)
    return svc


def test_a_statistical_deviation_never_contradicts_the_active_simulation_detector(monkeypatch):
    svc = _sim(None, 0.0, 28)
    eng = svc.diagnostics.anomaly
    _with_statistical_finding(eng, monkeypatch)
    for _ in range(8):
        svc.step(1)
        r = eng.evaluate("SIMULATION", sync_incidents=True)
    assert r["multivariate"]["anomalous"] is False and r["overall"]["state"] == "NOMINAL" and r["anomalies"] == []
    assert "ANOMALY_STAT_RPM" in [o["signature"] for o in r["supporting_observations"]] and all(o["operational"] is False for o in r["supporting_observations"])
    assert "ANOMALY_STAT_RPM" not in [i["signature"] for i in svc.diagnostics.registry.list("SIMULATION")], "a supporting observation raises no incident"
    assert r["signals"]["rpm"]["robust_z"] == 6.0, "the page still shows the deviation"
    assert operational_signals(r)["rpm"]["robust_z"] is None, "no other engine builds a second verdict from it"


def test_a_fault_the_active_detector_sees_is_the_operational_result():
    r = _sim("imbalance", 0.8, 60).diagnostics.anomaly.evaluate("SIMULATION")
    assert r["multivariate"]["anomalous"] is True and "ANOMALY_MULTIVARIATE_SHIFT" in [a["signature"] for a in r["anomalies"]]
    assert r["overall"]["state"] not in ("NOMINAL", "INSUFFICIENT_EVIDENCE") and r["authority"]["signals_operational"] is True


def test_an_unsupported_condition_gives_insufficient_evidence_and_no_automatic_speed_change():
    svc = _sim("imbalance", 0.8, 80, noise_scale=2.0)
    r = svc.diagnostics.anomaly.evaluate("SIMULATION")
    assert svc._domain["validated"] is False and r["overall"]["state"] == "INSUFFICIENT_EVIDENCE" and r["anomalies"] == []
    assert r["authority"]["verdict"] == "insufficient_evidence" and "noise scale not default" in r["summary"]["why"]
    assert r["multivariate"]["score"] is not None and r["multivariate"]["anomalous"] is None, "the score stays visible, it is not a verdict"
    assert svc.orch.dev.sim.setpoint == 1500.0, "an unsupported diagnosis must not change the virtual speed"


def test_engineering_rules_stay_operational_outside_the_validated_domain():
    r = _sim("overload", 0.9, 30, load_torque_nm=0.05).diagnostics.anomaly.evaluate("SIMULATION")
    assert [a["signature"] for a in r["anomalies"]] == ["ANOMALY_SUPPLY_VOLTAGE"] and r["overall"]["state"] == "ANOMALY_DETECTED"
    # the rule is a fact about the voltage; it does not turn the unassessable z-scores into evidence for the other engines
    assert r["authority"]["signals_operational"] is False and all(v.get("robust_z") is None for v in operational_signals(r).values() if isinstance(v, dict))
    assert r["contributions"] and operational_contributions(r) == []


def test_no_other_engine_reads_an_unassessable_run_as_healthy_or_recovered():
    svc = _sim("imbalance", 0.8, 80, noise_scale=2.0)
    d = svc.diagnostics
    d.observe("SIMULATION")
    assert d.anomaly.evaluate("SIMULATION")["overall"]["state"] == "INSUFFICIENT_EVIDENCE"
    for engine in (d.prediction, d.recommendation, d.investigation, d.recovery):
        r = engine.evaluate("SIMULATION")
        text = str([r.get("overall"), r.get("summary")]).lower()
        assert not re.search(r"\bhealthy\b|\brecovered\b|no anomal|no abnormal", text), (type(engine).__name__, text)


def test_an_active_finding_is_inconclusive_not_recovered_when_the_detector_can_no_longer_assess():
    svc = _sim("imbalance", 0.8, 60)
    eng = svc.diagnostics.anomaly
    eng.evaluate("SIMULATION")
    svc.orch.sup.set_domain(False)
    for _ in range(6):
        svc.step(1)
        eng.evaluate("SIMULATION")
    assert eng._modes["SIMULATION"].sig_state["ANOMALY_MULTIVARIATE_SHIFT"]["lifecycle"] == "inconclusive"


def test_physical_statistical_findings_stay_operational(tmp_path, monkeypatch):
    rig = Rig(tmp_path)
    _with_statistical_finding(rig.diag.anomaly, monkeypatch)
    rig.push(steps=20)
    r = rig.diag.anomaly.evaluate("PHYSICAL")
    assert "ANOMALY_STAT_RPM" in [a["signature"] for a in r["anomalies"]] and r["supporting_observations"] == []
    assert r["authority"]["signals_operational"] is True and operational_signals(r) is r["signals"]


def test_the_offline_payload_also_carries_the_authority():
    a = AnomalyEngine._authority("PHYSICAL", {}, {}, online=False)
    assert a["online"] is False and a["layer_b_bases"] == {}
    assert SRC.count('"authority": self._authority(') == 2, "both the online and the offline payload"


def test_the_user_facing_text_names_no_internal_stage_codes():
    for mode, mv in (("PHYSICAL", {"available": True}), ("SIMULATION", {"available": True}), ("SIMULATION", {})):
        text = AnomalyEngine._authority(mode, {}, mv, online=True)["explanation"]
        assert not re.search(r"\bC[1-6]\b", text), text


def test_layer_b_is_still_part_of_the_engine_and_runs_in_both_modes():
    assert "def _layer_b_stats(" in SRC
    assert "stat_signals, b_findings = self._layer_b_stats(mode, st, vals" in SRC, "the statistical layer is called for every mode, with no mode gate around the call"
    assert "Layer B (Statistical)" in SRC


def test_the_page_draws_the_backends_detector_result_and_computes_none_of_its_own():
    assert "data-testid=\"an2-authority\"" in PAGE and "state.authority" in PAGE
    for banned in ("function robustZ", "const robustZ", "mahalanobis(", "function cusum", "const ewma", "medianAbsoluteDeviation"):
        assert banned not in PAGE, banned
