"""Sensor calibration: guided, host-side, never silent.

What calibration is here
  A validated linear correction (``corrected = gain * raw + offset``) fitted from reference comparisons, stored per DEVICE + SENSOR CHANNEL + CONFIGURATION IDENTITY
  with a history, and restorable. It is published as a separately labelled DERIVED value. The firmware's protections, the recordings and every analytics page keep
  working on the raw MEASURED value: calibration never rewrites telemetry.

What it is not
  * The pulses-per-revolution constant and the INA219 shunt value are compile-time constants of the firmware. A host fit for them is a PROPOSAL for the
    Firmware Manager, shown with the constant to change; it is never applied by this module.
  * A reference that is stale, simulated, unstable, in the wrong unit or too narrow is refused. A refused calibration never touches the stored one.
  * One point is never treated as enough for gain and offset together.
  * The microphone is calibrated only in relative dBFS (a noise baseline). Sound pressure level needs an acoustic reference level; without one none is claimed.
  * The RC522 reader has no numerical calibration; its check is functional (Peripheral configuration).
"""
from __future__ import annotations

import json
import math
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from torqva.intelligence.snapshots import write_json_atomic
from torqva.device import hardware_registry as hr

MAX_HISTORY = 40
MIN_STABLE_SAMPLES = 5


class CalibrationError(ValueError):
    def __init__(self, code: str, message: str, status: int = 422):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


# Per channel: unit, history signal, the kind of fit, minimum points, minimum span (of the reference), plausibility bounds. Bounds are engineering judgement
# (a correction far outside them points at a wrong reference or a faulty part, not at calibration), not datasheet values.
CHANNELS: Dict[str, Dict[str, Any]] = {
    "a3144.rpm": {"sensor": "a3144", "label": "Shaft speed (Hall)", "unit": "rpm", "signal": "rpm", "kind": "ppr", "min_points": 2, "min_span": 300.0,
                  "gain": (0.2, 12.5), "offset": (0.0, 0.0), "tolerance": 0.02, "reference": "an external tachometer (optical or contact) reading the same shaft"},
    "ina219.voltage": {"sensor": "ina219", "label": "DC bus voltage", "unit": "V", "signal": "voltage", "kind": "linear", "min_points": 2, "min_span": 4.0,
                       "gain": (0.8, 1.25), "offset": (-1.0, 1.0), "tolerance": 0.15, "reference": "a calibrated voltmeter across the same supply terminals"},
    "ina219.current": {"sensor": "ina219", "label": "Motor current", "unit": "A", "signal": "current", "kind": "linear", "min_points": 2, "min_span": 0.5,
                       "gain": (0.7, 1.4), "offset": (-0.5, 0.5), "tolerance": 0.10, "reference": "a clamp or series ammeter in the motor supply lead", "needs_shunt": True},
    "ds18b20.housing": {"sensor": "ds18b20", "label": "Motor housing temperature", "unit": "°C", "signal": "housing", "kind": "linear", "min_points": 1, "min_span": 0.0,
                        "gain": (0.98, 1.02), "offset": (-3.0, 3.0), "tolerance": 0.5, "reference": "a reference thermometer in contact with the same spot"},
    "adxl345.x": {"sensor": "adxl345", "label": "Accelerometer X axis", "unit": "g", "signal": "accel_x", "kind": "linear", "min_points": 2, "min_span": 1.5,
                  "gain": (0.9, 1.1), "offset": (-0.25, 0.25), "tolerance": 0.05, "reference": "known orientations: the axis pointing up (+1 g) and down (−1 g)"},
    "adxl345.y": {"sensor": "adxl345", "label": "Accelerometer Y axis", "unit": "g", "signal": "accel_y", "kind": "linear", "min_points": 2, "min_span": 1.5,
                  "gain": (0.9, 1.1), "offset": (-0.25, 0.25), "tolerance": 0.05, "reference": "known orientations: the axis pointing up (+1 g) and down (−1 g)"},
    "adxl345.z": {"sensor": "adxl345", "label": "Accelerometer Z axis", "unit": "g", "signal": "accel_z", "kind": "linear", "min_points": 2, "min_span": 1.5,
                  "gain": (0.9, 1.1), "offset": (-0.25, 0.25), "tolerance": 0.05, "reference": "known orientations: the axis pointing up (+1 g) and down (−1 g)"},
    "inmp441.baseline": {"sensor": "inmp441", "label": "Acoustic noise baseline", "unit": "dBFS", "signal": "sound_dbfs", "kind": "baseline", "min_points": 1, "min_span": 0.0,
                         "gain": (1.0, 1.0), "offset": (-120.0, 0.0), "tolerance": 3.0, "reference": "a quiet room with the motor stopped (relative level, not dB SPL)"},
}
SENSOR_CHANNELS: Dict[str, List[str]] = {}
for _k, _c in CHANNELS.items():
    SENSOR_CHANNELS.setdefault(_c["sensor"], []).append(_k)

# Accepted reference units and their conversion to the channel's unit.
_UNITS: Dict[str, Dict[str, Callable[[float], float]]] = {
    "V": {"V": lambda x: x, "mV": lambda x: x / 1000.0},
    "A": {"A": lambda x: x, "mA": lambda x: x / 1000.0},
    "°C": {"°C": lambda x: x, "C": lambda x: x, "K": lambda x: x - 273.15, "°F": lambda x: (x - 32.0) * 5.0 / 9.0, "F": lambda x: (x - 32.0) * 5.0 / 9.0},
    "g": {"g": lambda x: x, "m/s²": lambda x: x / 9.80665, "m/s2": lambda x: x / 9.80665},
    "rpm": {"rpm": lambda x: x, "RPM": lambda x: x, "rps": lambda x: x * 60.0, "Hz": lambda x: x * 60.0},
    "dBFS": {"dBFS": lambda x: x},
}


def to_channel_unit(channel: str, value: Any, unit: Optional[str]) -> float:
    spec = CHANNELS[channel]
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise CalibrationError("BAD_VALUE", "the value is not a number")
    if not math.isfinite(v):
        raise CalibrationError("BAD_VALUE", "the value is not finite")
    conv = _UNITS[spec["unit"]]
    if unit is None or unit == "":
        unit = spec["unit"]
    if unit not in conv:
        raise CalibrationError("BAD_UNIT", f"{channel}: the unit '{unit}' is not valid for {spec['label']} (use {', '.join(conv)})")
    return conv[unit](v)


# --------------------------------------------------------------------------------------------------------------------------------------------------
# Measurement capture from the device's own history buffer (live, fresh, physical only)
# --------------------------------------------------------------------------------------------------------------------------------------------------
def capture(channel: str, snap: Dict[str, Any], series: List[List[Any]], seconds: float) -> Dict[str, Any]:
    """Mean and spread of the last ``seconds`` of a channel. Refuses simulated, stale, unavailable or unstable measurements; says why."""
    spec = CHANNELS.get(channel)
    if spec is None:
        raise CalibrationError("UNKNOWN_CHANNEL", "unknown calibration channel", 404)
    if snap.get("origin") != "physical_device":
        raise CalibrationError("NOT_PHYSICAL", "calibration needs a physical device: simulated or absent measurements are never used", 409)
    if not snap.get("telemetry_fresh"):
        raise CalibrationError("STALE", "telemetry is stale; a calibration measurement must be live", 409)
    if (snap.get("sensor_status") or {}).get(_status_key(channel), "unavailable") != "valid":
        raise CalibrationError("SENSOR_UNAVAILABLE", f"{spec['label']} is not reporting valid readings right now", 409)
    pts = [float(p[1]) for p in series if p[1] is not None and isinstance(p[1], (int, float)) and math.isfinite(float(p[1]))]
    if len(pts) < MIN_STABLE_SAMPLES:
        raise CalibrationError("TOO_FEW_SAMPLES", f"only {len(pts)} valid samples in the last {seconds:g} s (need {MIN_STABLE_SAMPLES}); hold the condition steady and retry", 409)
    mean = sum(pts) / len(pts)
    sd = math.sqrt(sum((x - mean) ** 2 for x in pts) / (len(pts) - 1)) if len(pts) > 1 else 0.0
    # Stability: spread small against the channel's own tolerance or against the value.
    stable = sd <= max(spec["tolerance"], 0.01 * abs(mean))
    return {"channel": channel, "unit": spec["unit"], "mean": mean, "std": sd, "n": len(pts), "seconds": seconds, "stable": stable,
            "min": min(pts), "max": max(pts), "provenance": "MEASURED",
            "note": None if stable else f"the reading moved by ±{sd:.3g} {spec['unit']} over {seconds:g} s: not stable enough to calibrate against"}


def _status_key(channel: str) -> str:
    return {"a3144.rpm": "rpm", "ina219.voltage": "voltage", "ina219.current": "current", "ds18b20.housing": "housing", "adxl345.x": "acceleration", "adxl345.y": "acceleration",
            "adxl345.z": "acceleration", "inmp441.baseline": "microphone"}[channel]


# --------------------------------------------------------------------------------------------------------------------------------------------------
# Fitting and validation
# --------------------------------------------------------------------------------------------------------------------------------------------------
def _rmse(errs: List[float]) -> float:
    return math.sqrt(sum(e * e for e in errs) / len(errs)) if errs else float("nan")


def preview(channel: str, points: List[Dict[str, Any]], context: Optional[Dict[str, Any]] = None, source_facts: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Fit and validate. Pure. ``points``: [{reference, measured, unit?, std?, n?, stable?}] with ``measured`` captured from the device (channel unit)."""
    spec = CHANNELS.get(channel)
    if spec is None:
        raise CalibrationError("UNKNOWN_CHANNEL", "unknown calibration channel", 404)
    context = context or {}
    facts = source_facts or hr.firmware_source_facts()
    reasons: List[str] = []
    pts: List[Tuple[float, float, float]] = []
    for i, p in enumerate(points or []):
        if spec["kind"] == "baseline":
            ref = float(p.get("reference", 0.0)) if p.get("reference") is not None else 0.0
        else:
            ref = to_channel_unit(channel, p.get("reference"), p.get("unit"))
        try:
            meas = float(p.get("measured"))
        except (TypeError, ValueError):
            raise CalibrationError("BAD_VALUE", f"point {i + 1}: the measured value is missing")
        if not math.isfinite(meas):
            raise CalibrationError("BAD_VALUE", f"point {i + 1}: the measured value is not finite")
        if p.get("stable") is False:
            reasons.append(f"point {i + 1} was captured while the reading was unstable")
        pts.append((ref, meas, float(p.get("std") or 0.0)))
    if len(pts) < spec["min_points"]:
        reasons.append(f"at least {spec['min_points']} reference point(s) are needed for {spec['label']}; got {len(pts)}")
    out: Dict[str, Any] = {"channel": channel, "sensor": spec["sensor"], "label": spec["label"], "unit": spec["unit"], "kind": spec["kind"], "n_points": len(pts),
                           "points": [{"reference": r, "measured": m, "std": s} for r, m, s in pts], "reasons": reasons, "plausibility": "engineering judgement, not a datasheet value",
                           "fit": None, "before": None, "after": None, "uncertainty": None, "firmware_proposal": None, "applies_as": "DERIVED", "passed": False}
    if not pts:
        return out
    if spec["kind"] == "baseline":
        vals = [m for _, m, _ in pts]
        mean = sum(vals) / len(vals)
        sd = max((s for *_, s in pts), default=0.0)
        out["fit"] = {"baseline_dbfs": mean, "sound_pressure_level": "not claimed: no acoustic reference level was provided"}
        if mean <= -119.5:
            reasons.append("the microphone reads digital silence (−120 dBFS): no signal, so there is nothing to baseline")
        if mean >= -1.0:
            reasons.append("the microphone is clipping (near 0 dBFS)")
        if sd > spec["tolerance"]:
            reasons.append(f"the noise floor moved by {sd:.1f} dB; hold the room quiet and retry")
        ref_spl = context.get("reference_spl_db")
        if ref_spl is not None:
            try:
                ref_spl = float(ref_spl)
                out["fit"]["sensitivity_offset_db"] = ref_spl - mean
                out["fit"]["sound_pressure_level"] = f"spl = dBFS + {ref_spl - mean:.1f} (valid only for the reference level used)"
            except (TypeError, ValueError):
                reasons.append("the reference sound level is not a number")
        out["passed"] = not reasons
        return out
    refs = [r for r, _, _ in pts]
    meas = [m for _, m, _ in pts]
    span = max(refs) - min(refs)
    if spec["kind"] == "ppr":
        if any(r <= 0 or m <= 0 for r, m, _ in pts):
            reasons.append("a stationary shaft has no pulses to compare: run the shaft (from Live Monitor) and use a reference speed above zero")
        if span < spec["min_span"] and len(pts) >= 2:
            reasons.append(f"the reference speeds span only {span:.0f} rpm; use points at least {spec['min_span']:.0f} rpm apart")
        if reasons:
            return out
        assumed = float(facts.get("hall_pulses_per_rev") or 1.0)
        est = [assumed * m / r for r, m, _ in pts]
        mean = sum(est) / len(est)
        spread = (max(est) - min(est)) / mean if mean else 1.0
        n = max(1, round(mean))
        gain = sum(r / m for r, m, _ in pts) / len(pts)
        out["fit"] = {"pulses_per_rev_estimate": mean, "pulses_per_rev_integer": n, "assumed_in_firmware": assumed, "spread_pct": spread * 100.0, "gain": gain, "offset": 0.0}
        out["before"] = {"rmse": _rmse([m - r for r, m, _ in pts])}
        out["after"] = {"rmse": _rmse([gain * m - r for r, m, _ in pts])}
        if spread > 0.02:
            reasons.append(f"the pulses-per-revolution estimates disagree by {spread * 100:.1f} % across the points (limit 2 %): check the reference and the pulse counting")
        if abs(mean - n) / n > 0.03:
            reasons.append(f"the estimate {mean:.2f} is not close to a whole number of magnets (nearest {n}): the reference or the pulse signal is inconsistent")
        if not (1 <= n <= 12):
            reasons.append("the implied number of pulses per revolution is outside 1 to 12")
        if n == round(assumed) and abs(mean - assumed) / assumed <= 0.02:
            out["note"] = "the firmware's pulses-per-revolution constant already matches this reference"
        else:
            out["firmware_proposal"] = {"constant": "HALL_PULSES_PER_REV", "file": "firmware/src/drivers/config_pins.h", "current": assumed, "proposed": float(n),
                                        "how": "Change the constant, then compile and deploy through Firmware Manager. Until then the host-side factor below is available as a DERIVED value only."}
        out["uncertainty"] = {"k1": spread * 100.0, "unit": "% (spread between points)"}
        out["passed"] = not reasons
        return out
    # linear
    if len(pts) == 1:
        r, m, _ = pts[0]
        gain, offset = 1.0, r - m
        out["fit"] = {"gain": gain, "offset": offset, "method": "offset only (one point): valid near this value, not across the range"}
        out["uncertainty"] = {"k1": max(pts[0][2], 0.0), "unit": spec["unit"], "note": "one point cannot show whether the error is an offset or a gain"}
    else:
        if span < spec["min_span"]:
            reasons.append(f"the reference values span only {span:.3g} {spec['unit']}; use points at least {spec['min_span']:g} {spec['unit']} apart")
        mx, my = sum(meas) / len(meas), sum(refs) / len(refs)
        sxx = sum((m - mx) ** 2 for m in meas)
        if sxx < 1e-12:
            reasons.append("the measured values are all the same, so no correction can be fitted")
            return out
        gain = sum((m - mx) * (r - my) for r, m in zip(refs, meas)) / sxx
        offset = my - gain * mx
        resid = [gain * m + offset - r for r, m in zip(refs, meas)]
        dof = max(len(pts) - 2, 1)
        sres = math.sqrt(sum(e * e for e in resid) / dof) if len(pts) > 2 else 0.0
        out["fit"] = {"gain": gain, "offset": offset, "method": "least squares, reference = gain × measured + offset"}
        out["uncertainty"] = {"k1": max(sres, max((s for *_, s in pts), default=0.0)), "unit": spec["unit"], "note": "residual of the fit and the largest capture spread; 1 sigma"}
        if len(pts) == 2:
            out["uncertainty"]["note"] = "two points fit exactly, so there is no residual to estimate the uncertainty from; add a third point to check linearity"
    g, o = out["fit"]["gain"], out["fit"]["offset"]
    out["before"] = {"rmse": _rmse([m - r for r, m, _ in pts]), "max_abs": max(abs(m - r) for r, m, _ in pts)}
    out["after"] = {"rmse": _rmse([g * m + o - r for r, m, _ in pts]), "max_abs": max(abs(g * m + o - r) for r, m, _ in pts)}
    lo, hi = spec["gain"]
    if not (lo <= g <= hi):
        reasons.append(f"the fitted gain {g:.4g} is outside the plausible range {lo:g} to {hi:g}: a correction this large points at a wrong reference or a faulty part")
    lo, hi = spec["offset"]
    if not (lo <= o <= hi):
        reasons.append(f"the fitted offset {o:.4g} {spec['unit']} is outside the plausible range {lo:g} to {hi:g}")
    if out["after"]["rmse"] > out["before"]["rmse"] + 1e-12:
        reasons.append("the correction would make the readings worse against the reference")
    if out["before"]["rmse"] <= spec["tolerance"] * 0.1:
        out["note"] = "the sensor already agrees with the reference to well within tolerance; a correction would add nothing"
    if spec.get("needs_shunt"):
        want = facts.get("shunt_ohm")
        got = context.get("shunt_ohm_confirmed")
        try:
            got_f = float(got) if got is not None else None
        except (TypeError, ValueError):
            got_f = None
        if got_f is None:
            reasons.append("confirm the physical shunt resistance first: the current scale depends on it")
        elif want and abs(got_f - want) / want > 0.01:
            reasons.append(f"the confirmed shunt ({got_f:g} Ω) differs from the firmware's configured shunt ({want:g} Ω): the gain would absorb a configuration error. Change TORQVA_SHUNT_OHM through Firmware Manager instead.")
        out["shunt"] = {"configured_ohm": want, "confirmed_ohm": got_f}
    out["passed"] = not reasons
    return out


# --------------------------------------------------------------------------------------------------------------------------------------------------
# Store
# --------------------------------------------------------------------------------------------------------------------------------------------------
def config_identity(channel: str, device_id: Optional[str], firmware: Optional[str], facts: Optional[Dict[str, Any]] = None, pin_sig: Optional[str] = None) -> Dict[str, Any]:
    facts = facts or hr.firmware_source_facts()
    spec = CHANNELS[channel]
    table = hr.pin_table()
    pins = sorted(f"{r['signal']}={r['gpio']}" for r in table["rows"] if r["component"] == spec["sensor"])
    ident = {"device_id": device_id, "sensor": spec["sensor"], "pins": pins}
    if spec["sensor"] == "ina219":
        ident.update(shunt_ohm=facts.get("shunt_ohm"), address=facts.get("ina219_addr"))
    if spec["sensor"] == "a3144":
        ident.update(pulses_per_rev=facts.get("hall_pulses_per_rev"))
    if spec["sensor"] == "adxl345":
        ident.update(address=facts.get("adxl345_addr"))
    return {"identity": ident, "firmware": firmware}


class CalibrationStore:
    def __init__(self, path: Optional[str] = None, clock: Callable[[], float] = time.time):
        self.path = Path(path) if path else None
        self._clock = clock
        self._lock = threading.RLock()
        self._data: Dict[str, Dict[str, Any]] = {}          # channel -> {"active": id|None, "history": [records]}
        self.load_problem: Optional[str] = None
        if self.path and self.path.exists():
            try:
                d = json.loads(self.path.read_text(encoding="utf-8"))
                if not (isinstance(d, dict) and isinstance(d.get("channels"), dict)):
                    raise ValueError("the file does not hold a calibration record")
                self._data = d["channels"]
            except (OSError, ValueError) as e:
                self._set_aside(str(e))

    def _set_aside(self, why: str) -> None:
        """An unreadable record is kept, not overwritten: the next save would otherwise replace calibration history that may still be recoverable by hand."""
        keep = self.path.with_name(self.path.name + f".unreadable-{int(self._clock())}")
        try:
            os.replace(self.path, keep)
            self.load_problem = f"The saved calibration file could not be read ({why}). It was kept as {keep.name}; calibration starts empty."
        except OSError:
            self.load_problem = f"The saved calibration file could not be read ({why}) and could not be set aside."

    def _save(self) -> bool:
        """False when the file could not be written: the calibration applies until the backend stops, and the caller says so."""
        return not self.path or write_json_atomic(self.path, {"version": 1, "channels": self._data}, prefix="calibration.", indent=1)

    def _bucket(self, channel: str) -> Dict[str, Any]:
        return self._data.setdefault(channel, {"active": None, "history": []})

    def active(self, channel: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            b = self._data.get(channel)
            if not b or not b.get("active"):
                return None
            return next((r for r in b["history"] if r["id"] == b["active"]), None)

    def history(self, channel: str) -> List[Dict[str, Any]]:
        with self._lock:
            return list(reversed((self._data.get(channel) or {}).get("history", [])))

    def save(self, channel: str, pv: Dict[str, Any], user: str, device_id: Optional[str], firmware: Optional[str], facts: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Persist a validated preview. A preview that did not pass is refused and nothing stored changes."""
        if not pv.get("passed"):
            raise CalibrationError("VALIDATION_FAILED", "validation failed; the existing calibration was kept: " + "; ".join(pv.get("reasons") or ["no reason recorded"]))
        rec = {"id": uuid.uuid4().hex[:12], "at": self._clock(), "by": user, "action": "saved", "channel": channel, "sensor": pv["sensor"], "unit": pv["unit"], "kind": pv["kind"],
               "fit": pv["fit"], "before": pv["before"], "after": pv["after"], "uncertainty": pv["uncertainty"], "n_points": pv["n_points"], "points": pv["points"],
               "firmware_proposal": pv.get("firmware_proposal"), "context": {k: v for k, v in (pv.get("shunt") or {}).items()},
               **config_identity(channel, device_id, firmware, facts)}
        with self._lock:
            b = self._bucket(channel)
            for r in b["history"]:
                if r["id"] == b["active"]:
                    r["superseded_at"] = rec["at"]
            b["history"].append(rec)
            b["active"] = rec["id"]
            del b["history"][:-MAX_HISTORY]
            persisted = self._save()
        return {**rec, "persisted": persisted}

    def restore(self, channel: str, record_id: str, user: str) -> Dict[str, Any]:
        with self._lock:
            b = self._data.get(channel) or {"history": []}
            old = next((r for r in b["history"] if r["id"] == record_id), None)
            if old is None:
                raise CalibrationError("NOT_FOUND", "no such calibration record", 404)
            if old.get("id") == b.get("active"):
                raise CalibrationError("ALREADY_ACTIVE", "that calibration is already active", 409)
            rec = {**old, "id": uuid.uuid4().hex[:12], "at": self._clock(), "by": user, "action": "restored", "restored_from": old["id"], "superseded_at": None}
            for r in b["history"]:
                if r["id"] == b["active"]:
                    r["superseded_at"] = rec["at"]
            b["history"].append(rec)
            b["active"] = rec["id"]
            del b["history"][:-MAX_HISTORY]
            persisted = self._save()
        return {**rec, "persisted": persisted}

    def applicability(self, channel: str, device_id: Optional[str], firmware: Optional[str], facts: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Is the active record still valid for what is wired and configured now? 'applicable', 'review' (firmware changed) or 'not_applicable'."""
        rec = self.active(channel)
        if rec is None:
            return {"status": "none", "reasons": []}
        now = config_identity(channel, device_id, firmware, facts)
        reasons: List[str] = []
        status = "applicable"
        old_id, new_id = rec.get("identity") or {}, now["identity"]
        for k in sorted(set(old_id) | set(new_id)):
            if old_id.get(k) != new_id.get(k):
                if k == "device_id" and (not device_id or not old_id.get(k)):
                    continue                                  # offline: identity unknown, not a mismatch
                reasons.append(f"{k} changed: {old_id.get(k)} -> {new_id.get(k)}")
                status = "not_applicable"
        if status == "applicable" and firmware and rec.get("firmware") and firmware != rec["firmware"]:
            status = "review"
            reasons.append(f"firmware changed {rec['firmware']} -> {firmware}; the hardware configuration is unchanged, so review rather than discard")
        return {"status": status, "reasons": reasons}

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return json.loads(json.dumps(self._data))

    def load_snapshot(self, data: Dict[str, Any]) -> None:
        with self._lock:
            self._data = data
            self._save()


def corrected(rec: Optional[Dict[str, Any]], raw: Optional[float]) -> Optional[float]:
    """The DERIVED corrected value, or None (no active record, no raw value, or not a linear record). Never replaces the raw value."""
    if rec is None or raw is None or not isinstance(rec.get("fit"), dict):
        return None
    f = rec["fit"]
    if "gain" in f and "offset" in f:
        return f["gain"] * raw + f["offset"]
    return None
