"""Failure accounting for background loops (diagnostic monitoring, hardware watch): shown by GET /api/torqva/health/software."""
from __future__ import annotations

import logging
import time
from typing import Any, Dict

log = logging.getLogger("torqva.health")


class LoopHealth:
    """For a background loop that must survive any exception: counts failures instead of hiding them, logs the first and then at most one a minute."""

    def __init__(self, name: str):
        self.name, self.runs, self.failures, self.consecutive = name, 0, 0, 0
        self.last_ok: Any = None
        self.last_error: Any = None
        self._logged = 0.0

    def ok(self) -> None:
        self.runs, self.consecutive, self.last_ok = self.runs + 1, 0, time.time()

    def failed(self, where: str, e: BaseException) -> None:
        self.runs, self.failures, self.consecutive = self.runs + 1, self.failures + 1, self.consecutive + 1
        self.last_error = {"at": time.time(), "where": where, "error": f"{type(e).__name__}: {e}"[:200]}
        if time.time() - self._logged > 60:
            self._logged = time.time()
            log.error("%s failed (%s), %d failure(s) so far; it keeps running", self.name, where, self.failures, exc_info=e)

    def view(self) -> Dict[str, Any]:
        return {"runs": self.runs, "failures": self.failures, "consecutive_failures": self.consecutive, "last_ok": self.last_ok, "last_error": self.last_error}
