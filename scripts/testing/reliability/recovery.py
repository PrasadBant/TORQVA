"""Crash, restart and reconnection checks on an isolated backend (throw-away storage; optionally seeded with a COPY of the learning store).

    python scripts/testing/reliability/recovery.py --out <result.json> [--port 8044] [--repo <checkout>] [--kills 6] [--learning-copy <continuous_intelligence.json>]

  crash      kill the process while a run, a recording, a dataset job and a benchmark are active; restart on the same storage; what is restored, what is reset
  kills      kill it again and again at random moments of heavy writing; after each kill every JSON store must be valid
  graceful   Ctrl+Break during a recording: the recording must be finalized
  websocket  clients that vanish, never read or send garbage; a restart with 30 connected clients (reconnection time)
"""
from __future__ import annotations

import argparse
import json
import random
import shutil
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

from harness import API, Backend, WsClient, git_identity, keep_awake, pct
from isolated_backend import TOKEN

ROOT = Path(__file__).resolve().parents[3]
START = {"seed": 3, "setpoint_rpm": 1500, "params_override": {"bus_voltage_mode": "bench_12v"}}


def busy(c) -> dict:
    c.post("/simulation/start", json=START)
    c.post("/simulation/clock", json={"action": "run", "rate": 10})
    sid = c.post("/recording/start?mode=SIMULATION").json()["session_id"]
    job = c.post("/simulation/jobs", json={"kind": "dataset", "spec": {"n_experiments": 400, "duration_s": 600, "base_seed": 1}}).json()
    run = c.post("/evaluation/runs?mode=SIMULATION", json={}).json()
    return {"session": sid, "job": job.get("job_id"), "benchmark": (run.get("run") or run).get("id"), "benchmark_reply": str(run)[:120]}


def stores(state: Path) -> dict:
    bad, n, tmp = [], 0, 0
    for p in list((state / "data").rglob("*")) + list(state.glob("*")) + list((state / "sessions").rglob("*")):
        if p.suffix == ".tmp":
            tmp += 1
        elif p.suffix == ".json" and p.is_file():
            n += 1
            try:
                json.loads(p.read_text(encoding="utf-8"))
            except ValueError:
                bad.append(str(p.relative_to(state)))
    return {"json_files": n, "invalid": bad, "temporary_files_left": tmp}


def crash(be: Backend, learning: Path | None) -> dict:
    out: dict = {}
    if learning:
        (be.state / "data").mkdir(parents=True, exist_ok=True)
        shutil.copy2(learning, be.state / "data" / "continuous_intelligence.json")
    be.start()
    with be.client(120.0) as c:
        c.post("/simulation/models/warm")
        out["active"] = busy(c)
        time.sleep(8)
        out["rows_before_kill"] = c.get("/recording/status").json().get("sample_count")
        j = c.get(f"/simulation/jobs/{out['active']['job']}").json().get("job") or {}
        out["job_before_kill"] = {k: j.get(k) for k in ("status", "progress", "error")}      # must be RUNNING, or the kill interrupts nothing
        b = next((r for r in c.get("/evaluation/state?mode=SIMULATION").json().get("runs") or [] if r.get("id") == out["active"]["benchmark"]), {})
        out["benchmark_before_kill"] = b.get("status")
        out["commands_before"] = len(c.get("/device/commands").json()["commands"])
    ws = WsClient(be.port)
    ws.start()
    time.sleep(1)
    be.kill()
    t0 = time.time()
    out["stores_after_kill"] = stores(be.state)
    ds = be.state / "datasets"
    out["dataset_folder_after_kill"] = sorted(p.name for p in ds.iterdir()) if ds.exists() else []
    out["restart_s"] = be.start()
    while ws.connects < 2 and time.time() - t0 < 60:
        time.sleep(0.05)
    out["websocket_back_after_s"] = round(time.time() - t0, 2) if ws.connects >= 2 else None
    ws.halt.set()
    with be.client(60.0) as c:
        sid = out["active"]["session"]
        rows = (be.state / "sessions" / sid / "readings.csv").read_text(encoding="utf-8").count("\n") - 1
        lst = c.get("/recording/workspace").json()
        row = next((s for s in lst.get("sessions", []) if s.get("session_id") == sid), {})
        out["recording"] = {"rows_on_disk": rows, "listed": bool(row), "incomplete": row.get("incomplete"), "stopped_at": row.get("stopped_at_unix"),
                            "active_after_restart": c.get("/recording/status").json()["active"]}
        r = c.post(f"/recording/sessions/{sid}/recover")
        out["recording"]["recover"] = [r.status_code, r.json().get("recovered_sample_count", (r.json().get("recovery") or {}).get("recovered_sample_count"))]
        out["simulation"] = {"clock": c.get("/simulation/clock").json()["clock"]["state"], "run_loaded": c.get("/status").json().get("simulation", "loaded") is not None}
        out["simulation_jobs_after_restart"] = c.get("/simulation/jobs").json()["jobs"]
        out["interrupted_job_lookup"] = c.get(f"/simulation/jobs/{out['active']['job']}").status_code
        out["datasets_listed"] = len(c.get("/simulation/datasets").json()["datasets"])
        out["dataset_folder"] = sorted(p.name for p in (be.state / "datasets").iterdir())
        ev = c.get("/evaluation/state?mode=SIMULATION").json()
        runs = ev.get("runs") or []
        out["benchmark_after_restart"] = [{k: r.get(k) for k in ("id", "status", "error")} for r in runs][:3]
        out["motion_commands_after_restart"] = [x for x in c.get("/device/commands").json()["commands"] if x.get("action") != "STOP"]
        if learning:
            st = json.loads((be.state / "data" / "continuous_intelligence.json").read_text(encoding="utf-8"))["modes"]["PHYSICAL"]
            q = [m["id"] for m in st["models"] if m.get("quarantine")]
            codes: dict = {}
            for mid in q:
                k = str(c.post(f"/continuous/models/{mid}/activate?mode=PHYSICAL", json={"reason": "must be refused", "confirm": True}).status_code)
                codes[k] = codes.get(k, 0) + 1
            after = c.get("/continuous/state?mode=PHYSICAL").json()
            out["quarantine"] = {"models": len(st["models"]), "quarantined": len(q), "active_in_file": st.get("active_id"), "activation_attempts": codes, "active_reported": (after.get("active_model") or {}).get("id") if isinstance(after.get("active_model"), dict) else after.get("active_id")}
    out["shutdown"] = be.stop()
    return out


def kills(be: Backend, n: int, rnd: random.Random) -> dict:
    rows = []
    for _ in range(n):
        be.start()
        halt = threading.Event()

        def write() -> None:
            with be.client(20.0) as c:
                k = 0
                while not halt.is_set():
                    k += 1
                    try:
                        c.post("/recommendations/refresh?mode=SIMULATION")
                        c.post("/investigation/run?mode=SIMULATION")
                        c.post("/recording/start?mode=SIMULATION")
                        c.post("/recording/stop")
                        c.post("/prediction/generate?mode=SIMULATION")
                    except Exception:                                # noqa: BLE001 - the process is being killed
                        return
        with be.client(120.0) as c:
            c.post("/simulation/start", json=START)
            c.post("/simulation/clock", json={"action": "run", "rate": 20})
        ts = [threading.Thread(target=write, daemon=True) for _ in range(3)]
        for t in ts:
            t.start()
        time.sleep(rnd.uniform(1.0, 3.0))
        be.kill()
        halt.set()
        for t in ts:
            t.join(25)
        rows.append(stores(be.state))
    return {"kills": n, "json_files_last": rows[-1]["json_files"], "invalid": sorted({x for r in rows for x in r["invalid"]}), "temporary_files_left_last": rows[-1]["temporary_files_left"]}


def graceful(be: Backend) -> dict:
    be.start()
    with be.client(120.0) as c:
        c.post("/simulation/start", json=START)
        c.post("/simulation/clock", json={"action": "run", "rate": 10})
        sid = c.post("/recording/start?mode=SIMULATION").json()["session_id"]
        time.sleep(3)
    ws = [WsClient(be.port, None, f"g{k}") for k in range(3)]
    for w in ws:
        w.start()
    time.sleep(1)
    down = be.stop()
    for w in ws:
        w.halt.set()
    d = be.state / "sessions" / sid
    meta = json.loads((d / "session.json").read_text(encoding="utf-8"))
    return {"shutdown": down, "finalized": bool(meta.get("stopped_at_unix") and meta.get("checksums")), "sample_count": meta.get("sample_count"), "rows_on_disk": (d / "readings.csv").read_text(encoding="utf-8").count("\n") - 1}


def websocket(be: Backend) -> dict:
    from websockets.sync.client import connect
    url, out = f"ws://127.0.0.1:{be.port}{API}/ws", {}
    be.start()
    last = lambda: json.loads((be.state / "internals.jsonl").read_text(encoding="utf-8").splitlines()[-1])     # noqa: E731
    for _ in range(100):                                             # clients that vanish without a close frame
        ws = connect(url)
        ws.send(json.dumps({"type": "auth", "token": TOKEN}))
        ws.recv(timeout=5)
        ws.socket.shutdown(socket.SHUT_RDWR)
        ws.socket.close()
    codes: dict = {}
    for msg in ("not json", json.dumps({"type": "auth", "token": "wrong"}), json.dumps({"type": "auth"}), "x" * 100_000):
        with connect(url) as ws:
            ws.send(msg)
            try:
                ws.recv(timeout=10)
            except Exception as e:                                   # noqa: BLE001
                k = str(getattr(getattr(e, "rcvd", None), "code", type(e).__name__))
                codes[k] = codes.get(k, 0) + 1
    with connect(url) as ws:                                         # an authenticated client that tries to send a command
        ws.send(json.dumps({"type": "auth", "token": TOKEN}))
        ws.recv(timeout=5)
        ws.send(json.dumps({"type": "command", "action": "START", "duty_pct": 20}))
        try:
            while True:
                ws.recv(timeout=5)
        except Exception as e:                                       # noqa: BLE001
            out["command_over_websocket"] = str(getattr(getattr(e, "rcvd", None), "code", type(e).__name__))
    out["rejected_handshakes"] = codes
    time.sleep(12)
    out["clients_after_100_vanished"] = last()["ws_clients"]
    cl = [WsClient(be.port, None, f"r{k}") for k in range(30)]
    for c in cl:
        c.start()
    t0 = time.time()
    while sum(c.connects > 0 for c in cl) < 30 and time.time() - t0 < 20:
        time.sleep(0.05)
    be.kill()
    be.start()
    t0 = time.time()
    back = {}
    while len(back) < 30 and time.time() - t0 < 30:
        for i, c in enumerate(cl):
            if c.connects > 1 and i not in back:
                back[i] = time.time() - t0
        time.sleep(0.02)
    out["restart_with_30_clients"] = {"reconnected": len(back), "p50_s": pct(list(back.values()), .5), "max_s": round(max(back.values()), 2) if back else None, "failed_attempts_per_client_max": max(c.failures for c in cl)}
    for c in cl:
        c.halt.set()
    with be.client() as c:
        out["motion_commands_after_reconnect"] = [x for x in c.get("/device/commands").json()["commands"] if x.get("action") != "STOP"]
    out["shutdown"] = be.stop()
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--port", type=int, default=8044)
    ap.add_argument("--repo", default=str(ROOT))
    ap.add_argument("--kills", type=int, default=6)
    ap.add_argument("--seed", type=int, default=5)
    ap.add_argument("--learning-copy")
    ap.add_argument("--only", default="crash,kills,graceful,websocket")
    a = ap.parse_args()
    root = Path(tempfile.mkdtemp(prefix="torqva-recovery-"))
    res: dict = {"kind": "recovery", "code": git_identity(Path(a.repo))}
    cache = root / "model-cache"                                     # shared by the parts of this run only, so the first fit is paid once
    keep_awake(True)
    try:
        for k, name in enumerate(a.only.split(",")):
            be = Backend(a.port + k, root / name, Path(a.repo))
            (root / name).mkdir()
            if cache.exists():
                shutil.copytree(cache, root / name / "sim_model_cache")
            try:
                res[name] = {"crash": lambda: crash(be, Path(a.learning_copy) if a.learning_copy else None), "kills": lambda: kills(be, a.kills, random.Random(a.seed)),
                             "graceful": lambda: graceful(be), "websocket": lambda: websocket(be)}[name]()
            except Exception as e:                                   # noqa: BLE001 - one failed part is a result, the others still run
                res[name] = {"ERROR": f"{type(e).__name__}: {e}"[:400], "log": be.log_tail()}
            finally:
                if be.proc and be.proc.poll() is None:
                    be.kill()
            if not cache.exists() and (root / name / "sim_model_cache").exists():
                shutil.copytree(root / name / "sim_model_cache", cache)
            log = be.log_tail(10**7)
            res[name].update(violations=be.violations(), tracebacks=log.count("Traceback (most recent call last)"), first_traceback=log[log.find("Traceback"):][:1200] if "Traceback" in log else None)
    finally:
        keep_awake(False)
        Path(a.out).write_text(json.dumps(res, indent=1), encoding="utf-8")
        shutil.rmtree(root, ignore_errors=True)
    print(json.dumps(res, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
