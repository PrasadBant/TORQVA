"""ThermalTracker V2 (SIMULATION candidate, version "thermal-v2"). The shipped `detection.ThermalTracker` is unchanged and stays the default.

Model: dT/dt = a I^2 + c (rpm / 1000) - b (T - Ta). The extra speed (friction) term follows docs/reports/ai-intelligence-v2/ROOT_CAUSE.md Finding 2:
an I^2-only regression is mis-specified and its cooling coefficient b can change sign. A fit is accepted only if every coefficient has a physical sign,
b >= `b_min`, and R^2 of the lag-difference regression >= `r2_min`. A rejected fit is never silent: `fit` returns False, `reject_reason` says why, and
`fit(..., strict=True)` raises `ThermalFitRejected`. Interface-compatible with ThermalTracker (fit / reset / update / fitted / a / b), plus `c`.
Whether the friction term exists on the physical rig is NOT VERIFIED.
"""
from __future__ import annotations

from typing import Dict, Optional, Sequence

import numpy as np

from torqva.simulation.sim import Window

VERSION = "thermal-v2"


class ThermalFitRejected(RuntimeError):
    pass


class ThermalTrackerV2:
    version = VERSION

    def __init__(self, lag: int = 10, r2_min: float = 0.5, b_min: float = 5e-4, min_windows: int = 60):
        self.lag, self.r2_min, self.b_min, self.min_windows = lag, r2_min, b_min, min_windows
        self.a: Optional[float] = None
        self.b: Optional[float] = None
        self.c: float = 0.0
        self.r2: Optional[float] = None
        self.reject_reason: Optional[str] = None
        self._model_T: Optional[float] = None

    def fit_sequences(self, seqs: Sequence[Sequence[Window]], strict: bool = False) -> bool:
        X, y = [], []
        for ws in seqs:
            if len(ws) <= self.lag + 20:
                continue
            T = np.array([w.housing for w in ws], float)
            Ta = np.array([w.ambient for w in ws], float)
            I2 = np.array([w.current ** 2 for w in ws], float)
            R = np.array([w.rpm for w in ws], float) / 1000.0
            if not (np.isfinite(T).all() and np.isfinite(Ta).all() and np.isfinite(I2).all() and np.isfinite(R).all()):
                continue
            y.append((T[self.lag:] - T[:-self.lag]) / self.lag)
            X.append(np.column_stack([I2[:-self.lag], R[:-self.lag], -(T[:-self.lag] - Ta[:-self.lag])]))
        n = sum(len(v) for v in y)
        return self._solve(np.vstack(X) if X else None, np.concatenate(y) if y else None, n, strict)

    def fit(self, windows: Sequence[Window], strict: bool = False) -> bool:
        if len(windows) < self.min_windows:
            return self._reject("too_few_windows", strict)
        return self.fit_sequences([list(windows)], strict)

    def _reject(self, reason: str, strict: bool) -> bool:
        self.a = self.b = self.r2 = None
        self.c = 0.0
        self.reject_reason = reason
        if strict:
            raise ThermalFitRejected(reason)
        return False

    def _solve(self, X, y, n: int, strict: bool) -> bool:
        if X is None or n < 30:
            return self._reject("too_few_windows", strict)
        coef, *_ = np.linalg.lstsq(X, y, rcond=None)
        ss_tot = float(((y - y.mean()) ** 2).sum())
        r2 = 1.0 - float(((y - X @ coef) ** 2).sum()) / ss_tot if ss_tot > 0 else 0.0
        a, c, b = (float(v) for v in coef)
        if not (a > 0 and c >= 0):
            return self._reject(f"non_physical_sign(a={a:.3g},c={c:.3g})", strict)
        if b < self.b_min:
            return self._reject(f"cooling_coefficient_below_floor(b={b:.3g}<{self.b_min})", strict)
        if r2 < self.r2_min:
            return self._reject(f"low_r2({r2:.3f}<{self.r2_min})", strict)
        self.a, self.b, self.c, self.r2, self.reject_reason = a, b, c, r2, None
        return True

    @property
    def fitted(self) -> bool:
        return self.a is not None

    def reset(self, measured_T: float) -> None:
        self._model_T = measured_T

    def update(self, w: Window) -> float:
        if not self.fitted:
            return 0.0
        if self._model_T is None:
            self._model_T = w.housing
        self._model_T += self.a * w.current ** 2 + self.c * w.rpm / 1000.0 - self.b * (self._model_T - w.ambient)
        w.thermal_resid = w.housing - self._model_T
        return w.thermal_resid

    def info(self) -> Dict[str, object]:
        return {"version": VERSION, "fitted": self.fitted, "a": self.a, "b": self.b, "c": self.c, "r2": self.r2, "reject_reason": self.reject_reason}
