"""TORQVA Limits Manager.

Centralized configuration source for all operational and safety limits.
Defaults align with `torqva_limits.h`.
Every limit can be independently enabled (ON) or disabled (OFF) and edited.
Maintains an immutable in-memory change log with timestamps and user attestation.
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from torqva.safety.operating_policy import (
    EFFECTIVE_PWM_LIMIT_PCT,
    EXTENDED_PWM_CANDIDATE_MAX_PCT,
    EXTENDED_PWM_CANDIDATE_MIN_PCT,
    EXTENDED_RPM_MAX,
    EXTENDED_RPM_MIN,
    HARDWARE_INVENTORY_V12,
    REGULAR_RPM_MAX,
    REGULAR_RPM_MIN,
)


DEFAULT_LIMITS_CONFIG = {
    "duty": {
        "name": "Max Duty Cycle",
        "description": (
            f"Highest motor PWM duty qualified so far ({EFFECTIVE_PWM_LIMIT_PCT:.0f}%); "
            f"{EXTENDED_PWM_CANDIDATE_MIN_PCT:.0f}-{EXTENDED_PWM_CANDIDATE_MAX_PCT:.0f}% needs hardware qualification. A configured value: the firmware applies no lower ceiling than 100%"
        ),
        "unit": "%",
        "value": EFFECTIVE_PWM_LIMIT_PCT,
        "default": EFFECTIVE_PWM_LIMIT_PCT,
        "effective_cap_pct": EFFECTIVE_PWM_LIMIT_PCT,
        "extended_candidate_min_pct": EXTENDED_PWM_CANDIDATE_MIN_PCT,
        "extended_candidate_max_pct": EXTENDED_PWM_CANDIDATE_MAX_PCT,
        "enabled": True,
        "min": 0.0,
        "max": 100.0,
    },
    "rpm": {
        "name": "Max Speed Setpoint",
        "description": (
            f"Maximum closed-loop target speed ceiling "
            f"(Regular {REGULAR_RPM_MIN:.0f}-{REGULAR_RPM_MAX:.0f} RPM, Extended {EXTENDED_RPM_MIN:.0f}-{EXTENDED_RPM_MAX:.0f} RPM)"
        ),
        "unit": "rpm",
        "value": EXTENDED_RPM_MAX,
        "default": EXTENDED_RPM_MAX,
        "regular_max_rpm": REGULAR_RPM_MAX,
        "extended_max_rpm": EXTENDED_RPM_MAX,
        "enabled": True,
        "min": REGULAR_RPM_MIN,
        "max": 20000.0,
    },
    "current": {
        "name": "Sustained Over-Current",
        "description": "Highest continuous motor current; a configured value, not evaluated by the current firmware source",
        "unit": "A",
        "value": 4.0,
        "default": 4.0,
        "enabled": True,
        "min": 0.1,
        "max": 50.0,
    },
    "temp": {
        "name": "Housing Temperature Limit",
        "description": "Highest housing temperature; a configured value, not evaluated by the current firmware source",
        "unit": "°C",
        "value": 60.0,
        "default": 60.0,
        "enabled": True,
        "min": 20.0,
        "max": 120.0,
    },
    "voltage_min": {
        "name": "Minimum DC Bus Voltage",
        "description": "Lowest supply voltage; a configured value, not evaluated by the current firmware source",
        "unit": "V",
        "value": 20.0,
        "default": 20.0,
        "enabled": True,
        "min": 0.0,
        "max": 50.0,
    },
    "voltage_max": {
        "name": "Maximum DC Bus Voltage",
        "description": "Highest supply voltage; a configured value, not evaluated by the current firmware source",
        "unit": "V",
        "value": 25.5,
        "default": 25.5,
        "enabled": True,
        "min": 0.0,
        "max": 50.0,
    },
    "rpm_loss": {
        "name": "RPM Loss Stall Timeout",
        "description": "Time without Hall pulses that counts as lost speed; a configured value, not evaluated by the current firmware source",
        "unit": "ms",
        "value": 1000.0,
        "default": 1000.0,
        "enabled": True,
        "min": 100.0,
        "max": 10000.0,
    },
    "heartbeat": {
        "name": "Heartbeat Timeout",
        "description": "Time without a host message that counts as a lost link; a lost link does not stop the drive",
        "unit": "ms",
        "value": 2000.0,
        "default": 2000.0,
        "enabled": True,
        "min": 200.0,
        "max": 10000.0,
    },
}


class LimitsManager:
    def __init__(self) -> None:
        self._limits: Dict[str, Dict[str, Any]] = copy.deepcopy(DEFAULT_LIMITS_CONFIG)
        self._change_log: List[Dict[str, Any]] = []

    def get_limits(self) -> Dict[str, Any]:
        return {
            "limits": {k: dict(v) for k, v in self._limits.items()},          # one flat record per limit: an independent copy, read on every analysis tick
            "change_log": list(self._change_log),
            "operating_range": copy.deepcopy(HARDWARE_INVENTORY_V12["operating_range"]),
        }

    def update_limit(
        self,
        key: str,
        value: Optional[float] = None,
        enabled: Optional[bool] = None,
        user: str = "operator",
    ) -> Dict[str, Any]:
        if key not in self._limits:
            raise KeyError(f"Unknown limit parameter '{key}'")

        param = self._limits[key]
        old_val = param["value"]
        old_en = param["enabled"]

        if value is not None:
            f_val = float(value)
            if f_val < param["min"] or f_val > param["max"]:
                raise ValueError(f"{param['name']} must be between {param['min']} and {param['max']} {param['unit']}")
            param["value"] = f_val

        if enabled is not None:
            param["enabled"] = bool(enabled)

        # Log change if state changed
        if param["value"] != old_val or param["enabled"] != old_en:
            entry = {
                "timestamp_iso": datetime.now(timezone.utc).isoformat(),
                "user": user,
                "param": key,
                "param_name": param["name"],
                "old_value": old_val,
                "new_value": param["value"],
                "old_enabled": old_en,
                "new_enabled": param["enabled"],
                "unit": param["unit"],
            }
            self._change_log.append(entry)

        return copy.deepcopy(param)

    def reset_defaults(self, user: str = "operator") -> Dict[str, Any]:
        old = copy.deepcopy(self._limits)
        self._limits = copy.deepcopy(DEFAULT_LIMITS_CONFIG)
        self._change_log.append({
            "timestamp_iso": datetime.now(timezone.utc).isoformat(),
            "user": user,
            "param": "ALL",
            "param_name": "Reset to Defaults (torqva_limits.h)",
            "old_value": None,
            "new_value": None,
            "old_enabled": None,
            "new_enabled": None,
            "unit": "",
            # A reset replaces every limit at once, so the one-value old/new fields above cannot say what was replaced: keep the values and enabled flags that were in force.
            "previous_limits": {k: {"value": p["value"], "enabled": p["enabled"]} for k, p in old.items()},
        })
        return self.get_limits()


# Global limits manager instance
limits_mgr = LimitsManager()
