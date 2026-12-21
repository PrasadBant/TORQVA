"""Build docs/reports/ai-intelligence-v2/evidence/applied_results.json (schema torqva.p2.applied.results/1), the file GET /evaluation/applied serves to the
Performance Evaluation workspace, from the Phase 2 FINAL runs: the core results file, the applied results file and the host latency measurement.
Reads result files only; opens no dataset and no guarded role.

Usage: python scripts/simulation/p2_build_workspace_evidence.py <FINAL_core_v1.json> <FINAL_applied_v1.json> <inference_latency.json> <out.json>
"""
import hashlib
import json
import sys
from pathlib import Path

import numpy as np

EXIST = "existing:engine_fitted|thermal=fit"
CAND_A = "p2:anomaly:regime-transient-aware-novhf"
CAND_D = "p2:diagnosis:full-cov-unknown-novhf"
CAND_P = "p2:prediction:persistence-conformal"
LIVE_OLD, LIVE_NEW = "product:live_shipped", "product:live_fixed"


def m(key, label, x, lower=False, k=None, n=None):
    """A metric cell from a {value, ci95} or Wilson dict."""
    if x is None:
        return {"key": key, "label": label, "value": None, "reason": "not computed", "lower_is_better": lower}
    out = {"key": key, "label": label, "value": x.get("value"), "lower_is_better": lower}
    ci = x.get("ci95") or x.get("wilson95")
    if ci:
        out["ci95"] = ci
    if k is not None:
        out["k"], out["n"] = k, n
    elif "k" in x and "n" in x:
        out["k"], out["n"] = x["k"], x["n"]
    return out


def paired_recall(core, role, a, b, seed=20250103, n_boot=2000):
    ra, rb = core["results"][role][a]["extended"]["event_rows"], core["results"][role][b]["extended"]["event_rows"]
    by = {}
    for x, y in zip(ra, rb):
        assert x["eid"] == y["eid"] and x["kinds"] == y["kinds"], "event rows of the two arms are not aligned"
        by.setdefault(x["eid"], []).append((int(bool(x["detected"])), int(bool(y["detected"]))))
    arr = [np.array(v) for _, v in sorted(by.items())]
    tot = np.vstack(arr)
    rng = np.random.RandomState(seed)
    bs = [np.vstack([arr[i] for i in rng.randint(0, len(arr), len(arr))]) for _ in range(n_boot)]
    d = [s[:, 1].mean() - s[:, 0].mean() for s in bs]
    return {"value": float(tot[:, 1].mean() - tot[:, 0].mean()), "ci95": [float(np.percentile(d, 2.5)), float(np.percentile(d, 97.5))],
            "n": int(len(tot)), "candidate_only": int(((tot[:, 0] == 0) & (tot[:, 1] == 1)).sum()), "existing_only": int(((tot[:, 0] == 1) & (tot[:, 1] == 0)).sum())}


def detection_arm(r, name, role, version, fitted_on):
    b, ev = r["bootstrap"], r["event_level"]
    na = sum(1 for e in r["extended"]["event_rows"] if not e.get("assessable"))
    return {"name": name, "role": role, "version": version, "fitted_on": fitted_on, "metrics": [
        m("fpr_all_healthy", "Healthy-window false-positive rate (all healthy windows)", b["fpr_all_healthy"], lower=True),
        m("event_recall", "Event detection rate (all events)", b["event_recall_all_events"], k=ev["detected"], n=ev["events"]),
        m("window_recall", "Window recall (scored fault windows)", b["window_recall_scored"]),
        {"key": "not_assessable", "label": "Events with no scored window (not assessable)", "value": na, "n": ev["events"], "lower_is_better": True},
        {"key": "alarm_precision", "label": "Alarm-episode precision", "value": ev.get("alarm_episode_precision"), "lower_is_better": False},
        {"key": "false_alarms_per_hour", "label": "False-alarm episodes per healthy hour", "value": ev.get("false_alarm_episodes_per_healthy_hour"), "lower_is_better": True},
        m("healthy_transient_fpr", "Healthy-transient false-positive rate", r["fpr_definitions"].get("fpr_healthy_transient"), lower=True)]}


def main(core_p, app_p, lat_p, out_p):
    core_raw, app_raw = Path(core_p).read_bytes(), Path(app_p).read_bytes()
    core, app, lat = json.loads(core_raw), json.loads(app_raw), json.loads(Path(lat_p).read_text(encoding="utf-8"))
    T = core["results"]["test"]
    blocks = []

    # 1. detection on the frozen test set
    arms = [detection_arm(T[EXIST], "existing detector (suite-fitted)", "baseline", "existing", "suite train"),
            detection_arm(T[LIVE_OLD], "live service detector as shipped (ce3be2e)", "baseline", "fit_engine_models small", "bare engine 13.4 V"),
            detection_arm(T[LIVE_NEW], "live service detector after the Phase 2 fix (ACTIVE runtime in Simulation)", "baseline", "fit_live_bench_models", "healthy scenario runs, 12.0 V, nominal motor"),
            detection_arm(T[CAND_A], "transient-aware regime detector (experimental, not promoted)", "candidate", CAND_A, "suite train; threshold on cal")]
    pr = paired_recall(core, "test", EXIST, CAND_A)
    arms[-1]["metrics"].append({"key": "paired_recall_gain", "label": "Paired event-recall gain over the existing detector", "value": pr["value"], "ci95": pr["ci95"],
                                "n": pr["n"], "lower_is_better": False})
    kinds = sorted(T[EXIST]["extended"]["per_fault_kind"])
    per_fault = []
    for kd in kinds:
        row = {"fault": kd}
        for lab, arm in (("existing", EXIST), ("selected", CAND_A)):
            v = T[arm]["extended"]["per_fault_kind"].get(kd, {})
            if isinstance(v, dict) and v.get("events"):
                row[f"{lab}: detected"] = {"k": v.get("detected"), "n": v.get("events"), "value": v.get("detected") / v.get("events")}
        per_fault.append(row)
    lt = T[CAND_A]["detection_latency_s"]
    blocks.append({"id": "detection", "title": "Anomaly detection on the frozen held-out test set", "question": "Are genuine faults detected, and how often does a healthy motor raise an alarm?",
                   "arms": arms, "per_fault": per_fault, "latency": {"median": lt.get("median"), "p90": lt.get("p90"), "n": lt.get("n"), "unit": "s"},
                   "limitations": [
                       f"paired over the same {pr['n']} events: the selected detector found {pr['candidate_only']} events the existing one missed and missed {pr['existing_only']} it found",
                       "cooling degradation is detected in very few events by every detector (thermal faults are slow and the thermal tracker fit is rejected)",
                       "the live-service rows score the product's own detector on the suite: the fixed live detector is fitted on the nominal motor at zero load and does not generalise to the suite's motor, load and noise variation",
                       "simulation only (bench_12v engine); no physical-rig result exists"]})

    # 2. detection out of distribution
    ood_arms = []
    for name, arm in (("existing detector (suite-fitted)", EXIST), ("transient-aware regime detector (experimental, not promoted)", CAND_A)):
        ms = []
        for role in ("ood_motor", "ood_operating", "ood_faults", "ood"):
            r = core["results"][role][arm]
            ms.append(m(f"fpr_{role}", f"{role}: healthy-window FPR", r["bootstrap"]["fpr_all_healthy"], lower=True))
            ms.append(m(f"recall_{role}", f"{role}: event detection rate", r["bootstrap"]["event_recall_all_events"], k=r["event_level"]["detected"], n=r["event_level"]["events"]))
        ood_arms.append({"name": name, "role": "baseline" if arm == EXIST else "candidate", "version": arm, "fitted_on": "suite train", "metrics": ms})
    blocks.append({"id": "detection_ood", "title": "Anomaly detection out of distribution (unseen motors, operating ranges, fault mixes)",
                   "question": "Does detection hold when the motor, the operating range or the fault mix was never seen in training?", "arms": ood_arms,
                   "limitations": ["every detector's false-positive rate rises to 0.25-0.61 on unseen motor parameters and operating ranges: neither is usable there without refitting",
                                   "the out-of-distribution sets are a deliberate stress test, not the expected operating envelope"]})

    # 3. diagnosis
    def diag_arm(arm, name, role, fitted_on):
        r = T[arm]
        c, ce = r["classification"], r["extended"]["classification_extended"]
        ab = ce["abstention"]
        return {"name": name, "role": role, "version": arm, "fitted_on": fitted_on, "metrics": [
            {"key": "confident", "label": "Confident decisions", "value": c["confident_decisions"], "n": c["events_scored"]},
            {"key": "acc_conf", "label": "Accuracy when confident", "value": c["accuracy_when_confident"], "n": c["confident_decisions"]},
            {"key": "coverage", "label": "Coverage (confident decisions, of all scored events)", "value": ab["coverage"], "ci95": ab.get("coverage_ci95"), "n": c["events_scored"]},
            {"key": "abstained", "label": "Abstained (unknown or insufficient evidence)", "value": c["abstained"], "n": c["events_scored"]},
            {"key": "missed", "label": "Not reached (event not detected)", "value": c["missed_detection"], "n": c["events_scored"], "lower_is_better": True},
            {"key": "macro_f1", "label": "Macro F1", "value": ce.get("macro_f1")},
            {"key": "balanced_accuracy", "label": "Balanced accuracy", "value": ce.get("balanced_accuracy")},
            {"key": "ece", "label": "Expected calibration error", "value": ce["calibration"].get("ece"), "n": ce["calibration"].get("n"), "lower_is_better": True}]}
    cd = T[CAND_D]["classification"]["confusion"]
    blocks.append({"id": "diagnosis", "title": "Fault diagnosis on the frozen held-out test set", "question": "When a fault is detected, is it named correctly, and does the model say when it does not know?",
                   "arms": [diag_arm(EXIST, "existing hypothesis model", "baseline", "suite train; temperature on val"),
                            diag_arm(CAND_D, "full-covariance model with an unknown outcome (experimental, not promoted)", "candidate", "suite train; temperature and unknown-outcome floor on cal")],
                   "confusion": {"row_labels": cd["truth"], "col_labels": cd["columns"], "matrix": cd["matrix"]},
                   "calibration": {**T[CAND_D]["extended"]["classification_extended"]["calibration"], "what": "top-label confidence of the selected model against observed accuracy"},
                   "limitations": ["scope: events with exactly one mapped hypothesis; most diagnostic errors are upstream (the event was never detected)",
                                   "probabilities concentrate above 0.9, so the calibration error is dominated by one bin"]})

    # 4. prediction intervals
    fh = T[CAND_P]["forecast_by_horizon"]["signals"]
    rows = []
    for sig, hs in fh.items():
        row = {"fault": sig}
        for h, x in hs.items():
            row[f"{h} s coverage"] = x["coverage"]
            row[f"{h} s MAE"] = x["mae"]
        rows.append(row)
    blocks.append({"id": "prediction", "title": "Forecast intervals (persistence + conformal, 90 % target) on the frozen test set",
                   "question": "Do the prediction intervals contain the future value as often as they claim?", "arms": [], "per_fault": rows,
                   "limitations": ["the point forecast is persistence: the existing forecaster equalled persistence for rpm, vibration and current on validation and was marginally worse for housing temperature",
                                   "rows are signals, not faults; housing coverage falls to about 0.54 on unseen motor parameters (ood_motor, ood)",
                                   "no remaining-useful-life claim is made"]})

    # 5. recovery
    V = app["recovery"]["variants"]["shipped"]
    def rec_arm(eng, name, role):
        e = V[eng]
        return {"name": name, "role": role, "version": "shipped", "fitted_on": "live service", "metrics": [
            m("final_accuracy", "Final verdict equals the truth", e["final_accuracy"]), m("false_recovery", "False recovery declared", e["false_recovery"], lower=True),
            m("missed_recovery", "Missed recovery (truly recovered)", e["missed_recovery"], lower=True),
            m("wrong_confident_on_trap", "Confident verdict where abstaining is correct", e["wrong_confident_on_trap"], lower=True),
            {"key": "flips", "label": "Verdict flips per episode", "value": e["mean_verdict_flips_per_episode"], "lower_is_better": True}]}
    v2 = app["recovery"]["variants"]["v2"]["page6"]
    blocks.append({"id": "recovery", "title": "Recovery verification on frozen test episodes", "question": "After an intervention, is the verdict right, and is recovery never declared falsely?",
                   "arms": [rec_arm("c5", "incident-pipeline verdict (C5)", "baseline"), rec_arm("page6", "Recovery page verdict (Page 6, shipped criteria)", "baseline"),
                            {"name": "Recovery page, criteria v2 (not recommended)", "role": "candidate", "version": "criteria v2", "fitted_on": "live service", "metrics": [
                                m("final_accuracy", "Final verdict equals the truth", v2["final_accuracy"]), m("false_recovery", "False recovery declared", v2["false_recovery"], lower=True),
                                m("missed_recovery", "Missed recovery (truly recovered)", v2["missed_recovery"], lower=True),
                                m("wrong_confident_on_trap", "Confident verdict where abstaining is correct", v2["wrong_confident_on_trap"], lower=True),
                                {"key": "flips", "label": "Verdict flips per episode", "value": v2["mean_verdict_flips_per_episode"], "lower_is_better": True}]}],
                   "per_fault": [{"fault": c, "C5 correct": {"k": V["c5"]["per_class"][c]["final_correct"], "n": V["c5"]["per_class"][c]["n"], "value": V["c5"]["per_class"][c]["final_correct"] / V["c5"]["per_class"][c]["n"]},
                                  "Page 6 correct": {"k": V["page6"]["per_class"][c]["final_correct"], "n": V["page6"]["per_class"][c]["n"], "value": V["page6"]["per_class"][c]["final_correct"] / V["page6"]["per_class"][c]["n"]}}
                                 for c in V["c5"]["per_class"]],
                   "limitations": ["rows are scenario classes (full, none, partial, worse, recurrence, three traps), 8 episodes each",
                                   "criteria v2 gains the unchanged-fault class but loses the partial class and flips more; the shipped criteria stay the default",
                                   "neither engine recognises a worsening or a recurrence on the test episodes"]})

    # 6. investigation
    s = app["investigation"]["baseline"]["score"]
    blocks.append({"id": "investigation", "title": "Investigation (information-gain test selection) on frozen test episodes",
                   "question": "Does running a diagnostic test improve the diagnosis?", "arms": [{"name": "shipped investigation engine", "role": "baseline", "version": "shipped", "fitted_on": "compat_24v", "metrics": [
                       m("top1_before", "Top-1 correct before any test", s["top1_before"]), m("top1_after", "Top-1 correct after investigation", s["top1_after"]),
                       m("false_confident_after", "Confident and wrong after investigation", s["false_confident_after"], lower=True),
                       {"key": "tests_run", "label": "Tests run", "value": s["tests_run_total"], "n": s["n"]}]}],
                   "per_fault": [{"fault": k, "top-1 after": {"k": v["top1_after"], "n": v["n"], "value": v["top1_after"] / v["n"]}} for k, v in s["per_fault"].items()],
                   "limitations": ["ceiling effect: every detected episode was already identified before any test, so the value of a test is not measurable here",
                                   "only 90 of 190 fault episodes were detected and so reached investigation; cooling and sensor faults never did"]})

    a = lat["arms"][CAND_A]
    out = {"schema": "torqva.p2.applied.results/1", "label": "SIMULATION PERFORMANCE - not physical validation",
           "provenance": {"suite": "torqva-ai-bench-v1 (frozen test and out-of-distribution roles, opened once in the final run)", "engine": "bench_12v (physics-2.1.0)",
                          "role": "test (final, single access)",
                          "manifests": [{"name": "core results " + Path(core_p).name, "n_episodes": T[EXIST]["n_experiments"], "sha256": hashlib.sha256(core_raw).hexdigest()},
                                        {"name": "applied results " + Path(app_p).name, "n_episodes": app["recovery"]["n_episodes"], "sha256": hashlib.sha256(app_raw).hexdigest()}]},
           "models": [{"name": "anomaly detector (experimental, not promoted)", "version": CAND_A, "fitted_on": "suite train, threshold on cal"},
                      {"name": "fault diagnosis (experimental, not promoted)", "version": CAND_D, "fitted_on": "suite train, temperature and unknown-outcome floor on cal"},
                      {"name": "forecast intervals (experimental, not promoted)", "version": CAND_P, "fitted_on": "conformal on cal"},
                      {"name": "live service detector (ACTIVE runtime in Simulation)", "version": "fit_live_bench_models", "fitted_on": "healthy scenario runs at the run's supply"},
                      {"name": "hypothesis model in the live service", "version": "1", "fitted_on": "compat_24v (transferred)"}],
           "inference_latency": {"median_ms": a["detect_ms_per_window_median"], "p90_ms": a["detect_ms_per_window_p90_over_experiments"], "n": a["n_experiment_timings"],
                                 "where": "experimental detector, per window, HOST laptop (not ESP32-S3)"},
           "benchmarks": blocks}
    Path(out_p).write_text(json.dumps(out, indent=1, default=float), encoding="utf-8")
    print("wrote", out_p, len(blocks), "blocks")


if __name__ == "__main__":
    main(*sys.argv[1:5])
