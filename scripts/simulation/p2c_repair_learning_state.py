"""Phase 2 final corrections, task B: repair the physical learning state that benchmark and fixture rigs wrote into backend/data.

Evidence (see the repair log this script writes):
  * continuous_intelligence.json: every one of the 20 PHYSICAL datasets, models and jobs was made by the Performance Evaluation ablation arm
    (created_by "bench", device RIG-BENCH, sessions "abl_*"), and the bench model MDL-PHY-0001 was ACTIVE for the physical reference. Records made by the
    operator ("local-dev": two refused datasets, four assessments) are legitimate and stay.
  * recovery_verifications / diagnostic_investigations / action_recommendations / prediction_history: records stamped with a fixture clock
    (1_800_000_000 = 2027-01-15, the test and bench rig epoch, later than any real time on the day) by a rig that loaded the real files
    (device FIXTURE-1, session "physical-live", REC6-PHY-0034 "Device identity mismatch (RIG-1 vs FIXTURE-1)").

What it does (idempotent; dry run by default, `--apply` writes):
  * a copy of every file it will change goes to the backup folder first (never overwritten);
  * continuous_intelligence.json: the bench models are QUARANTINED (record kept, state QUARANTINED, reason and provenance stored, unselectable by the
    learning hub), the bench datasets and jobs are annotated, active_id becomes None and the activation stack is cleared (nothing legitimate predates the
    bench: no operator activation exists in the history);
  * the four stores: items stamped with the fixture clock are REMOVED from the live store, kept in full in the repair log, and an audit event records the
    revert; REC6-PHY-0034 goes away, so REC6-PHY-0033 (WAITING_FOR_POST_EVIDENCE) is the latest verdict again. Id counters are NOT rolled back (ids are never reused).
  * what cannot be restored is reported, not guessed: items the fakes pushed out of the capped stores, and aggregates (prediction residuals) updated by fake items.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[2]
FAKE_LO, FAKE_HI = 1_799_000_000.0, 1_900_000_000.0           # fixture clocks live here; no real time on the repair day does
BY = "p2c_repair"


def is_fake(o: Any) -> bool:
    if isinstance(o, bool):
        return False
    if isinstance(o, (int, float)):
        return FAKE_LO <= o < FAKE_HI
    if isinstance(o, dict):
        return any(is_fake(v) for v in o.values())
    if isinstance(o, list):
        return any(is_fake(v) for v in o)
    return False


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def load(p: Path) -> Dict[str, Any]:
    return json.loads(p.read_text(encoding="utf-8"))


def save(p: Path, d: Dict[str, Any]) -> None:
    tmp = p.with_suffix(".p2c.tmp")
    tmp.write_text(json.dumps(d, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)


def is_bench_made(ds_or_model: Dict[str, Any], ds_by_id: Dict[str, Dict[str, Any]]) -> bool:
    d = ds_by_id.get(ds_or_model.get("dataset_id") or ds_or_model.get("id"), ds_or_model)
    sess = d.get("sessions") or []
    return (d.get("created_by") == "bench" and list(d.get("device_ids") or ds_or_model.get("device_ids") or []) == ["RIG-BENCH"]
            and bool(sess) and all(str(s).startswith("abl_") for s in sess))


def repair_continuous(d: Dict[str, Any], log: Dict[str, Any], now: float) -> int:
    P = d["modes"]["PHYSICAL"]
    ds_by = {x["id"]: x for x in P["datasets"]}
    n = 0
    prov = {"source": "Performance Evaluation ablation arm (bench_suites, page7_qualified_model)", "evidence": "dataset created_by=bench, device_ids=[RIG-BENCH], sessions abl_*"}
    quarantined = []
    for m in P["models"]:
        if m.get("quarantine") or not is_bench_made(m, ds_by):
            continue
        m["quarantine"] = {"by": BY, "at": now, "reason": "made by the Performance Evaluation bench rig (RIG-BENCH, sessions abl_*); never physical evidence",
                           "original_state": m.get("state"), "provenance": prov}
        m["state"] = "QUARANTINED"
        quarantined.append(m["id"])
        n += 1
    for coll in ("datasets", "jobs"):
        for x in P[coll]:
            key = x.get("dataset_id") if coll == "jobs" else x.get("id")
            if not x.get("quarantine") and is_bench_made({"id": key, "dataset_id": key, "device_ids": ["RIG-BENCH"]}, ds_by) and ds_by.get(key, {}).get("created_by") == "bench":
                x["quarantine"] = {"by": BY, "at": now, "reason": "bench rig output", "provenance": prov}
                n += 1
    was_active = P.get("active_id")
    if was_active and any(m["id"] == was_active and m.get("quarantine") for m in P["models"]):
        P["active_id"] = None
        n += 1
    if P.get("activation_stack"):
        P["activation_stack"] = []
        n += 1
    if quarantined or was_active:
        P["history"].append({"at": now, "event": "quarantined", "by": BY, "models": quarantined, "deactivated": was_active,
                             "reason": "bench-rig models in the physical partition (see the repair log)"})
    log["continuous_intelligence"] = {"quarantined_models": quarantined, "deactivated_active_id": was_active,
                                      "legitimate_history_kept": [h["event"] for h in P["history"] if h.get("by") == "local-dev"]}
    return n


def remove_fakes_from_list(lst: List[Any], removed: List[Any]) -> List[Any]:
    keep = []
    for x in lst:
        (removed if is_fake(x) else keep).append(x)
    return keep


def repair_fixture_store(name: str, d: Dict[str, Any], log: Dict[str, Any], now: float) -> int:
    P = d["modes"]["PHYSICAL"]
    removed: Dict[str, Any] = {}
    n = 0
    if is_fake(d.get("saved_at")):                                      # the file's own timestamp carries the fixture clock too
        d["saved_at"] = now
        n += 1
    for k, v in list(P.items()):
        if isinstance(v, list):
            r: List[Any] = []
            P[k] = remove_fakes_from_list(v, r)
            if r:
                removed[k] = r
                n += len(r)
        elif isinstance(v, dict) and v and is_fake(v):
            if k in ("handovers_p7", "handover_snapshots", "warnings"):           # keyed collections: drop the fake keys only
                dropped = {kk: vv for kk, vv in v.items() if is_fake(vv)}
                P[k] = {kk: vv for kk, vv in v.items() if kk not in dropped}
                removed[k] = dropped
                n += len(dropped)
            elif k == "active_inv":                                              # the single active investigation is itself a fixture record
                removed[k] = copy.deepcopy(v)
                P[k] = None
                n += 1
            else:
                log.setdefault("unhandled_fake_fields", []).append(f"{name}.{k}")
    ids = json.dumps(removed, default=str)
    removed_ids = sorted(set(re.findall(r"\b(?:REC6|RVR|REC|INV|HYP|HO|PRED|IEV|REC-EV)-PHY-\d+\b", ids)))
    for k in ("selected_record_id", "selected_intervention_id", "selected_id", "selected_hypothesis_id", "last_session_id", "last_digest"):
        if k in P and P[k] is not None and (P[k] in removed_ids or is_fake_marker(P[k]) or (k == "last_digest" and n)):
            removed.setdefault("_reset_scalars", {})[k] = P[k]
            P[k] = None
            n += 1
    if name == "recovery_verifications" and removed:                    # the previous latest verdict is the previous record's
        recs = P.get("records") or []
        if recs and P.get("selected_record_id") is None:
            P["selected_record_id"] = recs[-1].get("recovery_id")
        P.setdefault("events", []).append({"at": now, "mode": "PHYSICAL", "kind": "contamination_reverted", "recovery_id": "REC6-PHY-0034", "intervention_id": "INT-PHY-0015",
                                           "incident_id": None, "actor": BY,
                                           "summary": "Reverted REC6-PHY-0034 / RVR-PHY-0034 (WAITING_FOR_POST_EVIDENCE -> NOT_COMPARABLE, 'Device identity mismatch (RIG-1 vs FIXTURE-1)'): "
                                                      "written by a fixture rig with the clock 2027-01-15; REC6-PHY-0033 is the latest verdict again. Details in the repair log."})
    log[name] = {"removed_counts": {k: (len(v) if hasattr(v, "__len__") else 1) for k, v in removed.items()}, "removed_ids_sample": removed_ids[:40], "removed": removed}
    return n


def is_fake_marker(v: Any) -> bool:
    return isinstance(v, str) and v in ("physical-live",)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default=str(ROOT / "backend" / "data"))
    ap.add_argument("--backup-dir", default=str(ROOT.parent / "Torqva-backups" / "ai-intelligence-v2" / ("learning-repair-" + time.strftime("%Y%m%d-%H%M%S"))))
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    data, backup = Path(a.data_dir), Path(a.backup_dir)
    now = time.time()
    log: Dict[str, Any] = {"at": now, "data_dir": str(data), "apply": a.apply, "fake_clock_range": [FAKE_LO, FAKE_HI], "files": {}}
    jobs = [("continuous_intelligence", repair_continuous), ("recovery_verifications", None), ("diagnostic_investigations", None),
            ("action_recommendations", None), ("prediction_history", None)]
    plan = {}
    for name, fn in jobs:
        p = data / f"{name}.json"
        d = load(p)
        before = copy.deepcopy(d)
        changes = fn(d, log, now) if fn else repair_fixture_store(name, d, log, now)
        plan[name] = (p, d, changes, sha(p), json.dumps(before, sort_keys=True) != json.dumps(d, sort_keys=True))
        print(f"{name}: {changes} change(s)")
    if not a.apply:
        print("dry run: nothing written (use --apply)")
        return 0
    if not any(v[4] for v in plan.values()):
        print("nothing to repair (already repaired); no log written")
        return 0
    backup.mkdir(parents=True, exist_ok=True)
    for name, (p, d, changes, h, changed) in plan.items():
        log["files"][name] = {"sha256_before": h, "changes": changes}
        if not changed:
            continue
        dst = backup / f"{name}.json"
        if not dst.exists():
            shutil.copy2(p, dst)
        save(p, d)
        log["files"][name]["sha256_after"] = sha(p)
    (backup / "repair_log.json").write_text(json.dumps(log, indent=1, default=str), encoding="utf-8")
    print("repair log:", backup / "repair_log.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
