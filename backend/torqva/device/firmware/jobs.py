"""Persistent job records for the Firmware Manager (builds, flashes, restores).

One small JSON file (``<firmware dir>/jobs.json``, atomic replace) holds the last jobs, so a browser refresh, a second tab or a backend restart sees the same job and
its real state. A job that was running when the backend stopped is NOT shown as running afterwards: it becomes INTERRUPTED unless its owner can re-attach
(``reattach`` is decided by the flash orchestrator for a deployment the Firmware Manager itself restored). Secrets never enter a job record.
"""
from __future__ import annotations

import json
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

TERMINAL_STATES = {"DONE", "FAILED", "CANCELLED", "INTERRUPTED", "EXPIRED", "ROLLED_BACK", "VERIFICATION_PENDING", "BUILT"}
MAX_JOBS = 100
MAX_LOG_LINES = 400                      # kept in the record (the tail); the full build output goes to logs/<job>.log
MAX_FULL_LOG_BYTES = 32 * 1024 * 1024    # the whole file is returned up to this size; a larger one is returned as its last MAX_FULL_LOG_BYTES with a marker line on top


class JobBook:
    def __init__(self, root: Path, wall: Callable[[], float] = time.time):
        self.path = Path(root) / "jobs.json"
        self.logs = Path(root) / "logs"
        self.wall = wall
        self.lock = threading.RLock()
        self.jobs: Dict[str, Dict[str, Any]] = {}
        self.load_problem = ""
        self.logs.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if not isinstance(raw, dict) or not isinstance(raw.get("jobs"), dict):
                    raise ValueError("not a job file")
                self.jobs = {k: v for k, v in raw["jobs"].items() if isinstance(v, dict) and isinstance(v.get("state"), str)}
            except (ValueError, OSError) as e:
                aside = self.path.with_name(f"jobs.json.unreadable-{int(self.wall())}")
                try:
                    os.replace(self.path, aside)
                    self.load_problem = f"the job history could not be read ({e}); it was set aside as {aside.name}"
                except OSError:
                    self.load_problem = f"the job history could not be read ({e})"

    def _save(self) -> None:
        ordered = sorted(self.jobs.values(), key=lambda j: j.get("created_at", 0))[-MAX_JOBS:]
        dropped = set(self.jobs) - {j["id"] for j in ordered}
        self.jobs = {j["id"]: j for j in ordered}
        for gone in dropped:                                           # the output of a job that left the history leaves with it
            try:
                (self.logs / f"{gone}.log").unlink()
            except OSError:
                pass
        data = json.dumps({"jobs": self.jobs}, indent=1, sort_keys=True, default=str).encode("utf-8")
        tmp = self.path.with_name(f".jobs.{secrets.token_hex(4)}.tmp")
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)

    def create(self, kind: str, user: str, **fields: Any) -> Dict[str, Any]:
        with self.lock:
            job = {"id": secrets.token_hex(6), "kind": kind, "state": "QUEUED", "stages": [], "detail": "", "progress": None, "requested_by": user,
                   "created_at": self.wall(), "updated_at": self.wall(), "finished_at": None, "duration_s": None, "error": None, "logs": [], **fields}
            self.jobs[job["id"]] = job
            self._save()
            return job

    def update(self, job: Dict[str, Any], **fields: Any) -> None:
        with self.lock:
            job.update(fields)
            job["updated_at"] = self.wall()
            if job["state"] in TERMINAL_STATES and not job.get("finished_at"):
                job["finished_at"] = job["updated_at"]
                job["duration_s"] = round(job["finished_at"] - job["created_at"], 1)
            self._save()

    def stage(self, job: Dict[str, Any], state: str, detail: str = "", progress: Optional[float] = None, **fields: Any) -> None:
        """Move a job to a stage. The stage list keeps only the first entry of each state (when it began) and the last detail, so it stays a short, honest timeline."""
        with self.lock:
            stages: List[Dict[str, Any]] = job.setdefault("stages", [])
            if not stages or stages[-1]["state"] != state:
                stages.append({"state": state, "at": self.wall(), "detail": detail})
            else:
                stages[-1]["detail"] = detail
            self.update(job, state=state, detail=detail, progress=progress, **fields)

    def log(self, job: Dict[str, Any], line: str, save: bool = False) -> None:
        with self.lock:
            job["logs"] = (job.get("logs", []) + [line])[-MAX_LOG_LINES:]
            if save:
                self._save()

    def get(self, job_id: str) -> Optional[Dict[str, Any]]:
        with self.lock:
            return self.jobs.get(job_id)

    def recent(self, limit: int = 30, kinds: Optional[set] = None) -> List[Dict[str, Any]]:
        with self.lock:
            rows = [j for j in self.jobs.values() if not kinds or j["kind"] in kinds]
            return sorted(rows, key=lambda j: j["created_at"], reverse=True)[:limit]

    def active(self, kinds: Optional[set] = None) -> List[Dict[str, Any]]:
        with self.lock:
            return [j for j in self.jobs.values() if j["state"] not in TERMINAL_STATES and (not kinds or j["kind"] in kinds)]

    def interrupt_orphans(self, keep: Callable[[Dict[str, Any]], bool] = lambda j: False) -> List[str]:
        """At start-up: every non-terminal job whose worker no longer exists becomes INTERRUPTED (``keep`` names the ones a worker will re-attach to)."""
        out: List[str] = []
        with self.lock:
            for j in list(self.jobs.values()):
                if j["state"] not in TERMINAL_STATES and not keep(j):
                    tail = self.full_log(j["id"]).splitlines()[-MAX_LOG_LINES:]
                    if tail:
                        j["logs"] = tail                              # the record on disk lags the output file: keep what the build had printed when the backend stopped
                    self.stage(j, "INTERRUPTED", "the backend restarted while this was running; its result was not recorded", error="INTERRUPTED")
                    out.append(j["id"])
        return out

    @staticmethod
    def public(job: Dict[str, Any]) -> Dict[str, Any]:
        return {k: v for k, v in job.items() if not k.startswith("_")}

    def append_full_log(self, job_id: str, text: str) -> None:
        try:
            with open(self.logs / f"{job_id}.log", "a", encoding="utf-8", errors="replace", newline="\n") as f:
                f.write(text)
        except OSError:
            pass

    def full_log(self, job_id: str) -> str:
        """The complete build output (every line, not the record's tail). Only a file above MAX_FULL_LOG_BYTES is cut, from the front, and says so on its first line."""
        p = self.logs / f"{job_id}.log"
        if not (job_id.isalnum() and p.is_file()):
            return ""
        size = p.stat().st_size
        with open(p, "rb") as f:
            if size > MAX_FULL_LOG_BYTES:
                f.seek(size - MAX_FULL_LOG_BYTES)
                return f"[... the first {size - MAX_FULL_LOG_BYTES} bytes of this log were cut: it is larger than {MAX_FULL_LOG_BYTES} bytes ...]\n" + f.read().decode("utf-8", errors="replace")
            return f.read().decode("utf-8", errors="replace")
