"""Edge AI sessions generated from the EXISTING advanced simulator (MotorSim), for a host-only simulation reference model.

MotorSim reports acoustic SUMMARIES (RMS, crest, three band shares, dominant frequency). `synth.window_from_sim` turns each summary into a raw
1024-sample window so the same feature pipeline and INT8 model architecture can run on it. The result is SIMULATED input end to end:

* nothing here changes MotorSim, its calibrated `compat_24v` behaviour or any legacy scenario;
* the simulator's hidden ground truth (fault, severity) only labels evaluation data; it is never a model input;
* a model trained here (ea-sim-*) is a host reference for Simulation mode only. It is never exported to firmware and never shown as a
  physical result.

Only imbalance, looseness and overload change the simulated sound. Cooling failure and supply-voltage faults are acoustically silent in the
simulator and are reported separately: an acoustic detector that stays quiet on them is behaving correctly, and they illustrate why the
platform fuses several sensors.
"""
from __future__ import annotations

from typing import Optional

import numpy as np

from . import synth
from .synth import Session

ACOUSTIC_FAULTS = ("imbalance", "looseness", "overload")
SILENT_FAULTS = ("cooling_failure", "supply_voltage")
NUISANCE_KINDS = ("clipping", "mic_dropout")
ALL_KINDS = ("healthy",) + ACOUSTIC_FAULTS + SILENT_FAULTS + NUISANCE_KINDS
WARMUP_STEPS = 25


def make_sim_session(seed: int, kind: str = "healthy", severity: float = 0.0, rpm_mode: str = "steady", n_windows: int = 60, shift: bool = False,
                     onset: Optional[int] = None, session_id: Optional[str] = None, config: Optional[str] = None) -> Session:
    from torqva.models.schemas import Hypothesis
    from torqva.simulation.scenarios import build_sim_params
    from torqva.simulation.sim import MotorSim
    if kind not in ALL_KINDS:
        raise ValueError(f"unknown simulator session kind {kind!r}")
    rng = np.random.default_rng(int(seed))
    config = config or ("bench_12v" if (int(seed) % 2) else "compat_24v")
    sim = MotorSim(seed=int(seed), params=build_sim_params({"bus_voltage_mode": config}))
    sp0 = float(rng.uniform(600, 2700))
    if rpm_mode == "ramp":
        a, b = (rng.uniform(300, 1300), rng.uniform(1500, 2700))
        if rng.random() < 0.5:
            a, b = b, a
        sp = np.linspace(a, b, n_windows + WARMUP_STEPS)
    else:
        sp = np.full(n_windows + WARMUP_STEPS, sp0)
    fault = Hypothesis(kind) if kind in ACOUSTIC_FAULTS + SILENT_FAULTS else None
    if kind == "clipping":
        sim.sound_clipping_test = True
    drop_from = None
    if kind == "mic_dropout":
        drop_from = int(rng.integers(5, 20))
    words, rpm, sev, vib, elec, temp, nuis = [], [], [], [], [], [], []
    for i in range(n_windows + WARMUP_STEPS):
        sim.set_setpoint(float(sp[i]))
        k = i - WARMUP_STEPS
        if fault is not None and k == (onset if onset is not None else 0):
            sim.inject(fault, severity)
        if drop_from is not None and k >= 0:
            sim.set_sensor_dropouts(acoustic=(k % 12) >= drop_from % 12 and (k % 12) < drop_from % 12 + 5)
        w = sim.step(1.0)
        if i < WARMUP_STEPS:
            continue
        words.append(synth.window_from_sim(w.rpm, w.sound_rms, w.sound_crest, (w.sound_band_low_pct, w.sound_band_mid_pct, w.sound_band_high_pct),
                                           w.sound_clipping, w.sound_valid, seed=int(seed) * 1000 + k))
        rpm.append(w.rpm)
        active = fault is not None and k >= (onset if onset is not None else 0)
        sev.append(severity if active else 0.0)
        vib.append([w.vib_rms, w.vib_crest, w.v1x, w.v2x, w.v3x])
        elec.append([w.current, 0.0])
        temp.append([w.housing])
        nuis.append(bool((kind == "clipping" and w.sound_clipping) or (kind == "mic_dropout" and not w.sound_valid)))
    sev_a = np.array(sev)
    return Session(session_id or f"sim-{kind}-{seed}", kind, np.array(words, dtype=np.int32), np.array(rpm), sev_a, sev_a > 0.0, np.array(nuis),
                   np.array(vib), np.array(elec), np.array(temp),
                   {"seed": int(seed), "rpm_mode": rpm_mode, "shift": bool(shift), "onset": onset, "severity": float(severity), "synthetic": False,
                    "simulated": True, "config": config, "acoustic_visible": kind in ACOUSTIC_FAULTS})
