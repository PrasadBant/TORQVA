"""One normalised, provenance-labelled view of the latest telemetry.

Every measurement carries exactly one source classification:

  MEASURED     a fresh, valid sensor reading reported by the device
  DERIVED      computed from MEASURED inputs by a stated formula (inputs, method and window are listed)
  ESTIMATED    a model estimate. No estimation model has been validated for this motor, so nothing is ESTIMATED today; the reason is reported.
  COMMANDED    what the device was told to do (duty, setpoint), never evidence of what the motor did
  SIMULATED    produced by the software simulator (simulation mode only)
  STALE        a reading that was valid but is older than the freshness limit; the old value is shown with its age, never as live
  UNAVAILABLE  no valid value exists; the reason is stated. Never replaced by zero or a nominal value.

The device model (``telemetry/device_state.py``) is left untouched so the wire and snapshot contracts stay stable. Two of its labels are corrected
here, at the presentation layer:
  * ``power`` is stored with origin ``device_measurement`` but is V x I computed by the backend: classified DERIVED with voltage and current as inputs.
  * ``vibration`` is the standard deviation of the TOTAL acceleration magnitude over the last 20 samples, not vibration RMS: it is labelled as such.

Nothing in this module talks to the device.
"""
from __future__ import annotations

import math
import time
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

MEASURED, DERIVED, ESTIMATED, COMMANDED, SIMULATED, STALE, UNAVAILABLE = (
    "MEASURED", "DERIVED", "ESTIMATED", "COMMANDED", "SIMULATED", "STALE", "UNAVAILABLE")
SOURCES = (MEASURED, DERIVED, ESTIMATED, COMMANDED, SIMULATED, STALE, UNAVAILABLE)

# Freshness limits are the device model's own (telemetry/device_state.py): fast signals 2 s, slow (temperature) 5 s, acceleration 2 s.
FAST_STALE_S = 2.0
SLOW_STALE_S = 5.0

LABELS = {
    "rpm": ("Shaft speed", "rpm"), "current": ("Motor current", "A"), "voltage": ("Bus voltage", "V"), "power": ("Electrical input power", "W"),
    "energy": ("Electrical energy", "J"), "housing": ("Housing temperature", "°C"), "ambient": ("Ambient temperature", "°C"),
    "heating_rate": ("Heating rate", "°C/min"), "speed_stability": ("Speed stability (coefficient of variation)", "%"),
    "acceleration": ("Acceleration magnitude (includes gravity)", "g"), "accel_variability": ("Acceleration magnitude variability (std-dev, not vibration RMS)", "g"),
    "duty": ("PWM duty", "%"), "setpoint": ("Speed setpoint", "rpm"), "vib_rms": ("Vibration RMS", "g"),
}

# Why no fallback exists for a signal when its sensor is unavailable. These are statements about this repository, not about physics in general.
NO_FALLBACK = {
    "rpm": "no validated speed-estimation model exists for this motor; PWM duty is a command and is never used as measured speed",
    "current": "no validated electrical model of this motor exists to estimate current",
    "voltage": "no independent supply-voltage measurement exists; the nominal 24 V supply rating is never used as a measured value",
    "housing": "no calibrated thermal model of this motor exists to estimate housing temperature",
    "ambient": "the optional ambient probe is the only ambient source",
    "acceleration": "the ADXL345 is the only motion sensor; no substitute exists",
}

UNITS_OK = {k: v[1] for k, v in LABELS.items()}


def num(v: float) -> str:
    """Readable fixed-point text for a value (never scientific notation): 1300, 23.7, 1.08, 0.012."""
    a = abs(v)
    d = 0 if a >= 100 else 1 if a >= 10 else 2 if a >= 1 else 3
    return f"{v:.{d}f}"


def _finite(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _m(key: str, source: str, value: Optional[float] = None, *, at: Optional[float] = None, age_s: Optional[float] = None, inputs: Sequence[str] = (),
       method: Optional[str] = None, uncertainty: Optional[Dict[str, Any]] = None, reason: Optional[str] = None, note: Optional[str] = None,
       extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    label, unit = LABELS.get(key, (key, ""))
    out: Dict[str, Any] = {"key": key, "label": label, "unit": unit, "source": source, "value": value if source != UNAVAILABLE else None,
                           "measured_at": at, "age_s": None if age_s is None else round(age_s, 2), "inputs": list(inputs)}
    if method:
        out["method"] = method
    if uncertainty:
        out["uncertainty"] = uncertainty
    if reason:
        out["reason"] = reason
    if note:
        out["note"] = note
    if extra:
        out.update(extra)
    return out


# ------------------------------------------------------------------------------------------------------------ derived quantities (pure)

def integrate_energy(points: Iterable[Tuple[float, Optional[float]]], max_gap_s: float = FAST_STALE_S) -> Dict[str, Any]:
    """Trapezoidal integral of power (W) over time (s). A gap longer than ``max_gap_s`` or a missing sample is never bridged:
    the integral restarts after it and the uncovered time is reported, so energy is never inflated by interpolation."""
    energy, covered, gaps = 0.0, 0.0, 0
    prev: Optional[Tuple[float, float]] = None
    first_t: Optional[float] = None
    last_t: Optional[float] = None
    for t, p in points:
        if not _finite(t):
            continue
        first_t = t if first_t is None else first_t
        last_t = t
        if not _finite(p):
            if prev is not None:
                gaps += 1
            prev = None
            continue
        if prev is not None:
            dt = t - prev[0]
            if 0 < dt <= max_gap_s:
                energy += 0.5 * (p + prev[1]) * dt
                covered += dt
            elif dt > max_gap_s:
                gaps += 1
        prev = (t, float(p))
    span = 0.0 if first_t is None or last_t is None else last_t - first_t
    return {"energy_j": energy, "covered_s": covered, "span_s": span, "gaps": gaps}


def linear_slope(points: Sequence[Tuple[float, float]]) -> Optional[Dict[str, float]]:
    """Least-squares slope (units/s) with its standard error and the number of points. None for fewer than 3 points or no time spread."""
    n = len(points)
    if n < 3:
        return None
    mt = sum(t for t, _ in points) / n
    my = sum(y for _, y in points) / n
    sxx = sum((t - mt) ** 2 for t, _ in points)
    if sxx <= 0:
        return None
    b = sum((t - mt) * (y - my) for t, y in points) / sxx
    a = my - b * mt
    resid = sum((y - (a + b * t)) ** 2 for t, y in points)
    se = math.sqrt(resid / (n - 2) / sxx) if n > 2 else float("nan")
    return {"slope": b, "stderr": se, "n": float(n), "span_s": points[-1][0] - points[0][0]}


def one_per_second(points: Iterable[Tuple[float, Optional[float]]]) -> List[Tuple[float, float]]:
    """The last valid value in each whole second. Housing temperature repeats on every fast frame (10 Hz) until the next slow frame (1 Hz),
    so regressing the raw rows would over-weight repeats; one sample per second matches the sensor's own update rate."""
    buckets: Dict[int, Tuple[float, float]] = {}
    for t, v in points:
        if _finite(t) and _finite(v):
            buckets[int(t)] = (float(t), float(v))
    return [buckets[k] for k in sorted(buckets)]


def heating_rate(points: Iterable[Tuple[float, Optional[float]]], window_s: float = 120.0, min_points: int = 10, min_span_s: float = 30.0) -> Dict[str, Any]:
    """Housing temperature slope over the last ``window_s`` seconds, in °C/min, with its standard error. Unavailable (with the reason) when
    there are too few distinct samples or too short a span to fit a line."""
    pts = one_per_second(points)
    if pts:
        lo = pts[-1][0] - window_s
        pts = [p for p in pts if p[0] >= lo]
    if len(pts) < min_points or (pts[-1][0] - pts[0][0]) < min_span_s:
        return {"available": False, "reason": f"needs at least {min_points} temperature samples over {int(min_span_s)} s; have {len(pts)}"
                + (f" over {pts[-1][0] - pts[0][0]:.0f} s" if pts else "")}
    fit = linear_slope(pts)
    if fit is None:
        return {"available": False, "reason": "temperature samples have no time spread"}
    return {"available": True, "value": fit["slope"] * 60.0, "stderr": fit["stderr"] * 60.0, "n": int(fit["n"]), "span_s": fit["span_s"]}


def speed_stability(points: Iterable[Tuple[float, Optional[float]]], window_s: float = 10.0, min_points: int = 20) -> Dict[str, Any]:
    """Coefficient of variation (std/mean, %) of MEASURED speed over the last ``window_s`` seconds. Needs a running shaft (mean > 0)."""
    pts = [(t, float(v)) for t, v in points if _finite(t) and _finite(v)]
    if pts:
        lo = pts[-1][0] - window_s
        pts = [p for p in pts if p[0] >= lo]
    if len(pts) < min_points:
        return {"available": False, "reason": f"needs {min_points} valid speed samples in {int(window_s)} s; have {len(pts)}"}
    vals = [v for _, v in pts]
    mean = sum(vals) / len(vals)
    if mean <= 0:
        return {"available": False, "reason": "the shaft is not turning (measured speed 0 rpm), so speed stability is undefined"}
    std = math.sqrt(sum((v - mean) ** 2 for v in vals) / len(vals))
    return {"available": True, "value": 100.0 * std / mean, "mean_rpm": mean, "std_rpm": std, "n": len(vals)}


# ------------------------------------------------------------------------------------------------------------ physical normalisation

def _reading(key: str, v: Optional[Dict[str, Any]], now_unix: float, stale_s: float) -> Dict[str, Any]:
    if v is None:
        return _m(key, UNAVAILABLE, reason="no frame carrying this reading has been received", extra={"fallback": {"available": False, "reason": NO_FALLBACK.get(key, "no substitute exists")}})
    if v.get("origin") == "unavailable":
        return _m(key, UNAVAILABLE, reason=v.get("note") or "this firmware does not report it", extra={"fallback": {"available": False, "reason": NO_FALLBACK.get(key, "no substitute exists")}})
    at = v.get("received_unix")
    age = None if not _finite(at) else max(0.0, now_unix - at)
    if not v.get("valid") or not _finite(v.get("value")):
        return _m(key, UNAVAILABLE, at=at, age_s=age, reason="the sensor reported this reading as invalid (quality bit clear or out of range)",
                  extra={"fallback": {"available": False, "reason": NO_FALLBACK.get(key, "no substitute exists")}})
    if v.get("stale") or (age is not None and age > stale_s):
        return _m(key, STALE, float(v["value"]), at=at, age_s=age, reason=f"last valid reading is {age:.1f} s old (limit {stale_s:.0f} s)" if age is not None else "reading is stale")
    return _m(key, MEASURED, float(v["value"]), at=at, age_s=age, inputs=[key])


def normalize_physical(snapshot: Dict[str, Any], history: Sequence[Dict[str, Any]], accel_history: Sequence[Tuple[float, Optional[float]]] = (),
                       now_unix: Optional[float] = None) -> Dict[str, Any]:
    """Normalised view of the physical device. ``history`` is DeviceModel.history (wall-clock rows); ``accel_history`` is (wall, magnitude|None)."""
    now_unix = time.time() if now_unix is None else now_unix
    vals = snapshot.get("values") or {}
    out: Dict[str, Dict[str, Any]] = {}
    for k in ("rpm", "current", "voltage", "housing", "ambient"):
        out[k] = _reading(k, vals.get(k), now_unix, SLOW_STALE_S if k in ("housing", "ambient") else FAST_STALE_S)

    # Power: DERIVED from voltage x current (the backend multiplies them; the firmware's own p field is not used by the device model).
    v, i = out["voltage"], out["current"]
    if v["source"] == MEASURED and i["source"] == MEASURED:
        out["power"] = _m("power", DERIVED, v["value"] * i["value"], at=min(v["measured_at"] or now_unix, i["measured_at"] or now_unix),
                          age_s=max(v["age_s"] or 0, i["age_s"] or 0), inputs=["voltage", "current"], method="P = V × I",
                          uncertainty={"kind": "propagated", "note": "INA219 calibration uncertainty is not characterised in this repository"})
    else:
        missing = [n for n, x in (("voltage", v), ("current", i)) if x["source"] != MEASURED]
        out["power"] = _m("power", UNAVAILABLE, inputs=["voltage", "current"], method="P = V × I", reason=f"needs fresh measured voltage and current; not available: {', '.join(missing)}")

    rows = list(history)
    pw = [(h.get("t"), h.get("power")) for h in rows]
    e = integrate_energy(pw)
    if e["covered_s"] > 0:
        out["energy"] = _m("energy", DERIVED, e["energy_j"], at=rows[-1].get("t") if rows else None, inputs=["power"],
                           method="trapezoidal integral of P = V × I; gaps longer than 2 s are not bridged",
                           extra={"window": {"covered_s": round(e["covered_s"], 1), "span_s": round(e["span_s"], 1), "gaps": e["gaps"], "basis": "bounded in-memory history (about 6 minutes)"}})
    else:
        out["energy"] = _m("energy", UNAVAILABLE, inputs=["power"], reason="no interval with consecutive valid power samples in the in-memory history")

    hr = heating_rate([(h.get("t"), h.get("housing")) for h in rows])
    if hr["available"] and out["housing"]["source"] in (MEASURED, STALE):
        src = DERIVED if out["housing"]["source"] == MEASURED else STALE
        out["heating_rate"] = _m("heating_rate", src, hr["value"], at=out["housing"]["measured_at"], inputs=["housing"],
                                 method=f"least-squares slope of housing temperature, one sample per second, last {int(hr['span_s'])} s ({hr['n']} samples)",
                                 uncertainty={"kind": "standard_error", "value": hr["stderr"], "unit": "°C/min"})
    else:
        out["heating_rate"] = _m("heating_rate", UNAVAILABLE, inputs=["housing"], reason=hr.get("reason") if not hr["available"] else "housing temperature is not available")

    ss = speed_stability([(h.get("t"), h.get("rpm")) for h in rows])
    if ss["available"] and out["rpm"]["source"] == MEASURED:
        out["speed_stability"] = _m("speed_stability", DERIVED, ss["value"], at=out["rpm"]["measured_at"], inputs=["rpm"],
                                    method=f"std/mean of measured speed over the last 10 s ({ss['n']} samples)",
                                    extra={"mean_rpm": round(ss["mean_rpm"], 1), "std_rpm": round(ss["std_rpm"], 2)})
    else:
        out["speed_stability"] = _m("speed_stability", UNAVAILABLE, inputs=["rpm"], reason=ss.get("reason") if not ss["available"] else "measured speed is not fresh")

    acc = vals.get("acceleration")
    out["acceleration"] = _reading("acceleration", acc, now_unix, FAST_STALE_S)
    if out["acceleration"]["source"] != UNAVAILABLE:
        out["acceleration"]["note"] = "total magnitude including gravity (about 1 g at rest); not vibration"
    mags = [m for _, m in list(accel_history)[-20:] if _finite(m)]
    if out["acceleration"]["source"] == MEASURED and len(mags) >= 2:
        mean = sum(mags) / len(mags)
        sd = math.sqrt(sum((x - mean) ** 2 for x in mags) / len(mags))
        out["accel_variability"] = _m("accel_variability", DERIVED, sd, at=out["acceleration"]["measured_at"], inputs=["acceleration"],
                                      method=f"standard deviation of the total acceleration magnitude over the last {len(mags)} samples",
                                      note="a proxy for motion variability, not vibration RMS and not frequency-resolved")
    else:
        out["accel_variability"] = _m("accel_variability", UNAVAILABLE, inputs=["acceleration"], reason="needs at least 2 fresh accelerometer samples")
    out["vib_rms"] = _m("vib_rms", UNAVAILABLE, reason="the firmware does not measure vibration RMS or shaft-order harmonics",
                        extra={"fallback": {"available": False, "reason": "acceleration magnitude variability is reported separately and is not a substitute"}})

    for k in ("duty", "setpoint"):
        c = vals.get(k)
        if c is None or not _finite(c.get("value")):
            out[k] = _m(k, UNAVAILABLE, reason="no command state reported yet")
        else:
            at = c.get("received_unix") or snapshot.get("last_rx_unix")
            out[k] = _m(k, COMMANDED if not c.get("stale") else STALE, float(c["value"]), at=at, age_s=None if not _finite(at) else now_unix - at,
                        note="what the device was told to do, not evidence of what the motor did")
    return out


def normalize_simulated(sample: Optional[Dict[str, Any]], sim_t: Optional[float] = None) -> Dict[str, Any]:
    """Normalised view of the latest SIMULATED telemetry sample. Every value is SIMULATED; nothing here is a physical measurement."""
    out: Dict[str, Dict[str, Any]] = {}
    sample = sample or {}
    for k in ("rpm", "current", "voltage", "housing", "vib_rms"):
        x = sample.get(k)
        out[k] = _m(k, SIMULATED, float(x), at=sample.get("t"), inputs=[k]) if _finite(x) else _m(k, UNAVAILABLE, reason="no simulation is running" if not sample else "not produced by the simulator")
    if out["voltage"]["source"] == SIMULATED and out["current"]["source"] == SIMULATED:
        out["power"] = _m("power", SIMULATED, out["voltage"]["value"] * out["current"]["value"], at=sample.get("t"), inputs=["voltage", "current"], method="P = V × I (simulated inputs)")
    else:
        out["power"] = _m("power", UNAVAILABLE, reason="needs simulated voltage and current")
    for k in ("duty", "setpoint"):
        x = sample.get(k)
        out[k] = _m(k, COMMANDED, float(x), at=sample.get("t"), note="simulated command state") if _finite(x) else _m(k, UNAVAILABLE, reason="no simulation is running")
    return out


def availability(meas: Dict[str, Dict[str, Any]]) -> Dict[str, List[str]]:
    """Keys grouped by source, for readiness and for the Copilot context."""
    out: Dict[str, List[str]] = {s: [] for s in SOURCES}
    for k, m in meas.items():
        out.setdefault(m["source"], []).append(k)
    return out
