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
    "energy": ("Electrical energy", "J"), "housing": ("Housing temperature", "°C"),
    "heating_rate": ("Heating rate", "°C/min"), "speed_stability": ("Speed stability (coefficient of variation)", "%"),
    "acceleration": ("Acceleration magnitude (includes gravity)", "g"), "accel_variability": ("Acceleration magnitude variability (std-dev, not vibration RMS)", "g"),
    "vib_peak": ("Vibration peak (dynamic vector)", "g"), "vib_crest": ("Vibration crest factor", ""), "vib_dom_freq": ("Vibration dominant frequency", "Hz"),
    "vib_dom_amp": ("Vibration amplitude at the dominant frequency (RMS)", "g"), "vib_o1": ("Vibration at 1x shaft speed (RMS)", "g"),
    "vib_o2": ("Vibration at 2x shaft speed (RMS)", "g"), "vib_o3": ("Vibration at 3x shaft speed (RMS)", "g"),
        "dynamic_acceleration": ("Dynamic acceleration, gravity removed (5 Hz samples, not vibration RMS)", "g"),
    "duty": ("PWM duty", "%"), "setpoint": ("Speed setpoint", "rpm"), "vib_rms": ("Vibration RMS", "g"),
    "sound_dbfs": ("Acoustic level (relative uncalibrated)", "dBFS"), "sound_rms": ("Acoustic RMS amplitude", "norm"),
    "sound_dom_freq": ("Acoustic dominant frequency", "Hz"), "sound_centroid": ("Acoustic spectral centroid", "Hz"),
    "sound_crest": ("Acoustic crest factor", ""),
}

# Why no fallback exists for a signal when its sensor is unavailable. These are statements about this repository, not about physics in general.
NO_FALLBACK = {
    "rpm": "no validated speed-estimation model exists for this motor; PWM duty is a command and is never used as measured speed",
    "current": "no validated electrical model of this motor exists to estimate current",
    "voltage": "no independent supply-voltage measurement exists; the nominal 24 V supply rating is never used as a measured value",
    "housing": "no calibrated thermal model of this motor exists to estimate housing temperature",
    "acceleration": "the ADXL345 is the only motion sensor; no substitute exists",
    "sound_dbfs": "the INMP441 I2S microphone is the only acoustic sensor; no substitute exists",
    "sound_dom_freq": "the INMP441 I2S FFT spectrum is the only acoustic frequency source",
    "sound_centroid": "the INMP441 I2S FFT spectrum is the only acoustic centroid source",
}

UNITS_OK = {k: v[1] for k, v in LABELS.items()}


def motion_key(mode: str, vals: Optional[Dict[str, Any]] = None) -> str:
    """The motion signal the specialist pages use: the device-computed vibration RMS (400 Hz ADXL345 FIFO) when it is currently available, otherwise the coarse
    acceleration-magnitude variability proxy (physical) or the simulator's vibration (simulation)."""
    if (mode or "").upper() != "PHYSICAL":
        return "vib_rms"
    v = (vals or {}).get("vib_rms")
    return "vib_rms" if v and v.get("source") in (MEASURED, DERIVED) and _finite(v.get("value")) else "accel_variability"


def num(v: float) -> str:
    """Readable fixed-point text for a value (never scientific notation): 1300, 23.7, 1.08, 0.012."""
    a = abs(v)
    d = 0 if a >= 100 else 1 if a >= 10 else 2 if a >= 1 else 3
    return f"{v:.{d}f}"


def _median(xs: Sequence[float]) -> Optional[float]:
    s = sorted(xs)
    n = len(s)
    if not n:
        return None
    return s[n // 2] if n % 2 else 0.5 * (s[n // 2 - 1] + s[n // 2])


def _recent_bus_voltages(history: Sequence[Dict[str, Any]], n: int = 60) -> List[float]:
    """The newest ``n`` plausible bus voltages of the history (newest first). Scans backwards: the history is thousands of rows, asked several times a second."""
    out: List[float] = []
    for r in reversed(history or ()):
        v = r.get("voltage") if isinstance(r, dict) else None
        if _finite(v) and 8.0 <= float(v) < 26.0:
            out.append(float(v))
            if len(out) == n:
                break
    return out


def infer_supply_profile(
    snapshot: Optional[Dict[str, Any]] = None,
    *,
    voltage_val: Optional[float] = None,
    history: Sequence[Dict[str, Any]] = (),
) -> Optional[str]:
    """Infer active DC supply regime ('12V' or '20V') from explicit build/command metadata or valid bus voltage."""
    snap = snapshot or {}
    dev_bld = snap.get("device_build") or {}
    if dev_bld.get("supply_profile") in ("12V", "20V"):
        return str(dev_bld["supply_profile"])
    vprof = str(dev_bld.get("vprof") or "").strip().upper()
    if "12" in vprof:
        return "12V"
    if "20" in vprof or "24" in vprof:
        return "20V"
    if _finite(dev_bld.get("vnom")):
        vn = float(dev_bld["vnom"])
        if 0.0 < vn <= 15.5:
            return "12V"
        if 16.5 <= vn < 26.0:
            return "20V"
    cmd_st = snap.get("command_status") or {}
    if cmd_st.get("supply_profile") in ("12V", "20V"):
        return str(cmd_st["supply_profile"])
    cfg_lim = (snap.get("config") or {}).get("limits") or {}
    if _finite(cfg_lim.get("max_voltage_v")) and 0.0 < float(cfg_lim["max_voltage_v"]) <= 15.5:
        return "12V"
    med_v = _median(_recent_bus_voltages(history))
    probe_v = med_v if med_v is not None else (float(voltage_val) if _finite(voltage_val) else None)
    if probe_v is not None:
        if 8.0 <= probe_v <= 15.5:
            return "12V"
        if 16.5 <= probe_v < 26.0:
            return "20V"
    return None


def _extract_limit_value(limits: Optional[Dict[str, Any]], *keys: str) -> Optional[float]:
    if not isinstance(limits, dict):
        return None
    for k in keys:
        entry = limits.get(k)
        if isinstance(entry, dict):
            if entry.get("enabled", True) and _finite(entry.get("value")):
                return float(entry["value"])
        elif _finite(entry):
            return float(entry)
    return None


def resolve_voltage_bounds(
    limits: Optional[Dict[str, Any]] = None,
    *,
    snapshot: Optional[Dict[str, Any]] = None,
    meas: Optional[Dict[str, Any]] = None,
    history: Sequence[Dict[str, Any]] = (),
    ref_summary: Optional[Dict[str, Any]] = None,
) -> Tuple[float, float, float]:
    """Resolve (min_v, max_v, nominal_v) from limits_mgr / device config / active supply profile, strictly in (0, 26) V."""
    if limits is None:
        try:
            from torqva.safety.limits_manager import limits_mgr
            raw = limits_mgr.get_limits().get("limits", {})
            limits = raw if isinstance(raw, dict) else {}
        except Exception:  # noqa: BLE001
            limits = {}

    snap = snapshot or {}
    m = meas or {}
    vals = m.get("values") or {}
    dev_bld = snap.get("device_build") or m.get("device_build") or {}
    cmd_st = snap.get("command_status") or m.get("command_status") or {}
    cfg_lim = (snap.get("config") or m.get("config") or {}).get("limits") or {}

    lm_min = _extract_limit_value(limits, "voltage_min", "voltage_min_v", "min_voltage_v")
    lm_max = _extract_limit_value(limits, "voltage_max", "voltage_max_v", "max_voltage_v")
    lm_customized = bool(
        lm_min is not None and lm_max is not None
        and (abs(lm_min - 20.0) > 1e-6 or abs(lm_max - 25.5) > 1e-6)
        and 0.0 < lm_min < lm_max < 26.0
    )
    if lm_customized and lm_min is not None and lm_max is not None:
        v_nom = 12.0 if lm_max <= 15.5 else (20.0 if lm_max <= 22.8 else round(0.5 * (lm_min + lm_max), 2))
        return (round(lm_min, 3), round(lm_max, 3), v_nom)

    cfg_min = _extract_limit_value(cfg_lim, "min_voltage_v", "voltage_min")
    cfg_max = _extract_limit_value(cfg_lim, "max_voltage_v", "voltage_max")
    if cfg_min is not None and cfg_max is not None and 8.0 <= cfg_min < cfg_max < 26.0:
        v_nom = 12.0 if cfg_max <= 15.5 else (20.0 if cfg_max <= 22.8 else 24.0)
        return (round(cfg_min, 3), round(cfg_max, 3), v_nom)

    # Check explicit device_build / command_status / reference / history voltage regime
    vprof = str(dev_bld.get("vprof") or "").strip().upper()
    vnom_bld = float(dev_bld["vnom"]) if _finite(dev_bld.get("vnom")) else None
    if "12" in vprof or (vnom_bld is not None and 0.0 < vnom_bld <= 15.5):
        return (10.0, 14.5, 12.0)
    if "20" in vprof or (vnom_bld is not None and 16.5 <= vnom_bld <= 21.5):
        return (17.5, 22.5, 20.0)
    if "24" in vprof or (vnom_bld is not None and 21.5 < vnom_bld < 26.0):
        return (20.0, 25.5, 24.0)

    v_entry = vals.get("voltage") or {}
    live_v = float(v_entry["value"]) if v_entry.get("source") in (MEASURED, SIMULATED, STALE) and _finite(v_entry.get("value")) else None
    sp_tag = v_entry.get("supply_profile") or cmd_st.get("supply_profile")
    ref_v_blk = (ref_summary or {}).get("voltage") if isinstance(ref_summary, dict) else None
    ref_v = (ref_v_blk.get("median") if isinstance(ref_v_blk, dict) else None) or (ref_v_blk.get("mean") if isinstance(ref_v_blk, dict) else None)
    hist_med = _median(_recent_bus_voltages(history))

    if sp_tag == "12V":
        return (10.0, 14.5, 12.0)
    probe = float(ref_v) if _finite(ref_v) else (hist_med if hist_med is not None else live_v)
    if probe is not None:
        if 8.0 <= probe <= 15.5:
            return (10.0, 14.5, 12.0)
        if 16.5 <= probe <= 21.5:
            return (17.5, 22.5, 20.0)

    v_min = lm_min if (lm_min is not None and 0.0 < lm_min < 25.8) else 20.0
    v_max = lm_max if (lm_max is not None and v_min < lm_max < 26.0) else 25.5
    if v_max <= v_min or v_max >= 26.0 or v_min <= 0.0:
        v_min, v_max = 20.0, 25.5
    return (round(v_min, 3), round(v_max, 3), 24.0 if v_max > 22.8 else 20.0)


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
    isfinite = math.isfinite
    for t, p in points:
        if not (isinstance(t, (int, float)) and not isinstance(t, bool) and isfinite(t)):
            continue
        first_t = t if first_t is None else first_t
        last_t = t
        if not (isinstance(p, (int, float)) and not isinstance(p, bool) and isfinite(p)):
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

def tail_window(rows: Sequence[Dict[str, Any]], window_s: float) -> Sequence[Dict[str, Any]]:
    """The newest rows whose time lies within ``window_s`` of the last row (rows are time-ordered). Scans backwards so a 6-minute history is not
    walked in full for a 10 s or 120 s statistic; the result is identical to filtering the whole list."""
    n = len(rows)
    if n == 0:
        return rows
    last_t = rows[-1].get("t")
    if not _finite(last_t):
        return rows
    lo = last_t - window_s - 1.0                                          # 1 s of slack: callers still apply their own exact cut-off
    i = n
    while i > 0:
        t = rows[i - 1].get("t")
        if _finite(t) and t < lo:
            break
        i -= 1
    return rows[i:] if i else rows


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
    for k in ("rpm", "current", "voltage", "housing"):
        out[k] = _reading(k, vals.get(k), now_unix, SLOW_STALE_S if k == "housing" else FAST_STALE_S)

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

    hr = heating_rate([(h.get("t"), h.get("housing")) for h in tail_window(rows, 120.0)])
    if hr["available"] and out["housing"]["source"] in (MEASURED, STALE):
        src = DERIVED if out["housing"]["source"] == MEASURED else STALE
        out["heating_rate"] = _m("heating_rate", src, hr["value"], at=out["housing"]["measured_at"], inputs=["housing"],
                                 method=f"least-squares slope of housing temperature, one sample per second, last {int(hr['span_s'])} s ({hr['n']} samples)",
                                 uncertainty={"kind": "standard_error", "value": hr["stderr"], "unit": "°C/min"})
    else:
        out["heating_rate"] = _m("heating_rate", UNAVAILABLE, inputs=["housing"], reason=hr.get("reason") if not hr["available"] else "housing temperature is not available")

    ss = speed_stability([(h.get("t"), h.get("rpm")) for h in tail_window(rows, 10.0)])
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
    dyn = vals.get("dynamic_acceleration")
    if out["acceleration"]["source"] == MEASURED and dyn and dyn.get("valid") and _finite(dyn.get("value")):
        out["dynamic_acceleration"] = _m("dynamic_acceleration", DERIVED, float(dyn["value"]), at=out["acceleration"]["measured_at"], inputs=["acceleration"],
                                         method=f"vector RMS of the per-axis deviation from each axis' own mean over {dyn.get('window_s')} s ({dyn.get('samples')} raw X/Y/Z samples at about {dyn.get('sample_rate_hz')} Hz)",
                                         note="gravity and mounting orientation are removed per axis; the ADXL345 is sampled far too slowly for shaft-frequency vibration, so this is a coarse motion level and NOT vibration RMS",
                                         extra={"orientation_shift_g": dyn.get("orientation_shift_g"), "samples": dyn.get("samples"), "sample_rate_hz": dyn.get("sample_rate_hz")})
    else:
        out["dynamic_acceleration"] = _m("dynamic_acceleration", UNAVAILABLE, inputs=["acceleration"], reason=(dyn or {}).get("note") or "needs a window of valid raw X/Y/Z accelerometer samples")
    # Vibration features are computed on the device from 400 Hz ADXL345 FIFO samples (dynamic part only; gravity and orientation removed). They are DERIVED from MEASURED samples.
    VIB_WHY = {"vib_o1": "needs a valid, steady shaft speed (Hall) of at least 150 rpm", "vib_o2": "needs a valid, steady shaft speed and 2x inside the 180 Hz band",
               "vib_o3": "needs a valid, steady shaft speed and 3x inside the 180 Hz band"}
    vib_meta = (snapshot.get("vib") or {})
    for k in ("vib_rms", "vib_peak", "vib_crest", "vib_dom_freq", "vib_dom_amp", "vib_o1", "vib_o2", "vib_o3"):
        r = _reading(k, vals.get(k), now_unix, 3.0)
        if r["source"] == MEASURED:
            r["source"] = DERIVED
            r["method"] = f"computed on the device from {vib_meta.get('samples')} raw ADXL345 samples per window at {vib_meta.get('fs_hz')} Hz (FIFO stream); gravity and mounting orientation removed per axis"
            r["inputs"] = ["acceleration"]
            r["note"] = "feature of the dynamic acceleration measured by the ADXL345; the sampling band is 2-180 Hz"
            if vib_meta.get("overruns"):
                r["note"] += f"; {int(vib_meta['overruns'])} FIFO overrun(s) reported"
        elif r["source"] == UNAVAILABLE:
            r["reason"] = VIB_WHY.get(k) or ("no valid vibration window: " + {1: "ok", 2: "no data", 3: "samples were lost (FIFO overrun)", 4: "sensor saturated", 5: "sensor fault", 6: "the sensor was tilted or knocked", 7: "sampling rate off nominal"}.get(vib_meta.get("quality"), "the firmware does not report vibration"))
        for mk in ("fs_hz", "overruns", "samples"):
            if vib_meta.get(mk) is not None:
                r[mk] = vib_meta[mk]
        out[k] = r

    cmd_st = snapshot.get("command_status") or {}
    dev_bld = snapshot.get("device_build") or {}
    cfg_lim = (snapshot.get("config") or {}).get("limits") or {}
    v_meas_val = float(out["voltage"]["value"]) if out["voltage"]["source"] in (MEASURED, STALE) and _finite(out["voltage"].get("value")) else None
    sp = infer_supply_profile(snapshot, voltage_val=v_meas_val, history=rows)
    if sp is not None:
        out["voltage"]["supply_profile"] = sp

    max_duty_pct = (
        float(cmd_st["max_duty_pct"]) if _finite(cmd_st.get("max_duty_pct"))
        else (float(dev_bld["max_duty"]) if _finite(dev_bld.get("max_duty"))
              else (float(cfg_lim["max_duty_pct"]) if _finite(cfg_lim.get("max_duty_pct")) else None))
    )
    pwm_saturated = bool(cmd_st.get("pwm_saturated"))

    for k in ("duty", "setpoint"):
        c = vals.get(k)
        if c is None or not _finite(c.get("value")):
            out[k] = _m(k, UNAVAILABLE, reason="no command state reported yet")
        else:
            at = c.get("received_unix") or snapshot.get("last_rx_unix")
            out[k] = _m(k, COMMANDED if not c.get("stale") else STALE, float(c["value"]), at=at, age_s=None if not _finite(at) else now_unix - at,
                        note="what the device was told to do, not evidence of what the motor did")
    out["duty"]["pwm_saturated"] = pwm_saturated
    if max_duty_pct is not None:
        out["duty"]["max_duty_pct"] = max_duty_pct
    if cmd_st.get("saturation_reason"):
        out["duty"]["saturation_reason"] = cmd_st["saturation_reason"]

    audio_meta = snapshot.get("audio") or {}
    audio_clipping = audio_meta.get("clipping") is True
    for k in ("sound_dbfs", "sound_rms", "sound_dom_freq", "sound_centroid", "sound_crest"):
        av = vals.get(k)
        if av is not None:
            m_aud = _reading(k, av, now_unix, SLOW_STALE_S)
            if m_aud["source"] == MEASURED:
                m_aud["note"] = "Uncalibrated digital relative measurement (dBFS / FFT; never calibrated dB SPL)"
            if audio_clipping and k in ("sound_dbfs", "sound_rms"):
                clip_note = "clipping detected on microphone stream (peak levels saturated; amplitude is a lower bound)"
                m_aud["clipping"] = True
                m_aud["note"] = f"{m_aud['note']}; {clip_note}" if m_aud.get("note") else clip_note
            out[k] = m_aud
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
