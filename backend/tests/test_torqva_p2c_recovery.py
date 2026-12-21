"""Phase 2 corrections, recovery: one shared evidence implementation, one outcome vocabulary, and a stated authority between the two recovery engines.

Behaviour-preserving: no verdict rule of either engine changed, so nothing here is a score of either engine. The shared estimators are checked against the independent ones they
replaced (numpy's polyfit for C5's trend; the closed form for Page 6's trend per minute), and stored verdict strings keep reading as they did.
"""
from __future__ import annotations

import inspect
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from torqva.analysis import recovery as C5                       # noqa: E402
from torqva.analysis import recovery_evidence as RE              # noqa: E402
from torqva.intelligence import recovery as P6                   # noqa: E402
from torqva.models.schemas import RecoveryOutcome               # noqa: E402


# ------------------------------------------------------------------------------------------------ one implementation of the window statistics
def test_the_two_engines_use_the_one_shared_implementation():
    assert P6._signal_stats is RE.signal_stats and P6._percentile is RE.percentile
    assert C5.ols_slope is RE.ols_slope and C5.window_problem is RE.window_problem
    src = (ROOT / "backend/torqva/intelligence/recovery.py").read_text(encoding="utf-8")
    assert "def _signal_stats" not in src and "def _percentile" not in src and "def _lag1_autocorr" not in src, "the statistics are defined once, in analysis/recovery_evidence.py"
    assert P6.WINDOW_POLICY["flatline_min_samples"] == RE.FLATLINE_MIN_SAMPLES and P6.WINDOW_POLICY["flatline_min_span_s"] == RE.FLATLINE_MIN_SPAN_S


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_ols_slope_equals_numpy_polyfit_which_c5_used_before(seed):
    rng = np.random.default_rng(seed)
    y = rng.normal(0.8, 0.3, 80) + np.linspace(0, 1.5, 80)
    old = float(np.polyfit(np.arange(len(y)), y, 1)[0])
    assert RE.ols_slope(range(len(y)), [float(v) for v in y]) == pytest.approx(old, rel=1e-9, abs=1e-12)
    assert RE.ols_slope([3.0, 3.0, 3.0], [1, 2, 3]) is None, "no spread in time: undefined, never a number"


def test_signal_stats_trend_matches_the_closed_form_it_replaced():
    ts = [i * 1.0 for i in range(40)]
    xs = [0.5 + 0.02 * i + (0.05 if i % 3 == 0 else 0.0) for i in range(40)]
    st = RE.signal_stats(list(zip(ts, xs)))
    rel = [t / 60.0 for t in ts]
    tm, mean = sum(rel) / 40, sum(xs) / 40
    expected = sum((t - tm) * (x - mean) for t, x in zip(rel, xs)) / sum((t - tm) ** 2 for t in rel)
    assert st["slope_per_min"] == pytest.approx(round(expected, 4), abs=1e-4)
    assert st["n"] == 40 and st["flatlined"] is False and RE.signal_stats([]) is None


def test_missing_data_rule_keeps_the_wording_that_stored_c5_outcomes_carry():
    ok = [float(i) for i in range(70)]
    assert RE.window_problem(ok, span_s=69.0, min_samples=60, min_span_s=30.0, max_gap_s=3.0) is None
    assert RE.window_problem(ok[:10], span_s=9.0, min_samples=60, min_span_s=30.0, max_gap_s=3.0) == "insufficient_fresh_window:10/60 samples, 9/30s"
    gapped = ok[:30] + [t + 20 for t in ok[30:]]
    assert RE.window_problem(gapped, span_s=89.0, min_samples=60, min_span_s=30.0, max_gap_s=3.0) == "gap_in_fresh_window"


# ------------------------------------------------------------------------------------------------ the outcome vocabulary
def test_every_page6_verdict_and_every_c5_outcome_maps_to_one_of_the_five_outcomes():
    for v in P6.VERDICTS:
        assert RE.assessment_of_page6(v) in RE.ASSESSMENTS, v
    for o in RecoveryOutcome:
        assert RE.assessment_of_c5(o.value, []) in RE.ASSESSMENTS, o
    assert set(RE.ASSESSMENT_WORD) == set(RE.ASSESSMENTS)


def test_the_mapping_is_the_documented_one():
    m = RE.assessment_of_page6
    assert m("RECOVERED") == RE.RECOVERY_SUPPORTED
    assert m("IMPROVED") == m("PARTIAL_RECOVERY") == RE.PARTIAL_RECOVERY, "relief at the commanded point with the repair unconfirmed is partial"
    assert m("NOT_RECOVERED") == m("DETERIORATED") == m("RECURRING") == RE.NO_RECOVERY
    assert m("EARLY_IMPROVEMENT") == m("MONITORING") == m("INCONCLUSIVE") == m("NOT_COMPARABLE") == m("INSUFFICIENT_EVIDENCE") == RE.INSUFFICIENT_EVIDENCE
    assert m("WAITING_FOR_INTERVENTION") == RE.NOT_EVALUATED
    c = RE.assessment_of_c5
    assert c("RECOVERED") == RE.RECOVERY_SUPPORTED and c("UNRESOLVED") == RE.NO_RECOVERY
    assert c("INCONCLUSIVE", ["no_fresh_samples_yet"]) == RE.INSUFFICIENT_EVIDENCE
    assert c("INCONCLUSIVE", ["stopped_condition_not_verifiable_while_motor_off"]) == RE.NOT_EVALUATED
    assert c("INCONCLUSIVE", ["command_not_executed:REJECTED"]) == RE.NOT_EVALUATED
    assert c("HUMAN_INSPECTION_REQUIRED", ["second_unresolved"]) == RE.NO_RECOVERY
    assert c("HUMAN_INSPECTION_REQUIRED", ["motor_still_turning_after_stop"]) == RE.INSUFFICIENT_EVIDENCE


@pytest.mark.parametrize("verdict", [None, "", "SOMETHING_NEW", "recovered_maybe"])
def test_an_unknown_or_missing_verdict_is_never_read_as_recovery(verdict):
    assert RE.assessment_of_page6(verdict) == RE.NOT_EVALUATED
    assert RE.assessment_of_c5(verdict) == RE.NOT_EVALUATED


def test_only_a_recovered_verdict_is_ever_supported():
    supported = {v for v in P6.VERDICTS if RE.assessment_of_page6(v) == RE.RECOVERY_SUPPORTED}
    assert supported == {"RECOVERED"}
    assert {o.value for o in RecoveryOutcome if RE.assessment_of_c5(o.value, []) == RE.RECOVERY_SUPPORTED} == {"RECOVERED"}


def test_incident_closure_is_not_an_input_to_any_mapping():
    for fn in (RE.assessment_of_page6, RE.assessment_of_c5, RE.engine_comparison):
        names = set(inspect.signature(fn).parameters)
        assert not names & {"closed", "closure", "incident_state", "lifecycle", "status"}, (fn.__name__, names)


def test_a_stored_record_keeps_its_verdict_string_and_gains_a_derived_outcome_on_read():
    r = {"recovery_id": "REC6-PHY-0001", "verdict": "IMPROVED", "evaluated_at": 1.0}
    slim = P6.RecoveryVerificationEngine._slim_history_record(r)
    assert slim["verdict"] == "IMPROVED" and slim["assessment"] == RE.PARTIAL_RECOVERY
    legacy = P6.RecoveryVerificationEngine._slim_history_record({"recovery_id": "REC6-PHY-0002", "verdict": "A_RETIRED_VERDICT"})
    assert legacy["verdict"] == "A_RETIRED_VERDICT" and legacy["assessment"] == RE.NOT_EVALUATED


def test_the_rejected_criteria_variant_stays_off_and_unpromoted(tmp_path):
    eng = P6.RecoveryVerificationEngine(diag=None, store_path=tmp_path / "r.json")
    assert eng.criteria_variant == "shipped"


# ------------------------------------------------------------------------------------------------ which engine is authoritative, and why they differ
def test_physical_mode_has_one_engine_and_says_so():
    a = RE.engine_comparison("PHYSICAL", "RECOVERED", {"outcome": "UNRESOLVED", "reasons": []})
    assert a["authoritative"] == "page6" and a["c5"] is None and a["agree"] is None
    assert "only recovery engine" in a["reason"]


def test_simulation_without_a_pipeline_outcome_shows_this_workspace_alone():
    a = RE.engine_comparison("SIMULATION", "MONITORING", None)
    assert a["authoritative"] == "page6" and a["c5"] is None and "No incident-pipeline verdict" in a["reason"]


def test_simulation_with_both_engines_names_the_pipeline_and_explains_a_disagreement():
    a = RE.engine_comparison("SIMULATION", "INCONCLUSIVE", {"outcome": "RECOVERED", "reasons": ["fresh_window_within_learned_band"]})
    assert a["authoritative"] == "c5" and a["agree"] is False
    assert a["c5"]["assessment"] == RE.RECOVERY_SUPPORTED and a["page6"]["assessment"] == RE.INSUFFICIENT_EVIDENCE
    assert "different" in a["reason"].lower() and "34" in a["evidence"] and "20" in a["evidence"] and "physical" in a["evidence"]
    same = RE.engine_comparison("SIMULATION", "RECOVERED", {"outcome": "RECOVERED", "reasons": []})
    assert same["agree"] is True and same["reason"] == "The two engines agree." and same["authoritative"] == "c5"


def test_the_comparison_changes_neither_verdict():
    before = {"outcome": "UNRESOLVED", "reasons": ["trend_not_worsening"]}
    snap = dict(before)
    out = RE.engine_comparison("SIMULATION", "NOT_RECOVERED", before)
    assert before == snap and out["page6"]["verdict"] == "NOT_RECOVERED" and out["c5"]["outcome"] == "UNRESOLVED"
    assert out["agree"] is True


# ------------------------------------------------------------------------------------------------ the engine's payload (Physical, fake bridge: no hardware is touched)
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_torqva_recovery_engine as RT                        # noqa: E402  (its fixtures: a fake bridge that raises on any write)


def test_the_waiting_state_reports_not_evaluated_and_that_closure_is_not_recovery(tmp_path):
    clock, svc, diag = RT._make_diag(tmp_path)
    RT._push(clock, svc, diag, steps=6)
    st = diag.recovery.state("PHYSICAL")
    assert st["overall"]["verdict"] == "WAITING_FOR_INTERVENTION" and st["overall"]["assessment"] == RE.NOT_EVALUATED
    assert st["authority"]["authoritative"] == "page6" and st["incident_closure"]["implies_recovery"] is False
    assert svc.bridge.writes == 0


def test_a_recovered_physical_intervention_is_supported_and_this_workspace_is_the_only_engine(tmp_path):
    clock, svc, diag = RT._make_diag(tmp_path)
    RT._activate_healthy_ref(clock, svc, device_id="RIG-REC")
    RT._push(clock, svc, diag, rpm=1340.0, cur=2.85, volt=24.0, housing=34.0, duty=50.0, steps=20, jitter=1.0)
    diag.investigation.refresh("PHYSICAL")
    iid = RT._record_p4_intervention(diag, actual_at=clock())["intervention"]["intervention_id"]
    RT._push(clock, svc, diag, rpm=1802.0, cur=1.06, volt=24.0, housing=32.5, duty=50.0, steps=60, dt=1.0, jitter=0.5)
    res = diag.recovery.evaluate("PHYSICAL", intervention_id=iid, force=True)
    assert res["overall"]["verdict"] == "RECOVERED"                                   # unchanged: this is the verdict the engine reached before this work
    assert res["overall"]["assessment"] == RE.RECOVERY_SUPPORTED and res["overall"]["assessment_label"] == "Recovery supported by the evidence"
    assert res["authority"]["authoritative"] == "page6" and "only recovery engine" in res["authority"]["reason"]
    assert res["current_record"]["verdict"] == "RECOVERED", "the stored record keeps the engine's own verdict string"
    assert all("assessment" in h for h in res["history"])
    assert svc.bridge.writes == 0
