"""Compact summary of the Phase 2 final core run (FINAL_core_v1.json) for the report and the workspace. Reads the results file only; opens no dataset.

Usage: python scripts/simulation/p2_summarise_final.py <FINAL_core_v1.json> <out.json>
"""
import hashlib
import json
import sys
from pathlib import Path


def g(d, *ks):
    for k in ks:
        if not isinstance(d, dict) or k not in d:
            return None
        d = d[k]
    return d


def main(src: str, out: str) -> None:
    raw = Path(src).read_bytes()
    d = json.loads(raw)
    rows = []
    for role, arms in d["results"].items():
        for arm, r in arms.items():
            b = r.get("bootstrap", {})
            ev = r.get("event_level", {})
            c = r.get("classification", {}) or {}
            ce = g(r, "extended", "classification_extended") or {}
            n_assess = None
            evs = g(r, "extended", "events")
            if isinstance(evs, dict):
                n_assess = evs.get("not_assessable")
            rows.append({
                "role": role, "arm": arm,
                "fpr_all_healthy": g(b, "fpr_all_healthy"), "event_recall_all_events": g(b, "event_recall_all_events"),
                "window_recall_scored": g(b, "window_recall_scored"),
                "events": ev.get("events"), "detected": ev.get("detected"), "not_assessable": n_assess,
                "alarm_episode_precision": ev.get("alarm_episode_precision"), "false_alarm_episodes_per_healthy_hour": ev.get("false_alarm_episodes_per_healthy_hour"),
                "latency_median_s": g(r, "detection_latency_s", "median"), "latency_p90_s": g(r, "detection_latency_s", "p90"),
                "healthy_transient_fpr": g(r, "fpr_definitions", "fpr_healthy_transient", "value"),
                "per_fault_kind": {k: {"events": v.get("events"), "detected": v.get("detected")} for k, v in (g(r, "extended", "per_fault_kind") or {}).items()
                                   if isinstance(v, dict)},
                "diagnosis": {"confident": c.get("confident_decisions"), "abstained": c.get("abstained"), "not_decided": c.get("not_decided"),
                              "missed_detection": c.get("missed_detection"), "accuracy_when_confident": c.get("accuracy_when_confident"),
                              "accuracy_all_events": c.get("accuracy_all_events"), "macro_f1": ce.get("macro_f1"), "balanced_accuracy": ce.get("balanced_accuracy"),
                              "ece": ce.get("ece"), "confusion": c.get("confusion")} if c else None,
                "forecast_paired_all": {s: v.get("all") for s, v in (g(r, "forecast_paired", "signals") or {}).items()} or None,
                "forecast_by_horizon": g(r, "forecast_by_horizon", "signals"),
                "uses_sim_only_features": g(r, "feature_usage", "uses_sim_only_features"),
            })
    summary = {"schema": "torqva.p2.final.summary/1", "label": "SIMULATION PERFORMANCE - not physical validation", "source": Path(src).name,
               "source_sha256": hashlib.sha256(raw).hexdigest(), "suite": d.get("suite"), "access_log_lines": d.get("access_log_lines"),
               "baseline_arms": d.get("baseline_arms"), "selections": d.get("selections"), "rows": rows}
    Path(out).write_text(json.dumps(summary, indent=1, default=str), encoding="utf-8")
    print(f"wrote {out}: {len(rows)} rows")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
