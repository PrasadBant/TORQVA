"""Evaluation of the EXISTING detection / hypothesis / forecast models on generated bench_12v simulation datasets.

SIMULATION PERFORMANCE - NOT physical validation. Every number here is computed from a simulated dataset; none says anything about the real rig.

Two modes, never mixed:
  as_deployed    the live model set from analysis.evaluation.build_models() (fitted on the compat_24v engine) applied UNCHANGED: a transfer test.
  engine_fitted  the SAME classes (AdaptiveBaselineDetector, ThermalTracker, HypothesisModel) re-fitted by `fit_engine_models` on fresh bench_12v runs
                 whose seeds come from the dataset's TRAIN split (never test or val seeds). It never replaces a live model. The forecaster keeps its
                 deployed structure; only its thermal tracker and its conformal interval half-widths are re-fitted (validation split).

Leakage rule. The pipeline has two phases. Phase 1 (`run_models`, `forecast_origins`) receives ONLY telemetry rows and turns them into Window objects;
labels.csv is not opened until phase 2 (`score_*`), which compares the phase-1 outputs with ground truth. Tests assert this by inspecting every call.
"""
from __future__ import annotations

import copy
import json
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from torqva.analysis.detection import ThermalTracker
from torqva.analysis.hypotheses import HYPS, HypothesisModel, Posterior, calibrate_temperature
from torqva.models.schemas import Hypothesis
from torqva.simulation import datasets as ds
from torqva.simulation import experiments as ex
from torqva.simulation.jobs import Cancelled
from torqva.simulation.sim import Window

LABEL = "SIMULATION PERFORMANCE — not physical validation"
SCHEMA = "torqva.sim.evaluation/1"
CONFIRM_RUN = 5            # same as analysis.evaluation.CFG["confirm_run"]
CLEAR_RUN = 10             # consecutive scored non-flagged windows that mean "back to normal"
GRACE_S = 10               # windows this soon after a fault was last active are excluded from healthy-window statistics
MERGE_GAP_S = 10           # fault activity separated by less than this belongs to one event
CLASSIFY_WINDOW_S = 45     # the hypothesis decision uses the flagged windows in the first 45 s of an alarm episode
MIN_Z = 8                  # fewer flagged windows than this: no decision (the rule in analysis.evaluation.eval_hypotheses)
FORECAST_H = 30
FORECAST_STEP = 30
SIGNALS = ("rpm", "vib_rms", "current", "housing")


# ============================================================================================ pure metric helpers
def prf(tp: int, fp: int, fn: int, tn: int) -> Dict[str, Optional[float]]:
    """Precision, recall, F1, FPR, FNR from counts. A ratio with an empty denominator is None, never 0 or 1."""
    def r(a: float, b: float) -> Optional[float]:
        return float(a / b) if b else None
    pr, rc = r(tp, tp + fp), r(tp, tp + fn)
    f1 = (2 * pr * rc / (pr + rc)) if pr is not None and rc is not None and (pr + rc) > 0 else (0.0 if pr is not None and rc is not None else None)
    return {"tp": int(tp), "fp": int(fp), "fn": int(fn), "tn": int(tn), "precision": pr, "recall": rc, "f1": f1,
            "fpr": r(fp, fp + tn), "fnr": r(fn, fn + tp)}


def first_confirmed(flags: Sequence[Optional[bool]], n: int = CONFIRM_RUN) -> Optional[int]:
    """Index of the window that COMPLETES the first run of `n` consecutive flagged windows (None and False break a run), or None.
    The run starts at the returned index minus n plus 1 (the convention of analysis.evaluation._first_run, which returns that start)."""
    run = 0
    for i, f in enumerate(flags):
        run = run + 1 if f else 0
        if run >= n:
            return i
    return None


@dataclass
class Episode:
    start: int                 # index of the first flagged window of the confirming run
    confirm: int               # index of the window that confirmed the alarm
    last_flag: int             # index of the last flagged window before it cleared (or the last window)
    normal: Optional[int]      # index of the window that completed the "back to normal" run (None: never cleared)


def episodes_from_flags(flags: Sequence[Optional[bool]], n_confirm: int = CONFIRM_RUN, n_clear: int = CLEAR_RUN) -> List[Episode]:
    """Alarm episodes. Confirmed by `n_confirm` consecutive flagged windows; cleared by `n_clear` consecutive scored, unflagged windows.
    A window that was not scored (None) neither confirms nor clears."""
    out: List[Episode] = []
    run = run_start = clear = 0
    cur: Optional[Episode] = None
    for i, f in enumerate(flags):
        if cur is None:
            if f:
                if run == 0:
                    run_start = i
                run += 1
                if run >= n_confirm:
                    cur = Episode(run_start, i, i, None)
                    clear = 0
            else:
                run = 0
        else:
            if f:
                cur.last_flag = i
                clear = 0
            elif f is False:
                clear += 1
                if clear >= n_clear:
                    cur.normal = i
                    out.append(cur)
                    cur, run = None, 0
    if cur is not None:
        out.append(cur)
    return out


def regression_metrics(y: np.ndarray, mean: np.ndarray, lo: Optional[np.ndarray] = None, hi: Optional[np.ndarray] = None) -> Dict[str, Any]:
    """MAE, RMSE and (when lo/hi are given) interval coverage over the finite points of y."""
    y, mean = np.asarray(y, float), np.asarray(mean, float)
    ok = np.isfinite(y) & np.isfinite(mean)
    n = int(ok.sum())
    if n == 0:
        return {"n": 0, "mae": None, "rmse": None, "coverage": None}
    e = y[ok] - mean[ok]
    out = {"n": n, "mae": float(np.mean(np.abs(e))), "rmse": float(np.sqrt(np.mean(e ** 2))), "coverage": None}
    if lo is not None and hi is not None:
        lo, hi = np.asarray(lo, float), np.asarray(hi, float)
        okc = ok & np.isfinite(lo) & np.isfinite(hi)
        if okc.any():
            out["coverage"] = float(np.mean((y[okc] >= lo[okc]) & (y[okc] <= hi[okc])))
            out["coverage_n"] = int(okc.sum())
    return out


def _dist(xs: Sequence[float]) -> Dict[str, Any]:
    if not len(xs):
        return {"n": 0, "median": None, "mean": None, "p90": None}
    a = np.asarray(xs, float)
    return {"n": int(a.size), "median": float(np.median(a)), "mean": float(a.mean()), "p90": float(np.percentile(a, 90))}


def row_to_window(r: Dict[str, Any]) -> Window:
    """Rebuild a Window from a TELEMETRY row. Missing values become NaN (the detector treats a non-finite feature as invalid input)."""
    def f(k: str, d: float = float("nan")) -> float:
        v = r.get(k)
        return float(v) if v is not None else d
    return Window(t=f("t"), rpm=f("rpm"), setpoint=f("setpoint", 0.0), driven=bool(r.get("driven")), duty=f("duty"), voltage=f("voltage"),
                  current=f("current"), power=f("power"), housing=f("housing"), ambient=f("ambient", 22.0), vib_rms=f("vib_rms"), v1x=f("v1x"),
                  v2x=f("v2x"), v3x=f("v3x"), vhf=f("vhf"), valid=bool(r.get("valid", True)),
                  vib_crest=f("vib_crest", 1.0), vib_dom_freq=f("vib_dom_freq", 0.0), sound_dbfs=f("sound_dbfs", -72.0),
                  sound_valid=bool(r.get("sound_valid", True)))


# ============================================================================================ model fitting (engine_fitted)
def fit_engine_models(*, seed: int = 0, budget: str = "small", cancel: Optional[threading.Event] = None,
                      progress: Optional[Callable[[float, str], None]] = None, hypotheses: bool = True,
                      seeds: Optional[Sequence[int]] = None, speeds: Optional[Sequence[float]] = None,
                      loads: Optional[Sequence[float]] = None) -> Tuple[Any, Any, Optional[HypothesisModel], Dict[str, Any]]:
    """Fit the EXISTING AdaptiveBaselineDetector, ThermalTracker and HypothesisModel on bench_12v runs, the way build_models() does for compat_24v.

    healthy baseline: one continuous run, `seed`-derived, stepping through several speeds (90 s each), detector and thermal tracker fitted on it.
    hypotheses=False: baseline and thermal only (hm is None); this is the fast path.
    hypotheses=True: additionally mapped-fault runs (every Hypothesis, several severities and speeds) give the signed z-score signatures.
    `seeds` (optional) replaces `seed`: the run seeds are drawn from it in order (the evaluation passes the dataset's TRAIN-split seeds).
    `speeds` (optional) replaces the default healthy speeds (the evaluation passes anchors spanning the TRAIN-split setpoints, so every operating-point bin
    the data visits has a baseline).
    Deterministic for a given seed(s) and budget. Never writes to disk. Returns (det, tt, hm, info); `info` states exactly what was fitted on.
    """
    if budget not in ("small", "full"):
        raise ValueError("budget must be 'small' or 'full'")
    from torqva.research.c1_robust import AdaptiveBaselineDetector
    t0 = time.perf_counter()
    pool = [int(s) for s in seeds] if seeds else [int(seed) + 17 * k for k in range(64)]
    pool_i = [0]

    def next_seed() -> int:
        s = pool[pool_i[0] % len(pool)]
        pool_i[0] += 1
        return s

    def chk() -> None:
        if cancel is not None and cancel.is_set():
            raise Cancelled()

    speeds = tuple(int(round(x)) for x in speeds) if speeds else ((900, 1200, 1500, 1800, 2100) if budget == "full" else (900, 1300, 1700, 2100))
    hold = 150 if budget == "full" else 120
    # A coast-down segment after every second speed: ThermalTracker fits dT/dt = a*I^2 - b*(T - Ta) and needs to SEE the cooling term
    # (measured on bench_12v: without a coast segment the regression returns a negative b and the tracker stays unfitted).
    loads = tuple(float(x) for x in loads) if loads else (0.0,)
    plan: List[Tuple[Optional[int], int, float]] = []
    for k, sp in enumerate(speeds):
        for ld in loads:                                              # every speed is held under every load, so the baseline spans the load range
            plan.append((sp, hold // len(loads), ld))
        if k % 2 == 1 or k == len(speeds) - 1:
            plan.append((None, hold, 0.0))
    det, tt = AdaptiveBaselineDetector(), ThermalTracker()
    sim = ex.new_engine(next_seed())
    data: List[Window] = []
    for k, (sp, secs, ld) in enumerate(plan):
        chk()
        sim.set_load_torque(ld)
        if sp is None:
            sim.stop()
        else:
            sim.set_setpoint(sp)
        data += sim.run(secs)
        if progress:
            progress(0.3 * (k + 1) / len(plan) if hypotheses else (k + 1) / len(plan), f"healthy baseline {sp if sp else 'coast'}")
    tt_ok = tt.fit(data)
    tt.reset(data[0].housing)
    for w in data:
        tt.update(w)
    det.fit(data)
    info: Dict[str, Any] = {
        "engine": "bench_12v", "budget": budget, "healthy": {"speeds_rpm": list(speeds), "seconds_per_speed": hold, "loads_nm": list(loads),
                                                              "coast_segments": sum(1 for sp, _, _ in plan if sp is None),
                                                              "seconds_simulated": sum(n for _, n, _ in plan), "windows": len(data)},
        "thermal_tracker_fitted": bool(tt_ok), "detector_bins": {str(b): n for b, n in det.coverage().items()},
        "seeds_used": pool[:max(1, pool_i[0])], "hypotheses_fitted": False, "fitted_on": "simulation only (bench_12v); never on a physical rig"}
    hm: Optional[HypothesisModel] = None
    if hypotheses:
        sevs = (0.3, 0.6, 0.9) if budget == "full" else (0.4, 0.8)
        sps = (1200, 1800) if budget == "full" else (1500,)
        post_s = 60 if budget == "full" else 40
        cool_s = 400 if budget == "full" else 150
        samples: Dict[Hypothesis, List[np.ndarray]] = {h: [] for h in HYPS}
        total = len(HYPS) * len(sevs) * len(sps)
        done = 0
        sim_s = 0
        for h in HYPS:
            for sev in sevs:
                for sp in sps:
                    chk()
                    s = ex.new_engine(next_seed())
                    s.set_setpoint(sp)
                    pre = 60
                    post = cool_s if h == Hypothesis.COOLING_FAILURE else post_s
                    s.run(pre)
                    if h == Hypothesis.SENSOR_FAULT:
                        # inject() maps sensor_fault to a FROZEN sensor, which is invisible at steady state; fit the signature on drifting and dropped-out sensors
                        from torqva.simulation.faults import FaultSpec
                        kind, sens = _SENSOR_FIT_CYCLE[done % len(_SENSOR_FIT_CYCLE)]
                        s.add_fault(FaultSpec(kind=kind, severity=sev, start_s=float(s.t), sensor=sens))
                    else:
                        s.inject(h, sev)
                    ws = s.run(post)
                    sim_s += pre + post
                    tt.reset(ws[0].housing)
                    zs = []
                    for w in ws:
                        tt.update(w)
                        sc = det.score(w)
                        if sc.z is not None and sc.anomalous:
                            zs.append(sc.z)
                    samples[h] += zs[-20:]
                    done += 1
                    if progress:
                        progress(0.3 + 0.7 * done / total, f"{h.value} sev {sev} {sp} rpm")
        hm = HypothesisModel()
        hm.fit(samples)
        info.update(hypotheses_fitted=True, hypothesis_runs={"hypotheses": [h.value for h in HYPS], "severities": list(sevs), "speeds_rpm": list(sps),
                                                              "seconds_simulated": sim_s, "z_samples": {h.value: len(v) for h, v in samples.items()}},
                    hypotheses_without_enough_samples=[h.value for h, v in samples.items() if len(v) < 5])
    info["wall_s"] = round(time.perf_counter() - t0, 2)
    return det, tt, hm, info


def fit_from_dataset(d: Path, manifest: Dict[str, Any], *, cancel: Optional[threading.Event] = None,
                     progress: Optional[Callable[[float, str], None]] = None) -> Tuple[Any, Any, HypothesisModel, Dict[str, Any]]:
    """Fit the EXISTING detector / thermal tracker / hypothesis model on the TRAIN split of a dataset (labels are used here, for fitting only).
    healthy windows  = every window of a healthy train experiment and the pre-onset windows of faulty ones (no fault has been active yet);
    thermal tracker  = one regression pooled over the healthy sequences (ThermalTracker's own lag-10 least squares, per sequence);
    hypotheses       = the flagged-window z vectors of train events that have exactly ONE mapped hypothesis and no unmapped kind (last 20 per event);
    temperature      = calibrate_temperature on the VALIDATION split's events. The test split is never read."""
    from torqva.research.c1_robust import AdaptiveBaselineDetector
    from torqva.analysis.detection import ThermalTracker
    train, val = manifest["splits"]["train"], manifest["splits"].get("val", [])
    rows = group_rows(ds.read_telemetry(d), list(train) + list(val))
    labels = _label_index([r for r in ds.read_labels(d) if r["experiment_id"] in set(train) | set(val)])
    chk = lambda: (_ for _ in ()).throw(Cancelled()) if (cancel is not None and cancel.is_set()) else None
    seqs: List[List[Window]] = []
    for eid in train:
        chk()
        gt = labels.get(eid, {})
        ws = [row_to_window(r) for r in rows[eid]]
        last_active, keep = -1e9, []
        for w in ws:
            g = gt.get(round(w.t, 3), {})
            if g.get("obs"):
                last_active = w.t
            if not g.get("obs") and not g.get("link") and last_active < 0:        # no fault yet: the whole healthy experiment or the pre-onset part
                keep.append(w)
        if len(keep) >= 60:
            seqs.append(keep)
    tt = ThermalTracker()
    X, y = [], []
    for ws in seqs:
        T = np.array([w.housing for w in ws]); Ta = np.array([w.ambient for w in ws]); I2 = np.array([w.current ** 2 for w in ws])
        lag = 10
        if len(ws) > lag + 20 and np.isfinite(T).all() and np.isfinite(I2).all():
            y.append((T[lag:] - T[:-lag]) / lag)
            X.append(np.column_stack([I2[:-lag], -(T[:-lag] - Ta[:-lag])]))
    tt_ok = False
    if X:
        coef, *_ = np.linalg.lstsq(np.vstack(X), np.concatenate(y), rcond=None)
        if coef[0] > 0 and coef[1] > 0:                              # the acceptance rule of ThermalTracker.fit
            tt.a, tt.b = float(coef[0]), float(coef[1])
            tt_ok = True
    healthy: List[Window] = []
    for ws in seqs:
        tt.reset(ws[0].housing)
        for w in ws:
            tt.update(w)
        healthy += ws
    det = AdaptiveBaselineDetector()
    det.fit(healthy)

    def events(ids: Sequence[str]) -> List[Tuple[str, List[np.ndarray]]]:
        out = []
        for eid in ids:
            chk()
            gt = labels.get(eid, {})
            evs = _events(sorted(gt), gt, max(gt) if gt else 0.0)
            ev = next((e for e in evs if len(e["hyps"]) == 1 and not e["unmapped"]), None) if len(evs) == 1 else None
            if ev is None:
                continue
            ws = [row_to_window(r) for r in rows[eid]]
            tt.reset(ws[0].housing if np.isfinite(ws[0].housing) else 22.0)
            zs = []
            for w in ws:
                if np.isfinite(w.housing) and np.isfinite(w.current):
                    tt.update(w)
                sc = det.score(w)
                if ev["onset"] <= w.t <= ev["end"] and sc.z is not None and sc.anomalous:
                    zs.append(sc.z)
            out.append((ev["hyps"][0], zs))
        return out

    samples: Dict[Hypothesis, List[np.ndarray]] = {h: [] for h in HYPS}
    n_events = 0
    for hv, zs in events(train):
        samples[Hypothesis(hv)] += zs[-20:]
        n_events += 1
    hm = HypothesisModel()
    hm.fit(samples)
    cal = {"validation_cases": 0}
    vcases = [(zs[-15:], Hypothesis(hv)) for hv, zs in events(val) if len(zs) >= MIN_Z]
    if len(vcases) >= 3 and hm.mu:
        cal = {**calibrate_temperature(hm, vcases), "validation_cases": len(vcases)}
    info = {"engine": "bench_12v", "fit_source": "train split of the dataset", "train_experiments": len(train), "healthy_sequences": len(seqs),
            "healthy_windows": len(healthy), "thermal_tracker_fitted": tt_ok, "detector_bins": {str(b): n for b, n in det.coverage().items()},
            "hypotheses_fitted": True, "hypothesis_train_events": n_events, "z_samples": {h.value: len(v) for h, v in samples.items()},
            "hypotheses_without_enough_samples": [h.value for h, v in samples.items() if len(v) < 5], "temperature_calibration": cal,
            "fitted_on": "simulation only (bench_12v); never on a physical rig"}
    return det, tt, hm, info


_SENSOR_FIT_CYCLE = (("sensor_drift", "adxl345"), ("sensor_drift", "ds18b20"), ("sensor_dropout", "adxl345"), ("sensor_drift", "ina219"),
                     ("sensor_drift", "hall"), ("sensor_dropout", "ds18b20"))
_DEPLOYED: Dict[str, Any] = {}
_DEPLOYED_LOCK = threading.Lock()


def deployed_models() -> Dict[str, Any]:
    """The live model set: analysis.evaluation.build_models() (compat_24v-fitted). Built once per process and cached in memory (slow: minutes)."""
    with _DEPLOYED_LOCK:
        if not _DEPLOYED:
            from torqva.analysis.evaluation import build_models
            det, tt, hm, dm, pred, sizes = build_models("noise_aware")
            _DEPLOYED.update(det=det, tt=tt, hm=hm, pred=pred, info={"fitted_on": "compat_24v engine (analysis.evaluation.build_models)", **sizes,
                                                                    "detector_version": det.version, "hypothesis_version": hm.version})
        return dict(_DEPLOYED)


# ============================================================================================ phase 1: models see telemetry only
def group_rows(telemetry: Sequence[Dict[str, Any]], ids: Sequence[str]) -> Dict[str, List[Dict[str, Any]]]:
    want = set(ids)
    out: Dict[str, List[Dict[str, Any]]] = {i: [] for i in ids}
    for r in telemetry:
        if r["experiment_id"] in want:
            out[r["experiment_id"]].append(r)
    return out


def run_models(rows_by_exp: Dict[str, List[Dict[str, Any]]], det: Any, tt: Any, hm: Optional[HypothesisModel], *,
               cancel: Optional[threading.Event] = None) -> Dict[str, Dict[str, Any]]:
    """Phase 1 detection and hypothesis decisions. Input is TELEMETRY rows only. Output per experiment:
    {t, flags (True/False/None=not scored), episodes, decisions} where decisions[i] is the hypothesis posterior of episode i (or None)."""
    out: Dict[str, Dict[str, Any]] = {}
    for eid, rows in rows_by_exp.items():
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        ws = [row_to_window(r) for r in rows]
        flags: List[Optional[bool]] = []
        zs: List[Optional[np.ndarray]] = []
        if ws:
            tt.reset(ws[0].housing if np.isfinite(ws[0].housing) else 22.0)
        for w in ws:
            if np.isfinite(w.housing) and np.isfinite(w.current):
                tt.update(w)
            sc = det.score(w)
            scored = sc.value is not None and sc.threshold is not None
            flags.append(bool(sc.anomalous) if scored else None)
            zs.append(sc.z if scored else None)
        eps = episodes_from_flags(flags)
        decisions: List[Optional[Dict[str, Any]]] = []
        for e in eps:
            if hm is None:
                decisions.append(None)
                continue
            end_t = ws[e.start].t + CLASSIFY_WINDOW_S
            z = [zs[i] for i in range(e.start, (e.normal if e.normal is not None else len(ws)))
                 if ws[i].t <= end_t and flags[i] and zs[i] is not None][-15:]
            if len(z) < MIN_Z:
                decisions.append({"decided": False, "n_z": len(z)})
                continue
            p = hm.posterior(z)
            decisions.append({"decided": True, "n_z": len(z), "top": p.top.value, "top_p": float(p.top_p), "label": p.label(),
                              "ranked": [h.value for h, _ in p.ranked()[:2]]})
        out[eid] = {"t": [w.t for w in ws], "flags": flags, "episodes": eps, "decisions": decisions}
    return out


def forecast_origins(rows_by_exp: Dict[str, List[Dict[str, Any]]], det: Any, tt: Any, hm: Optional[HypothesisModel], pred: Any, *,
                     horizon: int = FORECAST_H, step: int = FORECAST_STEP, cancel: Optional[threading.Event] = None) -> List[Dict[str, Any]]:
    """Phase 1 forecasts from TELEMETRY only: CONTINUE_MONITORING predictions at steady origins, with the persistence baseline, compared with the
    windows that really followed. An origin is used only when the setpoint is constant and every window of the horizon is valid and driven."""
    from torqva.analysis.prediction import StateSummary, persistence_prediction
    out: List[Dict[str, Any]] = []
    for eid, rows in rows_by_exp.items():
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        ws = [row_to_window(r) for r in rows]
        if len(ws) < 40 + horizon:
            continue
        tt.reset(ws[0].housing if np.isfinite(ws[0].housing) else 22.0)
        z_hist: List[Optional[np.ndarray]] = []
        for w in ws:
            if np.isfinite(w.housing) and np.isfinite(w.current):
                tt.update(w)
            sc = det.score(w)
            z_hist.append(sc.z if (sc.value is not None and sc.anomalous) else None)
        for i in range(40, len(ws) - horizon, step):
            past, fut = ws[i - 10:i], ws[i:i + horizon]
            sp = past[-1].setpoint
            if sp <= 0 or any((not w.valid) or (not w.driven) or abs(w.setpoint - sp) > 1e-6 for w in past + fut):
                continue
            if any(not np.isfinite([w.rpm, w.vib_rms, w.current, w.housing]).all() for w in past + fut):
                continue
            zs = [z for z in z_hist[max(0, i - 15):i] if z is not None]
            post = hm.posterior(zs) if (hm is not None and zs) else Posterior({h: 1.0 / len(HYPS) for h in HYPS}, 0)
            st = StateSummary.from_windows(past)
            p = pred.predict(post, st, "CONTINUE_MONITORING", 0.0, horizon)
            pers = persistence_prediction(st, horizon)
            rec = {"experiment_id": eid, "t": ws[i].t, "status": getattr(p, "status", "supported")}
            for s in SIGNALS:
                rec[s] = {"y": [float(getattr(w, s)) for w in fut], "mean": np.asarray(p.mean[s], float).tolist(),
                          "lo": np.asarray(p.lo[s], float).tolist(), "hi": np.asarray(p.hi[s], float).tolist(), "persistence": np.asarray(pers[s], float).tolist()}
            out.append(rec)
    return out


# ============================================================================================ phase 2: scoring against ground truth
def _label_index(label_rows: Sequence[Dict[str, Any]]) -> Dict[str, Dict[float, Dict[str, Any]]]:
    idx: Dict[str, Dict[float, Dict[str, Any]]] = {}
    for r in label_rows:
        try:
            faults = json.loads(r.get("active_faults") or "[]")
        except ValueError:
            faults = []
        kinds = [f.get("kind") for f in faults]
        layers = [ex.kind_layer(k) for k in kinds]
        hyps = sorted({ex.kind_hypothesis(k) for k in kinds if ex.kind_hypothesis(k)})
        idx.setdefault(r["experiment_id"], {})[round(float(r["t"]), 3)] = {
            "obs": any(l != "link" for l in layers), "link": any(l == "link" for l in layers), "kinds": [k for k, l in zip(kinds, layers) if l != "link"],
            "hyps": hyps, "unmapped": [k for k, l in zip(kinds, layers) if l != "link" and not ex.kind_hypothesis(k)]}
    return idx


def _events(times: Sequence[float], gt: Dict[float, Dict[str, Any]], duration: float) -> List[Dict[str, Any]]:
    """Fault events from ground truth: contiguous activity of plant/sensor faults, gaps below MERGE_GAP_S merged."""
    ev: List[Dict[str, Any]] = []
    for t in sorted(gt):
        g = gt[t]
        if not g["obs"]:
            continue
        if ev and t - ev[-1]["end"] <= MERGE_GAP_S:
            e = ev[-1]
            e["end"] = t
        else:
            e = {"onset": t, "end": t, "kinds": set(), "hyps": set(), "unmapped": set()}
            ev.append(e)
        e["kinds"].update(g["kinds"]); e["hyps"].update(g["hyps"]); e["unmapped"].update(g["unmapped"])
    for e in ev:
        e["kinds"], e["hyps"], e["unmapped"] = sorted(e["kinds"]), sorted(e["hyps"]), sorted(e["unmapped"])
        e["removed"] = e["end"] < duration - CLEAR_RUN - 60
    return ev


def score_detection(phase1: Dict[str, Dict[str, Any]], label_rows: Sequence[Dict[str, Any]], classes: Dict[str, str]) -> Dict[str, Any]:
    """Phase 2: anomaly detection (window and event level, latency), hypothesis classification and recovery against ground truth."""
    gt_all = _label_index(label_rows)
    w_tp = w_fp = w_fn = w_tn = 0
    unscored_fault = excluded_grace = excluded_link = scored_total = 0
    per_kind: Dict[str, Dict[str, int]] = {}
    ev_total = ev_det = ev_open = 0
    ep_tp = ep_fp = ep_link = 0
    healthy_scored_s = 0.0
    latencies: List[float] = []
    lat_by_kind: Dict[str, List[float]] = {}
    labels_order = [h.value for h in HYPS]
    cols = labels_order + ["abstain", "not_decided", "missed"]
    conf = np.zeros((len(labels_order), len(cols)), dtype=int)
    multi = {"events": 0, "top2_hits": 0, "top1_hits": 0, "decided": 0}
    unmapped_assign: Dict[str, Dict[str, int]] = {}
    unmapped_detect = {"events": 0, "detected": 0}
    rec_eligible = rec_back = 0
    rec_times: List[float] = []
    rec_never = 0
    n_per_class: Dict[str, int] = {}
    for eid, p in phase1.items():
        n_per_class[classes.get(eid, "?")] = n_per_class.get(classes.get(eid, "?"), 0) + 1
        gt = gt_all.get(eid, {})
        t = p["t"]
        if not t:
            continue
        duration = max(gt) if gt else t[-1]
        evs = _events(t, gt, duration)
        last_active = -1e9
        for i, tt_ in enumerate(t):
            g = gt.get(round(tt_, 3))
            f = p["flags"][i]
            if g is None:
                continue
            if g["obs"]:
                last_active = tt_
            if f is None:
                if g["obs"]:
                    unscored_fault += 1
                continue
            scored_total += 1
            if g["obs"]:
                for kd in g["kinds"]:
                    c = per_kind.setdefault(kd, {"scored": 0, "flagged": 0})
                    c["scored"] += 1; c["flagged"] += int(f)
                w_tp += int(f); w_fn += int(not f)
            elif g["link"]:
                excluded_link += 1
            elif tt_ - last_active <= GRACE_S:
                excluded_grace += 1
            else:
                w_fp += int(f); w_tn += int(not f)
                healthy_scored_s += 1.0
        # episodes vs events
        matched = set()
        for ev in evs:
            ev_total += 1
            lo_t, hi_t = ev["onset"], ev["end"] + GRACE_S
            cand, already_open = [], False
            for k, e in enumerate(p["episodes"]):
                nrm_t = t[e.normal] if e.normal is not None else float("inf")
                if lo_t <= t[e.confirm] <= hi_t:
                    cand.append(k)
                elif t[e.confirm] < lo_t and nrm_t >= lo_t:
                    already_open = True                      # confirmed while healthy and still open at onset: a false alarm, not a detection
            if not ev["hyps"]:
                unmapped_detect["events"] += 1
            if not cand:
                ev_open += int(already_open)
                if len(ev["hyps"]) == 1 and not ev["unmapped"]:
                    conf[labels_order.index(ev["hyps"][0]), cols.index("missed")] += 1
                continue
            k = cand[0]
            e = p["episodes"][k]
            matched.update(cand)
            ev_det += 1
            if not ev["hyps"]:
                unmapped_detect["detected"] += 1
            lat = t[e.confirm] - lo_t
            latencies.append(lat)
            for kd in ev["kinds"]:
                lat_by_kind.setdefault(kd, []).append(lat)
            dec = p["decisions"][k] if k < len(p["decisions"]) else None
            if dec is not None:
                if len(ev["hyps"]) == 1 and not ev["unmapped"]:
                    row = labels_order.index(ev["hyps"][0])
                    if not dec["decided"]:
                        conf[row, cols.index("not_decided")] += 1
                    elif dec["label"] != "confident":
                        conf[row, cols.index("abstain")] += 1
                    else:
                        conf[row, cols.index(dec["top"])] += 1
                elif len(ev["hyps"]) >= 2 or (ev["hyps"] and ev["unmapped"]):
                    multi["events"] += 1
                    if dec["decided"]:
                        multi["decided"] += 1
                        multi["top1_hits"] += int(dec["top"] in ev["hyps"])
                        multi["top2_hits"] += int(any(h in ev["hyps"] for h in dec["ranked"]))
                elif not ev["hyps"] and dec["decided"]:
                    for kd in ev["unmapped"]:
                        unmapped_assign.setdefault(kd, {}).setdefault(dec["top"], 0)
                        unmapped_assign[kd][dec["top"]] += 1
            if ev["removed"]:
                rec_eligible += 1
                if e.normal is not None and t[e.normal] >= ev["end"]:
                    rec_back += 1
                    rec_times.append(t[e.normal] - ev["end"])
                elif e.normal is None:
                    rec_never += 1
        for k, e in enumerate(p["episodes"]):
            if k in matched:
                ep_tp += 1
                continue
            g = gt.get(round(t[e.confirm], 3), {})
            if g.get("link") and not g.get("obs"):
                ep_link += 1
            else:
                ep_fp += 1
    # classification aggregates from the confusion matrix (single-hypothesis events only)
    n_cls = int(conf.sum())
    diag = int(sum(conf[i, i] for i in range(len(labels_order))))
    confident = int(conf[:, :len(labels_order)].sum())
    abstain, undec, missed = int(conf[:, cols.index("abstain")].sum()), int(conf[:, cols.index("not_decided")].sum()), int(conf[:, cols.index("missed")].sum())
    per_class_recall = {h: (float(conf[i, i] / conf[i].sum()) if conf[i].sum() else None) for i, h in enumerate(labels_order)}
    ev_rate = prf(ev_det, 0, ev_total - ev_det, 0)
    ep_pr = prf(ep_tp, ep_fp, 0, 0)
    return {
        "n_experiments_by_class": dict(sorted(n_per_class.items())),
        "window_level": {**prf(w_tp, w_fp, w_fn, w_tn), "scored_windows": scored_total, "unscored_fault_windows": unscored_fault,
                         "excluded_link_fault_windows": excluded_link, "excluded_grace_windows": excluded_grace,
                         "definition": "positives = windows with a plant or sensor fault active; negatives = windows with no fault and not within "
                                       f"{GRACE_S} s of one; link-fault windows and the grace period are excluded; only windows the detector scored count"},
        "per_fault_kind_window_recall": {k: {**v, "recall": (v["flagged"] / v["scored"]) if v["scored"] else None} for k, v in sorted(per_kind.items())},
        "event_level": {"events": ev_total, "detected": ev_det, "missed": ev_total - ev_det, "event_recall": ev_rate["recall"], "event_fnr": ev_rate["fnr"],
                        "alarm_episodes": ep_tp + ep_fp, "true_alarm_episodes": ep_tp, "false_alarm_episodes": ep_fp,
                        "alarm_episode_precision": ep_pr["precision"],
                        "alarm_episode_f1": prf(ep_tp, ep_fp, ev_total - ev_det, 0)["f1"],
                        "false_alarm_episodes_per_healthy_hour": (ep_fp / (healthy_scored_s / 3600.0)) if healthy_scored_s > 0 else None,
                        "healthy_scored_hours": healthy_scored_s / 3600.0, "episodes_during_link_faults_only": ep_link,
                        "missed_with_a_false_alarm_already_open_at_onset": ev_open,
                        "detection_only_unmapped_kinds": unmapped_detect,
                        "confirm_run": CONFIRM_RUN},
        "detection_latency_s": {**_dist(latencies), "by_fault_kind": {k: _dist(v) for k, v in sorted(lat_by_kind.items())},
                                "definition": "time of the window that confirmed the first alarm (existing 5-in-a-row rule) minus the fault onset; an alarm confirmed before the onset is a false alarm, not a detection"},
        "classification": {
            "events_scored": n_cls, "scope": "events with exactly one mapped hypothesis and no unmapped fault kind",
            "confusion": {"truth": labels_order, "columns": cols, "matrix": conf.tolist()},
            "confident_decisions": confident, "abstained": abstain, "not_decided": undec, "missed_detection": missed,
            "accuracy_when_confident": (diag / confident) if confident else None,
            "accuracy_all_events": (diag / n_cls) if n_cls else None,
            "abstention_rate": (abstain / n_cls) if n_cls else None, "per_class_recall_confident": per_class_recall,
            "multi_fault_events": multi, "unmapped_kinds_assigned_hypothesis": unmapped_assign,
            "note": "abstained = decided but not 'confident' (ambiguous/unfamiliar/...); not_decided = fewer than 8 flagged windows; both counted apart from errors. "
                    "Fault kinds without a mapped hypothesis are scored for detection only; the hypothesis the model gave them is listed, not scored."},
        "recovery": {"eligible_runs": rec_eligible, "returned_to_normal": rec_back,
                     "fraction_returned": (rec_back / rec_eligible) if rec_eligible else None, "never_cleared": rec_never,
                     "time_to_normal_s": _dist(rec_times),
                     "definition": f"detected events whose fault was removed with >= {CLEAR_RUN + 60} s of run left; normal = {CLEAR_RUN} consecutive scored unflagged windows"},
    }


def score_forecast(origins: Sequence[Dict[str, Any]], label_rows: Sequence[Dict[str, Any]], predictor_calibrated: bool) -> Dict[str, Any]:
    """Phase 2: forecast error and interval coverage, split by whether a plant or sensor fault was active at the origin (from ground truth)."""
    gt_all = _label_index(label_rows)
    groups: Dict[str, List[Dict[str, Any]]] = {"all": [], "healthy_origin": [], "faulty_origin": []}
    for o in origins:
        g = gt_all.get(o["experiment_id"], {}).get(round(o["t"], 3), {})
        groups["all"].append(o)
        groups["faulty_origin" if g.get("obs") else "healthy_origin"].append(o)
    out: Dict[str, Any] = {"forecaster": "analysis.prediction.InterventionPredictor, action CONTINUE_MONITORING, horizon %d s, origins every %d s" %
                           (FORECAST_H, FORECAST_STEP), "baseline": "persistence (the last 10-window mean held constant)",
                           "interval_target": None, "intervals_calibrated": bool(predictor_calibrated), "groups": {},
                           "not_evaluated": "intelligence/prediction.py (Holt / AR / thermal-RC forecaster of the live Prediction page) is bound to live page state "
                                            "and is not evaluated here"}
    for name, os_ in groups.items():
        res: Dict[str, Any] = {"origins": len(os_)}
        for s in SIGNALS:
            if not os_:
                res[s] = None
                continue
            y = np.concatenate([o[s]["y"] for o in os_])
            mean = np.concatenate([o[s]["mean"] for o in os_])
            lo = np.concatenate([o[s]["lo"] for o in os_])
            hi = np.concatenate([o[s]["hi"] for o in os_])
            per = np.concatenate([o[s]["persistence"] for o in os_])
            res[s] = {"model": regression_metrics(y, mean, lo, hi), "persistence": regression_metrics(y, per)}
        out["groups"][name] = res
    return out


# ============================================================================================ orchestration
def _load_split(d: Path, manifest: Dict[str, Any], split: str) -> Tuple[Dict[str, List[Dict[str, Any]]], List[Dict[str, Any]], Dict[str, str]]:
    ids = list(manifest["splits"][split])
    tel = group_rows(ds.read_telemetry(d), ids)
    classes = {e["experiment_id"]: e["class"] for e in manifest["experiments"]}
    return tel, ids, classes


def evaluate_dataset(dataset_path: Any, mode: str, *, models: Optional[Dict[str, Any]] = None, split: str = "test",
                     cancel: Optional[threading.Event] = None, progress: Optional[Callable[[float, str], None]] = None,
                     fit_budget: str = "small", fit_source: str = "dataset") -> Dict[str, Any]:
    """Evaluate one mode on one split of a stored dataset. `models` (det, tt, hm, pred) may be injected (tests, or the deployed set cached by the
    caller); otherwise as_deployed builds build_models() (slow) and engine_fitted calls fit_engine_models with the train-split seeds."""
    if mode not in ("as_deployed", "engine_fitted"):
        raise ValueError("mode must be 'as_deployed' or 'engine_fitted'")
    d = Path(dataset_path)
    manifest = ds.load_manifest(d)
    t0 = time.perf_counter()
    fit_info: Dict[str, Any]
    if mode == "as_deployed":
        m = models or deployed_models()
        det, tt, hm, pred = m["det"], m["tt"], m["hm"], m["pred"]
        fit_info = m.get("info", {"fitted_on": "injected models"})
    else:
        train_seeds = [e["seed"] for e in manifest["experiments"] if e["split"] == "train"]
        if models is not None:
            det, tt, hm, pred, fit_info = models["det"], models["tt"], models["hm"], models["pred"], models.get("info", {"fitted_on": "injected models"})
        else:
            if not train_seeds:
                raise ValueError("the dataset has no train split to fit on")
            if fit_source not in ("dataset", "fresh_runs"):
                raise ValueError("fit_source must be 'dataset' or 'fresh_runs'")
            if fit_source == "dataset":
                det, tt, hm, finfo = fit_from_dataset(d, manifest, cancel=cancel)
            else:
                det, tt, hm, finfo = fit_engine_models(budget=fit_budget, cancel=cancel, seeds=train_seeds, speeds=_train_speed_anchors(d, manifest),
                                                        loads=_train_loads(d, manifest), progress=(lambda f, m_: progress(0.4 * f, m_)) if progress else None)
            dep = deployed_models()
            pred = copy.deepcopy(dep["pred"])
            fit_info = {**finfo, "fit_source": fit_source, "train_split_seeds_available": len(train_seeds),
                        "forecaster": "deployed structure; thermal tracker re-fitted; interval half-widths re-calibrated on the validation split"}
    tel, ids, classes = _load_split(d, manifest, split)
    if mode == "engine_fitted" and models is None and manifest["splits"].get("val"):
        _recalibrate_forecaster(pred, tt, det, hm, group_rows(ds.read_telemetry(d), manifest["splits"]["val"]), cancel)
    if progress:
        progress(0.5, "phase 1: running models on telemetry only")
    p1 = run_models(tel, det, tt, hm, cancel=cancel)
    origins = forecast_origins(tel, det, tt, hm, pred, cancel=cancel) if pred is not None else []
    if progress:
        progress(0.8, "phase 2: scoring against ground truth")
    labels = [r for r in ds.read_labels(d) if r["experiment_id"] in set(ids)]
    res = score_detection(p1, labels, classes)
    res["forecast"] = score_forecast(origins, labels, bool(getattr(pred, "calibrated", False))) if pred is not None else None
    res.update({"label": LABEL, "provenance": "SIMULATED", "schema": SCHEMA, "mode": mode, "split": split, "dataset_id": manifest["dataset_id"],
                "engine": manifest["engine"], "n_experiments": len(ids), "n_windows": int(sum(len(v) for v in tel.values())), "fit": fit_info,
                "wall_s": round(time.perf_counter() - t0, 2),
                "mode_definition": ("live models fitted on compat_24v applied unchanged (transfer test)" if mode == "as_deployed" else
                                    "same classes re-fitted on bench_12v runs seeded from the train split; test split untouched")})
    if progress:
        progress(1.0, "done")
    return res


def _train_speed_anchors(d: Path, manifest: Dict[str, Any], n: int = 5) -> Optional[List[float]]:
    """Healthy-fit speeds: n anchors spread evenly over the setpoints of the TRAIN-split experiments (scenarios.json, train ids only)."""
    scen = json.loads((d / "scenarios.json").read_text(encoding="utf-8"))
    sps = [st["rpm"] for eid in manifest["splits"]["train"] for st in scen[eid]["stages"] if st.get("command") == "SET_SPEED" and st.get("rpm", 0) > 0]
    if not sps:
        return None
    lo, hi = min(sps), max(sps)
    return sorted({round(float(x) / 10.0) * 10.0 for x in np.linspace(lo, hi, n)}) if hi > lo else [lo]


def _train_loads(d: Path, manifest: Dict[str, Any]) -> Optional[List[float]]:
    """Healthy-fit loads: min, mid and max shaft load among the TRAIN-split experiments."""
    scen = json.loads((d / "scenarios.json").read_text(encoding="utf-8"))
    ld = [scen[eid]["initial"]["load_torque_nm"] for eid in manifest["splits"]["train"]]
    if not ld or max(ld) <= 0:
        return None
    return sorted({round(float(x), 4) for x in (min(ld), (min(ld) + max(ld)) / 2.0, max(ld))})


def _recalibrate_forecaster(pred: Any, tt: Any, det: Any, hm: Any, val_rows: Dict[str, List[Dict[str, Any]]], cancel: Optional[threading.Event]) -> None:
    """Point the forecaster at the re-fitted thermal tracker (when it fitted) and recompute its conformal half-widths from validation-split windows."""
    from torqva.analysis.prediction import StateSummary
    if getattr(tt, "fitted", False):
        pred.thermal = tt                                      # an unfitted tracker has no a/b: the deployed one stays
    cases = []
    for eid, rows in val_rows.items():
        ws = [row_to_window(r) for r in rows]
        for i in range(40, len(ws) - 120, 30):
            fut = ws[i:i + 120]
            past = ws[i - 10:i]
            if any((not w.valid) or (not w.driven) or abs(w.setpoint - past[-1].setpoint) > 1e-6 for w in past + fut):
                continue
            if any(not np.isfinite([w.rpm, w.vib_rms, w.current, w.housing]).all() for w in past + fut):
                continue
            post = Posterior({h: 1.0 / len(HYPS) for h in HYPS}, 0) if hm is None else hm.posterior([])
            cases.append((StateSummary.from_windows(past), post, "CONTINUE_MONITORING", 0.0, fut))
    if cases:
        pred.calibrate(cases)


def run_evaluation(spec: Dict[str, Any], *, datasets_dir: Any, cancel: Optional[threading.Event] = None,
                   progress: Optional[Callable[[float, str], None]] = None, models: Optional[Dict[str, Dict[str, Any]]] = None,
                   forbidden: Sequence[Path] = ()) -> Dict[str, Any]:
    """Job entry point. spec = {"dataset_id": "simds_..."} or {"dataset": <DatasetSpec dict>} (generated first, under datasets_dir),
    "mode": "as_deployed" | "engine_fitted" | "both" (default both), "split": "test", "fit_budget": "small" | "full", "fit_source": "dataset" (engine_fitted fits on the train split's rows, default) | "fresh_runs" (fit_engine_models with the
    train-split seeds, speeds and loads). Returns the labelled results;
    with mode both, a `comparison` of the headline numbers is added. `models` maps mode name to an injected model dict (tests)."""
    root = Path(datasets_dir)
    mode = spec.get("mode", "both")
    if mode not in ("as_deployed", "engine_fitted", "both"):
        raise ValueError("mode must be as_deployed, engine_fitted or both")
    if spec.get("dataset_id"):
        d = ds.dataset_dir(root, spec["dataset_id"])
    elif spec.get("dataset"):
        man = ds.generate_dataset(ds.DatasetSpec.from_dict(spec["dataset"]), root, cancel=cancel,
                                  progress=(lambda f, m: progress(0.3 * f, "dataset: " + m)) if progress else None, overwrite=True,
                                  forbidden=forbidden)
        d = root / man["dataset_id"]
    else:
        raise ValueError("spec needs `dataset_id` or an embedded `dataset` spec")
    modes = ["as_deployed", "engine_fitted"] if mode == "both" else [mode]
    results: Dict[str, Any] = {}
    for k, m in enumerate(modes):
        sub = (lambda f, msg, k=k: progress(0.3 + 0.7 * (k + f) / len(modes), f"{m}: {msg}")) if progress else None
        results[m] = evaluate_dataset(d, m, models=(models or {}).get(m), split=spec.get("split", "test"), cancel=cancel, progress=sub,
                                      fit_budget=spec.get("fit_budget", "small"), fit_source=spec.get("fit_source", "dataset"))
    out: Dict[str, Any] = {"label": LABEL, "provenance": "SIMULATED", "schema": SCHEMA, "dataset_id": d.name, "results": results}
    if len(results) == 2:
        def head(r: Dict[str, Any]) -> Dict[str, Any]:
            return {"window_f1": r["window_level"]["f1"], "window_fpr": r["window_level"]["fpr"], "event_recall": r["event_level"]["event_recall"],
                    "median_latency_s": r["detection_latency_s"]["median"], "accuracy_when_confident": r["classification"]["accuracy_when_confident"],
                    "abstention_rate": r["classification"]["abstention_rate"], "recovery_fraction": r["recovery"]["fraction_returned"]}
        out["comparison"] = {m: head(r) for m, r in results.items()}
    return out
