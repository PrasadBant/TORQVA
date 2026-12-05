"""Physical telemetry -> analysis input adapter (read-only, no side effects).

Turns the bridge's validated device snapshot into a PhysicalWindow (provenance MEASURED, only for a handshaken PHYSICAL device with fresh data) and says, field by field, whether
the C1 anomaly detector could consume it. C1 (backend/torqva/detection.py) was fitted on SIMULATED windows that include vibration RMS and shaft-order harmonics (v1x, v2x, v3x, vhf).
The supported firmware measures NO vibration RMS (only raw total acceleration at 10 Hz, gravity included), so `c1_window()` returns None with the exact missing inputs.
It never fills them in, never substitutes the simulator, and never reports a "healthy" or "anomalous" verdict: no AI inference on real device data is claimed until real data
has been received, a real baseline exists, and a human validates it.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from torqva.models.schemas import Provenance

C1_REQUIRED = ("rpm", "voltage", "current", "power", "housing", "vib_rms", "v1x", "v2x", "v3x", "vhf")
MEASURED_C1_REQUIRED = ("rpm", "voltage", "current", "power", "housing")


@dataclass
class PhysicalWindow:
    t_unix: Optional[float]
    values: Dict[str, Optional[float]]           # None = unavailable (never zero)
    valid: Dict[str, bool]
    provenance: Provenance = Provenance.MEASURED
    origin: str = "physical_device"
    notes: List[str] = field(default_factory=list)


def physical_window(snapshot: Dict[str, Any]) -> Optional[PhysicalWindow]:
    """None unless the snapshot is a live, handshaken, PHYSICAL device with fresh telemetry. Firmware simulation mode and anything stale are refused."""
    if not snapshot.get("handshake") or snapshot.get("origin") != "physical_device" or not snapshot.get("telemetry_fresh"):
        return None
    vals = snapshot.get("values", {})
    out: Dict[str, Optional[float]] = {}
    ok: Dict[str, bool] = {}
    for k in ("rpm", "voltage", "current", "power", "housing", "duty", "setpoint", "acceleration"):
        v = vals.get(k)
        good = bool(v and v.get("valid") and not v.get("stale") and isinstance(v.get("value"), (int, float)) and math.isfinite(v["value"]))
        out[k], ok[k] = (float(v["value"]) if good else None), good
    notes = ["acceleration is the TOTAL magnitude including gravity, not vibration RMS"]
    return PhysicalWindow(snapshot.get("last_rx_unix"), out, ok, notes=notes)


def c1_gaps(w: PhysicalWindow) -> List[str]:
    """Every input C1 needs that this window cannot supply."""
    gaps = [k for k in C1_REQUIRED if not w.valid.get(k, False)]
    return gaps


def c1_window(w: Optional[PhysicalWindow]) -> Optional[Dict[str, float]]:
    """The input dict C1 would need, or None. With the current firmware this is always None because vibration RMS and the harmonics are not measured."""
    if w is None or c1_gaps(w):
        return None
    return {k: float(w.values[k]) for k in C1_REQUIRED}                 # pragma: no cover  (unreachable until a vibration measurement exists)


def measured_c1_gaps(w: PhysicalWindow) -> List[str]:
    """Inputs that the measured physical C1 detector needs which this window cannot supply."""
    return [k for k in MEASURED_C1_REQUIRED if not w.valid.get(k, False)]


def measured_c1_window(w: Optional[PhysicalWindow]) -> Optional[Dict[str, float]]:
    """C1 input vector from real measured signals (rpm, current, voltage, power, housing) without requiring unmeasured vibration RMS."""
    if w is None or measured_c1_gaps(w):
        return None
    return {k: float(w.values[k]) for k in MEASURED_C1_REQUIRED}


WAITING = "WAITING FOR VALID PHYSICAL TELEMETRY"


def analysis_status(snapshot: Dict[str, Any]) -> Dict[str, Any]:
    """What each analysis layer may honestly say about the CURRENT physical device. No layer produces a result from synthetic or missing data; every entry names its data basis."""
    w = physical_window(snapshot)
    if w is None:
        if not snapshot.get("handshake"):
            why = "no device handshake (DEVICE DISCONNECTED or not a TORQVA device)"
        elif snapshot.get("origin") != "physical_device":
            why = "the firmware reports simulation mode"
        else:
            why = "telemetry is stale"
        base = {"basis": "none", "state": WAITING, "reason": why}
        layers = {k: {"status": WAITING, "basis": "none", "reason": why} for k in ("C1", "HYPOTHESES", "C2", "C4", "C5", "C6")}
        layers["C3"] = {"status": "DIRECT CONTROL ACTIVE", "basis": "none", "reason": "direct operator motor control is enabled"}
        return {**base, "layers": layers}
    gaps = c1_gaps(w)
    blocked = {"basis": "physical_device", "status": "NOT AVAILABLE"}
    return {
        "basis": "physical_device",
        "state": "TELEMETRY VALID, ANALYSIS NOT AVAILABLE",
        "reason": "valid measurements are arriving, but no analysis model has been validated on them yet",
        "missing_inputs": gaps,
        "layers": {
            "C1": {**blocked, "reason": "C1 was fitted on simulated windows and needs vibration RMS and shaft-order harmonics, which this firmware does not measure; missing: " + ", ".join(gaps)},
            "HYPOTHESES": {**blocked, "reason": "no anomaly evidence exists to rank hypotheses; missing data is never treated as evidence"},
            "C2": {**blocked, "reason": "no validated prediction model exists for physical data; there is no real baseline or held-out evaluation"},
            "C3": {"basis": "physical_device", "status": "DIRECT CONTROL ACTIVE", "reason": "operator direct motor control is enabled"},
            "C4": {**blocked, "reason": "tests are not selected or scored by information gain: that needs C1/C2 evidence, which does not exist for physical data. A pattern can still be run from the Diagnostic Workflow: it sends SET_SPEED / STOP and records what the device measures"},
            "C5": {**blocked, "reason": "recovery is verified from observed telemetry after an intervention; no intervention has been executed on this device"},
            "C6": {**blocked, "reason": "nothing is learned from physical data: no verified outcomes exist and models change only after human approval"},
        },
    }


UNVALIDATED = "no anomaly, diagnosis, prediction or recommendation model has been validated on physical data from this motor"
TEST_DEFINITIONS = [
    {"id": "T1", "name": "Speed-Step Response (T1)", "target": "Scaling of current with a step change in speed", "duration_s": 10},
    {"id": "T3", "name": "Thermal Observation (T3)", "target": "Housing temperature slope under steady load", "duration_s": 20},
    {"id": "T4", "name": "Coast-Down (T4)", "target": "Deceleration after the driver is cut", "duration_s": 10},
    {"id": "SWEEP", "name": "Speed-Response Sweep", "target": "Measured response across a speed profile", "duration_s": 15},
    {"id": "BASELINE", "name": "Steady-State Baseline Profile", "target": "Steady operation recorded for a candidate healthy reference", "duration_s": 5},
]


def compute_physical_diagnostics(snapshot: Dict[str, Any], model: Optional[Any] = None) -> Dict[str, Any]:
    """Honest physical capability report (replaces a hand-written heuristic that substituted 0 rpm / 12 V / 25 °C for missing readings, used fixed
    "normal" bands and invented hypothesis probabilities, thermal predictions and recommendations).

    It reports only what was measured, with its source, and states that no score, ranking, prediction or recommendation exists. The response keeps
    the earlier keys (c1..c4) so existing consumers keep working, but every analytical field is None or empty with the reason, and c3 is never actionable.
    """
    vals = snapshot.get("values") or {}
    features = []
    for key, name, unit in (("rpm", "Shaft speed", "rpm"), ("current", "Motor current", "A"), ("voltage", "Bus voltage", "V"),
                            ("housing", "Housing temperature", "°C"), ("acceleration", "Acceleration magnitude (includes gravity)", "g")):
        v = vals.get(key) or {}
        ok = bool(v.get("valid") and not v.get("stale") and isinstance(v.get("value"), (int, float)) and math.isfinite(v["value"]))
        features.append({"feature": key, "name": name, "unit": unit, "value": float(v["value"]) if ok else None,
                         "source": "MEASURED" if ok else ("STALE" if v.get("valid") and v.get("stale") else "UNAVAILABLE"),
                         "baseline": None, "z": None, "status": "measured" if ok else "unavailable"})
    return {
        "honest": True,
        "basis": "physical_device",
        "readiness": "MODEL_VALIDATION_REQUIRED",
        "reason": UNVALIDATED,
        "c1": {"status": "MODEL_VALIDATION_REQUIRED", "tier": "NOT AVAILABLE", "experimental": False, "validation_note": UNVALIDATED,
               "score": None, "score_over_threshold": None, "anomalous": None, "condition": "NOT_EVALUATED",
               "headline": "Anomaly detection is not available for this motor yet", "features": features, "hypotheses": []},
        "c2": {"available": False, "reason": UNVALIDATED, "horizons_s": [], "candidates": []},
        "c3": {"available": False, "recommended_action": None, "target_rpm": None, "change_rpm": None, "candidate_id": None,
               "headline": "No recommendation: nothing validated to base it on", "rationale": [UNVALIDATED], "adjustments": [], "actionable": False,
               "decision_rule": None, "constraints": [], "control_resolution": None},
        "c4": {"tests": TEST_DEFINITIONS, "recommended_test": None,
               "note": "test definitions only; running one drives the motor and its evidence is recorded, not diagnosed"},
    }
