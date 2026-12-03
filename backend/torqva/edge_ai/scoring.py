"""Neural anomaly scoring: normalised score, per-regime thresholds, persistence and hysteresis.

This is the Python twin of firmware/lib/torqva_core/edge_ai/edge_ai.cpp; the host/firmware parity test drives both with the same input
and requires identical states. The neural anomaly score is an UNFAMILIARITY measure (reconstruction error relative to the healthy
reference for the current speed regime). It is not a fault probability, and a persistent anomaly state is not a confirmed mechanical fault.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import List, Optional

from . import schema as S


def severity_of(norm: float) -> int:
    """0 none, 1 mild (1-2x threshold), 2 moderate (2-4x), 3 strong (>=4x)."""
    if not math.isfinite(norm) or norm < 1.0:
        return 0
    return 1 if norm < 2.0 else (2 if norm < 4.0 else 3)


@dataclass
class ScoreResult:
    state: int
    quality: int
    norm_score: float          # mse / threshold (>= 1.0 means above the healthy reference for this speed regime)
    mse: float
    threshold: float
    severity: int
    speed_bin: int
    over: int
    under: int


class EdgeScorer:
    def __init__(self, thresholds: List[float]):
        if len(thresholds) != S.N_SPEED_BINS:
            raise ValueError("one threshold per speed regime is required")
        self.thr = [float(t) for t in thresholds]
        self.reset()

    def reset(self) -> None:
        self.state = S.ST_UNAVAILABLE
        self.over = 0
        self.under = 0

    def update(self, mse: Optional[float], rpm: Optional[float], quality: int) -> ScoreResult:
        """One analysis window. `mse` is None when no score could be computed."""
        if rpm is None or not math.isfinite(rpm):
            self.state, self.over, self.under = S.ST_UNAVAILABLE, 0, 0
            return ScoreResult(self.state, S.Q_NO_SPEED, 0.0, 0.0, 0.0, 0, 0, 0, 0)
        if quality != S.Q_OK:
            self.state, self.over, self.under = S.ST_UNAVAILABLE, 0, 0
            return ScoreResult(self.state, quality, 0.0, 0.0, 0.0, 0, 0, 0, 0)
        if rpm < S.MIN_RUNNING_RPM:                    # a stopped motor abstains whether or not a score was computed (the firmware never computes one)
            self.state, self.over, self.under = S.ST_NOT_RUNNING, 0, 0
            return ScoreResult(self.state, S.Q_STOPPED, 0.0, 0.0, 0.0, 0, 0, 0, 0)
        if mse is None or not math.isfinite(mse):
            self.state, self.over, self.under = S.ST_UNAVAILABLE, 0, 0
            return ScoreResult(self.state, S.Q_BAD_FEATURES, 0.0, 0.0, 0.0, 0, 0, 0, 0)
        b = S.speed_bin(rpm)
        thr = self.thr[b]
        norm = mse / thr
        if norm >= 1.0:
            self.over += 1
            self.under = 0
        elif norm < S.EXIT_LEVEL:
            self.under += 1
            self.over = 0
        else:
            self.over = 0
        if self.state == S.ST_ANOMALY:
            if self.under >= S.PERSIST_EXIT:
                self.state = S.ST_NORMAL
        elif self.over >= S.PERSIST_ENTER:
            self.state = S.ST_ANOMALY
        elif norm >= 1.0:
            self.state = S.ST_SUSPECT
        else:
            self.state = S.ST_NORMAL
        return ScoreResult(self.state, S.Q_OK, norm, mse, thr, severity_of(norm), b, self.over, self.under)


def run_sequence(thresholds: List[float], mse, rpm, quality) -> List[ScoreResult]:
    sc = EdgeScorer(thresholds)
    return [sc.update(m, r, int(q)) for m, r, q in zip(mse, rpm, quality)]
