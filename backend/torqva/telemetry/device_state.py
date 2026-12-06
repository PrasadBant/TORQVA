"""Device-reported measurements, validity, history and freshness."""

import collections
import math
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Deque, Dict, List, Optional, Sequence, Tuple

import torqva.safety.operating_policy as _operating_policy
from torqva.device.transport import ERROR_HELP
from torqva.device.wire_protocol import Q_BITS, UINT32
from torqva.safety.operating_policy import RFID_DEFAULT_TARGET_RPM
from torqva.safety.trip_guidance import explain_trip
from torqva.telemetry.recording import recorder

REGULAR_RPM_MAX = float(getattr(_operating_policy, "REGULAR_RPM_MAX", 2400.0))
NOMINAL_RPM_MAX = float(getattr(_operating_policy, "NOMINAL_RPM_MAX", 3000.0))
LOW_RPM_MAX = float(getattr(_operating_policy, "LOW_RPM_MAX", 1100.0))
NORMAL_RPM_MAX = float(getattr(_operating_policy, "NORMAL_RPM_MAX", 2000.0))
OVERSPEED_WARN_RPM = float(getattr(_operating_policy, "OVERSPEED_WARN_RPM", 3150.0))
OVERSPEED_PROTECT_RPM = float(getattr(_operating_policy, "OVERSPEED_PROTECT_RPM", 3600.0))


def operating_envelope_dict() -> Dict[str, Any]:
    """Return authoritative RPM envelope thresholds aligned with operating_policy."""
    return {
        "regular_rpm_range": [0.0, REGULAR_RPM_MAX],
        "extended_rpm_range": [REGULAR_RPM_MAX, NOMINAL_RPM_MAX],
        "regular_rpm_max": REGULAR_RPM_MAX,
        "nominal_rpm_max": NOMINAL_RPM_MAX,
        "overspeed_warn_rpm": OVERSPEED_WARN_RPM,
        "overspeed_protect_rpm": OVERSPEED_PROTECT_RPM,
        "low_rpm_below": LOW_RPM_MAX,
        "critical_rpm_above": NORMAL_RPM_MAX,
    }


def classify_operating_severity(
    *,
    rpm: Optional[float] = None,
    requested_rpm: Optional[float] = None,
    drive_on: Optional[bool] = None,
    duty_pct: Optional[float] = None,
    pwm_saturated: bool = False,
    voltage_v: Optional[float] = None,
    voltage_bounds: Optional[Tuple[float, float]] = None,
    current_a: Optional[float] = None,
    temp_c: Optional[float] = None,
    vib_rms_g: Optional[float] = None,
    safety_state: Optional[str] = None,
    stop_reason: Optional[str] = None,
    acoustic_status: Optional[str] = None,
    fault_evidence: Optional[List[str]] = None,
    limits: Optional[Dict[str, Any]] = None,
    qualified: Optional[bool] = None,
    online: bool = True,
    rpm_valid: bool = True,
    operating_mode: Optional[str] = None,
) -> Dict[str, Any]:
    """Classify runtime operating severity into NORMAL / WARNING / CRITICAL (or UNAVAILABLE).

    Display classification only (never gates or limits the motor). While running, by measured
    rpm: < LOW_RPM_MAX (1100) = LOW (WARNING), 1100-2000 = NORMAL, > NORMAL_RPM_MAX (2000) =
    CRITICAL. A stopped drive is zone IDLE / NORMAL. Voltage, current, temperature, stall, sag,
    saturation and fault evidence still raise the tier (worst wins).
    """
    mode = operating_mode if operating_mode in ("REGULAR", "EXTENDED") else None      # None = caller is mode-agnostic (legacy analytics): no mode-specific reasons
    if not online:
        return {
            "tier": "UNAVAILABLE",
            "tone": "off",
            "zone": "OFFLINE",
            "zone_label": "Offline",
            "reasons": ["Device telemetry unavailable"],
            "operating_mode": mode,
            "envelope": operating_envelope_dict(),
        }

    lim = limits or {}

    def _lim(keys: Tuple[str, ...], field: str, default: float) -> float:
        for k in keys:
            entry = lim.get(k)
            if isinstance(entry, dict) and entry.get("enabled", True):
                v = entry.get(field, entry.get("value"))
                if v is not None and math.isfinite(float(v)):
                    return float(v)
        return default

    if voltage_bounds is not None:
        v_warn_min, v_warn_max = float(voltage_bounds[0]), float(voltage_bounds[1])
        v_crit_min = max(0.0, v_warn_min - 1.5)
        v_crit_max = v_warn_max + 1.5
    elif voltage_v is not None and math.isfinite(float(voltage_v)) and float(voltage_v) >= 16.0:
        v_crit_min = _lim(("voltage_min", "voltage_min_v"), "crit", 18.0)
        v_warn_min = _lim(("voltage_min", "voltage_min_v"), "warn", 20.0)
        v_warn_max = _lim(("voltage_max", "voltage_max_v"), "warn", 25.5)
        v_crit_max = _lim(("voltage_max", "voltage_max_v"), "crit", 27.0)
    else:
        v_crit_min = _lim(("voltage_min", "voltage_min_v"), "crit", 10.2)
        v_warn_min = _lim(("voltage_min", "voltage_min_v"), "warn", 11.0)
        v_warn_max = _lim(("voltage_max", "voltage_max_v"), "warn", 14.5)
        v_crit_max = _lim(("voltage_max", "voltage_max_v"), "crit", 15.5)

    i_warn = _lim(("current_warn_a", "current"), "warn", 2.5)
    i_crit = _lim(("current_trip_a", "current"), "crit", 3.5)
    t_warn = _lim(("temp_warn_c", "temp"), "warn", 55.0)
    t_crit = _lim(("temp_trip_c", "temp"), "crit", 65.0)
    vib_warn = _lim(("vib_rms",), "warn", 0.35)
    vib_crit = _lim(("vib_rms",), "crit", 0.70)

    rv = float(rpm) if (rpm is not None and rpm_valid and math.isfinite(float(rpm))) else None
    sp = float(requested_rpm) if (requested_rpm is not None and math.isfinite(float(requested_rpm))) else None
    crit_reasons: List[str] = []
    warn_reasons: List[str] = []

    no_target = sp is None or sp < 1.0
    is_idle = (drive_on is False or (drive_on is None and no_target)) and (rv is None or rv < 20.0) and safety_state not in ("EMERGENCY_STOP", "WARNING_LIMIT", "WARN")
    if is_idle:
        zone = "IDLE"
        zone_label = "Idle"
    elif rv is None:
        zone = "UNKNOWN"
        zone_label = "Speed unavailable"
        if drive_on:
            warn_reasons.append("Drive active with invalid or missing Hall speed reading")
    elif rv >= OVERSPEED_PROTECT_RPM:
        zone = "OVERSPEED_CRITICAL"
        zone_label = f"Overspeed protection (>= {OVERSPEED_PROTECT_RPM:.0f} rpm)"
        crit_reasons.append(f"Shaft speed {rv:.0f} rpm reached protection limit (>= {OVERSPEED_PROTECT_RPM:.0f} rpm)")
    elif rv > NOMINAL_RPM_MAX:
        zone = "OVERSPEED_WARNING"
        zone_label = f"Overspeed warning (> {NOMINAL_RPM_MAX:.0f} rpm)"
        warn_reasons.append(f"Shaft speed {rv:.0f} rpm exceeds nominal ceiling ({NOMINAL_RPM_MAX:.0f} rpm)")
        crit_reasons.append(f"Shaft speed above {NORMAL_RPM_MAX:.0f} rpm")
    elif rv > NORMAL_RPM_MAX:
        zone = "HIGH"
        zone_label = f"High speed (> {NORMAL_RPM_MAX:.0f} rpm)"
        crit_reasons.append(f"Shaft speed above {NORMAL_RPM_MAX:.0f} rpm")
    elif rv < LOW_RPM_MAX:
        zone = "LOW"
        zone_label = f"Low speed (<{LOW_RPM_MAX:.0f} rpm)"
        warn_reasons.append(f"Shaft speed below {LOW_RPM_MAX:.0f} rpm")
    else:
        zone = "NORMAL"
        zone_label = f"Normal speed ({LOW_RPM_MAX:.0f}-{NORMAL_RPM_MAX:.0f} rpm)"

    if safety_state == "EMERGENCY_STOP":
        crit_reasons.append(f"Emergency stop active ({stop_reason or 'protection trip'})")
    elif safety_state in ("WARNING_LIMIT", "WARN"):
        warn_reasons.append(f"Safety limit warning ({stop_reason or 'threshold proximity'})")

    sr = str(stop_reason or "")
    if sr == "MOTOR_POWER_LOST" and safety_state != "EMERGENCY_STOP":
        crit_reasons.append("Motor power supply lost (MOTOR_POWER_LOST)")
    elif sr == "TEMP_SENSOR_LOST":
        warn_reasons.append("Housing temperature sensor lost (TEMP_SENSOR_LOST)")

    if pwm_saturated:
        warn_reasons.append("PWM duty saturated while attempting target speed")

    rpm_err = (abs(sp - rv) if (sp is not None and rv is not None and sp >= 150.0) else 0.0)
    if sp is not None and rv is not None and sp >= 150.0 and rpm_err > max(80.0, 0.08 * sp):
        if drive_on and rv <= 5.0 and sp >= 300.0:
            crit_reasons.append(f"Motor stalled (0 rpm) against {sp:.0f} rpm demand")
        else:
            warn_reasons.append(f"Sustained RPM deviation ({rv:.0f} vs {sp:.0f} rpm target)")

    if voltage_v is not None and math.isfinite(float(voltage_v)):
        vv = float(voltage_v)
        if vv < v_crit_min and drive_on:
            crit_reasons.append(f"Critical supply undervoltage while driving ({vv:.2f} V < {v_crit_min:.1f} V)")
        elif vv > v_crit_max and drive_on:
            crit_reasons.append(f"Critical supply overvoltage while driving ({vv:.2f} V > {v_crit_max:.1f} V)")
        elif vv < v_warn_min:
            warn_reasons.append(f"Supply voltage sag ({vv:.2f} V < {v_warn_min:.1f} V)")
        elif vv > v_warn_max:
            warn_reasons.append(f"Supply voltage high ({vv:.2f} V > {v_warn_max:.1f} V)")

    if current_a is not None and math.isfinite(float(current_a)):
        ca = float(current_a)
        if ca >= i_crit and (drive_on or (rv is not None and rv < 50.0)):
            crit_reasons.append(f"Overcurrent protection zone ({ca:.2f} A >= {i_crit:.1f} A)")
        elif ca >= i_warn:
            warn_reasons.append(f"Motor current approaching limit ({ca:.2f} A >= {i_warn:.1f} A)")

    if temp_c is not None and math.isfinite(float(temp_c)):
        tc = float(temp_c)
        if tc >= t_crit:
            crit_reasons.append(f"Overtemperature protection zone ({tc:.1f} °C >= {t_crit:.0f} °C)")
        elif tc >= t_warn:
            warn_reasons.append(f"Temperature approaching limit ({tc:.1f} °C >= {t_warn:.0f} °C)")

    if vib_rms_g is not None and math.isfinite(float(vib_rms_g)):
        vg = float(vib_rms_g)
        if vg >= vib_crit:
            crit_reasons.append(f"Severe vibration ({vg:.3f} g >= {vib_crit:.2f} g)")
        elif vg >= vib_warn:
            warn_reasons.append(f"Elevated vibration warning ({vg:.3f} g >= {vib_warn:.2f} g)")

    ac = str(acoustic_status or "").lower()
    if ac in ("crit", "critical", "severe"):
        crit_reasons.append("Severe acoustic anomaly detected")
    elif ac in ("warn", "warning", "suspect"):
        warn_reasons.append("Acoustic anomaly warning")

    for ev in (fault_evidence or []):
        if ev:
            warn_reasons.append(str(ev))

    if crit_reasons:
        tier, tone = "CRITICAL", "crit"
    elif warn_reasons:
        tier, tone = "WARNING", "warn"
    else:
        tier, tone = "NORMAL", "ok"

    return {
        "tier": tier,
        "tone": tone,
        "zone": zone,
        "zone_label": zone_label,
        "operating_mode": mode,
        "reasons": crit_reasons or warn_reasons or ["Operation within qualified envelope"],
        "critical_reasons": crit_reasons,
        "warning_reasons": warn_reasons,
        "envelope": operating_envelope_dict(),
    }

HISTORY_SAMPLES = 3600                       # 10 Hz -> 6 minutes; bounded memory
STALE_AFTER_S = 2.0                          # no fast frame for this long -> telemetry is stale (never presented as live)

# --------------------------------------------------------------------------------------------------------------- sensor fault tolerance
# Essential feedback (the firmware's own start/protection inputs): an isolated invalid sample is reported as such and never as a failure; an invalid run longer than
# the window is a sustained failure. Optional sensors never affect control: a failure is a warning naming the sensor, its data is shown as invalid/unavailable,
# every other analytic continues, and the status restores itself as soon as valid data arrives again (all derived from live counters, nothing is latched here).
ESSENTIAL_SENSORS = {                                   # name -> (signals, label, sustained-failure window in seconds)
    "hall": (("rpm",), "Hall speed sensor", 1.0),
    "ina219": (("current", "voltage"), "INA219 current/voltage monitor", 1.0),
    "ds18b20_housing": (("housing",), "DS18B20 housing temperature probe", 5.0),
}
ISOLATED_WINDOW_S = 60.0
_ESSENTIAL_SIGNALS = {sig: name for name, (sigs, _l, _w) in ESSENTIAL_SENSORS.items() for sig in sigs}

LEGACY_MARKERS = ("OVERALL CONDITION", "[TCP", "[MOTOR]", "BTS7960", "Smart DC Motor", "BUZZER ")


class Conn(str, Enum):
    DISCONNECTED = "DISCONNECTED"
    CONNECTING = "CONNECTING"            # port open, waiting for a valid status frame (handshake)
    CONNECTED = "CONNECTED"              # valid status frame with protocol 1 seen
    STALE = "STALE"                      # connected but telemetry stopped
    ERROR = "ERROR"


# ---- dynamic (gravity-removed) acceleration -----------------------------------------------------------------------------------------------------
DYN_WINDOW_S = 5.0          # window of accelerometer samples used for one value
DYN_MIN_SAMPLES = 15        # at 5 Hz about 3 s
DYN_MAX_GAP_S = 1.0         # a longer hole in the samples makes the window untrustworthy
DYN_MAX_ORIENT_SHIFT_G = 0.05  # the mean vector moving more than this between the two halves means the sensor was tilted or knocked, not vibrating


def _dyn_from(samples: List[Any]) -> Dict[str, Any]:
    n = len(samples)
    if n < DYN_MIN_SAMPLES:
        return {"available": False, "reason": f"needs {DYN_MIN_SAMPLES} accelerometer samples in {DYN_WINDOW_S:.0f} s; have {n}"}
    ts = [s[0] for s in samples]
    span = ts[-1] - ts[0]
    if max(b - a for a, b in zip(ts, ts[1:])) > DYN_MAX_GAP_S:
        return {"available": False, "reason": "the accelerometer samples have a gap longer than 1 s in this window"}
    axes = list(zip(*[(s[1], s[2], s[3]) for s in samples]))
    means = [sum(c) / n for c in axes]
    var = [sum((x - m) ** 2 for x in c) / n for c, m in zip(axes, means)]
    half = n // 2
    first = [sum(c[:half]) / half for c in axes]
    second = [sum(c[half:]) / (n - half) for c in axes]
    shift = math.sqrt(sum((a - b) ** 2 for a, b in zip(first, second)))
    if shift > DYN_MAX_ORIENT_SHIFT_G:
        return {"available": False, "reason": f"the sensor's mean orientation moved {shift:.3f} g inside the window (tilt or knock, not vibration)", "orientation_shift_g": round(shift, 4)}
    return {"available": True, "rms_g": math.sqrt(sum(var)), "n": n, "span_s": round(span, 2), "rate_hz": round((n - 1) / span, 2) if span > 0 else None,
            "orientation_shift_g": round(shift, 4)}


def dynamic_acceleration(axes: List[Any], now_wall: Optional[float] = None) -> Dict[str, Any]:
    """Gravity-removed acceleration level from the latest raw X/Y/Z samples. Gravity and mounting orientation are removed by subtracting each axis' own mean, so the
    result does not depend on how the sensor is mounted. It is only as good as the sampling: the firmware delivers about 5 Hz, so shaft-frequency content is aliased."""
    if not axes:
        return {"available": False, "reason": "no valid accelerometer samples received"}
    end = axes[-1][0]
    return _dyn_from([s for s in axes if s[0] >= end - DYN_WINDOW_S])


def dynamic_acceleration_series(axes: List[Any]) -> List[List[Any]]:
    """The same quantity as a time series (one point per sample once a full window exists)."""
    n_total = len(axes)
    if n_total == 0:
        return []
    for i in range(1, n_total):
        if axes[i][0] < axes[i - 1][0]:
            out: List[List[Any]] = []
            for j in range(n_total):
                win = [s for s in axes[max(0, j - 60): j + 1] if s[0] >= axes[j][0] - DYN_WINDOW_S]
                r = _dyn_from(win)
                out.append([axes[j][0], round(r["rms_g"], 4) if r["available"] else None])
            return out

    px = [0.0] * (n_total + 1)
    py = [0.0] * (n_total + 1)
    pz = [0.0] * (n_total + 1)
    px2 = [0.0] * (n_total + 1)
    py2 = [0.0] * (n_total + 1)
    pz2 = [0.0] * (n_total + 1)
    sx = sy = sz = sx2 = sy2 = sz2 = 0.0
    for i, s in enumerate(axes):
        x, y, z = float(s[1]), float(s[2]), float(s[3])
        sx += x
        sy += y
        sz += z
        sx2 += x * x
        sy2 += y * y
        sz2 += z * z
        k = i + 1
        px[k] = sx
        py[k] = sy
        pz[k] = sz
        px2[k] = sx2
        py2[k] = sy2
        pz2[k] = sz2

    out = []
    left = 0
    last_gap_idx = -1
    sqrt = math.sqrt
    for i in range(n_total):
        ti = axes[i][0]
        if i > 0 and (ti - axes[i - 1][0]) > DYN_MAX_GAP_S:
            last_gap_idx = i - 1
        min_left = i - 60
        if left < min_left:
            left = min_left
        cutoff = ti - DYN_WINDOW_S
        while left < i and axes[left][0] < cutoff:
            left += 1
        n = i - left + 1
        if n < DYN_MIN_SAMPLES or last_gap_idx >= left:
            out.append([ti, None])
            continue
        half = n // 2
        mid = left + half
        end = i + 1
        fx = (px[mid] - px[left]) / half
        fy = (py[mid] - py[left]) / half
        fz = (pz[mid] - pz[left]) / half
        rem = n - half
        bx = (px[end] - px[mid]) / rem
        by = (py[end] - py[mid]) / rem
        bz = (pz[end] - pz[mid]) / rem
        dx, dy, dz = fx - bx, fy - by, fz - bz
        if sqrt(dx * dx + dy * dy + dz * dz) > DYN_MAX_ORIENT_SHIFT_G:
            out.append([ti, None])
            continue
        wx = px[end] - px[left]
        wy = py[end] - py[left]
        wz = pz[end] - pz[left]
        vx = (px2[end] - px2[left]) / n - (wx / n) ** 2
        vy = (py2[end] - py2[left]) / n - (wy / n) ** 2
        vz = (pz2[end] - pz2[left]) / n - (wz / n) ** 2
        var_sum = (vx if vx > 0.0 else 0.0) + (vy if vy > 0.0 else 0.0) + (vz if vz > 0.0 else 0.0)
        out.append([ti, round(sqrt(var_sum), 4)])
    return out


@dataclass
class DeviceModel:
    expected_device_id: Optional[str] = None
    conn: Conn = Conn.DISCONNECTED
    status: Optional[Dict[str, Any]] = None
    identity: str = "unknown"            # verified | unverified | mismatch | unknown
    last_seq: Optional[int] = None
    last_rx: Optional[float] = None      # monotonic time of the last valid frame
    last_fast_rx: Optional[float] = None
    last_rx_wall: Optional[float] = None
    last_stop_reason: Optional[str] = None
    values: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    history: Deque[Dict[str, Any]] = field(default_factory=lambda: collections.deque(maxlen=HISTORY_SAMPLES))
    counters: Dict[str, int] = field(default_factory=lambda: {"frames": 0, "malformed": 0, "duplicates": 0, "gaps": 0, "missing": 0, "restarts": 0, "unknown_type": 0, "unsupported_protocol": 0})
    last_error: str = ""
    last_error_code: str = ""
    last_error_detail: str = ""
    connecting_since: Optional[float] = None
    port: Optional[str] = None
    _rx_wall: Optional[float] = None
    accel: Optional[Dict[str, Any]] = None                                               # latest acceleration frame: raw axes (g) + TOTAL magnitude (gravity included, not vibration)
    accel_history: Deque[Any] = field(default_factory=lambda: collections.deque(maxlen=1800))
    accel_axes: Deque[Any] = field(default_factory=lambda: collections.deque(maxlen=1800))     # (wall, x_g, y_g, z_g, device_ts_ms) of every VALID accelerometer frame
    vib: Optional[Dict[str, Any]] = None                                                 # latest ADXL345 vibration window (computed on the device from 400 Hz FIFO samples)
    rfid_keys: Optional[Dict[str, Any]] = None                                           # registered keys (hashes), enrolment window, persistence state
    vib_spectrum: Optional[Dict[str, Any]] = None
    vib_history: Deque[Any] = field(default_factory=lambda: collections.deque(maxlen=900))
    audio: Optional[Dict[str, Any]] = None                                               # latest INMP441 acoustic feature summary (uncalibrated dBFS)
    audio_history: Deque[Any] = field(default_factory=lambda: collections.deque(maxlen=1800))
    edge_model: Optional[Dict[str, Any]] = None                                          # latest Edge AI identity/footprint ("edm" frame)
    audio_spectrum: Optional[Dict[str, Any]] = None                                      # latest compact acoustic spectrum ("asp" frame)
    edge: Optional[Dict[str, Any]] = None                                                # latest Edge Neural AI frame (advisory; present only when the firmware has the module)
    edge_history: Deque[Any] = field(default_factory=lambda: collections.deque(maxlen=1800))
    hw_state: Optional[Dict[str, Any]] = None                                            # latest 5-sensor LED & peripheral status frame
    rfid_events: Deque[Dict[str, Any]] = field(default_factory=lambda: collections.deque(maxlen=25))
    last_command_meta: Optional[Dict[str, Any]] = None                                   # unified latest Website/API or RFID motion command state
    latest_ctl: Optional[Dict[str, Any]] = None                                          # latest 5 Hz firmware controller/Hall diagnostic frame
    ctl_rx_mono: Optional[float] = None
    approved_max_duty_pct: float = 100.0
    samples: Deque[str] = field(default_factory=lambda: collections.deque(maxlen=5))
    auth_verified_dev: Optional[str] = None                                              # device id proven by the authenticated-session handshake (set by the bridge)
    auth_verified_until: Optional[float] = None                                          # monotonic expiry of that proof (the session's own expiry)
    sensor_track: Dict[str, Dict[str, Any]] = field(default_factory=dict)                # per essential signal: last valid / invalid-since / recent invalid times
    status_rx_wall: Optional[float] = None                                              # wall time of the last validated status frame     # the last few REJECTED lines, escaped and truncated (diagnostic only)

    def reset_session(self) -> None:
        self.last_stop_reason = None
        self.status, self.identity, self.last_seq, self.last_rx, self.last_fast_rx, self.last_rx_wall = None, "unknown", None, None, None, None
        self.status_rx_wall = None
        self.auth_verified_dev, self.auth_verified_until = None, None
        self.sensor_track = {}
        self.audio_history.clear()                                  # acoustic trends belong to one board/session, like edge_history
        self.values = {}
        self.accel = None
        self.vib = None
        self.vib_spectrum = None
        self.rfid_keys = None
        self.audio = None
        self.audio_spectrum = None
        self.edge_model = None
        # Neural evidence belongs to the authenticated device session that
        # produced it.  Keeping it across a reconnect can attribute an old
        # board's score/history to the next board because execution_source is
        # derived from the current link in snapshot().
        self.edge = None
        self.edge_history.clear()
        self.hw_state = None
        self.rfid_events.clear()
        self.last_command_meta = None
        self.latest_ctl = None
        self.ctl_rx_mono = None
        self.samples.clear()

    def ingest_ctl(self, f: Dict[str, Any], now: float, wall: Optional[float] = None) -> None:
        """Record latest 5 Hz firmware controller/Hall diagnostics (ctl) for saturation, loop timing, and raw-vs-filtered RPM telemetry."""
        self.latest_ctl = {
            "raw_rpm": f.get("rr"),
            "win_rpm": f.get("rw"),
            "filtered_rpm": f.get("rf"),
            "ff_pct": f.get("ff"),
            "kp_pct": f.get("kp"),
            "ki_pct": f.get("ki"),
            "req_pct": f.get("rq"),
            "applied_pct": f.get("ap"),
            "vcomp_scale": f.get("vc"),
            "flags": int(f.get("fl") or 0),
            "hall_acc": f.get("acc"),
            "hall_rej": f.get("rej"),
            "hall_rc": f.get("rc"),
            "hall_age_ms": f.get("ag"),
            "pi_steps": f.get("ps"),
            "pulse_flags": f.get("pf"),
            "loop_exec_us_max": f.get("lx"),
            "loop_period_us_max": f.get("lp"),
            "received_at": now,
            "received_unix": wall if wall is not None else self._rx_wall,
        }
        self.ctl_rx_mono = now

    def _set(self, name: str, value: Optional[float], valid: bool, ts: int, now: float) -> None:
        if name in _ESSENTIAL_SIGNALS:
            tr = self.sensor_track.setdefault(name, {"last_valid": None, "invalid_since": None, "invalid_times": collections.deque(maxlen=200)})
            if valid:
                tr["last_valid"], tr["invalid_since"] = now, None
            else:
                if tr["invalid_since"] is None:
                    tr["invalid_since"] = now
                tr["invalid_times"].append(now)
        self.values[name] = {"value": value if valid else None, "valid": valid, "device_ts_ms": ts, "received_at": now, "received_unix": self._rx_wall, "origin": "device_measurement"}

    def ingest(self, f: Dict[str, Any], now: float, wall: float) -> List[str]:
        """Apply one validated frame. Returns event names produced ('restart', 'duplicate', ...). Never substitutes a missing reading with a number."""
        ev: List[str] = []
        if f["t"] == "ack":
            return ev
        seq = f["seq"]
        if self.last_seq is not None:
            diff = (seq - self.last_seq) & UINT32
            if diff == 0:
                self.counters["duplicates"] += 1
                return ["duplicate"]
            if diff > UINT32 // 2:                                   # sequence went backwards: the device restarted (or something replayed)
                self.counters["restarts"] += 1
                ev.append("restart")
            elif diff > 1:
                self.counters["gaps"] += 1
                self.counters["missing"] += diff - 1
                ev.append("gap")
        self.last_seq, self.last_rx, self.last_rx_wall = seq, now, wall
        self._rx_wall = wall
        self.counters["frames"] += 1
        q = f.get("q", 0)
        if f["t"] == "fast":
            self.last_fast_rx = now
            ts = f["ts"]
            self.last_stop_reason = f.get("stop_reason")
            rpm_raw = f.get("rpm")
            rpm_valid = bool(q & Q_BITS["rpm"]) and rpm_raw is not None and math.isfinite(rpm_raw) and (0.0 <= rpm_raw <= 30000.0)
            self._set("rpm", float(rpm_raw) if rpm_valid else None, rpm_valid, ts, now)

            curr_raw = f.get("i")
            curr_valid = bool(q & Q_BITS["current"]) and curr_raw is not None and math.isfinite(curr_raw) and (-1.0 <= curr_raw <= 40.0)
            self._set("current", float(curr_raw) if curr_valid else None, curr_valid, ts, now)

            volt_raw = f.get("v")
            volt_valid = bool(q & Q_BITS["voltage"]) and volt_raw is not None and math.isfinite(volt_raw) and (0.0 <= volt_raw <= 60.0)
            self._set("voltage", float(volt_raw) if volt_valid else None, volt_valid, ts, now)

            if curr_valid and volt_valid:
                p_val = round(float(volt_raw) * float(curr_raw), 2)
                self._set("power", p_val, True, ts, now)
            else:
                self._set("power", None, False, ts, now)

            self.values["duty"] = {"value": f["duty"], "valid": True, "device_ts_ms": ts, "received_at": now, "origin": "device_command_state"}
            self.values["setpoint"] = {"value": f["sp"], "valid": True, "device_ts_ms": ts, "received_at": now, "origin": "device_command_state"}
            for key in ("pwm_req", "ramp_up", "ramp_down"):
                self.values[key] = {"value": f.get(key), "valid": key in f, "device_ts_ms": ts, "received_at": now, "origin": "device_command_state"}
            aud = self.audio
            aud_fresh = aud is not None and bool(aud.get("valid")) and (now - float(aud.get("received_at") or 0) <= 5.0)
            rpm_v = self.values["rpm"]["value"]
            sp_v = self.values["setpoint"]["value"]
            drive_mode = (self.status or {}).get("drive")
            rpm_err_v = round(float(sp_v) - float(rpm_v), 1) if (drive_mode == "CLOSED_LOOP" and rpm_v is not None and sp_v is not None) else None
            self.history.append({
                "t": wall,
                "device_ts_ms": ts,
                **{k: (self.values[k]["value"]) for k in ("rpm", "current", "voltage", "power", "duty", "setpoint")},
                "rpm_error": rpm_err_v,
                "housing": (self.values.get("housing") or {}).get("value"),
                "sound_dbfs": (self.values.get("sound_dbfs") or {}).get("value") if aud_fresh else None,
                "sound_dom_freq": (self.values.get("sound_dom_freq") or {}).get("value") if aud_fresh else None,
                "sound_centroid": (self.values.get("sound_centroid") or {}).get("value") if aud_fresh else None,
                "sound_rms": (self.values.get("sound_rms") or {}).get("value") if aud_fresh else None,
            })
            acc_now = self.accel if (self.accel and now - self.accel["received_at"] <= 0.6) else None      # the accelerometer frame is sent at 5 Hz; a fast row uses it only while fresh
            dyn_now = dynamic_acceleration(list(self.accel_axes)) if acc_now else {"available": False}
            vib_fresh = bool(self.vib and self.vib["valid"] and now - self.vib["received_at"] <= 2.5)
            row_vals = {k: (None if (k.startswith("vib_") and not vib_fresh) else v) for k, v in self.values.items()}      # a stale vibration window is never recorded as current
            recorder.record_reading({"t": wall, **row_vals, "sound_valid": aud_fresh, "audio": aud if aud_fresh else None,
                                     "comm_interruptions": self.counters["gaps"] + self.counters["restarts"],
                                     "vib_fs": (self.vib or {}).get("fs_hz") if (self.vib and now - self.vib["received_at"] <= 2.5) else None, "accel": acc_now, "dynamic_acceleration": {"value": dyn_now.get("rms_g"), "valid": bool(dyn_now["available"])}})
        elif f["t"] == "accel":
            ok = f["ok"] == 1
            mag_raw = f.get("mag")
            mag_valid = ok and mag_raw is not None and math.isfinite(mag_raw) and (0.0 <= mag_raw <= 50.0)
            self.accel = {"valid": mag_valid, "x_g": f.get("ax") if mag_valid else None, "y_g": f.get("ay") if mag_valid else None, "z_g": f.get("az") if mag_valid else None,
                          "magnitude_g": float(mag_raw) if mag_valid else None, "received_at": now, "received_unix": wall, "device_ts_ms": f["ts"]}
            self.accel_history.append((wall, float(mag_raw) if mag_valid else None))
            if mag_valid and all(isinstance(f.get(k), (int, float)) and math.isfinite(f[k]) for k in ("ax", "ay", "az")):
                self.accel_axes.append((wall, float(f["ax"]), float(f["ay"]), float(f["az"]), f.get("ts")))
        elif f["t"] == "vsp":
            self.vib_spectrum = {"first_hz": f["f1"], "step_hz": f["df"], "rms_mg": f["mg"], "received_at": now, "received_unix": wall, "device_ts_ms": f["ts"]}
        elif f["t"] == "asp":
            key = "mag" if "mag" in f else "db"
            self.audio_spectrum = {key: list(f[key]), "f1": f["f1"], "df": f["df"], "fs": f.get("fs"), "nfft": f.get("nfft"),
                                   "unit": "linear magnitude" if key == "mag" else "uncalibrated dBFS",
                                   "ts": f["ts"], "received_at": now, "received_unix": wall}
        elif f["t"] == "edm":
            self.edge_model = {"model_loaded": bool(f["ml"]), "model_version": f["mv"], "feature_version": f["fv"], "model_hash": f["mh"], "quantization": f["qz"],
                               "flash_bytes": f["fb"], "ram_bytes": f["rb"], "arena_bytes": f["ab"], "feature_us": f["fus"], "inference_us": (f["ius"] or None),   # 0 us means no inference has run (motor stopped): never a displayed latency
                               
                               "max_total_us": f["mx"], "inferences": f["n"], "received_at": now, "received_unix": wall}
        elif f["t"] == "vib":
            ok = f["ok"] == 1
            self.vib = {"valid": ok, "quality": f.get("q", 0), "overruns": f.get("ovr", 0), "received_at": now, "received_unix": wall, "device_ts_ms": f["ts"],
                        "fs_hz": f.get("fs") if ok else None, "samples": f.get("n") if ok else None, "rms_g": f.get("rms") if ok else None, "peak_g": f.get("pk") if ok else None,
                        "crest": f.get("cf") if ok else None, "dominant_hz": f.get("f0") if ok else None, "dominant_g": f.get("a0") if ok else None,
                        "band_low_pct": f.get("bl") if ok else None, "band_mid_pct": f.get("bm") if ok else None, "band_high_pct": f.get("bh") if ok else None,
                        "shaft_hz": f.get("sh") if ok else None, "gap_max_ms": f.get("dg") if ok else None, "last_overrun_ms": f.get("lo") if ok else None}
            orders = {k: (f.get(k) if ok and f.get(k) is not None and f.get(k) >= 0 else None) for k in ("o1", "o2", "o3")}
            for wk, val in (("vib_rms", self.vib["rms_g"]), ("vib_peak", self.vib["peak_g"]), ("vib_crest", self.vib["crest"]), ("vib_dom_freq", self.vib["dominant_hz"]),
                            ("vib_dom_amp", self.vib["dominant_g"]), ("vib_o1", orders["o1"]), ("vib_o2", orders["o2"]), ("vib_o3", orders["o3"])):
                self._set(wk, val, ok and val is not None, f["ts"], now)
            self.vib["orders"] = orders
            if ok:
                self.vib_history.append({"t": wall, "vib_rms": self.vib["rms_g"], "vib_peak": self.vib["peak_g"], "vib_dom_freq": self.vib["dominant_hz"], "vib_crest": self.vib["crest"]})
        elif f["t"] == "audio":
            ok = f["ok"] == 1
            aud_valid = ok and f.get("dbfs") is not None and math.isfinite(float(f["dbfs"]))
            self.audio = {
                "valid": aud_valid, "quality": f.get("q", 0), "clipping": bool(f.get("clip", 0)),
                "cal_status": "UNCALIBRATED_DBFS", "rms": f.get("rms") if aud_valid else None,
                "dbfs": float(f["dbfs"]) if aud_valid else None, "peak": f.get("pk") if aud_valid else None,
                "crest_factor": f.get("cf") if aud_valid else None, "dominant_hz": f.get("f0") if aud_valid else None,
                "spectral_centroid_hz": f.get("fc") if aud_valid else None,
                "band_low_pct": f.get("bl") if aud_valid else None,
                "band_mid_pct": f.get("bm") if aud_valid else None,
                "band_high_pct": f.get("bh") if aud_valid else None,
                "received_at": now, "received_unix": wall, "device_ts_ms": f["ts"],
            }
            for wk, ak in (("sound_dbfs", "dbfs"), ("sound_rms", "rms"), ("sound_dom_freq", "dominant_hz"),
                           ("sound_centroid", "spectral_centroid_hz"), ("sound_crest", "crest_factor")):
                self._set(wk, self.audio[ak], aud_valid, f["ts"], now)
            rpm_item = self.values.get("rpm") or {}
            self.audio_history.append({
                "t": wall,
                "sound_dbfs": self.audio["dbfs"],
                "sound_rms": self.audio["rms"],
                "sound_dom_freq": self.audio["dominant_hz"],
                "sound_centroid": self.audio["spectral_centroid_hz"],
                "sound_peak": self.audio["peak"], "sound_crest": self.audio["crest_factor"],
                "band_low_pct": self.audio["band_low_pct"], "band_mid_pct": self.audio["band_mid_pct"], "band_high_pct": self.audio["band_high_pct"],
                "clipping": self.audio["clipping"], "quality": self.audio["quality"],
                "rpm": rpm_item.get("value") if rpm_item.get("valid") and now - rpm_item.get("received_at", -1e9) <= STALE_AFTER_S else None,
            })
        elif f["t"] == "edge":
            ok = f["ok"] == 1
            self.edge = {
                "valid": ok, "state_code": f["st"], "quality_code": f["q"], "dropped_windows": f["drop"], "window_count": f["n"], "window_device_ts_ms": f["wts"],
                "model_version": f["mv"], "feature_version": f["fv"], "device_ts_ms": f["ts"], "received_at": now, "received_unix": wall,
                "severity": f.get("sev") if ok else None, "speed_bin": f.get("bin") if ok else None, "score": f.get("sc") if ok else None,
                "mse": f.get("mse") if ok else None, "threshold": f.get("th") if ok else None, "rpm": f.get("rpm") if ok else None,
                "feature_us": f.get("fus") if ok else None, "inference_us": f.get("ius") if ok else None, "max_total_us": f.get("mx") if ok else None,
                **{k: f[k] for k in ("model_hash", "quantization", "ram_bytes", "flash_bytes", "arena_bytes", "parity") if k in f},
            }
            self.edge_history.append({"t": wall, "score": self.edge["score"], "state": f["st"], "threshold": self.edge["threshold"], "rpm": self.edge["rpm"]})
            try:                                                        # optional sidecar in the active recording; never affects telemetry or the other recording files
                recorder.record_edge({"t": wall, "state": ("UNAVAILABLE", "NOT_RUNNING", "NORMAL", "SUSPECT", "ANOMALY")[f["st"]], "score": self.edge["score"],
                                      "threshold": self.edge["threshold"], "severity": self.edge["severity"],
                                      "quality": ("OK", "NO_SIGNAL", "CLIPPED", "NO_SPEED_CONTEXT", "MOTOR_STOPPED", "BAD_FEATURES")[f["q"]], "rpm": self.edge["rpm"],
                                      "model_version": f["mv"], "execution_source": "esp32s3" if (self.status or {}).get("mode") == "HW" else "host_firmware_c"})
            except Exception:
                pass
        elif f["t"] == "hw":
            self.hw_state = {
                "sensor_leds": list(f["sens"]),
                "rfid_health": f["rfid"],
                "wifi_ok": bool(f["wifi"]),
                "caps_mask": f["caps"],
                "rpm_nominal_max": f["rpm_nom"],
                "received_at": now, "received_unix": wall, "device_ts_ms": f["ts"],
            }
        elif f["t"] == "rfid_keys":
            self.rfid_keys = {"keys": list(f["keys"]), "count": f["n"], "max": f["max"], "enrolling": bool(f["enr"]), "left_s": f["left"], "persisted": bool(f["sv"]),
                              "received_at": now, "received_unix": wall, "device_ts_ms": f["ts"]}
        elif f["t"] == "rfid":
            target_rpm = f.get("sp") if "sp" in f else (RFID_DEFAULT_TARGET_RPM if f["act"] == "START" else (0.0 if f["act"] == "STOP" else None))
            ev_rec = {
                "event": f["ev"], "reader_health": f["rdr"], "authorized": bool(f["auth"]),
                "tag_hash": f["tag"], "action": f["act"], "reason": f["rsn"],
                "target_rpm": target_rpm, "device_ts_ms": f["ts"], "received_unix": wall,
            }
            self.rfid_events.append(ev_rec)
            if f["ev"] == "TAP" and f["act"] in ("START", "STOP", "DENIED"):
                tag = f.get("tag") or ""
                self.last_command_meta = {
                    "source": f"RFID key ({tag})" if tag else "RFID key",
                    "channel": "rfid",
                    "tag_hash": tag,
                    "command_id": None,
                    "action": f["act"],
                    "requested_rpm": float(target_rpm) if target_rpm is not None else None,
                    "acknowledgement": "REJECTED" if f["act"] == "DENIED" else "ACCEPTED",
                    "execution_state": "FAILED" if f["act"] == "DENIED" else ("EXECUTED" if f["act"] == "STOP" else "ACKNOWLEDGED"),
                    "reason": f["rsn"],
                    "updated_unix": wall,
                }
            ev.append("rfid")
        elif f["t"] == "slow":
            h_raw = f.get("housing")
            h_valid = bool(q & Q_BITS["housing"]) and h_raw is not None and math.isfinite(h_raw) and (-40.0 <= h_raw <= 180.0)
            self._set("housing", float(h_raw) if h_valid else None, h_valid, f["ts"], now)
        elif f["t"] == "status":
            previous_device = (self.status or {}).get("dev")
            if previous_device and f.get("dev") != previous_device:
                # A device identity change is a hard evidence boundary even if
                # the transport did not visibly disconnect first.
                self.edge = None
                self.edge_history.clear()
            self.status = f
            self.status_rx_wall = wall
            if self.expected_device_id is not None and f.get("dev") != self.expected_device_id:
                self.identity = "mismatch"
            elif self.expected_device_id is not None:
                self.identity = "verified"
            else:
                self.identity = "unverified"
            if f.get("dev") in ("", "UNPROVISIONED") and self.identity == "verified":
                self.identity = "unverified"
        return ev

    def operating_mode(self) -> str:
        """The mode the firmware reports (status 'opm'); REGULAR when none is reported (older image, no link): the boot default, never EXTENDED by guess."""
        return _operating_policy.normalize_operating_mode((self.status or {}).get("opm"))

    def operating_mode_reported(self) -> bool:
        return (self.status or {}).get("opm") in _operating_policy.OPERATING_MODES

    def freshness(self, now: float) -> Dict[str, Any]:
        age = None if self.last_fast_rx is None else now - self.last_fast_rx
        return {"fresh": age is not None and age <= STALE_AFTER_S, "age_s": age}

    def snapshot(self, now: float) -> Dict[str, Any]:
        fr = self.freshness(now)
        vals = {}
        for k in ("rpm", "current", "voltage", "power", "housing", "duty", "setpoint", "pwm_req", "ramp_up", "ramp_down",
                  "sound_dbfs", "sound_rms", "sound_dom_freq", "sound_centroid", "sound_crest",
                  "vib_rms", "vib_peak", "vib_crest", "vib_dom_freq", "vib_dom_amp", "vib_o1", "vib_o2", "vib_o3"):
            v = self.values.get(k)
            if v is None:
                vals[k] = None
            else:
                is_slow = k in ("housing", "sound_dbfs", "sound_rms", "sound_dom_freq", "sound_centroid", "sound_crest") or k.startswith("vib_")
                vals[k] = {"value": v["value"], "valid": v["valid"], "stale": (now - v["received_at"] > 5.0) if is_slow else (not fr["fresh"]), "origin": v["origin"],
                           "device_ts_ms": v.get("device_ts_ms"), "received_unix": v.get("received_unix")}
        a = self.accel
        vr = vals.get("vib_rms")
        if vr is not None and vr["valid"] and vr["value"] is not None:
            vals["vibration"] = {**vr, "origin": "derived_on_device_from_fifo", "note": "windowed RMS of the dynamic (gravity-removed) acceleration, computed on the device from 400 Hz ADXL345 FIFO samples"}
        else:
            vals["vibration"] = {"value": None, "valid": False, "stale": False, "origin": "unavailable", "note": "the firmware does not compute vibration RMS"}
        dyn = dynamic_acceleration(list(self.accel_axes))
        if dyn["available"] and a is not None and a["valid"]:
            vals["dynamic_acceleration"] = {"value": round(dyn["rms_g"], 4), "valid": True, "stale": now - a["received_at"] > 2.0, "device_ts_ms": a["device_ts_ms"],
                                            "received_unix": a.get("received_unix"), "origin": "derived_from_device_accel", "samples": dyn["n"], "window_s": dyn["span_s"],
                                            "sample_rate_hz": dyn["rate_hz"], "orientation_shift_g": dyn["orientation_shift_g"],
                                            "note": "gravity-removed dynamic acceleration (per-axis mean removed, vector RMS) over the last few seconds of 5 Hz samples; a coarse motion level, NOT vibration RMS and not frequency-resolved"}
        else:
            vals["dynamic_acceleration"] = {"value": None, "valid": False, "stale": False, "origin": "unavailable", "note": dyn.get("reason") or "no accelerometer frames received"}
        vals["acceleration"] = ({"value": None, "valid": False, "stale": False, "origin": "unavailable", "note": "no accelerometer frames received"} if a is None else
                                {"value": a["magnitude_g"], "x_g": a["x_g"], "y_g": a["y_g"], "z_g": a["z_g"], "valid": a["valid"], "stale": now - a["received_at"] > 2.0, "device_ts_ms": a["device_ts_ms"], "received_unix": a.get("received_unix"),
                                 "origin": "device_measurement", "note": "total acceleration magnitude INCLUDING gravity (about 1 g at rest); raw per-axis values in g; NOT vibration RMS"})
        for ax, key in (("x_g", "accel_x"), ("y_g", "accel_y"), ("z_g", "accel_z")):          # direct per-axis readings, independent of every derived feature
            vals[key] = ({"value": None, "valid": False, "stale": False, "origin": "unavailable", "note": "no accelerometer frames received"} if a is None else
                         {"value": a[ax], "valid": a["valid"], "stale": now - a["received_at"] > 2.0, "device_ts_ms": a["device_ts_ms"], "received_unix": a.get("received_unix"),
                          "origin": "device_measurement", "note": "raw ADXL345 acceleration on this axis, gravity included"})
        UNITS = {"rpm": "rpm", "current": "A", "voltage": "V", "power": "W", "housing": "°C", "duty": "%", "setpoint": "rpm", "acceleration": "g", "accel_x": "g", "accel_y": "g", "accel_z": "g", "vibration": "g", "dynamic_acceleration": "g",
                 "sound_dbfs": "dBFS", "sound_rms": "", "sound_dom_freq": "Hz", "sound_centroid": "Hz", "sound_crest": "",
                 "vib_rms": "g", "vib_peak": "g", "vib_crest": "", "vib_dom_freq": "Hz", "vib_dom_amp": "g", "vib_o1": "g", "vib_o2": "g", "vib_o3": "g"}
        st = self.status or {}
        for k, v in vals.items():                                       # every reading: unit, device identity, acquisition (device ms) and receipt (unix) time, source
            if v is not None and v.get("origin") != "unavailable":
                v.setdefault("unit", UNITS.get(k, ""))
                v.setdefault("device_id", st.get("dev"))
                v.setdefault("source", v.get("origin"))
        mode = st.get("mode")
        handshake = self.conn in (Conn.CONNECTED, Conn.STALE) and self.status is not None
        physical = bool(handshake and mode == "HW" and self.identity != "mismatch")
        aud = self.audio
        hw = self.hw_state
        identity, identity_source = self.identity_view(now)
        safety = self._safety(handshake)
        cmd_status = self._command_status_view(vals, st.get("drive"), now)
        stop_reason = self.last_stop_reason if fr["fresh"] else None
        rpm_entry = vals.get("rpm") or {}
        v_entry = vals.get("voltage") or {}
        i_entry = vals.get("current") or {}
        t_entry = vals.get("housing") or {}
        vib_entry = vals.get("vib_rms") or vals.get("vibration") or {}
        drive_raw = st.get("drive")
        drive_on = None if drive_raw is None else (str(drive_raw).upper() != "IDLE")
        op_class = classify_operating_severity(
            rpm=rpm_entry.get("value") if rpm_entry.get("valid") else None,
            requested_rpm=cmd_status.get("requested_rpm"),
            drive_on=drive_on,
            duty_pct=cmd_status.get("applied_pwm_pct"),
            pwm_saturated=bool(cmd_status.get("pwm_saturated")),
            voltage_v=v_entry.get("value") if v_entry.get("valid") else None,
            current_a=i_entry.get("value") if i_entry.get("valid") else None,
            temp_c=t_entry.get("value") if t_entry.get("valid") else None,
            vib_rms_g=vib_entry.get("value") if vib_entry.get("valid") else None,
            safety_state=safety.get("safety_state"),
            stop_reason=stop_reason or (None if safety.get("trip_reason") in (None, "", "NONE") else safety.get("trip_reason")),
            online=bool(handshake and fr["fresh"]),
            rpm_valid=bool(rpm_entry.get("valid", False)),
            operating_mode=self.operating_mode(),
            qualified=(bool(_operating_policy.HARDWARE_INVENTORY_V12["operating_range"].get("extended_pwm_qualified", False)) if self.operating_mode() == "EXTENDED" else None),
        )
        ctl_fresh = self.latest_ctl is not None and self.ctl_rx_mono is not None and (now - self.ctl_rx_mono) <= 3.0
        perf = {
            "control_loop": None if self.latest_ctl is None else {
                "loop_exec_us_max": self.latest_ctl.get("loop_exec_us_max"),
                "loop_period_us_max": self.latest_ctl.get("loop_period_us_max"),
                "fresh": ctl_fresh,
            },
            "edge_ai": None if self.edge_model is None else {
                "feature_us": self.edge_model.get("feature_us"),
                "inference_us": self.edge_model.get("inference_us"),
                "max_total_us": self.edge_model.get("max_total_us"),
                "inferences": self.edge_model.get("inferences"),
                "fresh": (now - self.edge_model["received_at"] <= 25.0),
            },
        }
        return {"connection": self.conn.value, "handshake": handshake, "identity": identity, "identity_source": identity_source, "device_id": st.get("dev"),
                "origin": "physical_device" if physical else ("device_firmware_simulation" if handshake else "none"),
                "label": "PHYSICAL DEVICE" if physical else ("DEVICE (FIRMWARE SIMULATION MODE)" if handshake else "SIMULATION"),
                "firmware": st.get("fw"), "wiring_id": st.get("wiring"), "wire_protocol": st.get("proto"), "firmware_mode": mode,
                **safety,
                # What a latched trip means and how to recover, for the operator (one explanation for every page; the firmware stays the only authority). Hall counters are used only while fresh.
                "protective_trip": (explain_trip(safety.get("trip_reason"), safety.get("fault_mask"), st.get("drive"), self.latest_ctl if ctl_fresh else None)
                                    if safety.get("safety_state") == "EMERGENCY_STOP" else None),
                "drive": st.get("drive"), "stop_reason": stop_reason, "hb_age_ms": st.get("hb_age"), "control_enabled_in_firmware": True if st else None,
                "telemetry_fresh": fr["fresh"], "telemetry_age_s": fr["age_s"], "last_rx_unix": self.last_rx_wall, "values": vals,
                "audio": None if aud is None else {**aud, "stale": now - aud["received_at"] > 5.0,
                                                    "spectrum": None if self.audio_spectrum is None else {**self.audio_spectrum, "stale": now - self.audio_spectrum["received_at"] > 5.0}},
                # Edge Neural AI as reported by the device. The execution source is derived from the link, never taken from the frame: only a handshaken
                # physical board reports "esp32s3"; the firmware running in its host simulation mode reports "host_firmware_c".
                "edge_model": None if self.edge_model is None else {**self.edge_model, "stale": now - self.edge_model["received_at"] > 25.0},
                "edge": None if self.edge is None else {**(self.edge_model or {}), **self.edge, "stale": now - self.edge["received_at"] > 5.0,
                                                          "execution_source": "esp32s3" if physical else "host_firmware_c"},
                "vib": None if self.vib is None else {**self.vib, "stale": now - self.vib["received_at"] > 5.0, "spectrum": self.vib_spectrum},
                "hw_state": hw,
                "sensor_health_leds": list(hw["sensor_leds"]) if hw else None,
                "rfid": {"health": hw["rfid_health"] if hw else (self.rfid_events[-1]["reader_health"] if self.rfid_events else 0),
                         "events": list(self.rfid_events)[-10:],
                         "default_target_rpm": RFID_DEFAULT_TARGET_RPM,
                         "keys": None if self.rfid_keys is None else {**self.rfid_keys, "stale": now - self.rfid_keys["received_at"] > 12.0}},
                "command_status": cmd_status,
                "operating_envelope": operating_envelope_dict(),
                "operating_classification": op_class,
                "operating_mode": self.operating_mode(),
                "performance": perf,
                "ctl": (None if self.latest_ctl is None else {
                    **self.latest_ctl,
                    "fresh": ctl_fresh,
                    "sat_hi": bool(self.latest_ctl.get("flags", 0) & 32),
                    "demand_clipped": bool(self.latest_ctl.get("flags", 0) & 512),
                    "deadband": bool(self.latest_ctl.get("flags", 0) & 8),
                }),
                "counters": dict(self.counters), "last_error": self.last_error, "error": self.error_info(),
                "port": self.port, "state_label": self.state_label(handshake, physical), "sensor_status": self.sensor_status(now),
                "sensor_health": self.sensor_health(now) if handshake else None,
                # Protocol v1 does not report direct_mode.  Never infer it from
                # mode=HW: strict and direct firmware can both be hardware mode.
                "direct_mode": None}

    def identity_view(self, now: float) -> "tuple[str, Optional[str]]":
        """verified = the configured expected id matched, OR the device proved in the authenticated-session handshake (HMAC over our fresh nonce with the
        provisioned per-device key) that it is the device it claims in its status frame. Never verified for an unprovisioned board or after the proof expired."""
        if self.identity == "mismatch":
            return "mismatch", "expected_device_id"
        if self.identity == "verified":
            return "verified", "expected_device_id"
        dev = (self.status or {}).get("dev")
        if (self.auth_verified_dev and dev == self.auth_verified_dev and dev not in ("", "UNPROVISIONED")
                and self.auth_verified_until is not None and now < self.auth_verified_until):
            return "verified", "authenticated_session"
        return self.identity, None

    def sensor_health(self, now: float) -> Dict[str, Any]:
        """Per-sensor health with warnings that name the sensor. Purely observational: nothing here gates a command."""
        ss = self.sensor_status(now)
        sensors: Dict[str, Dict[str, Any]] = {}
        warnings: List[Dict[str, str]] = []
        for name, (sigs, label, window) in ESSENTIAL_SENSORS.items():
            states, isolated = [], 0
            for sig in sigs:
                st = ss.get(sig, "unavailable")
                tr = self.sensor_track.get(sig) or {}
                isolated += sum(1 for t in tr.get("invalid_times", ()) if now - t <= ISOLATED_WINDOW_S)
                if st == "invalid":
                    since = tr.get("invalid_since")
                    st = "failed" if (since is not None and now - since >= window) else "invalid_sample"
                states.append(st)
            order = ("failed", "stale", "unavailable", "invalid_sample", "valid")
            state = next(o for o in order if o in states)
            sensors[name] = {"class": "essential", "label": label, "signals": list(sigs), "state": state, "invalid_samples_60s": isolated}
            if state == "failed":
                warnings.append({"sensor": name, "level": "critical",
                                 "message": f"{label}: sustained invalid readings (> {window:g} s). Essential feedback: the firmware refuses START and its protections act on it."})
            elif state == "invalid_sample":
                warnings.append({"sensor": name, "level": "info",
                                 "message": f"{label}: isolated invalid sample (not a failure); the value is shown as invalid, never as a number."})
            elif state in ("stale", "unavailable"):
                warnings.append({"sensor": name, "level": "warning", "message": f"{label}: no current data ({state})."})
        acc_states = (ss.get("acceleration"), ss.get("vibration_rms"))
        acc = "valid" if "valid" in acc_states else ("invalid" if "invalid" in acc_states else ("stale" if "stale" in acc_states else "unavailable"))
        optional = {
            "adxl345": ("ADXL345 accelerometer", acc, "vibration analytics"),
            "inmp441": ("INMP441 microphone", ss.get("microphone", "unavailable"), "acoustic analytics"),
        }
        hw = self.hw_state
        rfid = None if hw is None else hw.get("rfid_health")
        optional["rc522_rfid"] = ("RC522 RFID reader", "unavailable" if rfid is None or rfid == 0 else ("valid" if rfid == 1 else "invalid"),
                                  "RFID start/stop (web control unaffected)")
        for name, (label, st, what) in optional.items():
            sensors[name] = {"class": "optional", "label": label, "state": st}
            if st in ("invalid", "stale"):
                warnings.append({"sensor": name, "level": "warning",
                                 "message": f"{label}: data {st}; {what} paused and marked invalid. Motor control and all other analytics continue; "
                                            "restores automatically when valid data returns."})
            elif st == "unavailable":
                warnings.append({"sensor": name, "level": "info",
                                 "message": f"{label}: not reporting (not fitted or no data yet); {what} unavailable. Motor control and all other analytics continue."})
        sensors["oled"] = {"class": "optional", "label": "OLED display", "state": "not_reported", "note": "the firmware does not report display health; it never affects control"}
        return {"sensors": sensors, "warnings": warnings,
                "essential_ok": all(sensors[n]["state"] in ("valid", "invalid_sample") for n in ESSENTIAL_SENSORS),
                "note": "observational only: optional-sensor state never gates control; essential feedback is enforced by the firmware itself"}

    def record_host_command(self, cmd_id: int, action: str, params: Dict[str, Any], user: str, state: str, ack_reason: str = "", wall: Optional[float] = None) -> None:
        """Record latest website/API motion command so Website and RFID command provenance stay synchronized."""
        if action not in ("START", "STOP", "SET_SPEED", "SET_PWM", "SET_RAMP"):
            return
        ack = "REJECTED" if state in ("REJECTED", "FAILED") else ("ACCEPTED" if state in ("ACKNOWLEDGED", "EXECUTED") else state)
        raw_rpm = params.get("rpm") if action == "SET_SPEED" else (0.0 if action == "STOP" else None)
        parsed_rpm: Optional[float] = None
        if raw_rpm is not None and not isinstance(raw_rpm, bool):
            try:
                v = float(raw_rpm)
                if math.isfinite(v):
                    parsed_rpm = v
            except (TypeError, ValueError):
                parsed_rpm = None
        self.last_command_meta = {
            "source": f"Website ({user or 'operator'})",
            "channel": "website",
            "tag_hash": None,
            "command_id": cmd_id,
            "action": action,
            "requested_rpm": parsed_rpm,
            "acknowledgement": ack,
            "execution_state": state,
            "reason": ack_reason or "",
            "updated_unix": wall if wall is not None else (self.last_rx_wall or 0.0),
        }

    def _command_status_view(self, vals: Dict[str, Any], drive: Optional[str], now: Optional[float] = None) -> Dict[str, Any]:
        """Authoritative combined Website + RFID command source, setpoint, measured RPM, PWM, ACK and execution status."""
        meta = dict(self.last_command_meta or {})
        rpm_item = vals.get("rpm") or {}
        sp_item = vals.get("setpoint") or {}
        duty_item = vals.get("duty") or {}
        measured_rpm = rpm_item.get("value") if rpm_item.get("valid") else None
        rpm_available = bool(rpm_item.get("valid") and not rpm_item.get("stale") and measured_rpm is not None)
        live_sp = sp_item.get("value") if sp_item.get("valid") else None
        req_rpm = live_sp if live_sp is not None else meta.get("requested_rpm")
        applied_pwm = duty_item.get("value") if duty_item.get("valid") else None
        rpm_error = (
            round(float(req_rpm) - float(measured_rpm), 1)
            if (drive == "CLOSED_LOOP" and rpm_available and req_rpm is not None)
            else None
        )

        ctl = self.latest_ctl
        ctl_fresh = bool(ctl is not None and (now is None or (self.ctl_rx_mono is not None and (now - self.ctl_rx_mono) <= 3.0)))
        ctl_flags = int(ctl.get("flags") or 0) if (ctl and ctl_fresh) else 0
        ctl_sat_hi = bool(ctl_flags & 32)
        ctl_clipped = bool(ctl_flags & 512)
        max_duty = float(getattr(self, "approved_max_duty_pct", 100.0) or 100.0)

        pwm_saturated = False
        saturation_reason = None
        feedback_limitation = None
        if drive == "CLOSED_LOOP":
            if rpm_available:
                err_pos = rpm_error is not None and rpm_error > max(40.0, 0.03 * float(req_rpm or 0.0))
                at_duty_limit = applied_pwm is not None and applied_pwm >= (max_duty - 0.5)
                if err_pos and (at_duty_limit or ctl_sat_hi or ctl_clipped):
                    pwm_saturated = True
                    saturation_reason = (
                        f"Controller saturated at {max_duty:.1f}% max permitted PWM — "
                        f"requested {req_rpm or 0:.0f} rpm cannot be reached under current electrical/duty limits "
                        f"(measuring {measured_rpm:.0f} rpm)."
                    )
                    exec_status = f"Saturated at {max_duty:.1f}% max PWM ({measured_rpm:.0f} / {req_rpm or 0:.0f} rpm)"
                else:
                    exec_status = f"Closed-loop tracking ({measured_rpm:.0f} / {req_rpm or 0:.0f} rpm)"
            else:
                exec_status = "Waiting for Hall RPM feedback (target speed unverified)"
                target_str = f"{req_rpm:.0f} rpm" if req_rpm is not None else "target speed"
                feedback_limitation = (
                    f"Target speed {target_str} requested (CLOSED_LOOP), but valid Hall RPM feedback is unavailable — "
                    "driving on feedforward estimate without closed-loop trim."
                )
        elif drive == "OPEN_LOOP":
            exec_status = f"Active open-loop ({applied_pwm:.1f}% PWM)" if applied_pwm is not None else "Active open-loop"
        elif meta.get("action") == "DENIED":
            exec_status = f"Denied ({meta.get('reason') or 'REJECTED'})"
        elif meta.get("execution_state") in ("REJECTED", "FAILED") and self._fault_since_cleared(meta):
            exec_status = "Stopped (IDLE) - protective fault cleared on the device"
        elif meta.get("execution_state") in ("REJECTED", "FAILED"):
            exec_status = f"{meta['execution_state']} ({meta.get('reason') or 'error'})"
        else:
            exec_status = "Stopped (IDLE)"

        return {
            "source": meta.get("source") or "None",
            "channel": meta.get("channel") or "none",
            "tag_hash": meta.get("tag_hash"),
            "command_id": meta.get("command_id"),
            "action": meta.get("action") or ("IDLE" if drive == "IDLE" else (drive or "NONE")),
            "control_mode": drive or "UNKNOWN",
            "requested_rpm": req_rpm,
            "measured_rpm": measured_rpm,
            "rpm_error": rpm_error,
            "rpm_valid": bool(rpm_item.get("valid")),
            "rpm_feedback_available": rpm_available,
            "applied_pwm_pct": applied_pwm,
            "max_duty_pct": max_duty,
            "pwm_saturated": pwm_saturated,
            "saturation_reason": saturation_reason,
            "raw_rpm": round(float(ctl["raw_rpm"]), 1) if (ctl and ctl_fresh and isinstance(ctl.get("raw_rpm"), (int, float))) else None,
            "filtered_rpm": round(float(ctl["filtered_rpm"]), 1) if (ctl and ctl_fresh and isinstance(ctl.get("filtered_rpm"), (int, float))) else None,
            "ff_pct": round(float(ctl["ff_pct"]), 2) if (ctl and ctl_fresh and isinstance(ctl.get("ff_pct"), (int, float))) else None,
            "kp_pct": round(float(ctl["kp_pct"]), 2) if (ctl and ctl_fresh and isinstance(ctl.get("kp_pct"), (int, float))) else None,
            "ki_pct": round(float(ctl["ki_pct"]), 2) if (ctl and ctl_fresh and isinstance(ctl.get("ki_pct"), (int, float))) else None,
            "loop_exec_us_max": int(ctl["loop_exec_us_max"]) if (ctl and ctl_fresh and isinstance(ctl.get("loop_exec_us_max"), (int, float))) else None,
            "loop_period_us_max": int(ctl["loop_period_us_max"]) if (ctl and ctl_fresh and isinstance(ctl.get("loop_period_us_max"), (int, float))) else None,
            "ctl_flags": ctl_flags if (ctl and ctl_fresh) else None,
            "acknowledgement": meta.get("acknowledgement") or "NONE",
            "execution_state": meta.get("execution_state") or ("IDLE" if drive == "IDLE" else "ACTIVE"),
            "execution_status": exec_status,
            "reason": meta.get("reason") or (self.last_stop_reason or ""),
            "feedback_limitation": feedback_limitation,
            "updated_unix": meta.get("updated_unix"),
        }

    FAULT_REJECTIONS = ("FAULT_ACTIVE", "PROTECTIVE_TRIP_LATCHED")

    def _fault_since_cleared(self, meta: Dict[str, Any]) -> bool:
        """A rejection caused by a protective latch is history once a LATER device status reports OK with fault mask 0: it must not keep showing as current."""
        st = self.status or {}
        reason = str(meta.get("reason") or "")
        if reason not in self.FAULT_REJECTIONS:
            return False
        return (st.get("state") == "OK" and not st.get("fm") and self.status_rx_wall is not None
                and self.status_rx_wall > float(meta.get("updated_unix") or 0.0))

    def _safety(self, handshake: bool) -> Dict[str, Any]:
        """Safety fields from the authoritative device status (telemetry/device_status.py); never a hard-coded OK."""
        import time as _t
        from torqva.telemetry.device_status import device_status
        ds = device_status(self.status, self.status_rx_wall, _t.time(), handshake)
        return {"device_status": ds, "safety_state": ds["state"], "trip_reason": ds["reason"] if ds["fresh"] else None,
                "fault_mask": ds["fault_mask"] if ds["fresh"] else None}

    def state_label(self, handshake: bool, physical: bool) -> str:
        c = self.conn
        if c == Conn.DISCONNECTED:
            return "DISCONNECTED"
        if c == Conn.ERROR:
            return "CONNECTION ERROR"
        if c == Conn.STALE:
            return "TELEMETRY STALE"
        if c == Conn.CONNECTING:
            if self.last_error_code == "HANDSHAKE_INVALID":
                return "HANDSHAKE INVALID"
            return "PORT OPEN - WAITING FOR HANDSHAKE" + (" (receiving non-TORQVA data)" if self.counters["malformed"] and not handshake else "")
        return "PHYSICAL DEVICE CONNECTED" if physical else "DEVICE CONNECTED (FIRMWARE SIMULATION MODE)"

    def sensor_status(self, now: float) -> Dict[str, str]:
        """valid | invalid | stale | unavailable per sensor (unavailable = this firmware does not report it, or no frame yet)."""
        out: Dict[str, str] = {}
        for k in ("rpm", "current", "voltage", "power", "housing"):
            v = self.values.get(k)
            old = v is not None and now - v["received_at"] > (5.0 if k == "housing" else STALE_AFTER_S)
            out[k] = "unavailable" if (v is None or v.get("origin") == "unavailable") else ("stale" if old else ("valid" if v["valid"] else "invalid"))
        a = self.accel
        out["acceleration"] = "unavailable" if a is None else ("stale" if now - a["received_at"] > 2.0 else ("valid" if a["valid"] else "invalid"))
        vb = self.vib
        out["vibration_rms"] = "unavailable" if vb is None else ("stale" if now - vb["received_at"] > 5.0 else ("valid" if vb["valid"] else "invalid"))
        aud = self.audio
        out["microphone"] = "unavailable" if aud is None else ("stale" if now - aud["received_at"] > 5.0 else ("valid" if aud["valid"] else "invalid"))
        return out

    def error_info(self) -> Optional[Dict[str, Any]]:
        if not self.last_error_code:
            return None
        summary, steps = ERROR_HELP.get(self.last_error_code, (self.last_error, []))
        steps = list(steps)
        if self.last_error_code in ("HANDSHAKE_INVALID", "HANDSHAKE_TIMEOUT") and any(m in s for s in self.samples for m in LEGACY_MARKERS):
            summary = "The attached board is running the legacy monitoring sketch, not TORQVA firmware."
            steps.insert(0, "Its serial output matches the legacy smart_motor_monitor sketch (human-readable status text). That sketch has been retired from the TORQVA repository (it accepted unauthenticated network motor commands and had no interlocks) and its text is not TORQVA telemetry. TORQVA sent nothing to it.")
            steps.append("Moving the board to the supported TORQVA firmware (firmware) is a deliberate human decision; TORQVA never flashes firmware.")
        return {"code": self.last_error_code, "message": summary, "detail": self.last_error_detail or self.last_error, "recovery": steps}

    def history_series(self, signal: str, seconds: float, wall_now: float) -> List[List[Any]]:
        if signal == "acceleration":
            pts = [[t, m] for t, m in self.accel_history if t >= wall_now - seconds]       # total magnitude (g, gravity included); None = invalid
            if len(pts) > 400:
                from torqva.telemetry.decimation import decimate_min_max
                return decimate_min_max(pts, max_points=400)
            return pts
        if signal == "vibration":
            signal = "vib_rms"                                          # the device-computed windowed vibration RMS                                                   # no vibration RMS exists; the old magnitude-std series was mislabelled and is gone
        if signal in ("accel_x", "accel_y", "accel_z"):
            idx = {"accel_x": 1, "accel_y": 2, "accel_z": 3}[signal]
            lo = wall_now - seconds
            pts = [[s[0], s[idx]] for s in self.accel_axes if s[0] >= lo]
            if len(pts) > 400:
                from torqva.telemetry.decimation import decimate_min_max
                return decimate_min_max(pts, max_points=400)
            return pts
        if signal == "dynamic_acceleration":
            lo = wall_now - seconds
            pts = [[t, r] for t, r in dynamic_acceleration_series(list(self.accel_axes)) if t >= lo]
            if len(pts) > 400:
                from torqva.telemetry.decimation import decimate_min_max
                return decimate_min_max(pts, max_points=400)
            return pts
        if signal in ("vib_rms", "vib_peak", "vib_dom_freq", "vib_crest"):
            lo = wall_now - seconds
            pts = [[h["t"], h.get(signal)] for h in self.vib_history if h["t"] >= lo]
            return pts
        if signal in ("sound_dbfs", "sound_rms", "sound_dom_freq", "sound_centroid"):
            lo = wall_now - seconds
            pts = [[h["t"], h.get(signal)] for h in self.audio_history if h["t"] >= lo]
            if len(pts) > 400:
                from torqva.telemetry.decimation import decimate_min_max
                return decimate_min_max(pts, max_points=400)
            return pts
        if signal not in ("rpm", "setpoint", "rpm_error", "current", "voltage", "power", "duty", "housing"):
            raise ValueError("unsupported signal")
        lo = wall_now - seconds
        pts = [[h["t"], h.get(signal)] for h in self.history if h["t"] >= lo]          # None = invalid reading: a gap in the chart, never a zero
        if len(pts) > 400:
            from torqva.telemetry.decimation import decimate_min_max
            return decimate_min_max(pts, max_points=400)
        return pts

    _HIST_SIGNALS = frozenset(("rpm", "setpoint", "rpm_error", "current", "voltage", "power", "duty", "housing"))
    _AUDIO_SIGNALS = frozenset(("sound_dbfs", "sound_rms", "sound_dom_freq", "sound_centroid"))
    _VIB_SIGNALS = frozenset(("vib_rms", "vib_peak", "vib_dom_freq", "vib_crest"))
    _ACCEL_AXES_SIGNALS = {"accel_x": 1, "accel_y": 2, "accel_z": 3}

    def histories(self, signals: Sequence[str], seconds: float, wall_now: float) -> Dict[str, List[List[Any]]]:
        """Fetch multiple signal history series in a single pass per backing ring buffer."""
        unique = list(dict.fromkeys(signals))
        for sig in unique:
            if (
                sig not in self._HIST_SIGNALS
                and sig not in self._AUDIO_SIGNALS
                and sig not in self._VIB_SIGNALS
                and sig not in self._ACCEL_AXES_SIGNALS
                and sig not in ("acceleration", "vibration", "dynamic_acceleration")
            ):
                raise ValueError("unsupported signal")

        lo = wall_now - seconds
        out: Dict[str, List[List[Any]]] = {}

        hist_sigs = [s for s in unique if s in self._HIST_SIGNALS]
        if hist_sigs:
            buckets: Dict[str, List[List[Any]]] = {s: [] for s in hist_sigs}
            for h in self.history:
                t = h["t"]
                if t >= lo:
                    for s in hist_sigs:
                        buckets[s].append([t, h.get(s)])
            for s, pts in buckets.items():
                if len(pts) > 400:
                    from torqva.telemetry.decimation import decimate_min_max
                    pts = decimate_min_max(pts, max_points=400)
                out[s] = pts

        audio_sigs = [s for s in unique if s in self._AUDIO_SIGNALS]
        if audio_sigs:
            buckets = {s: [] for s in audio_sigs}
            for h in self.audio_history:
                t = h["t"]
                if t >= lo:
                    for s in audio_sigs:
                        buckets[s].append([t, h.get(s)])
            for s, pts in buckets.items():
                if len(pts) > 400:
                    from torqva.telemetry.decimation import decimate_min_max
                    pts = decimate_min_max(pts, max_points=400)
                out[s] = pts

        vib_reqs = [s for s in unique if s in self._VIB_SIGNALS or s == "vibration"]
        if vib_reqs:
            buckets = {s: [] for s in vib_reqs}
            for h in self.vib_history:
                t = h["t"]
                if t >= lo:
                    for s in vib_reqs:
                        key = "vib_rms" if s == "vibration" else s
                        buckets[s].append([t, h.get(key)])
            for s, pts in buckets.items():
                out[s] = pts

        if "acceleration" in unique:
            pts = [[t, m] for t, m in self.accel_history if t >= lo]
            if len(pts) > 400:
                from torqva.telemetry.decimation import decimate_min_max
                pts = decimate_min_max(pts, max_points=400)
            out["acceleration"] = pts

        axes_sigs = [s for s in unique if s in self._ACCEL_AXES_SIGNALS]
        need_dyn = "dynamic_acceleration" in unique
        if axes_sigs or need_dyn:
            axes_list = list(self.accel_axes)
            if axes_sigs:
                buckets = {s: [] for s in axes_sigs}
                for row in axes_list:
                    t = row[0]
                    if t >= lo:
                        for s in axes_sigs:
                            buckets[s].append([t, row[self._ACCEL_AXES_SIGNALS[s]]])
                for s, pts in buckets.items():
                    if len(pts) > 400:
                        from torqva.telemetry.decimation import decimate_min_max
                        pts = decimate_min_max(pts, max_points=400)
                    out[s] = pts
            if need_dyn:
                pts = [[t, r] for t, r in dynamic_acceleration_series(axes_list) if t >= lo]
                if len(pts) > 400:
                    from torqva.telemetry.decimation import decimate_min_max
                    pts = decimate_min_max(pts, max_points=400)
                out["dynamic_acceleration"] = pts

        return {s: out[s] for s in unique}


# --------------------------------------------------------------------------------------------------------------- command lifecycle
