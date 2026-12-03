"""Scenario builders shared by tests and the evaluation suite (simulation only)."""
from __future__ import annotations

from dataclasses import fields
from typing import Any, Dict, List, Optional, Sequence, Tuple

from torqva.analysis.detection import BaselineDetector, ThermalTracker
from torqva.analysis.hypotheses import HypothesisModel, Posterior
from torqva.analysis.prediction import StateSummary
from torqva.models.schemas import Hypothesis
from torqva.simulation.sim import REGIMES, MotorSim, SimParams, Window, rollout
from torqva.telemetry.device_state import (
    NOMINAL_RPM_MAX,
    OVERSPEED_PROTECT_RPM,
    OVERSPEED_WARN_RPM,
    REGULAR_RPM_MAX,
    operating_envelope_dict,
)

ACTIONS = (("CONTINUE_MONITORING", 0.0), ("REDUCE_SPEED", 0.7), ("STOP", 0.0))

SCENARIO_ENVELOPE = operating_envelope_dict()

SCENARIO_PRESETS: Dict[str, Dict[str, Any]] = {
    "healthy": {
        "name": "Healthy baseline",
        "fault": None,
        "severity": 0.5,
        "clears_below_rpm": None,
        "require_human_approval": False,
        "seed": 1,
        "setpoint_rpm": 1800.0,
        "inject_after_s": 40,
    },
    "recoverable": {
        "name": "Recoverable imbalance",
        "fault": "imbalance",
        "severity": 0.5,
        "clears_below_rpm": 1500.0,
        "require_human_approval": False,
        "seed": 1,
        "setpoint_rpm": 1800.0,
        "inject_after_s": 40,
    },
    "review": {
        "name": "Analyst review",
        "fault": "imbalance",
        "severity": 0.5,
        "clears_below_rpm": 1500.0,
        "require_human_approval": True,
        "seed": 1,
        "setpoint_rpm": 1800.0,
        "inject_after_s": 40,
    },
    "persistent": {
        "name": "Persistent overload",
        "fault": "overload",
        "severity": 0.6,
        "clears_below_rpm": None,
        "require_human_approval": False,
        "seed": 1,
        "setpoint_rpm": 1800.0,
        "inject_after_s": 40,
    },
}


def build_sim_params(overrides: Optional[Dict[str, Any]] = None) -> SimParams:
    """Construct a validated SimParams from an optional overrides mapping."""
    p = SimParams()
    if not overrides:
        return p
    allowed = {f.name: f for f in fields(SimParams)}
    for k, v in overrides.items():
        if k not in allowed or v is None:
            continue
        cur = getattr(p, k)
        if isinstance(cur, bool):
            setattr(p, k, bool(v))
        elif isinstance(cur, int):
            setattr(p, k, int(v))
        elif isinstance(cur, float):
            setattr(p, k, float(v))
        elif isinstance(cur, str):
            setattr(p, k, str(v))
    return p


def warm_session(h: Optional[Hypothesis], sev: float, seed: int, sp: float, pre_s: int = 60, post_s: int = 60,
                 regime: str = "baseline"):
    """Run a motor to steady state, inject a fault, observe `post_s`. Returns (sim, windows_after_fault)."""
    s = MotorSim(seed, regime=REGIMES[regime])
    s.set_setpoint(sp)
    s.run(pre_s if h != Hypothesis.COOLING_FAILURE else 300)
    s.inject(h, sev)
    return s, s.run(post_s)


def posterior_from(windows: Sequence[Window], det: BaselineDetector, tt: ThermalTracker, hm: HypothesisModel,
                   last: int = 15) -> Tuple[Posterior, List]:
    tt.reset(windows[0].housing)
    zs = []
    for w in windows:
        tt.update(w)
        sc = det.score(w)
        if sc.z is not None:
            zs.append(sc.z)
    return hm.posterior(zs[-last:]), zs


def action_cases(h, sev, seed, sp, det, tt, hm, horizon: int = 120, regime: str = "baseline"):
    """[(state, posterior, action, target_rpm, TRUE future windows)] for CONTINUE / REDUCE / STOP."""
    s, pre = warm_session(h, sev, seed, sp, regime=regime)
    post, _ = posterior_from(pre, det, tt, hm)
    st = StateSummary.from_windows(pre)
    out = []
    for a, frac in ACTIONS:
        tgt = frac * sp
        out.append((st, post, a, tgt, rollout(s, a, horizon, tgt)))
    return out
