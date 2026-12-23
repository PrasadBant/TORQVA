"""Background jobs (sweeps, dataset generation, evaluation, and the runs of the data platform). Bounded, cancellable, no dependencies.

`submit(kind, fn, spec)` queues `fn(cancel=<threading.Event>, progress=<callable(frac, message)>)` (spec is kept for display) on one of a small, fixed number of worker
threads. Cancellation is cooperative: `cancel(job_id)` sets the event, the job checks it between experiments and raises `Cancelled` (or returns).
A QUEUED job that is cancelled never starts. History is bounded (finished jobs beyond `history` are dropped oldest first) and so is the queue.
Nothing here touches the disk, a port or the device bridge.
"""
from __future__ import annotations

import collections
import copy
import threading
import time
import uuid
from typing import Any, Callable, Deque, Dict, List, Optional

from torqva.shared.interpreter import short_turns

QUEUED, RUNNING, DONE, CANCELLED, FAILED = "QUEUED", "RUNNING", "DONE", "CANCELLED", "FAILED"
FINISHED = (DONE, CANCELLED, FAILED)
SIM_KINDS = ("sweep", "dataset", "evaluation")          # these produce simulated results
WAREHOUSE_KINDS = ("warehouse", "warehouse_dataset")    # these process what was recorded; their provenance is in their result
KINDS = SIM_KINDS + WAREHOUSE_KINDS


class Cancelled(Exception):
    """Raised by a job function when it observed its cancel event."""


class JobQueueFull(ValueError):
    """The bounded queue is full. A refusal of the request (the API answers 422 with this text), not a server error."""


class _Job:
    __slots__ = ("id", "kind", "fn", "spec", "status", "progress", "message", "error", "result", "cancel", "created", "started", "finished")

    def __init__(self, kind: str, fn: Callable[..., Any], spec: Any):
        self.id = uuid.uuid4().hex[:12]
        self.kind, self.fn, self.spec = kind, fn, spec
        self.status, self.progress, self.message, self.error, self.result = QUEUED, 0.0, "queued", None, None
        self.cancel = threading.Event()
        self.created, self.started, self.finished = time.time(), None, None


class JobManager:
    def __init__(self, workers: int = 1, history: int = 50, max_queued: int = 20, kinds: Optional[tuple] = KINDS):
        self._mu = threading.Condition()
        self._jobs: "collections.OrderedDict[str, _Job]" = collections.OrderedDict()
        self._queue: Deque[str] = collections.deque()
        self._history, self._max_queued, self._kinds = max(1, int(history)), max(1, int(max_queued)), kinds
        self._n_workers = max(1, min(int(workers), 2))
        self._threads: List[threading.Thread] = []
        self._closed = False

    # ---------------------------------------------------------------- API
    def submit(self, kind: str, fn: Callable[..., Any], spec: Any = None) -> str:
        if self._kinds is not None and kind not in self._kinds:
            raise ValueError(f"unknown job kind {kind!r} (known: {', '.join(self._kinds)})")
        with self._mu:
            if self._closed:
                raise RuntimeError("job manager is shut down")
            if len(self._queue) >= self._max_queued:
                raise JobQueueFull(f"{len(self._queue)} jobs already queued (limit {self._max_queued}); wait for one to finish or cancel one")
            job = _Job(kind, fn, spec)
            self._jobs[job.id] = job
            self._queue.append(job.id)
            self._trim()
            while len(self._threads) < self._n_workers:
                t = threading.Thread(target=self._worker, name=f"sim-job-{len(self._threads)}", daemon=True)
                self._threads.append(t)
                t.start()
            self._mu.notify_all()
            return job.id

    def cancel(self, job_id: str) -> bool:
        """Request cancellation. A queued job is cancelled at once. Returns False for an unknown or already finished job."""
        with self._mu:
            job = self._jobs.get(job_id)
            if job is None or job.status in FINISHED:
                return False
            job.cancel.set()
            if job.status == QUEUED:
                job.status, job.message, job.finished = CANCELLED, "cancelled before start", time.time()
                try:
                    self._queue.remove(job_id)
                except ValueError:
                    pass
                self._mu.notify_all()
            return True

    def get(self, job_id: str, *, include_result: bool = True) -> Optional[Dict[str, Any]]:
        with self._mu:
            job = self._jobs.get(job_id)
            return self._public(job, include_result) if job else None

    def list(self) -> List[Dict[str, Any]]:
        with self._mu:
            return [self._public(j, False) for j in reversed(self._jobs.values())]

    def wait(self, job_id: str, timeout: Optional[float] = None) -> Optional[Dict[str, Any]]:
        end = None if timeout is None else time.monotonic() + timeout
        with self._mu:
            while True:
                job = self._jobs.get(job_id)
                if job is None or job.status in FINISHED:
                    return self._public(job, True) if job else None
                left = None if end is None else end - time.monotonic()
                if left is not None and left <= 0:
                    return self._public(job, True)
                self._mu.wait(left)

    def shutdown(self, cancel_running: bool = True) -> None:
        with self._mu:
            self._closed = True
            if cancel_running:
                for j in self._jobs.values():
                    if j.status in (QUEUED, RUNNING):
                        j.cancel.set()
                        if j.status == QUEUED:
                            j.status, j.message, j.finished = CANCELLED, "shutdown", time.time()
                self._queue.clear()
            self._mu.notify_all()

    # ---------------------------------------------------------------- internals
    def _public(self, j: _Job, include_result: bool) -> Dict[str, Any]:
        out = {"id": j.id, "kind": j.kind, "status": j.status, "progress": round(j.progress, 4), "message": j.message, "error": j.error,
               "created": j.created, "started": j.started, "finished": j.finished, "provenance": "SIMULATED" if j.kind in SIM_KINDS else "PIPELINE",
               "spec": copy.deepcopy(j.spec)}
        if include_result and j.status == DONE:
            out["result"] = j.result
        return out

    def _trim(self) -> None:
        done = [k for k, j in self._jobs.items() if j.status in FINISHED]
        for k in done[: max(0, len(done) - self._history)]:
            del self._jobs[k]

    def _worker(self) -> None:
        while True:
            with self._mu:
                while not self._queue and not self._closed:
                    self._mu.wait()
                if self._closed and not self._queue:
                    return
                job = self._jobs.get(self._queue.popleft())
                if job is None or job.status != QUEUED:
                    continue
                job.status, job.started, job.message = RUNNING, time.time(), "running"

            def progress(frac: float, message: str = "", _j=job) -> None:
                with self._mu:
                    _j.progress = min(1.0, max(0.0, float(frac)))
                    if message:
                        _j.message = str(message)

            try:
                with short_turns():
                    res = job.fn(cancel=job.cancel, progress=progress)
                with self._mu:
                    if job.cancel.is_set() and isinstance(res, dict) and res.get("cancelled"):
                        job.status, job.message = CANCELLED, "cancelled"
                    else:
                        job.status, job.result, job.progress, job.message = DONE, res, 1.0, "done"
                    job.finished = time.time()            # with the terminal status, under the same lock: no reader sees a finished job without its finish time
            except Cancelled:
                with self._mu:
                    job.status, job.message, job.finished = CANCELLED, "cancelled", time.time()
            except Exception as exc:                                   # a failing job never kills its worker
                with self._mu:
                    job.status, job.error, job.message, job.finished = FAILED, f"{type(exc).__name__}: {exc}", "failed", time.time()
            finally:
                with self._mu:
                    if job.finished is None:
                        job.finished = time.time()
                    job.fn = None
                    self._trim()
                    self._mu.notify_all()
