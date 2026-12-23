"""Central virtual clock for Simulation mode (SIMULATED only; it never touches hardware).

Virtual time advances in whole simulation windows (1 s each) through a caller-supplied ``step_fn(n) -> windows_run``. The clock decides only
HOW MANY windows to run per wall-clock interval; the windows themselves do not depend on the rate, so a run at 1x, at 10x, single-stepped or
headless produces the same data for the same seed and scenario (tested).

States: IDLE (no simulation loaded), PAUSED, RUNNING. Rate 0 means "as fast as the machine allows" (bounded per tick so a STOP or a state read is
never queued behind a long burst). The achieved rate is measured over a sliding wall-clock window and reported next to the requested rate; when the
machine cannot keep up the clock drops the debt instead of bursting later, and says so (``lagging``).
"""
from __future__ import annotations

import threading
import time
from collections import deque
from typing import Any, Callable, Deque, Dict, Optional, Tuple

RATES = (1.0, 2.0, 5.0, 10.0, 20.0, 50.0, 0.0)      # 0.0 = maximum


class SimClock:
    IDLE, PAUSED, RUNNING = "IDLE", "PAUSED", "RUNNING"

    def __init__(self, step_fn: Callable[[int], int], *, tick_s: float = 0.05, max_burst_wall_s: float = 0.04,
                 max_debt_s: float = 2.0, time_fn: Callable[[], float] = time.monotonic, autostart_thread: bool = True,
                 pass_generation: bool = False):
        self._step_fn = step_fn
        # Each attach()/detach() starts a new run generation. With pass_generation the clock calls step_fn(n, generation=g), and the owner refuses to
        # step when g is no longer current: a tick that computed its `due` for the previous run can then never advance a newly loaded one.
        self._pass_gen = bool(pass_generation)
        self.generation = 0
        self._tick = float(tick_s)
        self._burst_wall = float(max_burst_wall_s)      # wall time one tick may spend stepping at rate 0 (keeps the lock available)
        self._max_debt = float(max_debt_s)              # seconds of wall time behind schedule before the debt is dropped
        self._now = time_fn
        self._autostart = autostart_thread
        self._lock = threading.Lock()
        self._thread_mu = threading.Lock()
        self._batch_mu = threading.Lock()               # held by a tick while it steps, so pause() can wait for the window in progress
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.state = self.IDLE
        self.rate = 5.0
        self.steps_total = 0
        self.error: Optional[str] = None
        self.lagging = False
        self._anchor_wall = 0.0
        self._anchor_steps = 0
        self._samples: Deque[Tuple[float, int]] = deque(maxlen=200)

    # ------------------------------------------------------------------ control
    def attach(self) -> None:
        """A simulation was (re)loaded: virtual time restarts, the clock waits paused."""
        with self._lock:
            self.generation += 1
            self.state = self.PAUSED
            self.steps_total = 0
            self.error = None
            self.lagging = False
            self._samples.clear()

    def detach(self) -> None:
        with self._lock:
            self.generation += 1
            self.state = self.IDLE
            self._samples.clear()

    def run(self, rate: Optional[float] = None) -> None:
        with self._lock:
            if self.state == self.IDLE:
                raise RuntimeError("no simulation loaded")
            if rate is not None:
                self.rate = self._valid_rate(rate)
            self.state = self.RUNNING
            self.error = None
            self.lagging = False
            self._reanchor()
        self._ensure_thread()
        self._wake.set()

    def pause(self) -> None:
        """Stop virtual time. Returns after the window in progress is finished and counted (the batch of a tick ends at the next window), so the time
        reported after a pause is final. The wait is bounded: a caller that holds the lock the step needs gets its pause without it."""
        with self._lock:
            if self.state == self.RUNNING:
                self.state = self.PAUSED
                self._samples.clear()
        if self._batch_mu.acquire(timeout=2.0):
            self._batch_mu.release()

    def set_rate(self, rate: float) -> None:
        with self._lock:
            self.rate = self._valid_rate(rate)
            self._reanchor()
        self._wake.set()

    def step(self, n: int = 1) -> int:
        """Single-step (paused or idle-safe): runs ``n`` windows synchronously and counts them."""
        if self.state == self.IDLE:
            raise RuntimeError("no simulation loaded")
        gen = self.generation
        done = self._call(max(0, int(n)), gen)
        with self._lock:
            if gen != self.generation:
                return done                           # a reload happened meanwhile: its counter starts at zero
            self.steps_total += done
            if self.state == self.RUNNING:
                self._anchor_steps += done            # a manual step while running must not make the clock skip ahead to "catch up"
        return done

    def shutdown(self) -> None:
        self._stop.set()
        self._wake.set()
        t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=2.0)

    # ------------------------------------------------------------------ status
    def achieved_rate(self) -> Optional[float]:
        with self._lock:
            return self._achieved_locked()

    def status(self) -> Dict[str, Any]:
        with self._lock:
            return {"state": self.state, "rate": self.rate, "rate_label": "max" if self.rate == 0 else f"{self.rate:g}x",
                    "achieved_rate": self._achieved_locked(), "steps_total": self.steps_total, "lagging": self.lagging,
                    "error": self.error, "rates": list(RATES), "window_s": 1.0, "provenance": "SIMULATED"}

    # ------------------------------------------------------------------ internals
    @staticmethod
    def _valid_rate(rate: float) -> float:
        r = float(rate)
        if r != r or r < 0 or r > 1000:
            raise ValueError("rate must be 0 (maximum) or between 0 and 1000")
        return r

    def _reanchor(self) -> None:
        self._anchor_wall = self._now()
        self._anchor_steps = self.steps_total
        self._samples.clear()
        self._samples.append((self._anchor_wall, self.steps_total))

    def _achieved_locked(self) -> Optional[float]:
        if self.state != self.RUNNING or len(self._samples) < 2:
            return None
        now = self._samples[-1][0]
        old = next((s for s in self._samples if now - s[0] <= 3.0), self._samples[0])
        dt = now - old[0]
        return None if dt < 0.2 else (self._samples[-1][1] - old[1]) / dt

    def _ensure_thread(self) -> None:
        if not self._autostart:
            return
        with self._thread_mu:                                          # two run requests at once must not start two clocks: each would step the same run
            if self._thread is None or not self._thread.is_alive():
                self._stop.clear()
                self._thread = threading.Thread(target=self._loop, name="torqva-sim-clock", daemon=True)
                self._thread.start()

    def _loop(self) -> None:
        while not self._stop.is_set():
            if self.state != self.RUNNING:
                self._wake.wait(0.5)
                self._wake.clear()
                continue
            self.tick()
            self._stop.wait(self._tick)

    def _call(self, n: int, gen: int) -> int:
        return int(self._step_fn(n, generation=gen) if self._pass_gen else self._step_fn(n))

    def tick(self) -> int:
        """One scheduling decision (the background thread calls this; tests call it directly with a fake time source)."""
        with self._batch_mu:
            return self._tick_once()

    def _tick_once(self) -> int:
        with self._lock:
            if self.state != self.RUNNING:
                return 0
            gen = self.generation
            rate = self.rate
            now = self._now()
            if rate > 0:
                due = int((now - self._anchor_wall) * rate) - (self.steps_total - self._anchor_steps)
                if due > max(1, int(self._max_debt * rate)):          # the machine fell behind: drop the debt, never burst later
                    self.lagging = True
                    self._anchor_wall = now - 1.0 / rate
                    self._anchor_steps = self.steps_total
                    due = 1
            else:
                due = -1                                              # maximum rate: as many as fit in the tick budget
        if due == 0:
            return 0
        done, dry = 0, False
        t0 = self._now()
        try:
            if due > 0:
                while done < due and self.state == self.RUNNING:      # window by window: a pause ends the batch here
                    k = self._call(1, gen)
                    done += k
                    if k == 0:
                        dry = done == 0
                        break
            else:
                while self._now() - t0 < self._burst_wall and self.state == self.RUNNING:
                    k = self._call(1, gen)
                    done += k
                    if k == 0:
                        dry = done == 0
                        break
        except Exception as exc:                                      # a failing step pauses the clock and says why; it never kills the thread
            with self._lock:
                if gen == self.generation:                            # a run that was replaced during this tick cannot pause the new one
                    self.state = self.PAUSED
                    self.error = f"{type(exc).__name__}: {exc}"
            return done
        with self._lock:
            if gen != self.generation:
                return done                                           # the run was reloaded during this tick: nothing to count against the new one
            self.steps_total += done
            self._samples.append((self._now(), self.steps_total))
            if dry and self.state == self.RUNNING:
                self.state = self.PAUSED                              # nothing could run (simulation unloaded underneath)
        return done
