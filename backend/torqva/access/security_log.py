"""Security events of this process: refused sign-ins, refused hosts, refused files, refused queries.

`note()` is safe on the event loop and in front of a STOP: it takes one short lock, does no file access, and writes at most one log line per kind and source
in LOG_EVERY_S. What it did not write it counts, and the next line says how many. Memory is bounded: MAX_SOURCES counters and MAX_RECENT events.
Nothing secret belongs in here: a field whose name looks like a credential is replaced, values are cut and control characters removed (no forged log lines).
What an authenticated user did is in the audit log of the service. Both are held in memory and end with the process; the log lines go where the server's output goes.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from collections import OrderedDict, deque
from typing import Any, Callable, Dict, List

LOG_EVERY_S = 60.0
MAX_SOURCES = 256
MAX_RECENT = 200
KINDS = frozenset({"auth_failed", "forbidden", "host_refused", "origin_refused", "ws_refused", "file_refused", "query_refused", "invalid_request", "storage_refused",
                   "permission_failed", "config_error"})

_SECRET = re.compile(r"token|passw|passphrase|pwd|secret|psk|authorization|credential|private|(^|_)key$", re.I)
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")
logger = logging.getLogger("torqva.security")


def clean(value: Any, limit: int = 160) -> Any:
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return _CONTROL.sub("?", str(value)[:limit])


class SecurityLog:
    def __init__(self, clock: Callable[[], float] = time.monotonic, wall: Callable[[], float] = time.time):
        self._clock, self._wall = clock, wall
        self._lock = threading.Lock()
        self._seen: "OrderedDict[tuple, list]" = OrderedDict()        # (kind, source) -> [time of the last line, events not written since]
        self._recent: "deque[Dict[str, Any]]" = deque(maxlen=MAX_RECENT)
        self._totals: Dict[str, int] = {}

    def note(self, kind: str, source: str = "", **detail: Any) -> None:
        if kind not in KINDS:
            raise ValueError(f"unknown security event {kind!r}")
        source = clean(source, 64)
        fields = {k: "[removed]" if _SECRET.search(k) else clean(v) for k, v in list(detail.items())[:8]}
        now = self._clock()
        with self._lock:
            self._totals[kind] = self._totals.get(kind, 0) + 1
            self._recent.append({"t": self._wall(), "kind": kind, "source": source, **fields})
            entry = self._seen.pop((kind, source), None)
            write = entry is None or now - entry[0] >= LOG_EVERY_S
            held = entry[1] if entry else 0
            self._seen[(kind, source)] = [now, 0] if write else [entry[0], held + 1]
            while len(self._seen) > MAX_SOURCES:
                self._seen.popitem(last=False)
        if write:
            logger.warning("%s source=%s %s%s", kind, source or "-", " ".join(f"{k}={v}" for k, v in fields.items()), f" ({held} more since the last line)" if held else "")

    def snapshot(self, recent: int = 50) -> Dict[str, Any]:
        with self._lock:
            events: List[Dict[str, Any]] = list(self._recent)[-max(0, recent):] if recent > 0 else []
            return {"totals": dict(self._totals), "recent": events[::-1]}


LOG = SecurityLog()
note = LOG.note
