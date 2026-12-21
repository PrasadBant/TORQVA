"""Reliability of the live simulation stack (SimulationService + SimClock + JobManager), strictly SIMULATED.

Resets do not leak memory or threads, every template loads and steps back to back, pause / resume / single step behave as documented, batch jobs
cancel cleanly and their worker threads end, memory is released by a reset, and the clock rate never changes the data (1x, 10x, 50x, maximum,
single steps and the headless runner all produce the same windows). Measured numbers for these properties come from
`scripts/simulation/reliability_probe.py`; the bounds below leave a wide margin over what it measured, so they catch a leak, not noise.
Nothing here reaches the physical bridge (a recorder replaces `request_command`; the last test asserts it was never called).
"""
from __future__ import annotations

import gc
import sys
import threading
import time
import tracemalloc
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from torqva.analysis.lab import window_hash
from torqva.service import SimulationService
from torqva.simulation.clock import SimClock
from torqva.simulation.experiments import TEMPLATES, run_scenario


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    import os
    os.environ["TORQVA_SIM_DATASETS_DIR"] = str(tmp_path_factory.mktemp("relds"))
    svc = SimulationService()
    os.environ.pop("TORQVA_SIM_DATASETS_DIR", None)
    calls = []
    svc.bridge.request_command = lambda *a, **k: calls.append((a, k))      # any call would be an isolation breach
    yield svc, calls
    svc.clock.shutdown()


def _short(template_id: str, duration: int) -> dict:
    sc = {**dict(TEMPLATES[template_id]), "duration_s": duration}
    sc["stages"] = [s for s in sc.get("stages", []) if s.get("at_s", 0) < duration]
    sc["faults"] = [f for f in sc.get("faults", []) if f.get("start_s", 0) < duration]
    return sc


def _new_threads(before: set) -> list:
    """Threads alive now that did not exist in the `before` snapshot (idents). Other modules' daemon threads come and go; only new ones count."""
    return sorted(t.name for t in threading.enumerate() if t.ident not in before and t.is_alive())


def _wait(pred, timeout: float, what: str) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return
        time.sleep(0.02)
    raise AssertionError(f"timed out after {timeout} s waiting for {what}")


def _live(svc, sc, mode: str):
    """Run `sc` in the live service in one of several ways and return the windows it produced."""
    svc.load_scenario(sc)
    if mode == "step":
        while svc.clock.step(1):
            pass
    elif mode == "burst":
        while svc.clock.step(7):
            pass
    else:                                                   # the background clock thread at a rate (0 = maximum)
        svc.clock.run(float(mode))
        _wait(lambda: svc.clock.status()["state"] != "RUNNING", 60, f"the run at rate {mode} to finish")
    return list(svc.orch.buf)


# ---------------------------------------------------------------------------------------------------------------- resets
def test_fifty_reset_cycles_keep_traced_memory_and_threads_flat(env):
    svc, _ = env
    svc.load_scenario(_short("healthy_baseline", 300))
    for _ in range(5):                                      # warm-up: lazily built models, caches, the first reset
        svc.step(5)
        svc.clock_command("reset")
    gc.collect()
    before = {t.ident for t in threading.enumerate()}
    tracemalloc.start()
    try:
        for _ in range(2):                                  # let tracing see the steady-state allocation pattern first
            svc.step(5)
            svc.clock_command("reset")
        gc.collect()
        base = tracemalloc.get_traced_memory()[0]
        samples = []
        for k in range(1, 51):
            svc.step(5)
            st = svc.clock_command("reset")
            assert len(svc.orch.buf) == 0 and st["t"] == pytest.approx(0.0) and st["state"] == "PAUSED" and st["steps_total"] == 0
            if k % 10 == 0:
                gc.collect()
                samples.append(tracemalloc.get_traced_memory()[0])
    finally:
        tracemalloc.stop()
    assert _new_threads(before) == [], "a reset must not start a thread"
    growth = samples[-1] - base
    assert growth < 512 * 1024, f"traced memory grew by {growth / 1024:.0f} KiB over 50 resets (samples {samples})"
    assert max(samples) - min(samples) < 512 * 1024, f"traced memory is not flat across the 50 resets: {samples}"


def test_memory_of_a_run_is_released_by_a_reset(env):
    svc, _ = env
    svc.load_scenario(_short("healthy_baseline", 3600))
    gc.collect()
    tracemalloc.start()
    try:
        gc.collect()
        before = tracemalloc.get_traced_memory()[0]
        svc.step(600)
        gc.collect()
        grown = tracemalloc.get_traced_memory()[0]
        svc.clock_command("reset")
        gc.collect()
        after = tracemalloc.get_traced_memory()[0]
    finally:
        tracemalloc.stop()
    assert grown - before > 100 * 1024, "the run kept no history at all: this test would prove nothing"
    released = 1.0 - (after - before) / (grown - before)
    assert released > 0.9, f"a reset released only {released:.1%} of the run's memory ({before} -> {grown} -> {after} bytes)"


# ---------------------------------------------------------------------------------------------------------------- templates
def test_all_thirteen_templates_load_back_to_back_and_step(env):
    svc, _ = env
    assert len(TEMPLATES) == 13
    before = {t.ident for t in threading.enumerate()}
    for tid, tpl in TEMPLATES.items():
        svc.load_scenario(tpl)
        st = svc.clock_status()
        assert st["state"] == "PAUSED" and st["t"] == pytest.approx(0.0), tid
        assert svc.step(10) == 10, tid
        buf = list(svc.orch.buf)
        assert len(buf) == 10, tid
        assert [round(b.t - a.t, 6) for a, b in zip(buf, buf[1:])] == [1.0] * 9, f"{tid}: windows are not one second apart"
        st = svc.clock_status()
        assert st["error"] is None and st["t"] == pytest.approx(10.0), tid
        assert svc.scenario_spec["id"] == tpl["id"] and svc.scenario["template"] == tid, tid
    assert _new_threads(before) == []
    svc.clock_command("reset")


# ---------------------------------------------------------------------------------------------------------------- clock semantics
def test_pause_resume_and_single_step_semantics_through_the_clock_api(env):
    svc, _ = env
    svc.load_scenario(_short("healthy_baseline", 40))
    st = svc.clock_command("step", steps=3)
    assert st["state"] == "PAUSED" and st["t"] == pytest.approx(3.0) and st["steps_total"] == 3 and len(svc.orch.buf) == 3
    svc.clock_command("run", rate=20)
    _wait(lambda: svc.clock_status()["t"] >= 8.0, 15, "virtual time 8 s at 20x")
    st = svc.clock_command("pause")
    t_pause = st["t"]
    assert st["state"] == "PAUSED" and t_pause >= 8.0
    time.sleep(0.4)
    assert svc.clock_status()["t"] == t_pause, "time moved while paused"
    st = svc.clock_command("step", steps=1)
    assert st["state"] == "PAUSED" and st["t"] == pytest.approx(t_pause + 1.0)
    svc.clock_command("run", rate=20)
    _wait(lambda: svc.clock_status()["t"] >= t_pause + 6.0, 15, "resume to advance")
    st = svc.clock_command("pause")
    assert st["t"] >= t_pause + 6.0
    ts = [w.t for w in svc.orch.buf]
    assert [round(b - a, 6) for a, b in zip(ts, ts[1:])] == [1.0] * (len(ts) - 1), "pause/resume/step left a gap or a repeated window"
    assert len(ts) == int(st["t"]) == st["steps_total"]
    st = svc.clock_command("run", rate=1)                    # a single step while running pauses first and moves time by exactly the step count
    st = svc.clock_command("step", steps=2)
    assert st["state"] == "PAUSED"
    t_after = st["t"]
    time.sleep(0.3)
    assert svc.clock_status()["t"] == t_after
    st = svc.clock_command("step", steps=10_000)             # the API clamps a step request to 600 windows; the scenario's end clamps it further
    assert st["t"] <= 40.0
    st = svc.clock_command("reset")
    assert st["t"] == pytest.approx(0.0) and st["state"] == "PAUSED" and st["steps_total"] == 0 and len(svc.orch.buf) == 0


def test_a_run_at_maximum_rate_stops_itself_at_the_scenario_end_and_never_advances_beyond(env):
    svc, _ = env
    svc.load_scenario(_short("healthy_baseline", 25))
    svc.clock_command("run", rate=0)
    _wait(lambda: svc.clock_status()["state"] == "PAUSED", 30, "the run to end")
    st = svc.clock_status()
    assert st["t"] == pytest.approx(25.0) and st["error"] is None and len(svc.orch.buf) == 25
    st = svc.clock_command("step", steps=5)
    assert st["t"] == pytest.approx(25.0) and len(svc.orch.buf) == 25, "time moved past the scenario's duration"
    svc.clock_command("reset")


# ---------------------------------------------------------------------------------------------------------------- numerical consistency across rates
def test_window_hashes_are_identical_at_1x_10x_50x_maximum_stepped_and_headless(env):
    svc, _ = env
    sc = _short("rotor_imbalance", 30)
    ref_ws = _live(svc, sc, "step")
    assert len(ref_ws) == 30
    ref = window_hash(ref_ws)
    hashes = {m: window_hash(_live(svc, sc, m)) for m in ("burst", "10", "50", "0")}
    assert set(hashes.values()) == {ref}, hashes
    # 1x in real time: five virtual seconds are enough to compare (the same prefix of the reference run)
    svc.load_scenario(sc)
    svc.clock.run(1.0)
    _wait(lambda: len(svc.orch.buf) >= 5, 15, "five windows at 1x")
    svc.clock.pause()
    n = len(svc.orch.buf)
    assert window_hash(list(svc.orch.buf)) == window_hash(ref_ws[:n])
    # the scripted clock (fake time) at 1x, 10x and maximum: exact scheduling, no sleeping
    for rate in (1.0, 10.0, 0.0):
        svc.load_scenario(sc)
        now = [0.0]
        clk = SimClock(svc.step, time_fn=lambda: now[0], autostart_thread=False)
        clk.attach()
        clk.run(rate)
        for _ in range(400):
            now[0] += 1.0 / max(rate, 1.0) if rate else 0.05
            clk.tick()
            if clk.state != SimClock.RUNNING:
                break
        assert len(svc.orch.buf) == 30, (rate, len(svc.orch.buf))
        assert window_hash(list(svc.orch.buf)) == ref, f"scripted clock at rate {rate} changed the data"
    # headless: the same scenario through the scenario runner (values rounded as the runner rounds them)
    head = run_scenario(sc)["windows"]
    assert len(head) == len(ref_ws)
    for w, r in zip(ref_ws, head):
        assert round(w.rpm, 6) == round(r["rpm"], 6) and round(w.vib_rms, 6) == round(r["vib_rms"], 6)
        assert round(w.housing, 6) == round(r["housing"], 6) and round(w.current, 6) == round(r["current"], 6) and round(w.voltage, 6) == round(r["voltage"], 6)
    svc.clock_command("reset")


# ---------------------------------------------------------------------------------------------------------------- jobs and threads
def test_batch_job_cancellation_ends_the_work_and_the_worker_threads(tmp_path, monkeypatch):
    monkeypatch.setenv("TORQVA_SIM_DATASETS_DIR", str(tmp_path / "jobds"))
    svc = SimulationService()                               # its own job manager: shutting it down must not affect the shared service
    monkeypatch.delenv("TORQVA_SIM_DATASETS_DIR")
    svc.bridge.request_command = lambda *a, **k: pytest.fail("a job reached the device bridge")
    workers = lambda: [t for t in svc.jobs._threads if t.is_alive()]     # this service's own job workers, whatever other modules left running
    assert workers() == []
    try:
        big = {"n_experiments": 60, "duration_s": 300, "base_seed": 91}
        running = svc.submit_job("dataset", big, "reliability")["job_id"]
        queued = svc.submit_job("dataset", {**big, "base_seed": 92}, "reliability")["job_id"]
        _wait(lambda: svc.jobs.get(running)["progress"] > 0.0, 60, "the dataset job to report progress")
        assert len(workers()) == 1
        t0 = time.monotonic()
        assert svc.jobs.cancel(queued) and svc.jobs.cancel(running)
        fin = svc.jobs.wait(running, timeout=30)
        assert fin["status"] == "CANCELLED" and time.monotonic() - t0 < 10, fin["status"]
        q = svc.jobs.get(queued)
        assert q["status"] == "CANCELLED" and q["started"] is None, "a queued job that was cancelled must never start"
        assert [j for j in svc.jobs.list() if j["status"] in ("RUNNING", "QUEUED")] == []
        assert list(Path(svc.sim_datasets_dir).iterdir()) == [], "a cancelled dataset job left files behind"
        # a sweep is a different job path: cancel it while it runs
        sweep = svc.submit_job("sweep", {"base": "healthy_baseline", "parameter": "seed", "values": list(range(150)), "duration_s": 120}, "reliability")["job_id"]
        _wait(lambda: svc.jobs.get(sweep)["status"] == "RUNNING" and svc.jobs.get(sweep)["progress"] > 0.0, 60, "the sweep to run")
        assert svc.jobs.cancel(sweep)
        assert svc.jobs.wait(sweep, timeout=30)["status"] == "CANCELLED"
    finally:
        svc.jobs.shutdown()
        _wait(lambda: workers() == [], 10, "the job worker threads to end after shutdown")
        svc.clock.shutdown()
    assert workers() == []


def test_clock_shutdown_ends_the_clock_thread(tmp_path):
    svc = SimulationService()
    svc.bridge.request_command = lambda *a, **k: pytest.fail("the clock reached the device bridge")
    svc.load_scenario(_short("healthy_baseline", 30))
    svc.clock_command("run", rate=5)
    th = svc.clock._thread
    assert th is not None and th.is_alive()
    svc.clock.shutdown()
    _wait(lambda: not th.is_alive(), 5, "the clock thread to end")


def test_nothing_reached_the_physical_bridge(env):
    _, calls = env
    assert calls == []
