"""The one authoritative device status: what the firmware's own status frame says, how old that is, and how far it can be trusted.

Every consumer (the snapshot, the Diagnostic Workflow, alerts, the twin, firmware/provisioning gates) reads this instead of a hard-coded "OK".

* No status frame yet, or no link       -> state UNKNOWN (never OK).
* Last status frame older than STALE_S  -> state STALE; the last reported values are kept and labelled with their age.
* Otherwise                             -> the reported state (OK / WARN / EMERGENCY_STOP), reason and fault mask, exactly as sent.

Trip evaluation. The production firmware sets ``direct_mode`` in every motor build (firmware/src/main.cpp: ``cfg.direct_mode = !TORQVA_OTA_LED_BENCH``) and in
that mode it always reports state OK, reason NONE and fault mask 0 without evaluating trips (device_telemetry.cpp, device.cpp). The status frame carries no
field that says so, so for a hardware-mode device "OK" is reported as ``REPORTED_OK_NOT_EVALUATED``: it does not mean that no fault exists.
Firmware simulation mode (FITL) evaluates trips normally.
"""
from __future__ import annotations

import math
from typing import Any, Dict, Optional

STALE_S = 5.0                   # status frames arrive at 1 Hz and on every change
STATES = ("OK", "WARN", "EMERGENCY_STOP")
ESTOP_INPUT = {0: "NOT_MONITORED", 1: "ASSERTED", 2: "RELEASED", 3: "UNKNOWN"}


def device_status(status: Optional[Dict[str, Any]], received_unix: Optional[float], now_unix: float, connected: bool) -> Dict[str, Any]:
    """Pure function of the last validated status frame, its receipt time and the link state."""
    if not status or not connected:
        why = "no link to the device" if not connected else "no status frame received yet"
        return {"state": "UNKNOWN", "reported_state": None, "reason": None, "fault_mask": None, "estop_input": None, "blocked_reason": None,
                "drive": None, "firmware_mode": None, "received_unix": received_unix, "age_s": None, "fresh": False,
                "trip_evaluation": "UNKNOWN", "note": why}
    age = None if received_unix is None or not math.isfinite(received_unix) else max(0.0, now_unix - received_unix)
    fresh = age is not None and age <= STALE_S
    reported = status.get("state") if status.get("state") in STATES else None
    mode = status.get("mode")
    if mode == "HW" and reported == "OK":
        trip_eval = "REPORTED_OK_NOT_EVALUATED"
        note = "the production firmware runs in direct mode, which reports OK without evaluating trips; OK does not mean no fault"
    elif mode == "HW":
        trip_eval = "REPORTED_BY_DEVICE"
        note = "reported by the device"
    else:
        trip_eval = "EVALUATED"
        note = "firmware simulation mode evaluates trips"
    out = {"state": (reported or "UNKNOWN") if fresh else "STALE", "reported_state": reported, "reason": (status.get("reason") or None),
           "fault_mask": status.get("fm"), "estop_input": ESTOP_INPUT.get(status.get("es")), "blocked_reason": status.get("blk") or None,
           "drive": status.get("drive") or None, "firmware_mode": mode, "received_unix": received_unix, "age_s": None if age is None else round(age, 1),
           "fresh": fresh, "trip_evaluation": trip_eval, "note": note}
    if not fresh:
        out["note"] = f"last status frame is {age:.0f} s old; last reported state {reported}" if age is not None else "status age unknown"
    return out
