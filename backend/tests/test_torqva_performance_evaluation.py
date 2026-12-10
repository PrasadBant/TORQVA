"""Page 8 — Performance Evaluation: metric correctness against hand-computed values, frozen definitions, reproducibility, isolation, honesty.

The scenarios are SYNTHETIC FIXTURES written by the benchmark's own independent generator; they are never promoted to physical evidence.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from torqva.access.auth import TokenAuth  # noqa: E402
from torqva.api.routes import create_router, install_error_handlers  # noqa: E402
from torqva.intelligence import benchmark as B  # noqa: E402
from torqva.intelligence.benchmark import BenchmarkError, PerformanceEvaluationEngine  # noqa: E402
from torqva.intelligence.diagnostics import DiagnosticsService  # noqa: E402
from torqva.intelligence.incidents import IncidentRegistry  # noqa: E402
from torqva.service import SimulationService  # noqa: E402


class Svc:
    bridge = None
    orch = None
    running = False


@pytest.fixture(scope="module")
def diag(tmp_path_factory):
    d = DiagnosticsService(Svc(), IncidentRegistry(None), sessions_dir=tmp_path_factory.mktemp("sessions"))
    d.continuous.sessions_dir = tmp_path_factory.mktemp("p7sessions")
    return d


def run_to_end(eng, **kw):
    r = eng.start("SIMULATION", "tester", wait=True, **kw)
    assert r["status"] == "COMPLETED", r
    return r


# ------------------------------------------------------------------------------------------------------------ metrics vs hand computation
def test_wilson_interval_matches_known_value():
    ci = B.wilson(8, 10)                                   # textbook: 0.4901 .. 0.9433
    assert abs(ci["lo"] - 0.4902) < 5e-3 and abs(ci["hi"] - 0.9433) < 5e-3
    assert B.wilson(0, 0) is None
    z = B.wilson(0, 10)
    assert z["lo"] == 0.0 and 0.25 < z["hi"] < 0.32         # zero errors in 10 cases does not establish a zero error rate


def test_ratio_never_defaults_to_one_when_undefined():
    r = B.ratio(0, 0)
    assert r["value"] is None and r["n"] == 0 and "undefined" in r["reason"]
    assert B.ratio(3, 4)["value"] == 0.75 and B.ratio(3, 4)["k"] == 3


def test_confusion_metrics_hand_computed():
    m = B.confusion_metrics(tp=6, fp=2, tn=8, fn=4)
    assert m["precision"]["value"] == pytest.approx(6 / 8)
    assert m["recall"]["value"] == pytest.approx(6 / 10)
    assert m["specificity"]["value"] == pytest.approx(8 / 10)
    assert m["f1"] == pytest.approx(2 * 0.75 * 0.6 / 1.35)
    assert m["false_positive_rate"]["value"] == pytest.approx(0.2) and m["false_negative_rate"]["value"] == pytest.approx(0.4)
    assert m["n"] == 20


def test_confusion_metrics_with_missing_classes_are_undefined_not_perfect():
    none_pos = B.confusion_metrics(tp=0, fp=0, tn=5, fn=0)                       # no positives at all
    assert none_pos["precision"]["value"] is None and none_pos["recall"]["value"] is None and none_pos["f1"] is None
    assert none_pos["specificity"]["value"] == 1.0
    none_neg = B.confusion_metrics(tp=3, fp=0, tn=0, fn=0)
    assert none_neg["specificity"]["value"] is None and none_neg["false_positive_rate"]["value"] is None
    zero = B.confusion_metrics(0, 0, 0, 0)
    assert zero["f1"] is None and zero["n"] == 0


def test_percentile_known_values():
    xs = [float(i) for i in range(1, 101)]
    assert B.percentile(xs, 0.5) == 50 and B.percentile(xs, 0.95) == 95 and B.percentile(xs, 0.99) == 99
    assert B.percentile([], 0.5) is None


def test_baseline_and_counting_rules_on_hand_built_rows():
    ok = [{"t": i, "rpm": 1500, "current": 1.0, "voltage": 24, "housing": 30, "duty": 40} for i in range(5)]
    assert B.baseline_detects(ok) == (False, None)
    over = ok[:2] + [{"t": 2, "rpm": 1500, "current": 3.5, "voltage": 24, "housing": 30, "duty": 40}]
    assert B.baseline_detects(over) == (True, 2)
    missing = [{"t": i, "rpm": 1500, "current": None, "voltage": 24, "housing": 30, "duty": 40} for i in range(5)]
    assert B.baseline_detects(missing)[0] is False                                    # missing data is never an alarm for a fixed-threshold monitor
    stopped = [{"t": 0, "rpm": 0, "current": 0.0, "voltage": 24, "housing": 30, "duty": 0}]
    assert B.baseline_detects(stopped)[0] is False                                    # not driven: standing still is not a stall
    anoms = [{"severity": "warn", "affected_signals": ["vib_rms"], "layer": "Layer A (Engineering)"},
             {"severity": "info", "affected_signals": ["current"], "layer": "Layer B (Statistical)"},
             {"severity": "crit", "affected_signals": ["current"], "layer": "Layer B (Statistical)"}]
    assert len(B.counted(anoms)) == 1 and len(B.counted(anoms, layer="Layer A")) == 0 and len(B.counted(anoms, layer="Layer B")) == 1


# ------------------------------------------------------------------------------------------------------------ generator independence / definitions
def test_generator_ground_truth_comes_from_the_generator_not_the_engine():
    rows, truth = B.gen_anomaly_rows("overcurrent_step", 0.8, 60, seed=5)
    before = [r["current"] for r in rows if r["t"] < 60]
    after = [r["current"] for r in rows if r["t"] >= 60]
    assert truth == {"faulty": True, "kind": "overcurrent_step", "onset_s": 60, "magnitude": 0.8}
    assert sum(after) / len(after) - sum(before) / len(before) == pytest.approx(0.8, abs=0.05)
    h_rows, h_truth = B.gen_anomaly_rows("healthy", 0, 0, seed=5)
    assert h_truth["faulty"] is False and h_truth["onset_s"] is None
    d_rows, _ = B.gen_anomaly_rows("current_dropout", 0, 60, seed=5)
    assert all(r["current"] is None for r in d_rows if r["t"] >= 60) and all(r["power"] is None for r in d_rows if r["t"] >= 60)
    assert B.gen_anomaly_rows("overcurrent_step", 0.8, 60, seed=5)[0] == rows            # deterministic from the seed


def test_suite_definitions_are_frozen_and_hashed():
    d1 = {s["id"]: B.suite_digest(s) for s in B.SUITES}
    assert len(set(d1.values())) == len(d1) and all(len(v) == 16 for v in d1.values())
    assert d1 == {s["id"]: B.suite_digest(s) for s in B.SUITES}
    changed = json.loads(json.dumps(B.SUITES[0], default=str))
    changed["baseline"]["current_max_a"] = 2.0
    assert B.suite_digest(changed) != d1[B.SUITES[0]["id"]]                              # editing a definition changes its digest, so a run cannot hide it
    assert B.BASELINE_POLICY["current_max_a"] == 3.0 and B.COUNTING_RULE["severities"] == ["warn", "crit"]
    ids = {s[0] for s in B.ANOMALY_SCENARIOS}
    assert len(ids) == len(B.ANOMALY_SCENARIOS) and sum(1 for s in B.ANOMALY_SCENARIOS if s[1].startswith("healthy")) >= 6


# ------------------------------------------------------------------------------------------------------------ full runs
@pytest.fixture(scope="module")
def full_run(diag):
    eng = PerformanceEvaluationEngine(diag, store_path=None)
    return eng, run_to_end(eng, seed=777, suite_ids=["anomaly_vs_thresholds", "anomaly_ablation", "forecast_vs_persistence", "learning_integrity", "system_latency", "copilot_grounding"])


def test_run_scores_pages_against_generator_truth_with_sample_counts(full_run):
    eng, run = full_run
    a = run["results"]["anomaly_vs_thresholds"]
    assert a["scope"] == "SYNTHETIC" and a["n_scenarios"] == 17 and a["n_faulty"] == 11 and a["n_healthy"] == 6
    for arm in ("torqva_page2", "fixed_threshold_baseline"):
        m = a[arm]
        assert m["n"] == 17 and sum(m["matrix"].values()) == 17
        assert m["recall"]["n"] == 11 and m["specificity"]["n"] == 6                       # sample counts accompany every proportion
        assert m["recall"]["ci95"] is not None and m["recall"]["ci95"]["lo"] < m["recall"]["value"] <= m["recall"]["ci95"]["hi"]
        assert len(m["cases"]) == 17
    assert any("no physical accuracy" in x for x in a["limitations"]) and any("17 synthetic" in x for x in a["limitations"])
    # the baseline cannot see sub-threshold faults by construction of its fixed limits; the comparison reports whichever arm is better
    assert a["comparison"]["torqva_better_on"] or a["comparison"]["baseline_better_on"] or a["comparison"]["recall_difference"] == 0
    assert run["scope_statement"].startswith("Synthetic") and "UNAVAILABLE" in run["scope_statement"]


def test_run_exposes_failures_and_never_hides_unfavourable_results(full_run):
    _, run = full_run
    b = run["results"]["anomaly_vs_thresholds"]["fixed_threshold_baseline"]
    assert b["matrix"]["fn"] > 0 and any(c["outcome"] == "FN" for c in b["cases"])        # missed detections are listed case by case
    f = run["results"]["forecast_vs_persistence"]
    verdicts = {s: v["verdict"] for s, v in f["by_signal"].items()}
    assert set(verdicts) == {"housing", "current", "rpm"} and all(v["origins"] > 0 for v in f["by_signal"].values())
    assert "no better than persistence" in verdicts.values() or "beats persistence" in verdicts.values()
    assert any("physical forecast calibration is unvalidated" in x for x in f["limitations"])
    assert all(0.0 <= v["observed_interval_coverage"] <= 1.0 for v in f["by_signal"].values())


def test_ablation_variants_are_subsets_of_one_analysis(full_run):
    _, run = full_run
    ab = run["results"]["anomaly_ablation"]
    tp = {k: v["matrix"]["tp"] for k, v in ab["variants"].items()}
    assert tp["hybrid"] >= tp["engineering_only"] and tp["hybrid"] >= tp["statistical_only"]    # the union can never detect less than a layer
    assert all(v["n"] == 17 for v in ab["variants"].values())
    assert any("no hardware protection is disabled" in x for x in ab["limitations"])


def test_not_run_suites_are_listed_with_reasons_and_physical_accuracy_is_unavailable(full_run):
    eng, _ = full_run
    cat = eng.catalogue()
    ids = {n["id"] for n in cat["not_run"]}
    assert {"physical_accuracy", "frontend_performance", "long_soak", "forecast_calibration_physical"} <= ids
    assert not ({"investigation_multilabel", "recovery_unseen"} & ids)                                  # these are now evaluated suites
    st = eng.state("PHYSICAL")
    assert st["physical_validation"]["status"] == "UNAVAILABLE" and st["physical_validation"]["verified_physical_sessions"] == 0
    assert st["pdf_export_available"] is True
    assert st["motor"]["status"] in ("UNAVAILABLE", "OBSERVED") and st["motor"].get("mechanical_efficiency", {"status": "UNAVAILABLE"})["status"] == "UNAVAILABLE"
    assert eng.state("SIMULATION")["motor"]["status"] == "UNAVAILABLE"


def test_latency_and_copilot_suites_report_measurements_not_claims(full_run):
    _, run = full_run
    lat = run["results"]["system_latency"]
    assert lat["calls_each"] == 25 and all(v["p50_ms"] <= v["p95_ms"] <= v["p99_ms"] <= v["max_ms"] for v in lat["by_call"].values())
    assert lat["process_rss_mb"] is not None or "psutil" in lat["process_rss_note"]
    cp = run["results"]["copilot_grounding"]
    assert cp["questions"] == 4 and cp["passed"] <= cp["questions"] and cp["raw_llm"]["status"] == "NOT_RUN"


def test_same_seed_reproduces_identical_metrics(diag):
    eng = PerformanceEvaluationEngine(diag, store_path=None)
    r1 = run_to_end(eng, suite_ids=["anomaly_vs_thresholds", "forecast_vs_persistence"], seed=42)
    r2 = run_to_end(eng, suite_ids=["anomaly_vs_thresholds", "forecast_vs_persistence"], seed=42)
    for sid in ("anomaly_vs_thresholds", "forecast_vs_persistence"):
        x, y = dict(r1["results"][sid]), dict(r2["results"][sid])
        for k in ("runtime_s", "mean_page2_latency_s"):
            x.pop(k, None); y.pop(k, None)
        assert json.dumps(x, sort_keys=True, default=str) == json.dumps(y, sort_keys=True, default=str)
        assert r1["results"][sid]["definition_digest"] == r2["results"][sid]["definition_digest"]
    assert len(eng.runs) == 2 and r1["id"] != r2["id"]                                   # history is append-only


# ------------------------------------------------------------------------------------------------------------ isolation / safety
def test_benchmark_never_touches_live_recordings_or_active_models(tmp_path, monkeypatch):
    scratch = tmp_path / "scratch"                                                  # a private temp root: other test workers' benchmark folders in the shared TEMP are not this test's business
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    live = tmp_path / "live"
    live.mkdir()
    d = DiagnosticsService(Svc(), IncidentRegistry(None), sessions_dir=live)
    d.continuous.sessions_dir = live
    before = sorted(p.name for p in live.iterdir())
    eng = PerformanceEvaluationEngine(d, store_path=None)
    run_to_end(eng, suite_ids=["anomaly_vs_thresholds", "forecast_vs_persistence", "learning_integrity"])
    assert sorted(p.name for p in live.iterdir()) == before                              # scenarios were written to a throw-away folder only
    assert d.continuous.active_model("SIMULATION") is None and d.continuous.state("SIMULATION")["models"] == []
    assert not list(scratch.glob("torqva-bench-*"))                                       # temp folder removed


def test_concurrent_start_is_refused_and_cancel_works(diag, monkeypatch):
    eng = PerformanceEvaluationEngine(diag, store_path=None)
    real = B.gen_anomaly_rows

    def slow(*a, **k):
        time.sleep(0.15)
        return real(*a, **k)

    monkeypatch.setattr(B, "gen_anomaly_rows", slow)
    r = eng.start("SIMULATION", "t", suite_ids=["anomaly_vs_thresholds"])
    with pytest.raises(BenchmarkError) as e:
        eng.start("SIMULATION", "t", suite_ids=["anomaly_vs_thresholds"])
    assert e.value.code == "BUSY"
    done = eng.cancel(r["id"], "t")
    assert done["status"] == "CANCELLED"
    with pytest.raises(BenchmarkError):
        eng.cancel(r["id"], "t")
    assert eng.get_run(r["id"])["results"] == {}                                         # a cancelled run has no half-results presented as complete


def test_failed_suite_is_recorded_and_other_suites_continue(diag, monkeypatch):
    eng = PerformanceEvaluationEngine(diag, store_path=None)
    monkeypatch.setattr(B.PerformanceEvaluationEngine, "_forecast", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    r = eng.start("SIMULATION", "t", suite_ids=["forecast_vs_persistence", "copilot_grounding"], wait=True)
    assert r["status"] == "COMPLETED" and r["results"]["forecast_vs_persistence"]["status"] == "FAILED" and "boom" in r["results"]["forecast_vs_persistence"]["error"]
    assert r["results"]["copilot_grounding"]["status"] == "COMPLETED"


def test_unknown_suite_and_bad_mode_are_rejected(diag):
    eng = PerformanceEvaluationEngine(diag, store_path=None)
    with pytest.raises(BenchmarkError) as e:
        eng.start("SIMULATION", "t", suite_ids=["nope"])
    assert e.value.code == "UNKNOWN_SUITE"
    with pytest.raises(BenchmarkError):
        eng.start("BOTH", "t")
    with pytest.raises(BenchmarkError):
        eng.state("BOTH")


def test_results_persist_across_restart_and_interrupted_runs_are_failed(diag, tmp_path):
    store = tmp_path / "bench.json"
    eng = PerformanceEvaluationEngine(diag, store_path=store)
    r = run_to_end(eng, suite_ids=["copilot_grounding"])
    data = json.loads(store.read_text(encoding="utf-8"))
    data["runs"].append({"id": "BM-9999", "status": "RUNNING", "suites": [], "results": {}})
    store.write_text(json.dumps(data), encoding="utf-8")
    eng2 = PerformanceEvaluationEngine(diag, store_path=store)
    assert eng2.get_run(r["id"])["results"]["copilot_grounding"]["status"] == "COMPLETED"
    assert eng2.get_run("BM-9999")["status"] == "FAILED" and "restart" in eng2.get_run("BM-9999")["error"]
    bad = tmp_path / "bad.json"
    bad.write_text("{nope", encoding="utf-8")
    PerformanceEvaluationEngine(diag, store_path=bad)
    assert list(tmp_path.glob("bad.corrupt*"))


def test_report_export_json_and_csv(full_run):
    eng, run = full_run
    j = eng.export(run["id"], "json")
    assert j["report"]["disclaimer"].startswith("Internal TORQVA") and j["report"]["not_run"] and j["report"]["run"]["seed"] == 777
    c = eng.export(run["id"], "csv")
    assert c["csv"].splitlines()[0] == "suite,metric,detail,value" and "baseline_case" in c["csv"] and "persistence_mae" in c["csv"]


# ------------------------------------------------------------------------------------------------------------ API
def test_api_rbac_and_zero_bridge_writes(tmp_path):
    tok_v, tok_o = "viewer-p8", "operator-p8"
    entries = [{"sha256": hashlib.sha256(t.encode()).hexdigest(), "user": u, "role": r} for t, u, r in ((tok_v, "viewer_u", "viewer"), (tok_o, "op_u", "operator"))]
    app = FastAPI()
    install_error_handlers(app)
    svc = SimulationService()
    writes = []

    def trap(*a, **k):
        writes.append(1)
        raise AssertionError("Page 8 must never write to the device")

    for name in ("send_command", "request_command", "request_wifi_scan", "request_ota"):
        if hasattr(svc.bridge, name):
            setattr(svc.bridge, name, trap)
    app.include_router(create_router(svc, TokenAuth(entries=entries)))
    c = TestClient(app)
    hv, ho = {"Authorization": f"Bearer {tok_v}"}, {"Authorization": f"Bearer {tok_o}"}
    base = "/api/torqva/evaluation"
    assert c.get(f"{base}/state?mode=PHYSICAL").status_code == 401
    s = c.get(f"{base}/state?mode=PHYSICAL", headers=hv)
    assert s.status_code == 200 and s.json()["physical_validation"]["status"] == "UNAVAILABLE" and s.json()["catalogue"]["suites"]
    assert c.get(f"{base}/state?mode=BOGUS", headers=hv).status_code == 400
    assert c.post(f"{base}/runs?mode=SIMULATION", headers=hv, json={}).status_code == 403
    assert c.post(f"{base}/runs?mode=SIMULATION", headers=ho, json={"suites": ["bogus"]}).status_code == 400
    r = c.post(f"{base}/runs?mode=SIMULATION", headers=ho, json={"suites": ["copilot_grounding"], "seed": 5})
    assert r.status_code == 200
    rid = r.json()["id"]
    for _ in range(100):
        g = c.get(f"{base}/runs/{rid}?mode=SIMULATION", headers=hv).json()
        if g["status"] not in ("QUEUED", "RUNNING"):
            break
        time.sleep(0.1)
    assert g["status"] == "COMPLETED"
    assert c.get(f"{base}/runs/{rid}/report?mode=SIMULATION&format=csv", headers=hv).status_code == 200
    assert c.get(f"{base}/runs/BM-NOPE?mode=SIMULATION", headers=hv).status_code == 404
    assert c.post(f"{base}/runs/{rid}/cancel?mode=SIMULATION", headers=ho).status_code == 409
    assert writes == []


def test_a_mode_only_sees_its_own_runs(diag):
    eng = PerformanceEvaluationEngine(diag, store_path=None)
    r = run_to_end(eng, suite_ids=["copilot_grounding"])
    assert eng.state("SIMULATION")["latest"]["id"] == r["id"]
    assert eng.state("PHYSICAL")["latest"] is None and eng.state("PHYSICAL")["runs"] == []              # a simulation run never appears on the physical page
    assert eng.get_run(r["id"], "SIMULATION")["id"] == r["id"]
    with pytest.raises(BenchmarkError) as e:
        eng.get_run(r["id"], "PHYSICAL")
    assert e.value.code == "NOT_FOUND"
    with pytest.raises(BenchmarkError):
        eng.export(r["id"], "json", "PHYSICAL")
    with pytest.raises(BenchmarkError):
        eng.cancel(r["id"], "t", "PHYSICAL")


def test_acoustic_feature_comparison_exports_json_csv_pdf(diag):
    eng = PerformanceEvaluationEngine(diag, store_path=None)
    r = run_to_end(eng, suite_ids=["acoustic_feature_comparison"], seed=42)
    ac = r["results"]["acoustic_feature_comparison"]
    assert ac["scenarios"] == 4 and ac["ambient_noise_only_false_alarm"] is False
    assert [c["id"] for c in ac["cases"]] == ["AC1", "AC2", "AC3", "AC4"]
    assert ac["caveats"]
    j = eng.export(r["id"], "json")
    assert "acoustic_feature_comparison" in j["report"]["run"]["results"]
    c = eng.export(r["id"], "csv")
    assert "acoustic_feature_comparison,baseline_detected,AC2:ambient_loud_noise_only_same_speed,False" in c["csv"]
    assert "acoustic_feature_comparison,acoustic_detected,AC3:mechanical_drag_plus_acoustic_shift,True" in c["csv"]
    p = eng.export(r["id"], "pdf")
    import base64
    raw_pdf = base64.b64decode(p["pdf_base64"])
    assert raw_pdf.startswith(b"%PDF-1.4") and b"ACOUSTIC FEATURE COMPARISON" in raw_pdf and b"AC2" in raw_pdf


def test_accuracy_and_duration_fields_reported_on_completed_runs(diag):
    eng = PerformanceEvaluationEngine(diag, store_path=None)
    r = run_to_end(eng, suite_ids=["anomaly_vs_thresholds", "forecast_vs_persistence"], seed=42)
    assert r["started_at"] is not None and r["finished_at"] is not None
    slim = next(x for x in eng.state("SIMULATION")["runs"] if x["id"] == r["id"])
    assert slim["duration_s"] is not None and slim["duration_s"] >= 0.0
    an = r["results"]["anomaly_vs_thresholds"]
    for arm_name in ("torqva_page2", "fixed_threshold_baseline"):
        acc = an[arm_name]["accuracy"]
        m = an[arm_name]["matrix"]
        assert acc["k"] == m["tp"] + m["tn"] and acc["n"] == m["tp"] + m["fp"] + m["tn"] + m["fn"]
        assert 0.0 <= acc["value"] <= 1.0
