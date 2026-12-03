"""Host neural inference with the SAME INT8 model and scoring state machine as the firmware, labelled with its true execution source.

`execution_source` values (schema.EXECUTION_SOURCES): a result produced here is `host_python`, or `simulated_input` when the window itself was
synthesised from simulator state, or `historical` when replayed. It is never `esp32s3`: only a frame that arrived from a real board over
the authenticated device link may carry that label (see service.py).
"""
from __future__ import annotations

import time
from typing import Any, Dict, Optional

import numpy as np

from . import schema as S
from .features import extract
from .model import model_inputs
from .registry import Artifact, load
from .scoring import EdgeScorer, severity_of


class HostEdgeEngine:
    def __init__(self, artifact: Optional[Artifact] = None):
        self.art = artifact or load()
        self.scorer = EdgeScorer(self.art.thresholds)
        self.windows = 0
        self.dropped = 0

    def reset(self) -> None:
        self.scorer.reset()
        self.windows = 0
        self.dropped = 0

    def process(self, words: np.ndarray, rpm: Optional[float], source: str = "host_python", ts: Optional[float] = None) -> Dict[str, Any]:
        """One 1024-sample window (int32 INMP441 words). Returns an edge_* record shaped like the device telemetry."""
        if source not in S.EXECUTION_SOURCES or source == "esp32s3":
            raise ValueError("host inference can never be labelled esp32s3")
        words = np.asarray(words, dtype=np.int32)
        t0 = time.perf_counter()
        if words.shape != (S.WINDOW,):
            self.dropped += 1
            return self._unavailable(S.Q_BAD_FEATURES, source, ts)
        feats, qual = extract(words)
        t1 = time.perf_counter()
        q = int(qual[0])
        rpm_ok = rpm is not None and np.isfinite(rpm)
        mse = None
        if rpm_ok and q == S.Q_OK and rpm >= S.MIN_RUNNING_RPM:
            x = model_inputs(feats, np.array([rpm]), self.art.norm)
            mse = float(self.art.int8.scores(x)[0])
        t2 = time.perf_counter()
        res = self.scorer.update(mse, rpm if rpm_ok else None, q)
        self.windows += 1
        return {
            "edge_ai_available": True, "edge_ai_valid": res.state in (S.ST_NORMAL, S.ST_SUSPECT, S.ST_ANOMALY),
            "edge_model_version": self.art.version, "edge_feature_version": S.FEATURE_VERSION,
            "edge_anomaly_score": round(res.norm_score, 4), "edge_anomaly_threshold": res.threshold, "edge_anomaly_state": S.STATE_NAMES[res.state],
            "edge_state_code": res.state, "edge_severity": res.severity, "edge_speed_bin": res.speed_bin, "edge_mse": res.mse,
            "edge_inference_ms": round((t2 - t1) * 1e3, 4), "edge_feature_ms": round((t1 - t0) * 1e3, 4), "edge_window_timestamp": ts if ts is not None else time.time(),
            "edge_input_quality": S.QUALITY_NAMES[res.quality], "edge_dropped_windows": self.dropped, "edge_execution_source": source,
            "edge_rpm": rpm if rpm_ok else None, "band_db": [round(float(v), 2) for v in feats[0, 8:]] if q in (S.Q_OK, S.Q_CLIPPED) else None,
            "features": {n: round(float(v), 4) for n, v in zip(S.FEATURE_NAMES, feats[0])} if q in (S.Q_OK, S.Q_CLIPPED) else None,
        }

    def _unavailable(self, quality: int, source: str, ts: Optional[float]) -> Dict[str, Any]:
        self.scorer.reset()
        return {"edge_ai_available": True, "edge_ai_valid": False, "edge_model_version": self.art.version, "edge_feature_version": S.FEATURE_VERSION,
                "edge_anomaly_score": None, "edge_anomaly_threshold": None, "edge_anomaly_state": S.STATE_NAMES[S.ST_UNAVAILABLE],
                "edge_state_code": S.ST_UNAVAILABLE, "edge_severity": 0, "edge_inference_ms": None, "edge_feature_ms": None,
                "edge_window_timestamp": ts if ts is not None else time.time(), "edge_input_quality": S.QUALITY_NAMES[quality],
                "edge_dropped_windows": self.dropped, "edge_execution_source": source, "band_db": None, "features": None}
