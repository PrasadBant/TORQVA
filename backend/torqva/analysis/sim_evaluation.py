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
import hashlib
import json
import os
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


def _fit_healthy_sequences(seqs: List[List[Window]], thermal: str = "fit", min_b: float = 1.0e-3) -> Tuple[Any, Any, bool, List[Window], Dict[str, Any]]:
    """The thermal tracker and detector fit shared by fit_from_dataset and fit_live_bench_models: one pooled lag-10 thermal regression over the healthy
    sequences (see fit_from_dataset for the `thermal` modes), then the detector on every healthy window with the tracker replayed per sequence."""
    from torqva.research.c1_robust import AdaptiveBaselineDetector
    from torqva.analysis.detection import ThermalTracker
    tt = ThermalTracker()
    X, y = [], []
    for ws in seqs:
        T = np.array([w.housing for w in ws]); Ta = np.array([w.ambient for w in ws]); I2 = np.array([w.current ** 2 for w in ws])
        lag = 10
        if len(ws) > lag + 20 and np.isfinite(T).all() and np.isfinite(I2).all():
            y.append((T[lag:] - T[:-lag]) / lag)
            X.append(np.column_stack([I2[:-lag], -(T[:-lag] - Ta[:-lag])]))
    tt_ok = False
    if thermal not in ("fit", "off", "engine", "engine_const", "fit_minb"):
        raise ValueError("thermal must be fit, off, engine, engine_const or fit_minb")
    thermal_info: Dict[str, Any] = {}
    if thermal in ("engine", "engine_const"):
        from torqva.simulation.sim import SimParams
        sp_ = SimParams()
        b_eng = float(1.0 / (sp_.r_th_c_per_w * sp_.c_th_j_per_c))
        if thermal == "engine_const":
            tt.a, tt.b = float(sp_.ra_ohm / sp_.c_th_j_per_c), b_eng
            tt_ok = True
        elif X:
            Xa, ya = np.vstack(X), np.concatenate(y)
            a_ = float(Xa[:, 0] @ (ya - b_eng * Xa[:, 1]) / (Xa[:, 0] @ Xa[:, 0]))
            if a_ > 0:
                tt.a, tt.b = a_, b_eng
                tt_ok = True
    elif thermal != "off" and X:
        Xa, ya = np.vstack(X), np.concatenate(y)
        coef, *_ = np.linalg.lstsq(Xa, ya, rcond=None)
        if thermal == "fit_minb" and coef[1] < min_b:
            thermal_info["unconstrained_b"] = float(coef[1])
            a_ = float(Xa[:, 0] @ (ya - min_b * Xa[:, 1]) / (Xa[:, 0] @ Xa[:, 0]))
            coef = np.array([a_, min_b])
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
    return det, tt, tt_ok, healthy, thermal_info


# Healthy operating points of the live bench_12v fit: three per 300 rpm detector bin, inside the bin (a setpoint on a bin edge, e.g. 900 rpm, measures
# ~896 rpm and lands in the bin below, leaving the next bin fitted at one speed; duty rises with speed, so its healthy neighbours then flag). 1800+ is
# never steady at 12 V under the 70 % duty cap.
LIVE_FIT_SPEEDS_RPM = tuple(float(b * 300 + o) for b in range(2, 6) for o in (50, 150, 250))
LIVE_FIT_SEEDS = (0,)
LIVE_FIT_DURATION_S = 480                            # long enough to span most of the housing warm-up


def _live_fit_run(job: Tuple[int, float, int, float]) -> List[Window]:
    """The windows of one healthy scenario run of the live fit. Runs are independent of each other: each has its own seed and engine."""
    sd, sp, duration_s, supply_v = job
    sc = {"schema": "torqva.sim.scenario/1", "id": f"livefit_{int(sd)}_{int(sp)}", "name": "live detector fit (healthy)", "engine": ex.ENGINE,
          "seed": int(10007 * (int(sd) + 1) + int(sp)), "duration_s": int(duration_s), "initial": {"supply_v": float(supply_v)},
          "stages": [{"at_s": 0, "command": "SET_SPEED", "rpm": float(sp)}], "faults": [], "comms": {"latency_s": 0.0, "loss_rate": 0.0}}
    return [row_to_window(r) for r in ex.run_scenario(sc)["windows"]]


def fit_live_bench_models(*, supply_v: float = 12.0, speeds: Sequence[float] = LIVE_FIT_SPEEDS_RPM, seeds: Sequence[int] = LIVE_FIT_SEEDS,
                          duration_s: int = LIVE_FIT_DURATION_S, thermal: str = "fit", run_all: Callable[..., Any] = map) -> Tuple[Any, Any, Dict[str, Any]]:
    """Detector and thermal tracker for the LIVE simulation service, fitted on healthy SCENARIO runs (experiments.run_scenario: the device, timeline and
    telemetry path a live scenario run uses, and the one the benchmark datasets are generated through), at the run's supply voltage. Phase 2 found the
    earlier live fit (fit_engine_models on a bare engine at its 13.4 V nominal, one 720 s run) scoring healthy 12.0 V scenario runs 16-30x over threshold
    (docs/reports/ai-intelligence-v2/ROOT_CAUSE.md). Deterministic; never writes to disk. Returns (det, tt, info).
    `run_all` maps the independent runs (a process pool's map gives the same windows in the same order)."""
    t0 = time.perf_counter()
    seqs = [ws for ws in run_all(_live_fit_run, [(sd, sp, duration_s, supply_v) for sd in seeds for sp in speeds]) if len(ws) >= 60]
    det, tt, tt_ok, healthy, thermal_info = _fit_healthy_sequences(seqs, thermal)
    info = {"engine": ex.ENGINE, "fit_source": "healthy scenario runs (experiments.run_scenario)", "supply_v": float(supply_v),
            "speeds_rpm": [float(x) for x in speeds], "seeds": [int(x) for x in seeds], "duration_s": int(duration_s), "healthy_sequences": len(seqs),
            "healthy_windows": len(healthy), "thermal_tracker_fitted": bool(tt_ok), "detector_bins": {str(b): n for b, n in det.coverage().items()},
            "hypotheses_fitted": False, "fitted_on": "simulation only (bench_12v); never on a physical rig", "wall_s": round(time.perf_counter() - t0, 2)}
    if thermal_info:
        info.update(thermal_info)
    return det, tt, info


def fit_from_dataset(d: Path, manifest: Dict[str, Any], *, cancel: Optional[threading.Event] = None,
                     progress: Optional[Callable[[float, str], None]] = None, thermal: str = "fit",
                     min_b: float = 1.0e-3, val_dir: Optional[Path] = None, val_ids: Optional[Sequence[str]] = None) -> Tuple[Any, Any, HypothesisModel, Dict[str, Any]]:
    """Fit the EXISTING detector / thermal tracker / hypothesis model on the TRAIN split of a dataset (labels are used here, for fitting only).
    healthy windows  = every window of a healthy train experiment and the pre-onset windows of faulty ones (no fault has been active yet);
    thermal tracker  = one regression pooled over the healthy sequences (ThermalTracker's own lag-10 least squares, per sequence);
    hypotheses       = the flagged-window z vectors of train events that have exactly ONE mapped hypothesis and no unmapped kind (last 20 per event);
    temperature      = calibrate_temperature on the VALIDATION split's events. The test split is never read.
    `thermal` (additive; "fit" is the original behaviour): "fit" the pooled regression with the acceptance rule a > 0 and b > 0; "off" no tracker
    (thermal_resid is 0 for every window); "engine" b = 1 / (R_th C_th) from the bench engine's SimParams and
    a fitted by one-parameter least squares on the pooled healthy train windows (friction heats the housing too, so a = Ra / C_th times the INA219 current
    squared mis-specifies a); "engine_const" a = Ra / C_th and b = 1 / (R_th C_th) both from SimParams (no data used);
    "fit_minb" the pooled regression, but b is held at `min_b` (a 1000 s time constant at most) when the regression returns less, and a is refitted."""
    from torqva.research.c1_robust import AdaptiveBaselineDetector
    from torqva.analysis.detection import ThermalTracker
    train, val = manifest["splits"]["train"], manifest["splits"].get("val", [])
    if val_dir is not None:                    # the validation experiments live in another dataset (a suite role); ids may repeat across datasets, so keep them apart
        val = list(val_ids or [])
        rows = group_rows(ds.read_telemetry(d), list(train))
        labels = _label_index([r for r in ds.read_labels(d) if r["experiment_id"] in set(train)])
        vrows = group_rows(ds.read_telemetry(val_dir), val)
        vlabels = _label_index([r for r in ds.read_labels(val_dir) if r["experiment_id"] in set(val)])
    else:
        rows = group_rows(ds.read_telemetry(d), list(train) + list(val))
        labels = _label_index([r for r in ds.read_labels(d) if r["experiment_id"] in set(train) | set(val)])
        vrows, vlabels = rows, labels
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
    det, tt, tt_ok, healthy, thermal_info = _fit_healthy_sequences(seqs, thermal, min_b)

    def events(ids: Sequence[str], rows: Dict[str, List[Dict[str, Any]]] = rows, labels: Dict[str, Any] = labels) -> List[Tuple[str, List[np.ndarray]]]:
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
    vcases = [(zs[-15:], Hypothesis(hv)) for hv, zs in events(val, vrows, vlabels) if len(zs) >= MIN_Z]
    if len(vcases) >= 3 and hm.mu:
        cal = {**calibrate_temperature(hm, vcases), "validation_cases": len(vcases)}
    info = {"engine": "bench_12v", "fit_source": "train split of the dataset", "train_experiments": len(train), "healthy_sequences": len(seqs),
            "healthy_windows": len(healthy), "thermal_tracker_fitted": tt_ok, "detector_bins": {str(b): n for b, n in det.coverage().items()},
            "hypotheses_fitted": True, "hypothesis_train_events": n_events, "z_samples": {h.value: len(v) for h, v in samples.items()},
            "hypotheses_without_enough_samples": [h.value for h, v in samples.items() if len(v) < 5], "temperature_calibration": cal,
            "fitted_on": "simulation only (bench_12v); never on a physical rig"}
    if thermal != "fit":
        info.update(thermal_mode=thermal, thermal_a=tt.a, thermal_b=tt.b, **thermal_info)
    return det, tt, hm, info


_SENSOR_FIT_CYCLE = (("sensor_drift", "adxl345"), ("sensor_drift", "ds18b20"), ("sensor_dropout", "adxl345"), ("sensor_drift", "ina219"),
                     ("sensor_drift", "hall"), ("sensor_dropout", "ds18b20"))
_DEPLOYED: Dict[str, Any] = {}
_DEPLOYED_LOCK = threading.Lock()


def deployed_models() -> Dict[str, Any]:
    """The live model set: analysis.evaluation.build_models() (compat_24v-fitted), from the versioned store the live service uses."""
    with _DEPLOYED_LOCK:
        if not _DEPLOYED:
            from torqva.analysis.evaluation import build_models
            from torqva.sim_model_store import RESEARCH
            (det, tt, hm, dm, pred, sizes), _ = RESEARCH.get("noise_aware", build_models)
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
    if split in GUARDED_ROLES and os.environ.get(ACCESS_LOG_ENV):          # legacy entry point: it does not refuse, it records (the harness is the guarded path)
        _record_access(access_log_path(None), split, "dataset:" + d.name, manifest["dataset_id"], len(manifest["splits"].get(split, [])),
                       "legacy:evaluate_dataset:" + mode, "legacy API", False)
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


# ============================================================================================ Phase 2 benchmark harness
# One evaluator for every model candidate (detection, hypothesis classification, forecasting). A candidate fits on `train`, selects on `val`, calibrates on
# `cal`, then is scored on exactly one role. The roles `test` and `ood` are refused unless the caller passes final=True, and every such access is
# appended to an access log BEFORE any row of that role is read. Nobody writes their own evaluator: a new model is a Candidate.
GUARDED_ROLES = ("test", "ood")                # a role is guarded when it is `test` or starts with `ood` (ood_motor, ood_operating, ood_faults, ...)
FIT_ROLES = ("train", "val", "cal")
ACCESS_LOG_ENV = "TORQVA_P2_ACCESS_LOG"


def is_guarded_role(role: str) -> bool:
    return role == "test" or role.startswith("ood")
SEVERITY_BINS = ((0.0, 0.35), (0.35, 0.55), (0.55, 0.75), (0.75, 1.01))
TRANSIENT_S = 20.0                 # a window within this many seconds of a scenario stage (or of the start) belongs to a "transient"
HORIZON_BINS = ((1, 5), (6, 10), (11, 20), (21, 30))


class SplitAccessError(PermissionError):
    """A guarded split (test, ood) was requested without the explicit final flag, a second time, or as a fitting input."""


def wilson(k: int, n: int, z: float = 1.959964) -> Optional[Tuple[float, float]]:
    """Wilson score interval of a proportion; None for n = 0."""
    if n <= 0:
        return None
    p = k / n
    den = 1 + z * z / n
    c = (p + z * z / (2 * n)) / den
    h = z * np.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return (float(max(0.0, c - h)), float(min(1.0, c + h)))


def _ratio(k: int, n: int) -> Dict[str, Any]:
    return {"k": int(k), "n": int(n), "value": (k / n) if n else None, "wilson95": wilson(int(k), int(n))}


def access_log_path(explicit: Optional[Any] = None, source: Optional[Any] = None) -> Path:
    """The explicit path, else the environment variable, else ACCESS_LOG.jsonl next to the suite manifest (or inside the dataset directory's parent)."""
    if explicit:
        return Path(explicit)
    if os.environ.get(ACCESS_LOG_ENV):
        return Path(os.environ[ACCESS_LOG_ENV])
    if source is None:
        raise ValueError(f"no access log: pass access_log= or set {ACCESS_LOG_ENV}")
    src = Path(source)
    return (src.parent if src.is_file() else src.resolve().parent) / "ACCESS_LOG.jsonl"


def read_access_log(path: Optional[Any] = None) -> List[Dict[str, Any]]:
    p = access_log_path(path)
    if not p.is_file():
        return []
    return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]


def _record_access(log: Path, role: str, suite_id: str, dataset_id: str, n_experiments: int, candidate: str, purpose: str, repeat: bool) -> None:
    log.parent.mkdir(parents=True, exist_ok=True)
    rec = {"unix": round(time.time(), 3), "role": role, "suite": suite_id, "dataset_id": dataset_id, "n_experiments": n_experiments, "candidate": candidate,
           "purpose": purpose, "repeat": repeat, "pid": os.getpid()}
    with open(log, "a", encoding="utf-8", newline="") as fh:
        fh.write(json.dumps(rec, sort_keys=True) + "\n")


@dataclass
class SplitData:
    """The experiments of one role. Rows are read lazily and only on request: constructing a SplitData for a guarded role has already been logged."""
    role: str
    dataset_dir: Path
    dataset_id: str
    ids: List[str]
    classes: Dict[str, str]
    manifest: Dict[str, Any]
    _rows: Optional[Dict[str, List[Dict[str, Any]]]] = None
    _labels: Optional[List[Dict[str, Any]]] = None
    _scen: Optional[Dict[str, Any]] = None
    _guard_ok: bool = False                     # set by load_split only after a logged final access

    def rows(self) -> Dict[str, List[Dict[str, Any]]]:
        """Telemetry rows per experiment (features only; no label column exists in this file)."""
        if self._rows is None:
            self._rows = group_rows(ds.read_telemetry(self.dataset_dir, guarded_ok=self._guard_ok), self.ids)
        return self._rows

    def labels(self) -> List[Dict[str, Any]]:
        """Ground-truth label rows. Opened by the scorer and by `fit` (training labels) only; a candidate's detect/classify never receives them."""
        if self._labels is None:
            want = set(self.ids)
            self._labels = [r for r in ds.read_labels(self.dataset_dir, guarded_ok=self._guard_ok) if r["experiment_id"] in want]
        return self._labels

    def scenarios(self) -> Dict[str, Any]:
        if self._scen is None:
            allsc = json.loads((self.dataset_dir / "scenarios.json").read_text(encoding="utf-8"))
            self._scen = {e: allsc[e] for e in self.ids}
        return self._scen

    def experiment_meta(self) -> Dict[str, Dict[str, Any]]:
        return {e["experiment_id"]: e for e in self.manifest["experiments"] if e["experiment_id"] in set(self.ids)}


def load_split(source: Any, role: str, *, final: bool = False, access_log: Optional[Any] = None, candidate: str = "", purpose: str = "",
               allow_repeat: bool = False) -> SplitData:
    """Resolve a role of a source. `source` is a suite manifest path (suite_manifest.json, roles map to datasets) or a dataset directory (roles are its
    splits: train, val, cal, test; `ood` does not exist there). Guarded roles (test, ood) need final=True and a purpose, are appended to the access log
    before anything is read, and a second final access of the same role of the same suite is refused unless allow_repeat=True (it is then logged as a repeat)."""
    if is_guarded_role(role):                                         # refuse first: no manifest, no row is touched for a guarded role without the flag
        if not final:
            raise SplitAccessError(f"role {role!r} is guarded: it may be opened only once, in the final run (final=True with a purpose). Use val for development.")
        if not purpose:
            raise SplitAccessError("a final access needs a purpose string (it is written to the access log)")
    src = Path(source)
    if src.is_file():
        suite = json.loads(src.read_text(encoding="utf-8"))
        suite_id = suite["suite_id"]
        if role not in suite["roles"]:
            raise KeyError(f"suite {suite_id} has no role {role!r} (roles: {sorted(suite['roles'])})")
        spec = suite["roles"][role]
        d = src.parent / spec["dir"]
        man = ds.load_manifest(d, verify=False)
        if man["content_hash"] != spec["content_hash"]:
            raise ds.DatasetProvenanceError(f"{d}: content hash differs from the suite manifest ({role})")
        ids = list(man["splits"][spec["split"]]) if spec.get("split") else [e["experiment_id"] for e in man["experiments"]]
    else:
        suite_id = "dataset:" + src.name
        d = src
        man = ds.load_manifest(d, verify=False)
        if role not in man["splits"]:
            raise KeyError(f"dataset {man['dataset_id']} has no split {role!r} (splits: {sorted(man['splits'])})")
        ids = list(man["splits"][role])
    marked = ds.is_guarded(d)
    if (is_guarded_role(role) or marked) and not final:                # a marked directory is guarded whatever role name it is reached by
        raise SplitAccessError(f"{d} is a frozen held-out dataset ({ds.GUARD_MARKER}); it is opened only through load_split(final=True) with a purpose")
    if (is_guarded_role(role) or marked) and not purpose:
        raise SplitAccessError("a final access needs a purpose string (it is written to the access log)")
    if is_guarded_role(role) or marked:
        log = access_log_path(access_log, source)
        before = [r for r in read_access_log(log) if r["role"] == role and r["suite"] == suite_id]
        if before and not allow_repeat:
            raise SplitAccessError(f"role {role!r} of {suite_id} was already opened ({len(before)} earlier access(es) in {log}); a second look is refused")
        _record_access(log, role, suite_id, man["dataset_id"], len(ids), candidate, purpose, bool(before))
    keep = set(ids)
    view = {**man, "experiments": [e for e in man["experiments"] if e["experiment_id"] in keep],         # a SplitData exposes its own experiments only
            "splits": {k: [i for i in v if i in keep] for k, v in man["splits"].items()}}
    classes = {e["experiment_id"]: e["class"] for e in view["experiments"]}
    return SplitData(role, d, man["dataset_id"], ids, classes, view, _guard_ok=bool(is_guarded_role(role) or marked))


class Candidate:
    """Base class of every model the harness evaluates. Override `detect` (required) and, optionally, `fit`, `select`, `calibrate`, `classify`, `forecast`.

    detect(rows)    -> (flags, scores, aux). `rows` are the telemetry rows of ONE experiment in time order (no label, no split, no scenario information).
                       flags[i] is True / False, or None when window i is not scored; scores[i] is a float anomaly score (higher = more anomalous) or None;
                       `aux` is anything the candidate wants back in `classify`. The candidate must reset its own state at the start of the call.
    classify(rows, flags, scores, aux, episode) -> None, or {"decided": bool, "top": hypothesis value, "top_p": float, "probs": {hypothesis: p},
                       "label": "confident" | "abstain" | ..., "ranked": [top-2 hypothesis values]}. Called once per confirmed alarm episode.
    forecast(rows_by_exp) -> list of origin records as `forecast_origins` returns them ({experiment_id, t, status, <signal>: {y, mean, lo, hi, persistence}}).
    fit(train) / select(val) / calibrate(cal) receive SplitData. fit may read train labels (that is what training is); select and calibrate may read
    their own split's labels. None of them may be given a guarded role (the harness enforces it)."""
    name = "candidate"
    feature_columns: Optional[Sequence[str]] = None     # the feature / telemetry columns the candidate reads; declare it (recorded and checked by run_candidate)

    def fit(self, train: SplitData, val: Optional[SplitData] = None) -> Optional[Dict[str, Any]]:
        """`val` is passed so a model whose own fitting recipe includes a validation-split calibration (the existing hypothesis temperature) can use it;
        a candidate that does not need it ignores it. Hyperparameter choices belong in `select`."""
        return None

    def select(self, val: SplitData) -> Optional[Dict[str, Any]]:
        return None

    def calibrate(self, cal: SplitData) -> Optional[Dict[str, Any]]:
        return None

    def detect(self, rows: Sequence[Dict[str, Any]]) -> Tuple[List[Optional[bool]], List[Optional[float]], Any]:
        raise NotImplementedError

    def classify(self, rows: Sequence[Dict[str, Any]], flags: Sequence[Optional[bool]], scores: Sequence[Optional[float]], aux: Any,
                 episode: Episode) -> Optional[Dict[str, Any]]:
        return None

    def forecast(self, rows_by_exp: Dict[str, List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
        return []


class ExistingModelsCandidate(Candidate):
    """The EXISTING detector / hypothesis model / forecaster as a harness candidate. mode "engine_fitted": fit_from_dataset on the train split of the dataset
    (the val split of the SAME dataset is read by that fit for the hypothesis temperature, as in the Baseline 2 evaluation); "as_deployed": the live set.
    `thermal` and `drop_features` are the ablation switches (see fit_from_dataset and feature_dropped)."""

    def __init__(self, mode: str = "engine_fitted", *, thermal: str = "fit", drop_features: Sequence[str] = (), models: Optional[Dict[str, Any]] = None,
                 forecast: bool = True):
        if mode not in ("as_deployed", "engine_fitted"):
            raise ValueError("mode must be as_deployed or engine_fitted")
        self.mode, self.thermal, self.drop = mode, thermal, tuple(drop_features)
        self.name = f"existing:{mode}" + (f":thermal={thermal}" if thermal != "fit" else "") + (f":drop={'+'.join(self.drop)}" if self.drop else "")
        self.det = self.tt = self.hm = self.pred = None
        self.info: Dict[str, Any] = {}
        self._models, self._forecast_on = models, forecast
        from torqva.simulation.sim import FEATURES as _DET_FEATURES
        self.feature_columns = tuple(f for f in _DET_FEATURES if f not in self.drop)

    def fit(self, train: SplitData, val: Optional[SplitData] = None) -> Optional[Dict[str, Any]]:
        with feature_dropped(self.drop):
            if self.mode == "as_deployed":
                m = self._models or deployed_models()
                self.det, self.tt, self.hm, self.pred, self.info = m["det"], m["tt"], m["hm"], m["pred"], dict(m.get("info", {}))
            else:
                man = dict(train.manifest)
                if val is not None and val.dataset_dir != train.dataset_dir:      # validation role in another dataset (a suite)
                    man["splits"] = {"train": list(train.ids), "val": []}
                    self.det, self.tt, self.hm, self.info = fit_from_dataset(train.dataset_dir, man, thermal=self.thermal, val_dir=val.dataset_dir, val_ids=val.ids)
                else:
                    man["splits"] = {"train": list(train.ids), "val": list(val.ids) if val is not None else []}
                    self.det, self.tt, self.hm, self.info = fit_from_dataset(train.dataset_dir, man, thermal=self.thermal)
                self.pred = copy.deepcopy(deployed_models()["pred"]) if self._forecast_on else None
        return self.info

    def select(self, val: SplitData) -> Optional[Dict[str, Any]]:
        if self.mode == "engine_fitted" and self.pred is not None:
            with feature_dropped(self.drop):
                _recalibrate_forecaster(self.pred, self.tt, self.det, self.hm, val.rows(), None)
        return {"forecaster_intervals_recalibrated_on": val.role} if self.pred is not None and self.mode == "engine_fitted" else None

    def detect(self, rows: Sequence[Dict[str, Any]]) -> Tuple[List[Optional[bool]], List[Optional[float]], Any]:
        with feature_dropped(self.drop):
            ws = [row_to_window(r) for r in rows]
            flags: List[Optional[bool]] = []
            scores: List[Optional[float]] = []
            zs: List[Optional[np.ndarray]] = []
            if ws:
                self.tt.reset(ws[0].housing if np.isfinite(ws[0].housing) else 22.0)
            for w in ws:
                if np.isfinite(w.housing) and np.isfinite(w.current):
                    self.tt.update(w)
                sc = self.det.score(w)
                ok = sc.value is not None and sc.threshold is not None
                flags.append(bool(sc.anomalous) if ok else None)
                scores.append(float(sc.value / sc.threshold) if ok else None)
                zs.append(sc.z if ok else None)
        return flags, scores, {"ws": ws, "zs": zs}

    def classify(self, rows, flags, scores, aux, episode):
        if self.hm is None:
            return None
        ws, zs = aux["ws"], aux["zs"]
        end_t = ws[episode.start].t + CLASSIFY_WINDOW_S
        stop = episode.normal if episode.normal is not None else len(ws)
        z = [zs[i] for i in range(episode.start, stop) if ws[i].t <= end_t and flags[i] and zs[i] is not None][-15:]
        if len(z) < MIN_Z:
            return {"decided": False, "n_z": len(z)}
        p = self.hm.posterior(z)
        return {"decided": True, "n_z": len(z), "top": p.top.value, "top_p": float(p.top_p), "label": p.label(), "ranked": [h.value for h, _ in p.ranked()[:2]],
                "probs": {h.value: float(q) for h, q in p.ranked()}}

    def forecast(self, rows_by_exp):
        if self.pred is None:
            return []
        with feature_dropped(self.drop):
            return forecast_origins(rows_by_exp, self.det, self.tt, self.hm, self.pred)


from contextlib import contextmanager  # noqa: E402


@contextmanager
def feature_dropped(names: Sequence[str]):
    """Ablation switch: while active, the named detector features (names of torqva.simulation.sim.FEATURES) are replaced by the constant 0 for every window,
    in fitting and in scoring, so a baseline learns nothing from them (a constant column has z = 0). The model code is not edited; the patch is undone on exit."""
    if not names:
        yield
        return
    from torqva.simulation.sim import FEATURES
    idx = [FEATURES.index(n) for n in names]
    orig = Window.features

    def patched(self: Window) -> np.ndarray:
        x = orig(self)
        x[idx] = 0.0
        return x
    Window.features = patched                                     # type: ignore[method-assign]
    try:
        yield
    finally:
        Window.features = orig                                    # type: ignore[method-assign]


# --------------------------------------------------------------------------------------------- extended scoring
def conformal_block_halfwidth(residuals_by_block: Dict[str, np.ndarray], alpha: float = 0.1) -> np.ndarray:
    """Split-conformal half-widths per horizon step from calibration residuals grouped in BLOCKS (one block = one experiment). Windows of one experiment are
    not exchangeable, so each block carries the same total weight (1 / its size) and the quantile level is inflated by the number of blocks B,
    q = ceil((B + 1)(1 - alpha)) / B. `residuals_by_block[e]` is an array (n_origins, H) of absolute errors (rows with NaN are ignored). Returns (H,)."""
    blocks = [np.asarray(r, float) for r in residuals_by_block.values() if np.asarray(r).size]
    if not blocks:
        raise ValueError("no calibration residuals")
    H = blocks[0].shape[1]
    B = len(blocks)
    level = min(1.0, np.ceil((B + 1) * (1 - alpha)) / B)
    out = np.full(H, np.nan)
    for h in range(H):
        vals, wts = [], []
        for b in blocks:
            col = b[:, h]
            col = col[np.isfinite(col)]
            vals.append(col)
            wts.append(np.full(col.size, 1.0 / max(col.size, 1)))
        v, w = np.concatenate(vals), np.concatenate(wts)
        if v.size == 0:
            continue
        o = np.argsort(v)
        cw = np.cumsum(w[o]) / w.sum()
        out[h] = float(v[o][min(int(np.searchsorted(cw, level - 1e-12)), v.size - 1)])
    return out


def ece(top_p: Sequence[float], correct: Sequence[bool], n_bins: int = 10) -> Optional[Dict[str, Any]]:
    """Expected calibration error of confidences against correctness (equal-width bins); None for an empty input."""
    p, c = np.asarray(top_p, float), np.asarray(correct, float)
    if p.size == 0:
        return None
    edges = np.linspace(0.0, 1.0, n_bins + 1)
    tot, bins = 0.0, []
    for i in range(n_bins):
        m = (p >= edges[i]) & ((p < edges[i + 1]) if i < n_bins - 1 else (p <= edges[i + 1]))
        if m.any():
            gap = abs(float(c[m].mean() - p[m].mean()))
            tot += m.mean() * gap
            bins.append({"lo": float(edges[i]), "hi": float(edges[i + 1]), "n": int(m.sum()), "confidence": float(p[m].mean()), "accuracy": float(c[m].mean())})
    return {"ece": float(tot), "n": int(p.size), "bins": bins}


def _stage_times(scn: Dict[str, Any]) -> List[float]:
    return sorted({float(s["at_s"]) for s in scn.get("stages", [])} | {0.0})


def _non_single_summary(ev_rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Events that are not one mapped hypothesis (two or more hypotheses at once, or a kind with no hypothesis) are SCORED for detection (they are in the event
    recall) but cannot be a confusion-matrix row. Here is what the diagnosis did with them: detected / not assessable and the outcome counts (confident,
    ambiguous, unknown, insufficient / not decided, missed) - `unknown` and `ambiguous` are the abstentions a diagnosis should show on evidence that fits no single class."""
    out: Dict[str, Any] = {}
    for name, sel in (("multi_hypothesis", lambda e: len(e["hyps"]) >= 2), ("unmapped_kind_only", lambda e: len(e["hyps"]) < 2 and bool(e["unmapped"])),
                      ("all_non_single", lambda e: not e["single"])):
        es = [e for e in ev_rows if sel(e)]
        oc: Dict[str, int] = {}
        top: Dict[str, int] = {}
        for e in es:
            oc[e["outcome"]] = oc.get(e["outcome"], 0) + 1
            if e["outcome"] == "confident" and e["decision"]:
                top[e["decision"]["top"]] = top.get(e["decision"]["top"], 0) + 1
        out[name] = {"events": len(es), "detected": sum(e["detected"] for e in es), "assessable": sum(e["assessable"] for e in es),
                     "recall_all_events": _ratio(sum(e["detected"] for e in es), len(es)), "outcomes": oc, "confident_top_hypothesis": top,
                     "abstained_or_unknown": sum(oc.get(k, 0) for k in ("ambiguous", "unknown", "unfamiliar", "abstain")),
                     "note": "scored in event recall; excluded from the confusion matrix (not a single mapped hypothesis)"}
    return out


def score_extended(phase1: Dict[str, Dict[str, Any]], label_rows: Sequence[Dict[str, Any]], classes: Dict[str, str], scenarios: Dict[str, Any],
                   meta: Optional[Dict[str, Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Phase 2 metrics beyond score_detection: both recall accountings, events that are NOT ASSESSABLE (zero scored windows), per-fault and per-severity
    results with Wilson intervals, healthy-transient false positives, breakdowns by noise / speed / load / time in run, classification P/R/F1 per class,
    macro F1, balanced accuracy, ECE and abstention. Scored against ground truth only after phase 1."""
    gt_all = _label_index(label_rows)
    meta = meta or {}
    ev_rows: List[Dict[str, Any]] = []
    win = {"steady": [0, 0], "transient": [0, 0], "transient_unscored": 0, "transient_n": 0}
    grp: Dict[str, Dict[str, List[int]]] = {}                    # group -> {"neg": [fp, tn], "pos": [tp, fn_scored, unscored]}

    def g(kind: str, key: Any) -> Dict[str, List[int]]:
        return grp.setdefault(f"{kind}={key}", {"neg": [0, 0], "pos": [0, 0, 0]})

    for eid, p in phase1.items():
        gt = gt_all.get(eid, {})
        t = p["t"]
        if not t:
            continue
        scn = scenarios.get(eid, {})
        ini = scn.get("initial", {})
        sp_list = [s["rpm"] for s in scn.get("stages", []) if s.get("command") == "SET_SPEED"]
        speed_bin = int(sp_list[0] // 300 * 300) if sp_list else -1
        tags = [("noise", ini.get("noise_scale")), ("speed_bin", speed_bin), ("load", round(float(ini.get("load_torque_nm", 0.0)), 3) if ini else None),
                ("profile", meta.get(eid, {}).get("profile", "steady")), ("class", classes.get(eid, "?"))]
        m_ = meta.get(eid, {})
        if m_.get("motor_config") is not None:
            tags.append(("motor_config", m_["motor_config"]))
        if ini.get("ambient_c") is not None:
            tags.append(("ambient_bin_c", int(float(ini["ambient_c"]) // 5 * 5)))
        if ini.get("load_torque_nm") is not None:
            tags.append(("load_bin_nm", round(float(ini["load_torque_nm"]) // 0.01 * 0.01, 2)))
        tags.append(("simultaneous_faults", bool(m_.get("secondary_class")) or len(scn.get("faults", [])) >= 2))
        stages = _stage_times(scn)
        duration = max(gt) if gt else t[-1]
        evs = _events(t, gt, duration)
        last_active = -1e9
        for i, tt_ in enumerate(t):
            gg = gt.get(round(tt_, 3))
            if gg is None:
                continue
            if gg["obs"]:
                last_active = tt_
            f = p["flags"][i]
            prior = [s for s in stages if s <= tt_]
            in_trans = bool(prior) and (tt_ - prior[-1]) <= TRANSIENT_S
            if gg["obs"]:
                for tg in tags:
                    c = g(*tg)["pos"]
                    if f is None:
                        c[2] += 1
                    else:
                        c[0 if f else 1] += 1
                continue
            if gg["link"] or (tt_ - last_active) <= GRACE_S:
                continue
            if in_trans:
                win["transient_n"] += 1
                if f is None:
                    win["transient_unscored"] += 1
                else:
                    win["transient"][0 if f else 1] += 1
            elif f is not None:
                win["steady"][0 if f else 1] += 1
            if f is not None:
                for tg in tags:
                    g(*tg)["neg"][0 if f else 1] += 1
                band = min(int(tt_ // 60), 4)
                g("time_in_run_min", band)["neg"][0 if f else 1] += 1
        for ev in evs:
            lo_t, hi_t = ev["onset"], ev["end"] + GRACE_S
            idx = [i for i, tt_ in enumerate(t) if ev["onset"] <= tt_ <= ev["end"]]
            n_scored = sum(1 for i in idx if p["flags"][i] is not None)
            n_flag = sum(1 for i in idx if p["flags"][i])
            cand = [k for k, e in enumerate(p["episodes"]) if lo_t <= t[e.confirm] <= hi_t]
            k = cand[0] if cand else None
            sev = 0.0
            for f in scn.get("faults", []):
                if f["kind"] in ev["kinds"]:
                    sev = max(sev, float(f["severity"]))
            dec = p["decisions"][k] if (k is not None and k < len(p["decisions"])) else None
            ev_rows.append({"eid": eid, "kinds": ev["kinds"], "hyps": ev["hyps"], "unmapped": ev["unmapped"], "severity": sev, "n_windows": len(idx),
                            "n_scored": n_scored, "n_flagged": n_flag, "detected": k is not None, "assessable": n_scored > 0,
                            "latency_s": (t[p["episodes"][k].confirm] - lo_t) if k is not None else None, "decision": dec,
                            "single": len(ev["hyps"]) == 1 and not ev["unmapped"], "removed": ev["removed"]})
    n_ev = len(ev_rows)
    det = sum(e["detected"] for e in ev_rows)
    ass = [e for e in ev_rows if e["assessable"]]
    pos_scored_tp = sum(e["n_flagged"] for e in ev_rows)
    pos_scored = sum(e["n_scored"] for e in ev_rows)
    pos_all = sum(e["n_windows"] for e in ev_rows)
    per_kind: Dict[str, Any] = {}
    for kd in sorted({k for e in ev_rows for k in e["kinds"]}):
        es = [e for e in ev_rows if kd in e["kinds"]]
        a = [e for e in es if e["assessable"]]
        per_kind[kd] = {"events": len(es), "detected": sum(e["detected"] for e in es), "not_assessable": len(es) - len(a),
                        "recall_all_events": _ratio(sum(e["detected"] for e in es), len(es)),
                        "recall_assessable": _ratio(sum(e["detected"] for e in a), len(a)),
                        "window_recall_scored_only": _ratio(sum(e["n_flagged"] for e in es), sum(e["n_scored"] for e in es)),
                        "window_recall_unscored_as_miss": _ratio(sum(e["n_flagged"] for e in es), sum(e["n_windows"] for e in es))}
    per_sev = {}
    for lo, hi in SEVERITY_BINS:
        es = [e for e in ev_rows if lo <= e["severity"] < hi]
        per_sev[f"{lo:.2f}-{min(hi, 1.0):.2f}"] = {"events": len(es), "detected": sum(e["detected"] for e in es), "not_assessable": sum(not e["assessable"] for e in es),
                                                  "recall_all_events": _ratio(sum(e["detected"] for e in es), len(es))}
    # classification (single mapped hypothesis, detected, decided)
    labels = [h.value for h in HYPS]
    conf = {a: {b: 0 for b in labels + ["abstain", "not_decided", "missed"]} for a in labels}
    probs_correct: List[Tuple[float, bool]] = []
    for e in ev_rows:                                               # the decision outcome of EVERY event, single-hypothesis or not
        d_ = e["decision"]
        e["n_hyps"] = len(e["hyps"])
        e["outcome"] = "missed" if not e["detected"] else ("not_decided" if (d_ is None or not d_.get("decided")) else str(d_.get("label") or "decided"))
    for e in ev_rows:
        if not e["single"]:
            continue
        tru = e["hyps"][0]
        d = e["decision"]
        e["true_hyp"] = tru
        if not e["detected"]:
            conf[tru]["missed"] += 1
            e["cls"] = "missed"
        elif d is None or not d.get("decided"):
            conf[tru]["not_decided"] += 1
            e["cls"] = "not_decided"
        else:
            probs_correct.append((float(d["top_p"]), d["top"] == tru))
            e["cls"] = "abstain" if d.get("label") != "confident" else d["top"]
            conf[tru][e["cls"]] += 1
    per_class = {}
    for h in labels:
        n_true = sum(conf[h].values())
        tp = conf[h][h]
        n_pred = sum(conf[a][h] for a in labels)
        pr = (tp / n_pred) if n_pred else None
        rc = (tp / n_true) if n_true else None
        f1 = (2 * pr * rc / (pr + rc)) if (pr is not None and rc is not None and pr + rc > 0) else (0.0 if (pr is not None and rc is not None) else None)
        per_class[h] = {"events": n_true, "predicted_confident": n_pred, "precision": pr, "recall": rc, "f1": f1}
    rec = [v["recall"] for v in per_class.values() if v["recall"] is not None]
    f1s = [v["f1"] if v["f1"] is not None else 0.0 for v in per_class.values() if v["events"]]
    n_single = sum(sum(c.values()) for c in conf.values())
    n_conf = sum(conf[a][b] for a in labels for b in labels)
    n_corr = sum(conf[a][a] for a in labels)
    per_exp: Dict[str, Dict[str, List[int]]] = {}
    for eid, p in phase1.items():
        gt = gt_all.get(eid, {})
        last = -1e9
        c = {"neg": [0, 0], "pos": [0, 0, 0]}
        for i, tt_ in enumerate(p["t"]):
            gg = gt.get(round(tt_, 3))
            if gg is None:
                continue
            f = p["flags"][i]
            if gg["obs"]:
                last = tt_
                if f is None:
                    c["pos"][2] += 1
                else:
                    c["pos"][0 if f else 1] += 1
            elif not gg["link"] and (tt_ - last) > GRACE_S and f is not None:
                c["neg"][0 if f else 1] += 1
        per_exp[eid] = c
    return {
        "per_experiment_windows": per_exp,
        "event_rows": [{k: e[k] for k in ("eid", "kinds", "severity", "n_windows", "n_scored", "n_flagged", "detected", "assessable", "latency_s", "single",
                                                                      "true_hyp", "cls", "n_hyps", "outcome", "kinds") if k in e} for e in ev_rows],
        "events": {"n": n_ev, "detected": det, "recall_all_events": _ratio(det, n_ev), "assessable": len(ass), "not_assessable": n_ev - len(ass),
                   "recall_assessable": _ratio(sum(e["detected"] for e in ass), len(ass)),
                   "note": "an event with zero scored windows cannot be detected by a scorer that skips transients: it is reported as not assessable AND counted in recall_all_events"},
        "window_recall": {"scored_only": _ratio(pos_scored_tp, pos_scored), "unscored_as_miss": _ratio(pos_scored_tp, pos_all), "fault_windows": pos_all,
                          "unscored_fault_windows": pos_all - pos_scored},
        "per_fault_kind": per_kind, "per_severity": per_sev, "non_single_events": _non_single_summary(ev_rows),
        "latency_s": _dist([e["latency_s"] for e in ev_rows if e["latency_s"] is not None]),
        "healthy_transient": {"transient_windows": win["transient_n"], "scored": win["transient"][0] + win["transient"][1], "unscored": win["transient_unscored"],
                              "scored_fraction": ((win["transient"][0] + win["transient"][1]) / win["transient_n"]) if win["transient_n"] else None,
                              "fpr_scored": _ratio(win["transient"][0], win["transient"][0] + win["transient"][1]),
                              "fpr_steady_healthy": _ratio(win["steady"][0], win["steady"][0] + win["steady"][1]), "transient_s": TRANSIENT_S,
                              "definition": f"fault-free, non-grace windows within {TRANSIENT_S:.0f} s after a scenario stage (the start included); FPR over the scored ones"},
        "breakdowns": {k: {"fpr": _ratio(v["neg"][0], v["neg"][0] + v["neg"][1]), "window_recall_scored_only": _ratio(v["pos"][0], v["pos"][0] + v["pos"][1]),
                           "unscored_fault_windows": v["pos"][2]} for k, v in sorted(grp.items())},
        "classification_extended": {"events_scored": n_single, "per_class": per_class, "macro_f1": float(np.mean(f1s)) if f1s else None,
                                    "balanced_accuracy": float(np.mean(rec)) if rec else None, "confusion": conf,
                                    "abstention": {"coverage": (n_conf / n_single) if n_single else None, "accuracy_when_confident": (n_corr / n_conf) if n_conf else None,
                                                   "coverage_ci95": wilson(n_conf, n_single)},
                                    "calibration": ece([p for p, _ in probs_correct], [c for _, c in probs_correct])},
    }


def score_forecast_horizons(origins: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Forecast bias, MAE, RMSE, interval coverage and mean width per horizon bin and signal, with the persistence MAE for reference."""
    out: Dict[str, Any] = {"horizon_bins_s": [list(b) for b in HORIZON_BINS], "origins": len(origins), "signals": {}}
    for s in SIGNALS:
        res = {}
        for lo, hi in HORIZON_BINS:
            if not origins:
                res[f"{lo}-{hi}"] = None
                continue
            y = np.concatenate([np.asarray(o[s]["y"], float)[lo - 1:hi] for o in origins])
            m = np.concatenate([np.asarray(o[s]["mean"], float)[lo - 1:hi] for o in origins])
            a = np.concatenate([np.asarray(o[s]["lo"], float)[lo - 1:hi] for o in origins])
            b = np.concatenate([np.asarray(o[s]["hi"], float)[lo - 1:hi] for o in origins])
            pe = np.concatenate([np.asarray(o[s]["persistence"], float)[lo - 1:hi] for o in origins])
            ok = np.isfinite(y) & np.isfinite(m)
            e = m[ok] - y[ok]
            okc = ok & np.isfinite(a) & np.isfinite(b)
            res[f"{lo}-{hi}"] = {"n": int(ok.sum()), "bias": float(e.mean()) if e.size else None, "mae": float(np.abs(e).mean()) if e.size else None,
                                 "rmse": float(np.sqrt((e ** 2).mean())) if e.size else None,
                                 "persistence_mae": float(np.abs(pe[ok] - y[ok]).mean()) if e.size else None,
                                 "coverage": float(((y[okc] >= a[okc]) & (y[okc] <= b[okc])).mean()) if okc.any() else None,
                                 "mean_width": float((b[okc] - a[okc]).mean()) if okc.any() else None}
        out["signals"][s] = res
    return out


def score_forecast_paired(origins: Sequence[Dict[str, Any]], *, n_boot: int = 1000, seed: int = 20250102) -> Dict[str, Any]:
    """Model minus persistence, paired over the same origins and horizons, per signal and horizon bin (and all horizons together): MAE and RMSE of both and the
    difference with a cluster-bootstrap 95 % interval over experiments (fixed seed). A negative difference means the model is better. Computed inside the run."""
    out: Dict[str, Any] = {"method": "paired difference (model - persistence) of MAE and RMSE; percentile cluster bootstrap over experiments", "n_boot": n_boot, "seed": seed,
                           "origins": len(origins), "signals": {}}
    if not origins:
        return out
    eids = sorted({o["experiment_id"] for o in origins})
    ix = {e: i for i, e in enumerate(eids)}
    rng = np.random.RandomState(seed)
    W = np.array([np.bincount(rng.randint(0, len(eids), len(eids)), minlength=len(eids)) for _ in range(n_boot)], float)
    bins = [(f"{lo}-{hi}", lo, hi) for lo, hi in HORIZON_BINS] + [("all", 1, FORECAST_H)]
    for sg in SIGNALS:
        res: Dict[str, Any] = {}
        for name, lo, hi in bins:
            A = np.zeros((len(eids), 5))                  # n, sum|em|, sum em^2, sum|ep|, sum ep^2
            for o in origins:
                y = np.asarray(o[sg]["y"], float)[lo - 1:hi]
                m = np.asarray(o[sg]["mean"], float)[lo - 1:hi]
                pe = np.asarray(o[sg]["persistence"], float)[lo - 1:hi]
                ok = np.isfinite(y) & np.isfinite(m) & np.isfinite(pe)
                em, ep = m[ok] - y[ok], pe[ok] - y[ok]
                A[ix[o["experiment_id"]]] += (ok.sum(), np.abs(em).sum(), (em ** 2).sum(), np.abs(ep).sum(), (ep ** 2).sum())

            def stat(w: np.ndarray) -> Tuple[float, float, float, float]:
                t = w @ A
                if t[0] <= 0:
                    return (float("nan"),) * 4
                return t[1] / t[0], t[3] / t[0], float(np.sqrt(t[2] / t[0])), float(np.sqrt(t[4] / t[0]))
            pt = stat(np.ones(len(eids)))
            if not np.isfinite(pt[0]):
                res[name] = None
                continue
            dr = np.array([stat(w) for w in W])
            d_mae, d_rmse = dr[:, 0] - dr[:, 1], dr[:, 2] - dr[:, 3]
            ci = lambda v: [float(np.nanpercentile(v, 2.5)), float(np.nanpercentile(v, 97.5))]  # noqa: E731
            res[name] = {"n": int(A[:, 0].sum()), "mae_model": float(pt[0]), "mae_persistence": float(pt[1]), "mae_diff": {"value": float(pt[0] - pt[1]), "ci95": ci(d_mae)},
                         "rmse_model": float(pt[2]), "rmse_persistence": float(pt[3]), "rmse_diff": {"value": float(pt[2] - pt[3]), "ci95": ci(d_rmse)}}
        out["signals"][sg] = res
    return out


def _jsonable(o: Any) -> Any:
    if isinstance(o, dict):
        return {str(k): _jsonable(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_jsonable(v) for v in o]
    if isinstance(o, np.ndarray):
        return [_jsonable(v) for v in o.tolist()]
    if isinstance(o, (np.floating, float)):
        return None if not np.isfinite(o) else round(float(o), 6)
    if isinstance(o, (np.bool_, bool)):
        return bool(o)
    if isinstance(o, np.integer):
        return int(o)
    return o


def raw_outputs(p1: Dict[str, Dict[str, Any]], origins: Sequence[Dict[str, Any]], label_rows: Sequence[Dict[str, Any]], classes: Dict[str, str]) -> Dict[str, Any]:
    """Everything needed to recompute any statistic offline without reopening the data: per experiment the window times, flags (1 / 0 / null = not scored),
    scores, alarm episodes and their decisions, the ground-truth activity per window (obs = a plant or sensor fault active, link = a link fault), the classes,
    and the forecast origins."""
    gt_all = _label_index(label_rows)
    exps = {}
    for eid, p in p1.items():
        gt = gt_all.get(eid, {})
        g = [gt.get(round(t_, 3)) for t_ in p["t"]]
        exps[eid] = {"t": [round(float(t_), 3) for t_ in p["t"]], "flags": [None if f is None else int(bool(f)) for f in p["flags"]],
                     "scores": [None if (v is None or not np.isfinite(v)) else round(float(v), 5) for v in p["scores"]],
                     "episodes": [[e.start, e.confirm, e.last_flag, e.normal] for e in p["episodes"]], "decisions": _jsonable(p["decisions"]),
                     "obs": [None if x is None else int(bool(x["obs"])) for x in g], "link": [None if x is None else int(bool(x["link"])) for x in g]}
    return {"experiments": exps, "classes": dict(classes), "forecast_origins": _jsonable(list(origins))}


# --------------------------------------------------------------------------------------------- the run
ELAPSED_BIN_S = 60.0
PHYSICAL_UNVERIFIED = ("vhf", "hall_pulses")          # simulation columns whose availability on the physical device is NOT VERIFIED (feature_contract)
BOOTSTRAP_SEED = 20250101


def feature_usage(candidate: Candidate) -> Dict[str, Any]:
    """Which feature columns a candidate reads, flagged against the feature contract: the sim-only columns (raw sample streams the physical device never
    ships), vhf and hall_pulses (availability on the device NOT VERIFIED) and the forbidden model inputs. `uses_sim_only_features` is None when the candidate
    did not declare its columns (undeclared is not the same as clean)."""
    from torqva.simulation import feature_contract as fc
    cols = candidate.feature_columns
    if cols is None:
        return {"declared": False, "columns": None, "uses_sim_only_features": None, "sim_only_columns": [], "physical_unverified_columns": [], "forbidden_columns": []}
    cols = sorted({str(c) for c in cols})
    return {"declared": True, "columns": cols, "uses_sim_only_features": any(c in fc.SIM_ONLY for c in cols),
            "sim_only_columns": [c for c in cols if c in fc.SIM_ONLY], "physical_unverified_columns": [c for c in cols if c in PHYSICAL_UNVERIFIED],
            "forbidden_columns": [c for c in cols if c in fc.FORBIDDEN_MODEL_INPUTS], "schema": fc.FEATURE_SCHEMA_VERSION}


def score_fpr_definitions(phase1: Dict[str, Dict[str, Any]], label_rows: Sequence[Dict[str, Any]], scenarios: Dict[str, Any]) -> Dict[str, Any]:
    """ONE false-positive-rate definition for every comparison. Negatives are the healthy windows: no fault active, not a link-fault window, not inside the
    grace period after a fault. `fpr_all_healthy` = flagged windows / ALL healthy windows of the scored role, an unscored window counting as no alarm.
    Beside it: the scored-only FPR, the steady-only and the healthy-transient FPR (within TRANSIENT_S after a scenario stage), and the FPR by elapsed-time bin
    (60 s bins of the run: the onset prior lets a feature that tracks elapsed time, such as temperature, act as a clock). Per-experiment counts are returned
    for the cluster bootstrap."""
    gt_all = _label_index(label_rows)
    tot = {"all": [0, 0, 0], "steady": [0, 0, 0], "transient": [0, 0, 0]}        # [flagged, not flagged (scored), unscored]
    bins: Dict[str, List[int]] = {}
    per_exp: Dict[str, List[int]] = {}
    for eid, p in phase1.items():
        gt = gt_all.get(eid, {})
        stages = _stage_times(scenarios.get(eid, {}))
        last = -1e9
        c = [0, 0, 0]
        for i, tt_ in enumerate(p["t"]):
            gg = gt.get(round(tt_, 3))
            if gg is None:
                continue
            if gg["obs"]:
                last = tt_
                continue
            if gg["link"] or (tt_ - last) <= GRACE_S:
                continue
            f = p["flags"][i]
            k = 2 if f is None else (0 if f else 1)
            prior = [x for x in stages if x <= tt_]
            kind = "transient" if (bool(prior) and (tt_ - prior[-1]) <= TRANSIENT_S) else "steady"
            lo = int(tt_ // ELAPSED_BIN_S) * int(ELAPSED_BIN_S)
            b = bins.setdefault(f"{lo}-{lo + int(ELAPSED_BIN_S)}s", [0, 0, 0])
            for d in (tot["all"], tot[kind], b, c):
                d[k] += 1
        per_exp[eid] = c
    def rate(c, scored_only=False):
        n = c[0] + c[1] + (0 if scored_only else c[2])
        return {**_ratio(c[0], n), "healthy_windows": c[0] + c[1] + c[2], "scored": c[0] + c[1], "unscored": c[2]}
    return {"definition": ("window FPR over ALL healthy windows of the scored role (unscored counted as no alarm); healthy = no fault active, not a link-fault window, "
                           f"not within {GRACE_S:.0f} s after a fault"),
            "fpr_all_healthy": rate(tot["all"]), "fpr_scored_healthy": rate(tot["all"], True), "fpr_steady": rate(tot["steady"], True),
            "fpr_healthy_transient": rate(tot["transient"], True),
            "fpr_by_elapsed_time": {k: rate(v) for k, v in sorted(bins.items(), key=lambda kv: int(kv[0].split("-")[0]))},
            "elapsed_bin_s": ELAPSED_BIN_S, "per_experiment_healthy": per_exp}


def bootstrap_ci(ext: Dict[str, Any], fpr: Dict[str, Any], *, n_boot: int = 1000, seed: int = BOOTSTRAP_SEED, alpha: float = 0.05) -> Dict[str, Any]:
    """Cluster bootstrap over experiments (windows and events of one experiment are not independent) with a FIXED seed, for the all-healthy window FPR,
    scored-window recall, event recall (all events) and macro F1 (recomputed from the resampled confusion). Percentile intervals."""
    pe = fpr["per_experiment_healthy"]
    eids = sorted(set(pe) | {e["eid"] for e in ext["event_rows"]} | set(ext["per_experiment_windows"]))
    n = len(eids)
    if n == 0:
        return {"n_clusters": 0}
    ix = {e: i for i, e in enumerate(eids)}
    H = np.zeros((n, 3))
    for e, c in pe.items():
        H[ix[e]] = c
    R = np.zeros((n, 2))                                              # scored fault windows: flagged, scored
    for e, c in ext["per_experiment_windows"].items():
        R[ix[e]] = (c["pos"][0], c["pos"][0] + c["pos"][1])
    E = np.zeros((n, 2))                                              # events, detected
    labels = [h.value for h in HYPS]
    cats = labels + ["abstain", "not_decided", "missed"]
    C = np.zeros((n, len(labels), len(cats)))
    for r in ext["event_rows"]:
        i = ix[r["eid"]]
        E[i] += (1, 1 if r["detected"] else 0)
        if r.get("cls") is not None:
            C[i, labels.index(r["true_hyp"]), cats.index(r["cls"])] += 1

    def stats(w: np.ndarray) -> Tuple[float, float, float, float]:
        h = w @ H
        fp = h[0] / h.sum() if h.sum() else float("nan")
        rr = w @ R
        rec = rr[0] / rr[1] if rr[1] else float("nan")
        ee = w @ E
        er = ee[1] / ee[0] if ee[0] else float("nan")
        conf = np.tensordot(w, C, axes=1)
        f1s = []
        for a in range(len(labels)):
            n_true = conf[a].sum()
            if not n_true:
                continue
            tp = conf[a, a]
            n_pred = conf[:, a].sum()
            pr = tp / n_pred if n_pred else None
            rc = tp / n_true
            f1s.append((2 * pr * rc / (pr + rc)) if (pr is not None and pr + rc > 0) else 0.0)
        return float(fp), float(rec), float(er), (float(np.mean(f1s)) if f1s else float("nan"))

    point = stats(np.ones(n))
    rng = np.random.RandomState(seed)
    draws = np.array([stats(np.bincount(rng.randint(0, n, n), minlength=n).astype(float)) for _ in range(n_boot)])
    names = ("fpr_all_healthy", "window_recall_scored", "event_recall_all_events", "macro_f1")
    out = {"method": "cluster bootstrap over experiments, percentile interval", "n_clusters": n, "n_boot": n_boot, "seed": seed, "level": 1 - alpha}
    for k, nm in enumerate(names):
        col = draws[:, k]
        col = col[np.isfinite(col)]
        out[nm] = {"value": point[k] if np.isfinite(point[k]) else None,
                   "ci95": [float(np.percentile(col, 100 * alpha / 2)), float(np.percentile(col, 100 * (1 - alpha / 2)))] if col.size else None}
    return out


def _check_roles(fit_role, select_role, calibrate_role) -> None:
    for r in (fit_role, select_role, calibrate_role):
        if r and is_guarded_role(r):
            raise SplitAccessError(f"role {r!r} may not be used to fit, select or calibrate")


def fit_candidate(candidate: Candidate, source: Any, *, fit_role: str = "train", select_role: Optional[str] = "val", calibrate_role: Optional[str] = "cal",
                  progress: Optional[Callable[[float, str], None]] = None, fit_ids: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    """Fit, select and calibrate a candidate ONCE on unguarded roles. Returns the harness info (what was fitted on what)."""
    _check_roles(fit_role, select_role, calibrate_role)
    train = load_split(source, fit_role)
    if fit_ids is not None:                                           # a nested subset of the training experiments (learning curve)
        keep = set(fit_ids)
        train.ids = [e for e in train.ids if e in keep]
    info: Dict[str, Any] = {"fit_role": fit_role, "fit_experiments": len(train.ids)}
    if progress:
        progress(0.05, "fit")
    sel = cal = None
    if select_role:
        try:
            sel = load_split(source, select_role)
        except KeyError:
            sel = None
    info["_fit_info"] = candidate.fit(train, sel if (sel is not None and sel.ids) else None)
    if sel is not None and sel.ids:
        info["select"] = candidate.select(sel)
    if calibrate_role:
        try:
            cal = load_split(source, calibrate_role)
        except KeyError:
            cal = None
    if cal is not None and cal.ids:
        info["calibrate"] = candidate.calibrate(cal)
    return info


def score_candidate(candidate: Candidate, target: SplitData, score_role: str, info: Dict[str, Any], *, select_role: Optional[str] = "val", final: bool = False,
                    t0: Optional[float] = None, progress: Optional[Callable[[float, str], None]] = None, cancel: Optional[threading.Event] = None,
                    keep_raw: bool = False) -> Dict[str, Any]:
    """Score an already fitted candidate on an already opened split (phase 1 sees telemetry only; labels are opened afterwards)."""
    t0 = time.perf_counter() if t0 is None else t0
    info = dict(info)
    fit_info = info.pop("_fit_info", None)
    if progress:
        progress(0.4, f"phase 1 on {score_role}")
    rows = target.rows()
    # What a candidate is given: no experiment id (opaque tokens, shuffled order) and no absolute time (a seeded per-experiment offset is added to t; a model
    # may use differences of t, not its value). The scorer works on the true times.
    rng = np.random.RandomState(int(hashlib.sha256((target.dataset_id + "|" + score_role).encode()).hexdigest()[:8], 16))
    order = list(target.ids)
    rng.shuffle(order)
    tok = {e: f"x{k:05d}" for k, e in enumerate(order)}
    off = {e: float(int(rng.uniform(1000, 200000))) for e in target.ids}
    blind = {e: [{**{k: v for k, v in r.items() if k != "experiment_id"}, "t": float(r["t"]) + off[e]} for r in rows[e]] for e in target.ids}
    p1: Dict[str, Dict[str, Any]] = {}
    for eid in order:
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        rr = blind[eid]
        flags, scores, aux = candidate.detect(rr)
        eps = episodes_from_flags(flags)
        decisions = [candidate.classify(rr, flags, scores, aux, e) for e in eps]
        p1[eid] = {"t": [float(r["t"]) for r in rows[eid]], "flags": flags, "scores": scores, "episodes": eps, "decisions": decisions}
    origins = []
    if type(candidate).forecast is not Candidate.forecast:
        inv = {v: k for k, v in tok.items()}
        for o in candidate.forecast({tok[e]: blind[e] for e in target.ids}):
            e = inv[o["experiment_id"]]
            origins.append({**o, "experiment_id": e, "t": float(o["t"]) - off[e]})
    if progress:
        progress(0.8, "phase 2: scoring against ground truth")
    labels = target.labels()
    res = score_detection(p1, labels, target.classes)
    res["extended"] = score_extended(p1, labels, target.classes, target.scenarios(), target.experiment_meta())
    res["fpr_definitions"] = score_fpr_definitions(p1, labels, target.scenarios())
    res["bootstrap"] = bootstrap_ci(res["extended"], res["fpr_definitions"])
    res["feature_usage"] = feature_usage(candidate)
    if origins:
        res["forecast"] = score_forecast(origins, labels, True)
        res["forecast_by_horizon"] = score_forecast_horizons(origins)
        res["forecast_paired"] = score_forecast_paired(origins)
    if keep_raw:
        res["raw"] = raw_outputs(p1, origins, labels, target.classes)
    res.update({"label": LABEL, "provenance": "SIMULATED", "schema": "torqva.sim.evaluation/2", "candidate": candidate.name, "score_role": score_role,
                "dataset_id": target.dataset_id, "n_experiments": len(target.ids), "n_windows": int(sum(len(v) for v in rows.values())),
                "fit": fit_info, "harness": info, "selection_split_used_for_scoring": bool(select_role and score_role == select_role),
                "final": bool(final), "wall_s": round(time.perf_counter() - t0, 2)})
    if progress:
        progress(1.0, "done")
    return res


def run_candidate(candidate: Candidate, source: Any, *, score_role: str = "val", final: bool = False, access_log: Optional[Any] = None, purpose: str = "",
                  allow_repeat: bool = False, fit_role: str = "train", select_role: Optional[str] = "val", calibrate_role: Optional[str] = "cal",
                  progress: Optional[Callable[[float, str], None]] = None, cancel: Optional[threading.Event] = None,
                  fit_ids: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    """Fit the candidate on `fit_role`, select on `select_role`, calibrate on `calibrate_role`, then score it on `score_role`. Returns the labelled result.

    The guard runs FIRST, before any file is read: a guarded score_role without final=True raises SplitAccessError, and a guarded role as a fit, select or
    calibrate role is refused. Phase 1 (candidate.detect / classify / forecast) sees telemetry rows only; labels are opened afterwards, by the scorer.
    When score_role equals select_role the result carries `selection_split_used_for_scoring: true` (the numbers are development numbers, not an
    independent estimate)."""
    _check_roles(fit_role, select_role, calibrate_role)
    if is_guarded_role(score_role) and not final:
        raise SplitAccessError(f"role {score_role!r} is guarded: it may be opened only once, in the final run (final=True with a purpose)")
    t0 = time.perf_counter()
    info = fit_candidate(candidate, source, fit_role=fit_role, select_role=select_role, calibrate_role=calibrate_role, progress=progress, fit_ids=fit_ids)
    target = load_split(source, score_role, final=final, access_log=access_log, candidate=candidate.name, purpose=purpose, allow_repeat=allow_repeat)
    return score_candidate(candidate, target, score_role, info, select_role=select_role, final=final, t0=t0, progress=progress, cancel=cancel)


def run_candidates(candidates: Sequence[Candidate], source: Any, *, score_roles: Sequence[str], final: bool = False, access_log: Optional[Any] = None,
                   purpose: str = "", role_map: Optional[Dict[str, str]] = None, fit_role: str = "train", select_role: Optional[str] = "val",
                   calibrate_role: Optional[str] = "cal", progress: Optional[Callable[[str], None]] = None,
                   cancel: Optional[threading.Event] = None, keep_raw: bool = False) -> Dict[str, Any]:
    """The final-run entry point: fit / select / calibrate EVERY candidate once on unguarded roles, then open each score role ONCE (one access-log line per
    guarded role, repeats refused) and score all candidates on that single opening. `role_map` substitutes the split that is actually opened for a role name
    (the dry run maps every guarded role to `val`, so the whole path runs without opening held-out data). Returns {"fit": {name: info}, "results": {role: {name: result}}}."""
    names = [c.name for c in candidates]
    if len(set(names)) != len(names):
        raise ValueError("candidate names must be unique")
    for r in (fit_role, select_role, calibrate_role):
        if r and is_guarded_role(r):
            raise SplitAccessError(f"role {r!r} may not be used to fit, select or calibrate")
    role_map = role_map or {}
    for r in score_roles:
        if is_guarded_role(role_map.get(r, r)) and not final:
            raise SplitAccessError(f"role {r!r} is guarded: it may be opened only once, in the final run (final=True with a purpose)")
    t0 = time.perf_counter()
    infos: Dict[str, Dict[str, Any]] = {}
    for c in candidates:
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        infos[c.name] = fit_candidate(c, source, fit_role=fit_role, select_role=select_role, calibrate_role=calibrate_role)
        if progress:
            progress(f"fitted {c.name}")
    out: Dict[str, Dict[str, Any]] = {}
    for role in score_roles:
        real = role_map.get(role, role)
        target = load_split(source, real, final=final, access_log=access_log, candidate="*" + ",".join(names), purpose=purpose)
        out[role] = {}
        for c in candidates:
            res = score_candidate(c, target, real, infos[c.name], select_role=select_role, final=final, cancel=cancel, keep_raw=keep_raw)
            res["requested_role"] = role
            out[role][c.name] = res
            if progress:
                progress(f"scored {c.name} on {role}" + (f" (stand-in: {real})" if real != role else ""))
    return {"fit": {n: i.get("_fit_info") for n, i in infos.items()}, "results": out, "wall_s": round(time.perf_counter() - t0, 1)}
