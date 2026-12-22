"""Shared pieces of the reliability runner: an isolated backend process, a resource monitor, a latency book and the WebSocket client.

Everything here talks to a backend started by isolated_backend.py on 127.0.0.1 with throw-away storage. Results are plain dictionaries that go to JSON.
"""
from __future__ import annotations

import ctypes
import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
import psutil

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from isolated_backend import TOKEN  # noqa: E402

API = "/api/torqva"


def pct(xs: List[float], q: float) -> Optional[float]:
    xs = sorted(xs)
    return None if not xs else round(xs[min(len(xs) - 1, int(q * len(xs)))], 2)


def slope_per_hour(points: List[tuple]) -> Optional[float]:
    """Least-squares slope of (seconds, value), per hour."""
    n = len(points)
    if n < 5:
        return None
    mx, my = sum(p[0] for p in points) / n, sum(p[1] for p in points) / n
    d = sum((p[0] - mx) ** 2 for p in points)
    return None if d == 0 else round(3600 * sum((p[0] - mx) * (p[1] - my) for p in points) / d, 3)


def keep_awake(on: bool) -> None:
    """Windows would otherwise sleep during an unattended run and the measured time would be wrong. Released at the end of the run."""
    if os.name == "nt":
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | (0x00000003 if on else 0))


class Backend:
    def __init__(self, port: int, state: Path, repo: Optional[Path] = None, env: Optional[Dict[str, str]] = None, copilot: str = "0"):
        self.port, self.state, self.repo, self.env, self.copilot = port, Path(state), repo, env or {}, copilot
        self.base = f"http://127.0.0.1:{port}"
        self.proc: Optional[subprocess.Popen] = None

    def start(self, timeout: float = 90.0) -> float:
        self.state.mkdir(parents=True, exist_ok=True)
        cmd = [sys.executable, str(HERE / "isolated_backend.py"), "--port", str(self.port), "--state", str(self.state), "--copilot", self.copilot]
        if self.repo:
            cmd += ["--repo", str(self.repo)]
        self._log = open(self.state / "backend.log", "ab")
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
        t0 = time.perf_counter()
        self.proc = subprocess.Popen(cmd, stdout=self._log, stderr=self._log, env={**os.environ, **self.env}, creationflags=flags)
        while time.perf_counter() - t0 < timeout:
            if self.proc.poll() is not None:
                raise RuntimeError(f"backend exited with {self.proc.returncode} during start-up: {self.log_tail()}")
            try:
                if httpx.get(self.base + "/api/health", timeout=1.0).status_code == 200:
                    return round(time.perf_counter() - t0, 2)
            except httpx.HTTPError:
                time.sleep(0.1)
        raise RuntimeError("backend did not become healthy")

    def log_tail(self, n: int = 1500) -> str:
        return (self.state / "backend.log").read_text(encoding="utf-8", errors="replace")[-n:]

    def stop(self, timeout: float = 30.0) -> Dict[str, Any]:
        """Graceful stop (Ctrl+Break, as the launcher does). Reports how long it took and whether it had to be killed."""
        if self.proc is None or self.proc.poll() is not None:
            return {"already_stopped": True, "returncode": None if self.proc is None else self.proc.returncode}
        kids = psutil.Process(self.proc.pid).children(recursive=True)
        t0 = time.perf_counter()
        self.proc.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGTERM)
        killed = False
        try:
            self.proc.wait(timeout)
        except subprocess.TimeoutExpired:
            killed = True
            self.kill()
        left = [k.pid for k in kids if k.is_running()]
        return {"seconds": round(time.perf_counter() - t0, 2), "killed": killed, "returncode": self.proc.returncode, "orphan_children": left}

    def kill(self) -> None:
        self.proc.kill()
        self.proc.wait(10)

    def violations(self) -> List[str]:
        p = self.state / "violations.log"
        return p.read_text(encoding="utf-8").splitlines() if p.exists() else []

    def client(self, timeout: float = 30.0) -> httpx.Client:
        return httpx.Client(base_url=self.base + API, headers={"Authorization": f"Bearer {TOKEN}"}, timeout=timeout)


class Book:
    """Latency and outcome of every request, per route label. Thread-safe."""

    def __init__(self) -> None:
        self._mu = threading.Lock()
        self.ms: Dict[str, List[float]] = defaultdict(list)
        self.status: Dict[str, Dict[str, int]] = defaultdict(lambda: defaultdict(int))
        self.errors: List[Dict[str, Any]] = []

    def call(self, cli: httpx.Client, method: str, path: str, label: Optional[str] = None, ok=(200,), **kw: Any) -> Optional[httpx.Response]:
        label = label or f"{method} {path.split('?')[0]}"
        t0 = time.perf_counter()
        r, code = None, ""
        try:
            r = cli.request(method, path, **kw)
            code = str(r.status_code)
        except httpx.HTTPError as e:
            code = type(e).__name__
        dt = (time.perf_counter() - t0) * 1000
        with self._mu:
            self.ms[label].append(dt)
            self.status[label][code] += 1
            if (r is None or r.status_code not in ok) and len(self.errors) < 200:
                self.errors.append({"at": time.time(), "route": label, "result": code, "body": (r.text[:200] if r is not None else "")})
        return r

    def mark(self) -> Dict[str, int]:
        """Where every route's list ends now: window() then covers only what came after it."""
        with self._mu:
            return {k: len(v) for k, v in self.ms.items()}

    def window(self, since: Dict[str, int]) -> Dict[str, Any]:
        with self._mu:
            part = {k: v[since.get(k, 0):] for k, v in self.ms.items()}
            every = [x for v in part.values() for x in v]
            p95 = sorted(((pct(v, .95), k) for k, v in part.items() if v), reverse=True)
            return {"requests": len(every), "p50": pct(every, .5), "p95": pct(every, .95), "p99": pct(every, .99), "slowest_p95": [[k, v] for v, k in p95[:5]], "unexpected_so_far": len(self.errors)}

    def summary(self) -> Dict[str, Any]:
        with self._mu:
            rows = {k: {"n": len(v), "p50": pct(v, .5), "p95": pct(v, .95), "p99": pct(v, .99), "max": round(max(v), 1), "status": dict(self.status[k])} for k, v in sorted(self.ms.items())}
            every = [x for v in self.ms.values() for x in v]
            return {"requests": len(every), "p50": pct(every, .5), "p95": pct(every, .95), "p99": pct(every, .99), "routes": rows,
                    "unexpected": len(self.errors), "first_unexpected": self.errors[:20]}


class Monitor(threading.Thread):
    """Samples the backend process every few seconds and notices a sleeping laptop (a gap between two samples)."""

    def __init__(self, pid: int, every: float = 5.0):
        super().__init__(daemon=True, name="monitor")
        self.p, self.every, self.rows, self.halt, self.max_gap = psutil.Process(pid), every, [], threading.Event(), 0.0

    def run(self) -> None:
        self.p.cpu_percent()
        t0 = last = time.time()
        while not self.halt.wait(self.every):
            now = time.time()
            self.max_gap, last = max(self.max_gap, now - last), now
            try:
                kids = self.p.children(recursive=True)
                self.rows.append({"t": round(now - t0, 1), "rss_mb": round(self.p.memory_info().rss / 2**20, 1), "private_mb": round(getattr(self.p.memory_info(), "private", 0) / 2**20, 1),
                                  "cpu": self.p.cpu_percent(), "threads": self.p.num_threads(), "handles": self.p.num_handles() if os.name == "nt" else self.p.num_fds(),
                                  "children": len(kids), "host_free_mb": round(psutil.virtual_memory().available / 2**20)})
            except psutil.NoSuchProcess:
                self.rows.append({"t": round(now - t0, 1), "gone": True})
                return

    def summary(self, warmup_s: float) -> Dict[str, Any]:
        ok = [r for r in self.rows if "gone" not in r]
        late = [r for r in ok if r["t"] >= warmup_s] or ok
        out: Dict[str, Any] = {"samples": len(ok), "max_sample_gap_s": round(self.max_gap, 1), "process_died": len(ok) != len(self.rows), "warmup_s": warmup_s}
        for k in ("rss_mb", "private_mb", "threads", "handles", "cpu"):
            v = [r[k] for r in late]
            if v:
                out[k] = {"first": v[0], "last": v[-1], "min": min(v), "max": max(v), "mean": round(sum(v) / len(v), 1), "slope_per_hour": slope_per_hour([(r["t"], r[k]) for r in late])}
        out["peak_rss_mb"] = max((r["rss_mb"] for r in ok), default=None)
        out["children_max"] = max((r["children"] for r in ok), default=None)
        out["host_free_mb_min"] = min((r["host_free_mb"] for r in ok), default=None)
        return out


class WsClient(threading.Thread):
    """A dashboard-like subscriber of /ws. Reconnects itself; counts messages, snapshots and reconnects."""

    def __init__(self, port: int, reconnect_every: Optional[float] = None, name: str = "ws"):
        super().__init__(daemon=True, name=name)
        self.port, self.every, self.halt = port, reconnect_every, threading.Event()
        self.connects = self.messages = self.failures = 0
        self.connect_ms: List[float] = []
        self.lag_ms: List[float] = []                                 # publication to receipt, for the synthetic events of isolated_backend.publisher
        self.last_error: Optional[str] = None

    def run(self) -> None:
        from websockets.sync.client import connect
        delay = 0.25
        while not self.halt.is_set():
            try:
                t0 = time.perf_counter()
                with connect(f"ws://127.0.0.1:{self.port}{API}/ws", open_timeout=10, max_size=2**24) as ws:
                    ws.send(json.dumps({"type": "auth", "token": TOKEN}))
                    first = json.loads(ws.recv(timeout=10))
                    if first.get("type") != "snapshot":
                        raise RuntimeError("no snapshot after auth")
                    self.connects, delay = self.connects + 1, 0.25
                    self.connect_ms.append((time.perf_counter() - t0) * 1000)
                    end = time.time() + self.every if self.every else None
                    ping = time.time()
                    while not self.halt.is_set() and (end is None or time.time() < end):
                        if time.time() - ping > 10:
                            ws.send('{"type":"ping"}')
                            ping = time.time()
                        try:
                            m = json.loads(ws.recv(timeout=0.5))
                            self.messages += 1
                            at = m["data"].get("sent_at") if isinstance(m.get("data"), dict) else None
                            if at and len(self.lag_ms) < 5000:
                                self.lag_ms.append((time.time() - at) * 1000)
                        except TimeoutError:
                            pass
            except Exception as e:                                   # noqa: BLE001 - the client's job is to come back
                if self.halt.is_set():
                    return
                self.failures, self.last_error = self.failures + 1, f"{type(e).__name__}: {e}"[:160]
                self.halt.wait(delay)
                delay = min(delay * 2, 5.0)


def git_identity(repo: Path) -> Dict[str, Any]:
    """HEAD plus a digest of every changed and every new file of the running product (backend and frontend source), so a result names the exact code it measured."""
    import hashlib

    def git(*a: str) -> str:
        return subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True, encoding="utf-8").stdout
    h, n = hashlib.sha256(), 0
    names = git("ls-files", "-m", "-o", "--exclude-standard", "--", "backend/torqva", "backend/main.py", "frontend/src").splitlines()
    for f in sorted({x for x in names if "/tests/" not in x}):
        p = Path(repo) / f
        h.update(f.encode() + b"\0" + (p.read_bytes().replace(b"\r\n", b"\n") if p.is_file() else b"deleted"))
        n += 1
    return {"head": git("rev-parse", "HEAD").strip(), "changed_product_files": n, "changes_sha256": h.hexdigest()[:16]}
