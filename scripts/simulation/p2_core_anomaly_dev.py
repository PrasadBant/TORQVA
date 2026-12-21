"""Development driver (val only) for the Phase 2 anomaly candidates: runs each candidate through the harness and prints / stores a compact summary.
    cd backend ; PYTHONPATH=. PYTHONUTF8=1 python ../scripts/simulation/p2_core_anomaly_dev.py <name> [<name> ...]
Results go to Torqva-data/phase2/dev_p2core/ (outside the repository). Never opens a guarded role."""
import json
import os
import sys
import time
from pathlib import Path

from torqva.analysis import sim_evaluation as se
from torqva.analysis.candidates import anomaly as A

SUITE = "C:/Users/vishu/Downloads/Torqva-data/phase2/suite/suite_manifest.json"
OUT = Path("C:/Users/vishu/Downloads/Torqva-data/phase2/dev_p2core")
LOCK = Path("C:/Users/vishu/AppData/Local/Temp/claude/s/417960117624/scratchpad/p2_cpu.lock")

CANDS = {
    "a": lambda: A.ExistingRatioCandidate(None),
    "b995": lambda: A.ExistingRatioCandidate(0.995),
    "b999": lambda: A.ExistingRatioCandidate(0.999),
    "b9995": lambda: A.ExistingRatioCandidate(0.9995),
    "c_noise": lambda: A.RobustRegimeCandidate(noise=True, cal_q=0.999),
    "c_nonoise": lambda: A.RobustRegimeCandidate(noise=False, cal_q=0.999),
    "c_noise_v2": lambda: A.RobustRegimeCandidate(noise=True, thermal="v2", cal_q=0.999),
    "d_transient": lambda: A.RobustRegimeCandidate(noise=True, gate="transient_aware", cal_q=0.999),
    "d_transient_s": lambda: A.RobustRegimeCandidate(noise=True, gate="transient_aware", cal_q=0.999, smooth=0.3),
    "d_nonoise": lambda: A.RobustRegimeCandidate(noise=False, gate="transient_aware", cal_q=0.999),
    "d_q9995": lambda: A.RobustRegimeCandidate(noise=True, gate="transient_aware", cal_q=0.9995),
    "d_nonoise_q9995": lambda: A.RobustRegimeCandidate(noise=False, gate="transient_aware", cal_q=0.9995),
    "d_q99": lambda: A.RobustRegimeCandidate(noise=True, gate="transient_aware", cal_q=0.99),
    "d_q995": lambda: A.RobustRegimeCandidate(noise=True, gate="transient_aware", cal_q=0.995),
    "e_layerb": lambda: A.PageTwoLayerB(),
    "a_novhf": lambda: A.ExistingRatioCandidate(drop_features=("vhf",)),
    "d_nonoise_novhf": lambda: A.RobustRegimeCandidate(noise=False, gate="transient_aware", cal_q=0.999, drop_features=("vhf",)),
    "c_smooth": lambda: A.RobustRegimeCandidate(noise=True, cal_q=0.999, smooth=0.3),
}


def summarize(r):
    ev = r["extended"]["events"]
    b = r["bootstrap"]
    fd = r["fpr_definitions"]
    lat = r["extended"]["latency_s"]
    return {"candidate": r["candidate"], "events": ev["n"], "detected": ev["detected"], "not_assessable": ev["not_assessable"],
            "event_recall": b["event_recall_all_events"], "recall_assessable": ev["recall_assessable"],
            "fpr_all_healthy": b["fpr_all_healthy"], "fpr_healthy_transient": fd["fpr_healthy_transient"]["value"], "fpr_steady": fd["fpr_steady"]["value"],
            "fpr_by_elapsed": {k: round(v["value"], 4) for k, v in fd["fpr_by_elapsed_time"].items()},
            "false_alarm_eps_per_h": r["event_level"]["false_alarm_episodes_per_healthy_hour"], "latency_median_s": lat["median"], "latency_p90_s": lat["p90"],
            "per_kind": {k: [v.get("detected"), v.get("events"), v.get("not_assessable")] for k, v in r["extended"]["per_fault_kind"].items()},
            "per_severity": {k: [v.get("detected"), v.get("events")] for k, v in r["extended"]["per_severity"].items()},
            "feature_use": {"declared": r["feature_usage"]["declared"], "sim_only": r["feature_usage"]["uses_sim_only_features"], "physical_unverified": r["feature_usage"]["physical_unverified_columns"]},
            "harness": {k: v for k, v in (r.get("harness") or {}).items()}, "fit": r.get("fit")}


if __name__ == "__main__":
    while True:
        try:
            os.mkdir(LOCK)
            break
        except FileExistsError:
            time.sleep(30)
    try:
        for n in sys.argv[1:]:
            t = time.time()
            r = se.run_candidate(CANDS[n](), SUITE, score_role="val")
            (OUT / f"anom_{n}_val.json").write_text(json.dumps(r, default=str), encoding="utf-8")
            s = summarize(r)
            print(n, round(time.time() - t, 1), "s")
            print(json.dumps({k: s[k] for k in ("events", "detected", "not_assessable", "event_recall", "recall_assessable", "fpr_all_healthy", "fpr_healthy_transient", "fpr_steady", "false_alarm_eps_per_h", "latency_median_s", "latency_p90_s")}, default=str))
            print(" per_kind", s["per_kind"]); print(" elapsed", s["fpr_by_elapsed"]); print(" harness", s["harness"])
    finally:
        os.rmdir(LOCK)
