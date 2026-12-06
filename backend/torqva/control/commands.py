"""Direct operator command records and parameter validation."""

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional

from torqva.safety.operating_policy import OPERATING_MODES, PhysicalControlPolicy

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


def validate_motion_parameters(action: str, params: Dict[str, Any], policy: Optional[PhysicalControlPolicy] = None, operating_mode: Optional[str] = None) -> Optional[str]:
    """Fully direct mode: validates numeric sanity only (0-100% duty, non-negative finite RPM, positive ramp); no mode/duty/RPM blockers."""
    del policy, operating_mode
    if action == "SET_OPMODE":
        m = params.get("mode")
        if m not in OPERATING_MODES:
            return "INVALID_PARAMETER: mode must be REGULAR or EXTENDED"
        return None
    if action in ("START", "SET_SPEED", "SET_PWM") and params.get("duration_s"):
        return "TIMED_MOTION_UNSUPPORTED"

    checks = {
        "START": [("duty_pct", 0.001, 100.0)],
        "SET_PWM": [("duty_pct", 0.0, 100.0)],
        "SET_SPEED": [("rpm", 0.0, None)],
        "SET_RAMP": [("ramp_up", 0.001, None), ("ramp_down", 0.001, None)],
        "RFID_REMOVE": [("slot", 0, 8)],
    }
    if action == "RFID_ENROLL":                       # window in seconds; 0 cancels
        w = params.get("window_s")
        if isinstance(w, bool) or not isinstance(w, (int, float)) or not (w == 0 or 3 <= w <= 60):
            return "INVALID_PARAMETER: window_s must be 0 (cancel) or in [3, 60]"
    for name, lower, limit in checks.get(action, []):
        upper = limit if limit is not None else 1e9
        value = params.get(name)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not lower <= value <= upper:
            return f"INVALID_PARAMETER: {name} must be in [{lower:g}, {upper:g}]"
    return None
