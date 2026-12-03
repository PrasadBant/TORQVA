"""Bounded, explicitly enabled raw acoustic capture store for physical dataset collection.

Status: the host store and the authenticated, bounded device capture protocol are implemented and tested. Availability still depends on an Edge-enabled
firmware profile being deployed; captured sessions remain unverified until an operator explicitly qualifies them.

Privacy and storage rules enforced here:
* capture is OFF by default and only starts through `enable()`, which needs an operator name, an experiment id and a bounded duration;
* every capture has a hard ceiling on seconds and bytes and expires on its own; there is no continuous recording;
* only 1024-sample windows are accepted, with the speed context, and the store never keeps anything it was not asked to keep;
* a finished capture is written as raw int32 words plus a manifest with checksums, provenance and `qualification: "unverified"`; promotion to
  `verified_healthy` or `confirmed_fault` is a separate, explicit act (lifecycle.qualify_session) that needs operator evidence.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np

from . import schema as S
from .dataset import ROOT

DEFAULT_DIR = ROOT / "backend" / "data" / "edge_ai" / "capture"
MAX_CAPTURE_SECONDS = 330.0          # wall-clock ceiling per capture: the device's own hard ceiling is 300 s, plus slack for the final status line
MAX_WINDOWS = 1200                   # about 10 minutes of back-to-back windows at the firmware cadence
MAX_BYTES = MAX_WINDOWS * S.WINDOW * 4
_ID = re.compile(r"[A-Za-z0-9._-]{1,48}")


class CaptureError(ValueError):
    pass


class CaptureStore:
    def __init__(self, root: Optional[Path] = None, clock=time.time):
        self.root = Path(root) if root else DEFAULT_DIR
        self.clock = clock
        self._lock = threading.Lock()
        self._active: Optional[Dict[str, Any]] = None

    # -- control ---------------------------------------------------------------------------------------------------------------------
    def enable(self, operator: str, experiment_id: str, seconds: float, meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        if not operator or not _ID.fullmatch(experiment_id or ""):
            raise CaptureError("an operator and a simple experiment id (letters, digits, . _ -) are required")
        seconds = float(seconds)
        if not (1.0 <= seconds <= MAX_CAPTURE_SECONDS):
            raise CaptureError(f"duration must be between 1 and {MAX_CAPTURE_SECONDS:.0f} s")
        with self._lock:
            if self._active:
                raise CaptureError("a capture is already enabled")
            now = self.clock()
            self._active = {"operator": operator, "experiment_id": experiment_id, "started": now, "expires": now + seconds, "windows": [], "rpm": [], "ts": [],
                            "meta": dict(meta or {})}
            return {"enabled": True, "expires_in_s": seconds, "max_windows": MAX_WINDOWS}

    def status(self) -> Dict[str, Any]:
        with self._lock:
            a = self._active
            if not a:
                return {"enabled": False}
            if self.clock() >= a["expires"]:
                return {"enabled": False, "expired": True, "windows": len(a["windows"])}
            return {"enabled": True, "windows": len(a["windows"]), "expires_in_s": round(a["expires"] - self.clock(), 1), "experiment_id": a["experiment_id"]}

    def update_context(self, extra: Dict[str, Any]) -> None:
        """Add facts learned during the capture (device sampling metadata, integrity counters) to what the manifest will record."""
        with self._lock:
            if self._active:
                self._active["meta"].update(extra)

    def add_window(self, words: np.ndarray, rpm: Optional[float], device_ts_ms: Optional[int] = None) -> bool:
        """Offer one window. Returns False (and stores nothing) when capture is off, expired, full or the window is malformed."""
        words = np.asarray(words, dtype=np.int32)
        with self._lock:
            a = self._active
            if not a or self.clock() >= a["expires"] or len(a["windows"]) >= MAX_WINDOWS or words.shape != (S.WINDOW,):
                return False
            a["windows"].append(words.copy())
            a["rpm"].append(float(rpm) if rpm is not None and np.isfinite(rpm) else float("nan"))
            a["ts"].append(int(device_ts_ms) if device_ts_ms is not None else -1)
            return True

    def disable_and_save(self, observations: str = "") -> Optional[Dict[str, Any]]:
        with self._lock:
            a, self._active = self._active, None
        if not a or not a["windows"]:
            return None
        words = np.stack(a["windows"])
        sid = f"{time.strftime('%Y%m%d_%H%M%S', time.gmtime(a['started']))}_{a['experiment_id']}"
        d = self.root / sid
        d.mkdir(parents=True, exist_ok=False)
        raw = words.astype("<i4").tobytes()
        (d / "windows.i32").write_bytes(raw)
        np.save(d / "rpm.npy", np.array(a["rpm"]))
        np.save(d / "device_ts_ms.npy", np.array(a["ts"], dtype=np.int64))
        manifest = {"session_id": sid, "origin": "physical_capture", "feature_version": S.FEATURE_VERSION, "sample_rate_hz": S.SAMPLE_RATE_HZ, "window": S.WINDOW,
                    "windows": int(len(words)), "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(), "operator": a["operator"],
                    "experiment_id": a["experiment_id"], "captured_at": a["started"], "qualification": "unverified", "operator_observations": observations,
                    "context": a["meta"], "notes": "raw words as delivered by the INMP441 (24-bit MSB aligned); relative dBFS only, uncalibrated"}
        (d / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
        return manifest

    def list_sessions(self) -> List[Dict[str, Any]]:
        if not self.root.exists():
            return []
        out = []
        for p in sorted(self.root.iterdir()):
            m = p / "manifest.json"
            if m.exists():
                out.append(json.loads(m.read_text(encoding="utf-8")))
        return out
