"""Domain-mismatch and calibration analysis of the simulation evaluation (analysis/sim_evaluation.py). Software only, SIMULATED data only.

Reads an EXISTING dataset directory (the frozen Phase 1 baseline dataset, or a new one) and measures, with the evaluation's own code:
  1. training-vs-simulation domain mismatch: the data the compat_24v-trained (as_deployed) detector was fitted on, regenerated with the exact
     recipe of analysis.evaluation.build_models, against the healthy bench_12v windows of the dataset (per feature mean/std, standardised shift,
     two-sample KS statistic, per operating-point bin), plus the voltage / rpm / current / duty differences;
  2. why the as_deployed detector flags everything (score/threshold ratios, which features carry the score);
  3. the engine_fitted detector's false positives (in-sample vs held-out, by noise profile, bin, load, time in run, feature);
  4. per-fault-kind window recall, event recall and latency, and which events sit in a regime the detector never scores;
  5. leakage checks (split disjointness, seeds, what the models read, order of file reads) and the counts of unscored / excluded windows;
  6. sampling and preprocessing consistency (feature definitions, CSV round-trip precision).

It never changes a threshold, never trains a model into the repository and writes no model file. The dataset is only read. The JSON goes
to --out (default: next to nothing, stdout only). Run from backend/:  PYTHONUTF8=1 PYTHONPATH=. python ../scripts/simulation/eval_domain_analysis.py --dataset <dir>
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

os.environ.setdefault("TORQVA_AUTOCONNECT", "0")
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))

import numpy as np                                                    # noqa: E402
from scipy import stats                                               # noqa: E402

from torqva.analysis import sim_evaluation as se                      # noqa: E402
from torqva.analysis.detection import FEATURES, BaselineDetector     # noqa: E402
from torqva.simulation import datasets as ds                          # noqa: E402
from torqva.simulation import experiments as ex                       # noqa: E402
from torqva.simulation.sim import MotorSim, SimParams as _P, ENGINE_VERSION  # noqa: E402

SPEEDS_LEARNED = (900, 1200, 1500, 1800, 2100)                        # analysis.evaluation.SPEEDS_LEARNED (checked against the module below)


def r(x: Any, nd: int = 4) -> Any:
    if x is None:
        return None
    return round(float(x), nd)


def windows_of(rows: List[Dict[str, Any]]) -> List[Any]:
    return [se.row_to_window(x) for x in rows]


def feat_matrix(ws: List[Any]) -> np.ndarray:
    return np.vstack([w.features() for w in ws])


def steady(ws: List[Any]) -> List[Any]:
    return [w for w in ws if BaselineDetector.steady(w)]


def bin_of(sp: float) -> int:
    return int(sp // 300.0)


# ----------------------------------------------------------------------------------------------- 1. the data the deployed models were fitted on
def compat_training_windows() -> Dict[str, Any]:
    """The detector's healthy training data, regenerated with the build_models recipe (MotorSim(0), 90 s at each learned speed, compat_24v)."""
    from torqva.analysis import evaluation as ev
    assert tuple(ev.SPEEDS_LEARNED) == SPEEDS_LEARNED
    from torqva.analysis.detection import ThermalTracker
    sim = MotorSim(0)
    data: List[Any] = []
    for sp in SPEEDS_LEARNED:
        sim.set_setpoint(sp)
        data += sim.run(90)
    tt = ThermalTracker()
    tt.fit(data)
    tt.reset(data[0].housing)
    for w in data:
        tt.update(w)
    return {"windows": data, "tt": tt, "bus_mode": sim.p.bus_voltage_mode}


def domain_table(compat: List[Any], bench: List[Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {"per_bin": {}}
    cb, bb = collections.defaultdict(list), collections.defaultdict(list)
    for w in steady(compat):
        cb[bin_of(w.setpoint)].append(w)
    for w in steady(bench):
        bb[bin_of(w.setpoint)].append(w)
    for b in sorted(set(cb) | set(bb)):
        ent: Dict[str, Any] = {"bin_rpm": [b * 300, b * 300 + 300], "compat_n": len(cb.get(b, [])), "bench_n": len(bb.get(b, [])), "features": {}}
        if cb.get(b) and bb.get(b):
            A, B = feat_matrix(cb[b]), feat_matrix(bb[b])
            for j, f in enumerate(FEATURES):
                a, c = A[:, j], B[:, j]
                ok_a, ok_c = np.isfinite(a), np.isfinite(c)
                a, c = a[ok_a], c[ok_c]
                ks = stats.ks_2samp(a, c)
                sd = float(a.std()) if a.std() > 1e-9 else float("nan")
                ent["features"][f] = {"compat_mean": r(a.mean(), 5), "compat_std": r(a.std(), 5), "bench_mean": r(c.mean(), 5), "bench_std": r(c.std(), 5),
                                      "shift_in_compat_std": r((c.mean() - a.mean()) / sd, 2) if sd == sd else None,
                                      "compat_std_is_zero": bool(a.std() <= 1e-9), "ks": r(ks.statistic, 3)}
        out["per_bin"][str(b)] = ent
    # engine-level differences over ALL healthy windows of each engine (not only steady ones)
    def lvl(ws: List[Any]) -> Dict[str, Any]:
        d = {k: np.array([getattr(w, k) for w in ws], float) for k in ("voltage", "current", "duty", "power", "rpm", "setpoint", "housing", "ambient", "vib_rms")}
        driven = np.array([w.driven for w in ws], bool)
        return {"n": len(ws), **{k: {"min": r(np.nanmin(v[driven]), 4), "median": r(np.nanmedian(v[driven]), 4), "max": r(np.nanmax(v[driven]), 4)} for k, v in d.items()}}
    out["engine_levels_driven_windows"] = {"compat_24v_training": lvl(compat), "bench_12v_healthy": lvl(bench)}
    return out


# ----------------------------------------------------------------------------------------------- shared helpers on a dataset
def load(dpath: Path) -> Dict[str, Any]:
    man = ds.load_manifest(dpath)
    ids = [e["experiment_id"] for e in man["experiments"]]
    rows = se.group_rows(ds.read_telemetry(dpath), ids)
    labels_rows = list(ds.read_labels(dpath))
    lab = se._label_index(labels_rows)
    scen = json.loads((dpath / "scenarios.json").read_text(encoding="utf-8"))
    cls = {e["experiment_id"]: e["class"] for e in man["experiments"]}
    split = {e["experiment_id"]: e["split"] for e in man["experiments"]}
    return {"man": man, "rows": rows, "lab": lab, "scen": scen, "cls": cls, "split": split, "labels_rows": labels_rows}


def healthy_negative_windows(D: Dict[str, Any], eids: List[str]) -> List[Any]:
    """Windows that count as negatives in score_detection: no plant/sensor fault active, not within GRACE_S of one, not a link-fault window."""
    out = []
    for eid in eids:
        gt = D["lab"].get(eid, {})
        last = -1e9
        for x in D["rows"][eid]:
            w = se.row_to_window(x)
            g = gt.get(round(w.t, 3))
            if g is None:
                continue
            if g["obs"]:
                last = w.t
                continue
            if g["link"] or w.t - last <= se.GRACE_S:
                continue
            out.append((eid, w))
    return out


def score_run(det: Any, tt: Any, D: Dict[str, Any], eids: List[str]) -> Dict[str, Dict[str, Any]]:
    """Mirror of sim_evaluation.run_models' per-window loop (tracker reset per experiment, update, then score), keeping score detail."""
    out: Dict[str, Dict[str, Any]] = {}
    for eid in eids:
        ws = windows_of(D["rows"][eid])
        tt.reset(ws[0].housing if np.isfinite(ws[0].housing) else 22.0)
        recs = []
        for w in ws:
            if np.isfinite(w.housing) and np.isfinite(w.current):
                tt.update(w)
            sc = det.score(w)
            scored = sc.value is not None and sc.threshold is not None
            recs.append({"t": w.t, "w": w, "scored": scored, "flag": bool(sc.anomalous) if scored else None, "status": sc.status,
                         "ratio": (sc.value / sc.threshold) if scored and sc.threshold else None, "z": sc.z if scored else None, "bin": sc.bin})
        out[eid] = recs
    return out


# ----------------------------------------------------------------------------------------------- 2. as_deployed
def deployed_analysis(D: Dict[str, Any], test_ids: List[str], compat: Dict[str, Any]) -> Dict[str, Any]:
    dep = se.deployed_models()
    det, tt = dep["det"], dep["tt"]
    # the regenerated training set must reproduce the deployed detector exactly (same bins, same means)
    from torqva.research.c1_robust import AdaptiveBaselineDetector
    ref = AdaptiveBaselineDetector()
    ref.fit(compat["windows"])
    same = set(ref.bins) == set(det.bins) and all(np.allclose(ref.bins[b].mean, det.bins[b].mean) and np.isclose(ref.bins[b].threshold, det.bins[b].threshold) for b in ref.bins)
    sr = score_run(det, tt, D, test_ids)
    neg = {(eid, round(w.t, 3)) for eid, w in healthy_negative_windows(D, test_ids)}
    ratios, zs, flags_by_bin = [], [], collections.defaultdict(lambda: [0, 0])
    status = collections.Counter()
    for eid, recs in sr.items():
        for q in recs:
            if (eid, round(q["t"], 3)) not in neg:
                continue
            status[q["status"]] += 1
            if q["scored"]:
                ratios.append(q["ratio"])
                zs.append(np.abs(q["z"]))
                flags_by_bin[q["bin"]][0] += int(q["flag"])
                flags_by_bin[q["bin"]][1] += 1
    ratios = np.array(ratios)
    zs = np.vstack(zs)
    return {"training_data_reproduced_exactly": bool(same), "deployed_detector_bins": {str(b): {"n_train": m.n, "anchor_rpm": r(m.anchor_rpm, 1), "threshold": r(m.threshold, 2)}
                                                                                      for b, m in sorted(det.bins.items())},
            "healthy_negative_windows_by_status": dict(status), "healthy_scored_windows": int(len(ratios)),
            "score_over_threshold": {"min": r(ratios.min(), 2), "p5": r(np.percentile(ratios, 5), 2), "median": r(np.median(ratios), 2), "p95": r(np.percentile(ratios, 95), 2),
                                     "max": r(ratios.max(), 2), "fraction_above_1": r((ratios > 1).mean(), 4)},
            "flag_rate_by_bin": {str(b): {"flagged": v[0], "scored": v[1], "rate": r(v[0] / v[1], 3)} for b, v in sorted(flags_by_bin.items())},
            "median_abs_z_by_feature_on_bench_healthy": {f: r(np.median(zs[:, j]), 2) for j, f in enumerate(FEATURES)},
            "deployed_thermal_tracker": {"a": tt.a, "b": tt.b}}


# ----------------------------------------------------------------------------------------------- 3. engine_fitted
def fitted_analysis(D: Dict[str, Any], dpath: Path) -> Dict[str, Any]:
    man = D["man"]
    det, tt, hm, info = se.fit_from_dataset(dpath, man)
    sp = man["splits"]
    out: Dict[str, Any] = {"fit_info": {k: info[k] for k in ("train_experiments", "healthy_sequences", "healthy_windows", "thermal_tracker_fitted", "detector_bins")},
                           "tracker": {"a": tt.a, "b": tt.b, "engine_r_th_c_per_w": _P().r_th_c_per_w, "engine_c_th_j_per_c": _P().c_th_j_per_c, "engine_cooling_rate_1_over_RC_per_s": 1.0 / (_P().r_th_c_per_w * _P().c_th_j_per_c)},
                           "bins": {str(b): {"n_train": m.n, "anchor_rpm": r(m.anchor_rpm, 1), "threshold": r(m.threshold, 2)} for b, m in sorted(det.bins.items())}}
    res: Dict[str, Any] = {}
    for name in ("train", "val", "test"):
        ids = sp[name]
        neg = healthy_negative_windows(D, ids)
        sr = score_run(det, tt, D, ids)
        idx = {(eid, round(q["t"], 3)): q for eid, recs in sr.items() for q in recs}
        scored = [(eid, w, idx[(eid, round(w.t, 3))]) for eid, w in neg if idx[(eid, round(w.t, 3))]["scored"]]
        fp = sum(1 for _, _, q in scored if q["flag"])
        res[name] = {"negative_windows": len(neg), "scored": len(scored), "flagged": fp, "fpr": r(fp / len(scored), 4) if scored else None,
                     "by_phase_and_noise_scale": _rate(scored, lambda e, w, q: f"{_phase(D, e, w.t)} | noise {D['scen'][e]['initial']['noise_scale']}"),
                     "by_phase": _rate(scored, lambda e, w, q: _phase(D, e, w.t))}
        if name == "test":
            T = scored
            by = lambda keyf: _rate(T, keyf)
            res["test_breakdown"] = {
                "by_noise_scale": by(lambda e, w, q: D["scen"][e]["initial"]["noise_scale"]),
                "by_bin": by(lambda e, w, q: q["bin"]),
                "by_load_nm_tercile": by(lambda e, w, q: _tercile(D["scen"][e]["initial"]["load_torque_nm"], 0.01, 0.02)),
                "by_time_in_run_s": by(lambda e, w, q: _tband(w.t)),
                "by_class_of_experiment": by(lambda e, w, q: D["cls"][e] if D["cls"][e] == "healthy" else "faulty_pre_onset_or_post_removal"),
                "by_experiment_top10": dict(sorted(((e, v) for e, v in _rate(T, lambda e, w, q: e).items()), key=lambda kv: -kv[1]["flagged"])[:10]),
                "experiments_with_any_scored_negative": len({e for e, _, _ in T}),
            }
            # which feature carries the false flags
            fz = np.vstack([np.abs(q["z"]) for _, _, q in T if q["flag"]]) if fp else None
            if fz is not None:
                top = collections.Counter(FEATURES[int(np.argmax(row))] for row in fz)
                res["test_breakdown"]["largest_abs_z_feature_of_false_flags"] = dict(top.most_common())
                res["test_breakdown"]["median_abs_z_of_false_flags"] = {f: r(np.median(fz[:, j]), 2) for j, f in enumerate(FEATURES)}
            ratios = np.array([q["ratio"] for _, _, q in T])
            res["test_breakdown"]["score_over_threshold_percentiles"] = {p: r(np.percentile(ratios, p), 3) for p in (50, 90, 95, 99, 99.5)}
            res["test_breakdown"]["by_setpoint_100rpm_band"] = by(lambda e, w, q: int(D["scen"][e]["stages"][0]["rpm"] // 100) * 100)
            res["test_breakdown"]["by_setpoint_band_and_noise"] = by(lambda e, w, q: f"{int(D['scen'][e]['stages'][0]['rpm'] // 100) * 100} | noise {D['scen'][e]['initial']['noise_scale']}")
            res["test_breakdown"]["experiments_with_fpr_over_0.9"] = [
                {"eid": e, "class": D["cls"][e], "setpoint": D["scen"][e]["stages"][0]["rpm"], "noise_scale": D["scen"][e]["initial"]["noise_scale"],
                 "load_nm": D["scen"][e]["initial"]["load_torque_nm"], "ambient_c": D["scen"][e]["initial"]["ambient_c"], **v}
                for e, v in _rate(T, lambda e, w, q: e).items() if v["fpr"] is not None and v["fpr"] > 0.9]
            # thermal residual of the engine-fitted tracker on the held-out negatives, by time in run
            tr: Dict[str, List[float]] = collections.defaultdict(list)
            for e, w, q in T:
                tr[_tband(w.t)].append(q["w"].thermal_resid)
            res["test_breakdown"]["thermal_resid_by_time_in_run_mean_std"] = {k: [r(np.mean(v), 3), r(np.std(v), 3)] for k, v in sorted(tr.items())}
            fit_t = collections.Counter()
            for eid in man["splits"]["train"]:
                gt = D["lab"].get(eid, {})
                last = -1e9
                for x in D["rows"][eid]:
                    g = gt.get(round(float(x["t"]), 3), {})
                    if g.get("obs"):
                        break
                    if not g.get("link"):
                        fit_t[_tband(float(x["t"]))] += 1
            tot = sum(fit_t.values())
            res["test_breakdown"]["fit_window_share_by_time_in_run"] = {k: r(v / tot, 3) for k, v in sorted(fit_t.items())}
            grp: Dict[str, List[np.ndarray]] = collections.defaultdict(list)
            for e, w, q in T:
                grp[f"bin {q['bin']} | noise {D['scen'][e]['initial']['noise_scale']}"].append(np.abs(q["z"]))
            res["test_breakdown"]["median_abs_z_by_feature_by_bin_and_noise"] = {k: {f: r(np.median(np.vstack(v)[:, j]), 2) for j, f in enumerate(FEATURES)} for k, v in sorted(grp.items())}
            res["test_breakdown"]["median_score_over_threshold_by_bin_and_noise"] = {k: r(np.median([q["ratio"] for e, w, q in T if f"bin {q['bin']} | noise {D['scen'][e]['initial']['noise_scale']}" == k]), 3) for k in sorted(grp)}
            vh: Dict[str, List[float]] = collections.defaultdict(list)
            for e, w, q in T:
                vh[f"bin {q['bin']} | noise {D['scen'][e]['initial']['noise_scale']}"].append(q["w"].vhf)
            res["test_breakdown"]["held_out_vhf_mean_by_bin_and_noise"] = {k: [len(v), r(np.mean(v), 5), r(np.std(v), 5)] for k, v in sorted(vh.items())}
            ttot = len(T)
            tc = collections.Counter(_tband(w.t) for _, w, _ in T)
            res["test_breakdown"]["held_out_negative_share_by_time_in_run"] = {k: r(v / ttot, 3) for k, v in sorted(tc.items())}
        if name == "train":
            ratios = np.array([q["ratio"] for _, _, q in scored])
            res["train_score_over_threshold_percentiles"] = {p: r(np.percentile(ratios, p), 3) for p in (50, 90, 95, 99, 99.5)}
    out["healthy_fpr"] = res
    out["fit_detail"] = _fit_detail(D, man, det, tt)
    out["_det"], out["_tt"], out["_hm"] = det, tt, hm
    return out


def _phase(D: Dict[str, Any], eid: str, t: float) -> str:
    """healthy_experiment | pre_onset (no fault active yet in a faulty experiment) | post_fault (a plant/sensor fault was active earlier)."""
    if D["cls"][eid] == "healthy":
        return "healthy_experiment"
    fo = D.setdefault("_first_obs", {})
    if eid not in fo:
        fo[eid] = min((tt for tt, g in D["lab"].get(eid, {}).items() if g["obs"]), default=1e18)
    return "pre_onset" if t < fo[eid] else "post_fault"


def _tercile(x: float, lo: float, hi: float) -> str:
    return "load<=%.2f" % lo if x <= lo else ("%.2f<load<=%.2f" % (lo, hi) if x <= hi else "load>%.2f" % hi)


def _tband(t: float) -> str:
    for lo, hi in ((0, 30), (30, 60), (60, 120), (120, 200), (200, 1e9)):
        if lo <= t < hi:
            return f"{lo}-{int(hi) if hi < 1e8 else 'end'} s"
    return "?"


def _rate(items: List[Any], keyf: Any) -> Dict[str, Any]:
    c: Dict[Any, List[int]] = collections.defaultdict(lambda: [0, 0])
    for e, w, q in items:
        k = keyf(e, w, q)
        c[k][0] += int(q["flag"])
        c[k][1] += 1
    return {str(k): {"flagged": v[0], "scored": v[1], "fpr": r(v[0] / v[1], 3)} for k, v in sorted(c.items(), key=lambda kv: str(kv[0]))}


def _fit_detail(D: Dict[str, Any], man: Dict[str, Any], det: Any, tt: Any) -> Dict[str, Any]:
    """What the train split's healthy fit windows look like: setpoints, noise mix, and how many experiments contribute per bin."""
    contrib = collections.defaultdict(lambda: collections.Counter())
    for eid in man["splits"]["train"]:
        sp = D["scen"][eid]["stages"][0].get("rpm")
        contrib[bin_of(sp)][D["scen"][eid]["initial"]["noise_scale"]] += 1
    fitw: Dict[str, List[Any]] = collections.defaultdict(list)
    fx: Dict[int, List[Any]] = collections.defaultdict(list)             # bin -> [(features, noise_scale)] exactly as AdaptiveBaselineDetector.fit sees them
    for eid in man["splits"]["train"]:
        gt = D["lab"].get(eid, {})
        ns = D["scen"][eid]["initial"]["noise_scale"]
        keep, last_active = [], -1e9
        for x in D["rows"][eid]:
            g = gt.get(round(float(x["t"]), 3), {})
            if g.get("obs"):
                last_active = float(x["t"])
            if not g.get("obs") and not g.get("link") and last_active < 0:
                keep.append(se.row_to_window(x))
        if len(keep) < 60:
            continue
        tt.reset(keep[0].housing)
        for w in keep:
            tt.update(w)
            if BaselineDetector.steady(w):
                fitw[f"bin {bin_of(w.setpoint)} | noise {ns}"].append(w)
                fx[bin_of(w.setpoint)].append((w.features(), ns))
    trim: Dict[str, Any] = {}
    for b, items in sorted(fx.items()):
        X = np.vstack([f for f, _ in items])
        med = np.median(X, axis=0)
        mad = np.median(np.abs(X - med), axis=0) * 1.4826 + 1e-9
        kept = np.all(np.abs(X - med) < 4.0 * mad, axis=1)                 # the rule in BaselineDetector._fit_bin
        keep_ok = bool(kept.sum() >= 30)
        by: Dict[str, List[int]] = collections.defaultdict(lambda: [0, 0])
        for k_, (_, ns) in zip(kept, items):
            by[str(ns)][0] += 1
            by[str(ns)][1] += int(not k_)
        trim[str(b)] = {"steady_fit_windows": len(items), "removed_by_4_MAD_trim": int((~kept).sum()), "trim_applied": keep_ok,
                        "by_noise_scale": {k_: {"windows": v[0], "removed": v[1]} for k_, v in sorted(by.items())},
                        "fitted_bin_n_train": det.bins[b].n if b in det.bins else None}
    fit_stats = {k: {"fit_windows": len(v), "vhf_mean": r(np.mean([w.vhf for w in v]), 5), "vhf_std": r(np.std([w.vhf for w in v]), 5),
                     "vib_rms_mean": r(np.mean([w.vib_rms for w in v]), 5), "vib_rms_std": r(np.std([w.vib_rms for w in v]), 5)} for k, v in sorted(fitw.items())}
    return {"outlier_trim_by_bin": trim, "steady_fit_windows_and_vhf_by_bin_and_noise": fit_stats,
            "train_experiments_by_setpoint_bin_and_noise_scale": {str(b): {str(k): v for k, v in c.items()} for b, c in sorted(contrib.items())},
            "min_train_windows_per_bin_rule": 30, "percentile_rule": "99.5th percentile of the training Mahalanobis scores x 1.5",
            "covariance_shrinkage": 0.1}


# ----------------------------------------------------------------------------------------------- 4. fault-specific, events, unscored windows
def fault_analysis(D: Dict[str, Any], F: Dict[str, Any], test_ids: List[str]) -> Dict[str, Any]:
    det, tt, hm = F["_det"], F["_tt"], F["_hm"]
    sr = score_run(det, tt, D, test_ids)
    p1 = se.run_models({e: D["rows"][e] for e in test_ids}, det, tt, hm)
    # events per kind and why missed
    ev_rows = []
    for eid in test_ids:
        gt = D["lab"].get(eid, {})
        t = p1[eid]["t"]
        duration = max(gt) if gt else t[-1]
        for ev in se._events(t, gt, duration):
            lo_t, hi_t = ev["onset"], ev["end"] + se.GRACE_S
            cand = [e for e in p1[eid]["episodes"] if lo_t <= t[e.confirm] <= hi_t]
            recs = sr[eid]
            post = [q for q in recs if q["t"] >= lo_t and q["t"] <= ev["end"]]
            scored_post = sum(1 for q in post if q["scored"])
            reasons = collections.Counter(q["status"] for q in post if not q["scored"])
            sc_ev = D["scen"][eid]
            sensor = next((f.get("sensor") for f in sc_ev["faults"] if f["kind"] in ev["kinds"]), None)
            ev_rows.append({"eid": eid, "kinds": ev["kinds"], "detected": bool(cand), "onset": lo_t, "end": ev["end"], "setpoint": sc_ev["stages"][0].get("rpm"),
                            "sev": sc_ev["faults"][0]["severity"] if sc_ev["faults"] else None, "sensor": sensor, "windows_in_event": len(post), "scored_in_event": scored_post,
                            "unscored_reasons": dict(reasons), "latency": (t[cand[0].confirm] - lo_t) if cand else None})
    per_kind: Dict[str, Any] = {}
    for e in ev_rows:
        k = ",".join(e["kinds"])
        c = per_kind.setdefault(k, {"events": 0, "detected": 0, "events_with_zero_scored_windows": 0, "events_with_under_half_scored": 0})
        c["events"] += 1
        c["detected"] += int(e["detected"])
        c["events_with_zero_scored_windows"] += int(e["scored_in_event"] == 0)
        c["events_with_under_half_scored"] += int(e["windows_in_event"] > 0 and e["scored_in_event"] < 0.5 * e["windows_in_event"])
    missed = [e for e in ev_rows if not e["detected"]]
    miss_split = {"missed": len(missed), "missed_with_zero_scored_windows_during_event": sum(1 for e in missed if e["scored_in_event"] == 0),
                  "missed_with_some_scored_windows": sum(1 for e in missed if e["scored_in_event"] > 0)}
    # unscored windows, test split, by reason and by fault state
    cnt = collections.Counter()
    for eid in test_ids:
        gt = D["lab"].get(eid, {})
        for q in sr[eid]:
            g = gt.get(round(q["t"], 3), {})
            state = "fault_active" if g.get("obs") else ("link" if g.get("link") else "no_fault")
            cnt[(state, "scored" if q["scored"] else q["status"])] += 1
    per_sensor = collections.defaultdict(lambda: [0, 0])
    for e in ev_rows:
        if "sensor_drift" in e["kinds"]:
            per_sensor[e["sensor"]][1] += 1
            per_sensor[e["sensor"]][0] += int(e["detected"])
    return {"events": ev_rows, "per_kind": per_kind, "miss_split": miss_split,
            "test_windows_by_fault_state_and_scoring": {f"{a}|{b}": n for (a, b), n in sorted(cnt.items())},
            "sensor_drift_events_by_sensor_detected_of_total": {k: v for k, v in per_sensor.items()},
            "episode_totals": {"episodes": sum(len(p1[e]["episodes"]) for e in test_ids)}}


# ----------------------------------------------------------------------------------------------- 5. leakage
def leakage_checks(D: Dict[str, Any], dpath: Path) -> Dict[str, Any]:
    man = D["man"]
    sp = {k: set(v) for k, v in man["splits"].items()}
    seeds = {e["experiment_id"]: e["seed"] for e in man["experiments"]}
    out: Dict[str, Any] = {"splits_pairwise_disjoint": all(not (sp[a] & sp[b]) for a in sp for b in sp if a < b),
                           "split_sizes": {k: len(v) for k, v in sp.items()},
                           "split_unit": man["split_unit"], "seeds_all_distinct": len(set(seeds.values())) == len(seeds),
                           "train_test_seed_overlap": len({seeds[e] for e in sp["train"]} & {seeds[e] for e in sp["test"]}),
                           "stratified_class_counts": man["class_counts"]}
    header = open(dpath / "telemetry.csv", encoding="utf-8").readline().strip().split(",")
    label_cols = set(man["label_columns"]) - {"t"}
    out["telemetry_header_has_label_or_split_columns"] = sorted(set(header) & (label_cols | {"split", "class", "hypothesis", "fault_kinds", "scenario_id"}))
    import inspect
    src = inspect.getsource(se.row_to_window)
    out["row_to_window_reads_only_telemetry_keys"] = sorted(set(__import__("re").findall(r'f\("([a-z_0-9]+)"', src)) | set(__import__("re").findall(r'r\.get\("([a-z_0-9]+)"', src)))
    # instrumented run: order of file reads and which experiment ids each phase touches
    calls: List[Any] = []
    orig_rt, orig_rl, orig_gr = ds.read_telemetry, ds.read_labels, se.group_rows

    def rt(p: Any) -> Any:
        calls.append(("read_telemetry",))
        return orig_rt(p)

    def rl(p: Any) -> Any:
        calls.append(("read_labels",))
        return orig_rl(p)

    def gr(tel: Any, ids: Any) -> Any:
        calls.append(("group_rows", tuple(sorted(ids))))
        return orig_gr(tel, ids)

    ds.read_telemetry, ds.read_labels, se.group_rows = rt, rl, gr
    orig_run_models = se.run_models

    def run_models_probe(rows_by_exp: Any, *a: Any, **k: Any) -> Any:
        calls.append(("run_models", tuple(sorted(rows_by_exp))))
        return orig_run_models(rows_by_exp, *a, **k)

    se.run_models = run_models_probe
    try:
        det, tt, hm, info = se.fit_from_dataset(dpath, man)
        fit_calls = list(calls)
        calls.clear()
        models = {"det": det, "tt": tt, "hm": hm, "pred": __import__("copy").deepcopy(se.deployed_models()["pred"]), "info": info}
        se.evaluate_dataset(dpath, "engine_fitted", models=models, split="test")
        eval_calls = list(calls)
    finally:
        ds.read_telemetry, ds.read_labels, se.group_rows, se.run_models = orig_rt, orig_rl, orig_gr, orig_run_models
    test = set(sp["test"])
    fit_ids = set().union(*[set(c[1]) for c in fit_calls if c[0] == "group_rows"]) if fit_calls else set()
    run_ids = set().union(*[set(c[1]) for c in eval_calls if c[0] == "run_models"])
    seq = [c[0] for c in eval_calls]
    out["fit_from_dataset_reads_experiments_of"] = {"train": len(fit_ids & sp["train"]), "val": len(fit_ids & sp["val"]), "test": len(fit_ids & test)}
    out["fit_label_rows_kept_for_ids_outside_train_val"] = 0 if fit_ids <= (sp["train"] | sp["val"]) else None
    out["evaluate_dataset_run_models_experiments_are_exactly_the_test_split"] = (run_ids == test)
    out["evaluate_dataset_call_order"] = seq
    out["labels_read_after_run_models"] = seq.index("read_labels") > seq.index("run_models") if "read_labels" in seq and "run_models" in seq else None
    out["note_val_split"] = "the validation split IS read by the fit (temperature calibration and forecaster interval half-widths); the test split is not"
    return out


# ----------------------------------------------------------------------------------------------- 6. preprocessing consistency
def preprocessing_checks(D: Dict[str, Any], compat: Dict[str, Any]) -> Dict[str, Any]:
    cw = compat["windows"][0]
    bench_cols = list(D["man"]["feature_columns"])
    ws = [se.row_to_window(x) for e in list(D["rows"])[:20] for x in D["rows"][e]]
    # relative rounding of the 6-decimal CSV for the small features
    q: Dict[str, Any] = {}
    for f in ("vib_rms", "v1x", "v2x", "v3x", "vhf", "current", "voltage", "power"):
        v = np.abs(np.array([getattr(w, f) for w in ws], float))
        v = v[np.isfinite(v) & (v > 0)]
        q[f] = {"median": r(np.median(v), 6), "p1": r(np.percentile(v, 1), 6), "max_relative_rounding_error_at_p1": r(0.5e-6 / np.percentile(v, 1), 6)}
    return {"window_seconds_compat": 1.0, "window_seconds_bench": D["man"]["sampling"]["window_s"],
            "detector_feature_vector": list(FEATURES), "feature_definition_shared": "Window.features() for both engines (same code path)",
            "i_per_krpm": "current / max(rpm, 1) * 1000 for both engines", "thermal_resid": "set by ThermalTracker.update on both; tracker reset to the measured housing at the start of every experiment/sequence",
            "csv_round_trip": q, "feature_columns_in_csv": bench_cols,
            "not_in_csv_so_default_on_reload": [c for c in ("vib_crest", "vib_dom_freq", "sound_dbfs") if c not in bench_cols],
            "detector_uses_these_window_fields": ["vib_rms", "v1x", "v2x", "v3x", "vhf", "current", "rpm", "duty", "thermal_resid(housing, ambient)", "voltage", "power"],
            "detector_does_not_use": ["vib_crest", "vib_dom_freq", "sound_dbfs", "sound_valid", "rpm_measurement_noise"]}


def reachability(D: Dict[str, Any]) -> Dict[str, Any]:
    """Healthy experiments only: how much of each setpoint bin passes the detector's steady gate (|rpm - setpoint| < 3 % of setpoint)."""
    agg: Dict[int, List[float]] = collections.defaultdict(lambda: [0, 0, 0, 0.0, 0.0])
    for eid, c in D["cls"].items():
        if c != "healthy":
            continue
        sp = D["scen"][eid]["stages"][0]["rpm"]
        ws = windows_of(D["rows"][eid])
        a = agg[bin_of(sp)]
        a[0] += 1
        a[1] += sum(1 for w in ws if BaselineDetector.steady(w))
        a[2] += len(ws)
        late = [w.rpm for w in ws if w.t >= 100 and np.isfinite(w.rpm)]
        a[3] += float(np.mean(late)) / sp
        a[4] = max(a[4], max(w.rpm for w in ws if np.isfinite(w.rpm)))
    return {str(b): {"healthy_experiments": int(a[0]), "steady_window_fraction": r(a[1] / a[2], 3), "mean_rpm_over_setpoint_t_ge_100s": r(a[3] / a[0], 3),
                     "max_rpm_seen": r(a[4], 1)} for b, a in sorted(agg.items())}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", required=True, help="a dataset directory simds_xxxxxxxxxxxx (read only)")
    ap.add_argument("--out", help="write the JSON here")
    a = ap.parse_args()
    dpath = Path(a.dataset)
    t0 = time.time()
    D = load(dpath)
    man = D["man"]
    meta = {"dataset_id": man["dataset_id"], "engine": man["engine"], "n_experiments": len(man["experiments"]), "spec": man["spec"],
            "engine_version_in_this_tree": ENGINE_VERSION, "labelled": "SIMULATION PERFORMANCE - not physical validation"}
    test_ids = man["splits"]["test"]
    compat = compat_training_windows()
    healthy_ids = [e for e, c in D["cls"].items() if c == "healthy"]
    bench_healthy = [w for e in healthy_ids for w in windows_of(D["rows"][e])]
    # bench healthy windows need a thermal residual: the dataset-fitted tracker (as the engine_fitted mode uses), and the deployed tracker (as_deployed)
    F = fitted_analysis(D, dpath)
    det_f, tt_f = F["_det"], F["_tt"]
    dep = se.deployed_models()
    bench_for_dom = []
    for e in healthy_ids:
        ws = windows_of(D["rows"][e])
        dep["tt"].reset(ws[0].housing)
        for w in ws:
            dep["tt"].update(w)
        bench_for_dom += ws
    result: Dict[str, Any] = {"meta": meta,
                              "domain_mismatch_deployed_tracker_on_bench": domain_table(compat["windows"], bench_for_dom),
                              "as_deployed": deployed_analysis(D, test_ids, compat),
                              "engine_fitted": {k: v for k, v in F.items() if not k.startswith("_")},
                              "faults": fault_analysis(D, F, test_ids),
                              "leakage": leakage_checks(D, dpath),
                              "preprocessing": preprocessing_checks(D, compat), "reachability_of_setpoints_healthy": reachability(D)}
    result["meta"]["analysis_wall_s"] = round(time.time() - t0, 1)
    text = json.dumps(result, indent=1, default=lambda o: float(o) if isinstance(o, (np.floating, np.integer)) else str(o))
    if a.out:
        Path(a.out).write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
