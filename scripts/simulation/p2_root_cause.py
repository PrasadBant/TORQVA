"""Root-cause experiments on the Baseline 2 evaluation (SIMULATED data only; validation splits only; nothing here touches the test splits).

  thermal   2 x 2 x ...: dataset (B1 backup, B2, and four fresh datasets forming two paired ramp contrasts RC_30_x / RC_300_x) x thermal tracker
            (fit = the code as it was, off, engine = b from the bench engine's R_th and C_th with a fitted, engine_const = a and b both from the
            engine constants, fit_minb = regression with b >= 1e-3 / s). B1 and B2 share spec, seeds and splits, so they are PAIRED experiment by experiment.
            Every arm is the CURRENT evaluation code (ExistingModelsCandidate through the harness), fitted on its own dataset's train split and
            scored on its own validation split.
  drop      per-feature drop ablation on the pooled RC_300 validation splits (thermal = engine), one detector feature replaced by a constant at a time.
  gate      the steady gate: recall ceiling (scored fraction) and not-assessable events, from the baseline arm.
  breakdown noise / speed / load / time-in-run / class breakdowns and the healthy-transient figures, from the baseline arm.

Confidence intervals: Wilson for proportions of events, and a cluster bootstrap over EXPERIMENTS (windows are autocorrelated) for window rates and
for paired differences between arms that share the same experiments (2000 resamples, fixed seed).

    cd backend ; $env:PYTHONUTF8=1 ; python ../scripts/simulation/p2_root_cause.py --work <dir> --out <json> [--only thermal,drop,gate]
"""
import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import p2_common as C  # noqa: E402,I001

import numpy as np  # noqa: E402

from torqva.analysis import sim_evaluation as se  # noqa: E402
from torqva.simulation.sim import FEATURES  # noqa: E402

BACKUPS = Path(r"C:\Users\vishu\Downloads\Torqva-backups\simulation-engine-v2-baselines")
B1 = BACKUPS / "baseline1_physics-2.0.0" / "simds_ca92698c1aa1"
B2 = BACKUPS / "baseline2_physics-2.1.0" / "simds_d4fef4421254"
THERMAL = ("fit", "off", "engine", "engine_const", "fit_minb")


def find(work: Path, name: str) -> Path:
    base = work / name
    return next(d for d in base.iterdir() if d.is_dir() and (d / "manifest.json").is_file())


def run_arm(src: Path, **kw) -> dict:
    cand = se.ExistingModelsCandidate("engine_fitted", forecast=False, **kw)
    r = se.run_candidate(cand, src, score_role="val", select_role="val")
    return r


def counts(r: dict, eids=None) -> dict:
    pe = r["extended"]["per_experiment_windows"]
    ev = r["extended"]["event_rows"]
    keys = list(pe) if eids is None else list(eids)
    fp = sum(pe[k]["neg"][0] for k in keys); tn = sum(pe[k]["neg"][1] for k in keys)
    tp = sum(pe[k]["pos"][0] for k in keys); fn = sum(pe[k]["pos"][1] for k in keys); un = sum(pe[k]["pos"][2] for k in keys)
    es = [e for e in ev if e["eid"] in set(keys)]
    return {"fp": fp, "tn": tn, "tp": tp, "fn": fn, "unscored": un, "events": len(es), "detected": sum(e["detected"] for e in es),
            "assessable": sum(e["assessable"] for e in es), "detected_assessable": sum(e["detected"] and e["assessable"] for e in es)}


def metrics(c: dict) -> dict:
    d = lambda a, b: (a / b) if b else None  # noqa: E731
    pr, rc = d(c["tp"], c["tp"] + c["fp"]), d(c["tp"], c["tp"] + c["fn"])
    return {"window_fpr": d(c["fp"], c["fp"] + c["tn"]), "window_recall_scored": rc, "window_recall_unscored_as_miss": d(c["tp"], c["tp"] + c["fn"] + c["unscored"]),
            "window_precision": pr, "window_f1": (2 * pr * rc / (pr + rc)) if pr and rc else None, "event_recall": d(c["detected"], c["events"]),
            "event_recall_assessable": d(c["detected_assessable"], c["assessable"]), "events": c["events"], "events_not_assessable": c["events"] - c["assessable"]}


def pooled(arms: list) -> dict:
    """arms: list of (dataset_name, result). Experiment keys are namespaced by dataset name."""
    tot = {}
    for _, r in arms:
        for k, v in counts(r).items():
            tot[k] = tot.get(k, 0) + v
    return tot


def boot(arms_a: list, arms_b: list = None, n: int = 2000, seed: int = 7) -> dict:
    """Cluster bootstrap over experiments. With arms_b it is the PAIRED difference a - b (same experiments in both)."""
    def per_exp(arms):
        out = {}
        for name, r in arms:
            pe, ev = r["extended"]["per_experiment_windows"], r["extended"]["event_rows"]
            evb = {}
            for e in ev:
                evb.setdefault(e["eid"], []).append(e)
            for k in pe:
                es = evb.get(k, [])
                out[(name, k)] = np.array([pe[k]["neg"][0], pe[k]["neg"][1], pe[k]["pos"][0], pe[k]["pos"][1], pe[k]["pos"][2], len(es), sum(e["detected"] for e in es),
                                           sum(e["assessable"] for e in es)], float)
        return out
    A = per_exp(arms_a)
    B = per_exp(arms_b) if arms_b else None
    keys = sorted(A)
    MA = np.stack([A[k] for k in keys])
    MB = np.stack([B[k] for k in keys]) if B else None

    def stats(M):
        fp, tn, tp, fn, un, ne, nd, na = M.sum(axis=0)
        return np.array([fp / (fp + tn) if fp + tn else np.nan, tp / (tp + fn) if tp + fn else np.nan, tp / (tp + fn + un) if tp + fn + un else np.nan,
                         nd / ne if ne else np.nan])
    names = ["window_fpr", "window_recall_scored", "window_recall_unscored_as_miss", "event_recall"]
    rng = np.random.RandomState(seed)
    est = stats(MA) - (stats(MB) if MB is not None else 0)
    bs = []
    for _ in range(n):
        ix = rng.randint(0, len(keys), len(keys))
        bs.append(stats(MA[ix]) - (stats(MB[ix]) if MB is not None else 0))
    bs = np.array(bs)
    return {nm: {"estimate": None if np.isnan(est[i]) else float(est[i]),
                 "ci95": [float(np.nanpercentile(bs[:, i], 2.5)), float(np.nanpercentile(bs[:, i], 97.5))] if np.isfinite(bs[:, i]).any() else None}
            for i, nm in enumerate(names)} | {"n_experiments": len(keys)}


def thermal_form(ds_paths: dict, out: dict) -> None:
    """Which model form identifies a cooling term? Regress the 10 s housing derivative on candidate regressors over the healthy train sequences
    (the windows of every train experiment before any fault is active, exactly as fit_from_dataset selects them)."""
    from torqva.simulation import datasets as dsm
    res = {}
    for nm, d in ds_paths.items():
        man = dsm.load_manifest(d, verify=False)
        train = man["splits"]["train"]
        rows = se.group_rows(dsm.read_telemetry(d), train)
        labels = se._label_index([r for r in dsm.read_labels(d) if r["experiment_id"] in set(train)])
        Xs = {"I2_only": [], "I2_plus_rpm": [], "I2_plus_rpm_rpm2": []}
        Y = []
        for eid in train:
            gt = labels.get(eid, {})
            last, keep = -1e9, []
            for r in rows[eid]:
                w = se.row_to_window(r)
                g = gt.get(round(w.t, 3), {})
                if g.get("obs"):
                    last = w.t
                if not g.get("obs") and not g.get("link") and last < 0:
                    keep.append(w)
            if len(keep) < 60:
                continue
            T = np.array([w.housing for w in keep]); Ta = np.array([w.ambient for w in keep]); I2 = np.array([w.current ** 2 for w in keep]); rpm = np.array([w.rpm for w in keep]) / 1000.0
            lag = 10
            if not (np.isfinite(T).all() and np.isfinite(I2).all() and np.isfinite(rpm).all()):
                continue
            Y.append((T[lag:] - T[:-lag]) / lag)
            base = np.column_stack([I2[:-lag], -(T[:-lag] - Ta[:-lag])])
            Xs["I2_only"].append(base)
            Xs["I2_plus_rpm"].append(np.column_stack([base, rpm[:-lag]]))
            Xs["I2_plus_rpm_rpm2"].append(np.column_stack([base, rpm[:-lag], rpm[:-lag] ** 2]))
        y = np.concatenate(Y)
        res[nm] = {}
        for form, parts in Xs.items():
            X = np.vstack(parts)
            coef, *_ = np.linalg.lstsq(X, y, rcond=None)
            r2 = 1.0 - float(((y - X @ coef) ** 2).sum() / ((y - y.mean()) ** 2).sum())
            res[nm][form] = {"a_I2": float(coef[0]), "b_cooling": float(coef[1]), "extra_coef": [float(c) for c in coef[2:]], "r2": r2, "n": int(y.size),
                             "accepted_by_rule_a_gt0_b_gt0": bool(coef[0] > 0 and coef[1] > 0)}
        res[nm]["engine_b_for_reference"] = 1.0 / (3.8 * 55.0)
        print("thermal form", nm, {k: (round(v["b_cooling"], 6), round(v["r2"], 3)) for k, v in res[nm].items() if isinstance(v, dict)}, flush=True)
    out["thermal_model_form"] = res


def thermal(work: Path, out: dict) -> None:
    ds_paths = {"B1": B1, "B2": B2}
    for nm in ("RC_30_a", "RC_300_a", "RC_30_b", "RC_300_b"):
        ds_paths[nm] = find(work, nm)
    res, info = {}, {}
    for nm, p in ds_paths.items():
        for th in THERMAL:
            t = time.time()
            r = run_arm(p, thermal=th)
            res[(nm, th)] = r
            f = r["fit"]
            info[f"{nm}|{th}"] = {"thermal_tracker_fitted": f.get("thermal_tracker_fitted"), "a": f.get("thermal_a"), "b": f.get("thermal_b"),
                                  "unconstrained_b": f.get("unconstrained_b"), "z_samples_cooling_failure": f.get("z_samples", {}).get("cooling_failure"),
                                  "metrics": metrics(counts(r)), "event_recall_wilson": se.wilson(counts(r)["detected"], counts(r)["events"])}
            print(nm, th, round(time.time() - t, 1), "s", info[f"{nm}|{th}"]["thermal_tracker_fitted"], info[f"{nm}|{th}"]["metrics"]["window_fpr"], flush=True)
    out["thermal_arms"] = info
    thermal_form(ds_paths, out)
    # the thermal fit as the code was: sign of b per dataset (the fragility)
    r300 = [(n, res[(n, "fit")]) for n in ("RC_300_a", "RC_300_b")]
    out["thermal_fit_b_by_dataset"] = {nm: {"fitted": res[(nm, "fit")]["fit"]["thermal_tracker_fitted"]} for nm in ds_paths}
    # 2x2 on the fresh paired datasets: ramp (30 vs 300) x tracker (engine ON vs OFF); pooled over a and b
    cell = lambda ramp, th: [(f"RC_{ramp}_{s}", res[(f"RC_{ramp}_{s}", th)]) for s in ("a", "b")]  # noqa: E731
    twoxtwo = {}
    for ramp in (30, 300):
        for th in ("engine", "engine_const", "off", "fit"):
            twoxtwo[f"ramp{ramp}|{th}"] = {"metrics": metrics(pooled(cell(ramp, th))), "bootstrap_ci": boot(cell(ramp, th))}
    out["two_by_two_fresh_paired"] = twoxtwo
    # paired contrasts (same experiments by construction: identical plan and seeds in R30 and R300 twins; identical experiments for the thermal arms)
    # NOTE: R30 and R300 twins share plan and seeds, so experiment ids correspond one-to-one: the bootstrap pairs them by (dataset suffix, eid).
    def renamed(arms):
        return [(n.replace("RC_30_", "RC_x_").replace("RC_300_", "RC_x_"), r) for n, r in arms]
    out["contrast_ramp_30_minus_300"] = {th: boot(renamed(cell(30, th)), renamed(cell(300, th))) for th in ("engine", "engine_const", "off", "fit")}
    out["contrast_thermal_engine_minus_off"] = {f"ramp{ramp}": boot(cell(ramp, "engine"), cell(ramp, "off")) for ramp in (30, 300)}
    out["contrast_thermal_engine_minus_fit"] = {f"ramp{ramp}": boot(cell(ramp, "engine"), cell(ramp, "fit")) for ramp in (30, 300)}
    # the literal pair B1 / B2 (same spec, seeds and splits: paired by experiment) and the 2 x 2 on it
    one = lambda nm, th: [("B", res[(nm, th)])]  # noqa: E731
    out["B1_B2_two_by_two"] = {f"{nm}|{th}": {"metrics": metrics(counts(res[(nm, th)])), "bootstrap_ci": boot(one(nm, th))} for nm in ("B1", "B2") for th in THERMAL}
    out["B1_minus_B2_paired"] = {th: boot(one("B1", th), one("B2", th)) for th in THERMAL}
    out["B_thermal_engine_minus_off_paired"] = {nm: boot(one(nm, "engine"), one(nm, "off")) for nm in ("B1", "B2")}
    out["B_thermal_engine_minus_fit_paired"] = {nm: boot(one(nm, "engine"), one(nm, "fit")) for nm in ("B1", "B2")}
    out["decomposition_note"] = ("RC_30 minus RC_300 (identical plan and seeds on the CURRENT engine) isolates the duty ramp. (B1 minus B2) minus (RC_30 minus RC_300) is "
                                 "everything else that changed between the physics-2.0.0 and physics-2.1.0 engines; B1 cannot be regenerated, so the second term assumes "
                                 "the RC_30 twin on physics-2.1.0 reproduces the physics-2.0.0 ramp behaviour, which is NOT VERIFIED.")
    out["_res_keep"] = {f"{k[0]}|{k[1]}": v["extended"]["breakdowns"] for k, v in res.items() if k[1] in ("fit", "engine") and k[0] in ("RC_300_a", "RC_300_b")}
    out["_gate_source"] = {f"{k[0]}|{k[1]}": {"window_recall": v["extended"]["window_recall"], "events": v["extended"]["events"], "per_fault_kind": v["extended"]["per_fault_kind"],
                                               "per_severity": v["extended"]["per_severity"], "healthy_transient": v["extended"]["healthy_transient"]}
                           for k, v in res.items() if k[1] in ("engine", "fit") and k[0] in ("RC_300_a", "RC_300_b", "B2")}


def drop(work: Path, out: dict) -> None:
    sets = [("RC_300_a", find(work, "RC_300_a")), ("RC_300_b", find(work, "RC_300_b"))]
    base = [(n, run_arm(p, thermal="engine")) for n, p in sets]
    rows = {"none": {"metrics": metrics(pooled(base)), "bootstrap_ci": boot(base)}}
    for f in FEATURES:
        arms = [(n, run_arm(p, thermal="engine", drop_features=(f,))) for n, p in sets]
        rows[f] = {"metrics": metrics(pooled(arms)), "bootstrap_ci": boot(arms), "paired_vs_none": boot(arms, base)}
        print("drop", f, rows[f]["metrics"]["window_fpr"], rows[f]["metrics"]["event_recall"], flush=True)
    out["feature_drop_RC_300_val_thermal_engine"] = rows


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--only", default="thermal,drop")
    a = ap.parse_args()
    out: dict = {"label": "SIMULATION PERFORMANCE - not physical validation", "split": "validation only", "bootstrap": "2000 resamples over experiments, seed 7"}
    for part in a.only.split(","):
        {"thermal": thermal, "drop": drop}[part](Path(a.work), out)
        Path(a.out).write_text(json.dumps(out, indent=1, default=str), encoding="utf-8")
    print("done")


if __name__ == "__main__":
    main()
