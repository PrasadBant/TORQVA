"""SimClock (backend/torqva/simulation/clock.py): virtual time advances in whole windows; the rate only decides how many per wall interval.

Driven with a fake time source and direct tick() calls (no thread, no sleeping), so these tests are exact and fast.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from torqva.simulation.clock import SimClock


class FakeTime:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def make(rate=None, **kw):
    ft = FakeTime()
    ran = []

    def step(n):
        ran.append(n)
        return n

    c = SimClock(step, time_fn=ft, autostart_thread=False, **kw)
    return c, ft, ran


def test_idle_clock_refuses_to_run_or_step():
    c, ft, ran = make()
    assert c.status()["state"] == "IDLE"
    with pytest.raises(RuntimeError):
        c.run(1)
    with pytest.raises(RuntimeError):
        c.step(1)
    assert ran == []


def test_rate_decides_how_many_windows_run_per_wall_second():
    for rate in (1.0, 2.0, 5.0, 10.0, 50.0):
        c, ft, ran = make()
        c.attach()
        c.run(rate)
        for _ in range(40):                  # 4 s of wall time in 0.1 s ticks
            ft.t += 0.1
            c.tick()
        assert c.steps_total == pytest.approx(4 * rate, abs=1), rate
        assert c.status()["achieved_rate"] == pytest.approx(rate, rel=0.15), rate


def test_pause_stops_time_and_resume_does_not_catch_up():
    c, ft, ran = make()
    c.attach()
    c.run(10)
    for _ in range(10):
        ft.t += 0.1
        c.tick()
    n = c.steps_total
    c.pause()
    ft.t += 60.0                             # a long pause
    assert c.tick() == 0 and c.steps_total == n
    c.run()
    ft.t += 0.1
    c.tick()
    assert c.steps_total - n <= 1            # no burst for the paused minute


def test_single_step_counts_and_does_not_shift_the_running_schedule():
    c, ft, ran = make()
    c.attach()
    assert c.step(3) == 3 and c.steps_total == 3
    c.run(1)
    c.step(5)                                # a manual step while running
    ft.t += 2.0
    c.tick()
    assert c.steps_total == 3 + 5 + 2        # the clock did not skip 5 s ahead nor lose 5


def test_a_machine_that_cannot_keep_up_drops_the_debt_and_says_so():
    c, ft, ran = make(max_debt_s=2.0)
    c.attach()
    c.run(10)
    ft.t += 30.0                             # the host stalled for 30 s
    c.tick()
    assert ran[-1] <= 20                     # never a 300-window burst
    assert c.status()["lagging"] is True


def test_maximum_rate_is_bounded_per_tick():
    ft = FakeTime()
    calls = []

    def step(n):
        calls.append(n)
        ft.t += 0.01                         # each window costs 10 ms of wall time
        return n

    c = SimClock(step, time_fn=ft, autostart_thread=False, max_burst_wall_s=0.05)
    c.attach()
    c.run(0)
    done = c.tick()
    assert 1 <= done <= 6                    # the tick yields after its wall budget so STOP and reads are never starved


def test_a_failing_step_pauses_the_clock_with_the_reason():
    ft = FakeTime()

    def step(n):
        raise ValueError("boom")

    c = SimClock(step, time_fn=ft, autostart_thread=False)
    c.attach()
    c.run(5)
    ft.t += 1.0
    c.tick()
    st = c.status()
    assert st["state"] == "PAUSED" and "boom" in st["error"]


def test_an_exhausted_run_pauses_itself():
    ft = FakeTime()
    c = SimClock(lambda n: 0, time_fn=ft, autostart_thread=False)
    c.attach()
    c.run(5)
    ft.t += 1.0
    c.tick()
    assert c.status()["state"] == "PAUSED"


def test_invalid_rates_are_refused():
    c, ft, ran = make()
    c.attach()
    for bad in (-1, float("nan"), 5000):
        with pytest.raises(ValueError):
            c.run(bad)


def test_attach_restarts_virtual_time():
    c, ft, ran = make()
    c.attach()
    c.step(7)
    c.attach()
    st = c.status()
    assert st["steps_total"] == 0 and st["state"] == "PAUSED"


def test_a_tick_scheduled_for_one_run_never_advances_or_counts_against_a_newly_loaded_run():
    # Found in the Phase 1 closure review: tick() computes `due` under its lock and steps outside it, so a load landing in between could let the clock
    # step the NEW run (paused) by the previous run's debt. The owner (SimulationService.step) refuses a stale generation under its own lock.
    ft = FakeTime()
    owner = {"gen": None, "stepped": 0}
    holder = {}

    def step(n, generation=None):
        holder["c"].attach()                          # a reload lands while this tick is in flight
        if generation != holder["c"].generation:
            return 0                                  # what the owner does: never spend the old run's time on the new one
        owner["stepped"] += n
        return n

    c = SimClock(step, time_fn=ft, autostart_thread=False, pass_generation=True)
    holder["c"] = c
    c.attach()
    c.run(10)
    ft.t += 1.0
    c.tick()
    st = c.status()
    assert owner["stepped"] == 0 and st["steps_total"] == 0 and st["state"] == "PAUSED"
