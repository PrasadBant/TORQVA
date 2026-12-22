"""Stepped load on an isolated backend: throughput, latency, errors and, above all, how long a STOP waits while the platform is busy.

    python scripts/testing/reliability/stress.py --out <result.json> [--port 8043] [--repo <checkout>] [--only api,ws,stop,jobs,clock] [--stage-s 5]

`stop` posts STOP to the two STOP routes. No device is connected and no serial port can be opened (isolated_backend.py), so the physical route measures the
time the backend needs to answer, not a motor. Load is bounded: at most 64 HTTP clients and 100 WebSocket clients, and a stage is not started when the
laptop has less than 1 GB of free memory.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

import psutil
from harness import Backend, Book, Monitor, WsClient, git_identity, keep_awake, pct

ROOT = Path(__file__).resolve().parents[3]
MIX = ("/status", "/simulation/clock", "/device/status", "/recording/status", "/diagnostics/overview?mode=SIMULATION", "/anomaly/state?mode=SIMULATION",
       "/prediction/state?mode=SIMULATION", "/recommendations/state?mode=SIMULATION", "/recovery/state?mode=SIMULATION", "/hardware/states")
START = {"seed": 3, "setpoint_rpm": 1500, "params_override": {"bus_voltage_mode": "bench_12v"}}


def enough_memory() -> bool:
    return psutil.virtual_memory().available > 2**30


def api_stage(be: Backend, clients: int, seconds: float) -> dict:
    book, go, end = Book(), threading.Barrier(clients + 1), [0.0]

    def work(k: int) -> None:
        with be.client(60.0) as c:                                   # built and connected before the clock starts: creating a client costs about 0.1 s of CPU
            c.get("/me")
            go.wait(120)
            i = k
            while time.time() < end[0]:
                book.call(c, "GET", MIX[i % len(MIX)])
                i += 1
    ts = [threading.Thread(target=work, args=(k,), daemon=True) for k in range(clients)]
    for t in ts:
        t.start()
    me, srv = psutil.Process(), psutil.Process(be.proc.pid)
    while go.n_waiting < clients:
        time.sleep(0.01)
    end[0] = time.time() + seconds
    t0, c0, s0 = time.time(), sum(me.cpu_times()[:2]), sum(srv.cpu_times()[:2])
    go.wait(120)
    for t in ts:
        t.join(seconds + 60)
    el, s = time.time() - t0, book.summary()
    return {"clients": clients, "rps": round(s["requests"] / el, 1), "server_cores": round((sum(srv.cpu_times()[:2]) - s0) / el, 2),
            "generator_cores": round((sum(me.cpu_times()[:2]) - c0) / el, 2), **{k: s[k] for k in ("requests", "p50", "p95", "p99", "unexpected", "first_unexpected")}}


def stop_latency(be: Backend, n: int, gap: float, timeout: float = 60.0) -> dict:
    """One STOP every `gap` seconds on each STOP route, each from its own connection (as a page would)."""
    out: dict = {}
    for path, body in (("/device/commands", {"action": "STOP"}), ("/commands/stop", None)):
        ms, codes = [], {}
        with be.client(timeout) as c:
            for _ in range(n):
                t0 = time.perf_counter()
                try:
                    r = c.post(path, json=body)
                    code = str(r.status_code)
                except Exception as e:                               # noqa: BLE001
                    code = type(e).__name__
                ms.append((time.perf_counter() - t0) * 1000)
                codes[code] = codes.get(code, 0) + 1
                time.sleep(gap)
        out[path] = {"n": n, "p50": pct(ms, .5), "p95": pct(ms, .95), "max": round(max(ms), 1), "status": codes}
    return out


def stage_stop(be: Backend) -> dict:
    res = {"idle": stop_latency(be, 20, 0.05)}
    codes: dict = {}

    def starter() -> None:
        with be.client(120.0) as c:
            try:
                r = c.post("/simulation/start", json=START)
                k = str(r.status_code)
            except Exception as e:                                   # noqa: BLE001
                k = type(e).__name__
            codes[k] = codes.get(k, 0) + 1
    ts = [threading.Thread(target=starter, daemon=True) for _ in range(45)]          # more than the 40 worker threads of the server, on a cold model cache
    t0 = time.time()
    for t in ts:
        t.start()
    ms: list = []                                                    # STOP every 0.1 s from the first start until the last one is answered
    with be.client(120.0) as c:
        while any(t.is_alive() for t in ts):
            at, t1 = time.time() - t0, time.perf_counter()
            r = c.post("/device/commands", json={"action": "STOP"})
            ms.append((round((time.perf_counter() - t1) * 1000, 1), round(at, 2), r.status_code))
            time.sleep(0.1)
    v = [m[0] for m in ms]
    res["during_45_cold_starts"] = {"/device/commands": {"n": len(v), "p50": pct(v, .5), "p95": pct(v, .95), "p99": pct(v, .99), "max": max(v), "over_250_ms": sum(x > 250 for x in v),
                                                         "slowest_ms_at_s_status": sorted(ms, reverse=True)[:5]}}
    res["starts"] = {"status": codes, "all_answered_after_s": round(time.time() - t0, 1)}
    halt = threading.Event()

    def reader(k: int) -> None:
        with be.client(60.0) as c:
            while not halt.is_set():
                try:
                    c.get(MIX[k % len(MIX)])
                except Exception:                                    # noqa: BLE001
                    pass
                k += 1
    ts = [threading.Thread(target=reader, args=(k,), daemon=True) for k in range(32)]
    for t in ts:
        t.start()
    time.sleep(1)
    res["during_32_readers"] = stop_latency(be, 15, 0.05)
    halt.set()
    for t in ts:
        t.join(60)
    return res


def stage_ws(be: Backend, seconds: float) -> list:
    out = []
    for n in (1, 10, 25, 50, 100):
        if not enough_memory():
            out.append({"clients": n, "skipped": "less than 1 GB of free memory"})
            break
        cl = [WsClient(be.port, None, f"ws-{k}") for k in range(n)]
        for c in cl:
            c.start()
        time.sleep(seconds)
        api = api_stage(be, 2, 2)
        for c in cl:
            c.halt.set()
        for c in cl:
            c.join(10)
        ms, lag = [x for c in cl for x in c.connect_ms], [x for c in cl for x in c.lag_ms]
        out.append({"clients": n, "connected": sum(c.connects > 0 for c in cl), "failures": sum(c.failures for c in cl), "connect_p95_ms": pct(ms, .95), "messages": sum(c.messages for c in cl), "event_lag_ms": {"p50": pct(lag, .5), "p95": pct(lag, .95)}, "api_p95_ms_meanwhile": api["p95"]})
    return out


def stage_jobs(be: Backend) -> dict:
    codes: dict = {}
    with be.client(60.0) as c:
        ids = []
        for k in range(26):
            r = c.post("/simulation/jobs", json={"kind": "dataset", "spec": {"n_experiments": 6, "duration_s": 240, "base_seed": 100 + k}})
            codes[str(r.status_code)] = codes.get(str(r.status_code), 0) + 1
            if r.status_code == 200:
                ids.append((r.json().get("job") or r.json()).get("id") or r.json().get("job_id"))
            else:
                last = r.text[:200]
        for i in ids[3:]:
            c.post(f"/simulation/jobs/{i}/cancel")
        t0 = time.time()
        while time.time() - t0 < 60:
            jobs = c.get("/simulation/jobs").json()["jobs"]
            if all(j["status"] in ("DONE", "CANCELLED", "FAILED") for j in jobs):
                break
            time.sleep(0.5)
        by = {s: sum(1 for j in jobs if j["status"] == s) for s in {j["status"] for j in jobs}}
    return {"submitted": 26, "status": codes, "refusal": locals().get("last"), "final_states": by, "settled_s": round(time.time() - t0, 1)}


def stage_clock(be: Backend, seconds: float) -> list:
    out = []
    with be.client(60.0) as c:
        for rate in (10, 50, 0):
            c.post("/simulation/start", json=START)
            c.post("/simulation/clock", json={"action": "run", "rate": rate})
            time.sleep(seconds)
            st = c.get("/simulation/clock").json()["clock"]
            t0 = time.perf_counter()
            c.get("/status")
            out.append({"requested": rate or "max", "achieved": round(st.get("achieved_rate") or 0, 1), "virtual_s": st.get("t"), "wall_s": seconds, "lagging": st.get("lagging"), "error": st.get("error"),
                        "status_ms_meanwhile": round((time.perf_counter() - t0) * 1000, 1)})
            c.post("/simulation/clock", json={"action": "pause"})
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--port", type=int, default=8043)
    ap.add_argument("--repo", default=str(ROOT))
    ap.add_argument("--only", default="stop,api,ws,jobs,clock")
    ap.add_argument("--stage-s", type=float, default=5.0)
    a = ap.parse_args()
    state = Path(tempfile.mkdtemp(prefix="torqva-stress-"))
    be = Backend(a.port, state, Path(a.repo), env={"RELIABILITY_PUBLISH_HZ": "50"} if "ws" in a.only.split(",") else None)
    res: dict = {"kind": "stress", "code": git_identity(Path(a.repo)), "server_worker_threads": 40, "synthetic_telemetry_hz": 50 if "ws" in a.only.split(",") else 0}
    keep_awake(True)
    try:
        be.start()
        mon = Monitor(be.proc.pid, 1.0)
        mon.start()
        only = a.only.split(",")
        if "stop" in only:
            res["stop"] = stage_stop(be)
        with be.client(120.0) as c:
            c.post("/simulation/start", json=START)
            c.post("/simulation/clock", json={"action": "run", "rate": 5})
        if "api" in only:
            res["api"] = []
            for n in (1, 2, 4, 8, 16, 32, 64):
                if not enough_memory():
                    res["api"].append({"clients": n, "skipped": "less than 1 GB of free memory"})
                    break
                res["api"].append(api_stage(be, n, a.stage_s))
        if "ws" in only:
            res["ws"] = stage_ws(be, a.stage_s)
        if "clock" in only:
            res["clock"] = stage_clock(be, a.stage_s)
        if "jobs" in only:
            res["jobs"] = stage_jobs(be)
        t0 = time.time()
        res["recovery_after_load"] = api_stage(be, 1, 3)
        mon.halt.set()
        mon.join(5)
        res["monitor"] = mon.summary(0)
        res["alive"] = be.proc.poll() is None
        res["shutdown"] = be.stop()
        res["violations"] = be.violations()
        log = be.log_tail(10**7)
        res["tracebacks"] = log.count("Traceback (most recent call last)")
        res["first_traceback"] = log[log.find("Traceback"):][:1500] if res["tracebacks"] else None
    finally:
        keep_awake(False)
        if be.proc and be.proc.poll() is None:
            be.kill()
        Path(a.out).write_text(json.dumps(res, indent=1), encoding="utf-8")
        shutil.rmtree(state, ignore_errors=True)
    print(json.dumps({k: res.get(k) for k in ("stop", "api", "ws", "clock", "jobs", "recovery_after_load", "alive", "shutdown", "violations", "tracebacks")}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
