"""Copilot source selection by model identity (Phase 2 approval). Defect: a question about the experimental Phase 2 detector was answered from the Phase 1 baseline report.

Every corpus here is a temporary fixture with invented numbers, so a pass cannot come from the repository's own reports or from a document name.
"""
import hashlib
import json
from pathlib import Path

import pytest

from test_torqva_p2c_copilot_scope import RESEARCH_BANNER, make_copilot
from torqva.intelligence import copilot_sources as CS

ROOT = Path(__file__).resolve().parents[2]

OLD = RESEARCH_BANNER + "# Phase 1 baseline report\n\n## Anomaly detection\n\nThe Phase 1 baseline detector has an event recall of 0.311 on the frozen test set simds_aaa111.\n"
NEW = (RESEARCH_BANNER + "# Phase 2 evaluation\n\n## Experimental candidates\n\nThe experimental Phase 2 detector has an event recall of 0.722 on the frozen test set simds_bbb222.\n\n"
       "## Active runtime\n\nThe active detector has an event recall of 0.455 on the same test set.\n")
ABOUT_COPILOT = "# Closure\n\n## Copilot retrieval\n\nThe Copilot answered a question about the event recall of the experimental Phase 2 detector with 0.999, which was wrong.\n"


def _answer(cp, q):
    r = cp._document_answer(q, "SIMULATION", ("documents",), 0.0)
    return r["text"], r["fast_path"]


@pytest.fixture(params=[("a_old.md", "z_new.md"), ("z_old.md", "a_new.md")])
def cp(tmp_path, request):
    old, new = request.param                                       # neither the file name nor its order may decide
    return make_copilot(tmp_path, {f"reports/{old}": OLD, f"reports/{new}": NEW, "reports/closure.md": ABOUT_COPILOT})


@pytest.mark.parametrize("q, value", [
    ("What event recall does the experimental Phase 2 detector reach?", "0.722"),
    ("What is the event recall of the Phase 1 baseline detector?", "0.311"),
    ("What event recall does the active detector have?", "0.455"),
    ("What event recall was measured for the detector on simds_aaa111?", "0.311"),
])
def test_each_model_is_answered_from_a_passage_about_that_model(cp, q, value):
    text, path = _answer(cp, q)
    assert path == "document_extract" and value in text, text
    assert not [v for v in ("0.311", "0.722", "0.455", "0.999") if v != value and v in text], text


@pytest.mark.parametrize("q", ["What event recall does the Phase 7 detector reach?", "What event recall was measured for the detector on simds_ccc333?"])
def test_an_unknown_phase_or_dataset_is_declined_not_answered_from_a_neighbour(cp, q):
    text, path = _answer(cp, q)
    assert path == "document_abstain" and not any(v in text for v in ("0.311", "0.722", "0.455")), text


def test_another_studys_selected_method_is_not_the_experimental_candidate(tmp_path):
    other = RESEARCH_BANNER + "# Tolerance study\n\n## Validation outcome\n\nThe selected detector tolerance gives an event recall of 0.987 on four scenarios.\n"
    only_other = make_copilot(tmp_path / "a", {"reports/study.md": other})
    text, path = _answer(only_other, "What event recall does the experimental detector reach?")
    assert path == "document_abstain" and "0.987" not in text, text
    both = make_copilot(tmp_path / "b", {"reports/study.md": other, "reports/p2.md": NEW})
    text, _ = _answer(both, "What event recall does the experimental detector reach?")
    assert "0.722" in text and "0.987" not in text, text


def test_a_document_that_defines_selected_as_experimental_may_use_the_word_alone(tmp_path):
    doc = RESEARCH_BANNER + "# Results\n\n## Detection\n\nThe selected detector is experimental and not promoted.\n\nEvents found per fault kind:\n\n| Fault | Existing | Selected |\n|---|---|---|\n| gear wear | 11 / 40 | 23 / 40 |\n"
    text, _ = _answer(make_copilot(tmp_path, {"reports/r.md": doc}), "How many gear wear events did the experimental detector find?")
    assert "23 / 40" in text, text


def test_a_difference_between_models_is_not_quoted_as_the_value_of_one(tmp_path):
    doc = RESEARCH_BANNER + "# Results\n\n## Decision\n\nThe experimental detector was kept for +0.081 paired event recall.\n\n## Test\n\nThe experimental detector has an event recall of 0.722.\n"
    text, _ = _answer(make_copilot(tmp_path, {"reports/r.md": doc}), "What event recall does the experimental detector reach?")
    assert "0.722" in text and "+0.081" not in text, text


def test_an_event_recall_is_not_answered_with_a_window_recall(tmp_path):
    doc = RESEARCH_BANNER + "# Results\n\n## Test\n\nWindow recall of the experimental detector is 0.533.\n\nThe experimental detector finds events with an event recall of 0.722.\n"
    text, _ = _answer(make_copilot(tmp_path, {"reports/r.md": doc}), "What event recall does the experimental detector reach?")
    assert "0.722" in text and "0.533" not in text, text


def test_a_document_title_does_not_cover_a_section_about_another_baseline(tmp_path):
    doc = RESEARCH_BANNER + "# Phase 1 baseline\n\n## The measurement\n\nThe dataset used here is simds_aaa111bbb.\n\n## Baseline 2\n\nThe dataset used here is simds_ccc222ddd, same size (Baseline 1: 40 rows).\n\n| Name | Engine |\n|---|---|\n| Baseline 1 (Phase 1) | physics-1.0.0 |\n"
    text, _ = _answer(make_copilot(tmp_path, {"reports/r.md": doc}), "Which dataset was used for the Phase 1 baseline?")
    assert "simds_aaa111bbb" in text and "simds_ccc222ddd" not in text, text


def test_a_rate_per_hour_is_not_answered_with_a_rate_per_window(tmp_path):
    doc = RESEARCH_BANNER + "# Results\n\n## Baseline 1\n\nBaseline 1 has a window false-alarm rate of 0.313.\n\nBaseline 1 raises 4.4 false alarms per healthy hour.\n"
    text, _ = _answer(make_copilot(tmp_path, {"reports/r.md": doc}), "How many false alarms per healthy hour did Baseline 1 give?")
    assert "4.4" in text and "0.313" not in text, text


def test_a_question_about_an_evaluated_model_is_not_answered_with_the_rigs_sensor_list(tmp_path):
    cp = make_copilot(tmp_path, {"reports/p2.md": NEW})
    final = [e for e in cp.chat(mode="SIMULATION", page="overview", question="How many sensor drift events did the experimental detector catch?", include=["documents"], use_model=False) if e.get("type") == "final"][-1]
    assert not str(final.get("fast_path")).startswith("hardware_fact"), final["text"]


def test_a_question_that_names_no_model_uses_ordinary_retrieval():
    assert CS.question_identity("What is the motor supply voltage?") is None


@pytest.mark.parametrize("name, count", [("p2d_v1", 31), ("p2d_v2", 16)])
def test_the_frozen_question_sets_are_unchanged(name, count):
    GOLD = ROOT / "docs" / "eval" / "copilot" / f"gold_{name}.json"
    assert hashlib.sha256(GOLD.read_bytes().replace(b"\r\n", b"\n")).hexdigest() == (GOLD.with_suffix(".sha256")).read_text(encoding="utf-8").split()[0]
    d = json.loads(GOLD.read_text(encoding="utf-8"))
    assert hashlib.sha256(json.dumps(d["items"], sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest() == d["items_sha256"] and len(d["items"]) == count
