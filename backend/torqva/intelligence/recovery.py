"""Recovery Verification engine (Page 6 — Evidence-Based Corrective Effectiveness).

Authoritative owner for Page 6 (`#/recovery`) in both PHYSICAL and SIMULATION modes:
- Consumes Page 1 measurements, history windows, reference registry, and shared IncidentRegistry.
- Consumes Page 2 anomaly states, persistence, and recurrence memory without re-implementing detectors.
- Consumes Page 3 forecast outputs and Page 4 `page4-whatif-contract-v1` / `page6-intervention-contract-v1`.
- Consumes Page 5 immutable `page6-investigation-outcome-v1` snapshots (`HO-{MODE}-{seq}`) without overwriting them.
- Reuses `torqva.analysis.recovery` C5 outcomes in SIMULATION mode without fabricating physical results.
- Evaluates pre/post windows, operating-condition comparability, three-way healthy reference gaps,
  fault-specific recovery criteria, autocorrelation-aware stability, immediate/sustained/long-term
  progress, recurrence, and `page7-recovery-learning-evidence-v1` handovers.
- Passive-by-construction in PHYSICAL mode: zero device commands or motor actuations.
"""
from __future__ import annotations

import copy
import csv
import hashlib
import io
import json
import math
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from torqva.intelligence.snapshots import clone, write_json_atomic
from torqva.intelligence import measurements as M
from torqva.telemetry.device_state import (
    NOMINAL_RPM_MAX,
    OVERSPEED_PROTECT_RPM,
    classify_operating_severity,
    operating_envelope_dict,
)

ENGINE_VERSION = "page6-rec-v2"
POLICY_VERSION = "torqva-rec-policy-v2"
CONTRACT_PAGE4_IN = "page6-intervention-contract-v1"
CONTRACT_PAGE5_IN = "page6-investigation-outcome-v1"
CONTRACT_PAGE7_OUT = "page7-recovery-learning-evidence-v1"

MIN_REFRESH_GAP_S = 2.0
MAX_RECORDS_PER_MODE = 80
MAX_REVISIONS_PER_MODE = 160
MAX_EVENTS_PER_MODE = 160

VERDICTS = (
    "WAITING_FOR_INTERVENTION",
    "WAITING_FOR_POST_EVIDENCE",
    "MONITORING",
    "EARLY_IMPROVEMENT",
    "IMPROVED",
    "PARTIAL_RECOVERY",
    "RECOVERED",
    "NOT_RECOVERED",
    "DETERIORATED",
    "RECURRING",
    "INCONCLUSIVE",
    "MONITORING_INTERRUPTED",
    "NOT_COMPARABLE",
    "INSUFFICIENT_EVIDENCE",
)

COMPARABILITY_CLASSES = (
    "COMPARABLE",
    "COMPARABLE_WITH_LIMITATIONS",
    "DIFFERENT_OPERATING_CONDITION",
    "INSUFFICIENT_OPERATING_CONTEXT",
    "INVALID_MEASUREMENT_WINDOW",
    "NOT_COMPARABLE",
)

CRITERION_STATUSES = (
    "PASSED",
    "FAILED",
    "MONITORING",
    "UNAVAILABLE",
    "NOT_APPLICABLE",
    "INCONCLUSIVE",
)

LEARNING_SUITABILITY = (
    "unverified_observation",
    "operator_reported_outcome",
    "simulation_outcome",
    "verified_symptom_improvement",
    "verified_intervention_effectiveness",
    "candidate_healthy_reference_evidence",
    "confirmed_fault_evidence",
    "failed_intervention_evidence",
    "partial_recovery_evidence",
    "recurrence_evidence",
    "not_suitable_for_learning",
)

HEALTHY_NOMINAL = {"rpm": 1800.0, "current": 1.0, "voltage": 24.0, "housing": 32.0, "duty": 50.0, "vib_rms": 0.04, "accel_variability": 0.03}
PRACTICAL_TOLERANCES = {"rpm": 45.0, "current": 0.25, "voltage": 0.6, "housing": 1.5, "power": 5.0, "vib_rms": 0.02, "vib_o1": 0.02, "accel_variability": 0.02, "sound_dbfs": 3.0}

# Explicitly documented configurable provisional policies (distinct from multi-session empirically validated standards)
WINDOW_POLICY = {
    "policy_status": "configurable_provisional_policy",
    "settle_activation_span_s": 22.0,
    "settle_cut_by_category_s": {
        "communication_or_sensor": 0.0,
        "electrical_or_speed": 8.0,
        "thermal_lag_provisional": 10.0,
    },
    "sustained_min_s": {
        "electrical": 20.0,
        "speed": 20.0,
        "motion": 20.0,
        "voltage": 15.0,
        "thermal_provisional": 45.0,
        "thermal_full_empirical_target_s": 120.0,
        "comm_restoration": 15.0,
    },
    "long_term_min_sessions": 2,
    "long_term_single_session_s": 180.0,
    "demand_shift_pp": 15.0,
    "demand_shift_rel_pct": 20.0,
    "voltage_shift_v": 2.5,
    "flatline_min_samples": 15,
    "flatline_min_span_s": 15.0,
}


class RecoveryError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _now() -> float:
    return time.time()


def _fin(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _r(x: Any, d: int = 3) -> Optional[float]:
    return round(float(x), d) if _fin(x) else None


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(v)))


def _sig_digest(obj: Any) -> str:
    raw = json.dumps(obj, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _sig_label(sk: str) -> str:
    lbl = M.LABELS.get(sk, sk)
    return str(lbl[0]) if isinstance(lbl, (tuple, list)) and lbl else str(lbl)


def _percentile(sorted_xs: Sequence[float], q: float) -> Optional[float]:
    if not sorted_xs:
        return None
    if len(sorted_xs) == 1:
        return float(sorted_xs[0])
    pos = _clamp(q, 0.0, 1.0) * (len(sorted_xs) - 1)
    lo = int(math.floor(pos))
    hi = min(len(sorted_xs) - 1, lo + 1)
    frac = pos - lo
    return float(sorted_xs[lo]) * (1.0 - frac) + float(sorted_xs[hi]) * frac


def _lag1_autocorr(xs: Sequence[float]) -> float:
    n = len(xs)
    if n < 5:
        return 0.0
    m = sum(xs) / n
    num = sum((xs[i] - m) * (xs[i - 1] - m) for i in range(1, n))
    den = sum((x - m) ** 2 for x in xs)
    if den <= 1e-12:
        return 0.0
    return _clamp(num / den, -0.95, 0.95)


def _signal_stats(rows: Sequence[Tuple[float, float]]) -> Optional[Dict[str, Any]]:
    """Robust time-series aware statistics on valid (t, value) pairs with irregular-dt, duplicate-ts & flatline guards."""
    raw_pts = [(float(t), float(v)) for t, v in rows if _fin(t) and _fin(v)]
    if not raw_pts:
        return None
    raw_pts.sort(key=lambda p: p[0])
    # Deduplicate identical timestamps (keeping latest observation) while tracking duplicate ratio
    pts: List[Tuple[float, float]] = []
    for t, v in raw_pts:
        if pts and abs(t - pts[-1][0]) < 1e-6:
            pts[-1] = (t, v)
        else:
            pts.append((t, v))
    dup_frac = (len(raw_pts) - len(pts)) / max(1, len(raw_pts))
    n = len(pts)
    ts = [p[0] for p in pts]
    xs = [p[1] for p in pts]
    s_xs = sorted(xs)
    mean = sum(xs) / n
    med = _percentile(s_xs, 0.5)
    q25 = _percentile(s_xs, 0.25)
    q75 = _percentile(s_xs, 0.75)
    iqr = (q75 - q25) if (q75 is not None and q25 is not None) else 0.0
    var = sum((x - mean) ** 2 for x in xs) / n
    std = math.sqrt(max(0.0, var))
    mad = _percentile(sorted(abs(x - med) for x in xs), 0.5) if med is not None else 0.0
    scaled_mad = (mad * 1.4826) if mad is not None else 0.0
    span_s = max(0.0, ts[-1] - ts[0]) if n > 1 else 0.0
    cv_pct = (100.0 * std / abs(mean)) if abs(mean) > 1e-6 else None

    dts = [ts[i] - ts[i - 1] for i in range(1, n) if ts[i] > ts[i - 1]]
    med_dt = _percentile(sorted(dts), 0.5) if dts else None
    max_gap = max(dts) if dts else 0.0
    dt_mean = (sum(dts) / len(dts)) if dts else None
    dt_cv = (math.sqrt(sum((d - dt_mean) ** 2 for d in dts) / len(dts)) / dt_mean) if (dt_mean and dt_mean > 1e-6 and len(dts) >= 3) else 0.0
    eff_hz = (1.0 / med_dt) if (med_dt and med_dt > 1e-6) else None

    r1 = _lag1_autocorr(xs)
    # Bartlett-like effective sample size adjustment: negative r1 never inflates n_eff beyond n
    n_eff = max(1.0, min(float(n), n * (1.0 - max(0.0, r1)) / (1.0 + max(0.0, r1))))
    se_eff = (std / math.sqrt(n_eff)) if n_eff > 0.0 else std
    ci95_hw = 1.96 * se_eff

    diffs = [abs(xs[i] - xs[i - 1]) for i in range(1, n) if abs(xs[i] - xs[i - 1]) > 1e-9]
    res_step = min(diffs) if diffs else 0.0
    flatlined = bool(n >= WINDOW_POLICY["flatline_min_samples"] and span_s >= WINDOW_POLICY["flatline_min_span_s"] and std <= 1e-9)

    slope_per_min = None
    if n >= 4 and span_s >= 2.0:
        t0 = ts[0]
        rel_t = [(t - t0) / 60.0 for t in ts]
        tm = sum(rel_t) / n
        den_t = sum((t - tm) ** 2 for t in rel_t)
        if den_t > 1e-9:
            slope_per_min = sum((t - tm) * (x - mean) for t, x in zip(rel_t, xs)) / den_t

    return {
        "n": n,
        "n_eff": round(n_eff, 2),
        "span_s": round(span_s, 2),
        "t_start": round(ts[0], 3),
        "t_end": round(ts[-1], 3),
        "mean": round(mean, 4),
        "median": round(med, 4) if med is not None else None,
        "std": round(std, 4),
        "mad": round(scaled_mad, 4),
        "iqr": round(iqr, 4),
        "min": round(s_xs[0], 4),
        "max": round(s_xs[-1], 4),
        "q25": round(q25, 4) if q25 is not None else None,
        "q75": round(q75, 4) if q75 is not None else None,
        "cv_pct": round(cv_pct, 2) if cv_pct is not None else None,
        "lag1_r": round(r1, 3),
        "se_eff": round(se_eff, 4),
        "ci95_halfwidth": round(ci95_hw, 4),
        "slope_per_min": round(slope_per_min, 4) if slope_per_min is not None else None,
        "median_dt_s": round(med_dt, 3) if med_dt is not None else None,
        "max_gap_s": round(max_gap, 2),
        "dt_cv": round(dt_cv, 3),
        "effective_hz": round(eff_hz, 2) if eff_hz is not None else None,
        "duplicate_ts_frac": round(dup_frac, 3),
        "resolution_step_min": round(res_step, 5),
        "flatlined": flatlined,
    }


def _extract_series(rows: Sequence[Dict[str, Any]], key: str) -> List[Tuple[float, float]]:
    out: List[Tuple[float, float]] = []
    for r in rows:
        t = r.get("t")
        v = r.get(key)
        if key == "accel_variability" and v is None and _fin(r.get("accel_var")):
            v = r.get("accel_var")
        if _fin(t) and _fin(v):
            out.append((float(t), float(v)))
    return out


_EDGE_STATE_BY_CODE: Dict[int, str] = {
    0: "UNAVAILABLE",
    1: "NOT_RUNNING",
    2: "NORMAL",
    3: "SUSPECT",
    4: "ANOMALY",
}
_EDGE_VALID_STATES = frozenset(_EDGE_STATE_BY_CODE.values())
_EDGE_BAD_QUALITIES = frozenset({"NO_SIGNAL", "CLIPPED", "NO_SPEED_CONTEXT", "BAD_FEATURES"})


def _edge_recovery_comparison_safe(
    before: Optional[float],
    after: Optional[float],
    after_state: str,
    same_regime: bool,
) -> Dict[str, Any]:
    """Call `torqva.edge_ai.evidence.recovery_comparison` when available, failing soft cleanly."""
    try:
        from torqva.edge_ai.evidence import recovery_comparison as _rc
        return _rc(before, after, after_state, same_regime)
    except Exception:  # noqa: BLE001
        if after_state in ("NOT_RUNNING", "UNAVAILABLE"):
            return {"verdict": "not_assessable", "reason": "the after-action result is a stopped motor or an unusable input; that is not recovery"}
        if not same_regime or before is None or after is None:
            return {"verdict": "not_comparable", "reason": "before and after were not measured under compatible speed regimes"}
        return {"verdict": "lower" if after < before * 0.8 else ("higher" if after > before * 1.2 else "similar"), "before": before, "after": after}


def _normalize_edge_row(row: Any) -> Optional[Dict[str, Any]]:
    """Normalize an Edge Neural history entry from DeviceModel, EdgeAiService, or measurements."""
    if not isinstance(row, dict):
        return None
    t = row.get("t")
    if not _fin(t):
        for tk in ("sim_t", "received_unix", "edge_window_timestamp"):
            if _fin(row.get(tk)):
                t = row.get(tk)
                break
        else:
            return None

    raw_state = row.get("state_code")
    if raw_state is None:
        raw_state = row.get("edge_state_code")
    if raw_state is None:
        raw_state = row.get("state")
    if raw_state is None:
        raw_state = row.get("edge_anomaly_state")

    if isinstance(raw_state, int) and not isinstance(raw_state, bool):
        state = _EDGE_STATE_BY_CODE.get(raw_state, "UNAVAILABLE")
    elif isinstance(raw_state, str):
        cand = raw_state.strip().upper()
        state = cand if cand in _EDGE_VALID_STATES else "UNAVAILABLE"
    else:
        state = "UNAVAILABLE"

    qual = row.get("quality")
    if qual is None:
        qual = row.get("edge_input_quality")
    if qual is None:
        qual = row.get("quality_code")

    if qual in ("MOTOR_STOPPED", 4) or row.get("motor_stopped") is True:
        state = "NOT_RUNNING"
    elif (isinstance(qual, str) and qual.strip().upper() in _EDGE_BAD_QUALITIES) or qual in (1, 2, 3, 5) or row.get("mic_invalid") is True or row.get("valid") is False:
        state = "UNAVAILABLE"

    raw_score = row.get("score") if row.get("score") is not None else row.get("edge_anomaly_score")
    score = float(raw_score) if (_fin(raw_score) and state in ("NORMAL", "SUSPECT", "ANOMALY")) else None
    raw_rpm = row.get("rpm") if row.get("rpm") is not None else row.get("edge_rpm")
    rpm = float(raw_rpm) if _fin(raw_rpm) else None
    raw_thr = row.get("threshold") if row.get("threshold") is not None else row.get("edge_anomaly_threshold")
    threshold = float(raw_thr) if _fin(raw_thr) else None

    return {
        "t": float(t),
        "score": score,
        "state": state,
        "rpm": rpm,
        "threshold": threshold,
        "quality": str(qual) if qual is not None else None,
    }


class _ModeRecStore:
    def __init__(self) -> None:
        self.records: List[Dict[str, Any]] = []
        self.revisions: List[Dict[str, Any]] = []
        self.events: List[Dict[str, Any]] = []
        self.handovers_p7: Dict[str, Dict[str, Any]] = {}
        self.pre_snapshots: Dict[str, Dict[str, Any]] = {}
        self.intervention_sessions: Dict[str, List[str]] = {}
        self.seen_p7_fingerprints: Dict[str, str] = {}
        self.selected_record_id: Optional[str] = None
        self.selected_intervention_id: Optional[str] = None
        self.last_digest: Optional[str] = None
        self.last_session_id: Optional[str] = None
        self.last_eval_wall: float = 0.0
        self.rec_seq: int = 0
        self.rev_seq: int = 0
        self.ho_seq: int = 0
        self.cache_key: Optional[Any] = None
        self.cache_value: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "records": self.records[-MAX_RECORDS_PER_MODE:],
            "revisions": self.revisions[-MAX_REVISIONS_PER_MODE:],
            "events": self.events[-MAX_EVENTS_PER_MODE:],
            "handovers_p7": dict(list(self.handovers_p7.items())[-MAX_RECORDS_PER_MODE:]),
            "pre_snapshots": dict(list(self.pre_snapshots.items())[-MAX_RECORDS_PER_MODE:]),
            "intervention_sessions": dict(list(self.intervention_sessions.items())[-MAX_RECORDS_PER_MODE:]),
            "seen_p7_fingerprints": dict(list(self.seen_p7_fingerprints.items())[-MAX_RECORDS_PER_MODE:]),
            "selected_record_id": self.selected_record_id,
            "selected_intervention_id": self.selected_intervention_id,
            "last_digest": self.last_digest,
            "last_session_id": self.last_session_id,
            "rec_seq": self.rec_seq,
            "rev_seq": self.rev_seq,
            "ho_seq": self.ho_seq,
        }


class RecoveryVerificationEngine:
    """Authoritative Page 6 — Recovery Verification Engine."""

    def __init__(self, diag: Any, wall: Callable[[], float] = _now, store_path: Optional[Path] = None):
        self.diag = diag
        self.wall = wall
        self._mu = threading.RLock()
        self._modes: Dict[str, _ModeRecStore] = {"PHYSICAL": _ModeRecStore(), "SIMULATION": _ModeRecStore()}
        self._idempotency: Dict[str, Dict[str, Any]] = {}

        env_p = os.environ.get("TORQVA_RECOVERY_FILE")
        if store_path is not None:
            self.store_path: Optional[Path] = Path(store_path)
        elif env_p:
            self.store_path = Path(env_p)
        elif "PYTEST_CURRENT_TEST" not in os.environ:
            self.store_path = Path(__file__).resolve().parents[2] / "data" / "recovery_verifications.json"
        else:
            self.store_path = None
        self._load()

    # ------------------------------------------------------------------ Persistence & Helpers
    def _load(self) -> None:
        if self.store_path is None or not self.store_path.exists():
            return
        try:
            raw = json.loads(self.store_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            try:
                self.store_path.replace(self.store_path.with_suffix(".corrupt"))
            except OSError:
                pass
            return
        if not isinstance(raw, dict):
            return
        for m in ("PHYSICAL", "SIMULATION"):
            md = (raw.get("modes") or {}).get(m) or {}
            st = self._modes[m]
            st.records = list(md.get("records") or [])[-MAX_RECORDS_PER_MODE:]
            st.revisions = list(md.get("revisions") or [])[-MAX_REVISIONS_PER_MODE:]
            st.events = list(md.get("events") or [])[-MAX_EVENTS_PER_MODE:]
            if isinstance(md.get("handovers_p7"), dict):
                st.handovers_p7 = dict(md["handovers_p7"])
            if isinstance(md.get("pre_snapshots"), dict):
                st.pre_snapshots = dict(md["pre_snapshots"])
            if isinstance(md.get("intervention_sessions"), dict):
                st.intervention_sessions = {k: list(v) for k, v in md["intervention_sessions"].items() if isinstance(v, list)}
            if isinstance(md.get("seen_p7_fingerprints"), dict):
                st.seen_p7_fingerprints = dict(md["seen_p7_fingerprints"])
            st.selected_record_id = md.get("selected_record_id")
            st.selected_intervention_id = md.get("selected_intervention_id")
            st.last_digest = md.get("last_digest")
            st.last_session_id = md.get("last_session_id")
            st.rec_seq = int(md.get("rec_seq") or len(st.records))
            st.rev_seq = int(md.get("rev_seq") or len(st.revisions))
            st.ho_seq = int(md.get("ho_seq") or len(st.handovers_p7))

    def _flush(self) -> None:
        if self.store_path is None:
            return
        try:
            self.store_path.parent.mkdir(parents=True, exist_ok=True)
            data = {"schema_version": ENGINE_VERSION, "policy_version": POLICY_VERSION, "saved_at": self.wall(), "modes": {m: s.to_dict() for m, s in self._modes.items()}}
            write_json_atomic(self.store_path, data, prefix="torqva_rec6_")
        except OSError:
            pass

    @staticmethod
    def _mode(mode: str) -> str:
        m = str(mode or "PHYSICAL").strip().upper()
        if m not in ("PHYSICAL", "SIMULATION"):
            raise RecoveryError(400, "BAD_MODE", f"Unsupported mode '{mode}'")
        return m

    def _session_id(self, mode: str) -> Optional[str]:
        if mode == "SIMULATION":
            o = getattr(getattr(self.diag, "service", None), "orch", None)
            return getattr(o, "session", None) if o is not None else None
        try:
            svc = getattr(self.diag, "service", None)
            rec = getattr(svc, "recorder", None) if svc is not None else None
            if rec is not None and hasattr(rec, "get_status"):
                sr = rec.get_status() or {}
                if sr.get("active") and str(sr.get("mode") or "").upper() == "PHYSICAL" and sr.get("session_id"):
                    return str(sr["session_id"])
            return "physical-live"
        except Exception:  # noqa: BLE001
            return "physical-live"

    def _add_event(
        self,
        st: _ModeRecStore,
        mode: str,
        kind: str,
        summary: str,
        *,
        rec_id: Optional[str] = None,
        int_id: Optional[str] = None,
        inc_id: Optional[str] = None,
        actor: str = "system",
    ) -> None:
        st.events.append({
            "at": self.wall(),
            "mode": mode,
            "kind": kind,
            "summary": summary,
            "recovery_id": rec_id,
            "intervention_id": int_id,
            "incident_id": inc_id,
            "actor": actor,
        })
        del st.events[:-MAX_EVENTS_PER_MODE]

    # ------------------------------------------------------------------ Shared Data Gathering (No Device Writes)
    def _read_upstream(self, mode: str, *, include_heavy: bool = True) -> Dict[str, Any]:
        meas = self.diag.measurements(mode)
        anom = self.diag.anomaly.state(mode) if hasattr(self.diag, "anomaly") else {}
        open_incs = self.diag.registry.list(mode, open_only=True, limit=40) if hasattr(self.diag, "registry") else []
        all_incs = self.diag.registry.list(mode, open_only=False, limit=60) if hasattr(self.diag, "registry") else []
        if include_heavy:
            pred = self.diag.prediction.state(mode, horizon_s=60) if hasattr(self.diag, "prediction") else {}
            rec_state = self.diag.recommendation.state(mode) if hasattr(self.diag, "recommendation") else {}
            inv_state = self.diag.investigation.state(mode) if hasattr(self.diag, "investigation") else {}
        else:
            pred = {}
            rec_state = {}
            inv_state = {}
        snap = self.diag.snapshot() if (mode == "PHYSICAL" and hasattr(self.diag, "snapshot")) else {}
        return {
            "op_class": (snap.get("operating_classification") if isinstance(snap, dict) else None) or None,
            "meas": meas,
            "anom": anom,
            "pred": pred,
            "rec_state": rec_state,
            "inv_state": inv_state,
            "open_incs": open_incs,
            "all_incs": all_incs,
        }

    @staticmethod
    def _slim_history_record(r: Dict[str, Any]) -> Dict[str, Any]:
        """Keep summary fields for state()['history'] without duplicating large per-signal nested arrays."""
        comp = r.get("comparability") or {}
        return {
            "recovery_id": r.get("recovery_id"),
            "record_version": r.get("record_version"),
            "parent_recovery_id": r.get("parent_recovery_id"),
            "is_custom_exploratory": r.get("is_custom_exploratory"),
            "exploratory_label": r.get("exploratory_label"),
            "mode": r.get("mode"),
            "intervention_id": r.get("intervention_id"),
            "recommendation_id": r.get("recommendation_id"),
            "investigation_id": r.get("investigation_id"),
            "investigation_snapshot_id": r.get("investigation_snapshot_id"),
            "incident_id": r.get("incident_id"),
            "device_id": r.get("device_id"),
            "session_id": r.get("session_id"),
            "action_description": r.get("action_description"),
            "execution_state": r.get("execution_state"),
            "execution_provenance": r.get("execution_provenance"),
            "actual_intervention_at": r.get("actual_intervention_at"),
            "pre_window": r.get("pre_window"),
            "post_window": r.get("post_window"),
            "post_coverage_s": r.get("post_coverage_s"),
            "post_n_samples": r.get("post_n_samples"),
            "post_n_eff": r.get("post_n_eff"),
            "healthy_reference_version": r.get("healthy_reference_version"),
            "policy_version": r.get("policy_version"),
            "verification_method": r.get("verification_method"),
            "stopped_motor_guard": r.get("stopped_motor_guard"),
            "attribution_scope": r.get("attribution_scope"),
            "comparability": {"classification": comp.get("classification"), "comparable": comp.get("comparable")},
            "verdict": r.get("verdict"),
            "verdict_reason": r.get("verdict_reason"),
            "evidence_digest": r.get("evidence_digest"),
            "created_at": r.get("created_at"),
            "evaluated_at": r.get("evaluated_at"),
        }

    @staticmethod
    def _compact_series(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for r in rows:
            out.append({k: (round(v, 4) if isinstance(v, float) and k != "t" else v) for k, v in r.items() if v is not None})
        return out

    def _window_rows(self, mode: str) -> List[Dict[str, Any]]:
        """Read normalized historical telemetry rows from the authoritative buffer (PHYSICAL) or simulator."""
        if mode == "PHYSICAL":
            hist, acc = self.diag._history() if hasattr(self.diag, "_history") else ([], [])
            acc_map: Dict[int, List[float]] = {}
            for ts, mag in (acc or []):
                if _fin(ts) and _fin(mag):
                    acc_map.setdefault(int(ts), []).append(float(mag))
            model = getattr(self.diag._bridge(), "model", None) if hasattr(self.diag, "_bridge") else getattr(getattr(self.diag, "service", None), "bridge", None)
            if hasattr(model, "model"):
                model = getattr(model, "model", None)
            vib_map: Dict[int, Dict[str, float]] = {}
            for vh in (getattr(model, "vib_history", None) or ()):
                vt = vh.get("t") if isinstance(vh, dict) else None
                if not _fin(vt):
                    continue
                bucket = vib_map.setdefault(int(vt), {})
                if _fin(vh.get("vib_rms")):
                    bucket["vib_rms"] = float(vh["vib_rms"])
                if _fin(vh.get("vib_o1")):
                    bucket["vib_o1"] = float(vh["vib_o1"])
            aud_map: Dict[int, Dict[str, float]] = {}
            for ah in (getattr(model, "audio_history", None) or ()):
                at = ah.get("t") if isinstance(ah, dict) else None
                if not _fin(at):
                    continue
                bucket = aud_map.setdefault(int(at), {})
                if _fin(ah.get("sound_dbfs")):
                    bucket["sound_dbfs"] = float(ah["sound_dbfs"])
                if _fin(ah.get("sound_dom_freq")):
                    bucket["sound_dom_freq"] = float(ah["sound_dom_freq"])
            rows: List[Dict[str, Any]] = []
            for idx, r in enumerate(hist or []):
                ts = r.get("t") if _fin(r.get("t")) else (r.get("received_unix") if _fin(r.get("received_unix")) else None)
                if ts is None:
                    continue
                cur = r.get("current")
                volt = r.get("voltage")
                pwr = r.get("power") if _fin(r.get("power")) else ((float(cur) * float(volt)) if _fin(cur) and _fin(volt) else None)
                av = r.get("accel_variability")
                if av is None:
                    # Short rolling std-dev around sample time
                    pts = acc_map.get(int(ts), [])
                    if len(pts) >= 3:
                        m = sum(pts) / len(pts)
                        av = math.sqrt(sum((x - m) ** 2 for x in pts) / len(pts))
                vb = vib_map.get(int(ts)) or {}
                ab = aud_map.get(int(ts)) or {}
                v_rms = r.get("vib_rms") if _fin(r.get("vib_rms")) else vb.get("vib_rms")
                v_o1 = r.get("vib_o1") if _fin(r.get("vib_o1")) else vb.get("vib_o1")
                s_db = r.get("sound_dbfs") if _fin(r.get("sound_dbfs")) else ab.get("sound_dbfs")
                s_f0 = r.get("sound_dom_freq") if _fin(r.get("sound_dom_freq")) else ab.get("sound_dom_freq")
                rows.append({
                    "t": float(ts),
                    "rpm": r.get("rpm") if _fin(r.get("rpm")) else None,
                    "current": cur if _fin(cur) else None,
                    "voltage": volt if _fin(volt) else None,
                    "housing": r.get("housing") if _fin(r.get("housing")) else None,
                    "power": pwr,
                    "duty": r.get("duty") if _fin(r.get("duty")) else None,
                    "setpoint": r.get("setpoint") if _fin(r.get("setpoint")) else None,
                    "vib_rms": float(v_rms) if _fin(v_rms) else None,
                    "vib_o1": float(v_o1) if _fin(v_o1) else None,
                    "accel_variability": av if _fin(av) else None,
                    "sound_dbfs": float(s_db) if _fin(s_db) else None,
                    "sound_dom_freq": float(s_f0) if _fin(s_f0) else None,
                    "valid": any(_fin(r.get(k)) for k in ("rpm", "current", "voltage", "housing")),
                })
            return rows

        svc = getattr(self.diag, "service", None)
        o = getattr(svc, "orch", None) if svc is not None else None
        if o is not None and getattr(o, "buf", None):
            out = []
            for w in list(o.buf):
                out.append({
                    "t": float(w.t),
                    "rpm": float(w.rpm) if _fin(w.rpm) else None,
                    "current": float(w.current) if _fin(w.current) else None,
                    "voltage": float(w.voltage) if _fin(w.voltage) else None,
                    "housing": float(w.housing) if _fin(w.housing) else None,
                    "power": (float(w.current) * float(w.voltage)) if (_fin(w.current) and _fin(w.voltage)) else None,
                    "duty": getattr(w, "duty", None) if _fin(getattr(w, "duty", None)) else 50.0,
                    "setpoint": float(w.setpoint) if _fin(getattr(w, "setpoint", None)) else None,
                    "vib_rms": float(w.vib_rms) if _fin(getattr(w, "vib_rms", None)) else None,
                    "valid": bool(getattr(w, "valid", True)),
                })
            return out
        # Fallback to svc.telemetry if orchestrator buffer unavailable
        tel = svc.telemetry(600) if (svc is not None and hasattr(svc, "telemetry")) else []
        out = []
        for s in (tel or []):
            t = s.get("t")
            if not _fin(t):
                continue
            c, v = s.get("current"), s.get("voltage")
            out.append({
                "t": float(t),
                "rpm": s.get("rpm") if _fin(s.get("rpm")) else None,
                "current": c if _fin(c) else None,
                "voltage": v if _fin(v) else None,
                "housing": s.get("housing") if _fin(s.get("housing")) else None,
                "power": s.get("power") if _fin(s.get("power")) else ((c * v) if _fin(c) and _fin(v) else None),
                "duty": s.get("duty") if _fin(s.get("duty")) else 50.0,
                "setpoint": s.get("setpoint") if _fin(s.get("setpoint")) else None,
                "vib_rms": s.get("vib_rms") if _fin(s.get("vib_rms")) else None,
                "valid": bool(s.get("valid", True)),
            })
        return out

    def _edge_rows(self, mode: str, meas: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        """Safely gather normalized Edge Neural acoustic history rows without importing control code."""
        raw_sources: List[Any] = []
        svc = getattr(self.diag, "service", None)

        if mode == "PHYSICAL" and hasattr(self.diag, "_bridge"):
            try:
                model = getattr(self.diag._bridge(), "model", None)
                if hasattr(model, "model"):
                    model = getattr(model, "model", None)
                eh = getattr(model, "edge_history", None)
                if eh is not None:
                    for _ in range(3):
                        try:
                            raw_sources.extend(list(eh))
                            break
                        except RuntimeError:
                            continue
            except Exception:  # noqa: BLE001
                pass

        if svc is not None:
            try:
                svc_eh = getattr(svc, "edge_history", None)
                if isinstance(svc_eh, dict):
                    svc_eh = svc_eh.get(mode)
                elif callable(svc_eh):
                    try:
                        svc_eh = svc_eh(mode)
                    except TypeError:
                        svc_eh = svc_eh()
                if svc_eh is not None:
                    raw_sources.extend(list(svc_eh))
            except Exception:  # noqa: BLE001
                pass

            try:
                edge_ai = getattr(svc, "edge_ai", None)
                if edge_ai is not None and hasattr(edge_ai, "history"):
                    res = edge_ai.history(mode, 600)
                    if isinstance(res, dict) and res.get("available") and isinstance(res.get("rows"), list):
                        raw_sources.extend(res["rows"])
            except Exception:  # noqa: BLE001
                pass

        if isinstance(meas, dict):
            try:
                m_series = meas.get("edge_series") or meas.get("edge_history")
                if isinstance(m_series, (list, tuple)):
                    raw_sources.extend(m_series)
                elif isinstance(m_series, dict) and isinstance(m_series.get("rows"), list):
                    raw_sources.extend(m_series["rows"])
                if isinstance(meas.get("edge"), dict):
                    raw_sources.append(meas["edge"])
            except Exception:  # noqa: BLE001
                pass

        by_t: Dict[float, Dict[str, Any]] = {}
        for item in raw_sources:
            norm = _normalize_edge_row(item)
            if norm is not None:
                by_t[round(norm["t"], 3)] = norm
        return [by_t[k] for k in sorted(by_t)]

    @staticmethod
    def _compute_edge_comparison(
        *,
        online: bool,
        t_int: float,
        settle_cut: float,
        is_custom_win: bool,
        window_start_t: Optional[float],
        window_end_t: Optional[float],
        comp: Dict[str, Any],
        edge_rows: Sequence[Dict[str, Any]],
        pre_edge_cached: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Compute pre/post Edge Neural acoustic comparison via `recovery_comparison` (advisory only)."""
        note = "Supporting acoustic neural context only (unfamiliarity vs healthy reference); never alters the recovery verdict or confirms mechanical repair."
        pre_rows = [r for r in edge_rows if (t_int - 60.0) <= r["t"] <= t_int] or [r for r in edge_rows if r["t"] <= t_int][-40:]
        pre_valid = [r["score"] for r in pre_rows if r["score"] is not None and r["state"] in ("NORMAL", "SUSPECT", "ANOMALY")]

        if pre_edge_cached and int(pre_edge_cached.get("pre_samples") or 0) > 0 and _fin(pre_edge_cached.get("before_score")):
            before: Optional[float] = float(pre_edge_cached["before_score"])
            before_state = str(pre_edge_cached.get("before_state") or "UNAVAILABLE")
            pre_n = int(pre_edge_cached["pre_samples"])
        else:
            before = _percentile(sorted(pre_valid), 0.5) if pre_valid else None
            before_state = pre_rows[-1]["state"] if pre_rows else "UNAVAILABLE"
            pre_n = len(pre_valid)

        if is_custom_win and window_start_t is not None and window_end_t is not None:
            post_rows = [r for r in edge_rows if float(window_start_t) <= r["t"] <= float(window_end_t)]
        else:
            post_raw = [r for r in edge_rows if r["t"] > t_int]
            post_rows = [r for r in post_raw if r["t"] >= settle_cut] or post_raw

        post_valid: List[float] = []
        if comp.get("motor_stopped"):
            after_state = "NOT_RUNNING"
            after: Optional[float] = None
        elif not online or comp.get("classification") == "INVALID_MEASUREMENT_WINDOW":
            after_state = "UNAVAILABLE"
            after = None
        elif not post_rows:
            after_state = "UNAVAILABLE"
            after = None
        else:
            latest_post = post_rows[-1]
            if latest_post["state"] in ("NOT_RUNNING", "UNAVAILABLE"):
                after_state = latest_post["state"]
                after = None
            else:
                post_valid = [r["score"] for r in post_rows if r["score"] is not None and r["state"] in ("NORMAL", "SUSPECT", "ANOMALY")]
                if not post_valid:
                    after_state = "UNAVAILABLE"
                    after = None
                else:
                    after_state = latest_post["state"]
                    after = _percentile(sorted(post_valid), 0.5)

        same_regime = bool(
            comp.get("comparable", False)
            and not comp.get("demand_changed", False)
            and not comp.get("motor_stopped", False)
        )
        b_arg = _r(before, 4) if _fin(before) else None
        a_arg = _r(after, 4) if _fin(after) else None
        cmp_res = _edge_recovery_comparison_safe(b_arg, a_arg, after_state, same_regime)
        verdict = str(cmp_res.get("verdict") or "not_assessable")
        b_out = _r(before, 3) if _fin(before) else None
        a_out = _r(after, 3) if _fin(after) else None
        comparable_verdict = verdict in ("lower", "higher", "similar")
        delta = _r(a_out - b_out, 3) if (comparable_verdict and b_out is not None and a_out is not None) else None
        ratio = _r(a_out / b_out, 3) if (comparable_verdict and b_out is not None and b_out > 1e-6 and a_out is not None) else None

        return {
            "available": bool(pre_n > 0 or post_rows),
            "advisory": True,
            "verdict": verdict,
            "reason": cmp_res.get("reason"),
            "before": b_out,
            "after": a_out,
            "before_state": before_state,
            "after_state": after_state,
            "same_regime": same_regime,
            "pre_samples": pre_n,
            "post_samples": len(post_valid),
            "delta": delta,
            "ratio": ratio,
            "note": note,
        }

    def _collect_interventions(self, mode: str, up: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Gather recorded interventions from Page 4 `page6-intervention-contract-v1`, IncidentRegistry & simulator outcomes."""
        out: List[Dict[str, Any]] = []
        seen_ids: set = set()

        # 1. Page 4 recommendation interventions (authoritative immutable intervention contracts)
        if hasattr(self.diag, "recommendation"):
            try:
                hist = self.diag.recommendation.history(mode, limit=40)
                for iv in (hist.get("interventions") or []):
                    iid = iv.get("intervention_id")
                    if not iid or iid in seen_ids:
                        continue
                    seen_ids.add(iid)
                    ho = copy.deepcopy(iv.get("handover_contract") or {})
                    if not ho:
                        try:
                            ho = self.diag.recommendation.get_handover_contract(mode, iid)
                        except Exception:  # noqa: BLE001
                            ho = {}
                    out.append({
                        "intervention_id": iid,
                        "source": "page4_intervention",
                        "recommendation_id": iv.get("recommendation_id"),
                        "incident_id": iv.get("incident_id"),
                        "device_id": iv.get("device_id"),
                        "session_id": iv.get("session_id"),
                        "mode": mode,
                        "category": iv.get("category") or "custom",
                        "action_description": iv.get("action_description"),
                        "intended_result": iv.get("intended_result"),
                        "operator": iv.get("operator"),
                        "planned_at": iv.get("planned_at"),
                        "actual_intervention_at": iv.get("actual_intervention_at"),
                        "actual_intervention_sim_t": iv.get("actual_intervention_sim_t") or ho.get("actual_intervention_sim_t"),
                        "execution_state": iv.get("execution_state"),
                        "execution_provenance": iv.get("execution_provenance"),
                        # What the drive was asked to do, read from the bridge's own command record when the action was a device command.
                        # Recovery Verification shows it beside the measured speed; it never decides the verdict.
                        "command_id": iv.get("command_id"),
                        "command_action": iv.get("command_action"),
                        "command_params": iv.get("command_params"),
                        "command_state": iv.get("command_state"),
                        "handover_contract": ho,
                    })
            except Exception:  # noqa: BLE001
                pass

        # 2. IncidentRegistry intervention notes that do not originate from Page 4 INT-*
        for inc in (up["all_incs"] or []):
            try:
                full = self.diag.registry.get(mode, inc["id"])
                for idx, n in enumerate(full.get("notes") or []):
                    if n.get("kind") != "intervention":
                        continue
                    txt = str(n.get("text") or "")
                    if txt.startswith("INT-"):
                        continue
                    iid = f"INCINT-{inc['id']}-{idx + 1}"
                    if iid in seen_ids:
                        continue
                    seen_ids.add(iid)
                    out.append({
                        "intervention_id": iid,
                        "source": "incident_note",
                        "recommendation_id": None,
                        "incident_id": inc["id"],
                        "device_id": inc.get("device_id") or ("SIMULATOR" if mode == "SIMULATION" else None),
                        "session_id": inc.get("session"),
                        "mode": mode,
                        "category": "custom",
                        "action_description": txt,
                        "intended_result": "Operator-recorded intervention on incident",
                        "operator": n.get("by", "operator"),
                        "planned_at": n.get("at"),
                        "actual_intervention_at": n.get("at"),
                        "execution_state": "OPERATOR_REPORTED",
                        "execution_provenance": "OPERATOR_REPORTED",
                        "handover_contract": {},
                    })
            except Exception:  # noqa: BLE001
                pass

        # 3. Simulator C5 executed command/outcome records when no explicit Page 4 entry covers that incident
        if mode == "SIMULATION":
            svc = getattr(self.diag, "service", None)
            o = getattr(svc, "orch", None) if svc is not None else None
            if o is not None:
                try:
                    for cmd in o.records("command"):
                        if cmd.get("action") in (None, "HEARTBEAT"):
                            continue
                        cid = f"SIMCMD-{cmd.get('id')}"
                        if cid in seen_ids:
                            continue
                        seen_ids.add(cid)
                        acked_t = cmd.get("acked_at") or cmd.get("sent_at") or cmd.get("issued_at")
                        inc_id = self._registry_incident_id(o, cmd.get("incident"))
                        c5_out = next((ot for ot in reversed(o.records("outcome")) if ot.get("command") == cmd.get("id")), None)
                        st_str = str(cmd.get("status") or "")
                        exec_ok = st_str in ("ACCEPTED", "COMPLETED")
                        out.append({
                            "intervention_id": cid,
                            "source": "simulator_c5",
                            "recommendation_id": None,
                            "incident_id": inc_id,
                            "device_id": "SIMULATOR",
                            "session_id": getattr(o, "session", None),
                            "mode": "SIMULATION",
                            "category": "speed_or_load_adjustment" if "SPEED" in str(cmd.get("action")) else "safety_stop",
                            "action_description": f"Simulator {cmd.get('action')} (status: {st_str})",
                            "intended_result": "Resolve active simulated condition safely",
                            "operator": "simulator_supervisor",
                            "planned_at": cmd.get("sent_at") or cmd.get("issued_at"),
                            "actual_intervention_at": acked_t if exec_ok else None,
                            "actual_intervention_sim_t": acked_t if exec_ok else None,         # the simulation clock: the readings that follow are found by it
                            "execution_state": "EXECUTED" if exec_ok else ("FAILED" if st_str in ("FAILED", "REJECTED", "ABORTED", "EXPIRED") else "COMMAND_SENT"),
                            "execution_provenance": "SIMULATED_EXECUTION",
                            "command_action": cmd.get("action"), "command_params": dict(cmd.get("params") or {}), "command_state": st_str,       # what the simulator was told, so Page 6 can compare it with the measured speed
                            "handover_contract": {"c5_outcome": c5_out} if c5_out else {},
                        })
                except Exception:  # noqa: BLE001
                    pass

        out.sort(key=lambda x: float(x.get("actual_intervention_at") or x.get("planned_at") or 0.0), reverse=True)
        return out

    def _registry_incident_id(self, orch: Any, pipeline_incident: Optional[str]) -> Optional[str]:
        """The simulator numbers its incidents INC-001 in every run, so that id is ambiguous. The diagnostic pages share the incident registry's unique id
        (SIM-INC-nnnn), whose signature is "<session>:<pipeline id>". Return that id when it exists; otherwise the pipeline id, unchanged."""
        if not pipeline_incident:
            return pipeline_incident
        session = getattr(orch, "session", None)
        try:
            for i in self.diag.registry.list("SIMULATION", limit=500):
                if i.get("signature") == f"{session}:{pipeline_incident}":
                    return i["id"]
        except Exception:  # noqa: BLE001 - the mapping is a convenience; the pipeline id still identifies the record
            pass
        return pipeline_incident

    def _resolve_investigation_snapshot(self, mode: str, iv: Dict[str, Any], st: _ModeRecStore) -> Tuple[Optional[Dict[str, Any]], List[str]]:
        """Fetch immutable Page 5 `page6-investigation-outcome-v1` snapshot and check cross-contract consistency."""
        mismatches: List[str] = []
        if not hasattr(self.diag, "investigation"):
            return None, ["Page 5 investigation engine unavailable."]
        iid = iv.get("intervention_id")
        snap = None
        try:
            # First look up linked snapshot by intervention_id without mutating Page 5
            snap = self.diag.investigation.page6_handover(mode, intervention_id=iid)
            if not snap.get("snapshot_id"):
                # Freeze once if linked intervention has not yet captured an immutable snapshot
                snap = self.diag.investigation.page6_handover(mode, freeze=True)
        except Exception:  # noqa: BLE001
            snap = None
        if not snap:
            return None, ["No frozen Page 5 investigation outcome snapshot recorded."]

        if snap.get("mode") and snap["mode"] != mode:
            mismatches.append(f"Mode mismatch between intervention ({mode}) and investigation ({snap['mode']}).")
        if iv.get("device_id") and snap.get("device_id") and iv["device_id"] != snap["device_id"]:
            mismatches.append(f"Device identity mismatch ({iv['device_id']} vs {snap['device_id']}).")
        if iv.get("incident_id") and snap.get("incident_id") and iv["incident_id"] != snap["incident_id"]:
            mismatches.append(f"Incident mismatch between the action record ({iv['incident_id']}) and the investigation ({snap['incident_id']}).")
        if iv.get("session_id") and snap.get("session_id") and iv["session_id"] != snap["session_id"]:
            mismatches.append(f"Session context differs ({iv['session_id']} vs {snap['session_id']}).")
        return snap, mismatches

    def _healthy_reference(self, mode: str, iv: Dict[str, Any], up: Dict[str, Any]) -> Dict[str, Any]:
        """Resolve validated compatible healthy reference from Page 1 / Page 2 (never unvalidated candidates)."""
        if mode == "SIMULATION":
            ref = (up["anom"] or {}).get("reference") or {}
            comp_rows = (up["anom"] or {}).get("reference_comparison") or []
            vals = {}
            for row in comp_rows:
                k = row.get("signal")
                if k and _fin(row.get("reference_median")):
                    vals[k] = {
                        "mean": row.get("reference_median"),
                        "median": row.get("reference_median"),
                        "std": row.get("reference_mad") or PRACTICAL_TOLERANCES.get(k, 0.2),
                    }
            return {
                "available": bool(ref.get("comparable") or vals),
                "validated": bool(ref.get("comparable")),
                "version": ref.get("active_version") or "sim-c1",
                "device_id": "SIMULATOR",
                "provenance": "SIMULATED",
                "values": vals,
                "reason": None if (ref.get("comparable") or vals) else "Simulator operating regime unfamiliar or reference unavailable.",
            }

        reg = getattr(getattr(self.diag, "service", None), "references", None)
        if reg is None:
            return {"available": False, "validated": False, "version": None, "device_id": None, "provenance": "UNAVAILABLE", "values": {}, "reason": "No physical healthy-reference registry configured."}
        try:
            rr = reg.readiness()
            act = reg.active()
        except Exception:  # noqa: BLE001
            rr, act = {"state": "NO_REFERENCE", "detail": "Reference registry error"}, None
        if not act or act.get("state") != "ACTIVE":
            return {
                "available": False,
                "validated": False,
                "version": act.get("version") if act else None,
                "device_id": act.get("device_id") if act else None,
                "provenance": "UNAVAILABLE",
                "values": {},
                "reason": rr.get("detail") or "No ACTIVE validated physical healthy reference exists yet.",
            }
        dev_now = iv.get("device_id") or (up["meas"] or {}).get("device_id")
        ref_dev = act.get("device_id")
        compatible = bool(not dev_now or not ref_dev or dev_now == ref_dev)
        summ = act.get("summary") or {}
        vals = {}
        for k in ("rpm", "current", "voltage", "housing", "power"):
            st_k = summ.get(k) or {}
            if _fin(st_k.get("mean")):
                vals[k] = {
                    "mean": _r(st_k["mean"], 4),
                    "median": _r(st_k["mean"], 4),
                    "std": _r(max(st_k.get("std") or 0.0, PRACTICAL_TOLERANCES.get(k, 0.1) * 0.5), 4),
                }
        op_pt = summ.get("operating_point") or {}
        return {
            "available": True,
            "validated": True,
            "compatible": compatible,
            "version": act.get("version"),
            "device_id": ref_dev,
            "operating_point": op_pt,
            "provenance": "MEASURED",
            "values": vals if compatible else {},
            "reason": None if compatible else f"Active reference belongs to device '{ref_dev}', incompatible with '{dev_now}'.",
        }

    # ------------------------------------------------------------------ Layer C & Phase 5: Comparability & Stats
    def _assess_comparability(
        self,
        mode: str,
        online: bool,
        iv: Dict[str, Any],
        pre_stats: Dict[str, Any],
        post_stats: Dict[str, Any],
        inv_mismatches: List[str],
        overlaps: List[str],
        *,
        up: Optional[Dict[str, Any]] = None,
        pre_op_state: Optional[str] = None,
        post_coverage_pct: Optional[float] = None,
    ) -> Dict[str, Any]:
        reasons: List[str] = []
        notes: List[str] = []
        if inv_mismatches:
            notes.extend(inv_mismatches)

        post_rpm = (post_stats.get("rpm") or {}).get("mean")
        post_rpm_slope = (post_stats.get("rpm") or {}).get("slope_per_min")
        pre_duty = (pre_stats.get("duty") or {}).get("mean")
        post_duty = (post_stats.get("duty") or {}).get("mean")
        pre_v = (pre_stats.get("voltage") or {}).get("mean")
        post_v = (post_stats.get("voltage") or {}).get("mean")
        anom = (up or {}).get("anom") or {}
        op_ctx = anom.get("operating_context") or {}
        op_state = str(op_ctx.get("operating_state") or "").upper() or None
        regime_familiar = op_ctx.get("familiar")

        # Never confuse missing RPM with confirmed zero shaft speed
        missing_rpm = not _fin(post_rpm)
        if missing_rpm:
            notes.append("Post-intervention RPM unavailable; missing speed never implies confirmed stopped motor.")

        if not online and not post_stats:
            return {
                "classification": "INVALID_MEASUREMENT_WINDOW",
                "comparable": False,
                "motor_stopped": False,
                "demand_changed": False,
                "missing_rpm_never_stopped": missing_rpm,
                "stall_no_motion": False,
                "transient_state": False,
                "operating_state_pre": pre_op_state,
                "operating_state_post": op_state,
                "regime_familiar": regime_familiar,
                "reasons": ["Device disconnected or no valid post-intervention telemetry window."],
                "notes": notes,
            }

        # Valid low-speed spin (duty <= 5% yet measured RPM >= 50) is NOT motor_stopped;
        # Commanded duty >= 15% with near-zero RPM (< 20 rpm) is stall / blocked shaft / detached sensor.
        stall_no_motion = bool(_fin(post_duty) and post_duty >= 15.0 and _fin(post_rpm) and post_rpm < 20.0)
        confirmed_stopped_rpm = bool(_fin(post_rpm) and post_rpm < 50.0)
        zero_duty_stopped = bool(_fin(post_duty) and post_duty <= 0.5 and (not _fin(post_rpm) or post_rpm < 50.0))
        if stall_no_motion or confirmed_stopped_rpm or zero_duty_stopped:
            msg = (
                f"Drive duty commanded ({post_duty:.0f}%) with near-zero shaft speed ({post_rpm:.0f} rpm): stalled rotor or uncoupled speed sensor."
                if stall_no_motion
                else "Motor stopped or zero drive power during post-intervention window; lower current or cooling does not prove fault repair during running operation."
            )
            return {
                "classification": "NOT_COMPARABLE",
                "comparable": False,
                "motor_stopped": True,
                "demand_changed": True,
                "missing_rpm_never_stopped": False,
                "stall_or_no_motion": stall_no_motion,
                "transient_state": False,
                "operating_state_pre": pre_op_state,
                "operating_state_post": op_state,
                "regime_familiar": regime_familiar,
                "reasons": [msg],
                "notes": notes,
            }

        if not pre_stats or not post_stats:
            return {
                "classification": "INSUFFICIENT_OPERATING_CONTEXT",
                "comparable": False,
                "motor_stopped": False,
                "demand_changed": False,
                "missing_rpm_never_stopped": missing_rpm,
                "stall_or_no_motion": False,
                "transient_state": False,
                "operating_state_pre": pre_op_state,
                "operating_state_post": op_state,
                "regime_familiar": regime_familiar,
                "reasons": ["Insufficient valid pre- or post-intervention measurements to verify comparable operating regimes."],
                "notes": notes,
            }

        demand_changed = False
        shift_pp = abs(post_duty - pre_duty) if (_fin(pre_duty) and _fin(post_duty)) else 0.0
        shift_rel_pct = (100.0 * shift_pp / max(abs(pre_duty), 1.0)) if (_fin(pre_duty) and _fin(post_duty)) else 0.0
        if _fin(pre_duty) and _fin(post_duty) and (
            shift_pp >= WINDOW_POLICY["demand_shift_pp"]
            or (shift_rel_pct >= WINDOW_POLICY["demand_shift_rel_pct"] and shift_pp >= 5.0)
        ):
            demand_changed = True
            reasons.append(
                f"Commanded PWM shifted materially ({pre_duty:.0f}% → {post_duty:.0f}%, Δ={shift_pp:.1f} pp / {shift_rel_pct:.0f}% rel): lower current may reflect reduced demand rather than repair."
            )

        # Coast-down or startup transient detection (do not mistake coast-down for recovery)
        transient_state = bool(
            (op_state in ("STARTUP", "COAST_DOWN", "TRANSIENT"))
            or (_fin(post_rpm_slope) and abs(post_rpm_slope) >= 350.0 and "speed" not in str(iv.get("category", "")).lower())
        )
        if transient_state:
            reasons.append(f"Transient operating state detected (state={op_state or 'ramping'}, rpm slope={post_rpm_slope or 0.0:+.0f} rpm/min); wait for steady load.")

        # Supply voltage shift beyond normal tolerance outside dedicated supply interventions
        volt_shifted = False
        if _fin(pre_v) and _fin(post_v) and abs(post_v - pre_v) >= WINDOW_POLICY["voltage_shift_v"] and "supply" not in str(iv.get("category", "")).lower():
            volt_shifted = abs(post_v - pre_v) >= 3.0
            reasons.append(f"Supply bus voltage shifted noticeably ({pre_v:.1f} V → {post_v:.1f} V).")

        if pre_op_state and op_state and pre_op_state != op_state and op_state not in ("NORMAL", "RUNNING", "STEADY"):
            reasons.append(f"Authoritative operating state shifted ({pre_op_state} → {op_state}).")
        if regime_familiar is False:
            reasons.append("Operating regime unfamiliar relative to reference envelope; equivalence claims are restricted.")
        if post_coverage_pct is not None and post_coverage_pct < 60.0:
            reasons.append(f"Sparse telemetry coverage ({post_coverage_pct:.0f}%) across post window; gaps limit stability confidence.")
        if overlaps:
            reasons.append(f"{len(overlaps)} overlapping/subsequent intervention(s) occurred in window; causal attribution to single action is limited.")

        if inv_mismatches:
            return {
                "classification": "NOT_COMPARABLE",
                "comparable": False,
                "motor_stopped": False,
                "demand_changed": demand_changed,
                "missing_rpm_never_stopped": missing_rpm,
                "stall_or_no_motion": False,
                "transient_state": transient_state,
                "demand_shift_pp": round(shift_pp, 2),
                "demand_shift_rel_pct": round(shift_rel_pct, 1),
                "operating_state_pre": pre_op_state,
                "operating_state_post": op_state,
                "regime_familiar": regime_familiar,
                "reasons": inv_mismatches + reasons,
                "notes": notes,
            }
        if demand_changed or transient_state or volt_shifted:
            return {
                "classification": "DIFFERENT_OPERATING_CONDITION",
                "comparable": False,
                "motor_stopped": False,
                "demand_changed": demand_changed,
                "missing_rpm_never_stopped": missing_rpm,
                "stall_or_no_motion": False,
                "transient_state": transient_state,
                "demand_shift_pp": round(shift_pp, 2),
                "demand_shift_rel_pct": round(shift_rel_pct, 1),
                "operating_state_pre": pre_op_state,
                "operating_state_post": op_state,
                "regime_familiar": regime_familiar,
                "reasons": reasons,
                "notes": notes,
            }
        if reasons:
            return {
                "classification": "COMPARABLE_WITH_LIMITATIONS",
                "comparable": True,
                "motor_stopped": False,
                "demand_changed": False,
                "missing_rpm_never_stopped": missing_rpm,
                "stall_or_no_motion": False,
                "transient_state": False,
                "demand_shift_pp": round(shift_pp, 2),
                "demand_shift_rel_pct": round(shift_rel_pct, 1),
                "operating_state_pre": pre_op_state,
                "operating_state_post": op_state,
                "regime_familiar": regime_familiar,
                "reasons": reasons,
                "notes": notes,
            }
        return {
            "classification": "COMPARABLE",
            "comparable": True,
            "motor_stopped": False,
            "demand_changed": False,
            "missing_rpm_never_stopped": missing_rpm,
            "stall_or_no_motion": False,
            "transient_state": False,
            "demand_shift_pp": round(shift_pp, 2),
            "demand_shift_rel_pct": round(shift_rel_pct, 1),
            "operating_state_pre": pre_op_state,
            "operating_state_post": op_state,
            "regime_familiar": regime_familiar,
            "reasons": ["Pre- and post-intervention operating demand and hardware identities match cleanly."],
            "notes": notes,
        }

    def _compute_before_after_and_threeway(
        self,
        mode: str,
        pre_stats: Dict[str, Any],
        post_stats: Dict[str, Any],
        ref_info: Dict[str, Any],
        comp: Dict[str, Any],
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        """Before-vs-after deltas + honest three-way reference gap closure without clamping regressions."""
        rows: List[Dict[str, Any]] = []
        ref_vals = ref_info.get("values") or {}
        signals: Tuple[str, ...] = ("current", "rpm", "voltage", "housing", "power")
        if mode == "SIMULATION":
            signals = signals + ("vib_rms",)
        else:
            for extra_k in ("vib_rms", "vib_o1", "accel_variability", "sound_dbfs"):
                if extra_k in pre_stats or extra_k in post_stats:
                    signals = signals + (extra_k,)
        pre_dists: List[float] = []
        post_dists: List[float] = []
        ref_rows: List[Dict[str, Any]] = []

        for sk in signals:
            b = pre_stats.get(sk)
            a = post_stats.get(sk)
            if not b and not a:
                continue
            unit = M.UNITS_OK.get(sk, "")
            b_med = b.get("median") if b else None
            a_med = a.get("median") if a else None
            b_mean = b.get("mean") if b else None
            a_mean = a.get("mean") if a else None
            abs_delta = (a_med - b_med) if (_fin(a_med) and _fin(b_med)) else None
            # Guard near-zero denominator against explosive percentages
            near_zero_floor = 0.05 if sk in ("vib_rms", "vib_o1", "accel_variability") else 0.5
            pct_delta = (100.0 * abs_delta / abs(b_med)) if (abs_delta is not None and _fin(b_med) and abs(b_med) >= near_zero_floor) else None
            eff_size = None
            if abs_delta is not None and b and a:
                pooled_mad = math.sqrt(0.5 * ((b.get("mad") or 0.0) ** 2 + (a.get("mad") or 0.0) ** 2))
                denom = max(pooled_mad, PRACTICAL_TOLERANCES.get(sk, 0.1) * 0.25)
                eff_size = round(abs_delta / denom, 3)

            rv = ref_vals.get(sk)
            r_med = rv.get("median") if rv else None
            r_std = max(rv.get("std") or 0.1, PRACTICAL_TOLERANCES.get(sk, 0.1) * 0.5) if rv else None
            pre_gap = abs(b_med - r_med) if (_fin(b_med) and _fin(r_med)) else None
            post_gap = abs(a_med - r_med) if (_fin(a_med) and _fin(r_med)) else None
            gap_closure = None
            if ref_info.get("validated") and comp["comparable"] and pre_gap is not None and post_gap is not None and pre_gap > r_std * 0.5:
                # Deliberately UNCLAMPED so regressions (<0) and overshoot remain visible
                gap_closure = round((pre_gap - post_gap) / pre_gap, 4)
                pre_dists.append(pre_gap / r_std)
                post_dists.append(post_gap / r_std)

            if rv:
                ref_rows.append({
                    "signal": sk,
                    "label": _sig_label(sk),
                    "unit": unit,
                    "before_median": _r(b_med, 3),
                    "after_median": _r(a_med, 3),
                    "reference_median": _r(r_med, 3),
                    "reference_tol": _r(r_std * 2.0, 3) if r_std else None,
                    "pre_gap": _r(pre_gap, 3),
                    "post_gap": _r(post_gap, 3),
                    "gap_closure": gap_closure,
                })

            tol_p = PRACTICAL_TOLERANCES.get(sk, 0.1)
            se_eff_a = a.get("se_eff") if a else None
            ci95_hw_a = a.get("ci95_halfwidth") if a else None
            ci95_post = ([_r(a_mean - ci95_hw_a, 4), _r(a_mean + ci95_hw_a, 4)] if (a and _fin(a_mean) and _fin(ci95_hw_a)) else None)
            eq_to_ref = bool(rv and comp["comparable"] and post_gap is not None and post_gap <= tol_p and ci95_hw_a is not None and ci95_hw_a <= tol_p)
            rows.append({
                "signal": sk,
                "label": _sig_label(sk),
                "unit": unit,
                "provenance": "SIMULATED" if mode == "SIMULATION" else ("DERIVED" if sk in ("power", "accel_variability", "vib_rms", "vib_o1") else "MEASURED"),
                "before": b,
                "after": a,
                "abs_delta_median": _r(abs_delta, 4),
                "abs_delta_mean": _r((a_mean - b_mean) if (_fin(a_mean) and _fin(b_mean)) else None, 4),
                "pct_delta_median": _r(pct_delta, 2),
                "near_zero_denominator": bool(abs_delta is not None and pct_delta is None),
                "effect_size_mad": eff_size,
                "practical_tol": tol_p,
                "practically_significant": bool(abs_delta is not None and abs(abs_delta) >= tol_p),
                "se_eff_post": se_eff_a,
                "ci95_post": ci95_post,
                "equivalent_to_healthy_ref": eq_to_ref,
                "reference_median": _r(r_med, 3),
                "gap_closure": gap_closure,
            })

        pre_d = round(sum(pre_dists) / len(pre_dists), 3) if pre_dists else None
        post_d = round(sum(post_dists) / len(post_dists), 3) if post_dists else None
        ov_closure = round((pre_d - post_d) / pre_d, 4) if (pre_d is not None and post_d is not None and pre_d > 0.2) else None
        three_way = {
            "available": bool(ref_info.get("available") and ref_info.get("validated") and ref_rows),
            "reference_version": ref_info.get("version"),
            "reference_provenance": ref_info.get("provenance"),
            "comparable": comp["comparable"],
            "pre_distance_z": pre_d,
            "post_distance_z": post_d,
            "distance_reduction_z": round(pre_d - post_d, 3) if (pre_d is not None and post_d is not None) else None,
            "gap_closure": ov_closure,
            "note": (
                ref_info.get("reason")
                if not ref_info.get("available") or not ref_info.get("validated")
                else ("Three-way comparison withheld due to non-comparable operating regime." if not comp["comparable"]
                      else "Unclamped reference-gap closure compares observed pre/post distance to active reference (never a recovery probability).")
            ),
            "signals": ref_rows,
        }
        return rows, three_way

    # ------------------------------------------------------------------ Layer B: Dynamic Fault-Specific Criteria
    def _evaluate_criteria(
        self,
        mode: str,
        iv: Dict[str, Any],
        inv_snap: Optional[Dict[str, Any]],
        up: Dict[str, Any],
        comp: Dict[str, Any],
        ba_rows: List[Dict[str, Any]],
        ref_info: Dict[str, Any],
        post_duration_s: float,
        stability: Optional[Dict[str, Any]] = None,
        v_bounds: Optional[Tuple[float, float, float]] = None,
    ) -> List[Dict[str, Any]]:
        ba_map = {r["signal"]: r for r in ba_rows}
        anom = up["anom"] or {}
        sq = anom.get("sensor_quality") or {}
        miss = {x["signal"] if isinstance(x, dict) else str(x) for x in (sq.get("unavailable") or sq.get("missing_signals") or [])}
        stale = {x["signal"] if isinstance(x, dict) else str(x) for x in (sq.get("stale") or sq.get("stale_signals") or [])}
        anoms = anom.get("anomalies") or []
        recurring = [a for a in anoms if a.get("lifecycle") == "recurring" or int(a.get("episode_count") or 1) > 1]
        active_sensor_anom_sigs = set()
        for a in anoms:
            if a.get("lifecycle") not in ("newly_detected", "persisting", "recurring"):
                continue
            sig_id = str(a.get("signature") or "").lower()
            if a.get("severity") in ("warn", "crit") and any(k in sig_id for k in ("sensor_fault", "sensor_issue", "flatline", "stuck")):
                for s_k in ("current", "rpm", "voltage", "housing", "vib_rms", "accel_variability"):
                    if s_k in sig_id:
                        active_sensor_anom_sigs.add(s_k)

        hyp_cat = str((inv_snap or {}).get("hypothesis_category") or "").lower()
        cat_iv = str(iv.get("category") or "custom").lower()
        cat = f"{hyp_cat} {cat_iv}".strip()
        ref_vals = ref_info.get("values") or {}

        criteria: List[Dict[str, Any]] = []

        def add_crit(
            cid: str,
            name: str,
            sig: str,
            direction: str,
            unit: str,
            req_dur: float,
            mandatory: bool,
            status: str,
            detail: str,
            before_v: Optional[float] = None,
            after_v: Optional[float] = None,
            ref_v: Optional[float] = None,
            effect_v: Optional[float] = None,
            tol_v: Optional[float] = None,
        ) -> None:
            criteria.append({
                "criterion_id": cid,
                "hypothesis_category": cat,
                "name": name,
                "target_measurement": sig,
                "desired_direction": direction,
                "unit": unit,
                "mandatory": mandatory,
                "required_duration_s": req_dur,
                "observed_duration_s": round(post_duration_s, 1),
                "status": status,
                "observed_before": _r(before_v, 3),
                "observed_after": _r(after_v, 3),
                "reference_value": _r(ref_v, 3),
                "effect": _r(effect_v, 3),
                "threshold": _r(tol_v, 3),
                "applicable": status not in ("NOT_APPLICABLE", "UNAVAILABLE"),
                "missing_info": f"Fresh {sig} telemetry" if status == "UNAVAILABLE" else None,
                "policy_version": POLICY_VERSION,
                "rationale": detail,
            })

        def sig_missing(sig: str) -> bool:
            return sig in miss or sig in stale

        # Check motor comparability blocker first for running motor fault criteria
        def running_check(cid: str, name: str, sig: str, direction: str, req_dur: float, mandatory: bool, eval_fn) -> None:
            r = ba_map.get(sig)
            if sig_missing(sig) or r is None or r.get("after") is None:
                add_crit(cid, name, sig, direction, M.UNITS_OK.get(sig, ""), req_dur, mandatory, "UNAVAILABLE", f"Post-intervention {sig} telemetry unavailable/stale; cannot pass missing evidence.")
                return
            if sig in ("current", "rpm", "vib_rms", "vib_o1", "accel_variability") and r["after"].get("flatlined"):
                add_crit(cid, name, sig, direction, r["unit"], req_dur, mandatory, "UNAVAILABLE", f"Flatlined/frozen {sig} signal detected (zero variance across {r['after']['n']} samples); stuck sensor cannot confirm recovery.")
                return
            if sig in active_sensor_anom_sigs:
                add_crit(cid, name, sig, direction, r["unit"], req_dur, mandatory, "INCONCLUSIVE", f"Active sensor-fault warning on {sig} impairs independent motor recovery verification.")
                return
            if comp["motor_stopped"] or comp["classification"] == "INVALID_MEASUREMENT_WINDOW":
                b_med = (r.get("before") or {}).get("median")
                a_med = (r.get("after") or {}).get("median")
                add_crit(cid, name, sig, direction, r["unit"], req_dur, mandatory, "INCONCLUSIVE", f"Comparison non-comparable ({comp['classification']}); stopped/offline data cannot pass running motor criteria.", b_med, a_med, r.get("reference_median"), r.get("abs_delta_median"))
                return
            too_short_eff = (r["after"]["n"] < 10) if sig == "housing" else (r["after"]["n_eff"] < 2.0)
            if too_short_eff or (post_duration_s < min(req_dur, 12.0)):
                b_med = (r.get("before") or {}).get("median")
                a_med = (r.get("after") or {}).get("median")
                add_crit(cid, name, sig, direction, r["unit"], req_dur, mandatory, "MONITORING", f"Collecting post-intervention {sig} duration ({post_duration_s:.0f}s / {req_dur:.0f}s required; n_eff={r['after']['n_eff']:.1f}).", b_med, a_med, r.get("reference_median"), r.get("abs_delta_median"))
                return
            st_c, why, thr = eval_fn(r)
            add_crit(cid, name, sig, direction, r["unit"], req_dur, mandatory, st_c, why, (r.get("before") or {}).get("median"), r["after"]["median"], r.get("reference_median"), r.get("abs_delta_median"), thr)

        # C1: Communication / Sensor restoration categories
        if "communication" in cat_iv or "sensor" in cat_iv or cat in ("communication_telemetry_issue", "rpm_sensor_issue", "electrical_sensor_issue", "temperature_sensor_issue", "accelerometer_issue"):
            desc_l = str(iv.get("action_description") or "").lower()
            if cat == "rpm_sensor_issue" or "hall" in desc_l or "rpm" in desc_l or "speed" in desc_l:
                target_sig = "rpm"
            elif cat == "temperature_sensor_issue" or "temp" in desc_l or "housing" in desc_l:
                target_sig = "housing"
            elif cat == "accelerometer_issue" or "accel" in desc_l or "vib" in desc_l:
                target_sig = "vib_rms" if (mode == "SIMULATION" or (ba_map.get("vib_rms") or {}).get("after") is not None) else "accel_variability"
            elif cat == "electrical_sensor_issue" or "current" in desc_l or "ina219" in desc_l:
                target_sig = "current"
            else:
                target_sig = "rpm"
            r = ba_map.get(target_sig)
            if sig_missing(target_sig) or r is None or r.get("after") is None:
                add_crit("CRIT-COMM-FRESH", f"Restored valid {target_sig} frames", target_sig, "restored_valid", M.UNITS_OK.get(target_sig, ""), 15.0, True, "FAILED", f"Signal {target_sig} remains unavailable/stale.")
            elif r["after"]["n"] >= 4 and r["after"]["span_s"] >= 8.0:
                add_crit("CRIT-COMM-FRESH", f"Restored valid {target_sig} continuity", target_sig, "restored_valid", M.UNITS_OK.get(target_sig, ""), 15.0, True, "PASSED", f"Valid frames resumed ({r['after']['n']} samples over {r['after']['span_s']:.0f}s); establishes telemetry restoration, not full motor repair.", None, r["after"]["median"])
            else:
                add_crit("CRIT-COMM-FRESH", f"Restored valid {target_sig} continuity", target_sig, "restored_valid", M.UNITS_OK.get(target_sig, ""), 15.0, True, "MONITORING", "Observing freshly resumed frames for continuity stability.")
            return criteria

        # Electrical demand / Overload / Resistance
        if any(k in cat for k in ("electrical", "demand", "overload", "mechanical", "resistance", "custom", "inspection", "adjustment", "maintenance", "simulation_corrective_action")):
            def eval_cur(r):
                b = (r.get("before") or {}).get("median")
                a = r["after"]["median"]
                rv = (ref_vals.get("current") or {}).get("median")
                if b is None:
                    return ("PASSED" if (rv is not None and abs(a - rv) <= 0.35) else "INCONCLUSIVE", f"Post current median {a:.2f} A (pre-baseline unavailable).", 0.35)
                drop = b - a
                ref_ok = (rv is not None and a <= rv + 0.30)
                if b <= 1.45 and a <= 1.45 and abs(drop) < 0.25:
                    return ("PASSED", f"Current remained normal ({a:.2f} A; Δ={-drop:+.2f} A).", 0.25)
                if rv is None and drop >= 0.25 and a > 1.60:
                    return ("FAILED", f"Current improved ({b:.2f} → {a:.2f} A), but stays elevated ({a:.2f} A > 1.60 A) with no active healthy reference confirming full recovery.", 0.25)
                if drop >= 0.25 or ref_ok:
                    return ("PASSED" if not comp["demand_changed"] else "INCONCLUSIVE",
                            f"Current reduced {b:.2f} → {a:.2f} A (Δ={-drop:+.2f} A)" + (" [operating demand changed]" if comp["demand_changed"] else "."), 0.25)
                if a - b >= 0.25:
                    return ("FAILED", f"Current worsened {b:.2f} → {a:.2f} A (+{a - b:.2f} A).", 0.25)
                return ("FAILED", f"Excess current persisted ({b:.2f} → {a:.2f} A; <0.25 A improvement).", 0.25)

            running_check("CRIT-CUR-DEMAND", "Abnormal current demand reduction", "current", "decrease_to_regime", 20.0, True, eval_cur)

        # Speed restoration & stability
        if any(k in cat for k in ("mechanical", "imbalance", "looseness", "overload", "supply", "speed", "custom", "inspection", "adjustment", "simulation_corrective_action")):
            def eval_rpm(r):
                b = (r.get("before") or {}).get("median")
                a = r["after"]["median"]
                b_mad = (r.get("before") or {}).get("mad")
                a_mad = r["after"].get("mad")
                # Check overspeed recovery back into nominal 0–3000 RPM envelope
                if a >= OVERSPEED_PROTECT_RPM:
                    return ("FAILED", f"Shaft speed reached overspeed protection limit ({a:.0f} rpm >= {OVERSPEED_PROTECT_RPM:.0f} rpm).", 100.0)
                if b is not None and b > NOMINAL_RPM_MAX and a <= NOMINAL_RPM_MAX:
                    return ("PASSED" if not comp["demand_changed"] else "INCONCLUSIVE", f"Shaft speed recovered within nominal ceiling ({b:.0f} → {a:.0f} rpm).", 100.0)
                if b is not None and b > NOMINAL_RPM_MAX and a > NOMINAL_RPM_MAX:
                    return ("FAILED", f"Shaft speed remained above nominal ceiling ({b:.0f} → {a:.0f} rpm; limit {NOMINAL_RPM_MAX:.0f} rpm).", 100.0)
                # Check recovery of depressed speed OR failure to restore depressed speed
                if b is not None and b < 1500.0 and a - b >= 80.0:
                    return ("PASSED" if not comp["demand_changed"] else "INCONCLUSIVE", f"Shaft speed recovered {b:.0f} → {a:.0f} rpm.", 80.0)
                if b is not None and b < 1500.0 and a < 1500.0 and (a - b) < 80.0:
                    return ("FAILED", f"Shaft speed remained depressed ({b:.0f} → {a:.0f} rpm; failed to restore nominal speed).", 80.0)
                if b is not None and a < b - 120.0 and not comp["demand_changed"]:
                    return ("FAILED", f"Shaft speed dropped {b:.0f} → {a:.0f} rpm.", 120.0)
                if b_mad is not None and a_mad is not None and a_mad <= max(b_mad * 0.75, 18.0):
                    return ("PASSED", f"Speed stability maintained ({a:.0f} rpm, MAD {a_mad:.1f} rpm).", 18.0)
                return ("INCONCLUSIVE", f"Speed stayed around {a:.0f} rpm (MAD {a_mad or 0:.1f} rpm).", 45.0)

            running_check("CRIT-RPM-STAB", "Shaft speed restoration & stability", "rpm", "stabilize_to_target", 20.0, ("mechanical" in cat or "supply" in cat or "overload" in cat), eval_rpm)

        # Thermal cooling criteria (accounts for thermal lag)
        if "thermal" in cat or "cooling" in cat or "heat" in cat or ("housing" in ba_map and ((ba_map["housing"].get("before") or {}).get("median") or 0.0) >= 44.0):
            def eval_temp(r):
                b = (r.get("before") or {}).get("median")
                a = r["after"]["median"]
                sl = r["after"].get("slope_per_min")
                # Also detect late rebound heating after an initial brief cool-down dip
                wins = (stability or {}).get("windows") or []
                late_heating = False
                if len(wins) >= 2:
                    t_vals = [(w["t"], w["signals"]["housing"]["median"]) for w in wins if "housing" in (w.get("signals") or {}) and _fin(w["signals"]["housing"].get("median"))]
                    if len(t_vals) >= 2 and (t_vals[-1][0] - t_vals[0][0]) >= 10.0:
                        late_slope = (t_vals[-1][1] - t_vals[-2][1]) / max(0.05, (t_vals[-1][0] - t_vals[-2][0]) / 60.0)
                        late_heating = late_slope >= 0.45 and t_vals[-1][1] > t_vals[-2][1] + 0.15
                if (sl is not None and sl >= 0.45) or late_heating:
                    return ("FAILED", f"Housing continues or resumed heating ({'+' if (sl or 0) >= 0 else ''}{sl or 0:.2f} °C/min; median {a:.1f} °C).", 0.45)
                if (sl is not None and sl <= 0.10) and (b is None or a <= b + 0.5) and post_duration_s >= WINDOW_POLICY["sustained_min_s"]["thermal_provisional"]:
                    return ("PASSED", f"Provisional thermal trend stabilized (slope {sl:+.2f} °C/min, median {a:.1f} °C over {post_duration_s:.0f}s; full thermal soak requires {WINDOW_POLICY['sustained_min_s']['thermal_full_empirical_target_s']:.0f}s).", 0.10)
                return ("MONITORING" if post_duration_s < WINDOW_POLICY["sustained_min_s"]["thermal_provisional"] else "FAILED", f"Thermal stabilization pending (slope {sl or 0:+.2f} °C/min, {a:.1f} °C vs pre {b or 0:.1f} °C).", 0.10)

            running_check("CRIT-THERM-LAG", "Housing thermal stabilization (lag-aware)", "housing", "stabilize_or_cool", 45.0, True, eval_temp)

        # Supply voltage criteria
        if "supply" in cat or "voltage" in cat or "power" in cat:
            v_min, v_max, _ = v_bounds if v_bounds is not None else M.resolve_voltage_bounds(meas=up.get("meas"), ref_summary=ref_vals)

            def eval_volt(r):
                a = r["after"]["median"]
                mad = r["after"].get("mad") or 0.0
                if v_min <= a <= v_max and mad <= 0.8:
                    return ("PASSED", f"Bus voltage inside nominal [{v_min:.1f}, {v_max:.1f}] V ({a:.2f} V, MAD {mad:.2f} V).", 0.8)
                return ("FAILED", f"Bus voltage {a:.2f} V (MAD {mad:.2f} V) remains outside nominal [{v_min:.1f}, {v_max:.1f}] V band.", 0.8)

            running_check("CRIT-BUS-VOLT", "Supply voltage within nominal band", "voltage", "inside_band", 15.0, True, eval_volt)

        # Motion criteria (uses 400 Hz FIFO vib_rms when live, else coarse accel_variability)
        vals_m = (up.get("meas") or {}).get("values") or {}
        mot_k = M.motion_key(mode, vals_m)
        if mode == "PHYSICAL" and mot_k == "accel_variability" and (ba_map.get("vib_rms") or {}).get("after") is not None:
            mot_k = "vib_rms"
        if any(k in cat for k in ("imbalance", "looseness", "vibration", "alignment", "motion")):
            def eval_mot(r):
                b = (r.get("before") or {}).get("median")
                a = r["after"]["median"]
                thr = 0.09 if mode == "SIMULATION" else (0.06 if mot_k == "vib_rms" else 0.08)
                src_note = "400 Hz FIFO vibration RMS" if (mode == "PHYSICAL" and mot_k == "vib_rms") else ("total acceleration variability proxy" if mode == "PHYSICAL" else "simulated vibration RMS")
                if b is not None and (b - a >= 0.04 or a <= thr):
                    return ("PASSED", f"Motion metric ({src_note}) improved ({b:.3f} → {a:.3f} g); does not independently confirm internal bearing repair.", thr)
                if b is not None and a > b + 0.03:
                    return ("FAILED", f"Motion ({src_note}) worsened ({b:.3f} → {a:.3f} g).", thr)
                return ("FAILED", f"Motion deviation ({src_note}) persisted ({a:.3f} g vs pre {b or 0:.3f} g).", thr)

            running_check("CRIT-MOTION", "Supported motion variability reduction", mot_k, "decrease", 20.0, True, eval_mot)

        # Optional comparable-speed acoustic shift check (when INMP441 microphone data exists in pre & post)
        if mode == "PHYSICAL" and "sound_dbfs" in ba_map and any(k in cat for k in ("mechanical", "imbalance", "looseness", "vibration", "alignment", "acoustic", "sound")):
            def eval_sound(r):
                b = (r.get("before") or {}).get("median")
                a = r["after"]["median"]
                if b is None:
                    return ("INCONCLUSIVE", f"Post acoustic level {a:.1f} dBFS (uncalibrated context only; pre baseline missing).", 3.0)
                if comp["demand_changed"]:
                    return ("INCONCLUSIVE", f"Acoustic level {b:.1f} → {a:.1f} dBFS (not comparable across operating demand change).", 3.0)
                if a <= b - 2.5:
                    return ("PASSED", f"Acoustic level decreased {b:.1f} → {a:.1f} dBFS (uncalibrated relative check in comparable regime; not standalone repair proof).", 3.0)
                return ("INCONCLUSIVE", f"Acoustic level {b:.1f} → {a:.1f} dBFS (uncalibrated; contextual check only).", 3.0)

            running_check("CRIT-ACOUSTIC", "Comparable-speed acoustic energy check (uncalibrated dBFS)", "sound_dbfs", "context_only", 15.0, False, eval_sound)

        # Authoritative Page 2 recurrence criterion
        if recurring:
            add_crit("CRIT-NO-RECUR", "No Page 2 recurring abnormality", "anomaly_recurrence", "absent", "episodes", 20.0, True, "FAILED", f"Page 2 reports {len(recurring)} recurring anomaly episode(s): {', '.join(a.get('signature', '') for a in recurring[:2])}.")
        else:
            active_crit_anom = [a for a in anoms if a.get("lifecycle") in ("newly_detected", "persisting") and a.get("severity") in ("warn", "crit")]
            if comp["comparable"] and not active_crit_anom and post_duration_s >= 15.0:
                add_crit("CRIT-NO-RECUR", "No persistent or recurring anomaly", "anomaly_state", "cleared", "count", 15.0, False, "PASSED", "Zero persisting warn/crit or recurring Page 2 anomalies in post window.")
            elif active_crit_anom:
                add_crit("CRIT-NO-RECUR", "No persistent or recurring anomaly", "anomaly_state", "cleared", "count", 15.0, False, "FAILED", f"{len(active_crit_anom)} Page 2 anomaly(s) still active/persisting ({active_crit_anom[0].get('title')}).")

        return criteria

    # ------------------------------------------------------------------ Stability, Expected vs Actual & Verdict Synthesis
    @staticmethod
    def _stability_series(post_rows: Sequence[Dict[str, Any]], signals: Sequence[str]) -> Dict[str, Any]:
        """Compute non-overlapping rolling segments (~5-10 samples each) for stability charting."""
        if len(post_rows) < 6:
            return {"available": False, "windows": [], "reason": "Insufficient post-intervention samples for rolling stability segments."}
        win_n = max(4, min(10, len(post_rows) // 3))
        segs: List[Dict[str, Any]] = []
        for start in range(0, len(post_rows), win_n):
            chunk = post_rows[start:start + win_n]
            if len(chunk) < 3:
                continue
            item: Dict[str, Any] = {"t": round(float(chunk[-1]["t"]), 2), "t_start": round(float(chunk[0]["t"]), 2), "n": len(chunk), "signals": {}}
            for sk in signals:
                st_s = _signal_stats(_extract_series(chunk, sk))
                if st_s:
                    item["signals"][sk] = {"median": st_s["median"], "mad": st_s["mad"], "iqr": st_s["iqr"]}
            if item["signals"]:
                segs.append(item)
        between_block_std = {}
        for sk in ("current", "rpm", "housing", "voltage"):
            vals_s = [w["signals"][sk]["median"] for w in segs if sk in (w.get("signals") or {}) and _fin(w["signals"][sk].get("median"))]
            if len(vals_s) >= 2:
                m_s = sum(vals_s) / len(vals_s)
                between_block_std[sk] = round(math.sqrt(sum((x - m_s) ** 2 for x in vals_s) / len(vals_s)), 4)
        return {"available": len(segs) >= 2, "window_size": win_n, "between_block_std": between_block_std, "windows": segs[:24]}

    def _predicted_vs_actual(self, mode: str, iv: Dict[str, Any], up: Dict[str, Any], post_stats: Dict[str, Any], comp: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Consume Page 3 / Page 4 What-If forecasts vs actual post observations (never creates duplicate forecasts)."""
        ho = iv.get("handover_contract") or {}
        exp = ho.get("expected_improvement")
        pred_refs = ho.get("prediction_refs") or {}
        wf_refs = ho.get("whatif_refs") or []
        pred_state = up["pred"] or {}
        calib = (up["rec_state"] or {}).get("calibration") or {}
        cov = calib.get("observed_thermal_coverage")

        if not exp and not (pred_refs.get("forecast_ids") or []) and not wf_refs:
            # Check simulation C5 prediction_check fallback in SIMULATION mode
            if mode == "SIMULATION":
                svc = getattr(self.diag, "service", None)
                o = getattr(svc, "orch", None) if svc is not None else None
                pcs = o.records("prediction_check") if o is not None else []
                pc = next((x for x in reversed(pcs) if x.get("incident") == iv.get("incident_id")), None)
                if pc and pc.get("rows"):
                    return {
                        "available": True,
                        "comparable": True,
                        "contradicts_prediction": False,
                        "source": "SIMULATION_C5_PREDICTION_CHECK",
                        "thermal_coverage_note": "Simulated internal comparison only; real-world Page 3 physical thermal coverage was 9.1%.",
                        "rows": pc["rows"][:6],
                    }
            return {
                "available": False,
                "comparable": False,
                "contradicts_prediction": False,
                "reason": "No Page 3 forecast or Page 4 What-If outcome linked to this intervention.",
                "thermal_coverage_note": "Predicted benefit is never evidence of actual recovery.",
                "rows": [],
            }

        rows = []
        fcs = pred_state.get("forecasts") or {}
        comp_ok = True if comp is None else bool(comp.get("comparable", False))
        for sk in ("housing", "current", "rpm", "voltage"):
            f = fcs.get(sk)
            obs_a = (post_stats.get(sk) or {}).get("median")
            if f and f.get("available") and obs_a is not None:
                pred_end = f["central"][-1] if f.get("central") else None
                lo_end = f["lo"][-1] if f.get("lo") else None
                hi_end = f["hi"][-1] if f.get("hi") else None
                rows.append({
                    "signal": sk,
                    "unit": f.get("unit", ""),
                    "horizon_s": f.get("effective_horizon_s"),
                    "forecast_generated_at": pred_state.get("generated_at"),
                    "predicted": _r(pred_end, 3),
                    "band": [_r(lo_end, 3), _r(hi_end, 3)],
                    "observed_after": _r(obs_a, 3),
                    "error": _r((obs_a - pred_end) if pred_end is not None else None, 3),
                    "inside_band": bool(lo_end is not None and hi_end is not None and lo_end <= obs_a <= hi_end),
                    "comparable_regime": comp_ok,
                })

        contradicts = bool(rows and not all(r["inside_band"] for r in rows))
        cov_note = (
            f"Page 3 backtest empirical thermal coverage was {cov * 100:.1f}% — prediction intervals are contextual, never proof of recovery."
            if _fin(cov)
            else "Predicted improvement (Page 3/4) is contextual only (empirical Page 3 physical thermal coverage was 9.1%) and never counts as observed recovery."
        )
        return {
            "available": bool(rows or exp),
            "comparable": bool(rows and comp_ok),
            "contradicts_prediction": contradicts,
            "source": f"CONTRACT:{CONTRACT_PAGE4_IN}",
            "whatif_refs": wf_refs,
            "expected_benefit": exp,
            "thermal_coverage_note": cov_note,
            "rows": rows,
        }

    def _determine_verdict(
        self,
        mode: str,
        online: bool,
        iv: Optional[Dict[str, Any]],
        comp: Dict[str, Any],
        criteria: List[Dict[str, Any]],
        three_way: Dict[str, Any],
        ba_rows: List[Dict[str, Any]],
        post_duration_s: float,
        post_n_eff: float,
        up: Dict[str, Any],
        *,
        inv_snap: Optional[Dict[str, Any]] = None,
        n_sessions: int = 1,
    ) -> Tuple[str, str, Dict[str, Any], Dict[str, Any], Dict[str, Any], str]:
        """Compute verdict, plain rationale, 3 verification stages, and attribution scope cleanly."""
        if iv is None:
            return (
                "WAITING_FOR_INTERVENTION",
                "No corrective intervention recorded yet; passive telemetry monitoring remains active without gating manual controls.",
                {"state": "WAITING", "detail": "Needs recorded intervention"},
                {"state": "WAITING", "detail": "Requires immediate stage completion"},
                {"state": "WAITING", "detail": "Awaiting multi-period operation"},
                "observational_only",
            )

        exec_st = str(iv.get("execution_state") or "OPERATOR_REPORTED")
        exec_prov = str(iv.get("execution_provenance") or "OPERATOR_REPORTED")
        if exec_st == "FAILED" or exec_st == "CANCELLED":
            return (
                "NOT_RECOVERED",
                f"Recorded intervention was marked {exec_st.lower()}; no corrective recovery can be claimed.",
                {"state": "FAILED", "detail": f"Execution {exec_st}"},
                {"state": "FAILED", "detail": "Action failed or cancelled"},
                {"state": "UNAVAILABLE", "detail": "No valid execution"},
                "failed_execution",
            )
        if exec_st == "PLANNED":
            return (
                "WAITING_FOR_INTERVENTION",
                "Intervention is only PLANNED (not yet recorded as performed/executed); recovery assessment awaits actual action timestamp.",
                {"state": "WAITING", "detail": "Intervention planned only"},
                {"state": "WAITING", "detail": "Awaiting actual action"},
                {"state": "WAITING", "detail": "Awaiting sustained post-action telemetry"},
                "planned_only",
            )
        if exec_st == "COMMAND_SENT" or exec_prov == "UNCONFIRMED":
            return (
                "INCONCLUSIVE",
                f"Intervention execution is unconfirmed ({exec_st} / {exec_prov}); observed changes cannot be reliably attributed.",
                {"state": "INCONCLUSIVE", "detail": "Execution unconfirmed"},
                {"state": "INCONCLUSIVE", "detail": "Confirm action execution before attribution"},
                {"state": "UNAVAILABLE", "detail": "Unconfirmed intervention"},
                "unconfirmed_execution",
            )

        # Check explicit C5 simulator outcome if present and no contradictory newer recurrence
        c5_out = (iv.get("handover_contract") or {}).get("c5_outcome") or {}
        anom = up["anom"] or {}
        recurring = [a for a in (anom.get("anomalies") or []) if a.get("lifecycle") == "recurring"]

        mand_c = [c for c in criteria if c["mandatory"]]
        passed_m = [c for c in mand_c if c["status"] == "PASSED"]
        failed_m = [c for c in mand_c if c["status"] == "FAILED"]
        unavail_m = [c for c in mand_c if c["status"] == "UNAVAILABLE"]
        mon_m = [c for c in mand_c if c["status"] == "MONITORING"]
        inc_m = [c for c in mand_c if c["status"] == "INCONCLUSIVE"]

        passed_all = [c for c in criteria if c["status"] == "PASSED"]
        failed_all = [c for c in criteria if c["status"] == "FAILED"]

        cat = str((iv.get("category") or "")).lower()
        is_comm_cat = "communication" in cat or "sensor" in cat

        # Disconnected or interrupted monitoring while post window missing/incomplete
        if not online and post_duration_s < 15.0:
            v_str = "WAITING_FOR_POST_EVIDENCE" if post_duration_s <= 0.1 else "MONITORING_INTERRUPTED"
            return (
                v_str,
                "Monitoring interrupted or offline before collecting an adequate post-intervention window.",
                {"state": "INTERRUPTED" if post_duration_s > 0.1 else "WAITING", "detail": f"{post_duration_s:.0f}s observed before link loss"},
                {"state": "INTERRUPTED", "detail": "Fresh telemetry needed cleanly"},
                {"state": "UNAVAILABLE", "detail": "Awaiting session continuity"},
                "interrupted_monitoring",
            )

        if comp["classification"] in ("NOT_COMPARABLE", "DIFFERENT_OPERATING_CONDITION", "INVALID_MEASUREMENT_WINDOW"):
            return (
                "NOT_COMPARABLE",
                comp["reasons"][0] if comp["reasons"] else "Pre- and post-intervention conditions are not comparable.",
                {"state": "INCONCLUSIVE", "detail": comp["classification"].replace("_", " ").lower()},
                {"state": "NOT_COMPARABLE", "detail": "Stopped, offline, or shifted demand forbids confirmed repair verdict"},
                {"state": "UNAVAILABLE", "detail": "Requires comparable loaded run"},
                "non_comparable_regime",
            )

        # Check explicit worsening / deterioration first
        deteriorated = any(
            (r["signal"] == "current" and (r.get("abs_delta_median") or 0.0) >= 0.35 and (r.get("before") or {}).get("median", 0) >= 1.5)
            or (r["signal"] == "housing" and ((r.get("after") or {}).get("slope_per_min", 0) >= 0.8 or ((r.get("abs_delta_median") or 0.0) >= 3.0 and (r.get("after") or {}).get("slope_per_min", 0) >= 0.45)))
            for r in ba_rows
        )
        if deteriorated and failed_all:
            return (
                "DETERIORATED",
                f"Comparable post-intervention measurements worsened ({failed_all[0]['rationale']}).",
                {"state": "DETERIORATED", "detail": failed_all[0]["rationale"]},
                {"state": "FAILED", "detail": "Deterioration observed"},
                {"state": "FAILED", "detail": "Intervention unsuccessful"},
                "deterioration_observed",
            )

        # Authoritative Page 2 recurrence
        if recurring:
            return (
                "RECURRING",
                f"Page 2 detected returning anomaly after earlier improvement ({recurring[0].get('signature')}); historical outcomes are preserved.",
                {"state": "CLEARED_INITIALLY", "detail": "Initial post window assessed before recurrence"},
                {"state": "RECURRING", "detail": f"Recurring anomaly {recurring[0].get('signature')}"},
                {"state": "RECURRING", "detail": "Persistent/recurring episode tracked"},
                "recurring_abnormality",
            )

        if post_duration_s < 1.0:
            return (
                "WAITING_FOR_POST_EVIDENCE",
                "Intervention timestamp recorded; collecting fresh post-intervention samples now.",
                {"state": "WAITING", "detail": "Awaiting post-intervention frames"},
                {"state": "WAITING", "detail": "Minimum observation span pending"},
                {"state": "WAITING", "detail": "Long-term horizon unreached"},
                "awaiting_post_telemetry",
            )

        # Missing mandatory sensor prevents declaring recovery
        if unavail_m and not failed_m:
            return (
                "INCONCLUSIVE",
                f"Mandatory signal(s) unavailable/stale ({', '.join(c['target_measurement'] for c in unavail_m)}); missing sensors never pass recovery criteria.",
                {"state": "LIMITED", "detail": f"Missing: {', '.join(c['target_measurement'] for c in unavail_m)}"},
                {"state": "INCONCLUSIVE", "detail": "Mandatory measurement unavailable"},
                {"state": "UNAVAILABLE", "detail": "Sensor restoration required"},
                "missing_mandatory_evidence",
            )

        if mon_m and not failed_m:
            st_lbl = "EARLY_IMPROVEMENT" if passed_all else "MONITORING"
            return (
                st_lbl,
                f"Monitoring post-intervention behavior ({post_duration_s:.0f}s elapsed; {len(passed_all)} criterion/a passing early checks, full sustained duration pending).",
                {"state": "EARLY_IMPROVEMENT" if passed_all else "MONITORING", "detail": f"{len(passed_all)} passing early check(s)"},
                {"state": "MONITORING", "detail": mon_m[0]["rationale"]},
                {"state": "WAITING", "detail": "Collect sustained windows & cross-session history"},
                "early_monitoring",
            )

        if failed_m and passed_m:
            return (
                "PARTIAL_RECOVERY",
                f"{len(passed_m)}/{len(mand_c)} mandatory criteria improved ({passed_m[0]['name']}), while {failed_m[0]['name']} remains unmet.",
                {"state": "PARTIAL", "detail": passed_m[0]["rationale"]},
                {"state": "PARTIAL_RECOVERY", "detail": failed_m[0]["rationale"]},
                {"state": "MONITORING", "detail": "Monitor unresolved component / return to Page 4 or 5"},
                "partial_symptom_improvement",
            )

        if failed_m and not passed_m:
            return (
                "NOT_RECOVERED",
                f"Comparable post-intervention observations show unmet criteria: {failed_m[0]['rationale']}",
                {"state": "FAILED", "detail": failed_m[0]["rationale"]},
                {"state": "NOT_RECOVERED", "detail": "Recovery criteria remain unmet; review Page 4 or Page 5"},
                {"state": "FAILED", "detail": "Intervention did not resolve targeted condition"},
                "unmet_recovery_criteria",
            )

        if mand_c and len(passed_m) == len(mand_c) and not inc_m:
            if post_n_eff < 3.0 or post_duration_s < 12.0:
                return (
                    "EARLY_IMPROVEMENT",
                    f"Initial post-intervention readings improved ({len(passed_m)} criteria), awaiting sustained duration & effective sample count (n_eff={post_n_eff:.1f}).",
                    {"state": "PASSED", "detail": passed_m[0]["rationale"]},
                    {"state": "MONITORING", "detail": f"Observing persistence ({post_duration_s:.0f}s elapsed, n_eff={post_n_eff:.1f})"},
                    {"state": "WAITING", "detail": "Long-term check pending"},
                    "immediate_improvement",
                )
            # Determine exact attribution scope so sensor/comm/sim/operator are never conflated with physical repair!
            if is_comm_cat or (criteria and criteria[0]["criterion_id"] == "CRIT-COMM-FRESH"):
                attr = "communication_or_sensor_restoration"
                verdict_txt = f"Verified measurement/link restoration across {post_duration_s:.0f}s (establishes restored telemetry continuity, not proof of physical motor overhaul)."
            elif mode == "SIMULATION":
                attr = "simulated_recovery"
                verdict_txt = f"Simulated criteria satisfied across {post_duration_s:.0f}s (n_eff={post_n_eff:.1f}); simulator evidence only, never hardware proof."
            elif iv.get("execution_provenance") == "OPERATOR_REPORTED":
                attr = "observed_symptom_improvement_operator_reported"
                verdict_txt = f"Sustained symptom improvement across {post_duration_s:.0f}s following operator-reported intervention; independent fault repair remains unconfirmed without physical confirmation."
            elif iv.get("execution_provenance") == "DEVICE_COMMAND":
                # The action was a command to the drive (a speed change or a stop). A different operating point can ease vibration, current or heat by
                # itself, so criteria passing afterwards show the symptom eased, not that a fault was repaired. Never reported as RECOVERED.
                attr = "observed_symptom_improvement_after_commanded_change"
                verdict_txt = (f"Symptom improvement across {post_duration_s:.0f}s after a commanded change to the drive. The new operating point can ease symptoms "
                               "by itself, so repair of the underlying fault is not established.")
            else:
                attr = "verified_symptom_improvement"
                verdict_txt = f"All {len(passed_m)} mandatory criteria satisfied across {post_duration_s:.0f}s ({comp['classification'].lower()})."

            lt_verified = bool(
                n_sessions >= WINDOW_POLICY["long_term_min_sessions"]
                or post_duration_s >= WINDOW_POLICY["long_term_single_session_s"]
            )
            lt_state = "RECOVERED_MULTI_SESSION" if lt_verified else ("MONITORING_ACROSS_SESSIONS" if n_sessions == 1 else "MONITORING")
            lt_detail = (
                f"Sustained across {n_sessions} compatible session(s) / {post_duration_s:.0f}s without recurrence."
                if lt_verified
                else f"Single window observed ({post_duration_s:.0f}s); collect >= {WINDOW_POLICY['long_term_min_sessions']} compatible sessions or >= {WINDOW_POLICY['long_term_single_session_s']:.0f}s before claiming long-term recovery."
            )
            unresolved_cause = str((inv_snap or {}).get("hypothesis_status") or "") == "CONFIRMED_UNRESOLVED"
            if unresolved_cause or failed_all or inc_m:
                if attr == "observed_symptom_improvement_operator_reported":
                    attr = "observed_symptom_improvement_unresolved_cause"
                return (
                    "IMPROVED",
                    f"Symptom improvement observed ({post_duration_s:.0f}s), while unresolved cause/secondary warning remains ({failed_all[0]['rationale'] if failed_all else 'hypothesis unresolved'}).",
                    {"state": "PASSED", "detail": f"{len(passed_m)} mandatory criteria passed initially"},
                    {"state": "IMPROVED", "detail": f"Sustained symptom relief ({post_duration_s:.0f}s), underlying cause/warning open"},
                    {"state": lt_state, "detail": lt_detail},
                    attr,
                )
            if attr == "observed_symptom_improvement_after_commanded_change":
                return (
                    "IMPROVED",
                    verdict_txt,
                    {"state": "PASSED", "detail": f"{len(passed_m)} mandatory criteria passed initially"},
                    {"state": "IMPROVED", "detail": f"Sustained symptom relief ({post_duration_s:.0f}s) at the commanded operating point; fault repair unconfirmed"},
                    {"state": lt_state, "detail": lt_detail},
                    attr,
                )
            return (
                "RECOVERED",
                verdict_txt,
                {"state": "PASSED", "detail": f"{len(passed_m)} criteria passed initially"},
                {"state": "RECOVERED", "detail": f"Sustained over {post_duration_s:.0f}s (n_eff={post_n_eff:.1f})"},
                {"state": lt_state, "detail": lt_detail},
                attr,
            )

        if c5_out and c5_out.get("outcome") in ("RECOVERED", "UNRESOLVED", "HUMAN_INSPECTION_REQUIRED", "INCONCLUSIVE") and not criteria:
            return (
                str(c5_out["outcome"]),
                f"C5 simulator assessment recorded {c5_out['outcome']} ({', '.join(c5_out.get('reasons') or [])}).",
                {"state": str(c5_out["outcome"]), "detail": "C5 simulator check"},
                {"state": str(c5_out["outcome"]), "detail": f"n_fresh={c5_out.get('n_fresh', 0)}"},
                {"state": "SIMULATED", "detail": "Single simulator run"},
                "simulated_recovery",
            )

        return (
            "INCONCLUSIVE",
            "Available post-intervention evidence is mixed or insufficient to establish sustained recovery.",
            {"state": "INCONCLUSIVE", "detail": "Mixed or sparse signals"},
            {"state": "INCONCLUSIVE", "detail": "Gather additional valid samples under comparable load"},
            {"state": "UNAVAILABLE", "detail": "Insufficient evidence"},
            "inconclusive_evidence",
        )

    # ------------------------------------------------------------------ Page 7 Handover Builder
    def _build_p7_handover(
        self,
        mode: str,
        st: _ModeRecStore,
        rec: Dict[str, Any],
        inv_snap: Optional[Dict[str, Any]],
        ref_info: Dict[str, Any],
    ) -> Dict[str, Any]:
        verdict = rec["verdict"]
        exec_st = rec.get("execution_state")
        exec_prov = rec.get("execution_provenance")
        hyp_conf = (inv_snap or {}).get("confirmation_provenance") == "HUMAN_CONFIRMED"
        comp_ok = (rec.get("comparability") or {}).get("comparable", False)
        post_cov = rec.get("post_coverage_s", 0.0)

        if verdict == "RECURRING":
            suit = "recurrence_evidence"
        elif mode == "SIMULATION":
            suit = "simulation_outcome"
        elif verdict == "NOT_COMPARABLE" or exec_st in ("PLANNED", "FAILED", "CANCELLED") or exec_prov == "UNCONFIRMED":
            suit = "not_suitable_for_learning"
        elif exec_prov == "OPERATOR_REPORTED":
            suit = "operator_reported_outcome" if verdict in ("RECOVERED", "PARTIAL_RECOVERY", "NOT_RECOVERED", "DETERIORATED") else "unverified_observation"
        elif verdict == "RECOVERED" and comp_ok and hyp_conf:
            suit = "verified_intervention_effectiveness"
        elif verdict == "RECOVERED" and comp_ok:
            suit = "verified_symptom_improvement"
        elif verdict == "PARTIAL_RECOVERY":
            suit = "partial_recovery_evidence"
        elif verdict in ("NOT_RECOVERED", "DETERIORATED") and comp_ok:
            suit = "failed_intervention_evidence"
        else:
            suit = "unverified_observation"

        # Strict eligibility safeguards requested by Section 23 / 33 + Page 7 Hardening
        elig_reasons: List[str] = []
        if mode != "PHYSICAL":
            elig_reasons.append("Simulation mode evidence never enters physical model training or physical healthy reference.")
        if exec_prov == "OPERATOR_REPORTED":
            elig_reasons.append("Operator-reported physical intervention lacks independent execution confirmation.")
        elif exec_prov == "UNCONFIRMED" or exec_st in ("PLANNED", "FAILED", "CANCELLED", "COMMAND_SENT"):
            elig_reasons.append(f"Intervention execution state/provenance ({exec_st}/{exec_prov}) is unsuitable for supervised training.")
        if not hyp_conf:
            elig_reasons.append("Page 5 diagnosis hypothesis lacks independent HUMAN_CONFIRMED provenance.")
        if not comp_ok:
            elig_reasons.append("Pre/post operating conditions or hardware identities were not comparable.")
        if rec.get("stopped_motor_guard"):
            elig_reasons.append("Stopped or zero-motion guard active; stopped telemetry never yields healthy reference.")
        if post_cov < 20.0:
            elig_reasons.append(f"Observation duration ({post_cov:.1f}s) below 20s minimum for learning eligibility.")
        if verdict == "RECURRING":
            elig_reasons.append("Recurring abnormality reported by Page 2.")
        if rec.get("attribution_scope") in ("communication_or_sensor_restoration", "non_comparable_regime", "observed_symptom_improvement_unresolved_cause"):
            elig_reasons.append(f"Attribution scope ({rec.get('attribution_scope')}) does not prove physical fault repair.")

        physical_training_eligible = bool(
            mode == "PHYSICAL"
            and suit == "verified_intervention_effectiveness"
            and hyp_conf
            and comp_ok
            and post_cov >= 20.0
            and not rec.get("stopped_motor_guard")
            and rec.get("attribution_scope") not in ("communication_or_sensor_restoration", "non_comparable_regime", "observed_symptom_improvement_unresolved_cause")
        )
        candidate_healthy_eligible = bool(
            verdict == "RECOVERED"
            and comp_ok
            and post_cov >= 30.0
            and not rec.get("stopped_motor_guard")
            and mode == "PHYSICAL"
            and exec_prov not in ("OPERATOR_REPORTED", "UNCONFIRMED")
        )

        # Prevent duplicate identical evidence inflating Page 7 learning store
        fp = _sig_digest({
            "iid": rec.get("intervention_id"),
            "verdict": verdict,
            "digest": rec.get("evidence_digest"),
            "suit": suit,
        })
        prior_rec_id = st.seen_p7_fingerprints.get(fp)
        duplicate_of = prior_rec_id if (prior_rec_id and prior_rec_id != rec["recovery_id"]) else None
        if not prior_rec_id:
            st.seen_p7_fingerprints[fp] = rec["recovery_id"]
        if duplicate_of:
            elig_reasons.append(f"Content fingerprint duplicates {duplicate_of}; deduplicated to prevent training-set inflation.")
            physical_training_eligible = False
            candidate_healthy_eligible = False

        existing_ho = st.handovers_p7.get(rec["recovery_id"])
        if existing_ho and existing_ho.get("handover_id"):
            ho_id = existing_ho["handover_id"]
        else:
            st.ho_seq += 1
            ho_id = f"HO7-{mode[:3]}-{st.ho_seq:04d}"

        pre_sum = {r["signal"]: r["before"] for r in (rec.get("before_after") or []) if r.get("before")}
        post_sum = {r["signal"]: r["after"] for r in (rec.get("before_after") or []) if r.get("after")}
        motion_acoustic_deltas: Dict[str, Any] = {}
        for r in (rec.get("before_after") or []):
            sk = r.get("signal")
            if sk in ("vib_rms", "vib_o1", "accel_variability", "sound_dbfs") and (r.get("before") or r.get("after")):
                entry: Dict[str, Any] = {
                    "unit": r.get("unit"),
                    "provenance": r.get("provenance"),
                    "before_median": (r.get("before") or {}).get("median"),
                    "after_median": (r.get("after") or {}).get("median"),
                    "abs_delta_median": r.get("abs_delta_median"),
                    "pct_delta_median": r.get("pct_delta_median"),
                }
                if sk == "sound_dbfs":
                    entry["uncalibrated"] = True
                motion_acoustic_deltas[sk] = entry
        if motion_acoustic_deltas:
            post_sum["motion_acoustic_deltas"] = motion_acoustic_deltas

        ho = {
            "contract_version": CONTRACT_PAGE7_OUT,
            "handover_id": ho_id,
            "recovery_id": rec["recovery_id"],
            "record_version": rec.get("record_version", 1),
            "intervention_id": rec.get("intervention_id"),
            "investigation_snapshot_id": (inv_snap or {}).get("snapshot_id"),
            "investigation_snapshot_digest": (inv_snap or {}).get("digest") or (inv_snap or {}).get("snapshot_digest"),
            "incident_id": rec.get("incident_id"),
            "device_id": rec.get("device_id"),
            "session_id": rec.get("session_id"),
            "mode": mode,
            "confirmed_or_suspected_status": (inv_snap or {}).get("hypothesis_status", "INSUFFICIENT_EVIDENCE"),
            "confirmation_provenance": (inv_snap or {}).get("confirmation_provenance", "UNCONFIRMED_SUSPECTED_ONLY"),
            "execution_provenance": exec_prov,
            "recovery_verdict": verdict,
            "attribution_scope": rec.get("attribution_scope"),
            "pre_intervention_evidence": pre_sum,
            "post_intervention_evidence": post_sum,
            "comparability": rec.get("comparability"),
            "statistical_stability": rec.get("stability"),
            "observation_coverage_s": post_cov,
            "stability_available": bool((rec.get("stability") or {}).get("available")),
            "reference_compatible": bool(ref_info.get("available") and ref_info.get("validated") and ref_info.get("compatible", True)),
            "reference_version": ref_info.get("version"),
            "recurrence_present": verdict == "RECURRING",
            "recurrence_refs": rec.get("recurrence_refs") or [],
            "criteria_summary": [{"id": c["criterion_id"], "status": c["status"], "signal": c["target_measurement"]} for c in (rec.get("criteria") or [])],
            "data_quality_limitations": rec.get("limitations") or [],
            "verification_method": rec.get("verification_method"),
            "policy_version": POLICY_VERSION,
            "learning_suitability": "not_suitable_for_learning" if duplicate_of else suit,
            "eligible_for_physical_model_training": physical_training_eligible,
            "eligible_candidate_healthy_reference": candidate_healthy_eligible,
            "eligibility_reasons": elig_reasons if elig_reasons else ["All physical, comparability, duration, and independent confirmation criteria satisfied."],
            "content_fingerprint": fp,
            "duplicate_of": duplicate_of,
            "future_label_leakage_guarded": True,
            "auto_retrain_permitted": False,
            "evidence_digest": rec.get("evidence_digest"),
        }
        st.handovers_p7[rec["recovery_id"]] = copy.deepcopy(ho)
        return ho

    # ------------------------------------------------------------------ Public API: Evaluate, Manual Verify, Re-evaluate
    def state(self, mode: str) -> Dict[str, Any]:
        return self.evaluate(mode, force=False)

    def evaluate(
        self,
        mode: str,
        *,
        intervention_id: Optional[str] = None,
        incident_id: Optional[str] = None,
        window_start_t: Optional[float] = None,
        window_end_t: Optional[float] = None,
        custom_label: str = "",
        force: bool = False,
        trigger: str = "passive_monitor",
    ) -> Dict[str, Any]:
        mode = self._mode(mode)
        up = self._read_upstream(mode, include_heavy=False)  # upstream reads before the engine lock
        with self._mu:
            st = self._modes[mode]
            now = self.wall()
            meas = up["meas"]
            vals = meas.get("values") or {}
            online = bool(meas.get("handshake") and meas.get("telemetry_fresh") and vals) if mode == "PHYSICAL" else bool(meas.get("running") and meas.get("sim_t") is not None)
            stamp = meas.get("analysis_stamp", meas.get("last_rx_unix")) if mode == "PHYSICAL" else meas.get("sim_t")
            sess_now = self._session_id(mode)

            if mode == "SIMULATION" and sess_now and st.last_session_id and sess_now != st.last_session_id:
                st.cache_key = None
                st.selected_intervention_id = None
                st.selected_record_id = None
            st.last_session_id = sess_now

            ivs = self._collect_interventions(mode, up)
            inc_match_iv = next((x["intervention_id"] for x in ivs if incident_id and x.get("incident_id") == incident_id), None)
            sel_iv = next((x for x in ivs if x["intervention_id"] == st.selected_intervention_id), None)
            if intervention_id:
                target_iv_id = intervention_id
            elif incident_id and inc_match_iv and (sel_iv is None or sel_iv.get("incident_id") != incident_id):
                target_iv_id = inc_match_iv
            else:
                target_iv_id = st.selected_intervention_id or inc_match_iv or (ivs[0]["intervention_id"] if ivs else None)
            iv = next((x for x in ivs if x["intervention_id"] == target_iv_id), ivs[0] if ivs else None)
            is_custom_win = bool(_fin(window_start_t) and _fin(window_end_t))

            ref_ver_key = getattr(getattr(getattr(self.diag, "service", None), "references", None), "active_version", None) if mode == "PHYSICAL" else None
            edge_rows = self._edge_rows(mode, meas)
            edge_sig = (len(edge_rows), edge_rows[-1]["t"] if edge_rows else None, edge_rows[-1]["state"] if edge_rows else None)
            cache_key = (mode, online, stamp, sess_now, target_iv_id, len(ivs), len(st.records), len((up["anom"] or {}).get("anomalies") or []), ref_ver_key, edge_sig)
            if not force and not is_custom_win and st.cache_key == cache_key and st.cache_value is not None:
                return clone(st.cache_value)

            if iv is not None:
                up["pred"] = self.diag.prediction.state(mode, horizon_s=60) if hasattr(self.diag, "prediction") else {}
                up["rec_state"] = self.diag.recommendation.state(mode) if hasattr(self.diag, "recommendation") else {}
                up["inv_state"] = self.diag.investigation.state(mode) if hasattr(self.diag, "investigation") else {}

            rows = self._window_rows(mode)
            anom = up["anom"] or {}
            sq = anom.get("sensor_quality") or {}
            miss_sig = sorted(x["signal"] if isinstance(x, dict) else str(x) for x in (sq.get("unavailable") or sq.get("missing_signals") or []))
            stale_sig = sorted(x["signal"] if isinstance(x, dict) else str(x) for x in (sq.get("stale") or sq.get("stale_signals") or []))

            # If no intervention is recorded, still build passive observational summary cleanly
            if iv is None:
                ref_info = self._healthy_reference(mode, {"device_id": meas.get("device_id")}, up)
                obs_keys = ("rpm", "current", "voltage", "housing", "power", "vib_rms", "accel_variability", "vib_o1", "sound_dbfs") if mode == "PHYSICAL" else ("rpm", "current", "voltage", "housing", "power", "vib_rms")
                obs_stats = {
                    sk: _signal_stats(_extract_series(rows[-60:], sk))
                    for sk in obs_keys
                }
                obs_stats = {k: v for k, v in obs_stats.items() if v is not None}
                vals_now = (meas or {}).get("values") or {}
                cmd_now = (meas or {}).get("command_status") or {}
                op_class = up.get("op_class") or (anom or {}).get("operating_classification") or classify_operating_severity(
                    rpm=(vals_now.get("rpm") or {}).get("value"),
                    requested_rpm=cmd_now.get("requested_rpm"),
                    pwm_saturated=bool(cmd_now.get("pwm_saturated")),
                    stop_reason=(meas or {}).get("stop_reason"),
                    online=bool(online),
                )
                payload = {
                    "mode": mode,
                    "generated_at": now,
                    "online": online,
                    "device_id": meas.get("device_id") if mode == "PHYSICAL" else "SIMULATOR",
                    "session_id": sess_now,
                    "operating_envelope": operating_envelope_dict(),
                    "operating_classification": op_class,
                    "overall": {
                        "verdict": "WAITING_FOR_INTERVENTION",
                        "label": "Waiting for recorded intervention — passive monitoring active",
                        "tone": op_class["tone"] if op_class["tier"] in ("WARNING", "CRITICAL") else ("info" if online else "off"),
                        "severity_tier": op_class["tier"],
                        "attribution_scope": "observational_only",
                    },
                    "summary": {
                        "what": "No corrective intervention recorded yet",
                        "why": "Page 6 evaluates actual motor effectiveness only after an intervention is recorded (Page 4 or Incident Registry). Direct manual controls remain unblocked.",
                        "changed": "Observational baseline statistics active without intervention attribution.",
                        "next": "Record a planned or performed corrective option in Action Recommendations or inspect past records.",
                    },
                    "selected_intervention_id": None,
                    "interventions": ivs,
                    "current_record": None,
                    "observational_signals": obs_stats,
                    "before_after": [],
                    "three_way_comparison": {"available": bool(ref_info.get("available")), "reference_version": ref_info.get("version"), "reference_provenance": ref_info.get("provenance"), "note": ref_info.get("reason") or "Awaiting intervention baseline.", "signals": []},
                    "criteria": [],
                    "heatmap": {"rows": [], "columns": [], "values": [], "cell_notes": []},
                    "predicted_vs_actual": {"available": False, "rows": [], "reason": "No linked intervention."},
                    "edge_comparison": {
                        "available": bool(edge_rows),
                        "advisory": True,
                        "verdict": "not_assessable",
                        "reason": "No linked intervention recorded yet.",
                        "before": None,
                        "after": None,
                        "before_state": edge_rows[-1]["state"] if edge_rows else "UNAVAILABLE",
                        "after_state": "UNAVAILABLE",
                        "same_regime": False,
                        "pre_samples": 0,
                        "post_samples": 0,
                        "delta": None,
                        "ratio": None,
                        "note": "Supporting acoustic neural context only (unfamiliarity vs healthy reference); never alters the recovery verdict or confirms mechanical repair.",
                    },
                    "stability": {"available": False, "windows": []},
                    "series": self._compact_series(rows[-120:]),
                    "timeline": st.events[-40:],
                    "history": [self._slim_history_record(r) for r in reversed(st.records[-25:])],
                    "revisions": list(reversed(st.revisions[-30:])),
                    "healthy_reference": ref_info,
                    "page7_handover": None,
                    "sensor_quality": {**sq, "missing_signals": miss_sig, "stale_signals": stale_sig},
                    "engine_meta": {"version": ENGINE_VERSION, "policy_version": POLICY_VERSION, "page4_contract": CONTRACT_PAGE4_IN, "page5_contract": CONTRACT_PAGE5_IN, "page7_contract": CONTRACT_PAGE7_OUT, "physical_autonomy_enabled": False},
                }
                st.cache_key = cache_key
                st.cache_value = clone(payload)
                return payload

            iid = iv["intervention_id"]
            st.selected_intervention_id = iid
            ho4 = iv.get("handover_contract") or {}
            if mode == "SIMULATION":
                sim_t_int = iv.get("actual_intervention_sim_t") or ho4.get("actual_intervention_sim_t")
                if _fin(sim_t_int):
                    t_int = float(sim_t_int)
                else:
                    raw_t = iv.get("actual_intervention_at") or iv.get("planned_at") or now
                    t_int = float(raw_t) if float(raw_t) < 1e7 else float((ho4.get("pre_intervention_telemetry_refs") or {}).get("window_end_t") or (rows[-1]["t"] if rows else 0.0))
            else:
                t_int = iv.get("actual_intervention_at") or iv.get("planned_at") or now
            inv_snap, inv_mismatches = self._resolve_investigation_snapshot(mode, iv, st)
            ref_info = self._healthy_reference(mode, iv, up)

            # Freeze pre-intervention window stats once per intervention (immutable!)
            pre_cached = st.pre_snapshots.get(iid)
            if pre_cached is None:
                pre_rows = [r for r in rows if r["t"] <= t_int]
                if not pre_rows and ho4.get("pre_intervention_window"):
                    # Synthesize point summary from Page 4's frozen handover contract if telemetry buffer scrolled
                    pw = ho4["pre_intervention_window"]
                    pre_stats = {}
                    for sk in ("rpm", "current", "voltage", "housing", "power", "vib_rms", "accel_variability", "vib_o1", "sound_dbfs"):
                        sv = (pw.get("signals") or {}).get(sk) or {}
                        if _fin(sv.get("mean")):
                            pre_stats[sk] = {"n": int(pw.get("sample_count") or 1), "n_eff": 1.0, "span_s": 0.0, "mean": float(sv["mean"]), "median": float(sv["mean"]), "std": float(sv.get("std") or 0.0), "mad": float(sv.get("std") or 0.0)}
                else:
                    pre_rows_w = [r for r in pre_rows if r["t"] >= t_int - 60.0] or pre_rows[-40:]
                    stat_keys = ("rpm", "current", "voltage", "housing", "power", "duty", "vib_rms", "accel_variability", "vib_o1", "sound_dbfs") if mode == "PHYSICAL" else ("rpm", "current", "voltage", "housing", "power", "duty", "vib_rms")
                    pre_stats = {
                        sk: _signal_stats(_extract_series(pre_rows_w, sk))
                        for sk in stat_keys
                    }
                    pre_stats = {k: v for k, v in pre_stats.items() if v is not None}
                pre_edge_all = [r for r in edge_rows if r["t"] <= t_int]
                pre_edge_w = [r for r in pre_edge_all if r["t"] >= t_int - 60.0] or pre_edge_all[-40:]
                pre_edge_scores = [r["score"] for r in pre_edge_w if r["score"] is not None and r["state"] in ("NORMAL", "SUSPECT", "ANOMALY")]
                pre_cached = {
                    "frozen_at": now,
                    "t_int": t_int,
                    "operating_state": ((up["anom"] or {}).get("operating_context") or {}).get("operating_state"),
                    "window_start_t": pre_rows[0]["t"] if pre_rows else (ho4.get("pre_intervention_telemetry_refs") or {}).get("window_start_t"),
                    "window_end_t": t_int,
                    "stats": pre_stats,
                    "edge_pre": {
                        "before_score": _r(_percentile(sorted(pre_edge_scores), 0.5), 4) if pre_edge_scores else None,
                        "before_state": pre_edge_w[-1]["state"] if pre_edge_w else "UNAVAILABLE",
                        "pre_samples": len(pre_edge_scores),
                    },
                }
                st.pre_snapshots[iid] = copy.deepcopy(pre_cached)

            if sess_now:
                seen_s = st.intervention_sessions.setdefault(iid, [])
                if sess_now not in seen_s and online:
                    seen_s.append(sess_now)
            n_sessions = max(1, len(st.intervention_sessions.get(iid) or []))

            pre_stats = pre_cached["stats"]
            cat_str = str((inv_snap or {}).get("hypothesis_category") or iv.get("category") or "custom").lower()
            if "communication" in cat_str or "sensor" in cat_str:
                settle_target_s = WINDOW_POLICY["settle_cut_by_category_s"]["communication_or_sensor"]
            elif "thermal" in cat_str or "cooling" in cat_str or "heat" in cat_str:
                settle_target_s = WINDOW_POLICY["settle_cut_by_category_s"]["thermal_lag_provisional"]
            else:
                settle_target_s = WINDOW_POLICY["settle_cut_by_category_s"]["electrical_or_speed"]

            if is_custom_win:
                post_rows = [r for r in rows if float(window_start_t) <= r["t"] <= float(window_end_t)]
                settle_cut_edge = float(window_start_t)
            else:
                # Strict causal post window: ONLY samples after intervention timestamp + settle check (clock-rollback safe)
                post_raw = [r for r in rows if r["t"] > t_int]
                span_raw = (post_raw[-1]["t"] - t_int) if (post_raw and post_raw[-1]["t"] >= post_raw[0]["t"]) else 0.0
                if span_raw <= 0.0 and edge_rows:
                    edge_post_raw = [r for r in edge_rows if r["t"] > t_int]
                    span_raw = (edge_post_raw[-1]["t"] - t_int) if (edge_post_raw and edge_post_raw[-1]["t"] >= edge_post_raw[0]["t"]) else 0.0
                settle_cut = t_int + (settle_target_s if span_raw >= WINDOW_POLICY["settle_activation_span_s"] else 0.0)
                settle_cut_edge = settle_cut
                post_rows = [r for r in post_raw if r["t"] >= settle_cut] or post_raw

            post_stat_keys = ("rpm", "current", "voltage", "housing", "power", "duty", "vib_rms", "accel_variability", "vib_o1", "sound_dbfs") if mode == "PHYSICAL" else ("rpm", "current", "voltage", "housing", "power", "duty", "vib_rms")
            post_stats = {
                sk: _signal_stats(_extract_series(post_rows, sk))
                for sk in post_stat_keys
            }
            post_stats = {k: v for k, v in post_stats.items() if v is not None}

            post_dur = max(0.0, (post_rows[-1]["t"] - post_rows[0]["t"]) if len(post_rows) >= 2 else (float(len(post_rows)) if post_rows else 0.0))
            post_neff_fast = [v["n_eff"] for k, v in post_stats.items() if k != "housing" and _fin(v.get("n_eff"))]
            post_neff_vals = post_neff_fast or [v["n_eff"] for v in post_stats.values() if _fin(v.get("n_eff"))]
            post_neff = min(post_neff_vals) if post_neff_vals else 0.0
            valid_rows_cnt = sum(1 for r in post_rows if r.get("valid"))
            post_coverage_pct = (100.0 * valid_rows_cnt / max(1, len(post_rows))) if post_rows else None

            overlaps = []
            for other in ivs:
                if other["intervention_id"] == iid:
                    continue
                if sess_now and other.get("session_id") and other.get("session_id") != sess_now:
                    continue
                o_t = other.get("actual_intervention_sim_t") if mode == "SIMULATION" else None
                if not _fin(o_t):
                    raw_ot = other.get("actual_intervention_at")
                    o_t = raw_ot if (_fin(raw_ot) and (mode != "SIMULATION" or float(raw_ot) < 1e7)) else None
                if _fin(o_t) and float(o_t) > t_int:
                    overlaps.append(other["intervention_id"])

            comp = self._assess_comparability(
                mode, online, iv, pre_stats, post_stats, inv_mismatches, overlaps,
                up=up, pre_op_state=pre_cached.get("operating_state"), post_coverage_pct=post_coverage_pct,
            )
            v_bounds = M.resolve_voltage_bounds(meas=up.get("meas"), history=rows, ref_summary=ref_info.get("values"))
            v_min, v_max, _ = v_bounds
            ba_rows, three_way = self._compute_before_after_and_threeway(mode, pre_stats, post_stats, ref_info, comp)
            stab_mot = "vib_rms" if (mode == "SIMULATION" or "vib_rms" in post_stats) else "accel_variability"
            stability = self._stability_series(post_rows, ("current", "rpm", "voltage", "housing", stab_mot))
            criteria = self._evaluate_criteria(mode, iv, inv_snap, up, comp, ba_rows, ref_info, post_dur, stability=stability, v_bounds=v_bounds)
            pva = self._predicted_vs_actual(mode, iv, up, post_stats, comp=comp)
            edge_comp = self._compute_edge_comparison(
                online=online,
                t_int=t_int,
                settle_cut=settle_cut_edge,
                is_custom_win=is_custom_win,
                window_start_t=window_start_t,
                window_end_t=window_end_t,
                comp=comp,
                edge_rows=edge_rows,
                pre_edge_cached=pre_cached.get("edge_pre"),
            )

            verdict, verdict_reason, st_imm, st_sust, st_long, attr_scope = self._determine_verdict(
                mode, online, iv, comp, criteria, three_way, ba_rows, post_dur, post_neff, up,
                inv_snap=inv_snap, n_sessions=n_sessions,
            )

            # Build heatmap (Criteria / Signals vs Pre / Early Post / Sustained Post / Ref Gap)
            hm_rows: List[str] = []
            hm_cols = ["Post vs Pre", "Ref Gap Closure", "Stability", "Data Coverage"]
            hm_vals: List[List[Optional[float]]] = []
            hm_notes: List[List[str]] = []
            for r in ba_rows:
                sk = r["signal"]
                hm_rows.append(r["label"])
                # Signed improvement index [-1, +1] specific to signal fault direction
                eff = r.get("effect_size_mad")
                imp_v = None
                if eff is not None:
                    if sk in ("current", "housing", "power", "vib_rms", "vib_o1", "accel_variability"):
                        imp_v = round(_clamp(-eff / 3.0, -1.0, 1.0), 2)
                    elif sk == "rpm":
                        b_m = (r.get("before") or {}).get("median")
                        imp_v = round(_clamp((eff / 3.0) if (b_m is not None and b_m < 1400.0) else (0.5 if abs(eff) < 1.0 else -abs(eff) / 4.0), -1.0, 1.0), 2)
                    elif sk == "voltage":
                        imp_v = round(_clamp(0.4 if v_min <= (r.get("after") or {}).get("median", 0) <= v_max else -0.6, -1.0, 1.0), 2)
                    elif sk == "sound_dbfs":
                        imp_v = None
                gc = _clamp(r["gap_closure"], -1.0, 1.0) if r.get("gap_closure") is not None else None
                stab_v = 1.0 if (r.get("after") and (r["after"].get("lag1_r", 0) is not None) and r["after"]["n_eff"] >= 3 and not comp["motor_stopped"]) else (0.2 if r.get("after") else None)
                cov_v = round(_clamp(post_dur / 30.0, -1.0, 1.0), 2) if r.get("after") else None
                hm_vals.append([imp_v, round(gc, 2) if gc is not None else None, stab_v, cov_v])
                hm_notes.append([
                    f"Median Δ={r.get('abs_delta_median')} {r['unit']}" if r.get("abs_delta_median") is not None else "Unavailable",
                    f"Gap closure={r.get('gap_closure')}" if r.get("gap_closure") is not None else "No compatible validated reference",
                    f"n_eff={r['after']['n_eff']}, std={r['after']['std']}" if r.get("after") else "Unavailable",
                    f"Duration {post_dur:.1f}s (n={r['after']['n'] if r.get('after') else 0})",
                ])

            limitations: List[str] = list(comp.get("reasons") or [])
            if not ref_info.get("validated"):
                limitations.append(ref_info.get("reason") or "Validated healthy reference unavailable.")
            if mode == "SIMULATION":
                limitations.append("Simulated intervention telemetry; never counts as physical motor repair proof.")
            elif iv.get("execution_provenance") == "OPERATOR_REPORTED":
                limitations.append("Operator-reported physical intervention; device execution is not independently telemetered.")
            elif iv.get("execution_provenance") == "DEVICE_COMMAND":
                limitations.append("The action was a command to the drive. Relief at a changed operating point is not proof that the underlying fault was repaired.")

            # Persist versioned record cleanly without overwriting historical records when status transitions
            existing = next((rec for rec in reversed(st.records) if rec.get("intervention_id") == iid and not rec.get("is_custom_exploratory")), None)
            prev_verdict = existing.get("verdict") if existing else None
            need_new_ver = bool(
                is_custom_win
                or existing is None
                or prev_verdict != verdict
                or trigger in ("manual_verify", "historical_reevaluation")
            )
            digest = _sig_digest({"verdict": verdict, "iid": iid, "crit": [(c["criterion_id"], c["status"]) for c in criteria], "ba": [(r["signal"], r.get("abs_delta_median")) for r in ba_rows]})

            record_body = {
                "recovery_id": existing["recovery_id"] if (existing and not is_custom_win and prev_verdict == verdict and trigger == "passive_monitor") else f"REC6-{mode[:3]}-{st.rec_seq + 1:04d}",
                "record_version": (int(existing.get("record_version") or 1) + (1 if (existing and need_new_ver and not is_custom_win) else 0)) if existing else 1,
                "parent_recovery_id": existing["recovery_id"] if (existing and prev_verdict != verdict) else None,
                "is_custom_exploratory": is_custom_win,
                "exploratory_label": custom_label if is_custom_win else None,
                "mode": mode,
                "intervention_id": iid,
                "recommendation_id": iv.get("recommendation_id"),
                "investigation_id": (inv_snap or {}).get("investigation_id"),
                "investigation_snapshot_id": (inv_snap or {}).get("snapshot_id"),
                "incident_id": iv.get("incident_id"),
                "device_id": iv.get("device_id"),
                "session_id": iv.get("session_id") or sess_now,
                "action_description": iv.get("action_description"),
                "execution_state": iv.get("execution_state"),
                "execution_provenance": iv.get("execution_provenance"),
                "actual_intervention_at": t_int,
                "pre_window": {"start_t": pre_cached.get("window_start_t"), "end_t": pre_cached.get("window_end_t")},
                "post_window": {"start_t": round(post_rows[0]["t"], 2) if post_rows else None, "end_t": round(post_rows[-1]["t"], 2) if post_rows else None},
                "post_coverage_s": round(post_dur, 2),
                "post_n_samples": len(post_rows),
                "post_n_eff": post_neff,
                "healthy_reference_version": ref_info.get("version"),
                "policy_version": POLICY_VERSION,
                "verification_method": "custom_window_exploratory" if is_custom_win else ("passive_automatic" if trigger == "passive_monitor" else trigger),
                "comparability": comp,
                "stopped_motor_guard": comp["motor_stopped"],
                "attribution_scope": attr_scope,
                "criteria": criteria,
                "before_after": ba_rows,
                "three_way_comparison": three_way,
                "predicted_vs_actual": pva,
                "edge_comparison": edge_comp,
                "stability": stability,
                "immediate_assessment": st_imm,
                "sustained_assessment": st_sust,
                "long_term_assessment": st_long,
                "verdict": verdict,
                "verdict_reason": verdict_reason,
                "recurrence_refs": [a.get("signature") for a in (anom.get("anomalies") or []) if a.get("lifecycle") == "recurring"],
                "overlapping_interventions": overlaps,
                "limitations": list(dict.fromkeys(limitations)),
                "evidence_digest": digest,
                "created_at": existing["created_at"] if existing else now,
                "evaluated_at": now,
            }

            if need_new_ver:
                st.rec_seq += 1
                record_body["recovery_id"] = f"REC6-{mode[:3]}-{st.rec_seq:04d}"
                st.records.append(copy.deepcopy(record_body))
                del st.records[:-MAX_RECORDS_PER_MODE]
                st.rev_seq += 1
                rev_id = f"RVR-{mode[:3]}-{st.rev_seq:04d}"
                st.revisions.append({
                    "revision_id": rev_id,
                    "recovery_id": record_body["recovery_id"],
                    "intervention_id": iid,
                    "at": now,
                    "trigger": trigger,
                    "from_verdict": prev_verdict,
                    "to_verdict": verdict,
                    "reason": verdict_reason,
                    "evidence_digest": digest,
                })
                del st.revisions[:-MAX_REVISIONS_PER_MODE]
                self._add_event(st, mode, "recovery_assessed" if prev_verdict != verdict else "recovery_verified", f"{record_body['recovery_id']} ({iid}): {verdict} — {verdict_reason[:100]}", rec_id=record_body["recovery_id"], int_id=iid, inc_id=iv.get("incident_id"))
                # Notify shared incident registry cleanly on terminal / recurring verdicts
                if iv.get("incident_id") and hasattr(self.diag, "registry") and prev_verdict != verdict:
                    try:
                        if verdict == "RECURRING":
                            self.diag.registry.add_note(mode, iv["incident_id"], "recovery_recurrence", f"{record_body['recovery_id']}: abnormality recurred after earlier improvement ({verdict_reason[:90]})", "page6")
                        elif verdict in ("RECOVERED", "PARTIAL_RECOVERY", "NOT_RECOVERED", "DETERIORATED"):
                            self.diag.registry.add_note(mode, iv["incident_id"], "recovery_verdict", f"{record_body['recovery_id']} ({verdict}): {verdict_reason[:110]}", "page6")
                    except Exception:  # noqa: BLE001
                        pass
            elif st.records and existing is not None:
                # Update matching existing record in place without altering other historical versions
                rec_idx = next((idx for idx, r in enumerate(st.records) if r.get("recovery_id") == existing.get("recovery_id")), None)
                if rec_idx is not None:
                    st.records[rec_idx] = copy.deepcopy(record_body)

            st.selected_record_id = record_body["recovery_id"]
            p7_ho = self._build_p7_handover(mode, st, record_body, inv_snap, ref_info)
            if need_new_ver and trigger not in ("manual_verify", "historical_reevaluation"):
                self._flush()

            tone_map = {"RECOVERED": "ok", "IMPROVED": "ok", "EARLY_IMPROVEMENT": "info", "MONITORING": "info", "PARTIAL_RECOVERY": "warn", "NOT_RECOVERED": "crit", "DETERIORATED": "crit", "RECURRING": "crit", "INCONCLUSIVE": "warn", "NOT_COMPARABLE": "warn", "MONITORING_INTERRUPTED": "off"}
            passed_cnt = sum(1 for c in criteria if c["status"] == "PASSED")
            eval_cnt = sum(1 for c in criteria if c["status"] != "NOT_APPLICABLE")
            vals_now = (meas or {}).get("values") or {}
            cmd_now = (meas or {}).get("command_status") or {}
            op_class = up.get("op_class") or classify_operating_severity(
                rpm=(vals_now.get("rpm") or {}).get("value"),
                requested_rpm=cmd_now.get("requested_rpm"),
                pwm_saturated=bool(cmd_now.get("pwm_saturated")),
                stop_reason=(meas or {}).get("stop_reason"),
                online=bool(online),
            )
            if verdict in ("NOT_RECOVERED", "DETERIORATED", "RECURRING") or op_class["tier"] == "CRITICAL":
                sev_tier = "CRITICAL"
            elif verdict in ("PARTIAL_RECOVERY", "INCONCLUSIVE", "NOT_COMPARABLE") or op_class["tier"] == "WARNING":
                sev_tier = "WARNING"
            elif not online and verdict == "MONITORING_INTERRUPTED":
                sev_tier = "UNAVAILABLE"
            else:
                sev_tier = "NORMAL"

            payload = {
                "mode": mode,
                "generated_at": now,
                "online": online,
                "device_id": iv.get("device_id") or (meas.get("device_id") if mode == "PHYSICAL" else "SIMULATOR"),
                "session_id": sess_now,
                "operating_envelope": operating_envelope_dict(),
                "operating_classification": op_class,
                "overall": {
                    "verdict": verdict,
                    "label": verdict_reason,
                    "tone": tone_map.get(verdict, "info"),
                    "severity_tier": sev_tier,
                    "attribution_scope": attr_scope,
                    "criteria_passed": passed_cnt,
                    "criteria_evaluated": eval_cnt,
                },
                "summary": {
                    "what": f"Intervention {iid}: {iv.get('action_description', '')}",
                    "why": verdict_reason,
                    "changed": "; ".join(f"{r['label']}: {r['abs_delta_median']:+.3g} {r['unit']}" for r in ba_rows[:4] if r.get("abs_delta_median") is not None) or "Insufficient comparable before/after delta yet",
                    "next": (
                        "Review alternative options in Action Recommendations or investigate the cause in Root Cause Analysis." if verdict in ("NOT_RECOVERED", "DETERIORATED", "RECURRING", "PARTIAL_RECOVERY")
                        else ("Continue passive monitoring for sustained persistence." if verdict in ("MONITORING", "EARLY_IMPROVEMENT", "WAITING_FOR_POST_EVIDENCE")
                              else ("Keep monitoring. Compare again when a validated healthy reference exists for the new operating condition; recovery is not confirmed and this is not recorded as learning evidence." if verdict in ("NOT_COMPARABLE", "INCONCLUSIVE", "MONITORING_INTERRUPTED")
                                    else "Candidate evidence recorded for Continuous Intelligence review."))
                    ),
                    "comparability": comp["classification"],
                },
                "selected_intervention_id": iid,
                "selected_intervention": iv,
                "interventions": ivs,
                "current_record": copy.deepcopy(record_body),
                "investigation_snapshot": inv_snap,
                "contract_mismatches": inv_mismatches,
                "before_after": ba_rows,
                "three_way_comparison": three_way,
                "criteria": criteria,
                "heatmap": {
                    "rows": hm_rows,
                    "columns": hm_cols,
                    "values": hm_vals,
                    "cell_notes": hm_notes,
                    "scale_note": "Signed effect & reference gap [-1.0 deteriorated, 0 neutral/insufficient, +1.0 improved]; '—' denotes unavailable telemetry/reference.",
                },
                "predicted_vs_actual": pva,
                "edge_comparison": edge_comp,
                "stability": stability,
                "series": self._compact_series(rows[-120:]),
                "timeline": st.events[-40:],
                "history": [self._slim_history_record(r) for r in reversed(st.records[-25:])],
                "revisions": list(reversed(st.revisions[-30:])),
                "healthy_reference": ref_info,
                "page7_handover": copy.deepcopy(p7_ho),
                "sensor_quality": {**sq, "missing_signals": miss_sig, "stale_signals": stale_sig},
                "engine_meta": {
                    "version": ENGINE_VERSION,
                    "policy_version": POLICY_VERSION,
                    "page4_contract": CONTRACT_PAGE4_IN,
                    "page5_contract": CONTRACT_PAGE5_IN,
                    "page7_contract": CONTRACT_PAGE7_OUT,
                    "observation_policy": WINDOW_POLICY,
                    "physical_autonomy_enabled": False,
                    "verified_physical_certification": False,
                },
            }
            st.cache_key = cache_key
            st.cache_value = clone(payload)
            return payload

    def verify_manual(
        self,
        mode: str,
        user: str,
        *,
        intervention_id: Optional[str] = None,
        incident_id: Optional[str] = None,
        window_start_t: Optional[float] = None,
        window_end_t: Optional[float] = None,
        custom_label: str = "",
        idempotency_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        mode = self._mode(mode)
        if idempotency_key and idempotency_key in self._idempotency:
            return copy.deepcopy(self._idempotency[idempotency_key])
        with self._mu:
            st = self._modes[mode]
            if intervention_id:
                st.selected_intervention_id = intervention_id
            st.cache_key = None
            res = self.evaluate(
                mode,
                intervention_id=intervention_id,
                incident_id=incident_id,
                window_start_t=window_start_t,
                window_end_t=window_end_t,
                custom_label=custom_label or f"manual review by {user}",
                force=True,
                trigger="manual_verify",
            )
            if res.get("current_record"):
                self._add_event(st, mode, "manual_verification", f"{user} manually verified {res['current_record']['recovery_id']}: {res['overall']['verdict']}", rec_id=res["current_record"]["recovery_id"], int_id=res.get("selected_intervention_id"), actor=user)
                self._flush()
            if idempotency_key:
                self._idempotency[idempotency_key] = copy.deepcopy(res)
            return res

    def reevaluate_record(self, mode: str, recovery_id: str, user: str, note: str = "") -> Dict[str, Any]:
        """Reproducible historical re-evaluation appending a versioned revision without erasing original outcome."""
        mode = self._mode(mode)
        with self._mu:
            st = self._modes[mode]
            orig = next((r for r in st.records if r.get("recovery_id") == recovery_id), None)
            if orig is None:
                raise RecoveryError(404, "NOT_FOUND", f"No recovery record {recovery_id} in {mode}")
            iid = orig.get("intervention_id")
            orig_ver = int(orig.get("record_version") or 1)
            orig_ref_ver = orig.get("healthy_reference_version")
            st.cache_key = None
            res = self.evaluate(mode, intervention_id=iid, force=True, trigger="historical_reevaluation")
            if res.get("current_record"):
                rec_new = res["current_record"]
                rec_new["parent_recovery_id"] = recovery_id
                rec_new["record_version"] = orig_ver + 1
                ref_changed = (rec_new.get("healthy_reference_version") != orig_ref_ver)
                note_txt = (note or f"Re-evaluated under {POLICY_VERSION} by {user}")[:260]
                if ref_changed:
                    note_txt += f" [reference changed {orig_ref_ver} -> {rec_new.get('healthy_reference_version')}; original record preserved]"
                    rec_new["limitations"] = list(dict.fromkeys([*(rec_new.get("limitations") or []), f"Historical record used healthy reference v{orig_ref_ver}; active reference is now v{rec_new.get('healthy_reference_version')}."]))
                rec_new["reevaluation_note"] = note_txt[:300]
                if st.records and st.records[-1].get("recovery_id") == rec_new["recovery_id"]:
                    st.records[-1] = copy.deepcopy(rec_new)
                self._flush()
            return res

    def history(
        self,
        mode: str,
        *,
        verdict: str = "",
        incident_id: str = "",
        q: str = "",
        limit: int = 60,
    ) -> Dict[str, Any]:
        mode = self._mode(mode)
        with self._mu:
            st = self._modes[mode]
            vl = (verdict or "").strip().upper()
            il = (incident_id or "").strip().upper()
            ql = (q or "").strip().lower()
            recs = list(reversed(st.records))
            if vl:
                recs = [r for r in recs if str(r.get("verdict", "")).upper() == vl]
            if il:
                recs = [r for r in recs if str(r.get("incident_id", "")).upper() == il]
            if ql:
                recs = [r for r in recs if ql in json.dumps(r, default=str).lower()]
            return {
                "mode": mode,
                "policy_version": POLICY_VERSION,
                "records": recs[:limit],
                "revisions": list(reversed(st.revisions[-60:])),
                "total": len(recs),
            }

    def get_record(self, mode: str, recovery_id: str) -> Dict[str, Any]:
        mode = self._mode(mode)
        with self._mu:
            st = self._modes[mode]
            rec = next((r for r in st.records if r.get("recovery_id") == recovery_id), None)
            if rec is None:
                raise RecoveryError(404, "NOT_FOUND", f"No recovery record {recovery_id} in {mode}")
            return copy.deepcopy(rec)

    def page7_handover(self, mode: str, recovery_id: Optional[str] = None) -> Dict[str, Any]:
        mode = self._mode(mode)
        with self._mu:
            st = self._modes[mode]
            if recovery_id and recovery_id in st.handovers_p7:
                return clone(st.handovers_p7[recovery_id])
        st_data = self.state(mode)
        with self._mu:
            st = self._modes[mode]
            if recovery_id and recovery_id in st.handovers_p7:
                return clone(st.handovers_p7[recovery_id])
        return clone(st_data.get("page7_handover") or {
            "contract_version": CONTRACT_PAGE7_OUT,
            "mode": mode,
            "learning_suitability": "not_suitable_for_learning",
            "eligible_for_physical_model_training": False,
            "eligible_candidate_healthy_reference": False,
            "auto_retrain_permitted": False,
        })

    def export_report(self, mode: str, recovery_id: Optional[str] = None, fmt: str = "json") -> Dict[str, Any]:
        """Structured Sections A-G internal recovery report (never represented as external legal certification)."""
        mode = self._mode(mode)
        st_data = self.state(mode)
        rec = self.get_record(mode, recovery_id) if recovery_id else (st_data.get("current_record") or {})
        report = {
            "report_schema": ENGINE_VERSION,
            "disclaimer": "Internal TORQVA engineering verification record only; digest establishes snapshot consistency and is not a legal safety certificate.",
            "section_a_identity": {
                "recovery_id": rec.get("recovery_id"),
                "device_id": rec.get("device_id") or st_data.get("device_id"),
                "session_id": rec.get("session_id") or st_data.get("session_id"),
                "incident_id": rec.get("incident_id"),
                "mode": mode,
                "evaluated_at": rec.get("evaluated_at") or st_data.get("generated_at"),
            },
            "section_b_abnormality": {
                "investigation_snapshot": st_data.get("investigation_snapshot"),
                "hypothesis_status": (st_data.get("investigation_snapshot") or {}).get("hypothesis_status"),
                "confirmation_provenance": (st_data.get("investigation_snapshot") or {}).get("confirmation_provenance"),
            },
            "section_c_intervention": {
                "intervention_id": rec.get("intervention_id"),
                "action_description": rec.get("action_description"),
                "actual_intervention_at": rec.get("actual_intervention_at"),
                "execution_provenance": rec.get("execution_provenance"),
                "expected_benefit": (rec.get("predicted_vs_actual") or {}).get("expected_benefit"),
            },
            "section_d_methodology": {
                "pre_window": rec.get("pre_window"),
                "post_window": rec.get("post_window"),
                "comparability": rec.get("comparability"),
                "healthy_reference_version": rec.get("healthy_reference_version"),
                "policy_version": POLICY_VERSION,
            },
            "section_e_results": {
                "before_after": rec.get("before_after") or [],
                "three_way_comparison": rec.get("three_way_comparison") or {},
                "predicted_vs_actual": rec.get("predicted_vs_actual") or {},
                "edge_comparison": rec.get("edge_comparison") or st_data.get("edge_comparison") or {},
                "criteria": rec.get("criteria") or [],
                "stability": rec.get("stability") or {},
            },
            "section_f_verdict": {
                "verdict": rec.get("verdict") or st_data["overall"]["verdict"],
                "verdict_reason": rec.get("verdict_reason") or st_data["overall"]["label"],
                "attribution_scope": rec.get("attribution_scope"),
                "limitations": rec.get("limitations") or [],
                "recurrence_refs": rec.get("recurrence_refs") or [],
            },
            "section_g_traceability": {
                "page4_contract": CONTRACT_PAGE4_IN,
                "page5_contract": CONTRACT_PAGE5_IN,
                "page7_contract": CONTRACT_PAGE7_OUT,
                "record_version": rec.get("record_version", 1),
                "evidence_digest": rec.get("evidence_digest"),
                "pdf_export_available": True,
                "pdf_note": "PDF is produced by the shared dependency-free text PDF writer (intelligence/pdf_report.py); JSON and CSV remain the machine-readable exports.",
            },
        }
        if fmt == "csv":
            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerow(["section", "item", "unit", "before_median", "after_median", "delta_median", "reference_median", "status_or_note"])
            w.writerow(["Meta", "Disclaimer", "", "", "", "", "", report["disclaimer"]])
            w.writerow(["Identity", rec.get("recovery_id") or "", "", "", "", "", "", f"mode={mode}; device={report['section_a_identity']['device_id']}; session={report['section_a_identity']['session_id']}; ver={rec.get('record_version', 1)}"])
            w.writerow(["Intervention", rec.get("intervention_id") or "", "", "", "", "", "", f"provenance={rec.get('execution_provenance')}; action={rec.get('action_description')}"])
            w.writerow(["Methodology", "Comparability & Policy", "", "", "", "", rec.get("healthy_reference_version"), f"comparability={(rec.get('comparability') or {}).get('classification')}; policy={POLICY_VERSION}; post_s={rec.get('post_coverage_s')}; n_eff={rec.get('post_n_eff')}"])
            w.writerow(["Verdict", report["section_f_verdict"]["verdict"], "", "", "", "", "", f"scope={rec.get('attribution_scope')}; digest={rec.get('evidence_digest')}; limitations={' | '.join(rec.get('limitations') or [])}"])
            for r in report["section_e_results"]["before_after"]:
                w.writerow(["BeforeAfter", r["label"], r["unit"], (r.get("before") or {}).get("median"), (r.get("after") or {}).get("median"), r.get("abs_delta_median"), r.get("reference_median"), f"{r.get('provenance')}; n_eff={(r.get('after') or {}).get('n_eff')}; lag1_r={(r.get('after') or {}).get('lag1_r')}"])
            for c in report["section_e_results"]["criteria"]:
                w.writerow(["Criterion", c["name"], c["unit"], c.get("observed_before"), c.get("observed_after"), c.get("effect"), c.get("reference_value"), f"{c['status']}: {c['rationale']}"])
            return {"filename": f"torqva-recovery-{mode.lower()}-{rec.get('recovery_id') or 'report'}.csv", "csv": buf.getvalue(), "report": report}
        if fmt == "pdf":
            from torqva.intelligence import pdf_report as PR
            secs = [(k.replace("_", " ").upper(), PR.flatten(v)) for k, v in report.items() if k not in ("report_schema", "disclaimer")]
            pdf = PR.render_pdf(f"Recovery Verification report ({mode})", f"{report['disclaimer']}  Schema {report['report_schema']}", secs)
            return {**PR.pdf_response(f"torqva-recovery-{mode.lower()}-{rec.get('recovery_id') or 'report'}.pdf", pdf), "report": report}
        return report
