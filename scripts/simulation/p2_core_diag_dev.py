"""Development driver (val only) for the Phase 2 diagnosis candidates. See p2_core_anomaly_dev.py for conventions."""
import json
import os
import sys
import time
from pathlib import Path

from torqva.analysis import sim_evaluation as se
from torqva.analysis.candidates import anomaly as A
from torqva.analysis.candidates import diagnosis as D

SUITE = "C:/Users/vishu/Downloads/Torqva-data/phase2/suite/suite_manifest.json"
OUT = Path("C:/Users/vishu/Downloads/Torqva-data/phase2/dev_p2core")
LOCK = Path("C:/Users/vishu/AppData/Local/Temp/claude/s/417960117624/scratchpad/p2_cpu.lock")
T = dict(gate="transient_aware", noise=True, cal_q=0.999)
CANDS = {
    "existing": lambda: se.ExistingModelsCandidate("engine_fitted", forecast=False),
    "g_full": lambda: D.DiagnosisCandidate(full=True, **T),
    "g_diag": lambda: D.DiagnosisCandidate(full=False, **T),
    "g_full_noood": lambda: D.DiagnosisCandidate(full=True, ood_q=None, **T),
    "g_diag_noood": lambda: D.DiagnosisCandidate(full=False, ood_q=None, **T),
    "g_full_notemp": lambda: D.DiagnosisCandidate(full=True, cal_temperature=False, **T),
    "g_registered": lambda: D.DiagnosisCandidate(full=True, ood_q=0.05, cal_temperature=True, gate="transient_aware", noise=False, cal_q=0.999),
    "g_registered_novhf": lambda: D.DiagnosisCandidate(full=True, ood_q=0.05, cal_temperature=True, gate="transient_aware", noise=False, cal_q=0.999, drop_features=("vhf",)),
    "g_full_steady": lambda: D.DiagnosisCandidate(full=True, gate="steady", noise=False, cal_q=0.999),
}


def summarize(r):
    c, ce = r["classification"], r["extended"]["classification_extended"]
    keep = {k: c.get(k) for k in ("events_scored", "confident_decisions", "abstained", "not_decided", "missed_detection", "accuracy_when_confident", "accuracy_all_events", "abstention_rate", "per_class_recall_confident", "multi_hypothesis")}
    return {"candidate": r["candidate"], "classification": keep, "macro_f1": ce.get("macro_f1"), "balanced_accuracy": ce.get("balanced_accuracy"), "abstention": ce.get("abstention"),
            "calibration": ce.get("calibration"), "confusion": c.get("confusion"), "bootstrap_macro_f1": r["bootstrap"].get("macro_f1"), "harness": r.get("harness"),
            "detected_events": r["extended"]["events"]["detected"], "fpr_all_healthy": r["bootstrap"]["fpr_all_healthy"], "fit_info": (r.get("fit") or {})}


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
            (OUT / f"diag_{n}_val.json").write_text(json.dumps(r, default=str), encoding="utf-8")
            s = summarize(r)
            print("==", n, round(time.time() - t, 1), "s")
            print(json.dumps(s, default=str)[:3800])
    finally:
        os.rmdir(LOCK)
