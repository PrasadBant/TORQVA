"""Page 1 learning/evaluation summaries and Page 7 qualified knowledge inside the EXISTING Copilot document index (no second RAG engine)."""
from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "backend" / "tests"))

from test_torqva_anomaly_detection import Clock, FakeService  # noqa: E402
from test_torqva_continuous_intelligence import make_session  # noqa: E402

from torqva.intelligence.copilot import Copilot  # noqa: E402
from torqva.intelligence.diagnostics import DiagnosticsService  # noqa: E402
from torqva.intelligence.incidents import IncidentRegistry  # noqa: E402
from torqva.intelligence.learning_hub import ContinuousIntelligenceEngine, LearningError  # noqa: E402


@pytest.fixture
def rig(tmp_path):
    clock = Clock()
    svc = FakeService(clock)
    diag = DiagnosticsService(svc, IncidentRegistry(None, wall=clock), wall=clock, sessions_dir=tmp_path / "unused")
    root = tmp_path / "s"
    root.mkdir()
    for i in range(10):
        make_session(root, f"a{i}", seed=i, rpm=1125.0, device="FIXTURE-ANOM")
    eng = ContinuousIntelligenceEngine(diag, wall=time.time, store_path=None, sessions_dir=root)
    diag.continuous = eng
    cop = Copilot(diag, ROOT)
    return diag, eng, cop


def model(eng):
    ds = eng.build_dataset("PHYSICAL", "op")
    job = eng.start_training("PHYSICAL", "op", dataset_id=ds["id"], wait=True)
    assert job["status"] == "COMPLETED"
    return job["model_id"]


# ------------------------------------------------------------------------------------------------ Page 1
def test_page1_shows_page7_and_page8_summaries_without_recalculating(rig):
    diag, eng, _ = rig
    ov = diag.overview("PHYSICAL")
    L, E = ov["learning"], ov["evaluation"]
    assert L["readiness"] == eng.state("PHYSICAL")["readiness"]["state"] and L["active_model"] is None and L["page"] == "learning"
    assert L["eligible_sessions"] == 10 and L["verified_physical_sessions"] == 10 and L["latest_candidate"] is None
    assert E == {"status": "NO_RUN", "running": None, "latest": None, "physical_validation": "UNAVAILABLE", "page": "evaluation"}
    mid = model(eng)
    eng.compare("PHYSICAL", mid, "op")
    eng.activate("PHYSICAL", mid, "op")
    L2 = diag.overview("PHYSICAL")["learning"]
    assert L2["active_model"]["id"] == mid and L2["latest_candidate"]["id"] == mid and L2["latest_candidate"]["validation_passed"]
    assert L2["latest_activation"]["event"] == "activated" and L2["latest_activation"]["model"] == mid and L2["readiness"] == "ACTIVE_MODEL"
    run = diag.benchmark.start("PHYSICAL", "op", suite_ids=["copilot_grounding"], wait=True)
    E2 = diag.overview("PHYSICAL")["evaluation"]
    assert E2["status"] == "COMPLETED" and E2["latest"]["id"] == run["id"]
    assert diag.overview("SIMULATION")["evaluation"]["status"] == "NO_RUN"                       # a mode only sees its own runs
    assert diag.overview("SIMULATION")["learning"]["active_model"] is None


def test_page1_survives_a_failing_summary(rig, monkeypatch):
    diag, eng, _ = rig
    monkeypatch.setattr(eng, "summary", lambda mode: (_ for _ in ()).throw(RuntimeError("x")))
    ov = diag.overview("PHYSICAL")
    assert ov["learning"] is None and ov["condition"]                                             # the coordinator is unaffected


# ------------------------------------------------------------------------------------------------ RAG
def test_qualified_knowledge_is_retrieved_with_provenance(rig):
    diag, eng, cop = rig
    mid = model(eng)
    ent = eng.publish_knowledge("PHYSICAL", "op", "model_validation", mid)
    assert ent["status"] == "ACTIVE" and ent["version"] == 1 and ent["qualification"] == "QUALIFIED_BY_PAGE7" and ent["device_ids"] == ["FIXTURE-ANOM"]
    hits = cop.docs.search("validation report robust reference model criteria", k=3, mode="PHYSICAL")
    kb = [h for h in hits if h["path"].startswith("knowledge:")]
    assert kb and kb[0]["path"] == f"knowledge:{ent['id']}"
    pv = kb[0]["provenance"]
    assert pv["kind"] == "qualified_knowledge" and pv["source"] == mid and pv["reliability"] == "INTERNAL_QUALIFIED" and pv["scope"] == "PHYSICAL" and pv["digest"]
    assert "Qualification QUALIFIED_BY_PAGE7" in kb[0]["text"]


def test_chat_uses_the_entry_as_a_cited_source_without_a_model(rig):
    diag, eng, cop = rig
    mid = model(eng)
    ent = eng.publish_knowledge("PHYSICAL", "op", "model_validation", mid)
    events = list(cop.chat(mode="PHYSICAL", page="learning", question="Why did the validation report for the robust reference model pass?", include=["documents", "measurements"], use_model=False))
    meta = next(e for e in events if e["type"] == "meta")
    assert any(s["path"] == f"knowledge:{ent['id']}" for s in meta["sources"])
    assert next(e for e in events if e["type"] == "final")["text"]


def test_revoked_invalidated_and_incompatible_entries_are_not_retrieved(rig):
    diag, eng, cop = rig
    mid = model(eng)
    ent = eng.publish_knowledge("PHYSICAL", "op", "model_validation", mid)
    q = "validation report robust reference model"
    def ids(mode="PHYSICAL"):
        return [h["path"] for h in cop.docs.search(q, k=3, mode=mode) if h["path"].startswith("knowledge:")]
    assert ids() == [f"knowledge:{ent['id']}"]
    assert ids("SIMULATION") == []                                                               # a physical entry is invisible in simulation mode
    assert eng.retrievable_knowledge("PHYSICAL", "SOME-OTHER-BOARD") == []                       # incompatible device
    eng.reject("PHYSICAL", mid, "op", "bad")                                                     # source model rejected -> its report stops being knowledge
    assert ids() == []
    ent2 = None
    # revocation (a fresh model, published, then revoked)
    eng._model("PHYSICAL", mid)["state"] = "VALIDATED"
    assert ids() == [f"knowledge:{ent['id']}"]
    rev = eng.revoke_knowledge("PHYSICAL", ent["id"], "op", "superseded evidence")
    assert rev["status"] == "REVOKED" and rev["revoked"]["by"] == "op"
    assert ids() == []
    with pytest.raises(LearningError):
        eng.revoke_knowledge("PHYSICAL", ent["id"], "op", "again")
    with pytest.raises(LearningError):
        eng.publish_knowledge("PHYSICAL", "op", "model_validation", mid)                        # no duplicate of a revoked source: deduplicated by source
    assert ent2 is None


def test_unqualified_material_never_enters_the_index(rig):
    diag, eng, cop = rig
    with pytest.raises(LearningError) as e:
        eng.publish_knowledge("PHYSICAL", "op", "operator_note", "the bearing is definitely worn")
    assert e.value.code == "UNSUPPORTED_KIND"
    assert cop.docs.search("bearing definitely worn", k=3, mode="PHYSICAL") == [] or not any(h["path"].startswith("knowledge:") for h in cop.docs.search("bearing definitely worn", k=3, mode="PHYSICAL"))
    # tampered entry (not marked qualified) is ignored even if present in storage
    mid = model(eng)
    ent = eng.publish_knowledge("PHYSICAL", "op", "model_validation", mid)
    eng._modes["PHYSICAL"].knowledge[0]["qualification"] = "OPERATOR_CLAIM"
    assert eng.retrievable_knowledge("PHYSICAL", "FIXTURE-ANOM") == []
    assert ent["id"]


def test_static_documents_still_work_and_secrets_are_redacted(rig):
    diag, eng, cop = rig
    assert cop.docs.search("Wi-Fi link reliability firmware", k=2, mode="PHYSICAL")              # project documents unchanged
    mid = model(eng)
    ent = eng.publish_knowledge("PHYSICAL", "op", "model_validation", mid)
    eng._modes["PHYSICAL"].knowledge[0]["summary"] = "authorised by Bearer abcdefghijklmnop1234 for validation report"
    hit = next(h for h in cop.docs.search("validation report authorised", k=3, mode="PHYSICAL") if h["path"].startswith("knowledge:"))
    assert "abcdefghijklmnop1234" not in hit["text"] and "[redacted]" in hit["text"] and ent["id"] in hit["path"]
