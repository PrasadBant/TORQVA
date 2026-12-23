"""Authoritative Page 2 — Adaptive Anomaly Detection Engine.

Implements TORQVA's 4-layer hybrid passive anomaly detection across PHYSICAL and SIMULATION modes:
  Layer A — Engineering & measurement rules (plausibility, stale/dropout, command-vs-response, overcurrent, thermal, flatline, spikes)
  Layer B — Statistical anomaly detection (rolling median/MAD, robust standardized z-score, EWMA, two-sided CUSUM, rate-of-change, regime bucketing)
  Layer C — Multisensor & multivariate anomaly detection (coupled electro-mechanical/thermal/voltage-motion patterns, Mahalanobis subspace distance, contributions, correlation matrix)
  Layer D — Gradual abnormality / drift detection (sustained heating, rising current demand at constant duty/speed, speed stability decline, reference shift)

Strict engineering & honesty boundaries:
- Passive only: never sends motor commands, adjusts PWM, starts tests, or creates unnecessary blockers.
- Strict mode isolation: PHYSICAL and SIMULATION maintain separate rolling states, buffers, scores, and incidents.
- Provenance-respecting: consumes normalized measurements (`measurements.py`) without zero-filling missing data or substituting `accel_variability` for `vib_rms`.
- Reference-aware: consumes motor-specific healthy references (`references.py`) for comparable regimes; never claims a trained physical model before one is validated & active.
- Historical recordings follow `recordings.py` classification; unverified/test/simulation sessions never leak into physical learning.
"""
from __future__ import annotations

import collections
import csv
import math
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

import torqva.safety.operating_policy as _operating_policy
from torqva.intelligence.snapshots import Frozen
from torqva.intelligence import measurements as M
from torqva.intelligence import recordings as REC
from torqva.telemetry.device_state import classify_operating_severity, operating_envelope_dict

REGULAR_RPM_MAX = float(getattr(_operating_policy, "REGULAR_RPM_MAX", 2400.0))
NOMINAL_RPM_MAX = float(getattr(_operating_policy, "NOMINAL_RPM_MAX", 3000.0))
OVERSPEED_WARN_RPM = float(getattr(_operating_policy, "OVERSPEED_WARN_RPM", 3150.0))
OVERSPEED_PROTECT_RPM = float(getattr(_operating_policy, "OVERSPEED_PROTECT_RPM", 3600.0))
EXTENDED_MEASUREMENT_MAX_RPM = float(getattr(_operating_policy, "EXTENDED_MEASUREMENT_MAX_RPM", 30000.0))

# Physical & simulation tracked signals for statistical/heatmap/correlation views
PHYS_TRACKED = ("rpm", "current", "voltage", "housing", "power", "accel_variability", "vib_rms", "vib_peak", "vib_dom_freq", "vib_o1", "heating_rate", "speed_stability", "duty", "sound_dbfs", "sound_dom_freq")
SIM_TRACKED = ("rpm", "current", "voltage", "housing", "power", "vib_rms", "v1x", "v2x", "v3x", "vhf", "duty")
CORR_SIGNALS_PHYS = ("rpm", "current", "voltage", "housing", "power", "accel_variability", "vib_rms", "duty")
CORR_SIGNALS_SIM = ("rpm", "current", "voltage", "housing", "power", "vib_rms", "duty")

STEADY_SPEED_REGIMES = ("low_speed", "mid_speed", "high_speed")
SPEED_COUPLED_SIGNALS = (
    "rpm", "current", "power", "accel_variability",
    "vib_rms", "vib_peak", "vib_dom_freq", "vib_o1",
    "sound_dbfs", "sound_dom_freq", "speed_stability",
)

# Minimum floor scales so quiet steady signals do not produce false multi-sigma alerts on quantization noise
ABS_SCALE_FLOOR: Dict[str, float] = {
    "rpm": 25.0,
    "current": 0.06,
    "voltage": 0.25,
    "housing": 0.35,
    "power": 1.5,
    "accel_variability": 0.018,
    "acceleration": 0.04,
    "heating_rate": 0.5,
    "speed_stability": 1.0,
    "duty": 1.0,
    "sound_dbfs": 3.0,
    "sound_dom_freq": 40.0,
    "vib_rms": 0.015,
    "vib_peak": 0.04,
    "vib_dom_freq": 15.0,
    "v1x": 0.010,
    "v2x": 0.008,
    "v3x": 0.006,
    "vhf": 0.006,
}
REL_SCALE_FLOOR = 0.03

MIN_STAT_SAMPLES = 8
MIN_DRIFT_SAMPLES = 20
MIN_DRIFT_SPAN_S = 30.0
STARTUP_GRACE_S = 5.0
PERSISTENCE_OBS = 3
CLEARING_OBS = 3
MAX_HISTORY_POINTS = 360

# Engineering rule defaults (overridden from limits_mgr when enabled)
DEFAULT_CURRENT_WARN_A = 5.0
DEFAULT_CURRENT_TRIP_A = 8.0
DEFAULT_TEMP_WARN_C = 60.0
DEFAULT_TEMP_CRIT_C = 75.0
DEFAULT_HEAT_WARN_CMIN = 4.0
DEFAULT_HEAT_CRIT_CMIN = 8.0
DEFAULT_VOLT_MIN_V = 10.0
DEFAULT_VOLT_MAX_V = 30.0


def _fin(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _r(x: Optional[float], d: int = 3) -> Optional[float]:
    if x is None or not _fin(x):
        return None
    return round(float(x), d)


def _robust_stats(arr: Sequence[float], floor: float) -> Dict[str, float]:
    a = np.asarray(arr, dtype=float)
    n = len(a)
    mean = float(np.mean(a))
    med = float(np.median(a))
    std = float(np.std(a, ddof=1)) if n > 1 else 0.0
    mad = float(np.median(np.abs(a - med)))
    robust_std = 1.4826 * mad
    scale = max(robust_std, std * 0.5, floor, REL_SCALE_FLOOR * abs(med))
    scale = max(scale, 0.10 * abs(med)) if floor >= 0.015 and floor < 0.1 and abs(med) > 0.0 else scale
    return {"n": float(n), "mean": mean, "median": med, "std": std, "mad": mad, "scale": scale}


def _safe_limits() -> Dict[str, Any]:
    try:
        from torqva.safety.limits_manager import limits_mgr
        raw = limits_mgr.get_limits().get("limits", {})
        return raw if isinstance(raw, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _limit_val(limits: Dict[str, Any], key: str, default: float) -> float:
    entry = limits.get(key)
    if isinstance(entry, dict) and entry.get("enabled", True) and _fin(entry.get("value")):
        return float(entry["value"])
    return default


def _operating_zone_for_rpm(rpm: Optional[float], *, online: bool = True, driven: bool = True) -> str:
    if not online:
        return "OFFLINE"
    if not driven and (rpm is None or float(rpm) < 40.0):
        return "IDLE"
    if rpm is None or not _fin(rpm):
        return "UNKNOWN"
    r = float(rpm)
    if r >= OVERSPEED_PROTECT_RPM:
        return "OVERSPEED_CRITICAL"
    if r > NOMINAL_RPM_MAX:
        return "OVERSPEED_WARNING"
    if r > REGULAR_RPM_MAX:
        return "EXTENDED"
    return "REGULAR"


def _zone_for_row(row: Dict[str, Any]) -> Optional[str]:
    z = row.get("operating_zone")
    if isinstance(z, str) and z:
        return z
    rv = row.get("rpm")
    if _fin(rv):
        return _operating_zone_for_rpm(float(rv), online=True, driven=True)
    return None


def _same_operating_point(row: Dict[str, Any], now: Dict[str, Any]) -> bool:
    """True when a history row was recorded at (about) the same commanded operating point as `now`."""
    for key, floor, rel in (("sp", 50.0, 0.04), ("duty", 2.0, 0.06), ("rpm", 80.0, 0.05)):
        a, b = row.get(key), now.get(key)
        if _fin(a) and _fin(b):
            return abs(float(a) - float(b)) <= max(floor, rel * abs(float(b)))
    return True


def _classify_regime(
    rpm: Optional[float],
    duty: Optional[float],
    cmd_changed_age_s: Optional[float],
    online: bool,
) -> Dict[str, Any]:
    if not online:
        return {
            "operating_state": "OFFLINE",
            "regime_key": "offline",
            "operating_zone": "OFFLINE",
            "label": "Telemetry offline",
            "in_startup_grace": False,
        }
    in_grace = cmd_changed_age_s is not None and 0.0 <= cmd_changed_age_s < STARTUP_GRACE_S
    d = float(duty) if _fin(duty) else 0.0
    r = float(rpm) if _fin(rpm) else None
    if d <= 0.5 and (r is None or r < 40.0):
        return {
            "operating_state": "IDLE_STOPPED",
            "regime_key": "idle",
            "operating_zone": "IDLE",
            "label": "Idle / stopped",
            "in_startup_grace": in_grace,
        }
    if d <= 0.5 and r is not None and r >= 40.0:
        return {
            "operating_state": "COASTING_DOWN",
            "regime_key": "coasting",
            "operating_zone": _operating_zone_for_rpm(r, online=True, driven=False),
            "label": "Coasting down",
            "in_startup_grace": in_grace,
        }
    op_zone = _operating_zone_for_rpm(r, online=True, driven=True)
    if in_grace:
        return {
            "operating_state": "STARTUP_TRANSIENT",
            "regime_key": "startup",
            "operating_zone": op_zone,
            "label": "Startup / speed change",
            "in_startup_grace": True,
        }
    # Steady driven speed or duty band aligned with 0–2400 regular / 2400–3000 extended nominal range
    if r is not None:
        if r < 1000.0:
            band = ("low_speed", "Low speed (< 1000 rpm)")
        elif r < 2000.0:
            band = ("mid_speed", "Medium speed (1000–2000 rpm)")
        elif r <= REGULAR_RPM_MAX:
            band = ("high_speed", f"Regular high speed (2000–{REGULAR_RPM_MAX:.0f} rpm)")
        elif r <= NOMINAL_RPM_MAX:
            band = ("high_speed", f"Extended high speed ({REGULAR_RPM_MAX:.0f}–{NOMINAL_RPM_MAX:.0f} rpm)")
        elif r < OVERSPEED_PROTECT_RPM:
            band = ("overspeed", f"Overspeed warning (> {NOMINAL_RPM_MAX:.0f} rpm)")
        else:
            band = ("overspeed", f"Overspeed protection (>= {OVERSPEED_PROTECT_RPM:.0f} rpm)")
    else:
        if d < 35.0:
            band = ("low_duty", "Low commanded duty (< 35%)")
        elif d < 70.0:
            band = ("mid_duty", "Medium commanded duty (35–70%)")
        else:
            band = ("high_duty", "High commanded duty (>= 70%)")
    return {
        "operating_state": "DRIVEN_STEADY",
        "regime_key": band[0],
        "operating_zone": op_zone,
        "label": band[1],
        "in_startup_grace": False,
    }


def _reference_readiness_info(
    mode: str,
    reg_info: Dict[str, Any],
    regime: Dict[str, Any],
    vals: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    """Determines whether a comparable healthy reference exists for the current operating condition."""
    if mode == "SIMULATION":
        return {
            "state": "ACTIVE",
            "detail": "Simulation speed-bin reference active (simulated data only)",
            "active_version": "sim-c1",
            "comparable": True,
            "unfamiliar_reason": None,
            "operating_point": None,
        }
    rr = (reg_info or {}).get("readiness") or {"state": "NO_REFERENCE", "detail": "no reference registry"}
    active = (reg_info or {}).get("active")
    base_state = rr.get("state", "NO_REFERENCE")
    if base_state != "ACTIVE" or not active:
        return {
            "state": base_state,
            "detail": rr.get("detail") or "No active motor-specific healthy reference calibrated yet.",
            "active_version": None,
            "comparable": False,
            "unfamiliar_reason": None,
            "operating_point": None,
        }
    summary = active.get("summary") or {}
    op = active.get("operating_point") or summary.get("operating_point") or {}
    # Check operating-regime comparability: support both normalized (rpm_mean/duty_mean) and ReferenceRegistry (rpm/duty_pct) shapes
    rpm_now = (vals.get("rpm") or {}).get("value") if (vals.get("rpm") or {}).get("source") == M.MEASURED else None
    duty_now = (vals.get("duty") or {}).get("value")
    ref_rpm = op.get("rpm_mean") if _fin(op.get("rpm_mean")) else (op.get("rpm") if _fin(op.get("rpm")) else ((summary.get("rpm") or {}).get("mean")))
    ref_duty = op.get("duty_mean") if _fin(op.get("duty_mean")) else op.get("duty_pct")
    if regime.get("operating_state") == "IDLE_STOPPED":
        return {
            "state": "ACTIVE",
            "detail": f"Reference v{active.get('version')} is active; motor is currently idle/stopped so driven baseline deviations are paused.",
            "active_version": active.get("version"),
            "comparable": False,
            "unfamiliar_reason": "Motor is currently idle/stopped while the active healthy reference represents driven operation.",
            "operating_point": op,
            "summary": summary,
        }
    if _fin(rpm_now) and _fin(ref_rpm) and ref_rpm > 50.0:
        tol = max(250.0, 0.25 * float(ref_rpm))
        if abs(float(rpm_now) - float(ref_rpm)) > tol:
            return {
                "state": "UNFAMILIAR_OPERATING_CONDITION",
                "detail": f"Current speed ({rpm_now:.0f} rpm) differs materially from healthy reference v{active.get('version')} ({ref_rpm:.0f} rpm ± {tol:.0f} rpm).",
                "active_version": active.get("version"),
                "comparable": False,
                "unfamiliar_reason": f"Measured speed {rpm_now:.0f} rpm is outside the calibrated band around {ref_rpm:.0f} rpm.",
                "operating_point": op,
                "summary": summary,
            }
    elif _fin(duty_now) and _fin(ref_duty) and abs(float(duty_now) - float(ref_duty)) > 15.0:
        return {
            "state": "UNFAMILIAR_OPERATING_CONDITION",
            "detail": f"Commanded duty ({duty_now:.0f}%) differs from healthy reference v{active.get('version')} ({ref_duty:.0f}%).",
            "active_version": active.get("version"),
            "comparable": False,
            "unfamiliar_reason": f"Duty {duty_now:.0f}% is outside ±15% of reference duty {ref_duty:.0f}%.",
            "operating_point": op,
            "summary": summary,
        }
    rpm_txt = f"{float(ref_rpm):.0f}" if _fin(ref_rpm) else "—"
    return {
        "state": "ACTIVE",
        "detail": f"Comparing live telemetry against validated physical reference v{active.get('version')} (captured at {rpm_txt} rpm).",
        "active_version": active.get("version"),
        "comparable": True,
        "unfamiliar_reason": None,
        "operating_point": op,
        "summary": summary,
    }


def _correlation_matrix(rows: Sequence[Dict[str, Optional[float]]], signals: Sequence[str], min_pairs: int = 6) -> Dict[str, Any]:
    """Pearson pairwise correlations across valid aligned observations; returns None where variance or samples are insufficient."""
    sigs = [s for s in signals if any(_fin(r.get(s)) for r in rows)]
    matrix: List[List[Optional[float]]] = []
    pair_counts: List[List[int]] = []
    notes: List[str] = []
    cols = [[r.get(s) for r in rows] for s in sigs]
    vals = np.array([[float(v) if _fin(v) else 0.0 for v in c] for c in cols], dtype=float)
    ok = np.array([[_fin(v) for v in c] for c in cols], dtype=bool)
    n_sig = len(sigs)
    matrix = [[None] * n_sig for _ in range(n_sig)]
    pair_counts = [[0] * n_sig for _ in range(n_sig)]
    for i in range(n_sig):
        valid_n = int(ok[i].sum())
        matrix[i][i] = 1.0 if valid_n >= 2 else None
        pair_counts[i][i] = valid_n
        for j in range(i + 1, n_sig):
            both = ok[i] & ok[j]
            n = int(both.sum())
            pair_counts[i][j] = pair_counts[j][i] = n
            if n < min_pairs:
                continue
            xs, ys = vals[i][both], vals[j][both]
            if float(np.std(xs)) <= 1e-9 or float(np.std(ys)) <= 1e-9:
                continue
            c = np.corrcoef(xs, ys)
            # c[1, 0] divides by the two deviations in the other order, exactly as computing the mirrored pair on its own would
            for a, b, r_val in ((i, j, float(c[0, 1])), (j, i, float(c[1, 0]))):
                matrix[a][b] = round(r_val, 3) if math.isfinite(r_val) else None
    if len(rows) < min_pairs:
        notes.append(f"Collecting aligned samples ({len(rows)}/{min_pairs} minimum) before correlation pairs stabilize.")
    return {
        "signals": [{"key": s, "label": (M.LABELS.get(s) or (s, ""))[0], "unit": (M.LABELS.get(s) or (s, ""))[1]} for s in sigs],
        "matrix": matrix,
        "counts": pair_counts,
        "window_samples": len(rows),
        "notes": notes,
    }


def _linear_slope(points: Sequence[Tuple[float, float]]) -> Optional[Dict[str, float]]:
    return M.linear_slope(points)


def operational_contributions(anom: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The contribution ranking as evidence for another engine: empty when its z-scores are supporting observations only (see operational_signals)."""
    return list((anom or {}).get("contributions") or []) if ((anom or {}).get("authority") or {}).get("signals_operational", True) else []


def operational_signals(anom: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The per-signal statistics another engine may treat as evidence of a deviation. In SIMULATION, when the active detector reports no anomaly (or cannot assess the run), a statistical
    deviation is a supporting observation only: the values stay readable, the deviation score is withheld so no engine builds a second, contradictory verdict from it. PHYSICAL is unchanged."""
    sigs = (anom or {}).get("signals") or {}
    if ((anom or {}).get("authority") or {}).get("signals_operational", True):
        return sigs
    return {k: ({**v, "robust_z": None} if isinstance(v, dict) else v) for k, v in sigs.items()}


@dataclass
class _ModeState:
    history: collections.deque = field(default_factory=lambda: collections.deque(maxlen=MAX_HISTORY_POINTS))
    cusum_pos: Dict[str, float] = field(default_factory=dict)
    cusum_neg: Dict[str, float] = field(default_factory=dict)
    ewma: Dict[str, float] = field(default_factory=dict)
    last_ts: Optional[float] = None
    last_session_id: Optional[str] = None
    last_duty: Optional[float] = None
    last_setpoint: Optional[float] = None
    cmd_changed_at: Optional[float] = None
    last_regime: Optional[str] = None
    last_steady_regime: Optional[str] = None
    # Per signature persistence & recurrence tracking
    sig_state: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    acknowledged: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    # Cache for identical telemetry ticks
    cache_key: Optional[Tuple[Any, ...]] = None
    cache_value: Optional[Frozen] = None


class AnomalyEngine:
    """Authoritative Page 2 Anomaly Detection Engine for both PHYSICAL and SIMULATION modes."""

    def __init__(self, diagnostics: Any, wall: Optional[Callable[[], float]] = None):
        self.diag = diagnostics
        self.wall = wall or getattr(diagnostics, "wall", time.time)
        self._mu = threading.RLock()
        self._modes: Dict[str, _ModeState] = {"PHYSICAL": _ModeState(), "SIMULATION": _ModeState()}

    def reset(self, mode: Optional[str] = None) -> None:
        with self._mu:
            targets = [mode.upper()] if mode else ["PHYSICAL", "SIMULATION"]
            for m in targets:
                if m in self._modes:
                    self._modes[m] = _ModeState()

    def acknowledge(self, mode: str, anomaly_id: str, user: str, note: str = "") -> Dict[str, Any]:
        mode = mode.upper()
        if mode not in ("PHYSICAL", "SIMULATION"):
            raise ValueError("mode must be PHYSICAL or SIMULATION")
        with self._mu:
            st = self._modes[mode]
            now = self.wall()
            # Resolve anomaly_id or signature
            rec = None
            target_sig = None
            for sig, info in st.sig_state.items():
                if info.get("id") == anomaly_id or sig == anomaly_id or info.get("incident_id") == anomaly_id:
                    target_sig = sig
                    break
            if target_sig is None:
                target_sig = anomaly_id
            ack = {"by": user, "at": now, "note": note[:500]}
            st.acknowledged[target_sig] = ack
            if target_sig in st.sig_state:
                st.sig_state[target_sig]["acknowledged"] = ack
                inc_id = st.sig_state[target_sig].get("incident_id")
                if inc_id and hasattr(self.diag, "registry"):
                    try:
                        self.diag.registry.add_note(
                            mode,
                            inc_id,
                            "operator_observation",
                            f"Anomaly {target_sig} acknowledged by {user}" + (f": {note[:240]}" if note else ""),
                            user,
                        )
                    except Exception:  # noqa: BLE001
                        pass
            st.cache_key = None
            rec = st.sig_state.get(target_sig, {"signature": target_sig})
            return {"ok": True, "anomaly_id": rec.get("id", anomaly_id), "signature": target_sig, "acknowledged": ack}

    def _p7_active(self, mode: str) -> Optional[Dict[str, Any]]:
        """The Page 7 ACTIVE validated reference model for this mode (None when absent). Candidates and shadow models are never visible here."""
        cont = getattr(self.diag, "continuous", None)
        if cont is None:
            return None
        try:
            return cont.active_reference(mode)
        except Exception:  # noqa: BLE001 - a registry problem must degrade to the supported fallback, never break detection
            return None

    def state(self, mode: str) -> Dict[str, Any]:
        return self.evaluate(mode, sync_incidents=False)

    def evaluate(self, mode: str, *, sync_incidents: bool = True) -> Dict[str, Any]:
        mode = (mode or "").upper()
        if mode not in ("PHYSICAL", "SIMULATION"):
            raise ValueError("mode must be PHYSICAL or SIMULATION")
        with self._mu:
            st = self._modes[mode]
            meas = self.diag.measurements(mode)
            ref_info = self.diag._references() if mode == "PHYSICAL" and hasattr(self.diag, "_references") else {}
            ref_ver = ((ref_info.get("active") or {}).get("version")) if mode == "PHYSICAL" else "sim-c1"
            ref_state = ((ref_info.get("readiness") or {}).get("state")) if mode == "PHYSICAL" else "ACTIVE"
            ack_epoch = len(st.acknowledged)

            if mode == "PHYSICAL":
                online = bool(meas.get("handshake") and meas.get("telemetry_fresh") and meas.get("values"))
                frame_stamp = meas.get("analysis_stamp", meas.get("last_rx_unix"))
            else:
                online = bool(meas.get("running") and meas.get("sim_t") is not None)
                frame_stamp = meas.get("sim_t")

            p7_ref = self._p7_active(mode)
            pwm_sat_key = bool((meas.get("command_status") or {}).get("pwm_saturated") or ((meas.get("values") or {}).get("duty") or {}).get("pwm_saturated"))
            cache_key = (mode, online, frame_stamp, ref_ver, ref_state, ack_epoch, meas.get("stop_reason"), pwm_sat_key, (p7_ref or {}).get("id"), (p7_ref or {}).get("digest"),
                         self._sim_domain()[0] if mode == "SIMULATION" else None)
            if not sync_incidents and st.cache_key == cache_key and st.cache_value is not None:
                return st.cache_value.thaw()

            result = self._evaluate_uncached(mode, st, meas, ref_info, online, frame_stamp, sync_incidents=sync_incidents)
            st.cache_key = cache_key
            st.cache_value = Frozen(result)
            return result

    def _evaluate_uncached(
        self,
        mode: str,
        st: _ModeState,
        meas: Dict[str, Any],
        ref_info: Dict[str, Any],
        online: bool,
        frame_stamp: Any,
        *,
        sync_incidents: bool,
    ) -> Dict[str, Any]:
        now = self.wall()
        vals = meas.get("values") or {}
        tracked_keys = PHYS_TRACKED if mode == "PHYSICAL" else SIM_TRACKED
        corr_keys = CORR_SIGNALS_PHYS if mode == "PHYSICAL" else CORR_SIGNALS_SIM
        sess_now = self._session_id(mode)

        # Reset rolling statistical/cusum/trend state when a new simulation run or backward clock jump starts
        if (sess_now and st.last_session_id and sess_now != st.last_session_id) or (
            mode == "SIMULATION" and _fin(frame_stamp) and st.last_ts is not None and float(frame_stamp) < st.last_ts - 1.0
        ):
            st.history.clear()
            st.cusum_pos.clear()
            st.cusum_neg.clear()
            st.ewma.clear()
            st.sig_state.clear()
            st.last_ts = None
            st.cmd_changed_at = None
            st.last_regime = None
            st.last_steady_regime = None
        st.last_session_id = sess_now

        # Hydrate history from DiagnosticsService raw history on cold start when physical history already exists
        if mode == "PHYSICAL" and not st.history and online and hasattr(self.diag, "_history"):
            self._hydrate_physical_history(st)
        elif mode == "SIMULATION" and online:
            self._sync_simulation_history(st)

        # Command transition tracking for startup transient grace
        duty_val = (vals.get("duty") or {}).get("value")
        sp_val = (vals.get("setpoint") or {}).get("value")
        ts_point = float(frame_stamp) if _fin(frame_stamp) else now
        if st.last_duty is None or (_fin(duty_val) and abs(float(duty_val) - st.last_duty) >= 10.0) or (
            _fin(sp_val) and st.last_setpoint is not None and abs(float(sp_val) - st.last_setpoint) >= 150.0
        ):
            if _fin(duty_val) and duty_val > 0:
                st.cmd_changed_at = now
        if _fin(duty_val):
            st.last_duty = float(duty_val)
        if _fin(sp_val):
            st.last_setpoint = float(sp_val)

        cmd_age = None if st.cmd_changed_at is None else max(0.0, now - st.cmd_changed_at)
        rpm_val = (vals.get("rpm") or {}).get("value") if (vals.get("rpm") or {}).get("source") in (M.MEASURED, M.SIMULATED) else None
        regime = _classify_regime(rpm_val, duty_val, cmd_age, online)

        # Append point if live & new timestamp
        is_new_tick = online and (st.last_ts is None or abs(ts_point - st.last_ts) > 1e-6)
        if is_new_tick:
            row: Dict[str, Any] = {
                "t": ts_point,
                "wall": now,
                "regime": regime["regime_key"],
                "operating_state": regime["operating_state"],
                "operating_zone": regime.get("operating_zone"),
                "sp": float(sp_val) if _fin(sp_val) else None,
            }
            for k in tracked_keys:
                m = vals.get(k) or {}
                src = m.get("source")
                # Respect honest provenance: never treat UNAVAILABLE or STALE as a valid sample
                if src in (M.MEASURED, M.DERIVED, M.SIMULATED, M.COMMANDED) and _fin(m.get("value")):
                    row[k] = float(m["value"])
                else:
                    row[k] = None
            row["sim_score"] = None
            row["sim_threshold"] = None
            if mode == "SIMULATION":
                c1 = self._latest_sim_c1()
                if c1 is not None:
                    row["sim_score"] = c1.get("score")
                    row["sim_threshold"] = c1.get("threshold")
                    for fkey in ("vib_rms", "v1x", "v2x", "v3x", "vhf"):
                        if fkey in c1.get("raw", {}):
                            row[fkey] = c1["raw"][fkey]
            st.last_ts = ts_point
        else:
            row = None

        # Reference comparability & fallback assessment
        ref_status = _reference_readiness_info(mode, ref_info, regime, vals)
        ref_status["page7_model"] = self._p7_model_info(mode, meas, vals)
        sensor_quality = self._sensor_quality(mode, vals, online, meas=meas)

        if not online:
            # Handle telemetry dropout transition for any currently active signals
            for sig, info in st.sig_state.items():
                if info.get("active"):
                    info["lifecycle"] = "monitoring_interrupted"
            return self._offline_payload(mode, now, st, meas, ref_status, sensor_quality, regime, corr_keys)

        # Compute Layer A, B, C, D findings on current frame + history
        limits = _safe_limits()
        raw_findings: List[Dict[str, Any]] = []

        # Layer A — Engineering & measurement rules
        raw_findings.extend(self._layer_a_rules(mode, st, meas, vals, regime, limits, now))

        # Layer B — Statistical signal analysis (using history BEFORE or INCLUDING current row consistently)
        hist_list = list(st.history)
        stat_signals, b_findings = self._layer_b_stats(mode, st, vals, hist_list, regime, ref_status, is_new_tick, ts_point)
        raw_findings.extend(b_findings)

        # Layer C — Multisensor & multivariate detection
        multivariate, contributions, c_findings = self._layer_c_multisensor(
            mode, vals, stat_signals, ref_status, regime, limits, ts_point
        )
        raw_findings.extend(c_findings)

        # Layer D — Gradual abnormality / drift detection
        d_findings = self._layer_d_gradual(mode, hist_list, stat_signals, regime, ref_status, ts_point)
        raw_findings.extend(d_findings)

        # A stopped / coasting drive has no driven behaviour to compare: statistical, multisensor and drift detectors abstain.
        # Only hard evidence (Layer A rules: sensors, over-temperature, supply, idle current) may be reported.
        if regime.get("operating_state") in ("IDLE_STOPPED", "COASTING_DOWN"):
            raw_findings = [f for f in raw_findings if not str(f.get("layer", "")).startswith(("Layer B", "Layer C", "Layer D"))]
            multivariate = {**multivariate, "anomalous": False}

        # SIMULATION has one operational detector: the simulation detector that also drives the incident pipeline. Engineering rules (Layer A) stay operational; every other
        # statistical, multisensor or drift finding is kept as a supporting observation that raises no verdict and no incident. PHYSICAL is not touched: these layers are its detector.
        supporting: List[Dict[str, Any]] = []
        insufficient: Optional[str] = None
        if mode == "SIMULATION":
            raw_findings, supporting, multivariate, insufficient = self._sim_operational(raw_findings, multivariate)

        # Persist current point into rolling history (with computed composite/multivariate score!)
        if row is not None:
            row["score"] = multivariate.get("score")
            row["threshold"] = multivariate.get("threshold")
            row["max_z"] = multivariate.get("max_abs_z")
            row["active_count"] = len(raw_findings)
            row["contributions"] = {c["signal"]: c["z_score"] for c in contributions[:6]}
            st.history.append(row)
            hist_list = list(st.history)

        # Persistence, lifecycle, recurrence & incident registry sync
        anomalies = self._update_lifecycle(
            mode, st, raw_findings, now, meas,
            operating_state=regime.get("operating_state", "DRIVEN_STEADY"),
            sync_incidents=sync_incidents,
            assessable=insufficient is None,
        )

        # Pairwise correlation matrix over rolling window
        correlation = _correlation_matrix(hist_list[-120:], corr_keys)

        # Build signal deviation profiles & heatmap rows (latest N windows for heatmap visual)
        deviation_heatmap = self._deviation_heatmap(mode, hist_list, stat_signals, ref_status)
        ref_comparison = self._reference_comparison(mode, vals, stat_signals, ref_status)

        # Determine overall anomaly status cleanly without lying or conflating score with probability
        cmd_st = meas.get("command_status") or {}
        sp_entry = vals.get("setpoint") or {}
        v_entry = vals.get("voltage") or {}
        i_entry = vals.get("current") or {}
        t_entry = vals.get("housing") or {}
        vib_entry = vals.get("vib_rms") or vals.get("vibration") or {}
        fw_entry = meas.get("firmware") or {}
        v_min_cls, v_max_cls, _ = M.resolve_voltage_bounds(limits=limits, meas=meas, history=hist_list)
        op_class = classify_operating_severity(
            rpm=rpm_val,
            requested_rpm=cmd_st.get("requested_rpm") if _fin(cmd_st.get("requested_rpm")) else (sp_entry.get("value") if _fin(sp_entry.get("value")) else None),
            drive_on=bool(_fin(duty_val) and float(duty_val) > 0.0),
            duty_pct=float(duty_val) if _fin(duty_val) else None,
            pwm_saturated=bool(cmd_st.get("pwm_saturated") or (vals.get("duty") or {}).get("pwm_saturated")),
            voltage_v=v_entry.get("value") if v_entry.get("source") in (M.MEASURED, M.SIMULATED) and _fin(v_entry.get("value")) else None,
            voltage_bounds=(v_min_cls, v_max_cls),
            current_a=i_entry.get("value") if i_entry.get("source") in (M.MEASURED, M.SIMULATED) and _fin(i_entry.get("value")) else None,
            temp_c=t_entry.get("value") if t_entry.get("source") in (M.MEASURED, M.SIMULATED) and _fin(t_entry.get("value")) else None,
            vib_rms_g=vib_entry.get("value") if vib_entry.get("source") in (M.MEASURED, M.SIMULATED) and _fin(vib_entry.get("value")) else None,
            safety_state=fw_entry.get("state") if fw_entry.get("state") in ("EMERGENCY_STOP", "WARNING_LIMIT", "NORMAL") else None,
            stop_reason=meas.get("stop_reason"),
            limits=limits,
            qualified=(False if ref_status.get("state") == "UNFAMILIAR_OPERATING_CONDITION" else None),
            online=True,
            rpm_valid=(rpm_val is not None or (vals.get("rpm") or {}).get("source") not in (M.UNAVAILABLE, M.STALE)),
        )
        overall = self._overall_status(mode, anomalies, multivariate, ref_status, sensor_quality, regime, op_class, insufficient)
        summary = self._build_summary(mode, overall, anomalies, multivariate, contributions, ref_status, sensor_quality, regime, supporting, insufficient)

        sh = (meas.get("sensor_health") or {}) if mode == "PHYSICAL" else {}
        essential_ok = sh.get("essential_ok", True) is not False
        essential_complete = all(k in sensor_quality["available"] for k in ("rpm", "current", "voltage", "housing"))
        healthy_learning_ok = bool(
            online
            and len(anomalies) == 0
            and not supporting                                   # a demoted statistical deviation still disqualifies the window as healthy
            and insufficient is None
            and sensor_quality["critical_missing_count"] == 0
            and essential_complete
            and not sensor_quality["stale"]
            and essential_ok
        )
        return {
            "mode": mode,
            "generated_at": now,
            "online": True,
            "device_id": meas.get("device_id") if mode == "PHYSICAL" else "SIMULATOR",
            "session_id": self._session_id(mode),
            "operating_context": regime,
            "operating_envelope": operating_envelope_dict(),
            "operating_classification": op_class,
            "overall": overall,
            "summary": summary,
            "multivariate": multivariate,
            "authority": self._authority(mode, stat_signals, multivariate, online=True, insufficient=insufficient),
            "reference": {k: v for k, v in ref_status.items() if k not in ("summary", "page7_model")},
            "reference_model": {k: v for k, v in (ref_status.get("page7_model") or {}).items() if not k.startswith("_")},
            "healthy_reference_gate": {
                "eligible_for_healthy_learning": healthy_learning_ok,
                "reason": (
                    "No active anomalies or degraded essential sensors"
                    if healthy_learning_ok
                    else "Active anomaly, stale reading, or incomplete essential telemetry blocks learning ingestion"
                ),
            },
            "sensor_quality": sensor_quality,
            "edge_digest": self._edge_digest(mode),
            "signals": stat_signals,
            "contributions": contributions,
            "anomalies": anomalies,
            "supporting_observations": supporting,
            "recurrence": self._recurrence_summary(st),
            "deviation_heatmap": deviation_heatmap,
            "correlation": correlation,
            "reference_comparison": ref_comparison,
            "series": self._series_payload(hist_list[-180:], mode),
            "detector_meta": {
                "architecture": "4-layer hybrid adaptive (Engineering Rules + Robust Stats/EWMA/CUSUM + Multisensor/Mahalanobis + Gradual Drift)",
                "model_version": "torqva-anomaly-v2.0" + (f"+ref-v{ref_status['active_version']}" if ref_status.get("active_version") else "") + (f"+p7-{ref_status['page7_model']['id']}" if (ref_status.get("page7_model") or {}).get("applicable") else ""),
                "score_definition": (
                    "Regularized Mahalanobis distance across simulated vibration & electro-thermal features (threshold from healthy training percentile)"
                    if mode == "SIMULATION"
                    else (
                        "Subspace Mahalanobis squared deviation from active healthy motor reference across currently measured signals"
                        if multivariate.get("available")
                        else "Multivariate score unavailable until an active motor-specific healthy reference is validated for this operating condition"
                    )
                ),
            },
        }

    # ------------------------------------------------------------------ hydration & simulation helpers
    def _hydrate_physical_history(self, st: _ModeState) -> None:
        try:
            hist, _ = self.diag._history()
        except Exception:  # noqa: BLE001
            hist = []
        # Hydrate optional INMP441 acoustic history by nearest second when DeviceModel keeps audio_history separately
        aud_by_sec: Dict[int, Dict[str, Any]] = {}
        try:
            model = getattr(self.diag._bridge(), "model", None) if hasattr(self.diag, "_bridge") else None
            for ah in (getattr(model, "audio_history", None) or ()):
                at = ah.get("t")
                if _fin(at):
                    aud_by_sec[int(at)] = ah
        except Exception:  # noqa: BLE001
            aud_by_sec = {}
        # Take roughly 1-second downsampled slice of recent device history (up to 180s)
        by_sec: Dict[int, Dict[str, Any]] = {}
        for row in hist:
            t = row.get("t")
            if _fin(t):
                by_sec[int(t)] = row
        for sec in sorted(by_sec)[-180:]:
            r = by_sec[sec]
            ah = aud_by_sec.get(sec) or {}
            sd = r.get("sound_dbfs") if _fin(r.get("sound_dbfs")) else ah.get("sound_dbfs")
            sf = r.get("sound_dom_freq") if _fin(r.get("sound_dom_freq")) else ah.get("sound_dom_freq")
            item = {
                "t": float(r["t"]),
                "wall": float(r["t"]),
                "regime": "hydrated",
                "operating_state": "HYDRATED",
                "rpm": float(r["rpm"]) if _fin(r.get("rpm")) else None,
                "current": float(r["current"]) if _fin(r.get("current")) else None,
                "voltage": float(r["voltage"]) if _fin(r.get("voltage")) else None,
                "housing": float(r["housing"]) if _fin(r.get("housing")) else None,
                "power": float(r["power"]) if _fin(r.get("power")) else (float(r["voltage"]) * float(r["current"]) if _fin(r.get("voltage")) and _fin(r.get("current")) else None),
                "duty": float(r["duty"]) if _fin(r.get("duty")) else None,
                "vib_rms": float(r["vib_rms"]) if _fin(r.get("vib_rms")) else None,
                "sound_dbfs": float(sd) if _fin(sd) else None,
                "sound_dom_freq": float(sf) if _fin(sf) else None,
                "accel_variability": None,
                "heating_rate": None,
                "score": None,
                "threshold": None,
                "max_z": None,
                "active_count": 0,
                "contributions": {},
            }
            st.history.append(item)
            st.last_ts = float(r["t"])

    def _sync_simulation_history(self, st: _ModeState) -> None:
        o = getattr(self.diag.service, "orch", None)
        if o is None:
            return
        buf = getattr(o, "buf", None) or []
        scores = getattr(o, "scores", None) or []
        if not buf:
            return
        seen_ts = st.last_ts
        for idx, w in enumerate(buf[-180:]):
            t_w = getattr(w, "t", None)
            if not _fin(t_w) or (seen_ts is not None and t_w <= seen_ts):
                continue
            sc = scores[len(buf) - len(buf[-180:]) + idx] if len(scores) >= len(buf) else (scores[idx] if idx < len(scores) else None)
            sc_val = getattr(sc, "value", None) if sc is not None else None
            sc_thr = getattr(sc, "threshold", None) if sc is not None else None
            regime = _classify_regime(w.rpm, w.duty, None, True)
            st.history.append({
                "t": float(w.t),
                "wall": float(w.t),
                "regime": regime["regime_key"],
                "operating_state": regime["operating_state"],
                "operating_zone": regime.get("operating_zone"),
                "rpm": float(w.rpm),
                "current": float(w.current),
                "voltage": float(w.voltage),
                "housing": float(w.housing),
                "power": float(w.power),
                "duty": float(w.duty),
                "vib_rms": float(w.vib_rms),
                "v1x": float(w.v1x),
                "v2x": float(w.v2x),
                "v3x": float(w.v3x),
                "vhf": float(w.vhf),
                "score": float(sc_val) if _fin(sc_val) else None,
                "threshold": float(sc_thr) if _fin(sc_thr) else None,
                "max_z": None,
                "active_count": 0,
                "contributions": dict(getattr(sc, "contributions", {}) or {}) if sc is not None else {},
            })
            st.last_ts = float(w.t)

    def _sim_domain(self) -> Tuple[bool, List[str]]:
        """(validated, reasons) of the current simulation run: the same flag the incident gate and the supervisor use (incident_pipeline/domain.py)."""
        lim = getattr(getattr(getattr(self.diag.service, "orch", None), "sup", None), "limits", None)
        dom = getattr(self.diag.service, "_domain", None) or {}
        return getattr(lim, "domain_validated", True) is not False, list(dom.get("reasons") or [])

    def _sim_operational(self, findings: List[Dict[str, Any]], multivariate: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, Any], Optional[str]]:
        """(operational findings, supporting observations, multivariate, why the active detector cannot assess this window or None)."""
        validated, reasons = self._sim_domain()
        insufficient = None
        if not validated:
            insufficient = "This run is outside the conditions the active simulation detector was fitted on" + (f" ({'; '.join(r.replace('_', ' ') for r in reasons)})" if reasons else "") + "."
            if multivariate.get("anomalous"):
                multivariate = {**multivariate, "anomalous": None, "status": "OUTSIDE_VALIDATED_DOMAIN"}       # the score stays visible; it is not a verdict here
        elif not multivariate.get("available"):
            insufficient = "The active simulation detector has no score for this window (starting up, changing speed, or a speed range it has not learned)."
        operational, supporting = [], []
        for f in findings:
            own = f.get("signature") == "ANOMALY_MULTIVARIATE_SHIFT" and insufficient is None
            if own or str(f.get("layer", "")).startswith("Layer A"):
                operational.append(f)
            else:
                supporting.append({k: f.get(k) for k in ("signature", "layer", "method", "title", "severity", "affected_signals", "deviation", "summary", "evidence")} | {"operational": False})
        return operational, supporting, multivariate, insufficient

    def _latest_sim_c1(self) -> Optional[Dict[str, Any]]:
        o = getattr(self.diag.service, "orch", None)
        if o is None:
            return None
        scores = getattr(o, "scores", None) or []
        buf = getattr(o, "buf", None) or []
        if not scores or not buf:
            return None
        sc = scores[-1]
        w = buf[-1]
        from torqva.simulation.sim import FEATURES
        z_map: Dict[str, float] = {}
        maha_contrib: Dict[str, float] = {}
        z_arr = getattr(sc, "z", None)
        if z_arr is not None:
            try:
                for name, zv in zip(FEATURES, z_arr):
                    if _fin(float(zv)):
                        z_map[name] = float(zv)
                det = getattr(o, "det", None)
                bin_id = getattr(sc, "bin", None)
                bins = getattr(det, "bins", None) or {}
                m_bin = bins.get(bin_id)
                if m_bin is None and bins:
                    sp = float(getattr(w, "setpoint", 0.0) or 0.0)
                    near = [bm for bb, bm in bins.items() if bin_id is not None and abs(bb - bin_id) <= 1]
                    if near:
                        m_bin = min(near, key=lambda bm: abs(getattr(bm, "anchor_rpm", 0.0) - sp))
                prec = getattr(m_bin, "prec", None) if m_bin is not None else None
                if prec is not None and len(z_arr) == prec.shape[0]:
                    pz = prec @ np.asarray(z_arr, dtype=float)
                    for name, zv, pzv in zip(FEATURES, z_arr, pz):
                        val_c = float(zv) * float(pzv)
                        if math.isfinite(val_c):
                            maha_contrib[name] = val_c
            except Exception:  # noqa: BLE001
                pass
        return {
            "score": float(sc.value) if _fin(getattr(sc, "value", None)) else None,
            "threshold": float(sc.threshold) if _fin(getattr(sc, "threshold", None)) else None,
            "anomalous": bool(getattr(sc, "anomalous", False)),
            "status": getattr(sc, "status", "UNKNOWN"),
            "bin": getattr(sc, "bin", None),
            "contributions": dict(getattr(sc, "contributions", {}) or {}),
            "z": z_map,
            "maha_contrib": maha_contrib,
            "raw": {"vib_rms": w.vib_rms, "v1x": w.v1x, "v2x": w.v2x, "v3x": w.v3x, "vhf": w.vhf},
        }

    def _session_id(self, mode: str) -> Optional[str]:
        if mode == "PHYSICAL" and hasattr(self.diag, "_recording_session"):
            return self.diag._recording_session()
        o = getattr(self.diag.service, "orch", None)
        return getattr(o, "session", None) if o is not None else None

    def _edge_digest(self, mode: str) -> Optional[Dict[str, Any]]:
        """Fail-soft Edge Neural AI + L1-L5 acoustic digest; strictly advisory and never merged into Mahalanobis scoring."""
        edge = getattr(getattr(self, "diag", None), "service", None)
        edge_ai = getattr(edge, "edge_ai", None) if edge is not None else None
        if edge_ai is None:
            return None
        try:
            from torqva.edge_ai import evidence as edge_ev

            ev = edge_ev.summary(edge_ai, mode)
            ac = edge_ai.acoustic_summary(mode) if hasattr(edge_ai, "acoustic_summary") else None
            return {"evidence": ev, "acoustic": ac}
        except Exception:                                      # noqa: BLE001
            return None

    # ------------------------------------------------------------------ sensor quality & fallback
    def _sensor_quality(
        self,
        mode: str,
        vals: Dict[str, Dict[str, Any]],
        online: bool,
        meas: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        primary = ("rpm", "current", "voltage", "housing", "acceleration") if mode == "PHYSICAL" else ("rpm", "current", "voltage", "housing", "vib_rms")
        available, stale, unavailable, degraded = [], [], [], []
        for k in primary:
            m = vals.get(k) or {"key": k, "label": (M.LABELS.get(k) or (k, ""))[0], "source": M.UNAVAILABLE, "reason": "not reported"}
            src = m.get("source")
            if src in (M.MEASURED, M.SIMULATED):
                available.append(k)
            elif src == M.STALE:
                item = {"signal": k, "label": m.get("label", k), "age_s": m.get("age_s"), "reason": m.get("reason") or "telemetry stale"}
                stale.append(item)
                degraded.append({**item, "kind": "stale"})
            else:
                unavailable.append({"signal": k, "label": m.get("label", k), "reason": m.get("reason") or M.NO_FALLBACK.get(k, "unavailable")})
        crit_missing = sum(1 for k in ("rpm", "current") if k not in available)
        notes = []
        audio_clip = bool(((meas or {}).get("audio") or {}).get("clipping") or (vals.get("sound_dbfs") or {}).get("clipping"))
        vib_overruns = int(((meas or {}).get("vib") or {}).get("overruns") or (vals.get("vib_rms") or {}).get("overruns") or 0)
        sh = ((meas or {}).get("sensor_health") or {}) if mode == "PHYSICAL" else {}
        if mode == "PHYSICAL":
            if M.motion_key(mode, vals) == "vib_rms":
                notes.append("400 Hz ADXL345 FIFO vibration features (vib_rms, vib_dom_freq, vib_o1) are active.")
            else:
                notes.append("Physical hardware reports acceleration magnitude variability (std-dev of total acceleration), not vibration RMS or shaft-order harmonics.")
            if (vals.get("sound_dbfs") or {}).get("source") == M.MEASURED:
                notes.append("INMP441 acoustic channels report uncalibrated relative dBFS; uncorroborated ambient sound changes are informational only.")
            for opt_k in ("vib_rms", "sound_dbfs"):
                om = vals.get(opt_k) or {}
                if om.get("source") == M.STALE:
                    degraded.append({"signal": opt_k, "label": om.get("label", opt_k), "kind": "stale", "age_s": om.get("age_s"), "reason": om.get("reason") or "optional channel stale"})
            if audio_clip:
                degraded.append({"signal": "sound_dbfs", "label": "Acoustic level", "kind": "clipping", "reason": "INMP441 acoustic signal clipped (saturation)"})
                notes.append("INMP441 acoustic clipping detected; peak amplitude is saturated.")
            if vib_overruns > 0:
                degraded.append({"signal": "vib_rms", "label": "Vibration RMS (400 Hz)", "kind": "fifo_overrun", "overruns": vib_overruns, "reason": f"{vib_overruns} ADXL345 FIFO overrun(s)"})
                notes.append(f"ADXL345 FIFO reported {vib_overruns} sample overrun(s); vibration spectral fidelity may be reduced.")
            for w in (sh.get("warnings") or []):
                degraded.append({
                    "signal": w.get("sensor") or "sensor",
                    "label": w.get("label") or w.get("sensor") or "Sensor",
                    "kind": w.get("severity") or "warning",
                    "reason": w.get("message") or "sensor health degraded",
                })
                if w.get("message"):
                    notes.append(w["message"])
        if stale:
            notes.append("Stale readings are withheld from baseline scoring rather than forward-filled: " + ", ".join(s["label"] for s in stale))
        if unavailable and online:
            notes.append("Unavailable sensors reduce multivariate coverage dynamically: " + ", ".join(u["label"] for u in unavailable))
        return {
            "available": available,
            "stale": stale,
            "unavailable": unavailable,
            "degraded": degraded,
            "audio_clipping": audio_clip,
            "vib_overruns": vib_overruns,
            "essential_ok": sh.get("essential_ok", True) if mode == "PHYSICAL" else True,
            "critical_missing_count": crit_missing,
            "coverage_pct": round(100.0 * len(available) / max(1, len(primary)), 1),
            "limitations": list(dict.fromkeys(notes)),
        }

    # ------------------------------------------------------------------ Layer A: Engineering & measurement rules
    def _layer_a_rules(
        self,
        mode: str,
        st: _ModeState,
        meas: Dict[str, Any],
        vals: Dict[str, Dict[str, Any]],
        regime: Dict[str, Any],
        limits: Dict[str, Any],
        now: float,
    ) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        duty = vals.get("duty") or {}
        duty_v = float(duty["value"]) if _fin(duty.get("value")) else 0.0
        driving = duty.get("source") in (M.COMMANDED, M.SIMULATED) and duty_v > 0.0
        grace = regime.get("in_startup_grace", False)

        # 1. Firmware / stop-reason events (PHYSICAL)
        if mode == "PHYSICAL":
            fw = meas.get("firmware") or {}
            if fw.get("available") and fw.get("state") in ("WARN", "EMERGENCY_STOP"):
                out.append({
                    "signature": f"FIRMWARE_{fw['state']}",
                    "layer": "Layer A (Engineering)",
                    "method": "Device status rule (R1)",
                    "title": "Firmware reports " + ("a protective fault" if fw["state"] == "EMERGENCY_STOP" else "a warning"),
                    "severity": "crit" if fw["state"] == "EMERGENCY_STOP" else "warn",
                    "affected_signals": ["firmware"],
                    "measured": {"state": fw["state"], "reason": fw.get("reason")},
                    "reference_val": {"state": "OK"},
                    "deviation": fw.get("reason") or fw["state"],
                    "summary": f"Device status reports {fw['state']}" + (f" ({fw['reason']})" if fw.get("reason") else ""),
                    "evidence": [f"status.state = {fw['state']}", f"reason = {fw.get('reason') or 'none'}"],
                })
            sr = (meas.get("stop_reason") or "").strip()
            if sr and sr not in ("NONE", "OK", "OPERATOR_STOP", "USER_STOP", "NORMAL_STOP", "IDLE", ""):
                out.append({
                    "signature": f"STOP_{sr}",
                    "layer": "Layer A (Engineering)",
                    "method": "Device stop-reason check (R2)",
                    "title": f"Drive stopped by device ({sr})",
                    "severity": "warn",
                    "affected_signals": ["duty"],
                    "measured": {"stop_reason": sr},
                    "reference_val": None,
                    "deviation": sr,
                    "summary": f"Device reported non-normal stop reason {sr}.",
                    "evidence": [f"stop_reason = {sr}"],
                })

        # 2. Sensor dropout & plausibility
        primary = ("rpm", "current", "voltage", "housing", "acceleration") if mode == "PHYSICAL" else ("rpm", "current", "voltage", "housing", "vib_rms")
        ranges = {"rpm": (0.0, EXTENDED_MEASUREMENT_MAX_RPM), "current": (-1.0, 50.0), "voltage": (-0.5, 60.0), "housing": (-40.0, 150.0), "acceleration": (0.0, 32.0), "vib_rms": (0.0, 25.0)}
        for k in primary:
            m = vals.get(k) or {}
            src = m.get("source")
            if driving and src in (M.UNAVAILABLE, M.STALE):
                out.append({
                    "signature": f"SENSOR_{k.upper()}",
                    "layer": "Layer A (Engineering)",
                    "method": "Telemetry freshness & dropout rule (R3)",
                    "title": f"{m.get('label', k)} unavailable while motor commanded",
                    "severity": "crit" if k == "rpm" else "warn",
                    "affected_signals": [k],
                    "measured": {k: None if src == M.UNAVAILABLE else m.get("value")},
                    "reference_val": None,
                    "deviation": src,
                    "summary": f"{m.get('label', k)} is {src.lower()} while {duty_v:.0f}% duty is commanded.",
                    "evidence": [f"{k}.source = {src}", m.get("reason") or "no fresh samples"],
                })
            elif src in (M.MEASURED, M.SIMULATED) and _fin(m.get("value")):
                lo, hi = ranges.get(k, (-1e9, 1e9))
                val = float(m["value"])
                if val < lo or val > hi:
                    out.append({
                        "signature": f"ANOMALY_IMPLAUSIBLE_{k.upper()}",
                        "layer": "Layer A (Engineering)",
                        "method": "Physical plausibility bounds",
                        "title": f"Implausible {m.get('label', k)} reading",
                        "severity": "crit",
                        "affected_signals": [k],
                        "measured": {k: _r(val)},
                        "reference_val": {"range": [lo, hi]},
                        "deviation": f"{val:.3g} outside [{lo}, {hi}]",
                        "summary": f"Measured {k} ({val:.3g} {m.get('unit', '')}) falls outside physically plausible range [{lo}, {hi}].",
                        "evidence": [f"{k} = {val:.3g} {m.get('unit', '')}"],
                    })

        # 3. Commanded without shaft response
        rpm_m = vals.get("rpm") or {}
        if duty_v >= 15.0 and rpm_m.get("source") in (M.MEASURED, M.SIMULATED) and (rpm_m.get("value") or 0.0) <= 0.5:
            # Check persistence >= 3.0s in recent history
            held_s = self._duration_matching(st.history, lambda r: _fin(r.get("duty")) and r["duty"] >= 15.0 and _fin(r.get("rpm")) and r["rpm"] <= 0.5, now)
            if held_s >= 3.0:
                v_m = vals.get("voltage") or {}
                v_note = f" (bus voltage {v_m['value']:.2f} V)" if _fin(v_m.get("value")) else ""
                out.append({
                    "signature": "NO_SHAFT_RESPONSE",
                    "layer": "Layer A (Engineering)",
                    "method": "Command vs shaft response check (R4)",
                    "title": "Drive commanded but the shaft is not turning",
                    "severity": "warn",
                    "affected_signals": ["rpm", "duty", "voltage"],
                    "measured": {"rpm": 0.0, "duty": _r(duty_v, 1), "voltage": _r(v_m.get("value"), 2)},
                    "reference_val": {"expected": "rpm > 0 when duty >= 15%"},
                    "deviation": f"0 rpm for {held_s:.0f}s",
                    "summary": f"Duty >= 15% commanded for {held_s:.0f} s with 0 rpm measured{v_note}.",
                    "evidence": [f"duty = {duty_v:.0f}%", "rpm = 0 rpm", f"hold = {held_s:.1f} s"],
                })
        elif duty_v >= 15.0 and not grace and rpm_m.get("source") in (M.MEASURED, M.SIMULATED) and _fin(rpm_m.get("value")) and float(rpm_m["value"]) < 150.0:
            held_s = self._duration_matching(st.history, lambda r: _fin(r.get("duty")) and r["duty"] >= 15.0 and _fin(r.get("rpm")) and r["rpm"] < 150.0, now)
            if held_s >= 3.0:
                rv = float(rpm_m["value"])
                out.append({
                    "signature": "ANOMALY_STALL",
                    "layer": "Layer A (Engineering)",
                    "method": "Command vs shaft response stall check",
                    "title": "Severely depressed shaft speed while drive is commanded",
                    "severity": "warn",
                    "affected_signals": ["rpm", "duty", "current"],
                    "measured": {"rpm": _r(rv, 1), "duty": _r(duty_v, 1)},
                    "reference_val": {"min_expected_rpm": 150.0},
                    "deviation": f"{rv:.0f} rpm at {duty_v:.0f}% duty for {held_s:.0f}s",
                    "summary": f"Duty {duty_v:.0f}% commanded for {held_s:.0f} s while shaft speed remained near stall ({rv:.0f} rpm).",
                    "evidence": [f"duty = {duty_v:.0f}%", f"rpm = {rv:.1f} rpm", f"hold = {held_s:.1f} s"],
                })

        # 4. Electrical demand anomaly
        cur_m = vals.get("current") or {}
        if cur_m.get("source") in (M.MEASURED, M.SIMULATED) and _fin(cur_m.get("value")):
            cur_v = float(cur_m["value"])
            i_warn = _limit_val(limits, "current_warn_a", DEFAULT_CURRENT_WARN_A)
            i_trip = _limit_val(limits, "current_trip_a", DEFAULT_CURRENT_TRIP_A)
            if cur_v >= i_warn:
                out.append({
                    "signature": "ANOMALY_OVERCURRENT",
                    "layer": "Layer A (Engineering)",
                    "method": "Electrical demand limit",
                    "title": "Abnormal electrical current draw",
                    "severity": "crit" if cur_v >= i_trip else "warn",
                    "affected_signals": ["current", "power"],
                    "measured": {"current": _r(cur_v, 3)},
                    "reference_val": {"warn_a": i_warn, "trip_a": i_trip},
                    "deviation": f"+{cur_v - i_warn:.2f} A above {i_warn:.1f} A threshold",
                    "summary": f"Motor current {cur_v:.2f} A exceeds threshold ({i_warn:.1f} A warn / {i_trip:.1f} A high).",
                    "evidence": [f"current = {cur_v:.3f} A", f"duty = {duty_v:.0f}%"],
                })
            elif regime.get("operating_state") == "IDLE_STOPPED" and not grace and cur_v > 0.8:
                out.append({
                    "signature": "ANOMALY_IDLE_CURRENT",
                    "layer": "Layer A (Engineering)",
                    "method": "Zero-command current residual check",
                    "title": "Unexpected current while drive is idle",
                    "severity": "warn",
                    "affected_signals": ["current", "duty"],
                    "measured": {"current": _r(cur_v, 3), "duty": _r(duty_v, 1)},
                    "reference_val": {"idle_expected_max_a": 0.5},
                    "deviation": f"{cur_v:.2f} A at 0% duty",
                    "summary": f"Motor draws {cur_v:.2f} A while idle/uncommanded after transient decay.",
                    "evidence": [f"current = {cur_v:.3f} A", "duty = 0%"],
                })

        # 5. Supply voltage deviation (flag low voltage when driven or brownout; if PSU < 2V while stalled, NO_SHAFT_RESPONSE covers it)
        v_m = vals.get("voltage") or {}
        if v_m.get("source") in (M.MEASURED, M.SIMULATED) and _fin(v_m.get("value")):
            vv = float(v_m["value"])
            v_min, v_max, _ = M.resolve_voltage_bounds(limits=limits, meas=meas, history=st.history)
            if vv > v_max or (driving and vv < v_min):
                stalled_psu_off = bool(vv < 2.0 and ((rpm_m.get("value") or 0.0) <= 0.5) and any(a["signature"] == "NO_SHAFT_RESPONSE" for a in out))
                out.append({
                    "signature": "ANOMALY_SUPPLY_VOLTAGE",
                    "layer": "Layer A (Engineering)",
                    "method": "Supply voltage operating band",
                    "title": "Supply bus voltage out of operating range",
                    "severity": "warn",
                    "suppress_incident": stalled_psu_off,
                    "affected_signals": ["voltage"],
                    "measured": {"voltage": _r(vv, 2)},
                    "reference_val": {"band_v": [v_min, v_max]},
                    "deviation": f"{vv:.2f} V vs [{v_min:.1f}, {v_max:.1f}] V",
                    "summary": f"Bus voltage {vv:.2f} V is outside [{v_min:.1f}, {v_max:.1f}] V while operating.",
                    "evidence": [f"voltage = {vv:.2f} V", f"duty = {duty_v:.0f}%"],
                })

        # 6. Thermal abnormality (housing temp & heating rate)
        h_m = vals.get("housing") or {}
        hr_m = vals.get("heating_rate") or {}
        t_warn = _limit_val(limits, "temp_warn_c", DEFAULT_TEMP_WARN_C)
        t_crit = _limit_val(limits, "temp_trip_c", DEFAULT_TEMP_CRIT_C)
        if h_m.get("source") in (M.MEASURED, M.SIMULATED) and _fin(h_m.get("value")) and float(h_m["value"]) >= t_warn:
            hv = float(h_m["value"])
            out.append({
                "signature": "ANOMALY_OVERTEMP",
                "layer": "Layer A (Engineering)",
                "method": "Housing thermal limit",
                "title": "Elevated housing temperature",
                "severity": "crit" if hv >= t_crit else "warn",
                "affected_signals": ["housing", "heating_rate"],
                "measured": {"housing": _r(hv, 2)},
                "reference_val": {"warn_c": t_warn, "crit_c": t_crit},
                "deviation": f"+{hv - t_warn:.1f} °C above {t_warn:.1f} °C",
                "summary": f"Housing temperature {hv:.1f} °C exceeds {t_warn:.1f} °C threshold.",
                "evidence": [f"housing = {hv:.2f} °C"],
            })
        if hr_m.get("source") == M.DERIVED and _fin(hr_m.get("value")) and float(hr_m["value"]) >= DEFAULT_HEAT_WARN_CMIN:
            hrv = float(hr_m["value"])
            out.append({
                "signature": "ANOMALY_RAPID_HEATING",
                "layer": "Layer A (Engineering)",
                "method": "Thermal heating rate check",
                "title": "Rapid housing temperature rise",
                "severity": "crit" if hrv >= DEFAULT_HEAT_CRIT_CMIN else "warn",
                "affected_signals": ["heating_rate", "housing"],
                "measured": {"heating_rate": _r(hrv, 2)},
                "reference_val": {"warn_c_per_min": DEFAULT_HEAT_WARN_CMIN},
                "deviation": f"{hrv:.2f} °C/min",
                "summary": f"Housing heating rate {hrv:.2f} °C/min exceeds {DEFAULT_HEAT_WARN_CMIN:.1f} °C/min.",
                "evidence": [f"heating_rate = {hrv:.2f} °C/min"],
            })

        # 7. Flatline & discontinuity check during steady driven operation with actual rotation
        rpm_now = float(rpm_m.get("value")) if rpm_m.get("source") in (M.MEASURED, M.SIMULATED) and _fin(rpm_m.get("value")) else 0.0
        if regime.get("operating_state") == "DRIVEN_STEADY" and rpm_now > 200.0 and len(st.history) >= 15:
            recent = list(st.history)[-15:]
            for k in ("current", "voltage"):
                vals_k = [r[k] for r in recent if _fin(r.get(k))]
                if len(vals_k) >= 15 and float(np.std(vals_k)) == 0.0:
                    out.append({
                        "signature": f"ANOMALY_FLATLINE_{k.upper()}",
                        "layer": "Layer A (Engineering)",
                        "method": "Zero-variance flatline check",
                        "title": f"Unexpected flatline on {k}",
                        "severity": "warn",
                        "affected_signals": [k],
                        "measured": {k: _r(vals_k[-1], 3)},
                        "reference_val": {"expected": "non-zero measurement noise while driven"},
                        "deviation": "0 variation over 15 samples",
                        "summary": f"{k.capitalize()} has reported constant {vals_k[-1]:.3f} across 15 driven samples.",
                        "evidence": [f"std({k}) = 0.0 over 15 samples"],
                    })

        # 8. Overspeed (> nominal 3000 rpm envelope: WARNING > 3000..3599, CRITICAL >= 3600)
        rpm_warn = max(NOMINAL_RPM_MAX, _limit_val(limits, "rpm", NOMINAL_RPM_MAX))
        if rpm_m.get("source") in (M.MEASURED, M.SIMULATED) and _fin(rpm_m.get("value")):
            rv = float(rpm_m["value"])
            if rv > rpm_warn:
                is_protect = rv >= OVERSPEED_PROTECT_RPM
                out.append({
                    "signature": "ANOMALY_OVERSPEED",
                    "layer": "Layer A (Engineering)",
                    "method": "Nominal speed envelope limit",
                    "title": (
                        "Shaft speed reached overspeed protection limit"
                        if is_protect
                        else "Measured shaft speed exceeds nominal 3000 rpm envelope"
                    ),
                    "severity": "crit" if is_protect else "warn",
                    "affected_signals": ["rpm"],
                    "measured": {"rpm": _r(rv, 1)},
                    "reference_val": {
                        "regular_max_rpm": REGULAR_RPM_MAX,
                        "nominal_max_rpm": rpm_warn,
                        "overspeed_warn_rpm": OVERSPEED_WARN_RPM,
                        "protect_rpm": OVERSPEED_PROTECT_RPM,
                    },
                    "deviation": f"+{rv - rpm_warn:.0f} rpm above {rpm_warn:.0f} rpm",
                    "summary": (
                        f"Shaft speed {rv:.0f} rpm reached overspeed protection (>= {OVERSPEED_PROTECT_RPM:.0f} rpm)."
                        if is_protect
                        else f"Shaft speed {rv:.0f} rpm exceeds nominal ceiling ({rpm_warn:.0f} rpm; warning band)."
                    ),
                    "evidence": [f"rpm = {rv:.1f} rpm", f"nominal_max = {rpm_warn:.0f} rpm", f"protect_rpm = {OVERSPEED_PROTECT_RPM:.0f} rpm"],
                })

        # 9. PWM saturation / sustained RPM tracking deviation (WARNING, never CRITICAL on high-speed setpoint alone)
        cmd_st = meas.get("command_status") or {}
        pwm_saturated = bool(cmd_st.get("pwm_saturated") or duty.get("pwm_saturated"))
        sp_m = vals.get("setpoint") or {}
        req_rpm = (
            float(cmd_st["requested_rpm"])
            if _fin(cmd_st.get("requested_rpm"))
            else (float(sp_m["value"]) if _fin(sp_m.get("value")) else None)
        )
        if driving and not grace and pwm_saturated:
            out.append({
                "signature": "ANOMALY_PWM_SATURATION",
                "layer": "Layer A (Engineering)",
                "method": "Commanded duty headroom check",
                "title": "PWM output saturated at commanded ceiling",
                "severity": "warn",
                "affected_signals": ["duty", "rpm"],
                "measured": {"duty": _r(duty_v, 1), "rpm": _r(rpm_now, 1), "requested_rpm": _r(req_rpm, 1)},
                "reference_val": {"nominal_max_rpm": NOMINAL_RPM_MAX},
                "deviation": f"duty {duty_v:.0f}% saturated",
                "summary": "Controller PWM output is saturated while attempting the commanded speed target.",
                "evidence": [f"duty = {duty_v:.1f}%", f"rpm = {rpm_now:.1f} rpm"],
            })
        elif (
            driving
            and not grace
            and req_rpm is not None
            and req_rpm >= 150.0
            and rpm_m.get("source") in (M.MEASURED, M.SIMULATED)
            and _fin(rpm_m.get("value"))
            and float(rpm_m["value"]) > 5.0
        ):
            rv_track = float(rpm_m["value"])
            track_err = abs(req_rpm - rv_track)
            if track_err > max(120.0, 0.12 * req_rpm) and not any(a["signature"] == "NO_SHAFT_RESPONSE" for a in out):
                out.append({
                    "signature": "ANOMALY_RPM_DEVIATION",
                    "layer": "Layer A (Engineering)",
                    "method": "Setpoint tracking deviation check",
                    "title": "Sustained RPM tracking deviation from setpoint",
                    "severity": "warn",
                    "affected_signals": ["rpm", "setpoint"],
                    "measured": {"rpm": _r(rv_track, 1), "requested_rpm": _r(req_rpm, 1)},
                    "reference_val": {"tolerance_rpm": _r(max(120.0, 0.12 * req_rpm), 1)},
                    "deviation": f"{rv_track - req_rpm:+.0f} rpm vs setpoint",
                    "summary": f"Measured speed {rv_track:.0f} rpm deviates from commanded {req_rpm:.0f} rpm target.",
                    "evidence": [f"rpm = {rv_track:.1f} rpm", f"requested_rpm = {req_rpm:.1f} rpm"],
                })

        return out

    def _p7_model_info(self, mode: str, meas: Dict[str, Any], vals: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
        from torqva.intelligence.learning_hub import reference_applicability
        ref = self._p7_active(mode)
        rpm_m, duty_m, volt_m = vals.get("rpm") or {}, vals.get("duty") or {}, vals.get("voltage") or {}
        rpm = float(rpm_m["value"]) if rpm_m.get("source") in (M.MEASURED, M.SIMULATED) and _fin(rpm_m.get("value")) else None
        duty = float(duty_m["value"]) if _fin(duty_m.get("value")) else None
        volt = float(volt_m["value"]) if volt_m.get("source") in (M.MEASURED, M.SIMULATED) and _fin(volt_m.get("value")) else None
        s_prof = volt_m.get("supply_profile") if isinstance(volt_m, dict) else None
        ap = reference_applicability(ref, mode, meas.get("device_id") if mode == "PHYSICAL" else None, rpm, duty, voltage=volt, supply_profile=s_prof)
        info = {"active": bool(ref), "id": (ref or {}).get("id"), "version": (ref or {}).get("version"), "digest": ((ref or {}).get("digest") or "")[:16] or None, **ap}
        info["_fit"] = (ref or {}).get("fit") if ap["applicable"] else None
        return info

    # ------------------------------------------------------------------ Layer B: Statistical detection
    def _layer_b_stats(
        self,
        mode: str,
        st: _ModeState,
        vals: Dict[str, Dict[str, Any]],
        hist: List[Dict[str, Any]],
        regime: Dict[str, Any],
        ref_status: Dict[str, Any],
        is_new_tick: bool,
        now: float,
    ) -> Tuple[Dict[str, Dict[str, Any]], List[Dict[str, Any]]]:
        signals_out: Dict[str, Dict[str, Any]] = {}
        findings: List[Dict[str, Any]] = []
        tracked = PHYS_TRACKED if mode == "PHYSICAL" else SIM_TRACKED
        ref_summary = ref_status.get("summary") or {}
        use_ref = bool(ref_status.get("comparable") and ref_summary)

        # Latest simulation C1 per-feature z-scores when available
        sim_c1 = self._latest_sim_c1() if mode == "SIMULATION" else None
        sim_z = (sim_c1 or {}).get("z", {})

        # Reset speed-coupled CUSUM/EWMA state when transitioning between steady speed bands
        cur_regime = regime.get("regime_key")
        if is_new_tick:
            if cur_regime in STEADY_SPEED_REGIMES and st.last_steady_regime is not None and st.last_steady_regime != cur_regime:
                for sk in SPEED_COUPLED_SIGNALS:
                    st.cusum_pos.pop(sk, None)
                    st.cusum_neg.pop(sk, None)
                    st.ewma.pop(sk, None)
            st.last_regime = cur_regime
            if cur_regime in STEADY_SPEED_REGIMES:
                st.last_steady_regime = cur_regime

        duty_val_now = (vals.get("duty") or {}).get("value")
        rpm_val_now = (vals.get("rpm") or {}).get("value")
        cur_val_now = (vals.get("current") or {}).get("value")
        is_stalled_speed = (
            _fin(rpm_val_now)
            and float(rpm_val_now) < 150.0
            and _fin(duty_val_now)
            and float(duty_val_now) >= 15.0
            and not regime.get("in_startup_grace")
        )
        # Distinguish intentional speed changes (both RPM & current move together) from load/drag faults
        # where shaft speed drops while motor current surges above the prior driven regime baseline.
        anti_correlated_drag = False
        if cur_regime in STEADY_SPEED_REGIMES and _fin(rpm_val_now) and _fin(cur_val_now):
            prior_driven = [
                r for r in hist[-90:]
                if r.get("regime") in STEADY_SPEED_REGIMES and r.get("regime") != cur_regime
                and _fin(r.get("rpm")) and _fin(r.get("current"))
            ]
            if prior_driven:
                prev_rpms = sorted(float(r["rpm"]) for r in prior_driven)
                prev_curs = sorted(float(r["current"]) for r in prior_driven)
                prev_rpm_med = prev_rpms[len(prev_rpms) // 2]
                prev_cur_med = prev_curs[len(prev_curs) // 2]
                if float(cur_val_now) >= prev_cur_med * 1.35 + 0.25 and float(rpm_val_now) <= prev_rpm_med * 0.85:
                    anti_correlated_drag = True

        # Speed-conditioned baseline: only samples taken at the same commanded operating point (setpoint, else duty,
        # else measured rpm) are comparable, so a deliberate speed/PWM/mode change never reads as a deviation.
        op_now = {"sp": (vals.get("setpoint") or {}).get("value"), "duty": duty_val_now, "rpm": rpm_val_now}

        for k in tracked:
            m = vals.get(k) or {}
            src = m.get("source")
            val = float(m["value"]) if src in (M.MEASURED, M.DERIVED, M.SIMULATED, M.COMMANDED) and _fin(m.get("value")) else None
            label, unit = M.LABELS.get(k, (k, ""))

            # Filter comparable history in same regime & operating zone; never cross-compare 0–2400 regular vs 2400–3000 extended on clean speed transitions
            cur_zone = regime.get("operating_zone")
            zone_split = cur_zone in ("REGULAR", "EXTENDED")
            same_regime = [
                r for r in hist[-90:]
                if _fin(r.get(k))
                and r.get("regime") == cur_regime
                and (not zone_split or _zone_for_row(r) in (None, cur_zone))
                and (k not in SPEED_COUPLED_SIGNALS or _same_operating_point(r, op_now))
            ]
            other_steady_driven = any(
                _fin(r.get(k))
                and r.get("regime") in STEADY_SPEED_REGIMES
                and (
                    r.get("regime") != cur_regime
                    or (zone_split and _zone_for_row(r) is not None and _zone_for_row(r) != cur_zone)
                )
                for r in hist[-90:]
            )
            unfamiliar_speed_band = (
                cur_regime in STEADY_SPEED_REGIMES
                and len(same_regime) < MIN_STAT_SAMPLES
                and other_steady_driven
                and k in SPEED_COUPLED_SIGNALS
                and not is_stalled_speed
                and not anti_correlated_drag
            )
            if len(same_regime) >= MIN_STAT_SAMPLES:
                pool = same_regime
                basis = "regime_rolling"
            elif unfamiliar_speed_band:
                pool = same_regime
                basis = "unfamiliar_operating_regime"
            else:
                pool = [r for r in hist[-60:] if _fin(r.get(k)) and (k not in SPEED_COUPLED_SIGNALS or _same_operating_point(r, op_now))]
                basis = "rolling_window"

            # Check irregular sampling interval in pool (using consistent sample clock)
            irregular_dt = False
            dt_median_s = None
            if len(pool) >= 3:
                dts = [pool[i]["t"] - pool[i - 1]["t"] for i in range(1, len(pool)) if pool[i]["t"] > pool[i - 1]["t"]]
                if dts:
                    dt_median_s = round(float(np.median(dts)), 3)
                    if max(dts) > 5.0 or (dt_median_s > 0 and max(dts) > 3.5 * dt_median_s):
                        irregular_dt = True

            # Compute rolling stats
            stats = _robust_stats([r[k] for r in pool], ABS_SCALE_FLOOR.get(k, 0.05)) if len(pool) >= 3 else None

            # Rate of change from previous valid sample using identical sample clock base (never mixing wall vs frame clock)
            roc = None
            if val is not None and pool:
                prev_r = pool[-1]
                dt_last = float(now - prev_r["t"])
                if 0.05 <= dt_last <= 10.0:
                    roc = (val - float(prev_r[k])) / dt_last

            # Choose baseline center & scale: Page 7 active model > C1 z (sim) > active comparable reference > unfamiliar guard / rolling median/MAD
            ref_entry = ref_summary.get(k) if use_ref else None
            ref_mean = None
            ref_std = None
            z_score: Optional[float] = None
            z_basis = "unfamiliar_operating_regime" if unfamiliar_speed_band else "insufficient_samples"

            p7 = ref_status.get("page7_model") or {}
            p7_ent = None
            if val is not None and p7.get("applicable") and p7.get("_fit") and _fin(rpm_val_now):
                fit = p7["_fit"]
                bin_key = str(int(float(rpm_val_now) // fit.get("bin_rpm", 250.0)))
                if k in ("current", "voltage", "power"):
                    p7_ent = ((fit.get("bins") or {}).get(bin_key) or {}).get(k)
                elif k in ("sound_dbfs", "sound_dom_freq"):
                    p7_ent = ((fit.get("optional_acoustic_bins") or {}).get(bin_key) or {}).get(k)
                elif k in ("vib_rms", "vib_peak"):
                    p7_ent = ((fit.get("optional_vibration_bins") or {}).get(bin_key) or {}).get(k)
                if not (isinstance(p7_ent, dict) and _fin(p7_ent.get("median")) and _fin(p7_ent.get("sigma"))):
                    p7_ent = None

            if val is not None:
                if p7_ent:
                    # Page 7 active validated model: per-speed-bin median/MAD learned from qualified recordings
                    ref_mean = float(p7_ent["median"])
                    ref_std = float(p7_ent["sigma"])
                    z_score = (val - ref_mean) / max(ref_std, ABS_SCALE_FLOOR.get(k, 0.05), REL_SCALE_FLOOR * abs(ref_mean))
                    z_basis = f"page7_model_{p7['id']}"
                elif mode == "SIMULATION" and k in sim_z:
                    z_score = float(sim_z[k])
                    z_basis = "simulation_c1_bin"
                elif ref_entry and _fin(ref_entry.get("mean")):
                    ref_mean = float(ref_entry["mean"])
                    ref_std = float(ref_entry.get("std") or 0.0)
                    eff_scale = max(ref_std, ABS_SCALE_FLOOR.get(k, 0.05), REL_SCALE_FLOOR * abs(ref_mean))
                    z_score = (val - ref_mean) / eff_scale
                    z_basis = f"reference_v{ref_status.get('active_version')}"
                elif unfamiliar_speed_band:
                    z_score = None
                    z_basis = "unfamiliar_operating_regime"
                elif stats and len(pool) >= MIN_STAT_SAMPLES and k != "duty":
                    z_score = (val - stats["median"]) / stats["scale"]
                    z_basis = basis

            # EWMA & two-sided tabular CUSUM update ONLY on new telemetry ticks for primary non-command signals
            c_pos = st.cusum_pos.get(k, 0.0)
            c_neg = st.cusum_neg.get(k, 0.0)
            ewma_z = st.ewma.get(k)
            if z_score is not None and is_new_tick and k != "duty":
                clamped_z = max(-10.0, min(10.0, z_score))
                c_pos = max(0.0, c_pos + clamped_z - 0.5)
                c_neg = max(0.0, c_neg - clamped_z - 0.5)
                st.cusum_pos[k] = min(c_pos, 30.0)
                st.cusum_neg[k] = min(c_neg, 30.0)
                ewma_z = clamped_z if ewma_z is None else (0.25 * clamped_z + 0.75 * ewma_z)
                st.ewma[k] = ewma_z

            cusum_max = max(st.cusum_pos.get(k, 0.0), st.cusum_neg.get(k, 0.0))
            signals_out[k] = {
                "key": k,
                "label": label,
                "unit": unit,
                "source": src or M.UNAVAILABLE,
                "value": _r(val, 3),
                "mean": _r(stats["mean"], 3) if stats else None,
                "median": _r(stats["median"], 3) if stats else None,
                "std": _r(stats["std"], 3) if stats else None,
                "mad": _r(stats["mad"], 3) if stats else None,
                "robust_z": _r(z_score, 2),
                "ewma_z": _r(ewma_z, 2),
                "cusum": _r(cusum_max, 2),
                "rate_of_change": _r(roc, 3),
                "reference_mean": _r(ref_mean, 3),
                "reference_std": _r(ref_std, 3),
                "samples": len(pool),
                "dt_median_s": dt_median_s,
                "z_basis": z_basis,
                "model_used": p7.get("id") if p7_ent else None,
                "irregular_dt": irregular_dt,
            }

            # Emit Layer B statistical findings (guarded by startup grace & sufficient sample/reference basis)
            is_acoustic = k in ("sound_dbfs", "sound_dom_freq")
            acoustic_comparable = (use_ref or bool(p7_ent) or basis == "regime_rolling") and regime.get("operating_state") == "DRIVEN_STEADY"
            if (
                k not in ("duty",)
                and val is not None
                and z_score is not None
                and not regime.get("in_startup_grace")
                and regime.get("operating_state") not in ("IDLE_STOPPED", "COASTING_DOWN")
                and (not is_acoustic or acoustic_comparable)
            ):
                abs_z = abs(z_score)
                stat_gate = 4.0 if is_acoustic else 3.5
                if abs_z >= stat_gate or (not is_acoustic and cusum_max >= 6.0):
                    method = "Robust z-score + CUSUM" if cusum_max >= 6.0 and abs_z >= 3.5 else ("Two-sided CUSUM shift" if cusum_max >= 6.0 else "Robust standardized deviation")
                    baseline_desc = f"reference mean {ref_mean:.2f}" if ref_mean is not None else (f"rolling median {stats['median']:.2f}" if stats else "baseline")
                    # Never treat uncorroborated ambient acoustic level change as motor degradation
                    has_phys_corrob = bool(findings) or any(
                        abs(float((signals_out.get(ck) or {}).get("robust_z") or 0.0)) >= 2.5
                        for ck in ("rpm", "current", "housing", "accel_variability", "vib_rms")
                    )
                    sev = ("warn" if has_phys_corrob else "info") if is_acoustic else ("crit" if abs_z >= 6.0 else "warn")
                    # Never classify healthy speed within 0–3000 RPM envelope as CRITICAL from statistical step alone
                    if (
                        sev == "crit"
                        and k == "rpm"
                        and _fin(rpm_val_now)
                        and 0.0 <= float(rpm_val_now) <= NOMINAL_RPM_MAX
                        and not is_stalled_speed
                        and not anti_correlated_drag
                    ):
                        sev = "warn"
                    findings.append({
                        "signature": f"ANOMALY_STAT_{k.upper()}",
                        "layer": "Layer B (Statistical)",
                        "method": method,
                        "title": f"Statistical deviation in {label.lower()}",
                        "severity": sev,
                        "affected_signals": [k],
                        "measured": {k: _r(val, 3)},
                        "reference_val": {k: _r(ref_mean if ref_mean is not None else (stats["median"] if stats else None), 3)},
                        "deviation": f"{z_score:+.2f}σ (CUSUM {cusum_max:.1f})",
                        "score": _r(max(abs_z, cusum_max / 2.0), 2),
                        "threshold": 3.5,
                        "summary": f"{label} ({val:.2f} {unit}) deviates by {z_score:+.2f}σ from {baseline_desc} (CUSUM {cusum_max:.1f}).",
                        "evidence": [f"{k} = {val:.3f} {unit}", f"robust_z = {z_score:+.2f}", f"CUSUM = {cusum_max:.2f}", f"basis = {z_basis}"] + ([f"reference model = {p7['id']} v{p7.get('version')} ({p7.get('digest')})"] if p7_ent else []),
                        "reference_model": p7.get("id") if p7_ent else None,
                    })

        return signals_out, findings

    # ------------------------------------------------------------------ Layer C: Multisensor & Multivariate
    def _layer_c_multisensor(
        self,
        mode: str,
        vals: Dict[str, Dict[str, Any]],
        stat_signals: Dict[str, Dict[str, Any]],
        ref_status: Dict[str, Any],
        regime: Dict[str, Any],
        limits: Dict[str, Any],
        now: float,
    ) -> Tuple[Dict[str, Any], List[Dict[str, Any]], List[Dict[str, Any]]]:
        findings: List[Dict[str, Any]] = []
        grace = regime.get("in_startup_grace", False)

        # Helper to safely extract signal robust_z
        def _z(sig: str) -> Optional[float]:
            return (stat_signals.get(sig) or {}).get("robust_z")

        def _val(sig: str) -> Optional[float]:
            s = stat_signals.get(sig) or {}
            return s.get("value") if s.get("source") in (M.MEASURED, M.DERIVED, M.SIMULATED) else None

        # 1. Coupled electro-mechanical check: high current + depressed speed
        zc, zr = _z("current"), _z("rpm")
        if not grace and regime.get("operating_state") == "DRIVEN_STEADY" and zc is not None and zr is not None and zc >= 2.2 and zr <= -2.0:
            findings.append({
                "signature": "ANOMALY_ELECTRO_MECH_COUPLE",
                "layer": "Layer C (Multisensor)",
                "method": "Current–speed coupled divergence",
                "title": "Elevated current with reduced shaft speed",
                "severity": "crit" if (zc >= 4.0 and zr <= -3.5) else "warn",
                "affected_signals": ["current", "rpm"],
                "measured": {"current": _val("current"), "rpm": _val("rpm")},
                "reference_val": {"current": (stat_signals.get("current") or {}).get("reference_mean"), "rpm": (stat_signals.get("rpm") or {}).get("reference_mean")},
                "deviation": f"I {zc:+.1f}σ, RPM {zr:+.1f}σ",
                "summary": f"Current is elevated ({zc:+.2f}σ) while shaft speed dropped ({zr:+.2f}σ) relative to comparable operation.",
                "evidence": [f"current_z = {zc:+.2f}", f"rpm_z = {zr:+.2f}"],
            })

        # 2. Coupled electro-thermal check: high current + rising temperature / heating rate
        hr_v = _val("heating_rate")
        zh = _z("housing")
        if not grace and zc is not None and zc >= 2.0 and ((_fin(hr_v) and hr_v >= 2.5) or (zh is not None and zh >= 2.5)):
            findings.append({
                "signature": "ANOMALY_ELECTRO_THERMAL_COUPLE",
                "layer": "Layer C (Multisensor)",
                "method": "Current–thermal coupled pattern",
                "title": "Elevated current accompanied by rising temperature",
                "severity": "warn",
                "affected_signals": ["current", "housing", "heating_rate"],
                "measured": {"current": _val("current"), "housing": _val("housing"), "heating_rate": hr_v},
                "reference_val": None,
                "deviation": f"I {zc:+.1f}σ, T {zh if zh is not None else 0:+.1f}σ",
                "summary": "Increased electrical demand co-occurs with elevated housing temperature or heating rate.",
                "evidence": [f"current_z = {zc:+.2f}", f"housing_z = {zh if zh is not None else 'n/a'}", f"heating_rate = {hr_v if hr_v is not None else 'n/a'}"],
            })

        # 3. Voltage sag + speed drop coupling
        zv = _z("voltage")
        if not grace and zv is not None and zr is not None and zv <= -2.5 and zr <= -2.0:
            findings.append({
                "signature": "ANOMALY_VOLTAGE_SPEED_COUPLE",
                "layer": "Layer C (Multisensor)",
                "method": "Bus voltage–speed coupling",
                "title": "Supply voltage sag accompanied by speed reduction",
                "severity": "warn",
                "affected_signals": ["voltage", "rpm"],
                "measured": {"voltage": _val("voltage"), "rpm": _val("rpm")},
                "reference_val": None,
                "deviation": f"V {zv:+.1f}σ, RPM {zr:+.1f}σ",
                "summary": f"Bus voltage drop ({zv:+.2f}σ) coincides with reduced shaft speed ({zr:+.2f}σ).",
                "evidence": [f"voltage_z = {zv:+.2f}", f"rpm_z = {zr:+.2f}"],
            })

        # 4. Motion variability vs comparable operating regime
        motion_key = M.motion_key(mode, vals)
        zm = _z(motion_key)
        if not grace and zm is not None and zm >= 3.0:
            findings.append({
                "signature": "ANOMALY_MOTION_VARIABILITY",
                "layer": "Layer C (Multisensor)",
                "method": "Motion–regime comparison",
                "title": "Unusual acceleration variability for this operating state" if mode == "PHYSICAL" else "Unusual vibration RMS in operating regime",
                "severity": "crit" if zm >= 5.0 else "warn",
                "affected_signals": [motion_key, "rpm"],
                "measured": {motion_key: _val(motion_key), "rpm": _val("rpm")},
                "reference_val": None,
                "deviation": f"{zm:+.2f}σ",
                "summary": f"{M.LABELS.get(motion_key, (motion_key, ''))[0]} is {zm:+.2f}σ above comparable regime baseline.",
                "evidence": [f"{motion_key}_z = {zm:+.2f}"],
            })

        # Multivariate Mahalanobis score & per-signal contributions
        contributions: List[Dict[str, Any]] = []
        if mode == "SIMULATION":
            sim_c1 = self._latest_sim_c1()
            if sim_c1 and _fin(sim_c1.get("score")):
                sc = float(sim_c1["score"])
                thr = float(sim_c1["threshold"]) if _fin(sim_c1.get("threshold")) else None
                ratio = (sc / thr) if thr and thr > 0 else None
                z_map = sim_c1.get("z") or {}
                maha_map = sim_c1.get("maha_contrib") or {}
                total_z2 = sum(float(v) ** 2 for v in z_map.values() if _fin(v)) or 1e-9
                total_maha = sum(float(v) for v in maha_map.values() if _fin(v)) or sc or 1e-9
                for fname, zv in sorted(z_map.items(), key=lambda kv: abs(kv[1]), reverse=True):
                    label, unit = M.LABELS.get(fname, (fname.replace("_", " "), ""))
                    mc = maha_map.get(fname)
                    contributions.append({
                        "signal": fname,
                        "label": label,
                        "unit": unit,
                        "z_score": _r(zv, 2),
                        "share_pct": round(100.0 * (float(zv) ** 2) / total_z2, 1),
                        "mahalanobis_term": _r(mc, 3) if _fin(mc) else None,
                        "mahalanobis_share_pct": round(100.0 * float(mc) / total_maha, 1) if (_fin(mc) and abs(total_maha) > 1e-9) else None,
                        "value": (stat_signals.get(fname) or {}).get("value"),
                        "basis": "squared_standardized_deviation",
                        "note": "Normalized z²/Σz² deviation rank (marginal); mahalanobis_share_pct reflects exact correlated zᵀPz decomposition.",
                    })
                anom_flag = bool(sim_c1.get("anomalous"))
                if anom_flag:
                    top_cont = ", ".join(f"{c['label']} ({c['z_score']:+.1f}σ)" for c in contributions[:3])
                    findings.append({
                        "signature": "ANOMALY_MULTIVARIATE_SHIFT",
                        "layer": "Layer C (Multisensor)",
                        "method": "Regularized Mahalanobis distance (speed-bin model)",
                        "title": "Multisensor deviation above speed-bin healthy threshold",
                        "severity": "crit" if (ratio is not None and ratio >= 5.0) else "warn",
                        "affected_signals": [c["signal"] for c in contributions[:3]],
                        "measured": {c["signal"]: c["value"] for c in contributions[:3] if c["value"] is not None},
                        "reference_val": {"threshold": _r(thr, 2)},
                        "deviation": f"{sc:.1f} vs thr {thr:.1f}" if thr else f"score {sc:.1f}",
                        "score": _r(sc, 2),
                        "threshold": _r(thr, 2),
                        "summary": f"Multivariate distance reached {sc:.1f} vs threshold {thr:.1f}" + (f"; top deviations: {top_cont}." if top_cont else "."),
                        "evidence": [f"score = {sc:.2f}", f"threshold = {thr:.2f}" if thr else "threshold = n/a"] + [f"{c['signal']} = {c['z_score']:+.2f}σ" for c in contributions[:3]],
                    })
                multivariate = {
                    "available": True,
                    "method": "Regularized Mahalanobis distance (speed-bin model)",
                    "score": _r(sc, 3),
                    "threshold": _r(thr, 3),
                    "ratio": _r(ratio, 3),
                    "anomalous": anom_flag,
                    "status": sim_c1.get("status", "OK"),
                    "bin": sim_c1.get("bin"),
                    "features_used": list(z_map.keys()),
                    "max_abs_z": _r(max((abs(v) for v in z_map.values()), default=0.0), 2),
                    "reason": None,
                }
                return multivariate, contributions, findings
            multivariate = {
                "available": False,
                "method": "Regularized Mahalanobis distance (speed-bin model)",
                "score": None,
                "threshold": None,
                "ratio": None,
                "anomalous": None,
                "status": (sim_c1 or {}).get("status", "UNLEARNED_BIN"),
                "features_used": [],
                "max_abs_z": _r(max((abs(s["robust_z"]) for s in stat_signals.values() if s.get("robust_z") is not None), default=0.0), 2),
                "reason": "Waiting for simulation detector score or learned speed bin.",
            }
            return multivariate, self._z_contributions(stat_signals), findings

        # PHYSICAL multivariate subspace score: ONLY when an ACTIVE validated reference is comparable AND >=2 measured signals match
        sub_keys = [
            k for k in ("rpm", "current", "voltage", "housing", "power")
            if (stat_signals.get(k) or {}).get("source") in (M.MEASURED, M.DERIVED)
            and (stat_signals.get(k) or {}).get("robust_z") is not None
            and ref_status.get("comparable")
            and k in (ref_status.get("summary") or {})
        ]
        contributions = self._z_contributions(stat_signals)
        if not ref_status.get("comparable") or len(sub_keys) < 2:
            reason = (
                ref_status.get("unfamiliar_reason")
                or ref_status.get("detail")
                or "At least 2 reference-matched measured signals are required for multivariate scoring."
            )
            max_z = max((abs(s["robust_z"]) for s in stat_signals.values() if s.get("robust_z") is not None), default=None)
            multivariate = {
                "available": False,
                "method": "Subspace standardized distance d² = Σz² (validated physical reference)",
                "score": None,
                "threshold": None,
                "ratio": None,
                "anomalous": None,
                "status": ref_status.get("state", "NO_REFERENCE"),
                "features_used": sub_keys,
                "max_abs_z": _r(max_z, 2),
                "reason": reason,
            }
            return multivariate, contributions, findings

        # Validated comparable physical subspace standardized distance d^2 = sum(z_i^2) (diagonal scale)
        zs = [float(stat_signals[k]["robust_z"]) for k in sub_keys]
        d2 = float(sum(z * z for z in zs))
        p = len(sub_keys)
        thr = float(p + 2.0 * math.sqrt(2.0 * p) + 3.0)  # conservative upper tail for p standardized dimensions
        anomalous = d2 > thr and not grace
        if anomalous:
            findings.append({
                "signature": "ANOMALY_MULTIVARIATE_SHIFT",
                "layer": "Layer C (Multisensor)",
                "method": "Subspace standardized distance d² = Σz²",
                "title": "Multisensor deviation from validated healthy reference",
                "severity": "crit" if d2 >= thr * 2.0 else "warn",
                "affected_signals": sub_keys,
                "measured": {k: stat_signals[k]["value"] for k in sub_keys},
                "reference_val": {k: stat_signals[k]["reference_mean"] for k in sub_keys},
                "deviation": f"d² = {d2:.2f} (thr {thr:.1f})",
                "score": _r(d2, 2),
                "threshold": _r(thr, 2),
                "summary": f"Combined deviation across {', '.join(sub_keys)} reached d² = {d2:.2f} vs threshold {thr:.1f} on reference v{ref_status.get('active_version')}.",
                "evidence": [f"score = {d2:.2f}", f"threshold = {thr:.2f}", f"features = {', '.join(sub_keys)}"],
            })
        multivariate = {
            "available": True,
            "method": f"Subspace standardized distance d² = Σz² ({p} signals, diagonal scale)",
            "score": _r(d2, 3),
            "threshold": _r(thr, 3),
            "ratio": _r(d2 / thr, 3),
            "anomalous": anomalous,
            "status": "ACTIVE",
            "features_used": sub_keys,
            "max_abs_z": _r(max((abs(z) for z in zs), default=0.0), 2),
            "reason": None,
        }
        return multivariate, contributions, findings

    @staticmethod
    def _z_contributions(stat_signals: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
        valid = [(k, s) for k, s in stat_signals.items() if k != "duty" and _fin(s.get("robust_z"))]
        if not valid:
            return []
        total_z2 = sum(float(s["robust_z"]) ** 2 for _, s in valid) or 1e-9
        valid.sort(key=lambda item: abs(float(item[1]["robust_z"])), reverse=True)
        out = []
        for k, s in valid:
            zv = float(s["robust_z"])
            out.append({
                "signal": k,
                "label": s["label"],
                "unit": s["unit"],
                "z_score": _r(zv, 2),
                "share_pct": round(100.0 * (zv * zv) / total_z2, 1),
                "value": s["value"],
                "note": "Share of standardized deviation z² (not a fault probability)",
            })
        return out

    # ------------------------------------------------------------------ Layer D: Gradual drift detection
    def _layer_d_gradual(
        self,
        mode: str,
        hist: List[Dict[str, Any]],
        stat_signals: Dict[str, Dict[str, Any]],
        regime: Dict[str, Any],
        ref_status: Dict[str, Any],
        now: float,
    ) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        if regime.get("operating_state") != "DRIVEN_STEADY" or len(hist) < MIN_DRIFT_SAMPLES:
            return out
        # Drift is only meaningful at one operating point: a deliberate speed/PWM/mode change is not a trend.
        same = [r for r in hist[-120:] if r.get("regime") == regime.get("regime_key") and _same_operating_point(r, hist[-1])]
        if len(same) < MIN_DRIFT_SAMPLES:
            return out
        span_s = same[-1]["t"] - same[0]["t"]
        if span_s < MIN_DRIFT_SPAN_S:
            return out

        # 1. Sustained gradual heating trend
        h_pts = [(r["t"], r["housing"]) for r in same if _fin(r.get("housing"))]
        if len(h_pts) >= MIN_DRIFT_SAMPLES:
            fit = _linear_slope(h_pts)
            if fit and fit["span_s"] >= MIN_DRIFT_SPAN_S:
                rate_c_min = fit["slope"] * 60.0
                se_c_min = fit["stderr"] * 60.0 if _fin(fit.get("stderr")) else 0.0
                if rate_c_min >= 1.5 and rate_c_min > 2.5 * se_c_min:
                    out.append({
                        "signature": "ANOMALY_DRIFT_HEATING",
                        "layer": "Layer D (Gradual Drift)",
                        "method": "Sustained linear temperature drift",
                        "title": "Gradual heating drift observed",
                        "severity": "info",
                        "gradual_indicator": True,
                        "affected_signals": ["housing", "heating_rate"],
                        "measured": {"rate_c_per_min": _r(rate_c_min, 2), "latest_c": _r(h_pts[-1][1], 2)},
                        "reference_val": None,
                        "deviation": f"+{rate_c_min:.2f} °C/min over {fit['span_s']:.0f}s",
                        "summary": f"Housing temperature drifted upward at +{rate_c_min:.2f} °C/min over {fit['span_s']:.0f} s (monitoring trend; not confirmed degradation).",
                        "evidence": [f"slope = +{rate_c_min:.2f} ± {se_c_min:.2f} °C/min", f"span = {fit['span_s']:.0f} s"],
                    })

        # 2. Rising electrical demand at stable duty
        c_pts = [(r["t"], r["current"]) for r in same if _fin(r.get("current"))]
        d_vals = [r["duty"] for r in same if _fin(r.get("duty"))]
        if len(c_pts) >= MIN_DRIFT_SAMPLES and len(d_vals) >= MIN_DRIFT_SAMPLES and float(np.std(d_vals)) <= 2.0:
            fit_c = _linear_slope(c_pts)
            if fit_c and fit_c["span_s"] >= MIN_DRIFT_SPAN_S:
                delta_a = fit_c["slope"] * fit_c["span_s"]
                if delta_a >= 0.25 and fit_c["slope"] > 2.5 * (fit_c["stderr"] or 0.0):
                    out.append({
                        "signature": "ANOMALY_DRIFT_CURRENT_DEMAND",
                        "layer": "Layer D (Gradual Drift)",
                        "method": "Constant-duty current drift",
                        "title": "Gradually increasing current demand at steady duty",
                        "severity": "info",
                        "gradual_indicator": True,
                        "affected_signals": ["current", "duty"],
                        "measured": {"delta_a": _r(delta_a, 3), "latest_a": _r(c_pts[-1][1], 3)},
                        "reference_val": None,
                        "deviation": f"+{delta_a:.2f} A over {fit_c['span_s']:.0f}s",
                        "summary": f"Current increased by +{delta_a:.2f} A over {fit_c['span_s']:.0f} s while duty remained nearly constant (trend only).",
                        "evidence": [f"delta = +{delta_a:.3f} A", f"duty_std = {np.std(d_vals):.2f}%"],
                    })

        # 3. Declining speed consistency (first half vs second half CV)
        r_vals = [r["rpm"] for r in same if _fin(r.get("rpm")) and r["rpm"] > 100.0]
        if len(r_vals) >= MIN_DRIFT_SAMPLES:
            mid = len(r_vals) // 2
            a1, a2 = np.asarray(r_vals[:mid]), np.asarray(r_vals[mid:])
            cv1 = 100.0 * float(np.std(a1)) / max(1.0, float(np.mean(a1)))
            cv2 = 100.0 * float(np.std(a2)) / max(1.0, float(np.mean(a2)))
            if cv2 >= 3.0 and cv2 - cv1 >= 1.8:
                out.append({
                    "signature": "ANOMALY_DRIFT_SPEED_INSTABILITY",
                    "layer": "Layer D (Gradual Drift)",
                    "method": "Split-window RPM CV comparison",
                    "title": "Gradual speed consistency decline",
                    "severity": "info",
                    "gradual_indicator": True,
                    "affected_signals": ["rpm", "speed_stability"],
                    "measured": {"early_cv_pct": _r(cv1, 2), "recent_cv_pct": _r(cv2, 2)},
                    "reference_val": {"early_cv_pct": _r(cv1, 2)},
                    "deviation": f"CV {cv1:.1f}% → {cv2:.1f}%",
                    "summary": f"Speed coefficient of variation rose from {cv1:.1f}% to {cv2:.1f}% over recent steady operation.",
                    "evidence": [f"early CV = {cv1:.2f}%", f"recent CV = {cv2:.2f}%"],
                })

        return out

    # ------------------------------------------------------------------ Persistence, recurrence, & incidents
    def _update_lifecycle(
        self,
        mode: str,
        st: _ModeState,
        raw_findings: List[Dict[str, Any]],
        now: float,
        meas: Dict[str, Any],
        *,
        operating_state: str = "DRIVEN_STEADY",
        sync_incidents: bool,
        assessable: bool = True,
    ) -> List[Dict[str, Any]]:
        present_by_sig = {f["signature"]: f for f in raw_findings}
        active_list: List[Dict[str, Any]] = []
        dev = meas.get("device_id") if mode == "PHYSICAL" else "SIMULATOR"
        sess = self._session_id(mode)

        # Update present signatures
        for sig, f in present_by_sig.items():
            info = st.sig_state.get(sig)
            if info is None:
                info = {
                    "id": f"ANOM-{mode[:3]}-{len(st.sig_state) + 1:04d}",
                    "signature": sig,
                    "first_seen": now,
                    "last_seen": now,
                    "seen_count": 1,
                    "clear_streak": 0,
                    "episodes": 1,
                    "active": True,
                    "baseline_score": f.get("score"),
                    "peak_score": f.get("score"),
                    "lifecycle": "newly_detected",
                    "incident_id": None,
                    "acknowledged": st.acknowledged.get(sig),
                }
                st.sig_state[sig] = info
            else:
                was_active = info.get("active", False)
                if not was_active:
                    info["episodes"] = info.get("episodes", 0) + 1
                    info["seen_count"] = 1
                    info["clear_streak"] = 0
                    info["active"] = True
                    info["lifecycle"] = "recurring" if info["episodes"] > 1 else "newly_detected"
                else:
                    info["seen_count"] = info.get("seen_count", 0) + 1
                    info["clear_streak"] = 0
                    prev_peak = info.get("peak_score")
                    cur_s = f.get("score")
                    if _fin(cur_s) and _fin(info.get("baseline_score")) and cur_s >= info["baseline_score"] * 1.25 and info["seen_count"] >= 2:
                        info["lifecycle"] = "escalating"
                    elif _fin(cur_s) and _fin(prev_peak) and cur_s <= prev_peak * 0.75 and info["seen_count"] >= 2:
                        info["lifecycle"] = "improving"
                    elif info.get("episodes", 1) > 1 and info["seen_count"] < PERSISTENCE_OBS:
                        info["lifecycle"] = "recurring"
                    elif info["seen_count"] >= PERSISTENCE_OBS:
                        info["lifecycle"] = "persistent"
                info["last_seen"] = now
                if _fin(f.get("score")) and (not _fin(info.get("peak_score")) or f["score"] > info["peak_score"]):
                    info["peak_score"] = f["score"]
                if info.get("baseline_score") is None and _fin(f.get("score")):
                    info["baseline_score"] = f["score"]

            # Sync confirmed findings into shared IncidentRegistry; in SIMULATION, link onto an existing open simulation incident instead of shadowing it
            orch_inc = getattr(getattr(self.diag.service, "orch", None), "inc", None) if mode == "SIMULATION" else None
            should_sync = sync_incidents and hasattr(self.diag, "registry") and not f.get("suppress_incident") and (
                f["severity"] in ("crit", "warn") or info["seen_count"] >= PERSISTENCE_OBS
            )
            if orch_inc is not None and sync_incidents and hasattr(self.diag, "registry"):
                try:
                    existing = next((i for i in self.diag.registry.list("SIMULATION", open_only=True) if i.get("signature") == f"{sess}:{orch_inc.id}"), None)
                    if existing:
                        info["incident_id"] = existing["id"]
                except Exception:  # noqa: BLE001
                    pass
            elif should_sync and not sig.startswith(("FIRMWARE_", "STOP_", "SENSOR_", "NO_SHAFT_RESPONSE")):
                try:
                    inc = self.diag.registry.signal(
                        mode,
                        sig,
                        device_id=dev,
                        session=sess,
                        severity="crit" if f["severity"] == "crit" else "warn",
                        title=f["title"],
                        summary=f["summary"],
                        evidence={
                            "kind": "anomaly_detection",
                            "source": "MEASURED" if mode == "PHYSICAL" else "SIMULATED",
                            "rule": f["layer"],
                            "key": sig,
                            "summary": "; ".join(f.get("evidence") or [f["summary"]]),
                            "data": {"measured": f.get("measured"), "reference": f.get("reference_val"), "score": f.get("score"), "threshold": f.get("threshold"), "reference_model": f.get("reference_model")},
                        },
                    )
                    info["incident_id"] = inc["id"]
                except Exception:  # noqa: BLE001
                    pass
            elif sync_incidents and hasattr(self.diag, "registry"):
                # Attach existing incident id if Page 1 already opened it
                try:
                    existing = next((i for i in self.diag.registry.list(mode, open_only=True) if i.get("signature") == sig), None)
                    if existing:
                        info["incident_id"] = existing["id"]
                except Exception:  # noqa: BLE001
                    pass

            enriched = {
                **f,
                "id": info["id"],
                "persistence_count": info["seen_count"],
                "persistence_s": round(max(0.0, info["last_seen"] - info["first_seen"]), 1),
                "first_seen": info["first_seen"],
                "last_seen": info["last_seen"],
                "episodes": info["episodes"],
                "recurring": info["episodes"] > 1,
                "lifecycle": info["lifecycle"],
                "incident_id": info.get("incident_id"),
                "acknowledged": info.get("acknowledged"),
                "limitations": [f.get("limitations")] if isinstance(f.get("limitations"), str) else (f.get("limitations") or []),
                "model_version": "torqva-anomaly-v2.0",
            }
            active_list.append(enriched)

        # Hysteresis clearing for absent signatures — stopping/coasting NEVER falsely clears a driven anomaly as "recovered"
        stopped = operating_state in ("IDLE_STOPPED", "COASTING_DOWN")
        always_observable = ("FIRMWARE_", "STOP_", "ANOMALY_OVERTEMP", "ANOMALY_RAPID_HEATING", "ANOMALY_IDLE_")
        for sig, info in list(st.sig_state.items()):
            if sig in present_by_sig or not info.get("active"):
                continue
            if stopped and not sig.startswith(always_observable):
                info["lifecycle"] = "inconclusive"
                self._release_driven_incident(mode, sig, dev, sync_incidents)
                continue
            if not assessable and not sig.startswith(always_observable):
                info["lifecycle"] = "inconclusive"                # the detector could not look, so its silence is not a return to normal
                continue
            info["clear_streak"] = info.get("clear_streak", 0) + 1
            if info["clear_streak"] >= CLEARING_OBS:
                info["active"] = False
                info["lifecycle"] = "returned_to_expected_behavior"
                if sync_incidents and hasattr(self.diag, "registry") and not sig.startswith(("FIRMWARE_", "STOP_", "SENSOR_", "NO_SHAFT_RESPONSE")):
                    try:
                        self.diag.registry.cleared(mode, sig, f"{sig} returned within expected behavior for {CLEARING_OBS} consecutive checks", device_id=dev)
                    except Exception:  # noqa: BLE001
                        pass
            else:
                info["lifecycle"] = "improving"

        if stopped and sync_incidents and hasattr(self.diag, "registry"):
            # Incidents restored from disk (or raised before the motor stopped) have no in-memory signature state: release them too.
            try:
                for inc in self.diag.registry.list(mode, open_only=True):
                    sg = str(inc.get("signature") or "")
                    if inc.get("condition_active") and sg.startswith("ANOMALY_") and not sg.startswith(always_observable) and sg not in present_by_sig:
                        self._release_driven_incident(mode, sg, dev, sync_incidents)
            except Exception:  # noqa: BLE001
                pass

        sev_order = {"crit": 0, "warn": 1, "info": 2}
        active_list.sort(key=lambda a: (sev_order.get(a["severity"], 9), -a["persistence_count"], a["title"]))
        return active_list

    def _release_driven_incident(self, mode: str, sig: str, dev: Any, sync_incidents: bool) -> None:
        """The motor is stopped, so a driven-behaviour condition is not currently observed. The incident stays open for review (never resolved)."""
        if not (sync_incidents and hasattr(self.diag, "registry")):
            return
        try:
            self.diag.registry.cleared(mode, sig, "Motor idle: this driven-behaviour check is not assessed while stopped, so the condition is not currently observed", device_id=dev)
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _duration_matching(hist: collections.deque, pred: Callable[[Dict[str, Any]], bool], now: float) -> float:
        items = list(hist)
        if not items:
            return 0.0
        end_t = items[-1]["t"]
        start_t = end_t
        for r in reversed(items):
            if pred(r):
                start_t = r["t"]
            else:
                break
        return max(0.0, end_t - start_t)

    @staticmethod
    def _deviation_heatmap(
        mode: str,
        hist: List[Dict[str, Any]],
        stat_signals: Dict[str, Dict[str, Any]],
        ref_status: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Sensor × time-window robust z-score matrix for interactive heatmap visualization."""
        keys = ("rpm", "current", "voltage", "housing", "power", "accel_variability") if mode == "PHYSICAL" else ("rpm", "current", "voltage", "housing", "power", "vib_rms", "v1x")
        recent = hist[-10:]
        if not recent:
            return {"signals": [], "windows": [], "cells": []}
        ref_summary = ref_status.get("summary") or {}
        use_ref = bool(ref_status.get("comparable") and ref_summary)

        # Precompute per-signal baseline center & scale for heatmap cells
        baselines: Dict[str, Tuple[float, float]] = {}
        for k in keys:
            if use_ref and k in ref_summary and _fin(ref_summary[k].get("mean")):
                mu = float(ref_summary[k]["mean"])
                sc = max(float(ref_summary[k].get("std") or 0.0), ABS_SCALE_FLOOR.get(k, 0.05), REL_SCALE_FLOOR * abs(mu))
                baselines[k] = (mu, sc)
            else:
                s = stat_signals.get(k) or {}
                if _fin(s.get("median")):
                    baselines[k] = (float(s["median"]), max(float(s.get("mad") or 0.0) * 1.4826, float(s.get("std") or 0.0) * 0.5, ABS_SCALE_FLOOR.get(k, 0.05)))

        cells: List[List[Optional[float]]] = []
        sig_meta = []
        for k in keys:
            label, unit = M.LABELS.get(k, (k, ""))
            sig_meta.append({"key": k, "label": label, "unit": unit})
            row_z: List[Optional[float]] = []
            b = baselines.get(k)
            for pt in recent:
                v = pt.get(k)
                if b and _fin(v):
                    z = (float(v) - b[0]) / max(b[1], 1e-6)
                    row_z.append(round(max(-9.9, min(9.9, z)), 2))
                else:
                    row_z.append(None)
            cells.append(row_z)
        windows = [{"t": pt["t"], "label": f"t={pt['t']:.0f}s" if pt["t"] < 1e8 else time.strftime("%H:%M:%S", time.localtime(pt["t"]))} for pt in recent]
        return {"signals": sig_meta, "windows": windows, "cells": cells}

    @staticmethod
    def _reference_comparison(
        mode: str,
        vals: Dict[str, Dict[str, Any]],
        stat_signals: Dict[str, Dict[str, Any]],
        ref_status: Dict[str, Any],
    ) -> List[Dict[str, Any]]:
        if mode == "PHYSICAL":
            base_keys = ["rpm", "current", "voltage", "housing", "power", "accel_variability"]
            for opt_k in ("vib_rms", "vib_dom_freq", "vib_o1", "sound_dbfs", "sound_dom_freq"):
                if (stat_signals.get(opt_k) or {}).get("value") is not None:
                    base_keys.append(opt_k)
            keys: Sequence[str] = base_keys
        else:
            keys = ("rpm", "current", "voltage", "housing", "power", "vib_rms")
        rows = []
        for k in keys:
            s = stat_signals.get(k) or {}
            ref_m = s.get("reference_mean")
            obs_m = s.get("value")
            delta = (obs_m - ref_m) if (_fin(obs_m) and _fin(ref_m)) else None
            rows.append({
                "signal": k,
                "label": s.get("label") or (M.LABELS.get(k) or (k, ""))[0],
                "unit": s.get("unit") or (M.LABELS.get(k) or (k, ""))[1],
                "source": s.get("source") or M.UNAVAILABLE,
                "observed": obs_m,
                "rolling_median": s.get("median"),
                "reference_mean": ref_m,
                "reference_std": s.get("reference_std"),
                "delta": _r(delta, 3),
                "robust_z": s.get("robust_z"),
                "basis": s.get("z_basis"),
            })
        return rows

    @staticmethod
    def _recurrence_summary(st: _ModeState) -> Dict[str, Any]:
        items = []
        for sig, info in st.sig_state.items():
            items.append({
                "id": info["id"],
                "signature": sig,
                "episodes": info.get("episodes", 1),
                "seen_count": info.get("seen_count", 1),
                "active": bool(info.get("active")),
                "lifecycle": info.get("lifecycle"),
                "first_seen": info.get("first_seen"),
                "last_seen": info.get("last_seen"),
                "peak_score": info.get("peak_score"),
            })
        items.sort(key=lambda x: (-int(x["active"]), -x["episodes"], -(x["last_seen"] or 0.0)))
        recurring_count = sum(1 for x in items if x["episodes"] > 1)
        return {"tracked_signatures": len(items), "recurring_count": recurring_count, "items": items[:20]}

    @staticmethod
    def _series_payload(hist: List[Dict[str, Any]], mode: str) -> List[Dict[str, Any]]:
        # Cap series payload to <=100 points and 4-decimal precision to keep /anomaly/state compact.
        if len(hist) > 100:
            step = (len(hist) - 1) / 99.0
            idxs = [round(i * step) for i in range(100)]
            sampled = [hist[i] for i in dict.fromkeys(idxs)]
        else:
            sampled = hist
        out = []
        rnd = lambda v: round(v, 4) if isinstance(v, float) else v
        for r in sampled:
            pt: Dict[str, Any] = {
                "t": r["t"],
                "score": rnd(r.get("score")),
                "threshold": rnd(r.get("threshold")),
                "max_z": rnd(r.get("max_z")),
                "rpm": rnd(r.get("rpm")),
                "current": rnd(r.get("current")),
                "voltage": rnd(r.get("voltage")),
                "housing": rnd(r.get("housing")),
                "power": rnd(r.get("power")),
                "duty": rnd(r.get("duty")),
                "active_count": r.get("active_count", 0),
            }
            if mode == "PHYSICAL":
                for k in ("accel_variability", "vib_rms", "vib_dom_freq", "vib_o1", "sound_dbfs", "sound_dom_freq"):
                    v = r.get(k)
                    if v is not None:
                        pt[k] = rnd(v)
            elif r.get("vib_rms") is not None:
                pt["vib_rms"] = rnd(r.get("vib_rms"))
            out.append(pt)
        return out

    @staticmethod
    def _overall_status(
        mode: str,
        anomalies: List[Dict[str, Any]],
        multivariate: Dict[str, Any],
        ref_status: Dict[str, Any],
        sensor_quality: Dict[str, Any],
        regime: Dict[str, Any],
        op_class: Optional[Dict[str, Any]] = None,
        insufficient: Optional[str] = None,
    ) -> Dict[str, Any]:
        tier = (op_class or {}).get("tier")
        if any(a["severity"] == "crit" for a in anomalies):
            return {"state": "CRITICAL_ANOMALY", "label": "Critical abnormality detected", "tone": "crit", "severity_tier": "CRITICAL"}
        if any(a["severity"] == "warn" for a in anomalies) or multivariate.get("anomalous"):
            return {"state": "ANOMALY_DETECTED", "label": "Abnormal behaviour detected", "tone": "warn", "severity_tier": "WARNING"}
        if anomalies:
            return {"state": "DRIFT_OBSERVED", "label": "Gradual drift trend observed", "tone": "info", "severity_tier": "WARNING" if tier == "WARNING" else "NORMAL"}
        if sensor_quality["critical_missing_count"] > 0 or sensor_quality["stale"]:
            return {"state": "LIMITED_MONITORING", "label": "Limited anomaly coverage", "tone": "warn", "severity_tier": "WARNING"}
        if tier == "CRITICAL":
            return {"state": "CRITICAL_ANOMALY", "label": "Critical protection condition detected", "tone": "crit", "severity_tier": "CRITICAL"}
        if regime.get("operating_state") == "IDLE_STOPPED" and tier in (None, "NORMAL"):
            return {"state": "IDLE_NOT_ASSESSED", "label": "Motor idle: driven behaviour not assessed", "tone": "info", "severity_tier": "NORMAL"}
        if insufficient:
            return {"state": "INSUFFICIENT_EVIDENCE", "label": "Insufficient evidence to assess this run", "tone": "info", "severity_tier": tier or "NORMAL"}
        if ref_status.get("state") in ("NO_REFERENCE", "COLLECTING", "CANDIDATE_PREPARED", "UNDER_EVALUATION", "UNFAMILIAR_OPERATING_CONDITION"):
            return {
                "state": "MONITORING_UNREFERENCED",
                "label": "Rules pass; awaiting healthy reference",
                "tone": "info",
                "severity_tier": tier or "NORMAL",
            }
        if tier == "WARNING":
            return {"state": "WARNING_CONDITION", "label": "Operating condition requires attention", "tone": "warn", "severity_tier": "WARNING"}
        return {"state": "NOMINAL", "label": "No abnormality observed", "tone": "ok", "severity_tier": "NORMAL"}

    @staticmethod
    def _build_summary(
        mode: str,
        overall: Dict[str, Any],
        anomalies: List[Dict[str, Any]],
        multivariate: Dict[str, Any],
        contributions: List[Dict[str, Any]],
        ref_status: Dict[str, Any],
        sensor_quality: Dict[str, Any],
        regime: Dict[str, Any],
        supporting: Sequence[Dict[str, Any]] = (),
        insufficient: Optional[str] = None,
    ) -> Dict[str, Any]:
        extra = f" {len(supporting)} supporting observation(s) are listed for reference; they are not the operational result." if supporting else ""
        if not anomalies and overall["state"] == "INSUFFICIENT_EVIDENCE":
            return {"what": overall["label"], "why": f"{insufficient} No normal or abnormal verdict is given, and no corrective action follows from it.{extra}",
                    "next": "Use a condition inside the validated range for a verdict, or inspect the signals below.", "limitations": sensor_quality.get("limitations", [])}
        if anomalies:
            top = anomalies[0]
            top_contrib = contributions[0] if contributions else None
            what = top["title"]
            why = top["summary"] + (
                f" Highest standardized contributor: {top_contrib['label']} ({top_contrib['z_score']:+.2f}σ)."
                if top_contrib
                else ""
            )
            nxt = (
                "Inspect the affected signals and deviation heatmap below; escalate to Diagnostic Investigation if persistent."
            )
        else:
            what = overall["label"]
            why = (
                f"Active {regime['label'].lower()} telemetry passes Layer A engineering rules and statistical bounds"
                + (" (simulated data)." if mode == "SIMULATION" else f". {ref_status['detail']}")
            )
            if mode == "SIMULATION" and overall["state"] == "NOMINAL":
                why = f"The active simulation detector scores this window below its threshold and no engineering rule is violated (simulated data).{extra}"
            nxt = (
                "Capture and validate a motor-specific healthy reference in Continuous Intelligence to unlock baseline Mahalanobis scoring."
                if mode == "PHYSICAL" and ref_status.get("state") != "ACTIVE"
                else "Monitoring continues passively once per telemetry update."
            )
        return {
            "what": what,
            "why": why,
            "next": nxt,
            "limitations": sensor_quality.get("limitations", []),
        }

    @staticmethod
    def _authority(mode: str, stat_signals: Dict[str, Any], multivariate: Dict[str, Any], *, online: bool, insufficient: Optional[str] = None) -> Dict[str, Any]:
        """Which detector is the operational one in this mode, and whether the statistical signals may be used as evidence by other engines (`signals_operational`).

        PHYSICAL: this engine (Layers A to D) is the only anomaly detector. The C1 hypothesis stack does not run on physical telemetry, so Layer B (rolling median/MAD, EWMA, CUSUM) is not a
        duplicate there; it is part of the product's physical detector.
        SIMULATION: the simulation's C1 detector, which also drives the incident pipeline, gives the verdict, together with the engineering rules. Layers B to D are supporting observations
        (`_sim_operational`): they raise no verdict and no incident. Outside the detector's validated domain, or without a score, the result is insufficient evidence. The Phase 2 research
        candidate (analysis/candidates) never runs here.
        """
        bases: Dict[str, int] = {}
        for sig in (stat_signals or {}).values():
            b = (sig or {}).get("z_basis")
            if b:
                bases[str(b)] = bases.get(str(b), 0) + 1
        c1 = mode == "SIMULATION" and bool(multivariate and multivariate.get("available"))
        if mode == "PHYSICAL":
            what = "In PHYSICAL mode the four detection layers on this page are the only anomaly detector: the simulation detector does not run on physical telemetry."
            detector = "page2_layers_a_to_d"
        else:
            what = ("In Simulation mode the active simulation detector, which also drives the incident pipeline, gives the one operational result, together with the engineering rules. "
                    "The statistical, multisensor and drift layers are supporting observations: they are not independent of that detector, raise no incident and change no verdict. "
                    + ("It has no score for this window, so no verdict is given. " if online and not c1 else "")
                    + "The experimental candidate detector is not promoted and does not run here; its results are in Performance Evaluation.")
            detector = "simulation_c1"
        return {"mode": mode, "online": bool(online), "detector": detector, "verdict": ("insufficient_evidence" if insufficient else "assessed") if online else None,
                "insufficient_reason": insufficient, "signals_operational": mode == "PHYSICAL" or (insufficient is None and (multivariate or {}).get("anomalous") is True), "multivariate_source": ("simulation_c1" if c1 else ("physical_reference" if (multivariate or {}).get("available") else None)),
                "layer_b_bases": bases, "explanation": what, "evidence": "docs/reports/ai-intelligence-v2/REPORT.md section 3.1 (simulation evaluation of the Layer B statistical layer, not physical validation)"}

    def _offline_payload(
        self,
        mode: str,
        now: float,
        st: _ModeState,
        meas: Dict[str, Any],
        ref_status: Dict[str, Any],
        sensor_quality: Dict[str, Any],
        regime: Dict[str, Any],
        corr_keys: Sequence[str],
    ) -> Dict[str, Any]:
        hist_list = list(st.history)
        return {
            "mode": mode,
            "generated_at": now,
            "online": False,
            "device_id": meas.get("device_id") if mode == "PHYSICAL" else None,
            "session_id": self._session_id(mode),
            "operating_context": regime,
            "operating_envelope": operating_envelope_dict(),
            "operating_classification": classify_operating_severity(online=False),
            "overall": {"state": "WAITING_FOR_TELEMETRY", "label": "Waiting for telemetry", "tone": "off", "severity_tier": "UNAVAILABLE"},
            "summary": {
                "what": "Waiting for telemetry",
                "why": meas.get("reason") or ("No fresh physical telemetry available." if mode == "PHYSICAL" else "No simulation scenario is running."),
                "next": (
                    "Connect hardware in Hardware Manager or select a recorded session below for offline historical anomaly analysis."
                    if mode == "PHYSICAL"
                    else "Start a scenario in Scenario Studio or select a recorded simulation session below."
                ),
                "limitations": sensor_quality.get("limitations", []),
            },
            "authority": self._authority(mode, {}, {}, online=False),
            "multivariate": {
                "available": False,
                "method": "Waiting for telemetry",
                "score": None,
                "threshold": None,
                "ratio": None,
                "anomalous": None,
                "status": "WAITING_FOR_TELEMETRY",
                "features_used": [],
                "max_abs_z": None,
                "reason": meas.get("reason") or "No live telemetry",
            },
            "reference": {k: v for k, v in ref_status.items() if k not in ("summary", "page7_model")},
            "reference_model": {k: v for k, v in (ref_status.get("page7_model") or {}).items() if not k.startswith("_")},
            "healthy_reference_gate": {"eligible_for_healthy_learning": False, "reason": "Telemetry is offline"},
            "sensor_quality": sensor_quality,
            "signals": {},
            "contributions": [],
            "anomalies": [],
            "recurrence": self._recurrence_summary(st),
            "deviation_heatmap": {"signals": [], "windows": [], "cells": []},
            "correlation": _correlation_matrix(hist_list[-120:], corr_keys),
            "reference_comparison": [],
            "series": self._series_payload(hist_list[-180:], mode),
            "detector_meta": {
                "architecture": "4-layer hybrid adaptive anomaly detection",
                "model_version": "torqva-anomaly-v2.0",
                "score_definition": "Unavailable while telemetry is offline",
            },
        }

    # ------------------------------------------------------------------ Historical session anomaly analysis (pure read-only)
    def analyze_session(self, mode: str, session_id: str) -> Dict[str, Any]:
        mode = (mode or "").upper()
        if mode not in ("PHYSICAL", "SIMULATION"):
            raise ValueError("mode must be PHYSICAL or SIMULATION")
        session_dir = self._resolve_session_dir(mode, session_id)
        classification = REC.classify_session(session_dir)
        rd = session_dir / "readings.csv"
        if not rd.exists():
            raise FileNotFoundError(f"readings.csv missing for session {session_id}")

        rows = self._read_csv_rows(rd)
        # Filter to clean time base (avoid mixing clock domains)
        clocks = [r for r in rows if _fin(r.get("t"))]
        abs_rows = [r for r in clocks if r["t"] >= REC.ABSOLUTE_TIME]
        rel_rows = [r for r in clocks if r["t"] < REC.ABSOLUTE_TIME]
        time_base_warning = None
        if abs_rows and rel_rows:
            time_base_warning = f"Session mixes {len(rel_rows)} relative-clock rows with {len(abs_rows)} Unix-time rows; only the primary segment is analyzed."
            clean_rows = rel_rows if len(rel_rows) >= len(abs_rows) else abs_rows
        else:
            clean_rows = clocks

        if not clean_rows:
            return {
                "mode": mode,
                "session_id": session_id,
                "classification": classification,
                "samples": 0,
                "duration_s": 0.0,
                "time_base_warning": time_base_warning,
                "anomalies": [],
                "signals": {},
                "correlation": {"signals": [], "matrix": [], "counts": [], "window_samples": 0, "notes": ["No valid rows"]},
                "deviation_heatmap": {"signals": [], "windows": [], "cells": []},
                "series": [],
                "summary": {"what": "Empty recording", "why": "No numeric rows found in readings.csv"},
            }

        # Downsample very dense recordings to ~1 Hz for clean windowing & fast statistical scoring
        sampled: List[Dict[str, Any]] = []
        last_bucket = None
        for r in clean_rows:
            b = int(round(r["t"]))
            if b != last_bucket:
                sampled.append(r)
                last_bucket = b

        temp_state = _ModeState()
        hist_findings: Dict[str, Dict[str, Any]] = {}
        limits = _safe_limits()
        corr_keys = CORR_SIGNALS_PHYS if mode == "PHYSICAL" else CORR_SIGNALS_SIM
        t0 = sampled[0]["t"]
        series_out: List[Dict[str, Any]] = []

        # Track summary across the recorded trajectory
        latest_sigs: Dict[str, Dict[str, Any]] = {}
        for idx, pt in enumerate(sampled):
            rel_t = pt["t"] - t0
            regime = _classify_regime(pt.get("rpm"), pt.get("duty"), 0.0 if idx < 5 else 10.0, True)
            # Build measurement dict matching normalize interface
            vals = {}
            src_tag = M.SIMULATED if mode == "SIMULATION" else M.MEASURED
            for k in ("rpm", "current", "voltage", "housing", "power", "vib_rms", "duty", "sound_dbfs", "sound_dom_freq"):
                v = pt.get(k)
                label, unit = M.LABELS.get(k, (k, ""))
                if _fin(v):
                    vals[k] = {"key": k, "label": label, "unit": unit, "source": M.COMMANDED if k == "duty" else src_tag, "value": float(v), "measured_at": pt["t"]}
                elif k not in ("sound_dbfs", "sound_dom_freq"):
                    vals[k] = {"key": k, "label": label, "unit": unit, "source": M.UNAVAILABLE, "value": None}
            hist_list = list(temp_state.history)
            a_hits = self._layer_a_rules(mode, temp_state, {"firmware": {}, "stop_reason": None}, vals, regime, limits, pt["t"])
            latest_sigs, b_hits = self._layer_b_stats(mode, temp_state, vals, hist_list, regime, {"comparable": False, "state": "NO_REFERENCE"}, True, pt["t"])
            d_hits = self._layer_d_gradual(mode, hist_list, latest_sigs, regime, {"comparable": False}, pt["t"])
            combined = a_hits + b_hits + d_hits
            max_z = max((abs(s["robust_z"]) for s in latest_sigs.values() if s.get("robust_z") is not None), default=None)
            row_store = {
                "t": pt["t"],
                "rel_t": round(rel_t, 2),
                "regime": regime["regime_key"],
                **{k: pt.get(k) for k in ("rpm", "current", "voltage", "housing", "power", "vib_rms", "duty", "sound_dbfs", "sound_dom_freq")},
                "score": pt.get("score") if _fin(pt.get("score")) else (_r(max_z, 2)),
                "threshold": 3.5 if not _fin(pt.get("score")) else None,
                "max_z": _r(max_z, 2),
                "active_count": len(combined),
            }
            temp_state.history.append(row_store)
            series_out.append({k: row_store.get(k) for k in ("t", "rel_t", "rpm", "current", "voltage", "housing", "power", "vib_rms", "duty", "sound_dbfs", "sound_dom_freq", "score", "threshold", "max_z", "active_count")})
            for h in combined:
                sig = h["signature"]
                cur = hist_findings.get(sig)
                if cur is None:
                    hist_findings[sig] = {**h, "occurrences": 1, "first_t": round(rel_t, 1), "last_t": round(rel_t, 1)}
                else:
                    cur["occurrences"] += 1
                    cur["last_t"] = round(rel_t, 1)

        findings_list = sorted(hist_findings.values(), key=lambda x: (-x["occurrences"], x["first_t"]))
        if len(series_out) > 240:
            step = max(1, len(series_out) // 240)
            series_out = series_out[::step]
        return {
            "mode": mode,
            "session_id": session_id,
            "classification": classification,
            "provenance_trust": (
                "VERIFIED_PHYSICAL"
                if classification["class"] == "VERIFIED_PHYSICAL"
                else ("SIMULATED" if classification["class"] == "SIMULATION" else classification["class"])
            ),
            "samples": len(clean_rows),
            "sampled_1hz": len(sampled),
            "duration_s": round(max(0.0, sampled[-1]["t"] - sampled[0]["t"]), 1),
            "time_base_warning": time_base_warning,
            "anomalies": findings_list,
            "signals": latest_sigs,
            "correlation": _correlation_matrix(list(temp_state.history), corr_keys),
            "deviation_heatmap": self._deviation_heatmap(mode, list(temp_state.history), latest_sigs, {"comparable": False}),
            "series": series_out,
            "summary": {
                "what": f"{len(findings_list)} anomaly signature(s) across {len(sampled)} s" if findings_list else "No anomaly signature triggered in recorded run",
                "why": f"Classified {classification['class']} ({classification.get('reason', 'see manifest')}).",
            },
        }

    def _resolve_session_dir(self, mode: str, session_id: str) -> Path:
        from torqva.telemetry.recording_workspace import validate_session_id      # also rejects drive-relative ids such as "D:x"
        if not validate_session_id(session_id):
            raise ValueError("Invalid session_id")
        # Delegate lookup to DiagnosticsService.sessions_dir and known project session directories safely
        roots = []
        if getattr(self.diag, "sessions_dir", None):
            roots.append(Path(self.diag.sessions_dir))
        repo_root = Path(__file__).resolve().parents[3]
        roots.extend([repo_root / "backend" / "sessions", repo_root / "sessions"])
        for root in roots:
            cand = root / session_id
            if cand.is_dir() and (cand / "readings.csv").exists():
                cls = REC.classify_session(cand)
                cls_mode = "SIMULATION" if cls["class"] == "SIMULATION" else ("PHYSICAL" if cls["class"] in ("VERIFIED_PHYSICAL", "PHYSICAL_UNVERIFIED", "TEST_GENERATED_PHYSICAL") else None)
                if cls_mode and cls_mode != mode:
                    raise ValueError(f"Session {session_id} belongs to {cls_mode}, not {mode}")
                return cand
        raise FileNotFoundError(f"Session {session_id} not found")

    @staticmethod
    def _read_csv_rows(path: Path) -> List[Dict[str, Optional[float]]]:
        rows: List[Dict[str, Optional[float]]] = []
        col_map = {
            "time_s": "t",
            "rpm[rpm]": "rpm",
            "rpm": "rpm",
            "current[A]": "current",
            "current": "current",
            "voltage[V]": "voltage",
            "voltage": "voltage",
            "power[W]": "power",
            "power": "power",
            "housing_temp[C]": "housing",
            "housing": "housing",
            "duty[%]": "duty",
            "duty": "duty",
            "vib_rms[g]": "vib_rms",
            "vib_rms": "vib_rms",
            "sound_dbfs[dBFS]": "sound_dbfs",
            "sound_rms": "sound_rms",
            "sound_dom_freq[Hz]": "sound_dom_freq",
            "sound_centroid[Hz]": "sound_centroid",
            "score": "score",
        }
        valid_cols = {
            "rpm": "rpm_valid", "current": "current_valid", "voltage": "voltage_valid",
            "housing": "housing_temp_valid", "vib_rms": "vib_rms_valid", "duty": "duty_valid",
            "sound_dbfs": "sound_valid", "sound_rms": "sound_valid",
            "sound_dom_freq": "sound_valid", "sound_centroid": "sound_valid",
        }
        with open(path, newline="", encoding="utf-8", errors="ignore") as fh:
            reader = csv.DictReader(fh)
            for raw in reader:
                item: Dict[str, Optional[float]] = {}
                for src_k, dst_k in col_map.items():
                    if src_k in raw and raw[src_k] != "":
                        try:
                            v = float(raw[src_k])
                            if math.isfinite(v):
                                vcol = valid_cols.get(dst_k)
                                if vcol and vcol in raw and raw[vcol] in ("0", "false", "False"):
                                    item[dst_k] = None
                                else:
                                    item[dst_k] = v
                        except (ValueError, TypeError):
                            pass
                if _fin(item.get("t")):
                    rows.append(item)
        return rows
