"""Reliability probe for the live SimulationService / SimClock / JobManager. SIMULATED only: no port, no motor, no device bridge call.

Measures (prints one JSON document):
  resets      50 scenario load+step+reset cycles: traced memory, process RSS and threading.active_count() after warm-up and after every 10 cycles
  templates   all 13 templates loaded back-to-back and stepped
  release     traced memory of one run before and after a reset
  rates       window hashes of one scenario at 1x (first windows), 10x, 50x and maximum through the real clock thread, single-stepped, and headless
  jobs        a dataset job cancelled mid-run: cancel latency, thread counts, files left behind; a queued job cancelled before it starts

State never reaches backend/data: the tests' conftest isolation is imported as a module (PYTEST_CURRENT_TEST is set) and the datasets go to a temp dir.
Run from backend/:  PYTHONUTF8=1 PYTHONPATH=. python ../scripts/simulation/reliability_probe.py [--skip jobs,rates]
"""
from __future__ import annotations

import gc
import importlib.util
import json
import os
import sys
import tempfile
import threading
import time
import tracemalloc
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2] / "backend"
sys.path.insert(0, str(BACKEND))
os.environ["PYTEST_CURRENT_TEST"] = "reliability_probe"
os.environ["TORQVA_SIM_DATASETS_DIR"] = tempfile.mkdtemp(prefix="torqva-rel-simds-")
_spec = importlib.util.spec_from_file_location("torqva_conftest_env", BACKEND / "tests" / "conftest.py")
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)                      # the suite's import-time isolation (temp state files, no autoconnect, no Copilot)

import psutil                                       # noqa: E402

from torqva.analysis.lab import window_hash         # noqa: E402
from torqva.service import SimulationService        # noqa: E402
from torqva.simulation.clock import SimClock        # noqa: E402
from torqva.simulation.experiments import TEMPLATES, run_scenario  # noqa: E402
from torqva.simulation.sim import ENGINE_VERSION    # noqa: E402

PROC = psutil.Process()


def mb(x: float) -> float:
    return round(x / 2 ** 20, 3)


def snap(tag: str) -> dict:
    gc.collect()
    return {"tag": tag, "traced_mb": mb(tracemalloc.get_traced_memory()[0]), "rss_mb": mb(PROC.memory_info().rss), "threads": threading.active_count()}


def short(tid: str, duration: int) -> dict:
    sc = {**dict(TEMPLATES[tid]), "duration_s": duration}
    sc["stages"] = [s for s in sc.get("stages", []) if s.get("at_s", 0) < duration]
    sc["faults"] = [f for f in sc.get("faults", []) if f.get("start_s", 0) < duration]
    return sc


def main() -> None:
    skip = set((sys.argv[sys.argv.index("--skip") + 1] if "--skip" in sys.argv else "").split(","))
    svc = SimulationService()
    calls: list = []
    svc.bridge.request_command = lambda *a, **k: calls.append(1)
    out: dict = {"engine_version": ENGINE_VERSION, "python": sys.version.split()[0], "cpu_count": os.cpu_count(),
                 "on_battery": (lambda b: None if b is None else (not b.power_plugged))(getattr(psutil, "sensors_battery", lambda: None)())}
    tracemalloc.start()
    # ------------------------------------------------------------------ resets
    if "resets" not in skip:
        sc = short("healthy_baseline", 300)
        svc.load_scenario(sc)
        for _ in range(5):                                      # warm-up: models, caches, first reset
            svc.step(30)
            svc.clock_command("reset")
        base = snap("after 5 warm-up cycles")
        rows = [base]
        t0 = time.perf_counter()
        for k in range(1, 51):
            svc.step(30)
            svc.clock_command("reset")
            assert len(svc.orch.buf) == 0
            if k % 10 == 0:
                rows.append(snap(f"after {k} cycles"))
        out["resets"] = {"cycles": 50, "windows_per_cycle": 30, "wall_s": round(time.perf_counter() - t0, 2), "snapshots": rows,
                         "traced_growth_mb": round(rows[-1]["traced_mb"] - base["traced_mb"], 3), "rss_growth_mb": round(rows[-1]["rss_mb"] - base["rss_mb"], 2),
                         "thread_delta": rows[-1]["threads"] - base["threads"]}
    # ------------------------------------------------------------------ templates
    if "templates" not in skip:
        rows, t_all = [], time.perf_counter()
        th0 = threading.active_count()
        for tid in TEMPLATES:
            t0 = time.perf_counter()
            svc.load_scenario(TEMPLATES[tid])
            n = svc.step(30)
            st = svc.clock_status()
            rows.append({"template": tid, "stepped": n, "buf": len(svc.orch.buf), "t": st["t"], "state": st["state"], "error": st["error"],
                         "wall_s": round(time.perf_counter() - t0, 3), "traced_mb": mb(tracemalloc.get_traced_memory()[0])})
        out["templates"] = {"count": len(rows), "rows": rows, "wall_s": round(time.perf_counter() - t_all, 2), "thread_delta": threading.active_count() - th0}
    # ------------------------------------------------------------------ memory released after reset
    if "release" not in skip:
        svc.load_scenario(short("healthy_baseline", 3600))
        gc.collect()
        b0 = tracemalloc.get_traced_memory()[0]
        svc.step(600)
        svc.step(600)
        gc.collect()
        b1 = tracemalloc.get_traced_memory()[0]
        rss1 = PROC.memory_info().rss
        svc.clock_command("reset")
        gc.collect()
        b2 = tracemalloc.get_traced_memory()[0]
        out["release"] = {"windows": 1200, "traced_mb_before_run": mb(b0), "traced_mb_after_1200_windows": mb(b1), "traced_mb_after_reset": mb(b2),
                          "kb_per_window": round((b1 - b0) / 1200 / 1024, 2), "fraction_released": round(1 - (b2 - b0) / max(b1 - b0, 1), 4), "rss_after_run_mb": mb(rss1),
                          "rss_after_reset_mb": mb(PROC.memory_info().rss)}
    tracemalloc.stop()
    # ------------------------------------------------------------------ rates
    if "rates" not in skip:
        sc = short("rotor_imbalance", 40)

        def live(mode: str):
            svc.load_scenario(sc)
            if mode == "step":
                while svc.clock.step(1):
                    pass
            elif mode == "burst":
                while svc.clock.step(7):
                    pass
            elif mode == "1":                                   # real time: stop after 6 virtual seconds, compare with the same prefix of the others
                svc.clock.run(1.0)
                t0 = time.monotonic()
                while len(svc.orch.buf) < 6 and time.monotonic() - t0 < 20:
                    time.sleep(0.05)
                svc.clock.pause()
            else:
                svc.clock.run(float(mode))
                t0 = time.monotonic()
                while svc.clock.status()["state"] == "RUNNING" and time.monotonic() - t0 < 60:
                    time.sleep(0.02)
            return list(svc.orch.buf)

        res = {}
        t0 = time.perf_counter()
        for m in ("step", "burst", "10", "50", "0", "1"):
            ws = live(m)
            res[m] = {"windows": len(ws), "hash": window_hash(ws), "hash_first_6": window_hash(ws[:6]), "wall_s": round(time.perf_counter() - t0, 2)}
            t0 = time.perf_counter()
        head = run_scenario(sc)
        out["rates"] = {"live": res, "headless_rpm_vib_housing_match_live_burst":
                        all(round(w.rpm, 6) == round(r["rpm"], 6) and round(w.vib_rms, 6) == round(r["vib_rms"], 6) and round(w.housing, 6) == round(r["housing"], 6)
                            for w, r in zip(live("burst"), head["windows"]))}
    # ------------------------------------------------------------------ jobs
    if "jobs" not in skip:
        before = {t.name for t in threading.enumerate()}
        th0 = threading.active_count()
        spec = {"n_experiments": 60, "duration_s": 300, "base_seed": 91}
        jid = svc.submit_job("dataset", spec, "probe")["job_id"]
        queued = svc.submit_job("dataset", {**spec, "base_seed": 92}, "probe")["job_id"]
        t0 = time.monotonic()
        while svc.jobs.get(jid)["progress"] < 0.03 and time.monotonic() - t0 < 60:
            time.sleep(0.05)
        th_running = threading.active_count()
        prog_at_cancel = svc.jobs.get(jid)["progress"]
        c0 = time.monotonic()
        svc.jobs.cancel(queued)
        svc.jobs.cancel(jid)
        fin = svc.jobs.wait(jid, timeout=30)
        cancel_latency = time.monotonic() - c0
        qfin = svc.jobs.get(queued)
        root = svc.sim_datasets_dir
        left = sorted(p.name for p in Path(root).iterdir()) if Path(root).exists() else []
        th_after_cancel = threading.active_count()
        svc.jobs.shutdown()
        t0 = time.monotonic()
        while any(t.name.startswith("sim-job-") and t.is_alive() for t in threading.enumerate()) and time.monotonic() - t0 < 5:
            time.sleep(0.05)
        out["jobs"] = {"threads_before": th0, "threads_while_running": th_running, "threads_after_cancel": th_after_cancel, "threads_after_manager_shutdown": threading.active_count(),
                       "progress_at_cancel": prog_at_cancel, "cancel_to_finished_s": round(cancel_latency, 3), "status": fin["status"], "queued_job_status": qfin["status"],
                       "files_left_in_dataset_dir": left, "new_threads_still_alive": sorted({t.name for t in threading.enumerate()} - before)}
    svc.clock.shutdown()
    out["clock_thread_alive_after_shutdown"] = any(t.name == "torqva-sim-clock" and t.is_alive() for t in threading.enumerate())
    out["bridge_calls"] = len(calls)
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
