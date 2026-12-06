"""What a protective trip means and what to do about it, in one place.

The firmware is the only authority that trips (firmware/lib/torqva_core/safety/safety.cpp) and the only one that clears a trip. This module never decides
anything about the motor: it turns the reason the device reported into plain words for the operator, and adds the live facts the backend already holds
(Hall pulse counters since the board started, drive state) so the page can show what happened, why, the motor's condition, how to resolve it and how to recover.
The frontend renders this text and keeps none of its own, so the three places that used to print "Protective trip latched: <NAME>" now say the same thing.

Numbers quoted (15 % duty, 3 s, 1.2 x, 30 s ...) are those of the motor firmware SOURCE (safety.cpp, safety.h, main.cpp). They are not read back from the
image on the board, which is NOT VERIFIED; the text says "in the firmware source".
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

# Trip reason names and their numeric values as the firmware reports them (safety.h TripReason; the "fm" fault mask carries 1 << value). 4 and 11 are retired.
TRIP_BITS: Dict[str, int] = {
    "OVER_CURRENT_SUSTAINED": 1, "OVER_CURRENT_INSTANT": 2, "TEMP_STOP": 3, "VIBRATION": 5, "RPM_LOSS": 6, "VOLTAGE_LOW": 7, "VOLTAGE_HIGH": 8,
    "HEARTBEAT_LOST": 9, "SENSOR_INVALID": 10, "RESET_FAULT": 12, "OUTPUT_INIT_FAULT": 13, "OVERSPEED": 14, "MOTOR_POWER_LOST": 15, "TEMP_SENSOR_LOST": 16,
}
_NAME_OF_BIT = {v: k for k, v in TRIP_BITS.items()}

_RECOVERY = ("Fix the cause first. The firmware clears the latch itself about one second after every cause has gone, or you can press Clear latched fault; it refuses "
             "while a cause is still present. Neither restarts the motor: start again with START (a low duty first).")

# reason -> (title, what happened, why it happens, how to resolve)
_CATALOG: Dict[str, Dict[str, Any]] = {
    "RPM_LOSS": {
        "title": "Speed feedback lost",
        "what": "The drive was running above 15 % duty and the board saw no recent Hall pulse for 3 s (a pulse counts as recent for 2 s), so it stopped the drive (in the firmware source).",
        "why": ("With no speed feedback the overspeed protection cannot work, so a driven motor with no Hall pulse is treated as a fault, not as a slow start. "
                "The data cannot say which of these it is: the Hall signal does not reach the board (sensor supply, signal wire, pull-up or the sensor itself), "
                "the magnet does not pass the sensor, or the motor is not turning at all (stalled, no motor supply, no power from the driver)."),
        "resolve": ["Keep motor power isolated while you check the wiring.",
                    "Hall sensor supply: the A3144 needs 4.5 V to 24 V (datasheet), so 3.3 V is below its minimum. Measure the voltage at the sensor pins; if it is fed from 5 V, its open-collector output may be pulled up to 3.3 V only, never to 5 V (GPIO 9 is not 5 V tolerant).",
                    "Signal: the sensor output must reach GPIO 9 and ground must be common. A signal wire that is loose, floating or picking up noise shows as many rejected Hall-line edges with the motor stopped.",
                    "Magnet: it must pass the sensor face at the documented gap, with the South pole facing the marked face (the A3144 does not switch for the other pole).",
                    "Turn the shaft by hand with motor power off: the measured speed should rise above zero. If it does not, the Hall signal is not reaching the board.",
                    "If the speed reading follows your hand, check the motor supply and driver wiring, and that the current rises when the drive is on."],
    },
    "SENSOR_INVALID": {
        "title": "An essential reading was invalid",
        "what": "While the drive was running, the current, the bus voltage or the Hall speed was invalid for longer than the firmware allows, so it stopped the drive.",
        "why": "The firmware does not run a motor without valid current, voltage and speed readings: it could not protect it. Electrical noise on the Hall line also marks the speed invalid.",
        "resolve": ["Check which reading is shown as invalid or unavailable on Live Monitor.",
                    "INA219 (current and voltage): wiring and I2C connection. Hall sensor: wiring, and keep the signal wire away from the motor and PWM wiring."],
    },
    "OVER_CURRENT_INSTANT": {
        "title": "Current spike",
        "what": "The motor current went above the instantaneous limit, so the drive was stopped at once.",
        "why": "Usually a stalled or jammed shaft, a short circuit, or a start into too much load.",
        "resolve": ["Check that the shaft turns freely and the load is not jammed.", "Check the motor and driver wiring for a short.", "Start again at a lower duty."],
    },
    "OVER_CURRENT_SUSTAINED": {
        "title": "Current too high for too long",
        "what": "The motor current stayed above the sustained limit (2 s in the firmware source), so the drive was stopped.",
        "why": "The load is too heavy for this duty, or the shaft is partly jammed.",
        "resolve": ["Reduce the load or the duty.", "Check that the shaft turns freely."],
    },
    "TEMP_STOP": {
        "title": "Housing temperature too high",
        "what": "The housing temperature went above the stop limit, so the drive was stopped.",
        "why": "The motor or driver has been run too hard for too long, or cooling is poor.",
        "resolve": ["Let it cool below the limit; the trip cannot clear while the reading is above it.", "Check airflow and the load; run at a lower duty."],
    },
    "TEMP_SENSOR_LOST": {
        "title": "Temperature probe lost while driving",
        "what": "The housing temperature probe gave no valid reading for 30 s while the drive was running, so the drive was stopped.",
        "why": "Without that reading the over-temperature protection is blind.",
        "resolve": ["Check the DS18B20 probe and its wiring.", "Start again once a valid temperature is shown."],
    },
    "VOLTAGE_LOW": {
        "title": "Bus voltage too low",
        "what": "The motor supply fell below the minimum limit while the drive was running, so the drive was stopped.",
        "why": "The supply sagged under load, or its current limit was reached.",
        "resolve": ["Check the power supply setting, its current limit and the cabling.", "Start again at a lower duty."],
    },
    "VOLTAGE_HIGH": {
        "title": "Bus voltage too high",
        "what": "The bus voltage went above the maximum limit, so the drive was stopped.",
        "why": "The supply is set too high, or the bus voltage rose for another reason.",
        "resolve": ["Lower the supply voltage to the approved range."],
    },
    "MOTOR_POWER_LOST": {
        "title": "Motor supply lost while driving",
        "what": "The bus voltage fell below 1 V while the drive was running, so the drive was stopped.",
        "why": "The motor supply was switched off or disconnected while it was being driven. The latch stays so that the motor can never restart by itself when power returns.",
        "resolve": ["Restore the motor supply."],
    },
    "OVERSPEED": {
        "title": "Measured speed above the ceiling",
        "what": "The measured shaft speed stayed above 1.2 times the approved maximum for 100 ms, so the drive was stopped.",
        "why": "The measured speed went past the approved ceiling regardless of what was requested.",
        "resolve": ["Check the speed limit and the load.", "Check that the Hall reading is plausible (a noisy Hall line can look like a high speed)."],
    },
    "HEARTBEAT_LOST": {
        "title": "Host link went quiet",
        "what": "The board received no authenticated heartbeat from the host for 2 s while the drive was running, so the drive was stopped.",
        "why": "The USB or Wi-Fi link dropped, the backend stopped, or the session ended. This is the communication-loss protection.",
        "resolve": ["Check the USB cable or the Wi-Fi link and that the backend is running.", "Wait for the connection and the secure session to come back."],
    },
    "VIBRATION": {
        "title": "Vibration above the approved limit",
        "what": "The vibration level went above the limit that was set, so the drive was stopped.",
        "why": "Imbalance, a loose mount or a failing bearing. This trip exists only when a vibration limit has been set.",
        "resolve": ["Inspect the mounting, coupling and load.", "Start again at a lower duty."],
    },
    "RESET_FAULT": {
        "title": "The controller restarted",
        "what": "The controller restarted because of a watchdog, brown-out or panic, and the firmware latched a trip because of it.",
        "why": "A power dip, a brown-out or a firmware fault.",
        "resolve": ["Check the supply to the controller (USB or 5 V).", "If it repeats, report the build and the circumstances."],
    },
    "OUTPUT_INIT_FAULT": {
        "title": "Motor driver output could not start",
        "what": "The PWM output for the motor driver could not be initialised, so the driver stays disabled.",
        "why": "A fault in the controller's output setup. It does not clear by itself.",
        "resolve": ["Restart the controller. If it repeats, the build or the board needs attention."],
    },
}


def decode_fault_mask(mask: Optional[int]) -> List[str]:
    """Names of every cause in the device's fault mask (reason() keeps only the first)."""
    if not isinstance(mask, int) or isinstance(mask, bool) or mask <= 0:
        return []
    return [_NAME_OF_BIT[b] for b in sorted(_NAME_OF_BIT) if mask & (1 << b)]


def _num(x: Any) -> Optional[float]:
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) and x == x and abs(x) != float("inf") else None


def _evidence(reason: str, ctl: Optional[Dict[str, Any]]) -> List[str]:
    """Only facts that are counters held since the board started. A live current or speed reading is deliberately NOT quoted: after the stop the drive is idle, so the reading
    would say "no current" about a moment that is already over and would be mistaken for what happened during the drive."""
    out: List[str] = []
    if reason in ("RPM_LOSS", "SENSOR_INVALID", "OVERSPEED") and ctl:
        acc, age, rc = _num(ctl.get("hall_acc")), _num(ctl.get("hall_age_ms")), _num(ctl.get("hall_rc"))
        if acc is not None:
            if acc == 0:
                out.append("The board has counted no Hall pulse since it started.")
            else:
                s = f"The board has counted {int(acc)} Hall pulse{'s' if acc != 1 else ''} since it started"
                out.append(s + (f"; the last one was {age / 1000:.1f} s before this reading." if age is not None and age > 0 else "."))
        if rc is not None and rc > 0:
            out.append(f"{int(rc)} brief Hall-line edges since start were rejected as noise (some are normal while the motor is driven; a high count with the motor stopped points at the wiring).")
    return out


def explain_trip(reason: Optional[str], fault_mask: Optional[int], drive: Optional[str], ctl: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """The operator-facing explanation of a latched trip, or None when nothing is latched. A reason this module does not know is reported as it came, never guessed."""
    if not reason or reason == "NONE":
        return None
    entry = _CATALOG.get(reason)
    stopped = (drive or "").upper() == "IDLE"
    condition = ("The motor is stopped (drive IDLE) and stays stopped." if stopped
                 else f"The device reports drive {drive or 'unknown'}: press STOP, the firmware should already have stopped the drive.")
    others = [n for n in decode_fault_mask(fault_mask) if n != reason]
    recovery = ("Restart the controller. This trip does not clear by itself, and the motor stays stopped until it does." if reason == "OUTPUT_INIT_FAULT" else _RECOVERY)
    base = {"reason": reason, "motor_condition": condition, "other_causes": others, "recovery": recovery,
            "evidence": _evidence(reason, ctl), "authority": "firmware safety monitor",
            "never_restarts": True}
    if entry is None:
        return {**base, "title": f"Protective trip: {reason}", "what_happened": f"The firmware latched a protective trip with the reason {reason}.",
                "why": "This reason has no description in the application yet; the device's own reason is shown unchanged.", "how_to_resolve": []}
    return {**base, "title": entry["title"], "what_happened": entry["what"], "why": entry["why"], "how_to_resolve": list(entry["resolve"])}
