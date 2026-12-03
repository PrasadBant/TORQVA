"""Direct operator command records and parameter validation."""

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional

from torqva.safety.operating_policy import OPERATING_MODES, REGULAR_RPM_MAX, PhysicalControlPolicy

class CmdState(str, Enum):
    REQUESTED = "REQUESTED"
    REJECTED = "REJECTED"
    AUTHORIZED = "AUTHORIZED"
    SENT = "SENT"
    ACKNOWLEDGED = "ACKNOWLEDGED"        # the device accepted the command (NOT executed)
    EXECUTED = "EXECUTED"                # device reports completion; actuation is observed separately through telemetry
    FAILED = "FAILED"
    TIMED_OUT = "TIMED_OUT"              # no acknowledgement: outcome unknown, NEVER retried
    UNKNOWN_OUTCOME = "UNKNOWN_OUTCOME"  # the link or the device restarted first: NEVER replayed


_OPEN = (CmdState.SENT, CmdState.ACKNOWLEDGED)


@dataclass
class CommandRecord:
    id: int
    action: str
    params: Dict[str, Any]
    requested_by: str
    role: str
    state: CmdState = CmdState.REQUESTED
    reasons: List[str] = field(default_factory=list)
    created: float = 0.0
    sent_at: Optional[float] = None
    ack_reason: str = ""
    notes: List[str] = field(default_factory=list)       # honest remarks on an ACCEPTED command, e.g. a PWM request clamped to the effective limit

    def public(self) -> Dict[str, Any]:
        return {"id": self.id, "action": self.action, "params": self.params, "requested_by": self.requested_by, "state": self.state.value, "reasons": list(self.reasons),
                "created_unix": self.created, "ack_reason": self.ack_reason, "notes": list(self.notes)}


def validate_motion_parameters(action: str, params: Dict[str, Any], policy: PhysicalControlPolicy, operating_mode: Optional[str] = None) -> Optional[str]:
    """operating_mode None = no mode check (host ceiling only). REGULAR rejects a speed above 2400 rpm; a speed above 3000 rpm is never accepted."""
    if action == "SET_OPMODE":
        m = params.get("mode")
        if m not in OPERATING_MODES:
            return "INVALID_PARAMETER: mode must be REGULAR or EXTENDED"
        return None
    if action in ("START", "SET_SPEED", "SET_PWM") and params.get("duration_s"):
        return "TIMED_MOTION_UNSUPPORTED"

    checks = {
        "START": [("duty_pct", 0.001, policy.max_duty_pct)],
        "SET_PWM": [("duty_pct", 0, policy.max_duty_pct)],
        "SET_SPEED": [("rpm", 0, policy.max_rpm)],
        "SET_RAMP": [("ramp_up", 0.001, None), ("ramp_down", 0.001, None)],
        "RFID_REMOVE": [("slot", 0, 8)],
    }
    if action == "RFID_ENROLL":                       # window in seconds; 0 cancels
        w = params.get("window_s")
        if isinstance(w, bool) or not isinstance(w, (int, float)) or not (w == 0 or 3 <= w <= 60):
            return "INVALID_PARAMETER: window_s must be 0 (cancel) or in [3, 60]"
    if action == "SET_SPEED" and operating_mode == "REGULAR":
        v = params.get("rpm")
        if isinstance(v, (int, float)) and not isinstance(v, bool) and REGULAR_RPM_MAX < v <= policy.max_rpm:
            return f"EXTENDED_MODE_REQUIRED: {v:g} rpm is above the Regular range ({REGULAR_RPM_MAX:g} rpm); switch to EXTENDED mode first"
    for name, lower, limit in checks.get(action, []):
        upper = limit if limit is not None else ({"SET_SPEED": 3000, "SET_RAMP": 1000}.get(action, 100))
        value = params.get(name)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not lower <= value <= upper:
            return f"INVALID_PARAMETER: {name} must be in [{lower:g}, {upper:g}]"
    return None
