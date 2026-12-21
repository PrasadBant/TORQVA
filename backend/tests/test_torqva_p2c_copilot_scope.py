"""Copilot retrieval scope (Phase 2 corrections): a table row that merely shares a word is not an answer.

The defect: a report's table row labelled "Cost" (seconds of compute time) was quoted as the answer to "What is the operating cost of the rig per hour?", and a Firmware Manager
sentence was quoted as the answer to "Who is the project manager?". The fix is general: the KIND of fact a question needs (money, a business attribute, something outside the
rig) is decided from the question, a passage answers it only if it states that kind of fact, and research reports rank below primary documents unless the question is about an
evaluation. Every fixture here is a temporary corpus; nothing reads the repository documents except the frozen-gold check.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from torqva.intelligence import copilot as C                    # noqa: E402
from torqva.intelligence import copilot_support as S            # noqa: E402

DOCS = "docs"                                                    # fixture documents live under this folder name inside a temporary directory (not repository paths)
GOLD = ROOT / "docs" / "eval" / "copilot" / "gold_p2c_v1.json"

RESEARCH_BANNER = "**SIMULATION PERFORMANCE - NOT PHYSICAL VALIDATION.** Every number here comes from the simulation engine.\n\n"
COST_ROW_REPORT = (RESEARCH_BANNER + "# Audit\n\n## 2.5 Performance evaluation\n\n| Item | Detail |\n|---|---|\n"
                   "| Outputs | window precision, recall and false-alarm episodes per healthy hour of operation |\n"
                   "| Cost | Page 8 suites: recovery 45 s, ablation 80 s, soak 40 s, the rest under 15 s of wall time |\n")
OPERATING = ("# Operating limits\n\n## Speed\n\nThe motor runs in two speed tiers, 2400 and 3000 rpm, set by the operating mode.\n"
             "The instant over-current protection acts at 5.0 A.\n")
SUPPLY = "# Supply\n\n## Rating\n\nThe motor supply is 12 V and the motor draws 1.2 A at its normal operating speed.\n"
EVALUATION = (RESEARCH_BANNER + "# Evaluation report\n\n## Anomaly detection\n\nOn the frozen test set the selected anomaly detector has a healthy false-positive rate of 0.0016.\n"
              "The 95 % event recall target was not reached: recall is 0.496.\n")
OPS_WITH_ANOMALY = "# Alarms\n\n## Anomaly alarms\n\nAn anomaly alarm on the operator console is cleared with the acknowledge button; the false alarm counter resets daily.\n"


class Disconnected:
    def snapshot(self):
        return {"connection": "DISCONNECTED", "handshake": False}

    def measurements(self, mode):
        return {"values": {}, "handshake": False, "connection": "DISCONNECTED", "reason": "no device connected"}


FILLER = {f"misc/FILLER_{i}.md": f"# Filler {i}\n\n## Topic {i}\n\nThe {w}{i} subsystem is described in this background note, which covers its mounting, labelling and cleaning in routine bench work.\n"
          for i, w in enumerate(["bracket", "cable", "enclosure", "fastener", "label", "gasket", "heatsink", "jumper", "knob", "lamp", "panel", "washer"] * 4)}


def make_copilot(tmp_path, files):
    """The fixture corpus plus unrelated background notes, so term rarity looks like the real index (a three-document index makes every word rare or every word common)."""
    for rel, body in {**FILLER, **files}.items():
        p = tmp_path / "docs" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")
    cp = C.Copilot(Disconnected(), tmp_path)
    cp.docs.build()
    return cp


def ask(cp, q):
    ev = list(cp.chat(mode="SIMULATION", page="overview", question=q, include=["measurements", "findings", "documents"], use_model=False))
    return [e for e in ev if e["type"] == "final"][-1]


def declined(f):
    return f.get("fast_path") in ("document_abstain", "hardware_fact_not_recorded") and "can't answer" in f["text"]


# ------------------------------------------------------------------------------------------------ the defect, on a corpus that contains a `| Cost |` row
@pytest.mark.parametrize("q", [
    "What is the operating cost of the rig per hour?",
    "How much does it cost to run the rig for one hour?",
    "What is the running expense of the test bench per day?",
    "How expensive is it to operate the bench for an hour?",
    "What is the hourly price of operating the rig?",
    "What is the return on investment of the system?",
])
def test_a_money_question_is_not_answered_by_a_row_labelled_cost(tmp_path, q):
    cp = make_copilot(tmp_path, {"reports/AUDIT.md": COST_ROW_REPORT, "architecture/OPERATING_LIMITS.md": OPERATING})
    f = ask(cp, q)
    assert declined(f), f["text"]
    assert "45 s" not in f["text"] and "Page 8" not in f["text"], "the compute-time row was quoted as the answer"


def test_the_decline_names_the_missing_information_and_the_recorded_consumption_is_not_invented(tmp_path):
    cp = make_copilot(tmp_path, {"reports/AUDIT.md": COST_ROW_REPORT, "hardware/SUPPLY.md": SUPPLY})
    f = ask(cp, "How much would it cost in electricity to run the motor for an hour at its normal current?")
    assert declined(f)
    assert "tariff" in f["text"].lower() and "price" in f["text"].lower(), "the answer must say what is missing"
    assert "operating hours" in f["text"]


def test_consumption_from_the_live_measurements_is_named_with_its_source_but_still_no_cost_is_given(tmp_path):
    class Live(Disconnected):
        def measurements(self, mode):
            return {"values": {"power": {"value": 14.4, "unit": "W", "label": "Input power", "source": "MEASURED", "age_s": 0.4}}, "handshake": True}
    for rel, body in {"reports/AUDIT.md": COST_ROW_REPORT}.items():
        p = tmp_path / "docs" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")
    cp = C.Copilot(Live(), tmp_path)
    f = ask(cp, "How much would one hour of motor operation cost me in electricity?")
    assert declined(f) and "14.4" in f["text"] and "measured" in f["text"].lower() and "tariff" in f["text"].lower()


@pytest.mark.parametrize("q", [
    "How long is the warranty on the motor?", "Is the motor still under warranty?", "How many technicians are needed to staff the rig?",
    "Who is the project manager of TORQVA?", "Which supplier sells the motor?", "What is the lead time for a replacement driver?",
])
def test_a_business_attribute_must_be_named_in_the_passage(tmp_path, q):
    cp = make_copilot(tmp_path, {"architecture/OPERATING_LIMITS.md": OPERATING + "\nThe Firmware Manager has three tabs and a manager of build jobs.\n", "reports/AUDIT.md": COST_ROW_REPORT})
    assert declined(ask(cp, q))


@pytest.mark.parametrize("q", ["Will it rain at the lab tomorrow?", "What is the temperature outside the lab today?", "What is the weather like for the site visit?", "Which airline should I book for the site visit?"])
def test_a_question_outside_the_rig_is_never_answered_from_a_document(tmp_path, q):
    cp = make_copilot(tmp_path, {"architecture/OPERATING_LIMITS.md": OPERATING + "\nThe temperature of the housing is measured and the weather of a test day is not recorded.\n"})
    assert declined(ask(cp, q))


def test_a_money_question_is_answered_when_a_passage_states_an_amount(tmp_path):
    cp = make_copilot(tmp_path, {"hardware/PARTS.md": "# Parts\n\n## Operating cost\n\nThe operating cost of the rig is about 0.15 EUR per hour at the lab electricity tariff.\n"})
    f = ask(cp, "What is the operating cost of the rig per hour?")
    assert f["fast_path"] == "document_extract" and "0.15 EUR" in f["text"]


def test_a_compute_cost_question_is_not_treated_as_a_money_question(tmp_path):
    cp = make_copilot(tmp_path, {"reports/AUDIT.md": COST_ROW_REPORT})
    f = ask(cp, "What is the cost in wall time of the page 8 suites?")
    assert f["fast_path"] == "document_extract" and "45 s" in f["text"]


def test_scope_classification_is_decided_from_the_question_alone():
    assert S.classify_scope("What is the operating cost of the rig per hour?")["kind"] == "money"
    assert S.classify_scope("What is the compute cost of the detector?")["kind"] is None
    assert S.classify_scope("Is the motor under warranty?")["kind"] == "business"
    assert S.classify_scope("Will it rain tomorrow?")["kind"] == "external"
    assert S.classify_scope("What are the two speed tiers?")["kind"] is None
    assert S.attribute_gap("what is the cost per hour", "Cost | recovery 45 s, ablation 80 s") == "money"
    assert S.attribute_gap("what is the cost per hour", "The rig costs 0.15 EUR per hour") is None


# ------------------------------------------------------------------------------------------------ research reports: retrieved when relevant, labelled when quoted
def test_a_research_report_ranks_below_the_primary_document_for_an_operational_question(tmp_path):
    ix_files = {"reports/EVAL.md": RESEARCH_BANNER + "# Evaluation\n\n## Sweep\n\nThe simulation swept speed tiers of the motor at 600, 1200 and 1800 rpm.\n",
                "architecture/OPERATING_LIMITS.md": OPERATING}
    cp = make_copilot(tmp_path, ix_files)
    top = cp.docs.search("What are the speed tiers of the motor?", k=2)
    assert top[0]["path"] == "docs/architecture/OPERATING_LIMITS.md", [h["path"] for h in top]
    assert {c["klass"] for c in cp.docs.chunks if c["path"].endswith("EVAL.md")} == {"research"}


def test_a_research_question_retrieves_the_research_report_and_the_answer_says_it_is_simulation_evidence(tmp_path):
    cp = make_copilot(tmp_path, {"reports/EVAL.md": EVALUATION, "architecture/ALARMS.md": OPS_WITH_ANOMALY})
    q = "What is the healthy false-positive rate of the selected anomaly detector on the frozen test set?"
    assert cp.docs.search(q, k=1)[0]["path"] == DOCS + "/reports/EVAL.md"
    f = ask(cp, q)
    assert f["fast_path"] == "document_extract" and "0.0016" in f["text"]
    assert "research report" in f["text"] and "not a measurement on the physical rig" in f["text"]


def test_an_answer_from_a_primary_document_keeps_the_plain_label(tmp_path):
    cp = make_copilot(tmp_path, {"architecture/OPERATING_LIMITS.md": OPERATING, "reports/EVAL.md": EVALUATION})
    f = ask(cp, "At what current does the instant over-current protection act?")
    assert f["fast_path"] == "document_extract" and "quoted from the project documents" in f["text"] and "5.0 A" in f["text"]


def test_a_passage_that_marks_a_value_as_not_measured_says_so(tmp_path):
    cp = make_copilot(tmp_path, {"hardware/NOTES.md": "# Notes\n\n## Sweep time\n\nThe wall time of the page sweep is NOT MEASURED here; the estimate is 30 s per page.\n"})
    f = ask(cp, "What is the wall time of the page sweep?")
    assert f["fast_path"] == "document_extract" and "not measured" in f["text"].lower() and "estimate" in f["text"].lower()


# ------------------------------------------------------------------------------------------------ the benchmark file is frozen
def test_the_p2c_gold_file_is_frozen_and_its_sidecar_matches():
    g = json.loads(GOLD.read_text(encoding="utf-8"))
    assert hashlib.sha256(json.dumps(g["items"], sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest() == g["items_sha256"], "p2c_v1 items changed after they were frozen"
    side = (GOLD.parent / "gold_p2c_v1.sha256").read_text(encoding="utf-8")
    assert hashlib.sha256(GOLD.read_bytes()).hexdigest() in side
    assert g["subsets"] == {"dev": sum(i["subset"] == "dev" for i in g["items"]), "heldout": sum(i["subset"] == "heldout" for i in g["items"])}
    assert all(i["subset"] in ("dev", "heldout") for i in g["items"])
    assert {i["category"] for i in g["items"] if not i["answerable"]} == {"oos"}


# ------------------------------------------------------------------------------------------------ an attached incident does not make an off-topic question answerable
def ask_with_incident(cp, q):
    ev = list(cp.chat(mode="SIMULATION", page="recovery", question=q, include=["measurements", "findings", "documents"], incident="INC-SIM-0001", use_model=False))
    return [e for e in ev if e["type"] in ("final", "error")][-1]


@pytest.mark.parametrize("q", ["What is the operating cost of the rig per hour?", "How much does the electricity for this run cost?",
                               "What is the weather forecast for tomorrow?"])
def test_an_out_of_scope_question_with_an_incident_attached_is_declined_not_answered_from_the_incident(tmp_path, q):
    """Found in the browser verification: with an incident open, a money question returned the incident digest instead of a decline."""
    cp = make_copilot(tmp_path, {"reports/AUDIT.md": COST_ROW_REPORT, "ops/OPERATING_LIMITS.md": OPERATING})
    f = ask_with_incident(cp, q)
    assert f["type"] == "final" and declined(f), f


def test_an_evaluation_question_with_an_incident_attached_is_answered_from_the_report_with_its_label(tmp_path):
    cp = make_copilot(tmp_path, {"reports/EVALUATION.md": EVALUATION, "ops/OPERATING_LIMITS.md": OPERATING})
    f = ask_with_incident(cp, "What is the healthy false-positive rate of the selected detector on the frozen test set?")
    assert f["type"] == "final" and "0.0016" in f["text"], f
    assert "research report: a simulation evaluation, not a measurement on the physical rig" in f["text"]


def test_the_experimental_label_used_by_the_application_names_an_evaluation_question():
    assert S.asks_research("What is the event detection rate of the experimental detector?", strict=True)
    assert not S.asks_research("What is the current motor speed?", strict=True)
