"""Write the applied pre-registration files (selection/applied/<responsibility>.json + SHA256SUMS) from the dev result files. Numbers are copied, not computed.
Refuses to overwrite: a selection is written once, before the frozen-test episodes are opened."""
import hashlib
import json
from pathlib import Path

import p2_applied_common as C

REPO = Path(__file__).resolve().parents[2]
OUT = REPO / "docs" / "reports" / "ai-intelligence-v2" / "selection" / "applied"
R = C.ROOT / "results"


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def keep(s, keys):
    return {k: s[k] for k in keys}


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    base = json.loads((R / "investigation_dev.json").read_text(encoding="utf-8"))["score"]
    bench = json.loads((R / "investigation_dev_bench.json").read_text(encoding="utf-8"))["score"]
    old = json.loads((R / "investigation_dev_brokendet.json").read_text(encoding="utf-8"))["score"]
    ks = ["n", "top1_before", "top1_after", "false_confident_before", "false_confident_after", "mean_logscore_true_before", "mean_logscore_true_after", "tests_run_total", "unnecessary_investigations"]
    inv = {"schema": "torqva.p2.selection/1", "responsibility": "investigation", "candidate_id": "inv_shipped_unchanged",
           "label": "SIMULATION PERFORMANCE - not physical validation",
           "selected_on": "dev (investigation/dev manifest, seeds 51000+) on the FIXED live bench detector (ROOT_CAUSE.md section 7); no frozen-test episode was opened",
           "factory": "p2_applied_final_run:main", "factory_kwargs": {},
           "construct": {"dm": "shipped", "policy": "info_gain", "how": "the shipped C4 gate and outcome model, unchanged"},
           "baseline": {"dm": "shipped", "policy": "info_gain", "how": "the shipped C4 gate (gain >= 0.15 nats, confidence rule) with outcome signatures learned on compat_24v"},
           "artifacts": [{"path": str(C.ROOT / "work" / "models_bench12v_v2.pkl"), "sha256": sha(C.ROOT / "work" / "models_bench12v_v2.pkl")}],
           "dev_results": {"shipped_info_gain": keep(base["info_gain"], ks), "shipped_fixed_order": keep(base["fixed"], ks), "shipped_gain2": keep(base["gain_nomin"], ks),
                           "bench_dm_info_gain_gate": keep(bench["info_gain"], ks), "bench_dm_fixed_order": keep(bench["fixed"], ks), "bench_dm_gain2": keep(bench["gain_nomin"], ks),
                           "superseded_broken_detector_shipped_info_gain": keep(old["info_gain"], ks)},
           "alternatives_considered": ["bench_12v-fitted outcome model with two forced tests: 90/90 before and after, 180 tests, 69/90 unnecessary: no gain over the shipped policy once the detector is fixed",
                                       "fixed order or random order with the shipped model: top-1 falls (82/90 and 88/90)", "ood_sticky: no measurable effect (dev, broken detector)"],
           "reasons": "On the fixed detector the posterior is already 90/90 correct on every flagged fault episode, so there is nothing for tests to improve; the earlier 128/145 and the gain of the bench-fitted candidate came from the broken detector's flagged windows. No variant is selected.",
           "limits": ["SIMULATION only", "the weakness left is detection: 90 of 180 fault episodes are never flagged (cooling_failure 0/30, sensor_fault 0/30, overload 15/30, supply_voltage 15/30)", "tests run on a plant copy: no physical test is commanded"]}
    rb = json.loads((R / "recovery2_dev.json").read_text(encoding="utf-8"))["score"]
    rv = json.loads((R / "recovery2_dev_p6v2.json").read_text(encoding="utf-8"))["score"]
    ob = json.loads((R / "recovery2_dev_brokendet.json").read_text(encoding="utf-8"))["score"]
    rk = ["final_accuracy", "false_recovery", "missed_recovery", "wrong_confident_on_trap", "mean_verdict_flips_per_episode"]
    rec = {"schema": "torqva.p2.selection/1", "responsibility": "recovery", "candidate_id": "rec_c5_unchanged_p6_criteria_v2",
           "label": "SIMULATION PERFORMANCE - not physical validation",
           "selected_on": "dev (recovery2/dev manifest, seeds 58000+) on the FIXED live bench detector; no frozen-test episode was opened",
           "factory": "p2_applied_final_run:main", "factory_kwargs": {},
           "construct": {"c5": "analysis/recovery.py assess, unchanged", "page6_criteria_variant": "v2",
                         "how": "RecoveryVerificationEngine.criteria_variant = 'v2' (SIMULATION rig only; default 'shipped'): a pass that only means 'nothing was abnormal' (current remained normal; speed at nominal and unchanged) is not counted as an improvement toward PARTIAL_RECOVERY"},
           "baseline": {"c5": "unchanged", "page6_criteria_variant": "shipped"},
           "artifacts": [], "dev_results": {"c5": {k: rb["c5"][k] for k in rk}, "page6_shipped": {k: rb["page6"][k] for k in rk}, "page6_v2": {k: rv["page6"][k] for k in rk},
                                            "page6_v2_per_class": {c: v["finals"] for c, v in rv["page6"]["per_class"].items()},
                                            "superseded_broken_detector_c5": {k: ob["c5"][k] for k in rk}},
           "alternatives_considered": ["Page 6 shipped criteria: 6/8 unchanged faults reported as PARTIAL_RECOVERY"],
           "reasons": "v2 turns the wrong PARTIAL_RECOVERY on 6/8 unchanged faults into FAILED and keeps 0 false recoveries; it does not make Page 6 declare recovery on full recoveries (still PARTIAL or abstain), and verdict flips rose (0.44 to 0.67). C5 is unchanged: after the detector fix it declares RECOVERED on 6/8 full recoveries.",
           "limits": ["SIMULATION only", "intervention at 520 s, checks every 10 s", "Page 6 still never declares recovery on the 8 full-recovery episodes"]}
    for name, obj in (("investigation", inv), ("recovery", rec)):
        p = OUT / f"{name}.json"
        if p.exists():
            raise SystemExit(f"{p} exists: a selection is written once")
        p.write_text(json.dumps(obj, indent=1, default=float), encoding="utf-8")
    (OUT / "SHA256SUMS").write_bytes(("".join(f"{sha(OUT / n)}  {n}\n" for n in ("investigation.json", "recovery.json"))).encode())
    print("written", OUT)


if __name__ == "__main__":
    main()
