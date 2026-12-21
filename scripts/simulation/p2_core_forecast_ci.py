"""Cluster bootstrap (over experiments, seed 20250101, 1000 resamples) of forecast metrics on val: paired MAE/RMSE difference versus persistence and
interval coverage, per signal x horizon band. Output: Torqva-data/phase2/dev_p2core/fc_ci.json"""
import json
import os
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, os.path.dirname(__file__))
import p2_core_forecast_dev as F  # noqa: E402
from torqva.analysis import sim_evaluation as se  # noqa: E402
from torqva.analysis.candidates.forecast import ForecastCandidate  # noqa: E402


def stats(c, val):
    rows = val.rows()
    per = {}
    for o in c.forecast(rows):
        e = o["experiment_id"]
        for s in se.SIGNALS:
            y = np.asarray(o[s]["y"], float); m = np.asarray(o[s]["mean"], float); p = np.asarray(o[s]["persistence"], float)
            lo = np.asarray(o[s]["lo"], float); hi = np.asarray(o[s]["hi"], float)
            for lo_h, hi_h in se.HORIZON_BINS:
                sl = slice(lo_h - 1, hi_h)
                ok = np.isfinite(y[sl]) & np.isfinite(m[sl]) & np.isfinite(p[sl])
                if not ok.any():
                    continue
                a = per.setdefault((s, f"{lo_h}-{hi_h}"), {}).setdefault(e, np.zeros(6))
                em, ep = (m[sl] - y[sl])[ok], (p[sl] - y[sl])[ok]
                a += [ok.sum(), np.abs(em).sum(), np.abs(ep).sum(), (em ** 2).sum(), (ep ** 2).sum(), 0]
                cv = ok & np.isfinite(lo[sl]) & np.isfinite(hi[sl])
                a[5] += ((y[sl] >= lo[sl]) & (y[sl] <= hi[sl]) & cv).sum()
    return per


def ci(per, B=1000):
    out = {}
    rng = np.random.RandomState(se.BOOTSTRAP_SEED)
    for key, d in per.items():
        eids = sorted(d)
        M = np.array([d[e] for e in eids])
        tot = lambda idx: M[idx].sum(axis=0)  # noqa: E731
        def metrics(t):
            n = t[0]
            return {"mae_diff_vs_persistence": (t[1] - t[2]) / n, "rmse_diff_vs_persistence": np.sqrt(t[3] / n) - np.sqrt(t[4] / n), "coverage": t[5] / n, "mae": t[1] / n, "persistence_mae": t[2] / n}
        pt = metrics(tot(np.arange(len(eids))))
        bs = [metrics(tot(rng.randint(0, len(eids), len(eids)))) for _ in range(B)]
        out[f"{key[0]}|{key[1]}"] = {k: {"value": float(v), "ci95": [float(np.percentile([b[k] for b in bs], 2.5)), float(np.percentile([b[k] for b in bs], 97.5))]} for k, v in pt.items()}
    return out


if __name__ == "__main__":
    while True:
        try:
            os.mkdir(F.LOCK)
            break
        except FileExistsError:
            time.sleep(30)
    try:
        val = se.load_split(F.SUITE, "val")
        res = {}
        for base in ("existing", "persistence"):
            c = ForecastCandidate(base)
            se.fit_candidate(c, F.SUITE)
            res[base] = ci(stats(c, val))
        (F.OUT / "fc_ci.json").write_text(json.dumps(res, indent=1), encoding="utf-8")
        print("done")
    finally:
        os.rmdir(F.LOCK)
