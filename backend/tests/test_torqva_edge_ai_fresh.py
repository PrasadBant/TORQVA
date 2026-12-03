"""Fresh independent synthetic evaluation (`test_fresh`): protocol frozen before scoring, registered model scored untouched, every method reported, no tuning.

These tests do not assert that the neural model wins. They assert that the evaluation is what it claims to be.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from torqva.edge_ai import dataset as D
from torqva.edge_ai import fresh_eval as FE
from torqva.edge_ai import fresh_protocol as FP
from torqva.edge_ai import registry as R
from torqva.edge_ai import schema as S

ART = D.ARTIFACT_DIR
pytestmark = pytest.mark.skipif(not (ART / "ea-0.1.0" / "fresh_evaluation.json").exists(), reason="fresh evaluation not generated (python -m torqva.edge_ai.fresh_eval)")


@pytest.fixture(scope="module")
def stored():
    return json.loads((ART / "ea-0.1.0" / "fresh_evaluation.json").read_text(encoding="utf-8"))


def test_the_protocol_and_the_session_specification_match_what_was_frozen():
    rec = json.loads((ART / "fresh_eval_protocol.json").read_text(encoding="utf-8"))
    assert rec["frozen_before_scoring"] is True
    assert FP.protocol_hash() == rec["protocol_sha256"], "the protocol changed after it was frozen"
    assert D.spec_hash("test_fresh") == rec["session_spec_sha256"], "the session specification changed after it was frozen"
    assert "test_fresh" in D.FROZEN and rec["sessions"] == len(D.SPLITS["test_fresh"]) == 525
    D.assert_no_leakage()                                                          # no session shares a seed with training, validation, calibration, dev or any other test split


def test_the_fresh_set_really_is_new_in_seeds_severities_and_scenarios():
    seeds = {s["seed"] for s in D.SPLITS["test_fresh"]}
    others = {s["seed"] for n, v in D.SPLITS.items() if n != "test_fresh" for s in v}
    assert not (seeds & others)
    used_before = {s["severity"] for n in ("test_main", "test_shift", "dev") for s in D.SPLITS[n]}
    fresh_fault_sev = {s["severity"] for s in D.SPLITS["test_fresh"] if s["kind"] != "healthy" and s["severity"] > 0 and "ramp" not in s}
    assert {0.35, 0.6, 0.85} <= fresh_fault_sev and not ({0.35, 0.85} & used_before)           # 0.35 and 0.85 were never used anywhere else
    labels = set(FP.scenario_labels())
    assert {"faults_during_speed_ramps", "gradual_degradation", "shifted_faults", "fault_onset", "nuisance"} <= labels


def test_the_scoring_rules_in_the_protocol_are_the_ones_the_firmware_uses():
    p = FP.PROTOCOL["persistence"]
    assert (p["enter_windows"], p["exit_windows"], p["exit_level"]) == (S.PERSIST_ENTER, S.PERSIST_EXIT, S.EXIT_LEVEL)
    assert "99.5th percentile" in FP.PROTOCOL["operating_rule"] and "never derived from test_fresh" in FP.PROTOCOL["operating_rule"]


def test_the_report_is_bound_to_the_frozen_protocol_and_the_registered_model(stored):
    assert stored["protocol_sha256"] == FP.protocol_hash() and stored["frozen_spec_sha256"] == D.spec_hash("test_fresh")
    assert stored["origin"] == "synthetic" and stored["version"] == "ea-0.1.0"
    art = R.load("ea-0.1.0")
    assert stored["thresholds_source"].startswith("original healthy validation split")
    assert [round(float(t), 9) for t in art.thresholds] == [round(float(t), 9) for t in json.loads((ART / "ea-0.1.0" / "metadata.json").read_text())["thresholds"]["int8"]]


def test_the_machinery_reproduced_the_stored_test_main_results_before_scoring_anything_new(stored):
    assert stored["self_check_vs_stored_test_main"]["max_abs_auroc_difference"] < 1e-3


def test_every_method_is_reported_including_the_ones_that_beat_the_neural_model(stored):
    assert set(stored["methods"]) == set(FE.METHODS)
    for k, m in stored["methods"].items():
        assert {"overall", "by_fault", "by_severity", "scenarios", "sessions", "nuisance_windows"} <= set(m), k
        assert m["overall"]["n_windows"] == 20000          # (120+30+40 healthy + 150+30+30 fault sessions) x 50 windows; onset, gradual and nuisance sessions are reported separately
    best = max(stored["methods"], key=lambda k: stored["methods"][k]["overall"]["auroc"])
    assert best.startswith("fusion")                                           # recorded as found; the test does not demand that the neural model wins
    assert set(stored["comparison_with_earlier_splits"]) == set(FE.METHODS)


def test_weak_results_are_present_in_the_report_and_not_filtered_out(stored):
    n = stored["methods"]["neural_int8"]
    assert n["by_fault"]["looseness"]["auroc"] < 0.85                          # the known weak fault family is still weak and still reported
    assert n["by_severity"]["0.35"]["recall"] < 0.7
    assert n["nuisance_windows"]["clipping"]["abstained"] > 0 and n["nuisance_windows"]["mic_dropout"]["abstained"] > 0
    assert stored["methods"]["vibration_statistical"]["by_fault"]["electrical"]["auroc"] < 0.6        # a baseline's weakness is reported too


def test_the_evaluation_is_reproducible_to_the_last_digit(stored):
    again = FE.evaluate("ea-0.1.0")
    for k in FE.METHODS:
        assert again["methods"][k]["overall"]["auroc"] == pytest.approx(stored["methods"][k]["overall"]["auroc"], abs=1e-12), k
        assert again["methods"][k]["overall"]["confusion"] == stored["methods"][k]["overall"]["confusion"], k


def test_scoring_is_refused_if_the_frozen_protocol_was_altered(monkeypatch):
    monkeypatch.setitem(FP.PROTOCOL, "disclosure", "edited after the fact")
    with pytest.raises(RuntimeError, match="changed after it was frozen"):
        FE.evaluate("ea-0.1.0")
