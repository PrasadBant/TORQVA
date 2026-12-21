"""The validated operating domain of the live Simulation detector.

The live bench_12v detector is fitted (sim_evaluation.fit_live_bench_models) on the NOMINAL motor, at ZERO load, with the DEFAULT sensor noise, at the run's
supply voltage, on healthy runs at setpoints 650 to 1750 rpm (docs/reports/ai-intelligence-v2/ROOT_CAUSE.md section 7). A run outside that domain is not
covered by the detector's healthy reference, so its diagnoses are not evidence: the incident pipeline reports insufficient evidence and does not auto-approve
a corrective action (gate.py rule 1b, supervisor.py rule 4b). Nothing here changes a safety stop.

`operating_domain` is a pure function of a run's configuration. It names every reason, so the operator and the tests see why a run is outside.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

FIT_MIN_RPM = 600.0                 # the fit's lowest detector bin (bin 2 = 600 to 900 rpm)
FIT_MAX_RPM = 1800.0                # exclusive: nothing above is scored at 12 V under the 70 % duty cap
FITTED_ON = "nominal motor, zero load, default noise, healthy runs at 650 to 1750 rpm, at the run's supply voltage"


def speed_outside_fit(rpm: Optional[float]) -> bool:
    return rpm is not None and rpm > 0.0 and not (FIT_MIN_RPM <= float(rpm) < FIT_MAX_RPM)


def operating_domain(*, engine: str = "bench_12v", load_torque_nm: float = 0.0, noise_scale: float = 1.0, cooling_factor: Optional[float] = None,
                     params_override: Optional[Dict[str, Any]] = None, setpoint_rpm: Optional[float] = None, supply_v: Optional[float] = None,
                     fit_supply_v: Optional[float] = None, stages: Iterable[Dict[str, Any]] = ()) -> Dict[str, Any]:
    if engine != "bench_12v":                    # the research baseline (compat_24v) has its own benchmark; the live-fit domain below is the bench_12v detector's
        return {"validated": True, "reasons": [], "fitted_on": "research baseline detector (compat_24v); the live-fit domain does not apply", "message": None}
    reasons: List[str] = []
    if float(load_torque_nm or 0.0) != 0.0:
        reasons.append("load_torque_nonzero")
    if float(noise_scale if noise_scale is not None else 1.0) != 1.0:
        reasons.append("noise_scale_not_default")
    if cooling_factor is not None and float(cooling_factor) != 1.0:
        reasons.append("cooling_factor_changed")
    if params_override:
        reasons.append("motor_parameters_overridden")
    if speed_outside_fit(setpoint_rpm):
        reasons.append("setpoint_outside_fitted_speed_range")
    if supply_v is not None and fit_supply_v is not None and round(float(supply_v), 3) != round(float(fit_supply_v), 3):
        reasons.append("supply_differs_from_fit")
    for st in stages or ():
        if float(st.get("load_torque_nm", 0.0) or 0.0) != 0.0:
            reasons.append("stage_applies_load")
        if "noise_scale" in st and float(st["noise_scale"]) != 1.0:
            reasons.append("stage_changes_noise")
        if "supply_v" in st and supply_v is not None and round(float(st["supply_v"]), 3) != round(float(supply_v), 3):
            reasons.append("stage_changes_supply")
        if st.get("command") == "SET_SPEED" and speed_outside_fit(st.get("rpm")):
            reasons.append("stage_setpoint_outside_fitted_speed_range")
    reasons = list(dict.fromkeys(reasons))
    return {"validated": not reasons, "reasons": reasons, "fitted_on": FITTED_ON,
            "message": None if not reasons else "Outside validated domain: the live detector was not fitted for these conditions; the pipeline reports insufficient evidence and takes no corrective action."}
