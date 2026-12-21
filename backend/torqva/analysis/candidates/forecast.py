"""Phase 2 forecast candidates (SIMULATION only): point forecast from the EXISTING grey-box predictor or from persistence, with conformal intervals
calibrated on the `cal` split in per-experiment blocks (`sim_evaluation.conformal_block_halfwidth`; windows of one experiment are not exchangeable).
No remaining-useful-life or failure-date claim is made: the output is the next FORECAST_H seconds of rpm, vib_rms, current and housing temperature.
"""
from __future__ import annotations

from typing import Any, Dict, List

import numpy as np

from torqva.analysis import sim_evaluation as se


class ForecastCandidate(se.ExistingModelsCandidate):
    feature_columns = ("rpm", "setpoint", "driven", "valid", "duty", "voltage", "current", "power", "housing", "ambient", "vib_rms", "v1x", "v2x", "v3x", "vhf")

    def __init__(self, base: str = "existing", alpha: float = 0.1):
        if base not in ("existing", "persistence"):
            raise ValueError(base)
        super().__init__("engine_fitted", forecast=True)
        self.base, self.alpha = base, alpha
        self.name = f"p2:forecast:{base}:conformal_cal"
        self.q: Dict[str, np.ndarray] = {}

    def select(self, val):          # the shipped predictor's val-split interval recalibration is NOT used: intervals are calibrated on cal below
        return None

    def detect(self, rows):
        n = len(rows)
        return [None] * n, [None] * n, None

    def classify(self, rows, flags, scores, aux, episode):
        return None

    def _origins(self, rows_by_exp):
        return se.forecast_origins(rows_by_exp, self.det, self.tt, self.hm, self.pred)

    def _mean(self, o, s):
        return np.asarray(o[s]["persistence" if self.base == "persistence" else "mean"], float)

    def calibrate(self, cal):
        rows = cal.rows()
        by: Dict[str, Dict[str, List[np.ndarray]]] = {s: {} for s in se.SIGNALS}
        for o in self._origins(rows):
            for s in se.SIGNALS:
                by[s].setdefault(o["experiment_id"], []).append(np.abs(np.asarray(o[s]["y"], float) - self._mean(o, s)))
        self.q = {s: se.conformal_block_halfwidth({e: np.vstack(v) for e, v in by[s].items()}, self.alpha) for s in se.SIGNALS}
        return {"calibrated_on": cal.role, "alpha": self.alpha, "blocks": {s: len(by[s]) for s in se.SIGNALS},
                "halfwidth_h1_h30": {s: [round(float(self.q[s][0]), 5), round(float(self.q[s][-1]), 5)] for s in se.SIGNALS}}

    def forecast(self, rows_by_exp):
        out = []
        for o in self._origins(rows_by_exp):
            r = {k: v for k, v in o.items() if k not in se.SIGNALS}
            for s in se.SIGNALS:
                m = self._mean(o, s)
                q = self.q[s][: len(m)]
                r[s] = {**o[s], "mean": m.tolist(), "lo": (m - q).tolist(), "hi": (m + q).tolist()}
            out.append(r)
        return out
