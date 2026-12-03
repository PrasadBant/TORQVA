"""Device capture: reassembly and integrity validation of the firmware's caps / capc / capw lines, feeding the host CaptureStore.

A window is accepted only when all 64 chunks arrived in order for that window and the CRC-32 (zlib) of the 3072 payload bytes matches the device's value. Anything else
is counted (incomplete / crc_failed / out_of_order / foreign) and dropped: a damaged or missing line can never become data. Host and device bounds both apply:
the device refuses more than 120 windows, fewer than one in two, or more than 300 s; the host store refuses anything longer than its own ceiling.

Nothing here sends a motor command. Starting and stopping go through the bridge's authenticated system-frame path (request_capture_start / _stop), which needs
no motor state and which the device only honours inside its authenticated session.
"""
from __future__ import annotations

import threading
import time
import zlib
from typing import Any, Dict, List, Optional

import numpy as np

from .capture import CaptureError, CaptureStore

_TERMINAL = ("done", "cancelled", "aborted")
_ENDED = _TERMINAL + ("abandoned", "refused", "idle")


class CaptureAssembler:
    GRACE_S = 15.0

    def __init__(self, store: CaptureStore, clock=time.time):
        self.store, self.clock = store, clock
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        self.cid: Optional[str] = None
        self.state = "idle"
        self.requested: Dict[str, Any] = {}
        self.device_meta: Dict[str, Any] = {}
        self.counters = {"windows_ok": 0, "crc_failed": 0, "incomplete": 0, "foreign_frames": 0, "out_of_order_chunks": 0, "device_skipped_busy": 0, "chunks": 0}
        self.windows_info: List[Dict[str, Any]] = []
        self._win: Optional[int] = None
        self._chunks: List[bytes] = []
        self._broken = False
        self.finished: Optional[Dict[str, Any]] = None
        self.deadline = 0.0
        self.why = ""

    # -- host intent ------------------------------------------------------------------------------------------------------------------------
    def arm(self, capture_id: str, windows: int, every: int, operator: str, meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        with self._lock:
            if self.state in ("armed", "running"):
                raise CaptureError("a capture is already in progress")
            seconds = min(300.0, windows * every * 1.2 + 20.0)             # generous for the firmware cadence; the device enforces its own 300 s ceiling
            self.reset()
            self.store.enable(operator, capture_id, seconds + self.GRACE_S, {**(meta or {}), "requested_windows": windows, "requested_every": every})
            self.cid, self.state = capture_id, "armed"
            self.requested = {"windows": windows, "every": every, "operator": operator}
            self.deadline = self.clock() + seconds + self.GRACE_S
            return {"capture_id": capture_id, "state": self.state}

    def disarm(self, why: str) -> None:
        """The device refused the request (or the link failed before it started): nothing was captured."""
        with self._lock:
            self.store.disable_and_save()
            self.state, self.why = "refused", why

    def abandon(self, why: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            return self._finish("abandoned", why)

    # -- device frames ----------------------------------------------------------------------------------------------------------------------
    def on_frame(self, f: Dict[str, Any]) -> None:
        with self._lock:
            if self.cid is None or f.get("cid") != self.cid or self.state in _ENDED:
                self.counters["foreign_frames"] += 1
                return
            t = f["t"]
            if t == "caps":
                self._on_status(f)
            elif t == "capc":
                self._on_chunk(f)
            elif t == "capw":
                self._on_window_end(f)

    def _on_status(self, f: Dict[str, Any]) -> None:
        if f["st"] == "started":
            self.state = "running"
            self.device_meta = {"sample_rate_hz": f["fs"], "bits": f["bits"], "window_samples": f["win"], "device_windows": f["n"], "device_every": f["ev"]}
            return
        self.counters["device_skipped_busy"] = max(self.counters["device_skipped_busy"], f["skip"])
        self._finish(f["st"], f["why"])

    def _on_chunk(self, f: Dict[str, Any]) -> None:
        self.counters["chunks"] += 1
        if f["c"] == 0:
            if self._win is not None and self._chunks:                    # a new window began before the previous one ended: its end line was lost
                self.counters["incomplete"] += 1
            self._win, self._chunks, self._broken = f["w"], [], False
        if self._win is None or f["w"] != self._win or f["c"] != len(self._chunks):
            self.counters["out_of_order_chunks"] += 1
            self._broken = True
            return
        self._chunks.append(bytes.fromhex(f["d"]))

    def _on_window_end(self, f: Dict[str, Any]) -> None:
        self.counters["device_skipped_busy"] = max(self.counters["device_skipped_busy"], f["sk"])
        chunks, broken, win = self._chunks, self._broken, self._win
        self._win, self._chunks, self._broken = None, [], False
        if broken or win != f["w"] or len(chunks) != f["nc"]:
            self.counters["incomplete"] += 1
            return
        payload = b"".join(chunks)
        if len(payload) != 3072 or format(zlib.crc32(payload) & 0xFFFFFFFF, "08x") != f["crc"]:
            self.counters["crc_failed"] += 1
            return
        v = np.frombuffer(payload, dtype=np.uint8).reshape(-1, 3).astype(np.int64)
        s24 = v[:, 0] | (v[:, 1] << 8) | (v[:, 2] << 16)
        s24 = np.where(s24 & 0x800000, s24 - (1 << 24), s24)
        words = (s24 << 8).astype(np.int32)                                  # exactly the words the INMP441 delivered
        if self.store.add_window(words, f["rpm"] if f["rv"] else None, f["ws"]):
            self.counters["windows_ok"] += 1
            self.windows_info.append({"w": f["w"], "device_ts_ms": f["ws"], "rpm": f["rpm"] if f["rv"] else None})
        else:
            self.counters["incomplete"] += 1

    def _finish(self, state: str, why: str) -> Optional[Dict[str, Any]]:
        if self.state in _ENDED:
            return self.finished
        self.state, self.why = state, why
        integrity = {**self.counters, "complete": self.counters["crc_failed"] == 0 and self.counters["incomplete"] == 0 and state == "done"}
        self.store.update_context({"device": self.device_meta, "integrity": integrity, "end_state": state, "end_reason": why,
                                   "windows_info": self.windows_info, "protocol": "caps/capc/capw v1"})
        self.finished = self.store.disable_and_save(f"capture ended: {state} ({why})")
        return self.finished

    def status(self) -> Dict[str, Any]:
        with self._lock:
            if self.state in ("armed", "running") and self.clock() > self.deadline:      # the device never reported an end: stop waiting, keep what was verified
                self._finish("abandoned", "NO_END_FROM_DEVICE")
            return {"capture_id": self.cid, "state": self.state, "why": self.why, "requested": self.requested, "device": self.device_meta,
                    "counters": dict(self.counters), "session_id": (self.finished or {}).get("session_id"), "store": self.store.status()}
