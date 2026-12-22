"""Wall-clock endurance of the real backend under a dashboard-like Simulation workload, on throw-away storage.

    python scripts/testing/reliability/endurance.py --minutes 15 --out <result.json> [--port 8042] [--repo <checkout>] [--seed 7] [--rate 5]

The workload repeats a seeded cycle: start or reset a run, run the clock, change speed and load, inject and clear faults, record and stop, evaluate the
diagnostic pages, export, and submit a small dataset job. In parallel two pollers read what the pages read, and three WebSocket clients stay connected (one
reconnects every 45 s). The file reports ACTUAL wall-clock time and, separately, the virtual time that was simulated: they are different claims.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import random
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

from harness import Backend, Book, Monitor, WsClient, git_identity, keep_awake

ROOT = Path(__file__).resolve().parents[3]
FAST = ("/status", "/simulation/clock", "/recording/status", "/device/status")
PAGES = ("/diagnostics/overview?mode=SIMULATION", "/anomaly/state?mode=SIMULATION", "/prediction/state?mode=SIMULATION", "/recommendations/state?mode=SIMULATION",
         "/investigation/state?mode=SIMULATION", "/recovery/state?mode=SIMULATION", "/continuous/state?mode=PHYSICAL", "/evaluation/state?mode=SIMULATION",
         "/anomaly/state?mode=PHYSICAL", "/recording/workspace", "/hardware/states", "/telemetry", "/edge-ai/readiness")
CHECKPOINTS_MIN = (15, 30)
FAULTS = ("rotor_imbalance", "mechanical_looseness", "bearing_degradation", "excess_friction", "mechanical_overload", "cooling_degradation", "supply_fluctuation", "sensor_dropout", "packet_loss")


def recording_integrity(sessions: Path, started: list) -> dict:
    """Every recording on disk, checked against its own metadata. Starting a run records by itself (trigger drive_command); the operator's recording that follows is a
    second, separate one, so a cycle normally leaves two. Only one recorder exists: recordings that overlap in time would be a duplicate capture."""
    n, spans, bad, seen = {}, [], [], set()
    for f in sorted(sessions.glob("*/session.json")):
        d = f.parent
        try:
            m = json.loads(f.read_text(encoding="utf-8"))
            with open(d / "readings.csv", newline="", encoding="utf-8") as fh:
                rows = sum(1 for _ in csv.reader(fh)) - 1
            want = (m.get("checksums") or {}).get("readings_sha256")
            problems = [w for w, wrong in (("id is not the folder name", m["session_id"] != d.name), ("id used twice", m["session_id"] in seen), ("not finalized", not m.get("stopped_at_unix")),
                                           ("marked incomplete", m.get("complete") is False), (f"{rows} rows on disk, {m['sample_count']} in the metadata", rows != m["sample_count"]),
                                           ("checksum", bool(want) and hashlib.sha256((d / "readings.csv").read_bytes()).hexdigest() != want)) if wrong]
            seen.add(m["session_id"])
            n[m["trigger"]] = n.get(m["trigger"], 0) + 1
            spans.append((m["started_at_unix"], m.get("stopped_at_unix") or 0, d.name))
        except (OSError, ValueError, KeyError) as e:
            problems = [f"unreadable: {type(e).__name__}: {e}"]
        if problems:
            bad.append({"id": d.name, "problems": problems})
    spans.sort()
    overlaps = [[a[2], b[2]] for a, b in zip(spans, spans[1:]) if b[0] < a[1] - 0.001]
    missing = sorted(set(started) - seen)
    return {"on_disk": len(spans), "distinct_ids": len(seen), "by_trigger": n, "operator_started": len(started), "operator_missing": missing, "overlapping": overlaps, "damaged": bad[:20],
            "ok": not bad and not overlaps and not missing and len(seen) == len(spans) and n.get("operator_manual", 0) == len(started)}


def poller(be: Backend, book: Book, paths, every: float, halt: threading.Event) -> None:
    with be.client() as c:
        while not halt.is_set():
            for p in paths:
                if halt.wait(every):
                    return
                book.call(c, "GET", p)


def cycle(be: Backend, c, book: Book, rnd: random.Random, rate: float, halt: threading.Event, stats: dict, k: int) -> None:
    """About one minute of operator activity."""
    if k % 3 == 0:
        book.call(c, "POST", "/simulation/start", json={"seed": rnd.randrange(1, 999), "setpoint_rpm": rnd.choice([900, 1200, 1500, 1800]), "params_override": {"bus_voltage_mode": "bench_12v"}})
        stats["starts"] += 1
    else:
        book.call(c, "POST", "/simulation/clock", "POST clock reset", json={"action": "reset"})
        stats["resets"] += 1
    book.call(c, "POST", "/simulation/clock", "POST clock run", json={"action": "run", "rate": rate})
    r = book.call(c, "POST", "/recording/start?mode=SIMULATION")
    sid = r.json().get("session_id") if r is not None and r.status_code == 200 else None
    if sid:
        stats["recordings"].append(sid)
    fid = None
    for i in range(10):
        if halt.wait(4.5):
            break
        what = i % 5
        if what == 0:
            book.call(c, "POST", "/simulation/drive", json={"command": "SET_SPEED", "rpm": rnd.choice([700, 1000, 1300, 1600])}, ok=(200, 409))
        elif what == 1:
            book.call(c, "POST", "/simulation/controls", json={"load_torque_nm": round(rnd.uniform(0, 0.02), 4)}, ok=(200, 409))
        elif what == 2:
            kind = rnd.choice(stats["fault_kinds"])
            r = book.call(c, "POST", "/simulation/faults", json={"kind": kind, "severity": 0.5, **({"sensor": "ds18b20"} if kind.startswith("sensor_") else {})}, ok=(200, 409))
            fid = (r.json().get("fault") or {}).get("id") if r is not None and r.status_code == 200 else None
        elif what == 3 and fid:
            book.call(c, "DELETE", f"/simulation/faults/{fid}", "DELETE /simulation/faults", ok=(200, 404, 409))
        else:
            for a, n in (("pause", 1), ("step", 3), ("run", 1)):
                book.call(c, "POST", "/simulation/clock", f"POST clock {a}", json={"action": a, "steps": n, **({"rate": rate} if a == "run" else {})})
    st = book.call(c, "GET", "/simulation/clock")
    if st is not None and st.status_code == 200:
        stats["virtual_s"] += float((st.json().get("clock") or {}).get("t") or 0.0)
    book.call(c, "POST", "/recording/stop")
    if sid:
        book.call(c, "GET", f"/recording/sessions/{sid}/export?format={rnd.choice(['csv', 'json', 'zip'])}", "GET recording export")
    if k % 4 == 1:
        r = book.call(c, "POST", "/simulation/jobs", json={"kind": "dataset", "spec": {"n_experiments": 4, "duration_s": 120, "base_seed": 100 + k}})
        stats["dataset_jobs"] += int(r is not None and r.status_code == 200)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--port", type=int, default=8042)
    ap.add_argument("--repo", default=str(ROOT))
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--rate", type=float, default=5.0)
    ap.add_argument("--keep-state", action="store_true")
    a = ap.parse_args()
    state = Path(tempfile.mkdtemp(prefix="torqva-endurance-"))
    be = Backend(a.port, state, Path(a.repo))
    res = {"kind": "endurance", "code": git_identity(Path(a.repo)), "requested_minutes": a.minutes, "seed": a.seed, "clock_rate": a.rate, "state": str(state)}
    halt, book, rnd = threading.Event(), Book(), random.Random(a.seed)
    keep_awake(True)
    try:
        res["startup_s"] = be.start()
        mon = Monitor(be.proc.pid)
        mon.start()
        ws = [WsClient(a.port, None, "ws-0"), WsClient(a.port, None, "ws-1"), WsClient(a.port, 45.0, "ws-2")]
        ths = [threading.Thread(target=poller, args=(be, book, FAST, 0.25, halt), daemon=True), threading.Thread(target=poller, args=(be, book, PAGES, 0.4, halt), daemon=True)]
        for t in ws + ths:
            t.start()
        stats = {"starts": 0, "resets": 0, "recordings": [], "dataset_jobs": 0, "virtual_s": 0.0, "fault_kinds": []}
        t0, k, res["checkpoints"], at, book_at = time.time(), 0, [], 0.0, {}
        with be.client(120.0) as c:
            stats["fault_kinds"] = list(FAULTS)                      # a name the engine does not know is a 422, which fails the run
            while time.time() - t0 < a.minutes * 60 and be.proc.poll() is None:
                cycle(be, c, book, rnd, a.rate, halt, stats, k)
                k += 1
                now = (time.time() - t0) / 60
                if len(res["checkpoints"]) < len(CHECKPOINTS_MIN) and now >= CHECKPOINTS_MIN[len(res["checkpoints"])] or now >= a.minutes:        # each covers the time since the one before
                    rows = [r for r in mon.rows if "gone" not in r and r["t"] / 60 >= at]
                    res["checkpoints"].append({"from_min": round(at, 1), "to_min": round(now, 1), "http": book.window(book_at), "ws_failures": sum(w.failures for w in ws), "cycles": k,
                                               **{m: {"first": rows[0][m], "last": rows[-1][m], "mean": round(sum(r[m] for r in rows) / len(rows), 1), "max": max(r[m] for r in rows)}
                                                  for m in ("private_mb", "rss_mb", "cpu", "threads", "handles") if rows}})
                    at, book_at = now, book.mark()
                res.update(wall_clock_s=round(time.time() - t0, 1), cycles=k)
                Path(a.out).write_text(json.dumps({**res, "partial": True, "monitor": mon.summary(120)}, indent=1), encoding="utf-8")
            res["wall_clock_s"] = round(time.time() - t0, 1)
            halt.set()
            sess = c.get("/recording/workspace").json()
            jobs, until = [], time.time() + 120                      # the last dataset job may still be running: it gets time to finish, and is counted either way
            while time.time() < until:
                jobs = c.get("/simulation/jobs").json().get("jobs", [])
                if not any(j["status"] in ("RUNNING", "QUEUED") for j in jobs):
                    break
                time.sleep(1)
        for t in ws:
            t.halt.set()
        mon.halt.set()
        mon.join(10)
        res["process_alive_at_end"] = be.proc.poll() is None
        res["monitor"] = mon.summary(min(180.0, a.minutes * 60 / 4))
        res["samples"] = mon.rows[:: max(1, len(mon.rows) // 240)]
        res["http"] = book.summary()
        res["websocket"] = [{"name": w.name, "connects": w.connects, "messages": w.messages, "failures": w.failures, "last_error": w.last_error} for w in ws]
        rec = stats.pop("recordings")
        res["workload"] = {**stats, "virtual_s": round(stats["virtual_s"], 1), "recordings_started": len(rec), "recordings_distinct": len(set(rec)),
                           "recordings_on_disk": len(list((state / "sessions").glob("*/session.json"))), "sessions_listed": len(sess.get("sessions", [])) if isinstance(sess, dict) else None}
        res["jobs"] = {s: sum(1 for j in jobs if j["status"] == s) for s in {j["status"] for j in jobs}}
        lines = [json.loads(x) for x in (state / "internals.jsonl").read_text(encoding="utf-8").splitlines()]
        res["internals"] = {"thread_names_last": lines[-1]["thread_names"], "threads_max": max(x["threads"] for x in lines), "rec_queue_max": max(x["rec_queue"] for x in lines if isinstance(x["rec_queue"], int)),
                            "ws_clients_max": max(x["ws_clients"] for x in lines), "clock_errors": sorted({str(x["clock"].get("error")) for x in lines if isinstance(x["clock"], dict)})}
        res["shutdown"] = be.stop()
        res["recordings"] = recording_integrity(state / "sessions", rec)
        log = (state / "backend.log").read_text(encoding="utf-8", errors="replace")
        res["log"] = {"bytes": len(log), "tracebacks": log.count("Traceback (most recent call last)"), "tail": log[-1500:] if "Traceback" in log else ""}
        res["violations"] = be.violations()
        m = res["monitor"]
        res["passed"] = bool(res["process_alive_at_end"] and not res["violations"] and not res["log"]["tracebacks"] and res["http"]["unexpected"] == 0 and res["recordings"]["ok"] and not any(w.failures for w in ws) and not res["jobs"].get("FAILED") and m["max_sample_gap_s"] < 60
                             and not res["shutdown"].get("killed") and res["wall_clock_s"] >= a.minutes * 60)
    finally:
        halt.set()
        keep_awake(False)
        if be.proc and be.proc.poll() is None:
            be.kill()
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(json.dumps(res, indent=1), encoding="utf-8")
    if not a.keep_state:
        shutil.rmtree(state, ignore_errors=True)
    print(json.dumps({k: res.get(k) for k in ("passed", "wall_clock_s", "cycles", "workload", "recordings", "jobs", "shutdown", "violations")}, indent=1))
    return 0 if res.get("passed") else 1


if __name__ == "__main__":
    sys.exit(main())
