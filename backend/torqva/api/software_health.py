"""Health of the SOFTWARE (this backend process), never of the motor: requests, errors, background work, queues, stores, resources.

``RequestStats`` is a small ASGI layer that counts requests and keeps the last durations in a bounded ring; ``software_health`` reads what the services
already know about themselves. Nothing here decides anything about the motor and nothing refuses a command: a DEGRADED backend still answers every route.
"""
from __future__ import annotations

import collections
import os
import threading
import time
from typing import Any, Deque, Dict, List, Tuple

_STARTED = time.time()
_RING = 2000


class RequestStats:
    """ASGI middleware: totals per status class, the last durations (streams excluded) and the most recent server errors. WebSockets are counted by the event hub."""

    def __init__(self, app: Any, stats: "Stats"):
        self.app, self.stats = app, stats

    async def __call__(self, scope: Dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        t0, code = time.perf_counter(), [0]

        async def sent(msg: Dict[str, Any]) -> None:
            if msg["type"] == "http.response.start":
                code[0] = msg["status"]
            await send(msg)
        try:
            await self.app(scope, receive, sent)
        except Exception as e:                               # noqa: BLE001 - recorded, then handled by the server exactly as before
            self.stats.error(scope, f"{type(e).__name__}: {e}")
            code[0] = code[0] or 500
            raise
        finally:
            self.stats.done(scope, code[0], (time.perf_counter() - t0) * 1000)


class Stats:
    def __init__(self) -> None:
        self._mu = threading.Lock()
        self.by_class: Dict[str, int] = {}
        self._ms: Deque[float] = collections.deque(maxlen=_RING)
        self._errors: Deque[Dict[str, Any]] = collections.deque(maxlen=10)

    def done(self, scope: Dict[str, Any], code: int, ms: float) -> None:
        with self._mu:
            k = f"{code // 100}xx" if code else "disconnected"
            self.by_class[k] = self.by_class.get(k, 0) + 1
            if not scope.get("path", "").endswith("/copilot/chat"):          # a streamed answer lasts as long as the model writes
                self._ms.append(ms)
            if code >= 500 and not (self._errors and self._errors[-1].get("scope") == id(scope)):
                self._errors.append({"at": time.time(), "route": self._route(scope), "status": code, "scope": id(scope)})

    def error(self, scope: Dict[str, Any], what: str) -> None:
        with self._mu:
            self._errors.append({"at": time.time(), "route": self._route(scope), "status": 500, "error": what[:200], "scope": id(scope)})

    @staticmethod
    def _route(scope: Dict[str, Any]) -> str:
        return f"{scope.get('method')} {scope.get('path')}"[:160]            # no query string: it can carry a one-time token

    def view(self) -> Dict[str, Any]:
        with self._mu:
            ms, by, errs = sorted(self._ms), dict(self.by_class), [{k: v for k, v in e.items() if k != "scope"} for e in self._errors]

        def q(p: float) -> Any:
            return round(ms[min(len(ms) - 1, int(p * len(ms)))], 1) if ms else None
        return {"total": sum(by.values()), "by_status": by, "latency_ms": {"last_n": len(ms), "p50": q(.5), "p95": q(.95), "p99": q(.99)}, "recent_server_errors": errs}


STATS = Stats()


def _resources() -> Dict[str, Any]:
    out: Dict[str, Any] = {"threads": threading.active_count(), "pid": os.getpid()}
    try:
        import psutil
        p = psutil.Process()
        with p.oneshot():
            out.update(rss_mb=round(p.memory_info().rss / 2**20, 1), cpu_s=round(sum(p.cpu_times()[:2]), 1), handles=p.num_handles() if os.name == "nt" else p.num_fds())
        out["host_available_mb"] = round(psutil.virtual_memory().available / 2**20)
    except Exception:                                        # noqa: BLE001 - psutil is optional (requirements-edge-ai.txt)
        out["note"] = "memory figures need the optional psutil package"
    return out


def software_health(service: Any) -> Dict[str, Any]:
    from torqva.api.diagnostics_routes import COPILOT_POOL
    from torqva.intelligence.snapshots import store_health
    from torqva.telemetry.recording import recorder
    reasons: List[str] = []
    stores = [{k: v for k, v in r.items() if k != "path"} for r in store_health()]
    reasons += [f"store {r['file']}: {r['detail']}" for r in stores]
    rec = recorder.get_status()
    if rec.get("last_error"):
        reasons.append(f"recording: {rec['last_error']}")
    loops: List[Tuple[str, Any, Any]] = [("diagnostics", service.diagnostics.loop_health, service.diagnostics), ("hardware_watch", service.hardware_watch.loop_health, service.hardware_watch)]
    background = {}
    for name, h, owner in loops:
        t = getattr(owner, "_thread", None)
        background[name] = {"running": bool(t is not None and t.is_alive()), **h.view()}
        if t is not None and not t.is_alive() and not owner._stop.is_set():
            reasons.append(f"the {name} loop has stopped")
        elif h.consecutive >= 3:
            reasons.append(f"the {name} loop keeps failing: {h.last_error['error']}")
    clock = service.clock.status()
    if clock.get("error"):
        reasons.append(f"simulation clock: {clock['error']}")
    models = service.model_status()
    if models.get("state") == "failed":
        reasons.append("simulation models could not be initialised")
    jobs = service.jobs.list()
    req = STATS.view()
    recent = [e for e in req["recent_server_errors"] if time.time() - e["at"] < 300]
    if recent:
        reasons.append(f"{len(recent)} server error(s) in the last 5 minutes, latest {recent[-1]['route']}")
    return {
        "scope": "software of this backend process; not the condition of the motor and not a permission to operate it",
        "state": "DEGRADED" if reasons else "OK", "reasons": reasons, "started_at": _STARTED, "uptime_s": round(time.time() - _STARTED, 1),
        "requests": req, "websocket": {"clients": service.bridge.hub.client_count, "events_dropped_for_slow_clients": service.bridge.hub.dropped_total},
        "background": background,
        "jobs": {s: sum(1 for j in jobs if j["status"] == s) for s in ("QUEUED", "RUNNING", "DONE", "CANCELLED", "FAILED")},
        "queues": {"recording_rows": recorder.queue_size(), "copilot_waiting": COPILOT_POOL._work_queue.qsize()},
        "simulation": {"clock": {k: clock.get(k) for k in ("state", "rate_label", "achieved_rate", "lagging", "error")}, "models": models.get("state")},
        "recording": {k: rec.get(k) for k in ("active", "rows_dropped", "write_errors", "last_error")}, "stores_with_problems": stores, "resources": _resources(),
    }
