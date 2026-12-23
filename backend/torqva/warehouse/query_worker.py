"""Runs users' SQL in a process of its own, so that no query can exhaust the memory of the process that forwards STOP.

DuckDB's memory limit does not cover one very long string or list, so a single line of SQL can ask for gigabytes. The child therefore limits itself before it reads
anything (a Job Object on Windows, RLIMIT_DATA elsewhere): an allocation beyond LIMIT_MB fails in the child, and the worst result is a dead child and a refused query.
It gets no TORQVA_ setting and nothing that looks like a credential in its environment, runs below normal priority, and is killed when it misses the time limit.

Parent to child: a length and a pickle (written by this backend only). Child to parent: a length and JSON, never a pickle, because the child has run foreign SQL.
A child serves one query at a time and is kept for IDLE_S, because starting one costs about half a second.
"""
from __future__ import annotations

import json
import os
import pickle
import re
import struct
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

LIMIT_MB = 1024
IDLE_S = 120.0
GRACE_S = 5.0                       # after the query's own time limit, which the child applies itself
MAX_ANSWER = 128 << 20
BACKEND = Path(__file__).resolve().parents[2]
_PRIVATE = re.compile(r"token|passw|passphrase|secret|credential|api_?key|_key$", re.I)
_KEEP = {"TORQVA_WRITE_GUARD_LOG"}


class WorkerDied(RuntimeError):
    """The child ended without an answer: it ran out of memory or was killed at the deadline (`late`)."""

    def __init__(self, late: bool):
        super().__init__("the query process ended")
        self.late = late


def _environment() -> Dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k in _KEEP or not (k.upper().startswith("TORQVA_") or _PRIVATE.search(k))}
    env["PYTHONPATH"] = str(BACKEND)
    env["PYTHONUTF8"] = "1"
    return env


class _Child:
    def __init__(self) -> None:
        flags = (subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS) if os.name == "nt" else 0
        self.p = subprocess.Popen([sys.executable, "-m", "torqva.warehouse.query_worker"], cwd=str(BACKEND), env=_environment(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, creationflags=flags)
        self.idle: Optional[threading.Timer] = None

    def ask(self, request: Dict[str, Any], deadline_s: float) -> Dict[str, Any]:
        late = threading.Event()
        timer = threading.Timer(deadline_s, lambda: (late.set(), self.end()))
        timer.daemon = True
        timer.start()
        try:
            data = pickle.dumps(request)
            self.p.stdin.write(struct.pack(">Q", len(data)) + data)
            self.p.stdin.flush()
            head = self.p.stdout.read(8)
            size = struct.unpack(">Q", head)[0] if len(head) == 8 else 0
            body = self.p.stdout.read(size) if 0 < size <= MAX_ANSWER else b""
            if not body or len(body) != size:
                raise WorkerDied(late.is_set())
            return json.loads(body)
        except (OSError, ValueError) as e:
            raise WorkerDied(late.is_set()) from e
        finally:
            timer.cancel()

    def end(self) -> None:
        try:
            self.p.kill()
        except OSError:
            pass

    def close(self) -> None:
        if self.idle:
            self.idle.cancel()
        self.end()
        self.p.wait(10)
        for pipe in (self.p.stdin, self.p.stdout):
            try:
                pipe.close()
            except OSError:
                pass


class Workers:
    """The idle children. The caller limits how many queries run at the same time."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._idle: List[_Child] = []

    def ask(self, request: Dict[str, Any], timeout_s: float) -> Dict[str, Any]:
        with self._lock:
            child = self._idle.pop() if self._idle else None
        if child is not None:
            child.idle.cancel()
            if child.p.poll() is not None:
                child.close()
                child = None
        child = child or _Child()
        try:
            answer = child.ask(request, timeout_s + GRACE_S)
        except BaseException:
            child.close()                                           # never reused after a failure
            raise
        child.idle = threading.Timer(IDLE_S, self._retire, [child])
        child.idle.daemon = True
        with self._lock:
            self._idle.append(child)
        child.idle.start()
        return answer

    def _retire(self, child: _Child) -> None:
        with self._lock:
            if child not in self._idle:
                return
            self._idle.remove(child)
        child.close()

    def close(self) -> None:
        with self._lock:
            idle, self._idle = self._idle, []
        for c in idle:
            c.close()


# ------------------------------------------------------------------------------------------------ the child
def limit_memory(mb: int) -> None:
    """Limit this process. Raises when the limit cannot be set: without it the child must not run a query."""
    if os.name != "nt":
        import resource
        resource.setrlimit(resource.RLIMIT_DATA, (mb << 20, mb << 20))
        os.nice(5)
        return
    import ctypes
    from ctypes import wintypes as W

    class Basic(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64), ("LimitFlags", W.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", W.DWORD), ("Affinity", ctypes.c_size_t), ("PriorityClass", W.DWORD), ("SchedulingClass", W.DWORD)]

    class Extended(ctypes.Structure):
        _fields_ = [("Basic", Basic), ("Io", ctypes.c_uint64 * 6), ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.SetErrorMode(0x1 | 0x2)                                       # a failed allocation ends this process at once, without a crash dialog
    k.CreateJobObjectW.restype, k.CreateJobObjectW.argtypes = W.HANDLE, [ctypes.c_void_p, W.LPCWSTR]
    k.SetInformationJobObject.argtypes = [W.HANDLE, ctypes.c_int, ctypes.c_void_p, W.DWORD]
    k.GetCurrentProcess.restype = W.HANDLE
    k.AssignProcessToJobObject.argtypes = [W.HANDLE, W.HANDLE]
    job = k.CreateJobObjectW(None, None)                            # the handle stays open until this process ends
    info = Extended()
    info.Basic.LimitFlags = 0x100 | 0x8                             # PROCESS_MEMORY, ACTIVE_PROCESS: this process may not start another one
    info.Basic.ActiveProcessLimit = 1
    info.ProcessMemoryLimit = mb << 20
    if not (job and k.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)) and k.AssignProcessToJobObject(job, k.GetCurrentProcess())):
        raise ctypes.WinError(ctypes.get_last_error())


def main() -> None:
    source, sink = sys.stdin.buffer, os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)                                                   # nothing a library prints may be read as an answer
    limit_memory(LIMIT_MB)
    from torqva.warehouse import analytics as A
    while True:
        head = source.read(8)
        if len(head) < 8:
            return                                                  # the backend is gone
        request = pickle.loads(source.read(struct.unpack(">Q", head)[0]))
        try:
            answer: Dict[str, Any] = {"result": A.execute(**request)}
        except A.QueryRefused as e:
            answer = {"refused": str(e), "reason": e.reason}
        data = json.dumps(answer).encode()
        sink.write(struct.pack(">Q", len(data)) + data)
        sink.flush()


if __name__ == "__main__":
    main()
