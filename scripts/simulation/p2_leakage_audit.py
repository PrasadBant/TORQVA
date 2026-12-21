"""Generator leakage audit (SIMULATED data only; plan level, no engine run, takes seconds).

Question: are the experiment-level conditions that a model could exploit (noise profile, operating profile, set-point stages, speed, load, ambient,
motor configuration, duration, recovery, fault onset) distributed differently by class? A model must classify from the signal, not from how the
experiment was set up. Per attribute it reports a test of independence from the class (chi-square for categorical attributes, Kruskal-Wallis for
numeric ones; scipy is used here only, it is not a runtime dependency) and the largest per-class difference. A second table reports the
time-in-run prior: the fraction of windows with a fault active per time band, which a model that sees time (it must not) could exploit.

    cd backend ; $env:PYTHONUTF8=1 ; python ../scripts/simulation/p2_leakage_audit.py --spec legacy|<json file> [--out audit.json]

`--spec legacy` audits the Baseline 2 spec as generated (the pre-Phase 2 planner).
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import p2_common as C  # noqa: E402,I001

import numpy as np  # noqa: E402
from scipy import stats  # noqa: E402

from torqva.simulation import datasets as ds  # noqa: E402

LEGACY = {"n_experiments": 200, "duration_s": 300, "base_seed": 4242, "recovery_fraction": 0.4, "noise_profiles": {"nominal": 1.0, "noisy": 2.0}}
BANDS = ((0, 30), (30, 60), (60, 90), (90, 120), (120, 160), (160, 200), (200, 250), (250, 301))


def attributes(plan, spec):
    rows = []
    D = int(spec.duration_s)
    for p in plan:
        sc = p["scenario"]
        st = sc["stages"]
        speeds = [s["rpm"] for s in st if s.get("command") == "SET_SPEED"]
        change_times = [s["at_s"] for s in st if s["at_s"] > 0]
        f = sc["faults"][0] if sc["faults"] and p["class"] != "healthy" else None
        rows.append({
            "class": p["class"], "noise_scale": sc["initial"]["noise_scale"], "profile": p.get("profile", "steady"), "motor_config": p.get("motor_config", -1),
            "rpm0": speeds[0] if speeds else 0.0, "load": sc["initial"]["load_torque_nm"], "ambient": sc["initial"]["ambient_c"], "duration": sc["duration_s"],
            "n_stages": len(st), "first_stage_change_frac": (min(change_times) / D) if change_times else -1.0,
            "n_faults": len(sc["faults"]), "recovery": int(bool(f and f.get("duration_s"))) if f else -1,
            "onset_frac": (f["start_s"] / D) if f else -1.0, "intermittent": int(bool(f and f.get("intermittent_period_s"))) if f else -1,
            "has_disturbance": int(any(x["kind"] in ("packet_loss", "comm_latency") and p["class"] not in ("packet_loss", "comm_latency") for x in sc["faults"])),
        })
    return rows


def test_attribute(rows, key, categorical, classes):
    sub = list(rows)
    if key in ("recovery", "onset_frac", "intermittent"):
        sub = [r for r in rows if r["class"] != "healthy"]            # defined for faulty experiments only
    cl = sorted({r["class"] for r in sub})
    if categorical:
        vals = sorted({r[key] for r in sub})
        tab = np.array([[sum(1 for r in sub if r["class"] == c and r[key] == v) for v in vals] for c in cl])
        if tab.shape[1] < 2:
            return {"test": "constant", "p": None, "max_class_spread": 0.0}
        chi2, p, *_ = stats.chi2_contingency(tab)
        share = tab / tab.sum(axis=1, keepdims=True)
        return {"test": "chi2", "p": float(p), "max_class_spread": float((share.max(axis=0) - share.min(axis=0)).max()), "values": [str(v) for v in vals],
                "per_class_share": {c: [round(float(x), 3) for x in share[i]] for i, c in enumerate(cl)}}
    groups = [np.array([r[key] for r in sub if r["class"] == c], float) for c in cl]
    if np.ptp(np.concatenate(groups)) == 0:
        return {"test": "constant", "p": None, "max_class_spread": 0.0}
    h, p = stats.kruskal(*groups)
    med = [float(np.median(g)) for g in groups]
    return {"test": "kruskal", "p": float(p), "max_class_spread": float(max(med) - min(med)), "per_class_median": dict(zip(cl, [round(m, 4) for m in med]))}


def time_prior(plan, spec):
    D = int(spec.duration_s)
    out = {}
    for lo, hi in BANDS:
        if lo >= D:
            continue
        n = act = 0
        for p in plan:
            for f in p["scenario"]["faults"]:
                if f["kind"] in ("packet_loss", "comm_latency", "device_disconnect", "telemetry_corruption") and p["class"] != f["kind"]:
                    pass
            fs = [f for f in p["scenario"]["faults"] if f["kind"] not in ("packet_loss", "comm_latency", "device_disconnect", "telemetry_corruption")]
            for t in range(lo, min(hi, D)):
                n += 1
                if any(f["start_s"] <= t < f["start_s"] + (f.get("duration_s") or 1e9) for f in fs):
                    act += 1
        out[f"{lo}-{min(hi, D)} s"] = round(act / n, 3)
    return out


def audit(spec_dict, label):
    spec = ds.DatasetSpec.from_dict(spec_dict)
    plan = ds.plan_experiments(spec)
    rows = attributes(plan, spec)
    cats = ("noise_scale", "profile", "motor_config", "recovery", "intermittent", "has_disturbance", "n_faults", "n_stages")
    nums = ("rpm0", "load", "ambient", "first_stage_change_frac", "onset_frac")
    res = {k: test_attribute(rows, k, True, None) for k in cats}
    res.update({k: test_attribute(rows, k, False, None) for k in nums})
    flagged = sorted(k for k, v in res.items() if v["p"] is not None and v["p"] < 0.05)
    return {"label": label, "spec_hash": spec.spec_hash(), "n_experiments": len(plan), "tests": res, "attributes_with_p_below_0.05": flagged,
            "time_prior_fault_active_fraction": time_prior(plan, spec)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--spec", action="append", required=True, help="'legacy' or a JSON file with a DatasetSpec dict (repeatable)")
    ap.add_argument("--out")
    a = ap.parse_args()
    out = []
    for s in a.spec:
        d = LEGACY if s == "legacy" else json.loads(Path(s).read_text(encoding="utf-8"))
        r = audit(d, s)
        out.append(r)
        print(r["label"], "n=", r["n_experiments"], "p<0.05:", r["attributes_with_p_below_0.05"])
        for k, v in r["tests"].items():
            print(f"  {k:26s} {v['test']:8s} p={v['p'] if v['p'] is None else round(v['p'], 4)}  spread={round(v['max_class_spread'], 3)}")
        print("  time prior:", r["time_prior_fault_active_fraction"])
    if a.out:
        Path(a.out).write_text(json.dumps(out, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
