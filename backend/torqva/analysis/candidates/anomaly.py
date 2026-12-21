"""Phase 2 anomaly-detection candidates for torqva-ai-bench-v1 (SIMULATION only; nothing here has seen a physical motor).

ExistingRatioCandidate  (a)/(b): the EXISTING engine-fitted detector. Flag rule `value/threshold > k`; k = 1 reproduces the shipped rule (a); k from the
                        `cal` split (quantile of the healthy cal-window ratios) is the held-out threshold calibration (b).
RobustRegimeCandidate   (c)/(d): numpy-only per-(speed bin, motion state, noise regime) median/MAD baseline with a shrunk covariance and a squared Mahalanobis score.
                        * noise regime: ESTIMATED causally from the signal (running median of |first difference| of the bus current over the last 60 windows;
                          it separates noise 0.6 / 1.0 / 2.0 on train). `noise_scale` is never read.
                        * motion state (gate="transient_aware"): steady / accelerating / decelerating, from setpoint and measured rpm only; a transient window is scored
                          against a baseline learned from HEALTHY transient windows (not against the steady baseline).
                        * smoothing: optional EWMA of the per-window ratio (temporal persistence on top of the harness's 5-in-a-row episode rule).
                        * threshold: per-model P99.5 of the train fit scores, then a global factor k set on `cal` (quantile of healthy cal ratios) or fixed at 1.5.
The candidates read only telemetry columns that the detector features need (declared in `feature_columns`).
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from torqva.analysis import sim_evaluation as se
from torqva.analysis.detection import ABS_SCALE_FLOOR, REL_SCALE_FLOOR
from torqva.analysis.thermal_v2 import ThermalTrackerV2
from torqva.simulation.sim import FEATURES

NOISE_WINDOW = 60
NOISE_MIN = 20
STEADY_TOL = 0.03


# ------------------------------------------------------------------------------------------------------------ shared helpers
def healthy_mask(labels: Sequence[Dict[str, Any]], ids: Sequence[str], rows: Dict[str, List[Dict[str, Any]]]) -> Dict[str, np.ndarray]:
    """Per experiment, the harness's `healthy` windows (no fault active, not a link window, more than GRACE_S after a fault) used for calibration."""
    gt_all = se._label_index(labels)
    out = {}
    for e in ids:
        gt = gt_all.get(e, {})
        last, m = -1e9, []
        for r in rows[e]:
            t = r["t"]
            g = gt.get(round(t, 3))
            if g is None:
                m.append(False)
            elif g["obs"]:
                last = t
                m.append(False)
            else:
                m.append(not (g["link"] or (t - last) <= se.GRACE_S))
        out[e] = np.array(m, bool)
    return out


def pre_onset_mask(labels: Sequence[Dict[str, Any]], ids: Sequence[str], rows: Dict[str, List[Dict[str, Any]]]) -> Dict[str, np.ndarray]:
    """Training rule of fit_from_dataset: healthy windows are the whole healthy experiment or the pre-onset part of a faulty one."""
    gt_all = se._label_index(labels)
    out = {}
    for e in ids:
        gt = gt_all.get(e, {})
        last, m = -1e9, []
        for r in rows[e]:
            g = gt.get(round(r["t"], 3), {})
            if g.get("obs"):
                last = r["t"]
            m.append(bool(not g.get("obs") and not g.get("link") and last < 0))
        out[e] = np.array(m, bool)
    return out


def noise_series(rows: Sequence[Dict[str, Any]]) -> np.ndarray:
    """Causal noise estimate per window: median of |delta current| over the last NOISE_WINDOW windows (NaN until NOISE_MIN differences exist)."""
    x = np.array([np.nan if r.get("current") is None else float(r["current"]) for r in rows])
    d = np.abs(np.diff(x, prepend=np.nan))
    out = np.full(len(x), np.nan)
    for i in range(len(x)):
        w = d[max(0, i - NOISE_WINDOW + 1): i + 1]
        w = w[np.isfinite(w)]
        if len(w) >= NOISE_MIN:
            out[i] = np.median(w)
    return out


def _quantile_ratio(vals: np.ndarray, q: float) -> float:
    return float(np.quantile(vals, q)) if len(vals) else 1.0


# ------------------------------------------------------------------------------------------------------------ (a) / (b)
class ExistingRatioCandidate(se.ExistingModelsCandidate):
    """The shipped detector with the flag rule `value / threshold > k`. cal_q None: k = 1 (the shipped rule, candidate (a)); cal_q set: k is the cal_q
    quantile of the healthy cal-window ratios, floored at `k_floor` (candidate (b))."""

    def __init__(self, cal_q: Optional[float] = None, k_floor: float = 0.0, thermal: str = "fit", drop_features: Tuple[str, ...] = ()):
        super().__init__("engine_fitted", thermal=thermal, drop_features=drop_features, forecast=False)
        self.cal_q, self.k_floor, self.k = cal_q, k_floor, 1.0
        self.name = "p2:existing" + (f":cal{cal_q}" if cal_q is not None else "") + (":novhf" if "vhf" in drop_features else "") + (f":thermal={thermal}" if thermal != "fit" else "")
        self.ratios: Optional[np.ndarray] = None

    def select(self, val):
        return None

    def _ratios(self, rows):
        _, scores, _ = super().detect(rows)
        return scores

    def calibrate(self, cal):
        if self.cal_q is None:
            return None
        rows = cal.rows()
        hm = healthy_mask(cal.labels(), cal.ids, rows)
        vals = []
        for e in cal.ids:
            s = np.array([np.nan if v is None else v for v in self._ratios(rows[e])])
            vals.append(s[hm[e] & np.isfinite(s)])
        self.ratios = np.concatenate(vals)
        self.k = max(self.k_floor, _quantile_ratio(self.ratios, self.cal_q))
        return {"k": self.k, "cal_healthy_scored_windows": int(len(self.ratios)), "cal_q": self.cal_q, "calibrated_on": cal.role}

    def detect(self, rows):
        flags, scores, aux = super().detect(rows)
        flags = [None if s is None else bool(s > self.k) for s in scores]
        return flags, [None if s is None else s / self.k for s in scores], aux

    def classify(self, rows, flags, scores, aux, episode):
        return None


# ------------------------------------------------------------------------------------------------------------ (c) / (d)
class RobustRegimeCandidate(se.Candidate):
    feature_columns = tuple(f for f in ("rpm", "setpoint", "driven", "valid", "duty", "voltage", "current", "power", "housing", "ambient", "vib_rms", "v1x", "v2x", "v3x", "vhf"))

    def __init__(self, *, noise: bool = True, gate: str = "steady", thermal: str = "off", cal_q: Optional[float] = 0.995, k_fixed: float = 1.5,
                 smooth: float = 0.0, k_min: float = 0.0, n_regimes: int = 3, min_fit: int = 30, shrink: float = 0.1, bin_w: float = 300.0, tag: str = "",
                 drop_features: Tuple[str, ...] = ()):
        if gate not in ("steady", "transient_aware") or thermal not in ("off", "v2"):
            raise ValueError("gate in (steady, transient_aware); thermal in (off, v2)")
        self.noise, self.gate, self.thermal_mode, self.cal_q, self.k_fixed = noise, gate, thermal, cal_q, k_fixed
        self.k_min = k_min
        self.drop = tuple(drop_features)
        if "vhf" in self.drop:
            self.feature_columns = tuple(c for c in type(self).feature_columns if c != "vhf")      # vhf (simulation-only) is neither read nor modelled
        self.smooth, self.R, self.min_fit, self.shrink, self.bin_w = smooth, (n_regimes if noise else 1), min_fit, shrink, bin_w
        self.name = tag or f"p2:robust:noise={int(noise)}:gate={gate}:thermal={thermal}:cal={cal_q}:smooth={smooth}"
        self.models: Dict[Tuple[int, int, int], Dict[str, Any]] = {}
        self.centers: Optional[np.ndarray] = None
        self.tt: Optional[ThermalTrackerV2] = None
        self.k = k_fixed
        self.info: Dict[str, Any] = {}

    # ---- per-experiment preparation (causal: window i uses rows <= i only)
    def _prep(self, rows):
        ws = [se.row_to_window(r) for r in rows]
        if self.tt is not None and ws:
            self.tt.reset(ws[0].housing if np.isfinite(ws[0].housing) else 22.0)
        for w in ws:
            if self.tt is not None and np.isfinite(w.housing) and np.isfinite(w.current):
                self.tt.update(w)
        X = np.array([w.features() for w in ws]) if ws else np.zeros((0, len(FEATURES)))
        for f in self.drop:
            X[:, FEATURES.index(f)] = 0.0          # constant column: z = 0, no information, no effect on the covariance beyond the shrinkage
        rpm = np.array([w.rpm for w in ws]); sp = np.array([w.setpoint for w in ws])
        ok = np.array([bool(w.valid and w.driven and w.setpoint > 0) for w in ws]) & np.isfinite(X).all(axis=1) & np.isfinite(rpm)
        gap = (rpm - sp) / np.maximum(sp, 1.0)
        state = np.where(np.abs(gap) < STEADY_TOL, 0, np.where(gap < 0, 1, 2))
        if self.gate == "steady":
            ok &= state == 0
        binx = np.where(state == 0, np.floor(sp / self.bin_w), np.floor(np.nan_to_num(rpm) / self.bin_w)).astype(int)
        nh = noise_series(rows) if self.noise else np.zeros(len(ws))
        return ws, X, ok, state, binx, nh

    def _regime(self, nh: np.ndarray) -> np.ndarray:
        if not self.noise:
            return np.zeros(len(nh), int)
        lg = np.log(np.maximum(nh, 1e-9))
        reg = np.argmin(np.abs(lg[:, None] - self.centers[None, :]), axis=1)
        return np.where(np.isfinite(nh), reg, -1)

    # ---- fit
    def fit(self, train, val=None):
        rows = train.rows()
        pre = pre_onset_mask(train.labels(), train.ids, rows)
        if self.thermal_mode == "v2":
            seqs = []
            for e in train.ids:
                ws = [se.row_to_window(r) for r, m in zip(rows[e], pre[e]) if m]
                if len(ws) >= 60:
                    seqs.append(ws)
            self.tt = ThermalTrackerV2()
            ok = self.tt.fit_sequences(seqs)
            self.info["thermal"] = self.tt.info()
            if not ok:
                self.tt = None                       # loud: info carries the reason; thermal_resid stays 0
        prepped = {e: self._prep(rows[e]) for e in train.ids}
        if self.noise:
            lg = np.log(np.maximum(np.concatenate([p[5][(pre[e]) & np.isfinite(p[5])] for e, p in prepped.items()]), 1e-9))
            c = np.quantile(lg, np.linspace(0.17, 0.83, self.R))
            for _ in range(25):
                a = np.argmin(np.abs(lg[:, None] - c[None, :]), axis=1)
                c = np.array([lg[a == i].mean() if (a == i).any() else c[i] for i in range(self.R)])
            self.centers = np.sort(c)
        groups: Dict[Tuple[int, int, int], List[np.ndarray]] = {}
        for e, (ws, X, ok, state, binx, nh) in prepped.items():
            reg = self._regime(nh)
            for i in np.where(ok & pre[e] & (reg >= 0))[0]:
                groups.setdefault((int(binx[i]), int(state[i]), int(reg[i])), []).append(X[i])
        self.models = {}
        for key, lst in groups.items():
            if len(lst) >= self.min_fit:
                self.models[key] = self._fit_model(np.vstack(lst))
        self.info.update({"models": len(self.models), "fit_windows": int(sum(len(v) for v in groups.values())), "noise_centers_log": None if self.centers is None else [round(float(c), 3) for c in self.centers],
                          "keys_by_state": {str(s): int(sum(1 for k in self.models if k[1] == s)) for s in (0, 1, 2)}})
        return self.info

    def _fit_model(self, X: np.ndarray) -> Dict[str, Any]:
        center = np.median(X, axis=0)
        mad = 1.4826 * np.median(np.abs(X - center), axis=0)
        floor = np.array([max(ABS_SCALE_FLOOR.get(f, 0.0), REL_SCALE_FLOOR * abs(c)) for f, c in zip(FEATURES, center)])
        scale = np.maximum(mad, floor) + 1e-6
        Z = (X - center) / scale
        cov = np.cov(np.clip(Z, -3.0, 3.0), rowvar=False)
        cov = (1 - self.shrink) * cov + self.shrink * np.eye(cov.shape[0])
        prec = np.linalg.inv(cov)
        d = np.einsum("ij,jk,ik->i", Z, prec, Z)
        return {"center": center, "scale": scale, "prec": prec, "thr": float(np.percentile(d, 99.5)), "n": len(X)}

    # ---- scoring
    def _model_for(self, key):
        m = self.models.get(key)
        if m is not None:
            return m
        for db in (-1, 1):                        # nearest neighbouring speed bin, same motion state and noise regime
            m = self.models.get((key[0] + db, key[1], key[2]))
            if m is not None:
                return m
        return None

    def _ratios(self, rows) -> Tuple[np.ndarray, Any]:
        ws, X, ok, state, binx, nh = self._prep(rows)
        reg = self._regime(nh)
        out = np.full(len(ws), np.nan)
        Z = np.full((len(ws), X.shape[1]), np.nan)
        for i in np.where(ok & (reg >= 0))[0]:
            m = self._model_for((int(binx[i]), int(state[i]), int(reg[i])))
            if m is None:
                continue
            z = (X[i] - m["center"]) / m["scale"]
            Z[i] = z
            out[i] = float(z @ m["prec"] @ z) / m["thr"]
        if self.smooth > 0:
            s = np.nan
            sm = np.full(len(out), np.nan)
            for i, v in enumerate(out):
                if np.isfinite(v):
                    s = v if not np.isfinite(s) else (1 - self.smooth) * s + self.smooth * v
                    sm[i] = s
            out = sm
        return out, {"state": state, "Z": Z, "t": np.array([w.t for w in ws])}

    def calibrate(self, cal):
        if self.cal_q is None:
            return None
        rows = cal.rows()
        hm = healthy_mask(cal.labels(), cal.ids, rows)
        vals = []
        for e in cal.ids:
            r, _ = self._ratios(rows[e])
            vals.append(r[hm[e] & np.isfinite(r)])
        v = np.concatenate(vals)
        self.k = max(self.k_min, _quantile_ratio(v, self.cal_q))
        return {"k": self.k, "cal_healthy_scored_windows": int(len(v)), "cal_q": self.cal_q, "calibrated_on": cal.role}

    def detect(self, rows):
        r, aux = self._ratios(rows)
        flags = [None if not np.isfinite(v) else bool(v > self.k) for v in r]
        return flags, [None if not np.isfinite(v) else float(v / self.k) for v in r], aux


# ------------------------------------------------------------------------------------------------------------ (e) Page 2 SIM Layer B
class PageTwoLayerB(se.Candidate):
    """The SIMULATION Layer B (rolling median/MAD robust z, EWMA, CUSUM) of `intelligence/anomaly.py AnomalyEngine`, scored through the harness.
    It runs the engine's own offline path (`analyze_session`) on a session written from the experiment rows (the columns that file format carries:
    rpm, current, voltage, power, housing, duty, vib_rms; the engine's SIM_TRACKED v1x, v2x, v3x, vhf are NOT in that format), with Layers A and D
    disabled so only Layer B can fire (Layer C is not part of the offline path). A window is flagged when Layer B reports a finding that the Page 8
    counting rule counts (severity warn/crit on a process signal) at that window. No training: the engine adapts within the experiment."""
    name = "p2:page2_layer_b"
    feature_columns = ("rpm", "current", "voltage", "power", "housing", "duty", "vib_rms")

    def __init__(self):
        import tempfile
        from pathlib import Path
        self._root = Path(tempfile.mkdtemp(prefix="p2_layerb_"))
        self._n = 0
        self._eng = None

    def _engine(self):
        if self._eng is None:
            from types import SimpleNamespace
            import time as _t
            from torqva.intelligence import anomaly as AN
            from torqva.intelligence.benchmark import counted

            cap: Dict[float, bool] = {}

            class _B(AN.AnomalyEngine):
                def _layer_a_rules(self, *a, **k):
                    return []

                def _layer_d_gradual(self, *a, **k):
                    return []

                def _layer_b_stats(self, mode, st, vals, hist, regime, ref, is_new, now):
                    sigs, hits = super()._layer_b_stats(mode, st, vals, hist, regime, ref, is_new, now)
                    cap[round(float(now), 3)] = bool(counted(hits))
                    return sigs, hits

            iso = SimpleNamespace(sessions_dir=self._root, wall=_t.time, registry=None, service=SimpleNamespace(orch=None, bridge=None))
            self._eng, self._cap = _B(iso, wall=_t.time), cap
        return self._eng

    def detect(self, rows):
        from torqva.intelligence.benchmark import write_session
        eng = self._engine()
        self._n += 1
        sid = f"s{self._n:06d}"
        self._cap.clear()
        r2 = [{"t": float(r["t"]), **{k: (r.get(k) if r.get("valid", True) else None) for k in self.feature_columns}} for r in rows]
        write_session(self._root, sid, r2)
        eng.analyze_session("SIMULATION", sid)
        import shutil
        shutil.rmtree(self._root / sid, ignore_errors=True)
        flags = [bool(self._cap.get(round(float(r["t"]), 3), False)) if r.get("valid", True) else None for r in rows]
        return flags, [1.0 if f else 0.0 if f is not None else None for f in flags], None
