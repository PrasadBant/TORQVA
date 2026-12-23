"""Authoritative Page 3 — Failure Prediction & Adaptive Forecasting Engine.

Implements TORQVA's 4-layer hybrid passive forecasting architecture across PHYSICAL and SIMULATION modes:
  Layer A — Statistical time-series forecasting (Persistence, Damped Holt / local linear trend with rolling-origin selection)
  Layer B — Physics-informed forecasting (Calibrated 1st-order thermal RC model Cth * dT/dt = Pheat - T/Rth + offset; electrical power/energy integration)
  Layer C — Validated ML residual / autoregressive Ridge model (enabled ONLY when chronological validation improves over statistical baselines)
  Layer D — Adaptive model & horizon selector + split-conformal / empirical residual uncertainty intervals

Strict engineering & honesty boundaries:
- Passive only: never commands the motor, changes PWM, starts active diagnostic tests, or creates unnecessary blockers.
- Mode isolated: PHYSICAL and SIMULATION maintain separate forecast histories, verification logs, warnings, and calibrated parameters.
- No fabricated metrics: never predicts bearing RUL, failure dates, torque, or efficiency without validated models; never treats ADXL345 accel_variability as vibration RMS; never replaces missing/stale outcomes with zero during verification.
- Immutable forecasts: stored at issue time; evaluated chronologically only as matching future observations arrive.
"""
from __future__ import annotations

import collections
import copy
import math
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

import torqva.safety.operating_policy as _operating_policy
from torqva.intelligence.snapshots import Frozen, load_json_store, write_json_atomic
from torqva.intelligence import measurements as M
from torqva.intelligence import recordings as REC
from torqva.telemetry.device_state import classify_operating_severity, operating_envelope_dict

REGULAR_RPM_MAX = float(getattr(_operating_policy, "REGULAR_RPM_MAX", 2400.0))
NOMINAL_RPM_MAX = float(getattr(_operating_policy, "NOMINAL_RPM_MAX", 3000.0))
OVERSPEED_WARN_RPM = float(getattr(_operating_policy, "OVERSPEED_WARN_RPM", 3150.0))
OVERSPEED_PROTECT_RPM = float(getattr(_operating_policy, "OVERSPEED_PROTECT_RPM", 3600.0))

PHYS_TARGETS = ("housing", "current", "rpm", "voltage", "power", "heating_rate", "speed_stability", "accel_variability", "vib_rms", "energy", "sound_dbfs")
SIM_TARGETS = ("housing", "current", "rpm", "voltage", "power", "vib_rms", "energy")

SUPPORTED_HORIZONS = (10, 30, 60, 300, 900)
MAX_STORED_FORECASTS = 160
MAX_STORED_WARNINGS = 120
REFRESH_COOLDOWN_S = 5.0

NOISE_FLOOR: Dict[str, float] = {
    "housing": 0.20,
    "current": 0.06,
    "rpm": 12.0,
    "voltage": 0.15,
    "power": 1.5,
    "heating_rate": 0.35,
    "speed_stability": 0.6,
    "accel_variability": 0.015,
    "sound_dbfs": 2.5,
    "vib_rms": 0.012,
    "energy": 5.0,
}

UNITS: Dict[str, str] = {k: (M.LABELS.get(k) or (k, ""))[1] for k in set(PHYS_TARGETS) | set(SIM_TARGETS)}
LABELS: Dict[str, str] = {k: (M.LABELS.get(k) or (k, ""))[0] for k in set(PHYS_TARGETS) | set(SIM_TARGETS)}


def _fin(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _r(x: Optional[float], d: int = 3) -> Optional[float]:
    if x is None or not _fin(x):
        return None
    return round(float(x), d)


def _safe_limits() -> Dict[str, Any]:
    try:
        from torqva.safety.limits_manager import limits_mgr
        raw = limits_mgr.get_limits().get("limits", {})
        return raw if isinstance(raw, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _limit_val(limits: Dict[str, Any], key: str, default: float, aliases: Sequence[str] = ()) -> float:
    for k in (key, *aliases):
        e = limits.get(k)
        if isinstance(e, dict) and e.get("enabled", True) and _fin(e.get("value")):
            return float(e["value"])
    return default


def _h_bucket(h_s: int) -> str:
    return "short" if h_s <= 30 else ("mid" if h_s <= 120 else "long")


def _threshold_specs(
    mode: str,
    limits: Dict[str, Any],
    ref_info: Optional[Dict[str, Any]] = None,
    *,
    meas: Optional[Dict[str, Any]] = None,
    history: Sequence[Dict[str, Any]] = (),
) -> Dict[str, Dict[str, Any]]:
    """Build hardware-aligned diagnostic warning vs firmware protection thresholds separately from validated references."""
    t_stop = _limit_val(limits, "temp", 60.0, ("temp_trip_c",))
    # Firmware torqva_limits.h pre-trip temp_warn_c is 50.0 C (10 C below 60 C stop)
    t_warn = _limit_val(limits, "temp_warn_c", max(45.0, min(50.0, t_stop - 10.0)))
    c_stop = _limit_val(limits, "current", 4.0, ("current_trip_a",))
    # Diagnostic early-warning at 87.5% of sustained over-current trip (3.5 A before 4.0 A trip)
    c_warn = _limit_val(limits, "current_warn_a", round(c_stop * 0.875, 2))
    active_sig = ((ref_info or {}).get("active") or {}).get("signals") or {}
    v_min, v_max, _ = M.resolve_voltage_bounds(limits=limits, meas=meas, history=history, ref_summary=active_sig)
    v_mid = round(0.5 * (v_min + v_max), 3)
    v_half = round(0.5 * (v_max - v_min), 3)
    rpm_nom_max = _limit_val(limits, "rpm", NOMINAL_RPM_MAX, ("max_rpm",))
    rpm_warn = max(rpm_nom_max, OVERSPEED_WARN_RPM)
    return {
        "housing": {
            "warn": round(t_warn, 2),
            "crit": round(t_stop, 2),
            "direction": "above",
            "category": "diagnostic_warning_threshold",
            "protection_note": f"Early warning {t_warn:.1f} °C (10 °C below firmware stop {t_stop:.1f} °C)",
            "operating_reference": active_sig.get("housing"),
        },
        "current": {
            "warn": round(c_warn, 2),
            "crit": round(c_stop, 2),
            "direction": "above",
            "category": "diagnostic_warning_threshold",
            "protection_note": f"Early warning {c_warn:.2f} A (below sustained trip {c_stop:.1f} A)",
            "operating_reference": active_sig.get("current"),
        },
        "rpm": {
            "warn": round(rpm_warn, 1),
            "crit": round(max(rpm_warn, OVERSPEED_PROTECT_RPM), 1),
            "regular_max": round(REGULAR_RPM_MAX, 1),
            "nominal_max": round(rpm_nom_max, 1),
            "direction": "above",
            "category": "operating_envelope_limit",
            "protection_note": f"Regular 0–{REGULAR_RPM_MAX:.0f} RPM, extended {REGULAR_RPM_MAX:.0f}–{rpm_nom_max:.0f} RPM (overspeed warn {rpm_warn:.0f} rpm, protect {OVERSPEED_PROTECT_RPM:.0f} rpm)",
            "operating_reference": active_sig.get("rpm"),
        },
        "voltage": {
            "warn": round(v_min, 2),
            "hi_warn": round(v_max, 2),
            "midpoint": v_mid,
            "half_span": v_half,
            "direction": "band",
            "category": "firmware_protection_band",
            "protection_note": f"Configured PSU/driver protection band [{v_min:.1f}, {v_max:.1f}] V (midpoint {v_mid:.2f} V) — not healthy baseline",
            "operating_reference": active_sig.get("voltage"),
        },
        "heating_rate": {
            "warn": 4.0,
            "crit": 8.0,
            "direction": "above",
            "category": "engineering_heuristic_limit",
            "protection_note": "Rapid thermal gradient heuristic (4.0 °C/min warn)",
        },
        "vib_rms": {
            "warn": 0.35,
            "crit": 0.70,
            "direction": "above",
            "category": "simulation_limit" if mode == "SIMULATION" else "engineering_heuristic_limit",
            "protection_note": (
                "Simulation RMS vibration threshold (0.35 g warn)"
                if mode == "SIMULATION"
                else "400 Hz ADXL345 FIFO vibration RMS heuristic (0.35 g warn; physical baseline uncalibrated)"
            ),
        },
    }


def _estimate_step_noise(vals: Sequence[float]) -> float:
    """Robust step-noise scale using MAD of first differences."""
    if len(vals) < 4:
        return 0.0
    d = np.diff(np.asarray(vals, dtype=float))
    med = float(np.median(d))
    mad = float(np.median(np.abs(d - med)))
    return max(0.0, 1.4826 * mad / math.sqrt(2.0))


def _hypot(a: float, b: float) -> float:
    return math.sqrt(a * a + b * b)


def _damped_holt_forecast(
    times: Sequence[float],
    vals: Sequence[float],
    grid_h: Sequence[int],
    *,
    phi_per_10s: float = 0.78,
    noise_floor: float = 0.1,
) -> Dict[str, Any]:
    """Irregular-timestamp aware local damped trend forecast with strict multi-step rolling-origin gate."""
    n = len(vals)
    t_arr = np.asarray(times, dtype=float)
    y_arr = np.asarray(vals, dtype=float)
    last_y = float(y_arr[-1])
    # Separate empirical step diffusion noise from constant sensor resolution floor (never scale floor by sqrt(h))
    sigma_emp = _estimate_step_noise(y_arr)
    tau_damp = -10.0 / math.log(max(0.1, min(0.99, phi_per_10s)))

    if n < 5 or (t_arr[-1] - t_arr[0]) < 3.0:
        means = [last_y for _ in grid_h]
        halfs = [max(noise_floor, _hypot(1.645 * sigma_emp * math.sqrt(max(1.0, h / 5.0)), 1.645 * sigma_emp)) for h in grid_h]
        return {
            "method": "Persistence baseline (short observation span)",
            "mean": means,
            "lo": [m - w for m, w in zip(means, halfs)],
            "hi": [m + w for m, w in zip(means, halfs)],
            "slope_per_s": 0.0,
            "rmse_backtest": None,
            "persistence_rmse": None,
        }

    recent_cut = t_arr[-1] - 30.0
    idx = int(np.searchsorted(t_arr, recent_cut, side="left"))
    if n - idx < 4:
        idx = max(0, n - min(n, 8))
    tx = t_arr[idx:] - t_arr[idx]
    yx = y_arr[idx:]
    fit = M.linear_slope(list(zip(tx.tolist(), yx.tolist())))
    slope = fit["slope"] if fit else 0.0
    se = fit["stderr"] if fit and _fin(fit.get("stderr")) else abs(slope)

    snr = abs(slope) / max(se, 1e-9) if slope != 0.0 else 0.0
    use_trend = n >= 8 and snr >= 2.2

    # Multi-step rolling-origin check across ~10s lookahead: only enable damped trend if it clearly beats persistence!
    pers_errs, trend_errs = [], []
    if n >= 16:
        k_eval = min(10, max(4, n // 5))
        split_end = n - k_eval
        for j in range(max(8, split_end - 10), split_end):
            dt_eval = t_arr[j + k_eval] - t_arr[j]
            if dt_eval <= 0:
                continue
            y_true = y_arr[j + k_eval]
            pers_errs.append(abs(y_true - y_arr[j]))
            sub_fit = M.linear_slope(list(zip(t_arr[max(0, j - 15):j + 1].tolist(), y_arr[max(0, j - 15):j + 1].tolist())))
            b_j = sub_fit["slope"] if sub_fit else 0.0
            trend_errs.append(abs(y_true - (y_arr[j] + b_j * tau_damp * (1.0 - math.exp(-dt_eval / tau_damp)))))

    rmse_p = math.sqrt(float(np.mean(np.square(pers_errs)))) if pers_errs else None
    rmse_t = math.sqrt(float(np.mean(np.square(trend_errs)))) if trend_errs else None
    if rmse_p is not None and rmse_t is not None and rmse_t > rmse_p * 0.92:
        use_trend = False

    if not use_trend:
        means = [last_y for _ in grid_h]
        halfs = [max(noise_floor, _hypot(1.645 * sigma_emp * math.sqrt(max(1.0, h / 5.0)), 1.645 * sigma_emp)) for h in grid_h]
        method = "Persistence baseline (lowest empirical error / stable slope)"
        slope_used = 0.0
    else:
        means = [last_y + slope * tau_damp * (1.0 - math.exp(-h / tau_damp)) for h in grid_h]
        halfs = [
            max(noise_floor, math.sqrt((1.645 * sigma_emp * math.sqrt(max(1.0, h / 4.0))) ** 2 + (1.645 * sigma_emp) ** 2 + (1.645 * se * min(h, tau_damp)) ** 2))
            for h in grid_h
        ]
        method = "Damped local linear trend"
        slope_used = slope

    return {
        "method": method,
        "mean": means,
        "lo": [m - w for m, w in zip(means, halfs)],
        "hi": [m + w for m, w in zip(means, halfs)],
        "slope_per_s": slope_used,
        "rmse_backtest": _r(rmse_t if use_trend else rmse_p, 3),
        "persistence_rmse": _r(rmse_p, 3),
    }


def _fit_thermal_rc(rows: Sequence[Dict[str, Any]]) -> Optional[Dict[str, float]]:
    """Identify linearised 1st-order housing thermal dynamics T_{k+1} - T_k = dt * (alpha * I^2 - beta * T + gamma) from housing temperature and current only.
    The zero-current equilibrium temperature (gamma / beta) is fitted, never measured."""
    pts = [
        (float(r["t"]), float(r["housing"]), float(r["current"]))
        for r in rows
        if _fin(r.get("t")) and _fin(r.get("housing")) and _fin(r.get("current"))
    ]
    if len(pts) < 40 or (pts[-1][0] - pts[0][0]) < 40.0:
        return None
    # Subsample ~1 Hz and lag over 10s so DS18B20 0.0625C quantization isn't amplified
    by_sec: Dict[int, Tuple[float, float, float]] = {}
    for t, T, c in pts:
        by_sec[int(round(t))] = (t, T, c)
    s_pts = [by_sec[k] for k in sorted(by_sec)]
    if len(s_pts) < 35:
        return None
    lag = 10
    X_rows, y_rows = [], []
    for i in range(len(s_pts) - lag):
        t1, T1, c1 = s_pts[i]
        t2, T2, _ = s_pts[i + lag]
        dt = t2 - t1
        if 5.0 <= dt <= 20.0:
            X_rows.append([c1 * c1, -T1, 1.0])
            y_rows.append((T2 - T1) / dt)
    if len(X_rows) < 18:
        return None
    X = np.asarray(X_rows, dtype=float)
    y = np.asarray(y_rows, dtype=float)
    if float(np.std(y)) < 1e-4:
        return None
    # Ridge regularization avoids singular identification on constant current/temp stretches
    lam = 1e-3
    A = X.T @ X + lam * np.eye(3)
    coef = np.linalg.solve(A, X.T @ y)
    alpha, beta, gamma = float(coef[0]), float(coef[1]), float(coef[2])
    if not (0.0 < alpha < 0.5 and 0.0001 < beta < 0.2 and (alpha / beta) <= 40.0):
        return None
    t_base = gamma / beta
    if not (-10.0 <= t_base <= 60.0):
        return None
    preds = X @ coef
    resid = y - preds
    # Require chronological holdout improvement on last 30% of points
    split = int(len(X) * 0.7)
    if len(X) - split >= 5:
        coef_tr = np.linalg.solve(X[:split].T @ X[:split] + lam * np.eye(3), X[:split].T @ y[:split])
        if coef_tr[0] <= 0 or coef_tr[1] <= 0:
            return None
        rmse_rc = float(np.sqrt(np.mean((y[split:] - X[split:] @ coef_tr) ** 2)))
        rmse_zero = float(np.sqrt(np.mean(y[split:] ** 2)))
        if rmse_rc > rmse_zero * 1.15:
            return None
    return {
        "alpha": alpha,
        "beta": beta,
        "resid_std": float(np.std(resid)),
        "base_c": float(t_base),
        "samples": float(len(X)),
    }


def _fit_ridge_ar(vals: Sequence[float], times: Sequence[float], lag: int = 3) -> Optional[Dict[str, Any]]:
    """Lightweight Layer C Ridge autoregressive check: enabled ONLY when chronological validation beats persistence."""
    if len(vals) < 55:
        return None
    y = np.asarray(vals, dtype=float)
    t = np.asarray(times, dtype=float)
    # Require near-uniform (~1Hz) steps and non-constant signal
    if float(np.std(y)) < 1e-4 or (t[-1] - t[0]) < 45.0:
        return None
    rows, targets = [], []
    for i in range(lag, len(y) - 5):
        if t[i + 5] - t[i] <= 8.0 and t[i] - t[i - lag] <= lag * 2.5:
            rows.append([1.0] + [y[i - k] - y[i] for k in range(1, lag + 1)])
            targets.append(y[i + 5] - y[i])
    if len(rows) < 35:
        return None
    X = np.asarray(rows, dtype=float)
    T = np.asarray(targets, dtype=float)
    split = int(len(X) * 0.7)
    X_tr, T_tr = X[:split], T[:split]
    X_va, T_va = X[split:], T[split:]
    if len(X_va) < 8:
        return None
    reg = np.eye(X.shape[1]) * 1.0
    reg[0, 0] = 0.05
    w = np.linalg.solve(X_tr.T @ X_tr + reg, X_tr.T @ T_tr)
    pred_va = X_va @ w
    rmse_ml = float(np.sqrt(np.mean((T_va - pred_va) ** 2)))
    rmse_pers = float(np.sqrt(np.mean(T_va ** 2)))
    if rmse_ml >= rmse_pers * 0.92:
        return None  # Only activate when validated ML meaningfully beats persistence
    # Refit on all eligible pairs for live forecast step residuals
    w_all = np.linalg.solve(X.T @ X + reg, X.T @ T)
    return {"weights": w_all.tolist(), "val_rmse": rmse_ml, "pers_rmse": rmse_pers, "n_val": len(X_va)}


UNRELIABLE_RESIDUALS_NOTE = "Stored forecast residuals for this signal may include bench data and are UNRELIABLE; the bounds are an uncalibrated estimate, not a verified interval."


@dataclass
class _ModePredState:
    forecasts: collections.deque = field(default_factory=lambda: collections.deque(maxlen=MAX_STORED_FORECASTS))
    dev_op_class: Optional[Dict[str, Any]] = None
    latest_bundle: Optional[Dict[str, Any]] = None
    last_issued_wall: float = 0.0
    last_ts: Optional[float] = None
    last_session_id: Optional[str] = None
    last_duty: Optional[float] = None
    warnings: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    residuals_by_target: Dict[str, collections.deque] = field(default_factory=dict)
    residuals_by_bucket: Dict[str, collections.deque] = field(default_factory=dict)
    # Set when stored residuals are known to be contaminated and cannot be separated (docs/reports/ai-intelligence-v2/CLOSURE_REPORT.md section 2). `replaced` counts the new residuals per
    # series since the mark: a series is trustworthy again once every stored value has been replaced.
    residual_provenance: Optional[Dict[str, Any]] = None
    cache_key: Optional[Tuple[Any, ...]] = None
    cache_value: Optional[Frozen] = None
    verified_against: Optional[Tuple[Any, ...]] = None                  # inputs of the last completed forecast verification
    forecast_seq: int = 0


class PredictionEngine:
    """Authoritative Page 3 Failure Prediction & Adaptive Forecasting Engine."""

    def __init__(self, diagnostics: Any, wall: Optional[Callable[[], float]] = None, store_path: Optional[Path] = None):
        self.diag = diagnostics
        self.wall = wall or getattr(diagnostics, "wall", time.time)
        self._mu = threading.RLock()
        self._modes: Dict[str, _ModePredState] = {"PHYSICAL": _ModePredState(), "SIMULATION": _ModePredState()}
        env_p = os.environ.get("TORQVA_PREDICTIONS_FILE")
        if store_path is not None:
            self.store_path: Optional[Path] = Path(store_path)
        elif env_p:
            self.store_path = Path(env_p)
        else:
            from torqva.storage_paths import default_store      # no persistence unless the composition root registered a data directory
            self.store_path = default_store("prediction_history.json")
        self._last_flush = 0.0
        self._load()

    def _load(self) -> None:
        if self.store_path is None:
            return
        load_json_store(self.store_path, self._apply_stored, reset=lambda: self._modes.update({m: _ModePredState() for m in self._modes}),
                        lists=('forecasts',), maps=('warnings', 'residuals_by_target', 'residuals_by_bucket'))

    def _apply_stored(self, raw: Dict[str, Any]) -> None:
        modes = raw.get("modes") or {}
        for m in ("PHYSICAL", "SIMULATION"):
            md = modes.get(m) or {}
            st = self._modes[m]
            seen_fids = set()
            for fc in (md.get("forecasts") or [])[-MAX_STORED_FORECASTS:]:
                fid_key = (fc.get("forecast_id"), fc.get("signal"))
                if isinstance(fc, dict) and fc.get("forecast_id") and fid_key not in seen_fids:
                    seen_fids.add(fid_key)
                    st.forecasts.append(fc)
            for k, w in list((md.get("warnings") or {}).items())[-MAX_STORED_WARNINGS:]:
                if isinstance(w, dict):
                    st.warnings[k] = w
            rp = md.get("residual_provenance")
            st.residual_provenance = {**rp, "replaced": dict(rp.get("replaced") or {})} if isinstance(rp, dict) else None
            for k, arr in (md.get("residuals_by_target") or {}).items():
                if isinstance(arr, list):
                    st.residuals_by_target[k] = collections.deque([float(x) for x in arr[-120:] if _fin(x)], maxlen=120)
            for k, arr in (md.get("residuals_by_bucket") or {}).items():
                if isinstance(arr, list):
                    st.residuals_by_bucket[k] = collections.deque([float(x) for x in arr[-120:] if _fin(x)], maxlen=120)

    def _flush(self, force: bool = False) -> None:
        if self.store_path is None:
            return
        now = self.wall()
        if not force and (now - self._last_flush) < 15.0:
            return
        self._last_flush = now
        data = {
            "version": 1,
            "saved_at": now,
            "modes": {
                m: {
                    "forecasts": list(st.forecasts)[-MAX_STORED_FORECASTS:],
                    "warnings": dict(list(st.warnings.items())[-MAX_STORED_WARNINGS:]),
                    "residuals_by_target": {k: list(v)[-120:] for k, v in st.residuals_by_target.items()},
                    "residuals_by_bucket": {k: list(v)[-120:] for k, v in st.residuals_by_bucket.items()},
                    **({"residual_provenance": st.residual_provenance} if st.residual_provenance else {}),
                }
                for m, st in self._modes.items()
            },
        }
        try:
            write_json_atomic(self.store_path, data, prefix="torqva_pred_")
        except OSError:
            pass

    @staticmethod
    def _unreliable(st: _ModePredState, key: str) -> bool:
        """True while the stored residuals of this series may still contain values from the contaminated period."""
        rp = st.residual_provenance
        series = st.residuals_by_bucket.get(key) if ":" in key else st.residuals_by_target.get(key)
        return bool(rp and series and int((rp.get("replaced") or {}).get(key, 0)) < len(series))

    def _residual_statistics(self, st: _ModePredState) -> Dict[str, Any]:
        """The payload block that names the unreliable series. Empty (no key) when the store carries no mark."""
        if not st.residual_provenance:
            return {}
        bad = sorted(k for k in [*st.residuals_by_target, *st.residuals_by_bucket] if self._unreliable(st, k))
        return {"residual_statistics": {"reliable": not bad, "unreliable_series": bad, "reason": st.residual_provenance.get("reason"), "marked_at": st.residual_provenance.get("marked_at")}} if bad else {}

    def reset(self, mode: Optional[str] = None) -> None:
        with self._mu:
            for m in ([mode.upper()] if mode else ["PHYSICAL", "SIMULATION"]):
                if m in self._modes:
                    self._modes[m] = _ModePredState()
            self._flush(force=True)

    def _device_op_class(self, mode: str) -> Optional[Dict[str, Any]]:
        """Device-authoritative operating classification (same object the Live Monitor shows), from the bridge snapshot."""
        if mode != "PHYSICAL":
            return None
        try:
            oc = (self.diag.snapshot() or {}).get("operating_classification")
        except Exception:
            return None
        return dict(oc) if isinstance(oc, dict) and oc.get("tier") else None

    def state(self, mode: str, horizon_s: int = 60) -> Dict[str, Any]:
        return self.evaluate(mode, horizon_s=horizon_s, force=False)

    def generate(self, mode: str, horizon_s: int = 60, target: Optional[str] = None) -> Dict[str, Any]:
        return self.evaluate(mode, horizon_s=horizon_s, target=target, force=True)

    # ------------------------------------------------------------------ Core evaluation & verification cycle
    def evaluate(
        self,
        mode: str,
        *,
        horizon_s: int = 60,
        target: Optional[str] = None,
        force: bool = False,
    ) -> Dict[str, Any]:
        mode = (mode or "").upper()
        if mode not in ("PHYSICAL", "SIMULATION"):
            raise ValueError("mode must be PHYSICAL or SIMULATION")
        horizon_s = int(max(10, min(900, horizon_s)))

        # Upstream reads (measurements, anomaly state, references, device snapshot) are computed BEFORE taking the engine lock so concurrent
        # page requests do not queue behind each other's upstream analysis. Each upstream already caches per analysis stamp.
        meas = self.diag.measurements(mode)
        anom = self.diag.anomaly.state(mode) if hasattr(self.diag, "anomaly") else {}
        ref_info = self.diag._references() if mode == "PHYSICAL" and hasattr(self.diag, "_references") else {}
        dev_op_class = self._device_op_class(mode)
        with self._mu:
            st = self._modes[mode]
            st.dev_op_class = dev_op_class
            online = bool(meas.get("handshake") and meas.get("telemetry_fresh") and meas.get("values")) if mode == "PHYSICAL" else bool(meas.get("running") and meas.get("sim_t") is not None)
            frame_stamp = meas.get("analysis_stamp", meas.get("last_rx_unix")) if mode == "PHYSICAL" else meas.get("sim_t")
            sess_now = self._session_id(mode)

            # Reset immutable session window cleanly on new simulation session or clock rewind
            if (sess_now and st.last_session_id and sess_now != st.last_session_id) or (
                mode == "SIMULATION" and _fin(frame_stamp) and st.last_ts is not None and float(frame_stamp) < st.last_ts - 1.0
            ):
                st.forecasts.clear()
                st.warnings.clear()
                st.residuals_by_target.clear()
                st.residuals_by_bucket.clear()
                st.residual_provenance = None                       # the marked values are gone with the series
                st.latest_bundle = None
                st.last_issued_wall = 0.0
                st.last_ts = None
                st.cache_key = None
            st.last_session_id = sess_now
            if _fin(frame_stamp):
                st.last_ts = float(frame_stamp)

            # Always verify previously issued immutable forecasts against any newly arrived telemetry!
            verified_changed = False
            if online:
                verified_changed = bool(self._verify_pending_forecasts(mode, st, meas, anom))

            duty_val = (meas.get("values", {}).get("duty") or {}).get("value")
            duty_jump = _fin(duty_val) and st.last_duty is not None and abs(float(duty_val) - st.last_duty) >= 10.0
            if _fin(duty_val):
                st.last_duty = float(duty_val)

            now = self.wall()
            cache_key = (mode, online, frame_stamp, horizon_s, target, force, len(st.forecasts))
            if not force and st.cache_key == cache_key and st.cache_value is not None:
                return st.cache_value.thaw()

            # Throttle new immutable bundle generation to every REFRESH_COOLDOWN_S unless forced / first / duty jump
            need_fresh_bundle = force or st.latest_bundle is None or st.latest_bundle.get("requested_horizon_s") != horizon_s or duty_jump or (
                online and (now - st.last_issued_wall) >= REFRESH_COOLDOWN_S
            )
            if not online:
                for w in st.warnings.values():
                    if w.get("state") in ("newly_generated", "active", "increasing_concern", "decreasing_concern"):
                        w["state"] = "inconclusive"
                if verified_changed:
                    self._flush(force=False)
                payload = self._offline_payload(mode, st, meas, anom, ref_info, horizon_s, now)
                st.cache_key = cache_key
                st.cache_value = Frozen(payload)
                return payload

            if need_fresh_bundle:
                bundle = self._build_forecast_bundle(mode, st, meas, anom, ref_info, horizon_s, now)
                st.latest_bundle = bundle
                st.last_issued_wall = now
                vals_snap = meas.get("values") or {}
                op_snap = anom.get("operating_context") or {}
                # Store compact immutable snapshots per target signal for Predicted-vs-Actual verification
                for sig, f in bundle["forecasts"].items():
                    if f.get("available"):
                        st.forecasts.append(copy.deepcopy({
                            "forecast_id": f["forecast_id"],
                            "mode": mode,
                            "device_id": bundle["device_id"],
                            "session_id": bundle["session_id"],
                            "signal": sig,
                            "unit": f["unit"],
                            "issued_at": bundle["issued_at"],
                            "issue_t": bundle["issue_t"],
                            "horizon_s": f["effective_horizon_s"],
                            "dt_est_s": bundle.get("dt_est_s", 1.0),
                            "target_ts": f["target_timestamps"],
                            "central": f["central"],
                            "lo": f["lo"],
                            "hi": f["hi"],
                            "baseline_value": f["observed_now"],
                            "duty_at_issue": duty_val,
                            "rpm_at_issue": (vals_snap.get("rpm") or {}).get("value"),
                            "voltage_at_issue": (vals_snap.get("voltage") or {}).get("value"),
                            "current_at_issue": (vals_snap.get("current") or {}).get("value"),
                            "setpoint_at_issue": (vals_snap.get("setpoint") or {}).get("value"),
                            "operating_state_at_issue": op_snap.get("operating_state"),
                            "regime_key_at_issue": op_snap.get("regime_key"),
                            "operating_assumptions": f.get("operating_assumptions"),
                            "uncertainty_type": f.get("uncertainty_type"),
                            "uncertainty_status": f.get("uncertainty_status"),
                            "method": f["method"],
                            "model_version": f["model_version"],
                            "reference_version": f["reference_version"],
                            "evidence_references": [a["id"] for a in (anom.get("anomalies") or [])[:4] if a.get("id")],
                            "verified_rows": [],
                            "verification_status": "verification_pending",
                            "mae": None,
                            "rmse": None,
                            "bias": None,
                            "persistence_mae": None,
                            "covered_fraction": None,
                            "assumption_changed": False,
                            "assumption_change_reasons": [],
                            "limitations": list(f.get("limitations") or []),
                        }))
                self._flush(force=force)
            elif verified_changed:
                self._flush(force=False)

            payload = self._assemble_state_payload(mode, st, meas, anom, ref_info, horizon_s, now)
            st.cache_key = cache_key
            st.cache_value = Frozen(payload)
            return payload

    # ------------------------------------------------------------------ Forecast generation
    def _build_forecast_bundle(
        self,
        mode: str,
        st: _ModePredState,
        meas: Dict[str, Any],
        anom: Dict[str, Any],
        ref_info: Dict[str, Any],
        horizon_s: int,
        now: float,
    ) -> Dict[str, Any]:
        vals = meas.get("values") or {}
        dev_id = meas.get("device_id") if mode == "PHYSICAL" else "SIMULATOR"
        sess_id = self._session_id(mode)
        hist_rows = self._get_history_rows(mode, anom)
        ref_ver = ((ref_info.get("active") or {}).get("version")) if mode == "PHYSICAL" else "sim-c2"
        ref_state = (anom.get("reference") or {}).get("state") or ("ACTIVE" if mode == "SIMULATION" else "NO_REFERENCE")
        unfamiliar = ref_state == "UNFAMILIAR_OPERATING_CONDITION"

        # Compute issue time-base: sim_t in simulation, unix timestamp in physical
        issue_t = float(meas["sim_t"]) if (mode == "SIMULATION" and _fin(meas.get("sim_t"))) else float(meas.get("last_rx_unix") or now)

        # Assess history span, sample count, sampling cadence, and adaptive horizon ceiling
        valid_ts = [float(r["t"]) for r in hist_rows if _fin(r.get("t"))]
        span_s = max(0.0, valid_ts[-1] - valid_ts[0]) if len(valid_ts) >= 2 else 0.0
        n_pts = len(valid_ts)
        diffs = [valid_ts[i + 1] - valid_ts[i] for i in range(max(0, len(valid_ts) - 1)) if valid_ts[i + 1] > valid_ts[i]]
        dt_est_s = float(np.median(diffs)) if diffs else 1.0

        op_ctx = anom.get("operating_context") or {"operating_state": "UNKNOWN", "label": "Unknown"}
        # Calibrated simulation C2 exists when simulation orchestrator has trained predictor & non-empty state
        sim_c2 = self._sim_c2_bundle(mode, horizon_s) if mode == "SIMULATION" else None
        rc_model = _fit_thermal_rc(hist_rows)

        if n_pts < 5 or span_s < 4.0:
            max_supported_h = 0
            rec_horizon_s = 10
        elif sim_c2 and sim_c2.get("available"):
            max_supported_h = 300 if span_s >= 20.0 else 120
            rec_horizon_s = 60 if span_s >= 25.0 else 30
        else:
            # Physical or early statistical: limit extrapolation proportionally to observed history
            max_supported_h = min(300 if rc_model else 120, max(10, int(round(span_s * 2.5 / 5.0)) * 5))
            if unfamiliar:
                max_supported_h = min(max_supported_h, 30)
            rec_horizon_s = min(max_supported_h, 60 if max_supported_h >= 60 else 30)

        targets = SIM_TARGETS if mode == "SIMULATION" else PHYS_TARGETS
        limits = _safe_limits()
        thresholds = _threshold_specs(mode, limits, ref_info, meas=meas, history=hist_rows)
        motion_sig = M.motion_key(mode, vals)

        forecasts: Dict[str, Dict[str, Any]] = {}
        new_warnings: List[Dict[str, Any]] = []
        st.forecast_seq = max(st.forecast_seq, len(st.forecasts))

        for sig in targets:
            st.forecast_seq += 1
            fid = f"PRED-{mode[:3]}-{st.forecast_seq:04d}"
            if sig == "energy":
                forecasts[sig] = self._forecast_energy(fid, forecasts.get("power"), vals.get("energy"), issue_t, horizon_s, max_supported_h, dev_id, sess_id, mode, ref_ver, op_ctx)
                continue

            m = vals.get(sig) or {}
            src = m.get("source") or M.UNAVAILABLE
            obs_now = float(m["value"]) if src in (M.MEASURED, M.DERIVED, M.SIMULATED) and _fin(m.get("value")) else None
            if sig == "sound_dbfs" and obs_now is None:
                continue  # optional microphone channel: omit rather than emitting placeholder unavailable rows when inactive

            if obs_now is None:
                forecasts[sig] = {
                    "forecast_id": fid, "device_id": dev_id, "session_id": sess_id, "mode": mode, "signal": sig,
                    "label": LABELS.get(sig, sig), "unit": UNITS.get(sig, ""), "available": False, "observed_now": None,
                    "observed_source": src, "requested_horizon_s": horizon_s, "effective_horizon_s": 0,
                    "readiness": "INSUFFICIENT_MEASUREMENTS" if src == M.UNAVAILABLE else "STALE_INPUT",
                    "target_timestamps": [], "central": [], "lo": [], "hi": [],
                    "method": "Unavailable", "model_version": "torqva-pred-v2.0", "reference_version": ref_ver,
                    "limitations": [m.get("reason") or f"{LABELS.get(sig, sig)} is {src.lower()}"],
                    "uncertainty_status": "UNAVAILABLE", "validation_status": "UNSUPPORTED",
                }
                continue

            if max_supported_h == 0:
                forecasts[sig] = {
                    "forecast_id": fid, "device_id": dev_id, "session_id": sess_id, "mode": mode, "signal": sig,
                    "label": LABELS.get(sig, sig), "unit": UNITS.get(sig, ""), "available": False, "observed_now": _r(obs_now, 3),
                    "observed_source": src, "requested_horizon_s": horizon_s, "effective_horizon_s": 0,
                    "readiness": "INSUFFICIENT_EVIDENCE",
                    "target_timestamps": [], "central": [], "lo": [], "hi": [],
                    "method": "Collecting history (needs >= 5 samples across >= 4 s)", "model_version": "torqva-pred-v2.0",
                    "reference_version": ref_ver, "limitations": [f"Only {n_pts} sample(s) spanning {span_s:.1f} s available."],
                    "uncertainty_status": "UNAVAILABLE", "validation_status": "COLLECTING_DATA",
                }
                continue

            eff_h = min(horizon_s, max_supported_h)
            horizon_unsupported = horizon_s > max_supported_h
            # Sample grid every 5s up to 60s, coarser cleanly for 300s
            step_s = 5 if eff_h <= 120 else 15
            grid_h = list(range(step_s, eff_h + 1, step_s))
            if not grid_h or grid_h[-1] != eff_h:
                grid_h.append(eff_h)

            sig_pts = [(float(r["t"]), float(r[sig])) for r in hist_rows if _fin(r.get("t")) and _fin(r.get(sig))]
            if len(sig_pts) < 4:
                sig_pts = [(issue_t - 4.0, obs_now), (issue_t, obs_now)]

            t_list = [p[0] for p in sig_pts]
            y_list = [p[1] for p in sig_pts]
            limitations: List[str] = []
            if horizon_unsupported:
                limitations.append(f"Requested {horizon_s} s exceeds justified horizon; capped at {eff_h} s based on {span_s:.0f} s history.")
            if unfamiliar:
                limitations.append("Current operating condition differs from healthy reference; uncertainty broadened and horizon constrained.")
            if mode == "SIMULATION":
                limitations.append("Simulated forecast only; not validated against physical hardware experiments.")
            if sig == "accel_variability":
                limitations.append("ADXL345 acceleration magnitude variability (std-dev), not vibration RMS.")
                if motion_sig == "vib_rms" and mode == "PHYSICAL":
                    limitations.append("400 Hz ADXL345 FIFO vibration RMS (vib_rms) is currently active and preferred over this coarse proxy.")
            elif sig == "vib_rms" and mode == "PHYSICAL":
                limitations.append("Computed from 400 Hz ADXL345 FIFO dynamic acceleration (2–180 Hz); physical vibration thresholds remain uncalibrated.")
                overruns = int((vals.get("vib_rms") or {}).get("overruns") or (meas.get("vib") or {}).get("overruns") or 0)
                if overruns > 0:
                    limitations.append(f"ADXL345 FIFO reported {overruns} sample overrun(s); vibration forecast fidelity is degraded.")
            elif sig == "sound_dbfs":
                limitations.append("INMP441 I2S relative acoustic level (uncalibrated dBFS, never dB SPL); ambient shifts alone do not confirm motor faults.")
                if bool((vals.get("sound_dbfs") or {}).get("clipping") or (meas.get("audio") or {}).get("clipping")):
                    limitations.append("INMP441 acoustic signal clipped (saturation); forecast amplitude reflects clipped readings.")

            # Layer selection: Simulation grey-box C2 > Calibrated Physics Thermal RC > Validated ML Ridge AR > Layer A Statistical
            chosen = None
            ml_diag = None
            if mode == "SIMULATION" and sim_c2 and sim_c2.get("available") and sig in sim_c2["signals"]:
                sc = sim_c2["signals"][sig]
                chosen = {
                    "method": sc["method"],
                    "mean": [sc["interp_fn"](h)[0] for h in grid_h],
                    "lo": [sc["interp_fn"](h)[1] for h in grid_h],
                    "hi": [sc["interp_fn"](h)[2] for h in grid_h],
                    "uncertainty_status": sc["uncertainty_status"],
                    "validation_status": sc["validation_status"],
                    "model_version": sc["model_version"],
                }
            elif sig == "housing" and rc_model is not None:
                # Physics-informed continuous analytical exponential RC solution (unconditionally stable for any horizon)
                cur_now = float((vals.get("current") or {}).get("value") or 0.0) if (vals.get("current") or {}).get("source") in (M.MEASURED, M.SIMULATED) else 0.0
                a_rc, b_rc, t_base_rc = rc_model["alpha"], rc_model["beta"], rc_model["base_c"]
                t_ss = t_base_rc + (a_rc / b_rc) * (cur_now ** 2)
                bucket_key = f"{sig}:{_h_bucket(eff_h)}"
                res_b = list(st.residuals_by_bucket.get(bucket_key, st.residuals_by_target.get(sig, [])))
                has_emp = len(res_b) >= 15
                q_emp = float(np.percentile(np.abs(res_b), 90)) if has_emp else None
                means, los, his = [], [], []
                for h in grid_h:
                    Tc = max(-20.0, t_ss + (obs_now - t_ss) * math.exp(-b_rc * h))
                    base_half = max(NOISE_FLOOR["housing"], 1.645 * max(0.15, rc_model["resid_std"]) * math.sqrt(h))
                    half = max(base_half, q_emp * math.sqrt(max(0.5, h / max(10.0, eff_h)))) if q_emp is not None else base_half
                    means.append(Tc); los.append(Tc - half); his.append(Tc + half)
                suspect = has_emp and self._unreliable(st, bucket_key if bucket_key in st.residuals_by_bucket else sig)
                calibrated = has_emp and not suspect                  # suspect residuals may still widen the band, they never make it a verified one
                chosen = {
                    "method": "Housing-temperature 1st-order thermal RC model fitted from housing temperature and motor current (dT/dt = alpha I^2 - beta T + gamma)",
                    "mean": means, "lo": los, "hi": his,
                    "uncertainty_status": "EMPIRICAL_RESIDUAL_BAND" if calibrated else "CALIBRATION_PENDING",
                    "uncertainty_type": "EMPIRICAL_RESIDUAL_BAND" if calibrated else "MODEL_DISPERSION_ESTIMATE",
                    "uncertainty_note": (
                        f"Empirical residual interval from {len(res_b)} verified residuals in {_h_bucket(eff_h)} bucket (temporal dependence applies; not guaranteed 90% under distribution shift)."
                        if calibrated else UNRELIABLE_RESIDUALS_NOTE if suspect else "Uncalibrated thermal residual dispersion estimate (< 15 empirical horizon residuals); not a calibrated probability interval."
                    ),
                    "validation_status": "EMPIRICAL_HOLD_OUT_CHECKED",
                    "model_version": "torqva-thermal-rc-v2",
                }
            else:
                if sig == "housing":
                    limitations.append("Housing thermal RC model not identified from the available housing-temperature and current history; statistical trend used.")
                ml_model = _fit_ridge_ar(y_list, t_list)
                stat = _damped_holt_forecast(t_list, y_list, grid_h, noise_floor=NOISE_FLOOR.get(sig, 0.1))
                if ml_model is not None and stat["persistence_rmse"] is not None:
                    ml_diag = ml_model
                # Horizon-bucketed residual scaling (short <=30s, mid <=120s, long >120s)
                bucket_key = f"{sig}:{_h_bucket(eff_h)}"
                res_hist = list(st.residuals_by_bucket.get(bucket_key, []))
                lo_s, hi_s = list(stat["lo"]), list(stat["hi"])
                unc_st = "STATISTICAL_NOISE_BAND"
                unc_type = "STATISTICAL_NOISE_BAND"
                unc_note = "Analytical MAD step-noise & slope dispersion estimate only — never a calibrated probability interval."
                if len(res_hist) >= 15:
                    q90 = float(np.percentile(np.abs(res_hist), 90))
                    lo_s = [m - max(m - l, q90 * math.sqrt(max(0.5, h / max(10.0, eff_h)))) for m, l, h in zip(stat["mean"], stat["lo"], grid_h)]
                    hi_s = [m + max(hi_v - m, q90 * math.sqrt(max(0.5, h / max(10.0, eff_h)))) for m, hi_v, h in zip(stat["mean"], stat["hi"], grid_h)]
                    unc_st = "EMPIRICAL_RESIDUAL_INTERVAL"
                    unc_type = "EMPIRICAL_RESIDUAL_BAND"
                    unc_note = f"Empirical residual interval from {len(res_hist)} verified {_h_bucket(eff_h)}-horizon residuals (no guaranteed 90% coverage under shift)."
                    if self._unreliable(st, bucket_key):
                        unc_st, unc_type, unc_note = "CALIBRATION_PENDING", "STATISTICAL_NOISE_BAND", UNRELIABLE_RESIDUALS_NOTE
                elif res_hist or st.residuals_by_target.get(sig):
                    n_r = len(res_hist) or len(st.residuals_by_target.get(sig, []))
                    unc_st = "CALIBRATION_PENDING"
                    unc_type = "STATISTICAL_NOISE_BAND"
                    unc_note = f"Calibration pending ({n_r}/15 residuals in {_h_bucket(eff_h)} bucket); bounds are statistical noise estimates only."
                chosen = {
                    "method": stat["method"],
                    "mean": stat["mean"], "lo": lo_s, "hi": hi_s,
                    "uncertainty_status": unc_st,
                    "uncertainty_type": unc_type,
                    "uncertainty_note": unc_note,
                    "validation_status": "BACKTEST_VERIFIED" if stat["rmse_backtest"] is not None else "LIMITED_EVIDENCE",
                    "model_version": "torqva-stat-v2.0",
                }

            if unfamiliar:
                chosen["uncertainty_note"] = "Expanded (1.5x) under unfamiliar operating condition: " + chosen.get("uncertainty_note", unc_st if "unc_st" in locals() else chosen["uncertainty_status"])

            # Enforce physical non-negativity where quantities are strictly >= 0 magnitudes
            if sig in ("rpm", "current", "power", "accel_variability", "vib_rms", "speed_stability"):
                chosen["lo"] = [max(0.0, v) for v in chosen["lo"]]
                chosen["mean"] = [max(0.0, v) for v in chosen["mean"]]

            if unfamiliar:
                chosen["lo"] = [m - 1.5 * (m - l) for m, l in zip(chosen["mean"], chosen["lo"])]
                chosen["hi"] = [m + 1.5 * (hi_v - m) for m, hi_v in zip(chosen["mean"], chosen["hi"])]

            readiness = "UNFAMILIAR_OPERATING_CONDITIONS" if unfamiliar else ("UNSUPPORTED_HORIZON" if horizon_unsupported else ("CALIBRATION_PENDING" if chosen["uncertainty_status"] == "CALIBRATION_PENDING" else ("VALIDATED_FOR_SIMULATION" if mode == "SIMULATION" else "LIMITED_EVIDENCE")))

            f_rec = {
                "forecast_id": fid,
                "device_id": dev_id,
                "session_id": sess_id,
                "mode": mode,
                "signal": sig,
                "label": LABELS.get(sig, sig),
                "unit": UNITS.get(sig, ""),
                "available": True,
                "observed_now": _r(obs_now, 3),
                "observed_source": src,
                "requested_horizon_s": horizon_s,
                "effective_horizon_s": eff_h,
                "nearest_supported_horizon_s": max_supported_h,
                "horizon_steps_s": grid_h,
                "target_timestamps": [round(issue_t + h, 3) for h in grid_h],
                "central": [_r(v, 3) for v in chosen["mean"]],
                "lo": [_r(v, 3) for v in chosen["lo"]],
                "hi": [_r(v, 3) for v in chosen["hi"]],
                "method": chosen["method"],
                "model_version": chosen["model_version"],
                "reference_version": ref_ver,
                "operating_assumptions": f"{op_ctx.get('label', 'current operating state')} held constant over horizon",
                "uncertainty_type": chosen.get("uncertainty_type") or ("SIMULATION_SPLIT_CONFORMAL" if "SIM" in chosen["uncertainty_status"] else chosen["uncertainty_status"]),
                "uncertainty_status": chosen["uncertainty_status"],
                "uncertainty_note": chosen.get("uncertainty_note") or ("Simulation split-conformal quantile interval calibrated on synthetic rollouts (not physical hardware proof)." if "SIM" in chosen["uncertainty_status"] else chosen["uncertainty_status"]),
                "validation_status": chosen["validation_status"],
                "readiness": readiness,
                "ml_residual_summary": ml_diag,
                "limitations": limitations,
                "threshold_check": self._check_threshold(sig, obs_now, grid_h, chosen["mean"], chosen["lo"], chosen["hi"], thresholds.get(sig)),
            }
            forecasts[sig] = f_rec
            w_item = self._maybe_warning(f_rec, anom, mode, issue_t)
            if w_item is not None:
                new_warnings.append(w_item)

        # Sync lifecycle of predictive warnings (deduplicated per signal)
        self._update_warning_lifecycle(mode, st, new_warnings, forecasts, op_ctx.get("operating_state", "UNKNOWN"), now)

        return {
            "mode": mode,
            "device_id": dev_id,
            "session_id": sess_id,
            "issued_at": now,
            "issue_t": issue_t,
            "dt_est_s": round(dt_est_s, 3),
            "requested_horizon_s": horizon_s,
            "recommended_horizon_s": rec_horizon_s,
            "max_supported_horizon_s": max_supported_h,
            "history_span_s": round(span_s, 1),
            "history_samples": n_pts,
            "active_motion_signal": motion_sig,
            "reference_version": ref_ver,
            "forecasts": forecasts,
        }

    @staticmethod
    def _forecast_energy(fid, f_power, m_energy, issue_t, horizon_s, max_supported_h, dev_id, sess_id, mode, ref_ver, op_ctx) -> Dict[str, Any]:
        e_now = float(m_energy["value"]) if (m_energy and _fin(m_energy.get("value"))) else 0.0
        if not f_power or not f_power.get("available"):
            return {
                "forecast_id": fid, "device_id": dev_id, "session_id": sess_id, "mode": mode, "signal": "energy",
                "label": LABELS["energy"], "unit": "J", "available": False, "observed_now": _r(e_now, 2) if m_energy and _fin(m_energy.get("value")) else None,
                "observed_source": (m_energy or {}).get("source", M.UNAVAILABLE), "requested_horizon_s": horizon_s, "effective_horizon_s": 0,
                "readiness": "INSUFFICIENT_MEASUREMENTS", "target_timestamps": [], "central": [], "lo": [], "hi": [],
                "method": "Requires electrical input power forecast", "model_version": "torqva-energy-v2", "reference_version": ref_ver,
                "limitations": ["Electrical input energy cannot be forecast when input power is unavailable."],
                "uncertainty_status": "UNAVAILABLE", "validation_status": "UNSUPPORTED",
            }
        # Trapezoidal integration of predicted P(t), P_lo(t), P_hi(t) added onto current integrated Joules
        p0 = float(f_power["observed_now"] or 0.0)
        steps = f_power["horizon_steps_s"]
        c_vals, l_vals, h_vals = [], [], []
        ec, el, eh = e_now, e_now, e_now
        prev_h, pc0, pl0, ph0 = 0, p0, p0, p0
        for h, pc, pl, ph in zip(steps, f_power["central"], f_power["lo"], f_power["hi"]):
            dt = h - prev_h
            ec += 0.5 * (pc0 + pc) * dt
            el += 0.5 * (pl0 + pl) * dt
            eh += 0.5 * (ph0 + ph) * dt
            c_vals.append(_r(ec, 1)); l_vals.append(_r(max(e_now, el), 1)); h_vals.append(_r(eh, 1))
            prev_h, pc0, pl0, ph0 = h, pc, pl, ph
        return {
            "forecast_id": fid, "device_id": dev_id, "session_id": sess_id, "mode": mode, "signal": "energy",
            "label": LABELS["energy"], "unit": "J", "available": True, "observed_now": _r(e_now, 1),
            "observed_source": (m_energy or {}).get("source", M.DERIVED), "requested_horizon_s": horizon_s,
            "effective_horizon_s": f_power["effective_horizon_s"], "nearest_supported_horizon_s": f_power.get("nearest_supported_horizon_s", max_supported_h),
            "horizon_steps_s": steps, "target_timestamps": list(f_power["target_timestamps"]),
            "central": c_vals, "lo": l_vals, "hi": h_vals,
            "method": "Trapezoidal integral of forecasted electrical input power", "model_version": "torqva-energy-v2",
            "reference_version": ref_ver, "operating_assumptions": op_ctx.get("label", "steady operation"),
            "uncertainty_status": f_power["uncertainty_status"], "validation_status": "DERIVED_FROM_POWER_FORECAST",
            "readiness": f_power["readiness"], "limitations": ["Accumulated electrical input energy only; does not represent mechanical output work."],
            "threshold_check": {"state": "NO_THRESHOLD_CONFIGURED", "applicable_limit": None, "note": "No warning limit defined for cumulative Joules."},
        }

    @staticmethod
    def _check_threshold(sig: str, obs_now: float, grid_h: Sequence[int], means: Sequence[float], los: Sequence[float], his: Sequence[float], spec: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        if not spec:
            return {"state": "NO_THRESHOLD_CONFIGURED", "applicable_limit": None, "threshold_category": "none", "note": f"No engineering threshold configured for {sig}."}
        direction = spec.get("direction", "above")
        warn_v = spec.get("warn")
        cat = spec.get("category", "diagnostic_warning_threshold")
        prot_note = spec.get("protection_note")
        op_ref = spec.get("operating_reference")
        if direction == "above" and warn_v is not None:
            if obs_now >= warn_v:
                return {
                    "state": "MEASURED_VIOLATION", "applicable_limit": warn_v, "critical_limit": spec.get("crit"),
                    "threshold_category": cat, "protection_note": prot_note, "operating_reference": op_ref,
                    "crossing_h_s": 0, "band_crossing_h_s": 0,
                    "note": f"Already at/above {warn_v} {UNITS.get(sig, '')} warning threshold in latest measurement.",
                }
            c_cross = next((h for h, m in zip(grid_h, means) if m >= warn_v), None)
            b_cross = next((h for h, hi in zip(grid_h, his) if hi >= warn_v), None)
            if c_cross is not None:
                return {
                    "state": "CENTRAL_CROSSING", "applicable_limit": warn_v, "critical_limit": spec.get("crit"),
                    "threshold_category": cat, "protection_note": prot_note, "operating_reference": op_ref,
                    "crossing_h_s": c_cross, "band_crossing_h_s": b_cross,
                    "note": f"Central trajectory crosses {warn_v} {UNITS.get(sig, '')} diagnostic threshold at +{c_cross} s.",
                }
            if b_cross is not None:
                return {
                    "state": "UNCERTAINTY_BAND_CROSSING", "applicable_limit": warn_v, "critical_limit": spec.get("crit"),
                    "threshold_category": cat, "protection_note": prot_note, "operating_reference": op_ref,
                    "crossing_h_s": None, "band_crossing_h_s": b_cross,
                    "note": f"Upper prediction bound reaches {warn_v} {UNITS.get(sig, '')} by +{b_cross} s while central forecast stays below.",
                }
            return {
                "state": "NO_CROSSING_IN_HORIZON", "applicable_limit": warn_v, "critical_limit": spec.get("crit"),
                "threshold_category": cat, "protection_note": prot_note, "operating_reference": op_ref,
                "crossing_h_s": None, "band_crossing_h_s": None,
                "note": f"No crossing of {warn_v} {UNITS.get(sig, '')} identified within +{grid_h[-1]} s.",
            }
        # Band threshold (voltage: check lower & upper limits independently)
        lo_lim, hi_lim = spec.get("warn"), spec.get("hi_warn")
        mid_v, half_v = spec.get("midpoint"), spec.get("half_span")
        if (lo_lim is not None and obs_now < lo_lim) or (hi_lim is not None and obs_now > hi_lim):
            which = "below_lower_limit" if (lo_lim is not None and obs_now < lo_lim) else "above_upper_limit"
            return {
                "state": "MEASURED_VIOLATION", "applicable_limit": lo_lim if which == "below_lower_limit" else hi_lim,
                "lower_limit": lo_lim, "upper_limit": hi_lim, "band_midpoint": mid_v, "band_half_span": half_v,
                "threshold_category": cat, "protection_note": prot_note, "operating_reference": op_ref,
                "crossing_direction": which, "crossing_h_s": 0, "band_crossing_h_s": 0,
                "note": f"Supply voltage {obs_now:.2f} V is outside [{lo_lim}, {hi_lim}] V protection band.",
            }
        c_lo = next((h for h, m in zip(grid_h, means) if lo_lim is not None and m < lo_lim), None)
        c_hi = next((h for h, m in zip(grid_h, means) if hi_lim is not None and m > hi_lim), None)
        b_lo = next((h for h, lo in zip(grid_h, los) if lo_lim is not None and lo < lo_lim), None)
        b_hi = next((h for h, hi in zip(grid_h, his) if hi_lim is not None and hi > hi_lim), None)
        c_cand = [(h, "lower", lo_lim) for h in (c_lo,) if h is not None] + [(h, "upper", hi_lim) for h in (c_hi,) if h is not None]
        if c_cand:
            h_min, dir_lbl, lim_hit = min(c_cand, key=lambda x: x[0])
            b_hit = min([h for h in (b_lo, b_hi) if h is not None], default=None)
            return {
                "state": "CENTRAL_CROSSING", "applicable_limit": lim_hit, "lower_limit": lo_lim, "upper_limit": hi_lim,
                "band_midpoint": mid_v, "band_half_span": half_v, "threshold_category": cat,
                "protection_note": prot_note, "operating_reference": op_ref, "crossing_direction": f"{dir_lbl}_band_crossing",
                "crossing_h_s": h_min, "band_crossing_h_s": b_hit,
                "note": f"Predicted supply voltage crosses {dir_lbl} {lim_hit} V limit at +{h_min} s.",
            }
        b_cand = [(h, "lower", lo_lim) for h in (b_lo,) if h is not None] + [(h, "upper", hi_lim) for h in (b_hi,) if h is not None]
        if b_cand:
            h_min, dir_lbl, lim_hit = min(b_cand, key=lambda x: x[0])
            return {
                "state": "UNCERTAINTY_BAND_CROSSING", "applicable_limit": lim_hit, "lower_limit": lo_lim, "upper_limit": hi_lim,
                "band_midpoint": mid_v, "band_half_span": half_v, "threshold_category": cat,
                "protection_note": prot_note, "operating_reference": op_ref, "crossing_direction": f"{dir_lbl}_band_touch",
                "crossing_h_s": None, "band_crossing_h_s": h_min,
                "note": f"Uncertainty band reaches {dir_lbl} {lim_hit} V limit by +{h_min} s.",
            }
        return {
            "state": "NO_CROSSING_IN_HORIZON", "applicable_limit": hi_lim, "lower_limit": lo_lim, "upper_limit": hi_lim,
            "band_midpoint": mid_v, "band_half_span": half_v, "threshold_category": cat,
            "protection_note": prot_note, "operating_reference": op_ref,
            "crossing_h_s": None, "band_crossing_h_s": None,
            "note": f"Predicted voltage stays within [{lo_lim}, {hi_lim}] V protection band through +{grid_h[-1]} s.",
        }

    def _maybe_warning(self, f: Dict[str, Any], anom: Dict[str, Any], mode: str, issue_t: float) -> Optional[Dict[str, Any]]:
        tc = f.get("threshold_check") or {}
        st_name = tc.get("state")
        if st_name not in ("CENTRAL_CROSSING", "UNCERTAINTY_BAND_CROSSING"):
            return None
        sig = f["signal"]
        # Link related Page 2 anomaly & IncidentRegistry incident if present
        rel_anom = next((a for a in (anom.get("anomalies") or []) if sig in (a.get("affected_signals") or [])), None)
        inc_id = rel_anom.get("incident_id") if rel_anom else None
        if not inc_id and hasattr(self.diag, "registry"):
            try:
                open_incs = self.diag.registry.list(mode, open_only=True)
                if open_incs:
                    inc_id = open_incs[0]["id"]
            except Exception:  # noqa: BLE001
                pass
        cross_h = tc.get("crossing_h_s") if st_name == "CENTRAL_CROSSING" else tc.get("band_crossing_h_s")
        return {
            "signature": f"WARN_PRED_{sig.upper()}",
            "signal": sig,
            "label": f["label"],
            "unit": f["unit"],
            "forecast_id": f["forecast_id"],
            "crossing_type": st_name,
            "severity": "warn" if st_name == "CENTRAL_CROSSING" else "info",
            "estimated_crossing_h_s": cross_h,
            "estimated_crossing_at": round(issue_t + float(cross_h), 3) if cross_h is not None else None,
            "applicable_threshold": tc.get("applicable_limit"),
            "supporting_measurement": f["observed_now"],
            "uncertainty_status": f["uncertainty_status"],
            "assumptions": f["operating_assumptions"],
            "anomaly_id": rel_anom.get("id") if rel_anom else None,
            "incident_id": inc_id,
            "summary": tc.get("note"),
        }

    @staticmethod
    def _update_warning_lifecycle(mode: str, st: _ModePredState, new_warnings: List[Dict[str, Any]], forecasts: Dict[str, Any], op_state: str, now: float) -> None:
        by_sig = {w["signature"]: w for w in new_warnings}
        stopped = op_state in ("IDLE_STOPPED", "COASTING_DOWN")
        for sig_key, w in by_sig.items():
            prev = st.warnings.get(sig_key)
            if prev is None:
                wid = f"PWRN-{mode[:3]}-{len(st.warnings) + 1:04d}"
                st.warnings[sig_key] = {**w, "id": wid, "first_seen": now, "updated_at": now, "state": "inconclusive" if stopped else "newly_generated"}
            elif stopped:
                st.warnings[sig_key] = {**prev, **w, "updated_at": now, "state": "inconclusive"}
            else:
                old_h = prev.get("estimated_crossing_h_s")
                new_h = w.get("estimated_crossing_h_s")
                if old_h is not None and new_h is not None and new_h < old_h:
                    nxt_state = "increasing_concern"
                elif old_h is not None and new_h is not None and new_h > old_h:
                    nxt_state = "decreasing_concern"
                else:
                    nxt_state = "active"
                st.warnings[sig_key] = {**prev, **w, "updated_at": now, "state": nxt_state}

        for sig_key, prev in list(st.warnings.items()):
            if sig_key in by_sig:
                continue
            if prev.get("state") in ("realized", "not_realized"):
                continue
            if stopped:
                prev["state"] = "inconclusive"
            else:
                f = forecasts.get(prev["signal"])
                tc_st = (f or {}).get("threshold_check", {}).get("state")
                if tc_st == "MEASURED_VIOLATION":
                    prev["state"] = "realized"
                elif now - prev.get("updated_at", now) >= 30.0:
                    prev["state"] = "not_realized" if prev.get("estimated_crossing_at", 1e18) <= now else "superseded"

    # ------------------------------------------------------------------ Immutable Forecast Verification
    def _verify_pending_forecasts(self, mode: str, st: _ModePredState, meas: Dict[str, Any], anom: Dict[str, Any]) -> bool:
        """Chronologically match arriving observations to immutable past forecasts with strict anti-leakage & assumption checks."""
        if not st.forecasts:
            return False
        vals = meas.get("values") or {}
        now_t = float(meas["sim_t"]) if (mode == "SIMULATION" and _fin(meas.get("sim_t"))) else float(meas.get("last_rx_unix") or 0.0)
        if not _fin(now_t) or now_t <= 0:
            return False

        sess_now = self._session_id(mode)
        dev_now = meas.get("device_id") if mode == "PHYSICAL" else "SIMULATOR"
        op_ctx = anom.get("operating_context") or {}
        op_state = op_ctx.get("operating_state")
        regime_now = op_ctx.get("regime_key")

        duty_m = vals.get("duty") or {}
        duty_now = duty_m.get("value") if _fin(duty_m.get("value")) else None
        rpm_m = vals.get("rpm") or {}
        rpm_now = rpm_m.get("value") if rpm_m.get("source") in (M.MEASURED, M.SIMULATED) and _fin(rpm_m.get("value")) else None
        volt_m = vals.get("voltage") or {}
        volt_now = volt_m.get("value") if volt_m.get("source") in (M.MEASURED, M.SIMULATED) and _fin(volt_m.get("value")) else None
        cur_m = vals.get("current") or {}
        cur_now = cur_m.get("value") if cur_m.get("source") in (M.MEASURED, M.SIMULATED) and _fin(cur_m.get("value")) else None
        sp_m = vals.get("setpoint") or {}
        sp_now = sp_m.get("value") if _fin(sp_m.get("value")) else None

        # Detect recent operator/intervention action on open incident (simulation) so unchanged-condition forecasts aren't mis-scored
        intervention_active = False
        o = getattr(self.diag.service, "orch", None)
        if mode == "SIMULATION" and o is not None and getattr(o, "inc", None) is not None:
            intervention_active = bool(getattr(o.inc, "state", "") in ("APPROVED", "EXECUTING", "VERIFYING_RECOVERY"))

        # Every page request verifies, and several engines ask for this state while serving one. Verification is idempotent, so the same
        # observation against the same forecasts has nothing left to do. Everything the loop below reads is in this key; the first and last
        # forecast are compared as objects, so a cleared, refilled or restored list is seen.
        seen = (now_t, sess_now, dev_now, op_state, regime_now, intervention_active, len(st.forecasts),
                tuple((k, v.get("source"), v.get("stale"), v.get("value")) for k, v in vals.items() if isinstance(v, dict)))
        ends = (st.forecasts[0], st.forecasts[-1])
        last = st.verified_against
        if last is not None and last[0] == seen and last[1][0] is ends[0] and last[1][1] is ends[1]:
            return False

        changed_any = False
        for fc in st.forecasts:
            sig = fc["signal"]
            if fc["verification_status"] in ("verified", "assumption_changed"):
                continue
            # Never match across different sessions, device IDs, or backward clock jumps
            if fc.get("session_id") and sess_now and fc["session_id"] != sess_now:
                continue
            if mode == "PHYSICAL" and fc.get("device_id") and dev_now and fc["device_id"] != dev_now:
                continue
            if now_t <= float(fc.get("issue_t") or 0.0):
                continue

            m = vals.get(sig) or {}
            src = m.get("source")
            if src not in (M.MEASURED, M.DERIVED, M.SIMULATED) or m.get("stale") or not _fin(m.get("value")):
                continue
            obs = float(m["value"])

            # Detect changed operating assumptions across duty (percentage points), motor stop, voltage, setpoint, regime & load/interventions
            reasons: List[str] = []
            if op_state in ("IDLE_STOPPED", "COASTING_DOWN") or (
                _fin(fc.get("rpm_at_issue")) and float(fc["rpm_at_issue"]) >= 150.0 and _fin(rpm_now) and float(rpm_now) < 50.0
            ):
                reasons.append("motor_stopped_or_coasting")
            if _fin(fc.get("duty_at_issue")) and _fin(duty_now) and abs(float(duty_now) - float(fc["duty_at_issue"])) >= 15.0:
                reasons.append(f"duty_shift_pp ({float(fc['duty_at_issue']):.0f}%->{float(duty_now):.0f}%)")
            if _fin(fc.get("voltage_at_issue")) and _fin(volt_now) and abs(float(volt_now) - float(fc["voltage_at_issue"])) >= 2.0:
                reasons.append(f"voltage_shift_v ({float(fc['voltage_at_issue']):.1f}V->{float(volt_now):.1f}V)")
            if _fin(fc.get("setpoint_at_issue")) and _fin(sp_now):
                sp0 = float(fc["setpoint_at_issue"])
                if abs(float(sp_now) - sp0) >= max(150.0, 0.15 * max(abs(sp0), 1.0)):
                    reasons.append(f"setpoint_shift ({sp0:.0f}->{float(sp_now):.0f} rpm)")
            if (
                fc.get("regime_key_at_issue") not in (None, "startup", "unknown")
                and regime_now not in (None, "startup", "unknown")
                and fc["regime_key_at_issue"] != regime_now
            ):
                reasons.append(f"regime_changed ({fc['regime_key_at_issue']}->{regime_now})")
            if intervention_active:
                reasons.append("intervention_executed")
            elif sig not in ("current", "power", "energy") and _fin(fc.get("current_at_issue")) and _fin(cur_now):
                i0 = float(fc["current_at_issue"])
                if abs(float(cur_now) - i0) >= max(1.0, 0.4 * max(abs(i0), 0.5)):
                    reasons.append(f"load_current_shift ({i0:.2f}A->{float(cur_now):.2f}A)")

            if reasons:
                fc["assumption_changed"] = True
                fc["assumption_change_reasons"] = reasons
                fc["verification_status"] = "assumption_changed"
                changed_any = True
                continue

            seen_h = {row["horizon_s"] for row in fc["verified_rows"]}
            target_ts = fc.get("target_ts") or fc.get("target_timestamps") or []
            dt_est = float(fc.get("dt_est_s") or 1.0)
            n_before = len(fc["verified_rows"])
            for idx, (ts_target, c_pred, lo_p, hi_p) in enumerate(zip(target_ts, fc["central"], fc["lo"], fc["hi"])):
                h_s = int(round(ts_target - fc["issue_t"]))
                if h_s in seen_h or h_s <= 0:
                    continue
                # Horizon-adaptive tolerance: bounded [1.5s, 10.0s], scaled gently to 5% of horizon and 1.2x sampling dt
                tol_s = min(10.0, max(1.5, 0.05 * h_s, 1.2 * dt_est))
                if now_t >= (fc["issue_t"] + 0.5 * h_s) and abs(now_t - ts_target) <= tol_s:
                    err = obs - float(c_pred)
                    pers_err = abs(obs - float(fc["baseline_value"])) if _fin(fc.get("baseline_value")) else None
                    cov = bool(float(lo_p) <= obs <= float(hi_p)) if (_fin(lo_p) and _fin(hi_p)) else None
                    fc["verified_rows"].append({
                        "horizon_s": h_s,
                        "target_t": ts_target,
                        "observed_at": now_t,
                        "match_tol_s": round(tol_s, 2),
                        "observed": _r(obs, 3),
                        "predicted": c_pred,
                        "lo": lo_p,
                        "hi": hi_p,
                        "error": _r(err, 3),
                        "abs_error": _r(abs(err), 3),
                        "persistence_abs_error": _r(pers_err, 3),
                        "covered": cov,
                    })
                    st.residuals_by_target.setdefault(sig, collections.deque(maxlen=120)).append(err)
                    b_key = f"{sig}:{_h_bucket(h_s)}"
                    st.residuals_by_bucket.setdefault(b_key, collections.deque(maxlen=120)).append(err)
                    if st.residual_provenance:
                        rep = st.residual_provenance.setdefault("replaced", {})
                        for rk in (sig, b_key):
                            rep[rk] = min(120, int(rep.get(rk, 0)) + 1)
                    changed_any = True

            # the figures below depend only on the rows: unchanged rows, unchanged figures (a restored forecast without them gets them once)
            if fc["verified_rows"] and (len(fc["verified_rows"]) > n_before or fc.get("mae") is None):
                aes = [r["abs_error"] for r in fc["verified_rows"]]
                es = [r["error"] for r in fc["verified_rows"]]
                paes = [r["persistence_abs_error"] for r in fc["verified_rows"] if r["persistence_abs_error"] is not None]
                covs = [int(r["covered"]) for r in fc["verified_rows"] if r["covered"] is not None]
                fc["mae"] = _r(float(np.mean(aes)), 3)
                fc["rmse"] = _r(math.sqrt(float(np.mean(np.square(es)))), 3)
                fc["bias"] = _r(float(np.mean(es)), 3)
                fc["persistence_mae"] = _r(float(np.mean(paes)), 3) if paes else None
                fc["covered_fraction"] = _r(float(np.mean(covs)), 3) if covs else None
                fc["verification_status"] = "verified" if len(fc["verified_rows"]) >= len(target_ts) else "partially_verified"

        st.verified_against = (seen, ends)
        return changed_any

    # ------------------------------------------------------------------ What-If Scenario Comparison (Passive)
    def run_what_if(
        self,
        mode: str,
        *,
        scenario_type: str = "continue_current",
        target_rpm: Optional[float] = None,
        duty_delta_pct: Optional[float] = None,
        load_delta_a: float = 0.0,
        horizon_s: int = 60,
    ) -> Dict[str, Any]:
        """Virtual passive scenario evaluation. Never sends commands to hardware."""
        mode = (mode or "").upper()
        if mode not in ("PHYSICAL", "SIMULATION"):
            raise ValueError("mode must be PHYSICAL or SIMULATION")
        horizon_s = int(max(10, min(300, horizon_s)))
        meas = self.diag.measurements(mode)
        vals = meas.get("values") or {}
        online = bool(meas.get("handshake") and meas.get("telemetry_fresh") and vals) if mode == "PHYSICAL" else bool(meas.get("running") and meas.get("sim_t") is not None)
        if not online:
            return {"available": False, "mode": mode, "reason": "Live telemetry is required as initial conditions for what-if comparison.", "scenarios": []}

        hist_rows = self._get_history_rows(mode, self.diag.anomaly.state(mode) if hasattr(self.diag, "anomaly") else {})
        r_raw = (vals.get("rpm") or {}).get("value")
        i_raw = (vals.get("current") or {}).get("value")
        v_raw = (vals.get("voltage") or {}).get("value")
        t_raw = (vals.get("housing") or {}).get("value")
        cur_rpm = float(r_raw) if (vals.get("rpm") or {}).get("source") in (M.MEASURED, M.SIMULATED) and _fin(r_raw) else 0.0
        cur_i = float(i_raw) if (vals.get("current") or {}).get("source") in (M.MEASURED, M.SIMULATED) and _fin(i_raw) else 0.0
        cur_v = float(v_raw) if (vals.get("voltage") or {}).get("source") in (M.MEASURED, M.SIMULATED) and _fin(v_raw) else None
        cur_T = float(t_raw) if (vals.get("housing") or {}).get("source") in (M.MEASURED, M.SIMULATED) and _fin(t_raw) else None
        rc = _fit_thermal_rc(hist_rows)

        # Build baseline + requested comparison scenarios around identical t0
        d_raw = (vals.get("duty") or {}).get("value")
        cur_duty = float(d_raw) if _fin(d_raw) else 0.0
        red_rpm = max(0.0, min(NOMINAL_RPM_MAX, float(target_rpm))) if _fin(target_rpm) else max(0.0, round(cur_rpm * 0.7))
        inc_rpm = min(NOMINAL_RPM_MAX, round(cur_rpm * 1.25)) if cur_rpm > 0 else 1200.0

        specs = [
            ("continue_current", "Continue current operation", cur_rpm, 0.0),
            ("reduce_demand", "Reduce speed / demand", red_rpm, float(load_delta_a if scenario_type == "reduce_demand" else 0.0)),
            ("stop_cool", "Stop drive (cooling coast-down)", 0.0, 0.0),
        ]
        if scenario_type == "increase_demand":
            specs.append(("increase_demand", "Hypothetical demand increase", inc_rpm, float(load_delta_a)))
        elif scenario_type == "hypothetical_load":
            specs.append(("hypothetical_load", f"Hypothetical load offset ({load_delta_a:+.2f} A)", cur_rpm, float(load_delta_a)))
        elif scenario_type == "custom":
            custom_r = max(0.0, min(NOMINAL_RPM_MAX, float(target_rpm))) if _fin(target_rpm) else max(0.0, min(NOMINAL_RPM_MAX, cur_rpm * (1.0 + float(duty_delta_pct or 0.0) / 100.0)))
            specs.append(("custom", "Operator-defined hypothetical scenario", custom_r, float(load_delta_a)))

        steps = list(range(10, horizon_s + 1, 10))
        if not steps or steps[-1] != horizon_s:
            steps.append(horizon_s)

        limits = _safe_limits()
        ref_info = self.diag._references() if mode == "PHYSICAL" and hasattr(self.diag, "_references") else {}
        t_specs = _threshold_specs(mode, limits, ref_info, meas=meas, history=hist_rows)
        t_warn = float(t_specs["housing"]["warn"])
        i_warn = float(t_specs["current"]["warn"])
        ref_ver = ((ref_info.get("active") or {}).get("version")) if mode == "PHYSICAL" else "sim-c2"
        st_mode = self._modes[mode]
        base_fc = (st_mode.latest_bundle or {}).get("forecasts", {})
        base_housing_fid = (base_fc.get("housing") or {}).get("forecast_id")
        anom_now = self.diag.anomaly.state(mode) if hasattr(self.diag, "anomaly") else {}
        ev_refs = [a["id"] for a in (anom_now.get("anomalies") or [])[:4] if a.get("id")]
        if base_housing_fid:
            ev_refs.insert(0, base_housing_fid)

        init_cond = {
            "rpm": _r(cur_rpm, 1),
            "current": _r(cur_i, 3),
            "voltage": _r(cur_v, 2),
            "housing": _r(cur_T, 2),
            "duty_pct": _r(cur_duty, 1),
            "operating_state": (anom_now.get("operating_context") or {}).get("operating_state"),
        }

        scenarios_out: List[Dict[str, Any]] = []
        baseline_end: Optional[Dict[str, Optional[float]]] = None
        for s_type, s_label, tgt_rpm, d_i in specs:
            sc_id = f"WIF-{mode[:3]}-{s_type.upper()}"
            if mode == "SIMULATION":
                prov = "PREDICTED (SIMULATED)"
                applicability = "Simulated grey-box & thermal dynamics (never hardware proof)"
                eligible = True
            else:
                if s_type in ("continue_current", "stop_cool") and rc is not None:
                    prov = "PREDICTED (PHYSICAL THERMAL RC)"
                    applicability = "Derived from physical initial state & identified RC cooling parameters"
                    eligible = True
                else:
                    prov = "EXPERIMENTAL_HYPOTHETICAL"
                    applicability = "No validated physical action-conditioned model exists for this motor yet; shown as illustrative proportional scaling only"
                    eligible = False

            # Rollout trajectories coherently from identical t0 using analytical RC step when identified
            r_traj, i_traj, t_traj, t_lo_traj, t_hi_traj, p_traj = [], [], [], [], [], []
            tau_r = 2.0 if s_type != "stop_cool" else 5.0
            i_ratio = (tgt_rpm / max(cur_rpm, 100.0)) if (s_type != "stop_cool" and cur_rpm > 50.0) else 0.0
            e_tot = 0.0
            for idx_h, h in enumerate(steps):
                r_h = tgt_rpm + (cur_rpm - tgt_rpm) * math.exp(-h / tau_r)
                i_h = max(0.0, (0.05 if s_type == "stop_cool" else max(0.2, cur_i * (0.35 + 0.65 * i_ratio) + d_i)))
                T_lo, T_hi = None, None
                if cur_T is not None:
                    if rc is not None:
                        t_ss = rc["base_c"] + (rc["alpha"] / rc["beta"]) * (i_h ** 2)
                        T_cur = max(-20.0, t_ss + (cur_T - t_ss) * math.exp(-rc["beta"] * h))
                        half_t = max(NOISE_FLOOR["housing"], 1.645 * max(0.15, rc["resid_std"]) * math.sqrt(h)) * (1.0 if eligible else 1.5)
                    else:
                        scale_h = (i_h ** 2) / max(cur_i ** 2, 0.25) - 1.0 if cur_i > 0.1 else -0.02
                        T_cur = cur_T + (h / 60.0) * (0.6 * scale_h if s_type != "stop_cool" else -0.4)
                        half_t = max(0.35, 0.30 * math.sqrt(h))
                    T_lo, T_hi = T_cur - half_t, T_cur + half_t
                else:
                    T_cur = None
                p_h = (cur_v * i_h) if cur_v is not None else None
                if p_h is not None:
                    dt_seg = steps[idx_h] - (steps[idx_h - 1] if idx_h > 0 else 0)
                    e_tot += p_h * dt_seg
                r_traj.append(_r(r_h, 1))
                i_traj.append(_r(i_h, 3))
                t_traj.append(_r(T_cur, 2) if T_cur is not None else None)
                t_lo_traj.append(_r(T_lo, 2) if T_lo is not None else None)
                t_hi_traj.append(_r(T_hi, 2) if T_hi is not None else None)
                p_traj.append(_r(p_h, 2) if p_h is not None else None)

            end_vals = {
                "housing": t_traj[-1],
                "current": i_traj[-1],
                "rpm": r_traj[-1],
                "power": p_traj[-1],
                "energy_j": _r(e_tot, 1) if cur_v is not None else None,
            }
            if baseline_end is None:
                baseline_end = end_vals
            diff_vs_base = {
                "delta_housing_c": _r(end_vals["housing"] - baseline_end["housing"], 2) if (end_vals["housing"] is not None and baseline_end["housing"] is not None) else None,
                "delta_current_a": _r(end_vals["current"] - baseline_end["current"], 3) if (end_vals["current"] is not None and baseline_end["current"] is not None) else None,
                "delta_rpm": _r(end_vals["rpm"] - baseline_end["rpm"], 1) if (end_vals["rpm"] is not None and baseline_end["rpm"] is not None) else None,
                "delta_power_w": _r(end_vals["power"] - baseline_end["power"], 2) if (end_vals["power"] is not None and baseline_end["power"] is not None) else None,
                "delta_energy_j": _r(end_vals["energy_j"] - baseline_end["energy_j"], 1) if (end_vals["energy_j"] is not None and baseline_end["energy_j"] is not None) else None,
            }

            warns = []
            if t_traj[-1] is not None and t_traj[-1] >= t_warn:
                warns.append(f"Housing predicted to exceed {t_warn:.1f} °C warning limit within {horizon_s} s.")
            if i_traj[-1] >= i_warn:
                warns.append(f"Current stays above {i_warn:.2f} A warning limit.")

            v_txt = f"{_r(cur_v, 1)}" if cur_v is not None else "unknown"
            hyp_change = {
                "scenario_type": s_type,
                "target_rpm": _r(tgt_rpm, 1),
                "duty_delta_pct": _r(duty_delta_pct, 1) if duty_delta_pct is not None else None,
                "load_offset_a": _r(d_i, 2),
                "horizon_s": horizon_s,
                "explicit_assumptions": f"Steady voltage ({v_txt} V), target {tgt_rpm:.0f} rpm + load {d_i:+.2f} A from shared t0.",
            }
            unc_block = {
                "status": "EMPIRICAL_OR_RC_ESTIMATE" if eligible else "EXPERIMENTAL_DISPERSION_ONLY",
                "bounds_available": bool(t_lo_traj and t_lo_traj[-1] is not None),
                "lo_housing": t_lo_traj,
                "hi_housing": t_hi_traj,
                "note": "Simulation/thermal RC uncertainty spread; not a guaranteed 90% physical probability interval.",
            }

            scenarios_out.append({
                "scenario_id": sc_id,
                "forecast_id": base_housing_fid or f"{sc_id}-BASE",
                "scenario_type": s_type,
                "label": s_label,
                "provenance": prov,
                "comparison_eligible": eligible,
                "applicability": applicability,
                "model_applicability": {"eligible": eligible, "provenance": prov, "reason": applicability},
                "model_version": "torqva-whatif-v2.1",
                "reference_version": ref_ver,
                "evidence_references": list(ev_refs),
                "initial_operating_conditions": dict(init_cond),
                "hypothetical_operating_change": hyp_change,
                "assumptions": {
                    "initial_rpm": _r(cur_rpm, 1),
                    "target_rpm": _r(tgt_rpm, 1),
                    "initial_duty_pct": _r(cur_duty, 1),
                    "load_offset_a": _r(d_i, 2),
                    "horizon_s": horizon_s,
                },
                "steps_s": steps,
                "trajectories": {"rpm": r_traj, "current": i_traj, "housing": t_traj, "housing_lo": t_lo_traj, "housing_hi": t_hi_traj, "power": p_traj},
                "predicted_outcomes": {"steps_s": steps, "trajectories": {"rpm": r_traj, "current": i_traj, "housing": t_traj, "housing_lo": t_lo_traj, "housing_hi": t_hi_traj, "power": p_traj}, "end_values": end_vals, "predicted_energy_j": end_vals["energy_j"], "warnings": warns},
                "predicted_differences": diff_vs_base,
                "uncertainty": unc_block,
                "predicted_energy_j": end_vals["energy_j"],
                "warnings": warns,
                "limitations": [
                    "Virtual scenario comparison only; passive — never commands the physical motor.",
                    *(["Simulated dynamics only; never hardware validation."] if mode == "SIMULATION" else []),
                    *(["Requires validated physical intervention experiments before guiding real corrective control (Page 4/7)."] if not eligible else []),
                ],
            })

        return {
            "available": True,
            "mode": mode,
            "horizon_s": horizon_s,
            "initial_state": {"rpm": _r(cur_rpm, 1), "current": _r(cur_i, 3), "voltage": _r(cur_v, 2), "housing": _r(cur_T, 2), "duty": _r(cur_duty, 1)},
            "contract_version": "page4-whatif-contract-v1",
            "scenarios": scenarios_out,
        }

    # ------------------------------------------------------------------ Helpers & assembly
    def _get_history_rows(self, mode: str, anom: Dict[str, Any]) -> List[Dict[str, Any]]:
        series = anom.get("series") or []
        if series:
            rows = [dict(r) for r in series]
            if mode == "PHYSICAL":
                # Enrich with 400 Hz ADXL345 FIFO vib_history if series omits vib_rms
                model = getattr(getattr(self.diag, "_bridge", lambda: None)(), "model", None)
                vib_hist = list(getattr(model, "vib_history", []) or [])
                if vib_hist and not any(_fin(r.get("vib_rms")) for r in rows):
                    by_sec = {int(round(float(v["t"]))): float(v["vib_rms"]) for v in vib_hist if _fin(v.get("t")) and _fin(v.get("vib_rms"))}
                    for r in rows:
                        if _fin(r.get("t")):
                            vr = by_sec.get(int(round(float(r["t"]))))
                            if vr is not None:
                                r["vib_rms"] = vr
            return rows
        if mode == "PHYSICAL" and hasattr(self.diag, "_history"):
            try:
                hist, _ = self.diag._history()
                return list(hist[-180:])
            except Exception:  # noqa: BLE001
                return []
        return []

    def _calibration_readiness(self, mode: str, st: _ModePredState, bundle: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        verified_phys = 0
        cont = getattr(self.diag, "continuous", None)
        if cont is not None:
            try:
                if hasattr(cont, "verified_physical_count"):
                    verified_phys = int(cont.verified_physical_count() or 0)
                elif hasattr(cont, "summary"):
                    verified_phys = int((cont.summary("PHYSICAL") or {}).get("verified_physical_sessions") or 0)
                elif hasattr(cont, "qualify"):
                    verified_phys = int(((cont.qualify("PHYSICAL") or {}).get("class_counts") or {}).get("VERIFIED_PHYSICAL") or 0)
            except Exception:  # noqa: BLE001
                verified_phys = 0

        rc_active = bool(((bundle or {}).get("forecasts") or {}).get("housing", {}).get("model_version") == "torqva-thermal-rc-v2")
        return {
            "physical_calibrated": False,
            "simulation_calibrated": bool(mode == "SIMULATION"),
            "verified_physical_sessions": verified_phys,
            "thermal_rc_active_in_session": rc_active,
            "thermal_coverage_note": (
                "Physical forecast interval coverage remains uncalibrated (9.1% empirical thermal interval coverage observed in prior uncalibrated backtest; bounds are not guaranteed 90% coverage)."
            ),
            "future_physical_learning_requirements": [
                "Collect >= 8 VERIFIED_PHYSICAL recordings with >= 60 steady/ramping rows across 0–3000 RPM with housing DS18B20 temperature to calibrate thermal RC (alpha, beta) & damped-trend parameters.",
                "Accumulate >= 15 verified forecast residuals per signal and horizon bucket (short <=30 s, mid <=120 s, long >120 s) under unchanged operating assumptions for empirical conformal bounds.",
                "Degradation-to-failure physical runs are required before any RUL or failure-date estimation can be supported.",
            ],
        }

    def _sim_c2_bundle(self, mode: str, horizon_s: int) -> Optional[Dict[str, Any]]:
        o = getattr(self.diag.service, "orch", None)
        if o is None or not getattr(o, "buf", None) or not getattr(o, "pred", None):
            return None
        try:
            from torqva.analysis.prediction import StateSummary
            st_sum = StateSummary.from_windows(o.buf[-10:])
            post = getattr(o, "post", None)
            if post is None:
                from torqva.analysis.hypotheses import HYPS, Posterior
                uni = {h: 1.0 / len(HYPS) for h in HYPS}
                post = Posterior(uni, len(o.buf))
            pred_res = o.pred.predict(post, st_sum, "CONTINUE_MONITORING", 0.0, min(120, max(30, horizon_s)))
            sig_map = {}
            for sig in ("housing", "current", "rpm", "vib_rms"):
                if sig in pred_res.mean:
                    m_arr = pred_res.mean[sig]
                    lo_arr = pred_res.lo[sig]
                    hi_arr = pred_res.hi[sig]

                    def _make_interp(ma, la, ha):
                        def _fn(h: int) -> Tuple[float, float, float]:
                            idx = min(len(ma) - 1, max(0, int(h) - 1))
                            return float(ma[idx]), float(la[idx]), float(ha[idx])
                        return _fn

                    sig_map[sig] = {
                        "method": "Simulation grey-box thermal/electrical predictor (split-conformal interval)",
                        "interp_fn": _make_interp(m_arr, lo_arr, hi_arr),
                        "uncertainty_status": "CONFORMAL_CALIBRATED_SIM",
                        "validation_status": "SIMULATION_VALIDATED",
                        "model_version": f"c2-sim-v{getattr(o.pred, 'version', 1)}",
                    }
            return {"available": bool(sig_map), "signals": sig_map}
        except (AttributeError, KeyError, IndexError, ValueError):  # a wrong call signature (TypeError) must surface, not hide the predictor
            return None

    def _session_id(self, mode: str) -> Optional[str]:
        if mode == "PHYSICAL" and hasattr(self.diag, "_recording_session"):
            return self.diag._recording_session()
        o = getattr(self.diag.service, "orch", None)
        return getattr(o, "session", None) if o is not None else None

    def _reliability_metrics(self, st: _ModePredState) -> Dict[str, Any]:
        verified = [f for f in st.forecasts if f["verified_rows"]]
        by_sig: Dict[str, Dict[str, Any]] = {}
        for f in verified:
            sig = f["signal"]
            bucket = by_sig.setdefault(sig, {"signal": sig, "label": LABELS.get(sig, sig), "unit": f["unit"], "aes": [], "es": [], "paes": [], "covs": [], "widths": [], "count": 0})
            bucket["count"] += 1
            for r in f["verified_rows"]:
                bucket["aes"].append(r["abs_error"])
                bucket["es"].append(r["error"])
                if r.get("persistence_abs_error") is not None:
                    bucket["paes"].append(r["persistence_abs_error"])
                if r.get("covered") is not None:
                    bucket["covs"].append(int(r["covered"]))
                if _fin(r.get("lo")) and _fin(r.get("hi")):
                    bucket["widths"].append(float(r["hi"]) - float(r["lo"]))
        out_sigs = []
        for s, b in by_sig.items():
            mae = float(np.mean(b["aes"])) if b["aes"] else None
            p_mae = float(np.mean(b["paes"])) if b["paes"] else None
            out_sigs.append({
                "signal": s,
                "label": b["label"],
                "unit": b["unit"],
                "evaluated_forecasts": b["count"],
                "evaluated_points": len(b["aes"]),
                "mae": _r(mae, 3),
                "rmse": _r(math.sqrt(float(np.mean(np.square(b["es"])))), 3) if b["es"] else None,
                "bias": _r(float(np.mean(b["es"])), 3) if b["es"] else None,
                "persistence_mae": _r(p_mae, 3) if p_mae is not None else None,
                "skill_vs_persistence": _r((p_mae - mae) / max(p_mae, 1e-6), 3) if (mae is not None and p_mae is not None) else None,
                "observed_coverage": _r(float(np.mean(b["covs"])), 3) if b["covs"] else None,
                "mean_interval_width": _r(float(np.mean(b["widths"])), 3) if b["widths"] else None,
            })
        return {
            "total_stored": len(st.forecasts),
            "verified_count": len(verified),
            "assumption_changed_count": sum(1 for f in st.forecasts if f.get("assumption_changed")),
            "by_signal": out_sigs,
        }

    def _risk_heatmap(self, forecasts: Dict[str, Any]) -> Dict[str, Any]:
        """Normalized predicted distance to applicable warning threshold across target signals x forecast horizons."""
        rows_meta, cells, col_labels = [], [], []
        first_steps = next((f["horizon_steps_s"] for f in forecasts.values() if f.get("available") and f.get("horizon_steps_s")), [])
        if not first_steps:
            return {"rows": [], "columns": [], "cells": [], "metric": "Normalized threshold proximity (1.0 = warning limit)"}
        # Select up to 6 clean evenly-spaced horizon columns
        if len(first_steps) > 6:
            idxs = sorted(set(int(round(i * (len(first_steps) - 1) / 5.0)) for i in range(6)))
        else:
            idxs = list(range(len(first_steps)))
        col_labels = [f"+{first_steps[i]}s" for i in idxs]

        tracked_threshold_sigs = ("housing", "current", "voltage", "heating_rate", "vib_rms")
        for sig, f in forecasts.items():
            if sig == "energy" or sig not in tracked_threshold_sigs:
                continue
            tc = f.get("threshold_check") or {}
            lim = tc.get("applicable_limit")
            if not f.get("available"):
                # Missing/unsupported target never hides silently or reads green: emit neutral unavailable cells
                rows_meta.append({"key": sig, "label": f.get("label", sig), "unit": f.get("unit", ""), "limit": lim, "status": "unavailable"})
                cells.append([None for _ in idxs])
                continue
            if not _fin(lim) or lim == 0:
                continue
            rows_meta.append({
                "key": sig, "label": f["label"], "unit": f["unit"], "limit": lim,
                "category": tc.get("threshold_category"), "protection_note": tc.get("protection_note"),
            })
            mid_v = tc.get("band_midpoint")
            half_v = tc.get("band_half_span")
            row_vals = []
            c_arr = f["central"]
            for i in idxs:
                if i < len(c_arr) and _fin(c_arr[i]):
                    if _fin(mid_v) and _fin(half_v) and float(half_v) > 0:
                        ratio = abs(float(c_arr[i]) - float(mid_v)) / float(half_v)
                    else:
                        ratio = float(c_arr[i]) / float(lim)
                    row_vals.append(round(min(2.5, max(0.0, ratio)), 3))
                else:
                    row_vals.append(None)
            cells.append(row_vals)
        return {
            "rows": rows_meta,
            "columns": col_labels,
            "cells": cells,
            "metric": "Normalized threshold proximity (0.0 = band midpoint / zero baseline, 1.0 = configured warning/protection limit; '—' = unavailable, never normal)",
        }

    def _assemble_state_payload(self, mode, st, meas, anom, ref_info, horizon_s, now) -> Dict[str, Any]:
        bundle = st.latest_bundle or self._build_forecast_bundle(mode, st, meas, anom, ref_info, horizon_s, now)
        warnings_list = sorted(st.warnings.values(), key=lambda w: (w.get("severity") != "warn", w.get("estimated_crossing_h_s") or 99999))
        active_warnings = [w for w in warnings_list if w.get("state") in ("newly_generated", "active", "increasing_concern", "decreasing_concern")]
        earliest = min((w["estimated_crossing_h_s"] for w in active_warnings if w.get("estimated_crossing_h_s") is not None), default=None)

        op_class = getattr(st, "dev_op_class", None) or anom.get("operating_classification") or classify_operating_severity(
            rpm=((meas.get("values") or {}).get("rpm") or {}).get("value"),
            requested_rpm=(meas.get("command_status") or {}).get("requested_rpm"),
            pwm_saturated=bool((meas.get("command_status") or {}).get("pwm_saturated")),
            online=True,
        )
        if op_class.get("tier") == "CRITICAL":
            overall = {"state": "WARNING_PREDICTED", "label": "Protection violation / critical operating condition", "tone": "crit", "severity_tier": "CRITICAL"}
        elif any(w["severity"] == "warn" for w in active_warnings):
            overall = {"state": "WARNING_PREDICTED", "label": "Potential threshold crossing predicted", "tone": "warn", "severity_tier": "WARNING"}
        elif active_warnings:
            overall = {"state": "UNCERTAINTY_WATCH", "label": "Uncertainty band approaches limit", "tone": "info", "severity_tier": "WARNING"}
        elif bundle["max_supported_horizon_s"] == 0:
            overall = {"state": "INSUFFICIENT_EVIDENCE", "label": "Collecting baseline history", "tone": "wait", "severity_tier": op_class.get("tier", "NORMAL")}
        elif (anom.get("reference") or {}).get("state") == "UNFAMILIAR_OPERATING_CONDITION":
            overall = {"state": "UNFAMILIAR_CONDITIONS", "label": "Elevated uncertainty (unfamiliar regime)", "tone": "warn", "severity_tier": "WARNING"}
        else:
            overall = {
                "state": "FORECAST_AVAILABLE",
                "label": "No threshold crossing predicted",
                "tone": "ok" if op_class.get("tier") != "WARNING" else "warn",
                "severity_tier": op_class.get("tier", "NORMAL"),
            }

        sq = anom.get("sensor_quality") or {}
        summary = self._summary(mode, overall, bundle, active_warnings, earliest, sensor_quality=sq)
        priority = {"housing": 0, "current": 1, "rpm": 2, "vib_rms": 3, "accel_variability": 3, "power": 4, "voltage": 5, "energy": 8}
        history_list = sorted(list(reversed(list(st.forecasts)))[:40], key=lambda f: (-round(float(f.get("issued_at") or 0), 1), priority.get(f.get("signal"), 6)))
        calib_ready = self._calibration_readiness(mode, st, bundle)
        meta_block = {
            "architecture": "Hybrid Statistical + Physics Thermal RC + Validated ML + Conformal/Empirical Uncertainty",
            "model_version": "torqva-pred-v2.0",
            "anomaly_context_count": len(anom.get("anomalies") or []),
            **self._residual_statistics(st),
            "reference_version": bundle.get("reference_version"),
            "active_motion_signal": bundle.get("active_motion_signal") or M.motion_key(mode, meas.get("values")),
            "regular_rpm_range": [0.0, float(REGULAR_RPM_MAX)],
            "extended_rpm_range": [float(REGULAR_RPM_MAX), float(NOMINAL_RPM_MAX)],
            "nominal_rpm_range": [0.0, float(NOMINAL_RPM_MAX)],
            "overspeed_warn_rpm": float(OVERSPEED_WARN_RPM),
            "overspeed_protect_rpm": float(OVERSPEED_PROTECT_RPM),
            "physical_autonomy_enabled": False,
            "calibration_readiness": calib_ready,
        }
        return {
            "mode": mode,
            "generated_at": now,
            "online": True,
            "device_id": bundle["device_id"],
            "session_id": bundle["session_id"],
            "requested_horizon_s": horizon_s,
            "recommended_horizon_s": bundle["recommended_horizon_s"],
            "max_supported_horizon_s": bundle["max_supported_horizon_s"],
            "history_span_s": bundle["history_span_s"],
            "history_samples": bundle["history_samples"],
            "supported_horizons": list(SUPPORTED_HORIZONS),
            "operating_envelope": operating_envelope_dict(),
            "operating_classification": op_class,
            "overall": overall,
            "summary": summary,
            "forecasts": bundle["forecasts"],
            "warnings": warnings_list,
            "active_warnings_count": len(active_warnings),
            "earliest_crossing_h_s": earliest,
            "risk_heatmap": self._risk_heatmap(bundle["forecasts"]),
            "reliability": self._reliability_metrics(st),
            "history": history_list,
            "rul_support": {"supported": False, "reason": "No validated component degradation or survival model exists; bearing failure dates and remaining useful life are not estimated."},
            "calibration_readiness": calib_ready,
            "sensor_quality": sq,
            "edge_digest": self._edge_digest(mode),
            "model_meta": meta_block,
            "engine_meta": meta_block,
        }

    def _edge_digest(self, mode: str) -> Optional[Dict[str, Any]]:
        """Fail-soft Edge Neural AI + L1-L5 acoustic digest for context; never injected into forecast math."""
        edge = getattr(getattr(getattr(self, "diag", None), "service", None), "edge_ai", None)
        if edge is None:
            return None
        try:
            from torqva.edge_ai import evidence as edge_ev

            ev = edge_ev.summary(edge, mode)
            ac = edge.acoustic_summary(mode) if hasattr(edge, "acoustic_summary") else None
            return {"evidence": ev, "acoustic": ac}
        except Exception:                                      # noqa: BLE001
            return None

    @staticmethod
    def _summary(mode, overall, bundle, active_warnings, earliest, sensor_quality: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        if bundle["max_supported_horizon_s"] == 0:
            return {
                "what": "Collecting initial telemetry window",
                "why": f"Forecasting needs at least 5 valid samples over >= 4 s (currently {bundle['history_samples']} sample(s)).",
                "next": "Continue monitoring passively until statistical & thermal models have minimum evidence.",
                "limitations": ["Insufficient observation history for forward extrapolation."],
            }
        if active_warnings:
            w0 = active_warnings[0]
            what = f"Potential crossing in {w0['label'].lower()} (~+{earliest} s)" if earliest is not None else "Potential threshold crossing in forecast"
            why = w0["summary"] + f" Based on {bundle['forecasts'][w0['signal']]['method']}."
        else:
            h_th = bundle["forecasts"].get("housing") or {}
            what = overall["label"]
            why = (
                f"Over the next {h_th.get('effective_horizon_s', bundle['max_supported_horizon_s'])} s under current operating assumptions, central forecasts remain within configured limits"
                + (" (simulated data)." if mode == "SIMULATION" else f" ({h_th.get('method', 'hybrid forecasting')}).")
            )
        lims = []
        if mode == "PHYSICAL" and (bundle.get("forecasts", {}).get("housing") or {}).get("uncertainty_status") == "CALIBRATION_PENDING":
            lims.append("Physical interval coverage calibration is pending empirical forecast residuals; bounds are not guaranteed 90% coverage.")
        if mode == "SIMULATION":
            lims.append("All trajectories use software simulator models and are not physical hardware validation.")
        sq = sensor_quality or {}
        if sq.get("audio_clipping"):
            lims.append("INMP441 acoustic signal clipped; acoustic forecasts reflect clipped samples.")
        if (sq.get("vib_overruns") or 0) > 0:
            lims.append(f"ADXL345 FIFO reported {sq['vib_overruns']} sample overrun(s); vibration spectral trajectories may be degraded.")
        if sq.get("stale"):
            lims.append("Stale channel(s) withheld from forecast updates: " + ", ".join(s.get("label", s.get("signal", "")) for s in sq["stale"]))
        lims.append("Remaining useful life and bearing failure dates are unsupported without a validated degradation model.")
        return {"what": what, "why": why, "next": "Inspect uncertainty bands, explore What-If Scenario Studio, or compare past predictions against observed telemetry below.", "limitations": lims}

    def _offline_payload(self, mode, st, meas, anom, ref_info, horizon_s, now) -> Dict[str, Any]:
        calib_ready = self._calibration_readiness(mode, st)
        ref_ver = ((ref_info.get("active") or {}).get("version")) if mode == "PHYSICAL" else "sim-c2"
        meta_block = {
            "architecture": "Hybrid Statistical + Physics Thermal RC + Uncertainty",
            "model_version": "torqva-pred-v2.0",
            "reference_version": ref_ver,
            "active_motion_signal": M.motion_key(mode, meas.get("values")),
            "regular_rpm_range": [0.0, float(REGULAR_RPM_MAX)],
            "extended_rpm_range": [float(REGULAR_RPM_MAX), float(NOMINAL_RPM_MAX)],
            "nominal_rpm_range": [0.0, float(NOMINAL_RPM_MAX)],
            "overspeed_warn_rpm": float(OVERSPEED_WARN_RPM),
            "overspeed_protect_rpm": float(OVERSPEED_PROTECT_RPM),
            "physical_autonomy_enabled": False,
            "calibration_readiness": calib_ready,
        }
        return {
            "mode": mode,
            "generated_at": now,
            "online": False,
            "device_id": meas.get("device_id") if mode == "PHYSICAL" else None,
            "session_id": self._session_id(mode),
            "requested_horizon_s": horizon_s,
            "recommended_horizon_s": 0,
            "max_supported_horizon_s": 0,
            "history_span_s": 0.0,
            "history_samples": 0,
            "supported_horizons": list(SUPPORTED_HORIZONS),
            "operating_envelope": operating_envelope_dict(),
            "operating_classification": classify_operating_severity(online=False),
            "overall": {"state": "WAITING_FOR_TELEMETRY", "label": "Waiting for telemetry", "tone": "off", "severity_tier": "UNAVAILABLE"},
            "summary": {
                "what": "Waiting for telemetry",
                "why": meas.get("reason") or ("No fresh physical telemetry available." if mode == "PHYSICAL" else "No simulation scenario is running."),
                "next": "Connect the hardware device or run chronological rolling-origin historical forecast analysis below." if mode == "PHYSICAL" else "Start a simulation scenario in Scenario Studio or analyze recorded history below.",
                "limitations": ["Live forecasting requires fresh telemetry."],
            },
            "forecasts": {},
            "warnings": sorted(st.warnings.values(), key=lambda w: w.get("updated_at", 0), reverse=True),
            "active_warnings_count": 0,
            "earliest_crossing_h_s": None,
            "risk_heatmap": {"rows": [], "columns": [], "cells": [], "metric": "Unavailable while offline"},
            "reliability": self._reliability_metrics(st),
            "history": list(reversed(list(st.forecasts)))[:40],
            "rul_support": {"supported": False, "reason": "No validated component degradation model exists."},
            "calibration_readiness": calib_ready,
            "sensor_quality": anom.get("sensor_quality") or {},
            "edge_digest": self._edge_digest(mode),
            "model_meta": meta_block,
            "engine_meta": meta_block,
        }

    # ------------------------------------------------------------------ Rolling-Origin Backtest on Recorded Sessions
    def analyze_session(self, mode: str, session_id: str, horizon_s: int = 30) -> Dict[str, Any]:
        """Pure read-only chronological rolling-origin forecast evaluation on an existing recorded session."""
        mode = (mode or "").upper()
        if mode not in ("PHYSICAL", "SIMULATION"):
            raise ValueError("mode must be PHYSICAL or SIMULATION")
        sdir = self.diag.anomaly._resolve_session_dir(mode, session_id)
        classification = REC.classify_session(sdir)
        rows = self.diag.anomaly._read_csv_rows(sdir / "readings.csv")
        clocks = [r for r in rows if _fin(r.get("t"))]
        abs_r = [r for r in clocks if r["t"] >= REC.ABSOLUTE_TIME]
        rel_r = [r for r in clocks if r["t"] < REC.ABSOLUTE_TIME]
        clean = (rel_r if len(rel_r) >= len(abs_r) else abs_r) if (abs_r and rel_r) else clocks

        by_sec: Dict[int, Dict[str, Any]] = {}
        for r in clean:
            by_sec[int(round(r["t"]))] = r
        sampled = [by_sec[k] for k in sorted(by_sec)]
        if len(sampled) < 25:
            return {"mode": mode, "session_id": session_id, "classification": classification, "evaluated": 0, "summary": {"what": "Recording too short for chronological backtest (< 25 s)."}, "by_signal": [], "points": []}

        h_eval = int(max(10, min(60, horizon_s)))
        eval_rows: Dict[str, Dict[str, Any]] = {}
        sample_points: List[Dict[str, Any]] = []
        for target_sig in ("housing", "current", "rpm"):
            aes, pers_aes, covs = [], [], []
            for idx in range(15, len(sampled) - h_eval, max(5, h_eval // 3)):
                sub = sampled[:idx + 1]
                pts = [(r["t"], r[target_sig]) for r in sub if _fin(r.get(target_sig))]
                if len(pts) < 8:
                    continue
                fut = sampled[idx + h_eval]
                y_true = fut.get(target_sig)
                if not _fin(y_true):
                    continue
                pred = _damped_holt_forecast([p[0] for p in pts], [p[1] for p in pts], [h_eval], noise_floor=NOISE_FLOOR.get(target_sig, 0.1))
                c_p, lo_p, hi_p = pred["mean"][0], pred["lo"][0], pred["hi"][0]
                ae = abs(float(y_true) - c_p)
                pe = abs(float(y_true) - pts[-1][1])
                aes.append(ae); pers_aes.append(pe); covs.append(int(lo_p <= float(y_true) <= hi_p))
                if target_sig == "housing":
                    sample_points.append({"t": fut["t"], "observed": _r(float(y_true), 2), "predicted": _r(c_p, 2), "lo": _r(lo_p, 2), "hi": _r(hi_p, 2)})
            if aes:
                mae = float(np.mean(aes)); pmae = float(np.mean(pers_aes))
                eval_rows[target_sig] = {
                    "signal": target_sig, "label": LABELS[target_sig], "unit": UNITS[target_sig], "horizon_s": h_eval,
                    "origins": len(aes), "mae": _r(mae, 3), "persistence_mae": _r(pmae, 3),
                    "skill_vs_persistence": _r((pmae - mae) / max(pmae, 1e-6), 3), "observed_coverage": _r(float(np.mean(covs)), 3),
                }
        return {
            "mode": mode, "session_id": session_id, "classification": classification, "horizon_s": h_eval,
            "samples": len(clean), "evaluated": sum(v["origins"] for v in eval_rows.values()),
            "by_signal": list(eval_rows.values()), "points": sample_points[-60:],
            "summary": {"what": f"Rolling-origin backtest (+{h_eval} s) across {len(sampled)} s of {classification['class']} telemetry."},
        }
