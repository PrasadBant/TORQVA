"""Test support: a stand-in for the bench_12v engine built on the COMPAT MotorSim, so dataset / evaluation logic is tested fast and independent of
the physics engine. It produces rows through the real `window_row` / `ground_truth_row`, so the file formats under test are the real ones.
Engine behaviour itself is tested in test_torqva_sim_experiments.py against the real engine."""
from __future__ import annotations

import contextlib
import hashlib
import json

from torqva.models.schemas import Hypothesis
from torqva.simulation import experiments as ex
from torqva.simulation.sim import MotorSim


class _CompatSim(MotorSim):
    """Compat MotorSim with the one bench-only method the evaluator calls on a fresh engine: a sensor fault becomes the compat SENSOR_FAULT."""

    def add_fault(self, spec):
        self.inject(Hypothesis.SENSOR_FAULT, spec.severity)
        return "f0"


def fake_new_engine(seed: int = 0, params=None):
    return _CompatSim(seed)


def fake_run_scenario(d, *, cancel=None, progress=None, keep_samples=False, sink=None, params=None):
    sc = ex.validate_scenario(d)
    sim = MotorSim(sc["seed"])
    rpm = next((s["rpm"] for s in sc["stages"] if s.get("command") == "SET_SPEED"), 0.0)
    sim.set_setpoint(rpm)
    windows, gts = [], []
    h = hashlib.sha256()
    cancelled = False
    steps = 0
    for k in range(sc["duration_s"]):
        if cancel is not None and cancel.is_set():
            cancelled = True
            break
        t = float(k)
        active, inject = [], None
        for i, f in enumerate(sc["faults"]):
            end = f["start_s"] + f["duration_s"] if f.get("duration_s") else 1e18
            if f["start_s"] <= t < end:
                hyp = ex.kind_hypothesis(f["kind"])
                active.append({"id": f"f{i}", "kind": f["kind"], "level": f["severity"], "hypothesis": hyp})
                if hyp and ex.kind_layer(f["kind"]) != "link":
                    inject = (Hypothesis(hyp), f["severity"])
        sim.inject(*inject) if inject else sim.inject(None)
        w = sim.step(1.0)
        steps += 1
        row = ex.window_row(w)
        grow = ex.ground_truth_row({"t": w.t, "true_rpm": w.rpm, "active_faults": active}, w.t, steps)
        h.update(json.dumps(row, sort_keys=True).encode())
        if sink is not None:
            sink(row, grow)
        else:
            windows.append(row)
            gts.append(grow)
        if progress and steps % 50 == 0:
            progress(steps / sc["duration_s"], "fake")
    return {"cancelled": cancelled, "n_windows_expected": steps, "n_windows_delivered": steps, "scenario_hash": ex.scenario_hash(sc), "virtual_s": steps,
            "window_hash": h.hexdigest(), "windows": windows, "ground_truth": gts}


@contextlib.contextmanager
def fake_engine():
    """Patch the experiments module to use the compat stand-in (also covers fit_engine_models, which calls ex.new_engine)."""
    saved = (ex.run_scenario, ex.new_engine)
    ex.run_scenario, ex.new_engine = fake_run_scenario, fake_new_engine
    try:
        yield
    finally:
        ex.run_scenario, ex.new_engine = saved


class StubPredictor:
    """Persistence forecaster with the InterventionPredictor surface the evaluator uses."""
    calibrated = False
    thermal = None

    def __init__(self):
        self.calls = []

    def predict(self, post, st, action, target_rpm=0.0, H=120):
        import numpy as np
        from types import SimpleNamespace
        self.calls.append((type(post).__name__, type(st).__name__, action))
        vals = {"rpm": st.rpm, "vib_rms": st.vib_rms, "current": st.current, "housing": st.housing}
        mean = {k: np.full(H, v) for k, v in vals.items()}
        return SimpleNamespace(mean=mean, lo={k: mean[k] - 1.0 for k in mean}, hi={k: mean[k] + 1.0 for k in mean}, status="supported")

    def calibrate(self, cases):
        self.calibrated = True
