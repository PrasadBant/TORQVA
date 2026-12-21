"""Build the results file the Performance Evaluation workspace reads (schema torqva.p2.applied.results/1) from the applied dev/final result JSONs.
Every number is copied from a result file; nothing is computed here except display grouping. SIMULATION PERFORMANCE, not physical validation.

    python p2_applied_build_results.py --investigation results/investigation_dev.json [--investigation-alt NAME=results/x.json ...] --recovery results/recovery_dev.json --out applied_results.json
"""
import argparse
import json
from pathlib import Path

import p2_applied_common as C


def metric(key, label, p, lower=None):
    if not p or p.get("value") is None:
        return {"key": key, "label": label, "value": None, "reason": "not computed", **({"lower_is_better": lower} if lower is not None else {})}
    out = {"key": key, "label": label, "k": p["k"], "n": p["n"], "value": p["value"], "ci95": list(p["ci95"]) if p.get("ci95") else None}
    if lower is not None:
        out["lower_is_better"] = lower
    return out


def calibration(path, pol, role, truth_by_id):
    """Top-label calibration of the C3 posterior before any test ('before') and after the policy ('after'), from the per-episode result file; ECE is the harness's."""
    from torqva.analysis.sim_evaluation import ece
    d = json.loads(Path(path).read_text(encoding="utf-8"))
    out = {}
    for tag in ("before", "after"):
        tp, ok = [], []
        for e in d["per_episode"]:
            if not e["flagged"] or e["id"] not in truth_by_id:
                continue
            pr = e["post0"]["probs"] if tag == "before" else e["policies"][pol]["final_probs"]
            top = max(pr, key=pr.get)
            tp.append(pr[top]); ok.append(top == truth_by_id[e["id"]])
        out[tag] = ece(tp, ok)
    return out


def investigation_block(arms_src, truth_by_id=None):
    """arms_src: [(arm name, role, version, fitted_on, result json, policy)]"""
    arms, per_fault, cal = [], {}, None
    for name, role, version, fitted_on, path, pol in arms_src:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
        s = d["score"][pol]
        if truth_by_id is not None:
            c = calibration(path, pol, role, truth_by_id)
            if role == "baseline":
                cal = {"ece": c["after"]["ece"], "n": c["after"]["n"], "bins": c["after"]["bins"], "what": f"top-label confidence of the {name} posterior after investigation against its accuracy (the candidate's table is in the file under calibration_by_arm)"}
            cal = cal or {}
            cal.setdefault("by_arm", {})[name] = {"before_any_test": c["before"], "after_investigation": c["after"]}
        arms.append({"name": name, "role": role, "version": version, "fitted_on": fitted_on, "metrics": [
            metric("top1_after", "Top-1 correct after investigation", s["top1_after"], False),
            metric("top1_before", "Top-1 correct before any test", s["top1_before"], False),
            metric("false_confident_after", "Confident and wrong after investigation", s["false_confident_after"], True),
            metric("unnecessary", "Unnecessary investigations", s.get("unnecessary_investigations"), True),
            {"key": "tests_run", "label": "Tests run (total)", "value": s["tests_run_total"], "n": len(d["per_episode"]) if "per_episode" in d else None},
            {"key": "logscore_after", "label": "Mean log-score of the truth after (lower is better)", "value": s["mean_logscore_true_after"], "lower_is_better": True},
        ]})
        for f, v in s.get("per_fault", {}).items():
            per_fault.setdefault(f, {"fault": f})[f"{name}: top1 after"] = {"k": v["top1_after"], "n": v["n"], "value": v["top1_after"] / v["n"] if v["n"] else None}
    return {"id": "investigation", "title": "Investigation: which test next, and does it reduce uncertainty", "question": "Does choosing tests by expected information gain improve the diagnosis over a fixed order or no test?",
            "arms": arms, "per_fault": list(per_fault.values()),
            "calibration": cal,
            "limitations": ["bench_12v simulator episodes; the truth is the injected fault", "the posterior is scored on the episodes the detector flagged (n is stated per row)", "each test runs on a copy of the plant taken at flag time (an assumption of the rig)",
                            "the shipped outcome model was learned on compat_24v and is applied in z-space"]}


def recovery_block(path, v2_path=None):
    d = json.loads(Path(path).read_text(encoding="utf-8")); s = d["score"]
    s2 = json.loads(Path(v2_path).read_text(encoding="utf-8"))["score"] if v2_path else None
    arms = []
    for name, key, ver in (("Page 6 recovery verification", "page6", "intelligence/recovery.py"), ("C5 recovery assessment", "c5", "analysis/recovery.py")):
        x = s[key]
        arms.append({"name": name, "role": "baseline", "version": ver, "metrics": [
            metric("final_accuracy", "Final verdict class equals the truth", x["final_accuracy"], False),
            metric("false_recovery", "False recovery (SUCCESS when not recovered)", x["false_recovery"], True),
            metric("missed_recovery", "Missed recovery (not SUCCESS when recovered)", x["missed_recovery"], True),
            metric("wrong_confident_on_trap", "Decisive verdict where the correct answer is to abstain", x["wrong_confident_on_trap"], True),
            metric("recurrence", "Recurrence called WORSE in the last checks", x["recurrence_called_worse_in_last_checks"], False),
            {"key": "flips", "label": "Verdict flips per episode (lower is better)", "value": x["mean_verdict_flips_per_episode"], "lower_is_better": True},
        ]})
    if s2:
        x = s2["page6"]
        arms.insert(1, {"name": "Page 6 recovery verification, criteria v2", "role": "candidate", "version": "criteria_variant=v2", "metrics": [
            metric("final_accuracy", "Final verdict class equals the truth", x["final_accuracy"], False),
            metric("false_recovery", "False recovery (SUCCESS when not recovered)", x["false_recovery"], True),
            metric("missed_recovery", "Missed recovery (not SUCCESS when recovered)", x["missed_recovery"], True),
            metric("wrong_confident_on_trap", "Decisive verdict where the correct answer is to abstain", x["wrong_confident_on_trap"], True),
            metric("recurrence", "Recurrence called WORSE in the last checks", x["recurrence_called_worse_in_last_checks"], False),
            {"key": "flips", "label": "Verdict flips per episode (lower is better)", "value": x["mean_verdict_flips_per_episode"], "lower_is_better": True}]})
    classes = list(s["page6"]["per_class"].keys())
    per = [{"fault": c, **{f"{k}: correct": {"k": s[k]["per_class"][c]["final_correct"], "n": s[k]["per_class"][c]["n"], "value": s[k]["per_class"][c]["final_correct"] / s[k]["per_class"][c]["n"]} for k in ("page6", "c5")}} for c in classes]
    return {"id": "recovery", "title": "Recovery verification", "question": "After an intervention, does each engine say recovered, failed, worse or cannot tell correctly?", "arms": arms, "per_fault": per,
            "latency": {"median": s["page6"]["time_to_correct_stable_verdict_s"]["median"], "p90": s["page6"]["time_to_correct_stable_verdict_s"]["p90"], "n": s["page6"]["time_to_correct_stable_verdict_s"]["n"], "unit": "s (Page 6, time to the first correct verdict that then holds 3 checks)"},
            "limitations": ["the rows of the per-class table are scenario classes (full, none, partial, worse, recurrence, three not-assessable traps), not fault kinds",
                            "both arms are the shipped engines unchanged; no candidate was built in this phase"]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--investigation", action="append", default=[], help="name|role|version|fitted_on|path|policy")
    ap.add_argument("--recovery"); ap.add_argument("--recovery-v2"); ap.add_argument("--out", required=True)
    ap.add_argument("--role", default="dev")
    a = ap.parse_args()
    blocks = []
    if a.investigation:
        man = json.loads((C.ROOT / "investigation" / a.role / "manifest.json").read_text(encoding="utf-8"))
        truth = {e["id"]: e["fault"] for e in man["episodes"] if e["fault"]}
        blocks.append(investigation_block([tuple(x.split("|")) for x in a.investigation], truth))
    if a.recovery:
        blocks.append(recovery_block(a.recovery, a.recovery_v2))
    mans = []
    for sub in ("investigation", "recovery2"):
        p = C.ROOT / sub / a.role / "manifest.json"
        if p.exists():
            mans.append({"name": f"{sub}/{a.role}", "n_episodes": json.loads(p.read_text(encoding="utf-8"))["n_episodes"] if "n_episodes" in json.loads(p.read_text(encoding="utf-8")) else None,
                         "sha256": (p.parent / "manifest.sha256").read_text().split()[0]})
    out = {"schema": "torqva.p2.applied.results/1", "label": "SIMULATION PERFORMANCE - not physical validation", "provenance": {"suite": "torqva-ai-bench-v1 (applied episode sets are separate)", "engine": "bench_12v", "role": a.role, "manifests": mans},
           "models": [{"name": "hypothesis model (C3)", "version": 1, "fitted_on": "compat_24v (transferred)"}, {"name": "diagnostics model (C4)", "version": "shipped", "fitted_on": "compat_24v"}],
           "inference_latency": None, "benchmarks": blocks}
    Path(a.out).write_text(json.dumps(out, indent=1, default=float), encoding="utf-8")
    print("wrote", a.out)


if __name__ == "__main__":
    main()
