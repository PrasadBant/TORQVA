"""Threshold stability of the Phase 2 detectors (val only): (1) two disjoint half-train replicates, (2) cluster bootstrap of the calibration split.
    cd backend ; PYTHONPATH=. PYTHONUTF8=1 python ../scripts/simulation/p2_core_threshold_stability.py <candidate key> ...
Keys are those of p2_core_anomaly_dev.CANDS. Output: Torqva-data/phase2/dev_p2core/stability_<key>.json"""
import json
import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.dirname(__file__))
import p2_core_anomaly_dev as DEV  # noqa: E402
from torqva.analysis import sim_evaluation as se  # noqa: E402
from torqva.analysis.candidates import anomaly as A  # noqa: E402


def ratio_arrays(c, rows):
    r = c._ratios(rows)
    r = r[0] if isinstance(r, tuple) else r
    return np.array([np.nan if v is None else v for v in r], float)


def run(key, B=500, seed=7):
    out = {"candidate_key": key}
    ids = se.load_split(DEV.SUITE, "train").ids
    for tag, sub in (("half_A", ids[::2]), ("half_B", ids[1::2])):
        r = se.run_candidate(DEV.CANDS[key](), DEV.SUITE, score_role="val", fit_ids=sub)
        out[tag] = {"train_experiments": len(sub), "fpr_all_healthy": r["bootstrap"]["fpr_all_healthy"], "event_recall": r["bootstrap"]["event_recall_all_events"],
                    "calibrated_k": (r["harness"].get("calibrate") or {}).get("k")}
    c = DEV.CANDS[key]()
    se.fit_candidate(c, DEV.SUITE)
    cal, val = se.load_split(DEV.SUITE, "cal"), se.load_split(DEV.SUITE, "val")
    crow, vrow = cal.rows(), val.rows()
    chm, vhm = A.healthy_mask(cal.labels(), cal.ids, crow), A.healthy_mask(val.labels(), val.ids, vrow)
    cr = {e: ratio_arrays(c, crow[e])[chm[e]] for e in cal.ids}
    vr = {e: ratio_arrays(c, vrow[e])[vhm[e]] for e in val.ids}
    n_val_healthy = sum(len(v) for v in vr.values())
    allv = np.concatenate([v for v in vr.values()])
    q = c.cal_q
    rng = np.random.RandomState(seed)
    ks, fprs = [], []
    for _ in range(B):
        pick = rng.choice(cal.ids, len(cal.ids))
        pooled = np.concatenate([cr[e][np.isfinite(cr[e])] for e in pick])
        k = float(np.quantile(pooled, q)) if q is not None else 1.0
        ks.append(k)
        fprs.append(float(np.sum(allv[np.isfinite(allv)] > k)) / n_val_healthy)
    pct = lambda a: {p: float(np.percentile(a, p)) for p in (2.5, 50, 97.5)}  # noqa: E731
    out["cal_bootstrap"] = {"B": B, "cal_experiments": len(cal.ids), "k": pct(ks), "val_fpr_all_healthy": pct(fprs), "val_healthy_windows": n_val_healthy}
    return out


if __name__ == "__main__":
    while True:
        try:
            os.mkdir(DEV.LOCK)
            break
        except FileExistsError:
            time.sleep(30)
    try:
        for key in sys.argv[1:]:
            r = run(key)
            (DEV.OUT / f"stability_{key}.json").write_text(json.dumps(r, default=str, indent=1), encoding="utf-8")
            print(json.dumps(r, default=str))
    finally:
        os.rmdir(DEV.LOCK)
