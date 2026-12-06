"""The one authoritative device status: what the firmware's own status frame says, how old that is, and how far it can be trusted.

Every consumer (the snapshot, the Diagnostic Workflow, alerts, the twin, firmware/provisioning gates) reads this instead of a hard-coded "OK".

* No status frame yet, or no link       -> state UNKNOWN (never OK).
* Last status frame older than STALE_S  -> state STALE; the last reported values are kept and labelled with their age.
* Otherwise                             -> the reported state (OK / WARN / EMERGENCY_STOP), reason and fault mask, exactly as sent.

Trip evaluation. The firmware evaluates every protective trip in every mode, direct mode included, and reports the state it holds (device_telemetry.cpp: the status frame
carries safety_.state(), the reason and the fault mask). A hardware-mode "OK" therefore means that no trip is latched, as reported by the device; firmware simulation mode (FITL)
evaluates trips the same way.
"""
from __future__ import annotations

import math
from typing import Any, Dict, Optional

STALE_S = 5.0                   # status frames arrive at 1 Hz and on every change
STATES = ("OK", "WARN", "EMERGENCY_STOP")


def device_status(status: Optional[Dict[str, Any]], received_unix: Optional[float], now_unix: float, connected: bool) -> Dict[str, Any]:
    """Pure function of the last validated status frame, its receipt time and the link state."""
    if not status or not connected:
        why = "no link to the device" if not connected else "no status frame received yet"
        return {"state": "UNKNOWN", "reported_state": None, "reason": None, "fault_mask": None,
                "drive": None, "firmware_mode": None, "received_unix": received_unix, "age_s": None, "fresh": False,
                "trip_evaluation": "UNKNOWN", "note": why}
    age = None if received_unix is None or not math.isfinite(received_unix) else max(0.0, now_unix - received_unix)
    fresh = age is not None and age <= STALE_S
    reported = status.get("state") if status.get("state") in STATES else None
    mode = status.get("mode")
    if mode == "HW":
        trip_eval = "REPORTED_BY_DEVICE"
        note = "reported by the device, which evaluates its protective trips in every mode"
    else:
        trip_eval = "EVALUATED"
        note = "firmware simulation mode evaluates trips"
    out = {"state": (reported or "UNKNOWN") if fresh else "STALE", "reported_state": reported, "reason": (status.get("reason") or None),
           "fault_mask": status.get("fm"),
           "drive": status.get("drive") or None, "firmware_mode": mode, "received_unix": received_unix, "age_s": None if age is None else round(age, 1),
           "fresh": fresh, "trip_evaluation": trip_eval, "note": note}
    if not fresh:
        out["note"] = f"last status frame is {age:.0f} s old; last reported state {reported}" if age is not None else "status age unknown"
    return out
