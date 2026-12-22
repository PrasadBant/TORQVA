"""Task B: the learning hub's quarantine, and the repair script that applies it to a contaminated physical learning state (synthetic stand-in data; the real
stores are never read here)."""
import copy
import importlib.util
import json
import sys
from pathlib import Path

import pytest

from torqva.intelligence import learning_hub as LH
from torqva.intelligence.bench_harness import Rig

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("p2c_repair", ROOT / "scripts" / "simulation" / "p2c_repair_learning_state.py")
REPAIR = importlib.util.module_from_spec(_spec)
sys.modules["p2c_repair"] = REPAIR
_spec.loader.exec_module(REPAIR)
FAKE = 1_800_000_000.0


def _model(mid, ds, state="VALIDATED", passed=True):
    return {"id": mid, "family": "robust_reference", "version": 1, "mode": "PHYSICAL", "scope": "PHYSICAL", "state": state, "parent_version": None, "dataset_id": ds,
            "dataset_fingerprint": "f", "training_job": "TJ", "created_at": 1.79e9, "seed": 5, "feature_schema": {}, "device_ids": ["RIG-BENCH"],
            "artifact": {"fit": {"bins": {}, "bin_rpm": 250.0}, "threshold_z": 2.5}, "artifact_digest": "d", "split_sessions": {}, "validation": {"passed": passed, "false_alarm": {"rate": 0.0}},
            "holdout": {"verdict": "ELIGIBLE_NO_CHAMPION"}, "activation": None, "limitations": []}


def _ds(did, created_by="bench", devices=("RIG-BENCH",), sessions=("abl_0", "abl_1")):
    return {"id": did, "mode": "PHYSICAL", "created_by": created_by, "device_ids": list(devices), "sessions": list(sessions), "created_at": 1.79e9}


def _contaminated(tmp_path):
    P = {"datasets": [_ds("DS-PHY-0001"), _ds("DS-PHY-0002", "local-dev", ("RIG-1",), ("20261211_081149_physical",))],
         "models": [_model("MDL-PHY-0001", "DS-PHY-0001", "ACTIVE"), _model("MDL-PHY-0002", "DS-PHY-0001"), _model("MDL-PHY-0003", "DS-PHY-0002")],
         "jobs": [{"id": "TJ-PHY-0001", "dataset_id": "DS-PHY-0001", "status": "COMPLETED"}], "shadow": [], "knowledge": [],
         "history": [{"at": 1.7e9, "event": "dataset_refused", "by": "local-dev"}, {"at": 1.79e9, "event": "activated", "by": "bench", "model": "MDL-PHY-0001", "previous": None}],
         "active_id": "MDL-PHY-0001", "activation_stack": [None], "latest_assessment": {"at": 1.7e9}, "seq": {"dataset": 2, "model": 3, "job": 1}}
    d = {"schema_version": "continuous-intelligence-v1", "policy_version": "p7", "saved_at": 1.79e9, "modes": {"PHYSICAL": P, "SIMULATION": {"datasets": [], "models": [], "jobs": [], "shadow": [], "history": [], "knowledge": [], "active_id": None, "activation_stack": [], "seq": {}}}}
    f = tmp_path / "continuous_intelligence.json"
    f.write_text(json.dumps(d), encoding="utf-8")
    return f, d


def test_quarantine_makes_a_model_unselectable_and_keeps_the_record(tmp_path):
    rig = Rig(tmp_path / "rig")
    f, _ = _contaminated(tmp_path)
    e = LH.ContinuousIntelligenceEngine(rig.diag, store_path=f)
    assert e.active_reference("PHYSICAL") is not None                              # before: the bench model is the physical reference
    e.quarantine("PHYSICAL", "MDL-PHY-0001", "operator", "bench rig output", {"source": "ablation"})
    assert e.active_reference("PHYSICAL") is None and e.active_model("PHYSICAL") is None
    m = e.get_model("PHYSICAL", "MDL-PHY-0001")
    assert m["state"] == "QUARANTINED" and m["quarantine"]["original_state"] == "ACTIVE" and m["quarantine"]["provenance"] == {"source": "ablation"}
    with pytest.raises(LH.LearningError) as ex:
        e.activate("PHYSICAL", "MDL-PHY-0001", "operator")
    assert ex.value.code == "QUARANTINED" if hasattr(ex.value, "code") else "QUARANTINED" in str(ex.value)
    again = e.quarantine("PHYSICAL", "MDL-PHY-0001", "operator", "again")                      # idempotent
    assert again["quarantine"]["reason"] == "bench rig output"
    with pytest.raises(LH.LearningError):
        e.quarantine("PHYSICAL", "MDL-PHY-0002", "", "no operator")
    reloaded = LH.ContinuousIntelligenceEngine(rig.diag, store_path=f)                          # persisted
    assert reloaded.active_reference("PHYSICAL") is None and reloaded.get_model("PHYSICAL", "MDL-PHY-0001")["state"] == "QUARANTINED"


def test_a_quarantined_model_cannot_be_restored_by_rollback(tmp_path):
    rig = Rig(tmp_path / "rig")
    f, d = _contaminated(tmp_path)
    d["modes"]["PHYSICAL"]["active_id"], d["modes"]["PHYSICAL"]["activation_stack"] = "MDL-PHY-0003", ["MDL-PHY-0001"]
    d["modes"]["PHYSICAL"]["models"][2]["state"] = "ACTIVE"
    f.write_text(json.dumps(d), encoding="utf-8")
    e = LH.ContinuousIntelligenceEngine(rig.diag, store_path=f)
    e.quarantine("PHYSICAL", "MDL-PHY-0001", "operator", "bench rig output")
    with pytest.raises(LH.LearningError):
        e.rollback("PHYSICAL", "operator")
    assert e.active_reference("PHYSICAL") is not None and e.get_model("PHYSICAL", "MDL-PHY-0003")["state"] == "ACTIVE"


def test_the_repair_quarantines_only_bench_models_clears_the_active_state_and_is_idempotent(tmp_path):
    f, d = _contaminated(tmp_path)
    log = {}
    n = REPAIR.repair_continuous(d, log, 1.8e9 - 5e6)
    P = d["modes"]["PHYSICAL"]
    by_id = {m["id"]: m for m in P["models"]}
    assert by_id["MDL-PHY-0001"]["state"] == "QUARANTINED" and by_id["MDL-PHY-0002"]["state"] == "QUARANTINED"
    assert by_id["MDL-PHY-0003"]["state"] == "VALIDATED" and "quarantine" not in by_id["MDL-PHY-0003"], "a model from a real session must be left alone"
    assert P["active_id"] is None and P["activation_stack"] == [] and n > 0
    assert any(h["event"] == "dataset_refused" and h["by"] == "local-dev" for h in P["history"]), "legitimate history is kept"
    assert {x["id"] for x in P["datasets"]} == {"DS-PHY-0001", "DS-PHY-0002"} and len(P["models"]) == 3, "nothing is deleted"
    snap = copy.deepcopy(d)
    assert REPAIR.repair_continuous(d, {}, 1.8e9) == 0 and d == snap


def _fixture_store(real_t=1.79e9):
    rec = lambda i, t, v, par=None: {"recovery_id": f"REC6-PHY-{i:04d}", "record_version": i, "parent_recovery_id": par, "verdict": v, "evaluated_at": t, "device_id": "RIG-1"}
    P = {"records": [rec(33, real_t, "WAITING_FOR_POST_EVIDENCE"), rec(34, FAKE, "NOT_COMPARABLE", "REC6-PHY-0033") | {"post_window": {"start_t": FAKE - 44, "end_t": FAKE}}],
         "revisions": [{"revision_id": "RVR-PHY-0033", "recovery_id": "REC6-PHY-0033", "at": real_t}, {"revision_id": "RVR-PHY-0034", "recovery_id": "REC6-PHY-0034", "at": FAKE}],
         "events": [{"at": real_t, "kind": "recovery_assessed", "recovery_id": "REC6-PHY-0033"}, {"at": FAKE, "kind": "recovery_assessed", "recovery_id": "REC6-PHY-0034"}],
         "handovers_p7": {"REC6-PHY-0033": {"t_start": real_t}, "REC6-PHY-0034": {"t_start": FAKE}}, "selected_record_id": "REC6-PHY-0034", "last_session_id": "physical-live",
         "last_digest": "abc", "rec_seq": 34, "rev_seq": 34, "ho_seq": 34}
    return {"schema_version": "page6-rec-v2", "saved_at": FAKE, "modes": {"PHYSICAL": P, "SIMULATION": {"records": [rec(1, FAKE, "X")], "revisions": [], "events": []}}}


def test_the_repair_reverts_the_fixture_stamped_recovery_record_and_keeps_an_audit_trail():
    d = _fixture_store()
    log = {}
    n = REPAIR.repair_fixture_store("recovery_verifications", d, log, 1.79e9 + 10)
    P = d["modes"]["PHYSICAL"]
    assert n > 0 and [r["recovery_id"] for r in P["records"]] == ["REC6-PHY-0033"] and P["records"][-1]["verdict"] == "WAITING_FOR_POST_EVIDENCE"
    assert [r["revision_id"] for r in P["revisions"]] == ["RVR-PHY-0033"] and list(P["handovers_p7"]) == ["REC6-PHY-0033"]
    assert P["selected_record_id"] == "REC6-PHY-0033" and P["last_session_id"] is None
    assert P["events"][-1]["kind"] == "contamination_reverted" and "REC6-PHY-0034" in P["events"][-1]["summary"]
    assert len(P["events"]) == 2, "the real event stays, the fixture event goes, one audit event is added"
    assert (P["rec_seq"], P["rev_seq"], P["ho_seq"]) == (34, 34, 34), "ids are never reused: counters are not rolled back"
    removed = log["recovery_verifications"]["removed"]
    assert removed["records"][0]["recovery_id"] == "REC6-PHY-0034" and removed["revisions"][0]["revision_id"] == "RVR-PHY-0034", "the removed records are kept in the repair log"
    assert d["modes"]["SIMULATION"]["records"][0]["evaluated_at"] == FAKE, "the SIMULATION partition is never touched"
    snap = copy.deepcopy(d)
    assert REPAIR.repair_fixture_store("recovery_verifications", d, {}, 1.79e9 + 20) == 0 and d == snap, "idempotent: no second audit event"


def test_the_repair_script_writes_a_backup_and_a_log_and_changes_nothing_on_a_dry_run(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    f, d = _contaminated(data)
    for name in ("recovery_verifications", "diagnostic_investigations", "action_recommendations", "prediction_history"):
        st = _fixture_store() if name == "recovery_verifications" else {"schema_version": "x", "saved_at": FAKE, "modes": {"PHYSICAL": {"forecasts": [{"id": "PRED-PHY-0001", "issued_at": FAKE}, {"id": "PRED-PHY-0000", "issued_at": 1.79e9}]},
                                                                                                       "SIMULATION": {}}}
        (data / f"{name}.json").write_text(json.dumps(st), encoding="utf-8")
    before = {p.name: p.read_bytes() for p in data.glob("*.json")}
    bk = tmp_path / "bk"
    argv = sys.argv
    try:
        sys.argv = ["x", "--data-dir", str(data), "--backup-dir", str(bk)]
        assert REPAIR.main() == 0
        assert {p.name: p.read_bytes() for p in data.glob("*.json")} == before and not bk.exists(), "a dry run writes nothing"
        sys.argv = ["x", "--data-dir", str(data), "--backup-dir", str(bk), "--apply"]
        assert REPAIR.main() == 0
    finally:
        sys.argv = argv
    assert (bk / "repair_log.json").exists() and json.loads((bk / "continuous_intelligence.json").read_text(encoding="utf-8")) == d, "the backup is the original, byte for value"
    assert json.loads((data / "continuous_intelligence.json").read_text(encoding="utf-8"))["modes"]["PHYSICAL"]["active_id"] is None
    preds = json.loads((data / "prediction_history.json").read_text(encoding="utf-8"))["modes"]["PHYSICAL"]["forecasts"]
    assert [x["id"] for x in preds] == ["PRED-PHY-0000"]
    after = {p.name: p.read_bytes() for p in data.glob("*.json")}
    sys.argv = ["x", "--data-dir", str(data), "--backup-dir", str(tmp_path / "bk2"), "--apply"]
    try:
        assert REPAIR.main() == 0
    finally:
        sys.argv = argv
    assert {p.name: p.read_bytes() for p in data.glob("*.json")} == after and not (tmp_path / "bk2").exists(), "a second run changes nothing and writes no log"


def test_quarantined_models_are_never_reported_as_candidates_or_as_the_last_activation(tmp_path):
    rig = Rig(tmp_path / "rig")
    f, _ = _contaminated(tmp_path)
    e = LH.ContinuousIntelligenceEngine(rig.diag, store_path=f)
    for mid in ("MDL-PHY-0001", "MDL-PHY-0002"):
        e.quarantine("PHYSICAL", mid, "operator", "bench rig output")
    assert e.summary("PHYSICAL")["readiness"] == "CANDIDATES_ONLY"                       # MDL-PHY-0003 is a legitimate candidate
    e.quarantine("PHYSICAL", "MDL-PHY-0003", "operator", "bench rig output")
    s = e.summary("PHYSICAL")
    assert s["readiness"] == "INSUFFICIENT_EVIDENCE" and s["active_model"] is None and s["latest_candidate"] is None and s["latest_activation"] is None
    assert s["quarantined_models"] == 3
    r = e.state("PHYSICAL")["readiness"]
    assert r["state"] == "INSUFFICIENT_EVIDENCE" and "no validated active model is available" in r["detail"]
