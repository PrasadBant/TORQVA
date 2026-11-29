"""Page 8 extended suites (Pages 1, 4, 5, 6, 7), reference ablation, soak, Copilot raw-vs-final accounting and the shared PDF writer.

Scenario tables and expected outcomes are frozen constants in ``bench_suites``; these tests check the metric arithmetic against the recorded cases (so a
number cannot drift from its evidence), isolation, honesty and structure. They do not assert that an engine scores well.
"""
from __future__ import annotations

import base64
import re
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from torqva.intelligence import bench_suites as BS  # noqa: E402
from torqva.intelligence import benchmark as B  # noqa: E402
from torqva.intelligence import pdf_report as PR  # noqa: E402
from torqva.intelligence.bench_harness import Rig  # noqa: E402
from torqva.intelligence.benchmark import PerformanceEvaluationEngine  # noqa: E402
from torqva.intelligence.diagnostics import DiagnosticsService  # noqa: E402
from torqva.intelligence.incidents import IncidentRegistry  # noqa: E402


class Svc:
    bridge = None
    orch = None
    running = False


@pytest.fixture(scope="module")
def diag(tmp_path_factory):
    return DiagnosticsService(Svc(), IncidentRegistry(None), sessions_dir=tmp_path_factory.mktemp("s"))


@pytest.fixture(scope="module")
def run(diag):
    eng = PerformanceEvaluationEngine(diag, store_path=None)
    r = eng.start("PHYSICAL", "t", suite_ids=["workflow_integrity", "recommendation_quality", "investigation_multilabel", "recovery_unseen", "learning_evaluation"], seed=99, wait=True)
    assert r["status"] == "COMPLETED", r
    return eng, r


def test_every_extended_suite_completed_and_is_frozen(run):
    eng, r = run
    for sid, res in r["results"].items():
        assert res["status"] == "COMPLETED", (sid, res.get("error"))
        assert len(res["definition_digest"]) == 16
    cat = {s["id"]: s for s in eng.catalogue()["suites"]}
    assert {"workflow_integrity", "recommendation_quality", "investigation_multilabel", "recovery_unseen", "learning_evaluation", "reference_ablation", "copilot_llm", "soak_smoke"} <= set(cat)
    assert cat["recovery_unseen"]["n_scenarios"] == len(BS.RECOVERY_SCENARIOS) == 13 and cat["investigation_multilabel"]["n_scenarios"] == len(BS.INVESTIGATION_SCENARIOS) == 12
    dev_ids = {"offline", "normal", "mech_drag", "supply_low", "supply_high", "thermal_cooling", "rpm_sensor", "ina219_sensor", "temp_sensor", "multi_concurrent"}
    assert not dev_ids & {s["id"] for s in BS.INVESTIGATION_SCENARIOS}                           # none of the development benchmark's scenarios are reused


def test_workflow_checks_are_independent_booleans_with_evidence(run):
    _, r = run
    w = r["results"]["workflow_integrity"]
    assert w["n"] == 10 and w["passed"] == sum(c["passed"] for c in w["checks"]) and w["pass_rate"]["k"] == w["passed"] and w["pass_rate"]["n"] == 10
    assert all(c["detail"] for c in w["checks"]) and {c["id"] for c in w["checks"]} == {f"W{i}" for i in range(1, 11)}


def test_recommendation_metrics_match_recorded_cases(run):
    _, r = run
    q = r["results"]["recommendation_quality"]
    assert q["scenarios"] == 6 and q["relevance_at_3"]["n"] == 4 and q["irrelevant_in_top3_rate"]["n"] == 6
    assert q["irrelevant_in_top3_rate"]["k"] == sum(1 for c in q["cases"] if c["irrelevant_in_top3"])
    total = sum(c["n_options"] for c in q["cases"])
    assert q["duplicate_option_rate"]["n"] == total and q["duplicate_option_rate"]["k"] == sum(c["duplicate_categories"] for c in q["cases"])
    assert q["intervention_traceability"]["contract"] == "page6-intervention-contract-v1"
    assert q["unlabelled_or_overcalibrated_benefit_claims"] == 0 and q["hypothetical_benefit_options"] >= 0                      # every modelled benefit is labelled hypothetical and uncalibrated


def test_investigation_metrics_match_recorded_cases(run):
    _, r = run
    v = r["results"]["investigation_multilabel"]
    tp = sum(len(set(c["predicted"]) & set(c["truth"])) for c in v["cases"])
    fp = sum(len(c["extra"]) for c in v["cases"])
    fn = sum(len(c["missed"]) for c in v["cases"])
    assert (v["micro"]["tp"], v["micro"]["fp"], v["micro"]["fn"]) == (tp, fp, fn)
    assert v["micro"]["precision"] == (tp / (tp + fp) if tp + fp else None) and v["micro"]["recall"] == (tp / (tp + fn) if tp + fn else None)
    assert v["exact_match"]["k"] == sum(1 for c in v["cases"] if set(c["predicted"]) == set(c["truth"]))
    assert v["unsupported_confirmations"] == 0 and v["development_reference"]["precision"] == 0.72                   # historical numbers kept, labelled
    assert "DEVELOPMENT" in v["development_reference"]["scope"]
    healthy = [c for c in v["cases"] if not c["truth"]]
    assert v["abstention_correct_on_healthy"]["n"] == len(healthy) == 3


def test_recovery_confusion_and_rates_match_recorded_cases(run):
    _, r = run
    v = r["results"]["recovery_unseen"]
    idx = {c: i for i, c in enumerate(v["classes"])}
    conf = [[0] * 5 for _ in range(5)]
    for c in v["cases"]:
        conf[idx[c["truth"]]][idx[c["predicted_class"]]] += 1
    assert conf == v["confusion"] and sum(map(sum, conf)) == v["scenarios"] == 13
    non_success = [c for c in v["cases"] if c["truth"] != "SUCCESS"]
    assert v["false_recovery_rate"]["n"] == len(non_success) and v["false_recovery_rate"]["k"] == sum(1 for c in non_success if c["predicted_class"] == "SUCCESS")
    success = [c for c in v["cases"] if c["truth"] == "SUCCESS"]
    assert v["missed_recovery_rate"]["n"] == len(success) and v["missed_recovery_rate"]["k"] == sum(1 for c in success if c["predicted_class"] != "SUCCESS")
    assert v["accuracy"]["k"] == sum(1 for c in v["cases"] if c["correct"])
    assert "development" in v["development_note"] and set(v["class_mapping"].values()) == set(v["classes"])
    for t_id in ("V8", "V9", "V10", "V11", "V12", "V13"):                                                            # stopped, disconnected, missing sensor, changed demand/regime, planned-only
        assert next(c for c in v["cases"] if c["id"] == t_id)["truth"] == "ABSTAIN"


def test_learning_evaluation_checks_and_sample_sufficiency_are_honest(run):
    _, r = run
    v = r["results"]["learning_evaluation"]
    assert v["n"] == 11 and v["passed"] == sum(c["passed"] for c in v["checks"])
    q = v["qualification"]["confusion"]
    assert q["tp"] + q["fp"] + q["tn"] + q["fn"] == len(BS.QUALIFICATION_CASES)
    assert "INSUFFICIENT" in v["sample_sufficiency"]["verdict"]
    assert "not an untouched final set" in v["holdout_note"]                                                          # a promotion holdout is disclosed as such
    f = v["final_independent_evaluation"]
    assert f["recordings"] == 4 and f["false_alarm_rate"]["n"] == f["rows_scored"] and "never used" in f["note"]
    assert v["scope"] == "SYNTHETIC_FIXTURE"


def test_extended_suites_leave_live_state_untouched_and_never_write(run, diag):
    eng, r = run
    assert diag.continuous.state("PHYSICAL")["models"] == [] and diag.continuous.active_model("PHYSICAL") is None
    assert diag.registry.list("PHYSICAL") == []                                                                      # the isolated rigs have their own incident registries
    assert r["results"]["workflow_integrity"]["checks"][-1]["passed"] is True                                         # W10: zero writes


def test_rig_is_isolated_and_traps_writes(tmp_path):
    rig = Rig(tmp_path / "r")
    rig.push(steps=3)
    with pytest.raises(AssertionError):
        rig.svc.bridge.send_command("x")
    assert rig.writes == 1


def test_reference_ablation_arms_use_identical_scenarios(diag):
    eng = PerformanceEvaluationEngine(diag, store_path=None)
    r = eng.start("PHYSICAL", "t", suite_ids=["reference_ablation"], seed=5, wait=True)
    a = r["results"]["reference_ablation"]
    assert set(a["arms"]) == {"rolling_only", "existing_registry_reference", "page7_qualified_model"}
    ids = [[c["id"] for c in m["cases"]] for m in a["arms"].values()]
    assert ids[0] == ids[1] == ids[2] == [s["id"] for s in BS.ABLATION_SCENARIOS]
    assert all(m["n"] == len(BS.ABLATION_SCENARIOS) for m in a["arms"].values())
    cases = a["arms"]["page7_qualified_model"]["cases"]
    assert any(c["model_used"] for c in cases) and next(c for c in cases if c["id"] == "A5")["model_used"] is None      # unfamiliar speed: the model abstains


def test_soak_is_a_labelled_smoke_test(diag, monkeypatch):
    monkeypatch.setattr(BS, "SOAK_BUDGET_S", 3.0)
    eng = PerformanceEvaluationEngine(diag, store_path=None)
    s = eng.start("PHYSICAL", "t", suite_ids=["soak_smoke"], wait=True)["results"]["soak_smoke"]
    assert s["ticks"] > 0 and s["errors"] == 0 and s["device_writes"] == 0 and 3.0 <= s["duration_s"] < 15
    assert "not long-duration" in s["classification"].lower() and s["bounded_state"]["history_rows"] <= s["bounded_state"]["history_cap"]


# ------------------------------------------------------------------------------------------------ Copilot: raw vs final accounting
class StubClient:
    """Stands in for Ollama. Streams a fixed answer containing a number that is not in any context, so the validator must reject it."""
    def __init__(self, text="The current is 987.65 amperes and the motor has been permanently repaired."):
        self.text, self.busy, self.model = text, threading.Semaphore(1), "stub-model"

    def status(self, max_age_s=10.0):
        return {"available": True, "model": self.model}

    def stream(self, msgs):
        yield from [self.text[:20], self.text[20:]]


def test_copilot_suite_reports_raw_failures_separately_from_the_fallback_answer(diag, monkeypatch):
    from torqva.intelligence import copilot as C
    monkeypatch.setattr(C, "Ollama", lambda *a, **k: StubClient())
    eng = PerformanceEvaluationEngine(diag, store_path=None)
    res = eng.start("PHYSICAL", "t", suite_ids=["copilot_llm"], wait=True)["results"]["copilot_llm"]
    assert res["status"] == "COMPLETED" and res["questions"] == len(BS.COPILOT_QUESTIONS) and res["pages_covered"] == sorted({q["page"] for q in BS.COPILOT_QUESTIONS})
    raw, fin = res["raw_model"], res["final_answer"]
    assert raw["answers"] > 0 and raw["answers_with_unsupported_numbers"] == raw["answers"]                           # the raw model failed every time...
    assert raw["grounded_no_unsupported_numbers_or_claims"]["k"] == 0
    assert fin["deterministic_fallback_rate"]["k"] >= raw["answers"]                                                  # ...the fallback replaced it, and that is counted
    assert all(c["raw"]["unsupported_numbers"] for c in res["cases"] if c["used_model"])
    assert res["retrieval"]["relevant_in_top2"]["n"] == len(BS.COPILOT_RETRIEVAL)


def test_copilot_suite_unavailable_without_a_model(diag, monkeypatch):
    from torqva.intelligence import copilot as C

    class Down(StubClient):
        def status(self, max_age_s=10.0):
            return {"available": False, "model": "x", "reason": "Ollama not reachable"}

    monkeypatch.setattr(C, "Ollama", lambda *a, **k: Down())
    res = PerformanceEvaluationEngine(diag, store_path=None).start("PHYSICAL", "t", suite_ids=["copilot_llm"], wait=True)["results"]["copilot_llm"]
    assert res["status"] == "UNAVAILABLE" and "not reachable" in res["reason"] and "raw_model" not in res


# ------------------------------------------------------------------------------------------------ shared PDF writer + exports
def parse_pdf(b: bytes):
    assert b.startswith(b"%PDF-1.4") and b.rstrip().endswith(b"%%EOF")
    xref = int(re.search(rb"startxref\n(\d+)\n", b).group(1))
    assert b[xref:xref + 4] == b"xref"
    n = int(re.search(rb"xref\n0 (\d+)\n", b[xref:]).group(1))
    offs = [int(x) for x in re.findall(rb"(\d{10}) 00000 n", b[xref:])]
    assert len(offs) == n - 1
    for i, off in enumerate(offs, 1):
        assert b[off:off + len(f"{i} 0 obj".encode())] == f"{i} 0 obj".encode()                                       # every xref offset points at its object
    return int(re.search(rb"/Count (\d+)", b).group(1)), b


def test_pdf_writer_produces_a_valid_paginated_document():
    secs = [("SECTION", [f"line {i} with (parentheses) and \\ backslash and a very long tail " * 3 for i in range(140)])]
    pages, raw = parse_pdf(PR.render_pdf("Title (x)", "sub", secs))
    assert pages >= 3 and b"Title \\(x\\)" in raw and b"page 1 of" in raw
    assert PR.flatten({"a": {"b": [1, 2]}, "_hidden": 1})[0] == "a:" and not any("_hidden" in l for l in PR.flatten({"_hidden": 1}))


def test_benchmark_pdf_and_csv_and_json_exports(diag):
    eng = PerformanceEvaluationEngine(diag, store_path=None)
    r = eng.start("PHYSICAL", "t", suite_ids=["copilot_grounding"], wait=True)
    out = eng.export(r["id"], "pdf", "PHYSICAL")
    assert out["format"] == "pdf" and out["filename"].endswith(".pdf")
    pages, raw = parse_pdf(base64.b64decode(out["pdf_base64"]))
    assert pages >= 1 and b"Performance Evaluation" in raw and b"NOT EVALUATED" in raw and b"not an independently certified" in raw.lower() or b"Not an independently certified" in raw
    assert eng.export(r["id"], "json", "PHYSICAL")["format"] == "json" and eng.export(r["id"], "csv", "PHYSICAL")["format"] == "csv"


def test_page6_and_page7_pdf_reports(diag):
    rep6 = diag.recovery.export_report("PHYSICAL", fmt="pdf")
    assert rep6["format"] == "pdf" and rep6["report"]["section_g_traceability"]["pdf_export_available"] is True
    parse_pdf(base64.b64decode(rep6["pdf_base64"]))
    rep7 = diag.continuous.export_report("PHYSICAL", "pdf")
    pages, raw = parse_pdf(base64.b64decode(rep7["pdf_base64"]))
    assert b"Continuous Intelligence report" in raw and rep7["report"]["mode"] == "PHYSICAL"
    assert diag.continuous.export_report("PHYSICAL", "json")["report"]["active_model"] is None
