"""Phase 3 reliability: one clock thread, a failure of an old run never touches a new one, and no job is reported as finished when it was not."""
import threading
import time
from types import SimpleNamespace

import pytest

from torqva.intelligence import benchmark as B
from torqva.simulation.clock import SimClock


def test_concurrent_run_requests_start_exactly_one_clock_thread(monkeypatch):
    real = threading.Thread.start

    def slow_start(self):
        if self.name == "torqva-sim-clock":
            time.sleep(0.05)                                 # the window between "no thread yet" and "started" that two requests can both see
        real(self)

    monkeypatch.setattr(threading.Thread, "start", slow_start)
    before = set(threading.enumerate())                      # another test's application may still have its own clock thread
    c = SimClock(lambda n: n, tick_s=0.01)
    c.attach()
    ts = [threading.Thread(target=c.run, args=(1.0,)) for _ in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(10)
    alive = [t for t in threading.enumerate() if t.name == "torqva-sim-clock" and t not in before]
    c.shutdown()
    assert len(alive) == 1


def test_a_failure_of_a_replaced_run_never_pauses_the_new_one():
    now = [0.0]
    box = {}

    def step(n, generation=None):
        c = box["c"]
        c.attach()                                           # a new run is loaded and started while the old tick is still inside its step
        c.run(1.0)
        raise ValueError("the old run failed")

    c = box["c"] = SimClock(step, time_fn=lambda: now[0], autostart_thread=False, pass_generation=True)
    c.attach()
    c.run(1.0)
    now[0] = 2.0
    c.tick()
    assert c.state == c.RUNNING and c.error is None


@pytest.fixture
def eng(tmp_path):
    d = SimpleNamespace(sessions_dir=tmp_path, wall=time.time, registry=None, service=SimpleNamespace(orch=None, bridge=None), anomaly=None, prediction=None, continuous=None)
    return B.PerformanceEvaluationEngine(d, store_path=tmp_path / "b.json")


def _suite(e, monkeypatch, fn):
    sid = "anomaly_vs_thresholds"
    monkeypatch.setattr(e, "_anomaly", fn)
    return sid


def test_a_run_cancelled_during_its_only_suite_is_cancelled_not_completed(eng, monkeypatch):
    entered = threading.Event()

    def partial(mode, seed, tmp, ev, cache):
        entered.set()
        ev.wait(10)
        return {"metric": "from half of the scenarios"}

    sid = _suite(eng, monkeypatch, partial)
    rid = eng.start("SIMULATION", "tester", [sid])["id"]
    assert entered.wait(5)
    r = eng.cancel(rid, "tester")
    assert r["status"] == "CANCELLED" and r["results"][sid]["status"] == "CANCELLED"


def test_a_run_whose_every_suite_failed_is_failed(eng, monkeypatch):
    sid = _suite(eng, monkeypatch, lambda *a: (_ for _ in ()).throw(ValueError("broken")))
    r = eng.start("SIMULATION", "tester", [sid], wait=True)
    assert r["status"] == "FAILED" and "1 of 1" in r["error"]


def test_finished_runs_leave_no_thread_or_event_and_the_list_is_bounded(eng, monkeypatch):
    monkeypatch.setattr(B, "MAX_RUNS", 5)
    sid = _suite(eng, monkeypatch, lambda *a: {"metric": 1})
    for _ in range(8):
        eng.start("SIMULATION", "tester", [sid], wait=True)
    assert len(eng.runs) <= 6 and len(eng._threads) <= 1 and len(eng._cancel) <= 1


def test_the_time_reported_after_a_pause_is_final():
    """A tick may owe several windows. A pause ends that batch at the next window and returns only when the window in progress is counted (Phase 5: the clock
    reported PAUSED at t = 13 s and still moved to 14 s, seen on a busy machine)."""
    now, stepped, entered, release = [0.0], [], threading.Event(), threading.Event()

    def step(n):
        entered.set()
        assert release.wait(20)
        stepped.append(n)
        return n
    c = SimClock(step, time_fn=lambda: now[0], autostart_thread=False)
    c.attach()
    c.run(10)
    now[0] = 0.5                                             # five windows are due
    ticker = threading.Thread(target=c.tick)
    ticker.start()
    assert entered.wait(20)
    seen = []
    pauser = threading.Thread(target=lambda: (c.pause(), seen.append((c.status()["steps_total"], sum(stepped)))))
    pauser.start()
    while c.status()["state"] != "PAUSED":                   # the request is in; the first window is still being computed
        time.sleep(0.001)
    release.set()
    pauser.join(20)
    ticker.join(20)
    assert seen == [(1, 1)] and sum(stepped) == 1 == c.status()["steps_total"] and c.status()["state"] == "PAUSED"


def test_a_full_job_queue_is_a_clear_refusal_not_a_server_error(tmp_path):
    from torqva.service import SimulationService
    svc = SimulationService(store=":memory:")
    gate, running = threading.Event(), threading.Event()
    try:
        svc.jobs.submit("dataset", lambda cancel, progress: (running.set(), gate.wait(20)))
        assert running.wait(10)                              # it has left the queue, so exactly the 20 queue places remain
        for _ in range(20):
            svc.jobs.submit("dataset", lambda cancel, progress: gate.wait(20))
        with pytest.raises(ValueError, match="queued"):
            for _ in range(3):
                svc.submit_job("sweep", {"base": {}, "param": "load_torque_nm", "values": [0.0]}, "tester")
    finally:
        gate.set()
        svc.jobs.shutdown()


def test_reset_replays_the_run_that_is_loaded_when_two_starts_overlap(monkeypatch):
    from torqva.service import SimulationService
    svc = SimulationService(store=":memory:")
    svc._models_for("bench_12v")
    real, waiting = svc.lock, threading.Event()

    class SlowForA:
        def __enter__(self):
            if threading.current_thread().name == "A":
                waiting.set()
                time.sleep(0.5)                              # A waits for the service lock; B starts its run meanwhile
            return real.__enter__()

        def __exit__(self, *a):
            return real.__exit__(*a)

    svc.lock = SlowForA()
    kw = {"params_override": {"bus_voltage_mode": "bench_12v"}}
    a = threading.Thread(target=lambda: svc.start(None, 0.5, None, 1, 900.0, 40, **kw), name="A")
    a.start()
    waiting.wait(60)
    svc.start(None, 0.5, None, 2, 1500.0, 40, **kw)
    a.join(60)
    loaded = svc.scenario["seed"]
    svc.clock_command("reset")
    svc.clock.shutdown()
    assert loaded == 1 and svc.scenario["seed"] == loaded


def test_a_wrong_dataset_spec_is_refused_at_submission_and_never_becomes_a_job():
    from torqva.service import SimulationService
    svc = SimulationService(store=":memory:")
    try:
        for bad in ({"name": "x", "seed": 1}, {"n_experiments": 0}, {"duration_s": 1}, []):
            with pytest.raises(ValueError):
                svc.submit_job("dataset", bad, "tester")
        assert svc.jobs.list() == []
    finally:
        svc.jobs.shutdown()


def test_only_the_abandoned_work_of_a_killed_generation_is_removed(tmp_path):
    import os
    from torqva.simulation import datasets as ds
    old = time.time() - 2 * ds.ABANDONED_AFTER_S

    def folder(name, age):
        d = tmp_path / name
        d.mkdir()
        (d / "telemetry.csv").write_text("x", encoding="utf-8")
        for p in (d / "telemetry.csv", d):
            os.utime(p, (age, age))
        return d

    dead = folder(".tmp_simds_d742675576cf_999999_1", old)
    keep = [folder(".tmp_simds_d742675576cf_999999_2", time.time()),             # another process may still be writing it
            folder(f".tmp_simds_d742675576cf_{os.getpid()}_3", old),             # this process
            folder("simds_d742675576cf", old), folder(".tmp_notes", old), folder("my_data", old)]
    man = ds.generate_dataset(ds.DatasetSpec.from_dict({"n_experiments": 5, "duration_s": 60}), tmp_path)
    assert not dead.exists() and all(k.exists() for k in keep) and (tmp_path / man["id"] / "manifest.json").is_file()
