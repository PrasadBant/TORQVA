"""Page 4 — Dynamic Corrective Action Recommendation & Intervention Engine.

Authoritative owner of:
- Dynamic multi-layer evidence-based corrective recommendations (Categories 1-7)
- Page 3 ``page4-whatif-contract-v1`` scenario & uncertainty-calibration integration
- Two-stage deterministic, explainable recommendation applicability & ranking
- Recommendation versioning, lifecycle transitions & operator decision receipts
- Actual intervention recording (distinct execution states) & ``page6-intervention-contract-v1`` handover

Never duplicates Page 2 anomaly calculations, Page 3 predictive models, Page 5 root-cause
investigation, Page 6 recovery verdicts or Page 7 model training. Passive with respect to
physical hardware: zero writes to DeviceBridge and zero LLM-to-device actuation paths.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from torqva.intelligence.anomaly import operational_contributions, operational_signals
from torqva.intelligence.snapshots import Frozen, clone, load_json_store, write_json_atomic
from torqva.intelligence import measurements as M
from torqva.telemetry.device_state import classify_operating_severity, operating_envelope_dict

CONTRACT_WHATIF = "page4-whatif-contract-v1"
CONTRACT_PAGE6 = "page6-intervention-contract-v1"
ENGINE_VERSION = "torqva-rec-v2.0"

RECOMMENDATION_CATEGORIES = (
    "electrical_inspection",
    "mechanical_inspection",
    "thermal_management",
    "sensor_communication",
    "diagnostic_evidence",
    "hypothetical_adjustment",
    "operator_maintenance",
)

RECOMMENDATION_STATES = (
    "generated",
    "available_for_review",
    "selected",
    "accepted",
    "rejected",
    "deferred",
    "intervention_planned",
    "intervention_recorded",
    "awaiting_recovery_verification",
    "verified_outcome_referenced",
    "superseded",
    "expired",
    "cancelled",
    "evidence_changed",
    "no_longer_applicable",
)

DECISION_ACTIONS = ("select", "accept", "reject", "defer")

INTERVENTION_CATEGORIES = (
    "operator_inspection",
    "sensor_maintenance",
    "electrical_inspection",
    "mechanical_inspection",
    "cooling_maintenance",
    "manual_operating_adjustment",
    "simulation_corrective_action",
    "custom_maintenance",
)

EXECUTION_STATES = (
    "PROPOSED",
    "ACCEPTED",
    "PLANNED",
    "OPERATOR_REPORTED",
    "COMMAND_SENT",
    "ACKNOWLEDGED",
    "EXECUTED",
    "FAILED",
    "CANCELLED",
    "EXECUTION_UNCONFIRMED",
)

# The bridge's own command states (control/commands.py CmdState) mapped onto the intervention execution states. The record never claims more than the
# bridge reports: a command the device acknowledged is ACKNOWLEDGED, not EXECUTED, and an outcome nobody confirmed stays unconfirmed.
DEVICE_COMMAND_STATE = {
    "REQUESTED": "PROPOSED",
    "AUTHORIZED": "PROPOSED",
    "SENT": "COMMAND_SENT",
    "ACKNOWLEDGED": "ACKNOWLEDGED",
    "EXECUTED": "EXECUTED",
    "REJECTED": "FAILED",
    "FAILED": "FAILED",
    "TIMED_OUT": "EXECUTION_UNCONFIRMED",
    "UNKNOWN_OUTCOME": "EXECUTION_UNCONFIRMED",
}
DEVICE_COMMAND_PROVENANCE = "DEVICE_COMMAND"
DEVICE_COMMAND_ACTIONS = ("SET_SPEED", "STOP", "START", "SET_PWM")

UNCERTAINTY_CALIBRATED = {"SIMULATION_SPLIT_CONFORMAL", "EMPIRICAL_RESIDUAL_BAND"}
CALIBRATION_WEAK_STATUSES = {"CALIBRATION_PENDING", "UNVALIDATED_EXTRAPOLATION", "UNAVAILABLE"}

# Transparent deterministic ranking weights (sum = 1.0 over active valid dimensions)
RANK_WEIGHTS: Dict[str, float] = {
    "evidence_relevance": 0.28,
    "expected_improvement": 0.20,
    "forecast_reliability": 0.14,
    "data_quality": 0.14,
    "practical_feasibility": 0.12,
    "historical_support": 0.12,
}
TIE_EPS = 0.035

MAX_RECS_PER_MODE = 120
MAX_DECISIONS_PER_MODE = 160
MAX_INTERVENTIONS_PER_MODE = 160
MAX_EVENTS_PER_MODE = 240
MIN_REFRESH_GAP_S = 1.5


def _now() -> float:
    return time.time()


def _fin(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(float(x))


def _r(x: Any, d: int = 3) -> Optional[float]:
    return round(float(x), d) if _fin(x) else None


def _clamp(v: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, float(v)))


def _sig_digest(payload: Any) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


@dataclass
class _ModeStore:
    active_recs: List[Dict[str, Any]] = field(default_factory=list)
    history_recs: List[Dict[str, Any]] = field(default_factory=list)
    decisions: List[Dict[str, Any]] = field(default_factory=list)
    interventions: List[Dict[str, Any]] = field(default_factory=list)
    events: List[Dict[str, Any]] = field(default_factory=list)
    selected_id: Optional[str] = None
    last_digest: Optional[str] = None
    last_eval_wall: float = 0.0
    last_whatif: Optional[Dict[str, Any]] = None
    last_whatif_key: Optional[Tuple[Any, ...]] = None
    last_session_id: Optional[str] = None
    rec_seq: int = 0
    dec_seq: int = 0
    int_seq: int = 0
    cache_key: Optional[Tuple[Any, ...]] = None
    cache_value: Optional[Frozen] = None


class RecommendationError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class RecommendationEngine:
    """Single authoritative corrective decision intelligence engine for Page 4."""

    def __init__(
        self,
        diag: Any,
        wall: Callable[[], float] = _now,
        store_path: Optional[Path] = None,
    ):
        self.diag = diag
        self.wall = wall
        self._mu = threading.RLock()
        self._modes: Dict[str, _ModeStore] = {
            "PHYSICAL": _ModeStore(),
            "SIMULATION": _ModeStore(),
        }
        self._idempotency: Dict[str, Dict[str, Any]] = {}
        env_p = os.environ.get("TORQVA_INTERVENTIONS_FILE")
        if store_path is not None:
            self.store_path: Optional[Path] = Path(store_path)
        elif env_p:
            self.store_path = Path(env_p)
        else:
            from torqva.storage_paths import default_store      # no persistence unless the composition root registered a data directory
            self.store_path = default_store("action_recommendations.json")
        self._load()

    # ------------------------------------------------------------------ Persistence
    def _load(self) -> None:
        if self.store_path is None:
            return
        load_json_store(self.store_path, self._apply_stored, reset=lambda: self._modes.update({m: _ModeStore() for m in self._modes}),
                        lists=('history_recs', 'active_recs', 'decisions', 'interventions', 'events'), maps=())

    def _apply_stored(self, raw: Dict[str, Any]) -> None:
        for mode in ("PHYSICAL", "SIMULATION"):
            md = (raw.get("modes") or {}).get(mode) or {}
            st = self._modes[mode]
            st.history_recs = list(md.get("history_recs") or [])[-MAX_RECS_PER_MODE:]
            st.active_recs = list(md.get("active_recs") or [])[-30:]
            st.decisions = list(md.get("decisions") or [])[-MAX_DECISIONS_PER_MODE:]
            st.interventions = list(md.get("interventions") or [])[-MAX_INTERVENTIONS_PER_MODE:]
            st.events = list(md.get("events") or [])[-MAX_EVENTS_PER_MODE:]
            seen, nxt = set(), 0
            for e in st.events:                                    # stores written before the counter fix hold repeated ids: give each repeat a fresh one
                tail = str(e.get("id", "")).rsplit("-", 1)[-1]
                nxt = max(nxt, int(tail) if tail.isdigit() else 0)
            for e in st.events:
                if e.get("id") in seen:
                    nxt += 1
                    e["id"] = f"REC-EV-{mode[:3]}-{nxt:04d}"
                seen.add(e.get("id"))
            st.selected_id = md.get("selected_id")
            st.last_digest = md.get("last_digest")
            st.last_session_id = md.get("last_session_id")
            st.rec_seq = int(md.get("rec_seq") or len(st.history_recs))
            st.dec_seq = int(md.get("dec_seq") or len(st.decisions))
            st.int_seq = int(md.get("int_seq") or len(st.interventions))

    def _flush(self) -> None:
        if self.store_path is None:
            return
        data = {
            "version": 1,
            "engine_version": ENGINE_VERSION,
            "modes": {
                m: {
                    "active_recs": st.active_recs[-30:],
                    "history_recs": st.history_recs[-MAX_RECS_PER_MODE:],
                    "decisions": st.decisions[-MAX_DECISIONS_PER_MODE:],
                    "interventions": st.interventions[-MAX_INTERVENTIONS_PER_MODE:],
                    "events": st.events[-MAX_EVENTS_PER_MODE:],
                    "selected_id": st.selected_id,
                    "last_digest": st.last_digest,
                    "last_session_id": st.last_session_id,
                    "rec_seq": st.rec_seq,
                    "dec_seq": st.dec_seq,
                    "int_seq": st.int_seq,
                }
                for m, st in self._modes.items()
            },
        }
        try:
            write_json_atomic(self.store_path, data, prefix="torqva_rec4_")
        except OSError:
            pass

    @staticmethod
    def _mode(mode: str) -> str:
        m = (mode or "").upper()
        if m not in ("PHYSICAL", "SIMULATION"):
            raise RecommendationError(400, "BAD_MODE", "mode must be PHYSICAL or SIMULATION")
        return m

    def _session_id(self, mode: str) -> Optional[str]:
        if mode == "SIMULATION":
            o = getattr(getattr(self.diag, "service", None), "orch", None)
            if o is not None:
                return getattr(o, "session", None)
            return None
        return self.diag._recording_session() if hasattr(self.diag, "_recording_session") else None

    def _add_event(
        self,
        st: _ModeStore,
        mode: str,
        kind: str,
        summary: str,
        *,
        rec_id: Optional[str] = None,
        int_id: Optional[str] = None,
        incident_id: Optional[str] = None,
        actor: Optional[str] = None,
    ) -> Dict[str, Any]:
        # The id comes from a counter that never goes back: the old `len(events) + 1` repeated one id for every new event once the list was capped (a 40-row timeline
        # then carried 40 identical ids, which also made the page render duplicate keys). The counter starts above every id already stored.
        seq = getattr(st, "ev_seq", None)
        if seq is None:
            seq = max([int(str(e.get("id", "")).rsplit("-", 1)[-1]) for e in st.events if str(e.get("id", "")).rsplit("-", 1)[-1].isdigit()] or [0])
        seq += 1
        st.ev_seq = seq
        ev = {
            "id": f"REC-EV-{mode[:3]}-{seq:04d}",
            "at": self.wall(),
            "kind": kind,
            "summary": summary,
            "recommendation_id": rec_id,
            "intervention_id": int_id,
            "incident_id": incident_id,
            "actor": actor,
        }
        st.events.append(ev)
        del st.events[:-MAX_EVENTS_PER_MODE]
        return ev

    # ------------------------------------------------------------------ Upstream state inspection
    def _limits(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        try:
            from torqva.safety.limits_manager import limits_mgr
            raw = limits_mgr.get_limits().get("limits", {})
            if isinstance(raw, dict):
                out.update(raw)
        except Exception:  # noqa: BLE001
            pass
        try:
            snap = self.diag.snapshot() if hasattr(self.diag, "snapshot") else {}
            cfg_lim = (snap.get("config") or {}).get("limits") or {}
            if isinstance(cfg_lim, dict) and cfg_lim:
                out["_device_config_limits"] = cfg_lim
        except Exception:  # noqa: BLE001
            pass
        return out

    @staticmethod
    def _limit_val(limits: Dict[str, Any], key: str, default: float, *aliases: str) -> float:
        for k in (key, *aliases):
            entry = limits.get(k)
            if isinstance(entry, dict):
                if entry.get("enabled", True) and _fin(entry.get("value")):
                    return float(entry["value"])
            elif _fin(entry):
                return float(entry)
        cfg_lim = limits.get("_device_config_limits") or {}
        for k in (key, *aliases):
            if _fin(cfg_lim.get(k)):
                return float(cfg_lim[k])
        return default

    def _calibration_assessment(self, mode: str, pred: Dict[str, Any]) -> Dict[str, Any]:
        """Strictly assess Page 3 uncertainty calibration without conflating MAE with valid interval coverage."""
        fcs = (pred or {}).get("forecasts") or {}
        rel = (pred or {}).get("reliability") or {}
        by_sig = {row.get("signal"): row for row in (rel.get("by_signal") or []) if row.get("signal")}
        verified_total = int(rel.get("verified_count") or 0)
        housing_fc = fcs.get("housing") or {}
        housing_rel = by_sig.get("housing") or {}
        unc_type = housing_fc.get("uncertainty_type") or housing_fc.get("uncertainty_status") or "UNAVAILABLE"
        unc_status = housing_fc.get("uncertainty_status") or "UNAVAILABLE"
        obs_cov = housing_rel.get("observed_coverage")
        eval_pts = int(housing_rel.get("evaluated_points") or 0)

        reasons: List[str] = []
        if mode == "PHYSICAL":
            reasons.append("Zero verified physical run-to-failure recordings exist; physical action-outcome prediction is not calibrated.")
        if unc_type not in UNCERTAINTY_CALIBRATED or unc_status in CALIBRATION_WEAK_STATUSES:
            reasons.append(f"Forecast uncertainty classification is {unc_type} ({unc_status}); bounds are statistical/dispersion estimates rather than calibrated physical probability intervals.")
        if _fin(obs_cov) and float(obs_cov) < 0.70 and eval_pts > 0:
            reasons.append(f"Observed thermal prediction-interval coverage is {float(obs_cov) * 100:.1f}% across {eval_pts} verification points; treated as weak calibration even when point MAE is small.")
        if verified_total < 12:
            reasons.append(f"Only {verified_total} verified forecast records accumulated in the current window.")

        if mode == "SIMULATION" and unc_type in UNCERTAINTY_CALIBRATED and (obs_cov is None or float(obs_cov) >= 0.70):
            level = "SIMULATION_CONFORMAL_ONLY"
            benefit_factor = 0.60
            reliable = False  # simulation conformal != verified physical hardware calibration
            note = "Synthetic simulation split-conformal spread applies only to the software simulator; never validated physical outcome probability."
        elif unc_type in UNCERTAINTY_CALIBRATED and _fin(obs_cov) and float(obs_cov) >= 0.80 and verified_total >= 15 and mode == "PHYSICAL":
            level = "EMPIRICAL_CALIBRATED"
            benefit_factor = 0.85
            reliable = True
            note = "Empirically calibrated on verified run residuals."
        else:
            level = "CALIBRATION_INSUFFICIENT"
            benefit_factor = 0.25
            reliable = False
            note = "Predicted scenario benefits are exploratory/conditional due to incomplete or weak forecast interval calibration."

        return {
            "level": level,
            "physically_calibrated": bool(reliable and mode == "PHYSICAL"),
            "calibration_insufficient": level == "CALIBRATION_INSUFFICIENT",
            "benefit_attenuation_factor": benefit_factor,
            "uncertainty_type": unc_type,
            "uncertainty_status": unc_status,
            "observed_thermal_coverage": _r(obs_cov, 3) if _fin(obs_cov) else None,
            "verified_forecast_count": verified_total,
            "reasons": reasons,
            "summary_note": note,
        }

    def _calibration_readiness(self, mode: str, calib: Dict[str, Any]) -> Dict[str, Any]:
        """Expose Page 7 recommendation-outcome calibration readiness without circular Recovery/Continuous calls."""
        required_outcomes = 10
        qualified_outcomes = 0
        rec_store = (getattr(getattr(self.diag, "recovery", None), "_modes", None) or {}).get("PHYSICAL")
        if rec_store is not None:
            seen_fp = set()
            for ho in (getattr(rec_store, "handovers_p7", None) or {}).values():
                if not isinstance(ho, dict) or ho.get("mode") != "PHYSICAL":
                    continue
                fp = ho.get("content_fingerprint")
                if ho.get("duplicate_of") or (fp and fp in seen_fp):
                    continue
                if fp:
                    seen_fp.add(fp)
                if ho.get("execution_provenance") not in ("OPERATOR_REPORTED", "UNCONFIRMED", None):
                    qualified_outcomes += 1
        cont = getattr(self.diag, "continuous", None)
        verified_physical_sessions = 0
        active_outcome_model = False
        if cont is not None:
            q_hit = (getattr(cont, "_qual_cache", None) or {}).get("PHYSICAL")
            if q_hit and isinstance(q_hit[1], dict):
                verified_physical_sessions = int(((q_hit[1].get("class_counts") or {}).get("VERIFIED_PHYSICAL")) or 0)
            c_st = (getattr(cont, "_modes", None) or {}).get("PHYSICAL")
            if c_st is not None:
                active_outcome_model = any(
                    m.get("family") == "recommendation_outcomes" and m.get("state") == "ACTIVE"
                    for m in (getattr(c_st, "models", None) or [])
                )
        outcomes_ready = bool(verified_physical_sessions > 0 and qualified_outcomes >= required_outcomes and active_outcome_model)
        return {
            "page7_family": "recommendation_outcomes",
            "ready": outcomes_ready,
            "expected_benefit_hypothetical_only": True,
            "expected_benefit_calibrated": outcomes_ready,
            "qualified_outcomes": qualified_outcomes,
            "required_outcomes": required_outcomes,
            "verified_physical_sessions": verified_physical_sessions,
            "required_provenance": "VERIFIED_PHYSICAL",
            "forecast_calibration_level": calib.get("level"),
            "mode": mode,
            "reason": (
                "Calibrated against VERIFIED_PHYSICAL Page 7 recommendation outcomes."
                if outcomes_ready
                else "expected_benefit remains hypothetical_only=True, calibrated=False until VERIFIED_PHYSICAL recommendation outcomes (>=10 confirmed physical interventions) exist in Page 7 (recommendation_outcomes)."
            ),
        }

    def _sim_workbench_context(self) -> Dict[str, Any]:
        svc = getattr(self.diag, "service", None)
        o = getattr(svc, "orch", None) if svc is not None else None
        if o is None:
            return {"active": False, "gate": None, "pending_approval": None, "commands": [], "outcomes": [], "decisions": []}
        try:
            cmds = o.records("command")[-10:]
            outs = o.records("outcome")[-10:]
            decs = o.records("decision")[-10:]
        except Exception:  # noqa: BLE001
            cmds, outs, decs = [], [], []
        g = getattr(o, "last_gate", None)
        gate_view = {"verdict": g.verdict.value, "reason": g.reason, "test": g.test} if g is not None else None
        pend = getattr(o, "pending", None)
        pend_view = (
            {"action": pend.action.value, "params": dict(pend.params), "rationale": pend.rationale}
            if pend is not None
            else None
        )
        post = getattr(o, "post", None)
        post_view = (
            {"top": post.top.value, "top_p": _r(post.top_p, 3), "margin": _r(post.margin, 3), "label": post.label()}
            if post is not None
            else None
        )
        return {
            "active": True,
            "session": getattr(o, "session", None),
            "incident_id": o.inc.id if getattr(o, "inc", None) is not None else None,
            "gate": gate_view,
            "pending_approval": pend_view,
            "posterior": post_view,
            "commands": cmds,
            "outcomes": outs,
            "decisions": decs,
        }

    def _phys_commands_readonly(self) -> List[Dict[str, Any]]:
        b = getattr(getattr(self.diag, "service", None), "bridge", None)
        if b is None or not hasattr(b, "command_list"):
            return []
        try:
            return list(b.command_list() or [])[-10:]
        except Exception:  # noqa: BLE001
            return []

    def _device_command(self, command_id: Any) -> Optional[Dict[str, Any]]:
        """The bridge's own record of a command, read-only. None when the id is unknown or the bridge is not available."""
        b = getattr(getattr(self.diag, "service", None), "bridge", None)
        if b is None or not hasattr(b, "command_list"):
            return None
        try:
            return next((dict(c) for c in (b.command_list() or []) if str(c.get("id")) == str(command_id)), None)
        except Exception:  # noqa: BLE001
            return None

    def _sync_device_commands(self, st: "_ModeStore", mode: str) -> bool:
        """Bring the stored execution state of device-command interventions up to the bridge's current record (an acknowledgement or a timeout arrives after
        the record was written). Returns True when anything changed. Only ever copies what the bridge reports; never promotes a state."""
        if mode != "PHYSICAL":
            return False
        changed = False
        for iv in st.interventions:
            cid = iv.get("command_id")
            if cid is None or iv.get("execution_provenance") != DEVICE_COMMAND_PROVENANCE:
                continue
            c = self._device_command(cid)
            if c is None:
                continue
            new = DEVICE_COMMAND_STATE.get(str(c.get("state")), "EXECUTION_UNCONFIRMED")
            if iv.get("execution_state") != new:
                iv["execution_state"] = new
                iv["command_state"] = str(c.get("state"))
                if isinstance(iv.get("handover_contract"), dict):
                    iv["handover_contract"]["execution_state"] = new
                changed = True
        return changed

    def _comparable_historical(self, st: _ModeStore, mode: str, incident_ids: List[str], categories: List[str]) -> Dict[str, Any]:
        """Distinguish verified successful, verified failed, partial, unverified, and synthetic historical cases."""
        matches = [iv for iv in st.interventions if iv.get("mode") == mode]
        verified_success = 0
        verified_failed = 0
        partial = 0
        unverified = 0
        items = []
        for iv in matches[-25:]:
            rv = iv.get("referenced_recovery_verdict")
            cat = iv.get("category")
            relevant = (not categories) or (cat in categories) or (iv.get("incident_id") in incident_ids)
            if not relevant:
                continue
            if rv == "RECOVERED":
                verified_success += 1
                cls = "verified_successful"
            elif rv == "UNRESOLVED":
                verified_failed += 1
                cls = "verified_unsuccessful"
            elif rv in ("INCONCLUSIVE", "HUMAN_INSPECTION_REQUIRED"):
                partial += 1
                cls = "inconclusive_or_partial"
            else:
                unverified += 1
                cls = "synthetic_only" if mode == "SIMULATION" else "unverified_observation"
            items.append({
                "intervention_id": iv["intervention_id"],
                "category": cat,
                "classification": cls,
                "verdict": rv,
                "at": iv.get("actual_intervention_at"),
                "description": iv.get("action_description"),
            })
        return {
            "verified_successful": verified_success,
            "verified_unsuccessful": verified_failed,
            "partial_or_inconclusive": partial,
            "unverified_observations": unverified,
            "synthetic_mode": mode == "SIMULATION",
            "recent": items[-5:],
        }

    def _get_whatif(self, st: _ModeStore, mode: str, meas: Dict[str, Any], horizon_s: int = 60, target_rpm: Optional[float] = None) -> Dict[str, Any]:
        """Reuse Page 3 run_what_if with tight caching and assumption-staleness invalidation."""
        online = bool(meas.get("handshake") and meas.get("telemetry_fresh") and meas.get("values")) if mode == "PHYSICAL" else bool(meas.get("running") and meas.get("sim_t") is not None)
        if not online:
            return {"available": False, "mode": mode, "contract": CONTRACT_WHATIF, "reason": "Live telemetry unavailable for what-if comparison.", "scenarios": []}
        vals = meas.get("values") or {}
        rpm_now = (vals.get("rpm") or {}).get("value")
        t_now = (vals.get("housing") or {}).get("value")
        stamp = meas.get("analysis_stamp", meas.get("last_rx_unix")) if mode == "PHYSICAL" else meas.get("sim_t")
        key = (mode, stamp, int(horizon_s), _r(target_rpm, 1) if _fin(target_rpm) else None)
        if st.last_whatif is not None and st.last_whatif_key == key:
            # Verify initial operating assumptions have not drifted materially from cached snapshot
            sc0 = (st.last_whatif.get("scenarios") or [{}])[0]
            ic = sc0.get("initial_operating_conditions") or {}
            drift_rpm = _fin(rpm_now) and _fin(ic.get("rpm")) and abs(float(rpm_now) - float(ic["rpm"])) >= 150.0
            drift_t = _fin(t_now) and _fin(ic.get("housing")) and abs(float(t_now) - float(ic["housing"])) >= 2.0
            if not drift_rpm and not drift_t:
                return st.last_whatif
        try:
            wf = self.diag.prediction.run_what_if(
                mode,
                scenario_type="reduce_demand",
                target_rpm=target_rpm,
                horizon_s=int(horizon_s),
            )
            wf.setdefault("contract", CONTRACT_WHATIF)
            st.last_whatif = wf
            st.last_whatif_key = key
            return wf
        except Exception as e:  # noqa: BLE001
            return {"available": False, "mode": mode, "contract": CONTRACT_WHATIF, "reason": f"What-if unavailable: {e}", "scenarios": []}

    # ------------------------------------------------------------------ Dynamic candidate synthesis (Layers A-E)
    def _build_candidates(
        self,
        mode: str,
        st: _ModeStore,
        meas: Dict[str, Any],
        anom: Dict[str, Any],
        pred: Dict[str, Any],
        calib: Dict[str, Any],
        open_incs: List[Dict[str, Any]],
        sim_wb: Dict[str, Any],
        whatif: Dict[str, Any],
        calib_readiness: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        now = self.wall()
        vals = meas.get("values") or {}
        sq = (anom or {}).get("sensor_quality") or {}
        op_ctx = (anom or {}).get("operating_context") or {}
        ref = (anom or {}).get("reference") or {}
        active_anoms = list((anom or {}).get("anomalies") or [])
        warns = [w for w in ((pred or {}).get("warnings") or []) if w.get("state") in ("newly_generated", "active", "increasing_concern", "decreasing_concern")]
        forecasts = (pred or {}).get("forecasts") or {}
        online = bool(meas.get("handshake") and meas.get("telemetry_fresh") and vals) if mode == "PHYSICAL" else bool(meas.get("running") and meas.get("sim_t") is not None)
        dev_id = meas.get("device_id") if mode == "PHYSICAL" else "SIMULATOR"
        sess_id = self._session_id(mode)
        top_inc_id = open_incs[0]["id"] if open_incs else None

        missing_sigs = [x["signal"] if isinstance(x, dict) else str(x) for x in (sq.get("unavailable") or sq.get("missing_signals") or [])]
        stale_sigs = [x["signal"] if isinstance(x, dict) else str(x) for x in (sq.get("stale") or sq.get("stale_signals") or [])]
        unavailable_sigs = set(missing_sigs) | set(stale_sigs)

        rpm_val = (vals.get("rpm") or {}).get("value") if (vals.get("rpm") or {}).get("source") in (M.MEASURED, M.SIMULATED) else None
        cur_val = (vals.get("current") or {}).get("value") if (vals.get("current") or {}).get("source") in (M.MEASURED, M.SIMULATED) else None
        volt_val = (vals.get("voltage") or {}).get("value") if (vals.get("voltage") or {}).get("source") in (M.MEASURED, M.SIMULATED) else None
        temp_val = (vals.get("housing") or {}).get("value") if (vals.get("housing") or {}).get("source") in (M.MEASURED, M.SIMULATED) else None
        duty_val = (vals.get("duty") or {}).get("value")
        hr_val = (vals.get("heating_rate") or {}).get("value") if (vals.get("heating_rate") or {}).get("source") == M.DERIVED else None

        limits = self._limits()
        t_stop = self._limit_val(limits, "temp", 60.0, "max_temp_c", "temp_trip_c")
        t_warn = self._limit_val(limits, "temp_warn", max(45.0, min(50.0, t_stop - 10.0)), "temp_warn_c")
        i_stop = self._limit_val(limits, "current", 4.0, "max_current_a", "current_trip_a")
        hist_rows: List[Dict[str, Any]] = []
        try:
            if mode == "PHYSICAL" and hasattr(self.diag, "_history"):
                hist_rows, _ = self.diag._history()
        except Exception:  # noqa: BLE001
            hist_rows = []
        ref_sig = ((ref.get("active") or {}).get("signals") if isinstance(ref.get("active"), dict) else None)
        v_min, v_max, v_nom = M.resolve_voltage_bounds(limits=limits, meas=meas, history=hist_rows, ref_summary=ref_sig)
        duty_m = vals.get("duty") or {}
        cmd_st = meas.get("command_status") or {}
        curr_cond = {
            "rpm": _r(rpm_val, 0),
            "setpoint_rpm": _r(cmd_st.get("requested_rpm"), 0) if _fin(cmd_st.get("requested_rpm")) else (
                _r((vals.get("setpoint") or {}).get("value"), 0) if _fin((vals.get("setpoint") or {}).get("value")) else None
            ),
            "duty_pct": _r(duty_val, 1) if _fin(duty_val) else None,
            "current_a": _r(cur_val, 2),
            "voltage_v": _r(volt_val, 2),
            "housing_c": _r(temp_val, 1),
            "drive_mode": cmd_st.get("control_mode") or (
                "CLOSED_LOOP" if mode == "SIMULATION" and _fin(rpm_val) and float(rpm_val) > 10 else None
            ),
        }
        pwm_saturated = bool(duty_m.get("pwm_saturated") or cmd_st.get("pwm_saturated"))
        max_duty_pct = duty_m.get("max_duty_pct") if _fin(duty_m.get("max_duty_pct")) else (cmd_st.get("max_duty_pct") if _fin(cmd_st.get("max_duty_pct")) else None)
        supply_profile = (vals.get("voltage") or {}).get("supply_profile") or f"{int(round(v_nom))}V"

        # Common signal provenance & missingness ledger
        mot_k = M.motion_key(mode, vals)
        prov_map = {
            k: (vals.get(k) or {}).get("source", M.UNAVAILABLE)
            for k in ("rpm", "current", "voltage", "housing", "power", "heating_rate", "speed_stability", "vib_rms", "accel_variability", "vib_o1", "vib_o2", "vib_o3", "sound_dbfs", "sound_dom_freq")
        }
        cov_pct = sq.get("coverage_pct", sq.get("completeness_pct", 100.0 if online else 0.0))
        dq_score = _clamp(float(cov_pct) / 100.0)
        if not online:
            dq_score = 0.0
        elif stale_sigs:
            dq_score *= 0.8

        anom_sigs: Dict[str, Dict[str, Any]] = {}
        for a in active_anoms:
            if a.get("signal"):
                anom_sigs[a["signal"]] = a
            for sk in (a.get("affected_signals") or []):
                anom_sigs.setdefault(sk, a)
        anom_ids = [a["id"] for a in active_anoms if a.get("id")]
        fc_ids = [f["forecast_id"] for f in forecasts.values() if f.get("available") and f.get("forecast_id")]
        warn_ids = [w["id"] for w in warns if w.get("id")]
        ref_ver = ref.get("active_version") or ("sim-c1" if mode == "SIMULATION" else None)

        candidates: List[Dict[str, Any]] = []

        def add_candidate(
            *,
            key: str,
            category: str,
            title: str,
            explanation: str,
            action_type: str,
            rationale: str,
            supporting: List[str],
            contradicting: List[str],
            missing: List[str],
            prerequisites: List[str],
            limitations: List[str],
            verification_criteria: List[str],
            applicability_status: str,
            safety_eligibility: str,
            dims: Dict[str, Optional[float]],
            related_anomalies: Optional[List[str]] = None,
            related_forecasts: Optional[List[str]] = None,
            related_warnings: Optional[List[str]] = None,
            expected_benefit: Optional[Dict[str, Any]] = None,
            whatif_scenario: Optional[Dict[str, Any]] = None,
            simulation_action: Optional[Dict[str, Any]] = None,
            current_condition: Optional[Dict[str, Any]] = None,
            proposed_condition: Optional[Dict[str, Any]] = None,
            command_preview: Optional[Dict[str, Any]] = None,
            effort: str = "Low",
            reversibility: str = "Fully reversible",
            disruption: str = "Minimal / passive",
        ) -> None:
            hist = self._comparable_historical(st, mode, [i for i in [top_inc_id] if i], [category])
            if hist["verified_successful"] > hist["verified_unsuccessful"]:
                hist_dim: Optional[float] = _clamp(0.65 + 0.1 * min(3, hist["verified_successful"]))
            elif hist["verified_unsuccessful"] > hist["verified_successful"]:
                hist_dim = 0.25
            else:
                # Missing verified historical intervention evidence is excluded rather than penalizing valid recommendations
                hist_dim = None

            dims_full = dict(dims)
            dims_full.setdefault("historical_support", hist_dim)
            dims_full.setdefault("data_quality", _r(dq_score, 3))

            prev_int_ids = [iv["intervention_id"] for iv in st.interventions[-5:] if iv.get("incident_id") == top_inc_id or iv.get("category") == category]
            op_obs = [d["observations"] for d in st.decisions[-5:] if d.get("observations") and d.get("recommendation_id")]

            candidates.append({
                "key": key,
                "device_id": dev_id,
                "session_id": sess_id,
                "mode": mode,
                "incident_id": top_inc_id,
                "related_anomaly_ids": related_anomalies if related_anomalies is not None else anom_ids[:4],
                "related_forecast_ids": related_forecasts if related_forecasts is not None else fc_ids[:4],
                "related_warning_ids": related_warnings if related_warnings is not None else warn_ids[:3],
                "category": category,
                "title": title,
                "explanation": explanation,
                "proposed_action_type": action_type,
                "supporting_evidence": supporting,
                "contradicting_evidence": contradicting,
                "missing_evidence": missing,
                "rationale": rationale,
                "expected_benefit": expected_benefit,
                "expected_outcome_units": (expected_benefit or {}).get("units"),
                "forecast_uncertainty": {
                    "type": calib["uncertainty_type"],
                    "status": calib["uncertainty_status"],
                    "calibration_level": calib["level"],
                    "observed_thermal_coverage": calib["observed_thermal_coverage"],
                    "note": calib["summary_note"],
                },
                "model_applicability": applicability_status,
                "evidence_quality": "high" if (online and not missing_sigs and not stale_sigs) else ("limited" if online else "unavailable"),
                "execution_eligibility": safety_eligibility,
                "required_prerequisites": prerequisites,
                "limitations": list(limitations),
                "verification_criteria": verification_criteria,
                "reference_version": ref_ver,
                "model_version": ENGINE_VERSION,
                "generated_at": now,
                "historical_context": hist,
                "whatif_ref": whatif_scenario,
                "simulation_action": simulation_action,
                "current_condition": current_condition if current_condition is not None else dict(curr_cond),
                "proposed_condition": proposed_condition,
                "command_preview": command_preview,
                "effort": effort,
                "reversibility": reversibility,
                "disruption": disruption,
                "signal_provenance": {
                    k: prov_map[k]
                    for k in ("rpm", "current", "voltage", "housing", mot_k, *(("sound_dbfs",) if prov_map.get("sound_dbfs") in (M.MEASURED, M.DERIVED) else ()))
                    if k in prov_map
                },
                "investigation_handoff": {
                    "suspected_only": True,
                    "incident_id": top_inc_id,
                    "related_anomaly_ids": related_anomalies if related_anomalies is not None else anom_ids[:4],
                    "related_warning_ids": related_warnings if related_warnings is not None else warn_ids[:3],
                    "supporting_observations": list(supporting),
                    "contradicting_observations": list(contradicting),
                    "missing_evidence": list(missing),
                    "previous_intervention_ids": prev_int_ids,
                    "operator_observations": op_obs,
                },
                "_dims": dims_full,
            })

        # ---------------------------------------------------------------- Condition E: Offline / Disconnected / Telemetry Stale
        if not online:
            reason = meas.get("reason") or ("physical device disconnected or telemetry stale" if mode == "PHYSICAL" else "no simulation running")
            open_summary = f"{len(open_incs)} open incident(s) remain under review ({open_incs[0]['id']})" if open_incs else "No open incident currently active"
            add_candidate(
                key="restore_communication",
                category="sensor_communication",
                title="Restore device telemetry & inspect last incident" if mode == "PHYSICAL" else "Start or resume a simulation scenario",
                explanation=(
                    f"Live telemetry is unavailable ({reason}). No live motor condition conclusions or fault-specific repairs can be validated from stale readings."
                ),
                action_type="restore_telemetry",
                rationale="Disconnected or stale frames invalidate live anomaly and forecast continuity; open incidents remain preserved without false recovery.",
                supporting=[f"Connection status: {meas.get('state_label') or meas.get('connection') or 'offline'}", open_summary],
                contradicting=[],
                missing=["Fresh live telemetry frames (RPM, current, bus voltage, housing temperature)"],
                prerequisites=["Verify USB/Wi-Fi physical link and handshake" if mode == "PHYSICAL" else "Start a scenario in Scenario Studio"],
                limitations=["Do not infer recovered motor health from disconnected/stale telemetry."],
                verification_criteria=["Fresh telemetry resumes with valid primary signals and open incidents re-evaluate automatically."],
                applicability_status="SUPPORTED_EVIDENCE_COLLECTION",
                safety_eligibility="PASSIVE_SAFE",
                related_anomalies=[],
                related_forecasts=[],
                dims={
                    "evidence_relevance": 0.92,
                    "expected_improvement": None,
                    "forecast_reliability": None,
                    "data_quality": 0.10,
                    "practical_feasibility": 0.95,
                },
                effort="Low",
                reversibility="Non-intrusive",
                disruption="None (communication check)",
            )
            if open_incs:
                add_candidate(
                    key="review_last_incident",
                    category="diagnostic_evidence",
                    title=f"Review historical evidence for {open_incs[0]['id']}",
                    explanation=f"Inspect recorded pre-disconnect evidence and operator notes for {open_incs[0]['id']} ({open_incs[0]['title']}).",
                    action_type="review_incident_history",
                    rationale="Historical evidence remains intact on disk even while live telemetry is interrupted.",
                    supporting=[f"Latest open incident: {open_incs[0]['id']} ({open_incs[0]['severity']}) — {open_incs[0]['summary']}"],
                    contradicting=[],
                    missing=["Live verification telemetry after disconnect"],
                    prerequisites=[],
                    limitations=["Historical review shows pre-disconnect conditions only."],
                    verification_criteria=["Operator records inspection notes or resumes monitoring once link returns."],
                    applicability_status="SUPPORTED_EVIDENCE_COLLECTION",
                    safety_eligibility="PASSIVE_SAFE",
                    related_anomalies=[],
                    related_forecasts=[],
                    dims={
                        "evidence_relevance": 0.72,
                        "expected_improvement": None,
                        "forecast_reliability": None,
                        "data_quality": 0.25,
                        "practical_feasibility": 0.92,
                    },
                )
            return candidates

        # Extract key multi-sensor evidence flags (from active anomalies + Page 2 statistical signals)
        stat_sigs = operational_signals(anom)
        cur_stat_z = (stat_sigs.get("current") or {}).get("robust_z")
        rpm_stat_z = (stat_sigs.get("rpm") or {}).get("robust_z")
        vib_stat_z = (stat_sigs.get(mot_k) or stat_sigs.get("vib_rms") or stat_sigs.get("accel_variability") or {}).get("robust_z")
        sound_stat_z = (stat_sigs.get("sound_dbfs") or {}).get("robust_z")
        sound_freq_z = (stat_sigs.get("sound_dom_freq") or {}).get("robust_z")
        has_acoustic_anom = bool(
            "sound_dbfs" in anom_sigs
            or "sound_dom_freq" in anom_sigs
            or (_fin(sound_stat_z) and abs(float(sound_stat_z)) >= 4.0)
            or (_fin(sound_freq_z) and abs(float(sound_freq_z)) >= 4.0)
        )

        has_elec_anom = any(
            k in anom_sigs or a.get("signature", "").startswith(("R4", "ANOMALY_ELECTR", "CURRENT", "VOLTAGE", "SUPPLY"))
            for a in active_anoms for k in ("current", "voltage", "power")
        )
        has_curr_high = (
            "current" in anom_sigs
            or (_fin(cur_stat_z) and float(cur_stat_z) >= 2.2)
            or (active_anoms and any(c.get("signal") == "current" and abs(float(c.get("z_score") or 0)) >= 2.2 for c in operational_contributions(anom)))
        )
        has_volt_issue = bool(
            (_fin(volt_val) and not (v_min <= float(volt_val) <= v_max) and (duty_val or 0) > 0)
            or any(
                "VOLTAGE" in str(a.get("signature", "")) and "FLATLINE" not in str(a.get("signature", ""))
                for a in active_anoms
            )
        )
        has_rpm_drop = (
            "rpm" in anom_sigs
            or (_fin(rpm_stat_z) and float(rpm_stat_z) <= -2.2)
            or any("NO_SHAFT_RESPONSE" in str(a.get("signature", "")) for a in active_anoms)
        )
        live_orders = [
            (ok, _r((vals.get(ok) or {}).get("value"), 4))
            for ok in ("vib_o1", "vib_o2", "vib_o3")
            if (vals.get(ok) or {}).get("source") in (M.MEASURED, M.DERIVED) and _fin((vals.get(ok) or {}).get("value"))
        ]
        has_vib_anom = (
            any(k in anom_sigs for k in ("vib_rms", "accel_variability", "vib_o1", "vib_o2", "vib_o3", "v1x", "v2x", "v3x", "vhf"))
            or (_fin(vib_stat_z) and abs(float(vib_stat_z)) >= 2.2)
            or any(_fin((stat_sigs.get(ok) or {}).get("robust_z")) and abs(float(stat_sigs[ok]["robust_z"])) >= 2.2 for ok in ("vib_o1", "vib_o2", "vib_o3"))
        )
        has_temp_anom = bool(
            (temp_val is None or float(temp_val) >= 40.0)
            and ("housing" in anom_sigs or "heating_rate" in anom_sigs or any(w.get("signal") == "housing" for w in warns))
        )
        rec_info = (anom or {}).get("recurrence") or {}
        has_recurring = int(rec_info.get("total_recurring") or 0) > 0 or any(int(a.get("episodes") or 1) >= 2 for a in active_anoms)
        has_contradiction = bool(
            (sim_wb.get("posterior") or {}).get("conflict")
            or (has_curr_high and has_rpm_drop and not has_temp_anom and not has_volt_issue)
            or (anom.get("multivariate") or {}).get("available") is False and bool(active_anoms)
        )
        high_curr_low_rpm = bool(
            any("ELECTRO_MECH_COUPLE" in str(a.get("signature", "")) for a in active_anoms)
            or (has_curr_high and has_rpm_drop and not has_volt_issue)
        )
        # When controller PWM is saturated at its permitted max_duty_pct ceiling without high current or vibration,
        # speed shortfall reflects the active PWM/supply ceiling rather than mechanical drag.
        saturated_ceiling_only = bool(
            pwm_saturated
            and not has_vib_anom
            and not (_fin(cur_val) and float(cur_val) >= 2.5)
            and not any(a.get("signature") == "NO_SHAFT_RESPONSE" for a in active_anoms)
        )
        missing_rpm = "rpm" in unavailable_sigs
        missing_any_primary = [s for s in ("rpm", "current", "voltage", "housing", "acceleration") if s in unavailable_sigs]
        drive_mode_up = str(curr_cond.get("drive_mode") or "").upper()
        drive_active = bool(
            (_fin(rpm_val) and float(rpm_val) > 80.0)
            or (_fin(duty_val) and float(duty_val) > 5.0)
            or drive_mode_up in ("CLOSED_LOOP", "CLOSED")
            or (drive_mode_up in ("OPEN_LOOP", "OPEN") and _fin(duty_val) and float(duty_val) > 0.5)
        )
        speed_stab_val = (vals.get("speed_stability") or {}).get("value") if (vals.get("speed_stability") or {}).get("source") in (M.MEASURED, M.DERIVED, M.SIMULATED) else None
        rpm_contrib = next((abs(float(c.get("z_score") or 0)) for c in operational_contributions(anom) if c.get("signal") == "rpm"), 0.0)
        speed_unstable = bool(
            (_fin(speed_stab_val) and float(speed_stab_val) >= 0.08)
            or any("SPEED_INSTAB" in str(a.get("signature", "")) or "HUNT" in str(a.get("signature", "")) for a in active_anoms)
            or (not missing_rpm and rpm_contrib >= 2.8 and _fin(rpm_stat_z) and abs(float(rpm_stat_z)) >= 2.8 and not has_rpm_drop)
        )
        sp_val_raw = curr_cond.get("setpoint_rpm")
        speed_deficit_safe = bool(
            _fin(sp_val_raw)
            and _fin(rpm_val)
            and not missing_rpm
            and (float(sp_val_raw) - float(rpm_val)) >= 80.0
            and not has_volt_issue
            and not high_curr_low_rpm
            and not pwm_saturated
            and not has_curr_high
            and not has_temp_anom
            and not has_vib_anom
        )
        severe_fault = bool(
            (mode == "SIMULATION" and any(a.get("severity") == "critical" for a in active_anoms))
            or (_fin(temp_val) and float(temp_val) >= t_stop - 3.0)
            or (_fin(cur_val) and float(cur_val) >= i_stop * 0.88)
        )

        # ---------------------------------------------------------------- Category 4: Missing / Stale Sensor Inspection
        if missing_any_primary:
            miss_labels = ", ".join(missing_any_primary)
            hall_specific = "rpm" in missing_any_primary
            add_candidate(
                key="inspect_missing_sensors",
                category="sensor_communication",
                title="Inspect Hall speed sensor wiring & mounting" if hall_specific and len(missing_any_primary) == 1 else f"Inspect missing/stale sensor signals ({miss_labels})",
                explanation=(
                    "Speed (RPM) telemetry is unavailable while other signals remain measurable. Inspect the A3144 Hall-effect wiring, pull-up/connector seating, and magnet alignment; do not infer or fabricate motor speed."
                    if hall_specific and len(missing_any_primary) == 1
                    else f"One or more primary telemetry channels ({miss_labels}) reported invalid/stale status. Restore valid measurements before relying on cross-sensor conclusions."
                ),
                action_type="sensor_inspection",
                rationale="Sensor unavailability restricts speed-dependent or multivariate analysis; valid electrical/thermal monitoring continues independently.",
                supporting=[f"{s}: {prov_map.get(s, 'UNAVAILABLE')}" for s in missing_any_primary]
                + [f"Other available channels: {', '.join(k for k in ('current', 'voltage', 'housing') if prov_map.get(k) in (M.MEASURED, M.SIMULATED)) or 'none'}"],
                contradicting=[],
                missing=[f"Valid measured {miss_labels} channel"],
                prerequisites=["Perform inspection with drive stopped / isolated before touching wiring"],
                limitations=["Torque, speed-normalized vibration and reference comparison remain gated where required sensors are absent."],
                verification_criteria=[f"Measurement provenance for {miss_labels} returns to MEASURED with valid frames."],
                applicability_status="SUPPORTED_INSPECTION",
                safety_eligibility="PASSIVE_SAFE",
                dims={
                    "evidence_relevance": 0.90 if hall_specific or any("SENSOR_" in str(a.get("signature", "")) for a in active_anoms) else 0.78,
                    "expected_improvement": None,
                    "forecast_reliability": None,
                    "practical_feasibility": 0.86,
                },
                effort="Low–Medium",
                reversibility="Non-intrusive",
                disruption="Brief inspection pause recommended",
            )

        # ---------------------------------------------------------------- Category 2: Mechanical Inspection (Coupled Current+Speed or Vibration)
        if (high_curr_low_rpm and not saturated_ceiling_only) or has_vib_anom or any(a.get("signature") == "NO_SHAFT_RESPONSE" for a in active_anoms):
            supp = []
            if has_curr_high:
                supp.append(f"Current elevation observed ({_r(cur_val, 2)} A, anomaly active)")
            if has_rpm_drop and not missing_rpm:
                supp.append(f"Measured speed drop/deficit ({_r(rpm_val, 0)} rpm)")
            if _fin(volt_val) and not has_volt_issue:
                supp.append(f"Bus voltage remains within nominal window ({_r(volt_val, 2)} V)")
            if has_vib_anom:
                if mode == "PHYSICAL" and mot_k == "vib_rms":
                    v_rms = _r((vals.get("vib_rms") or {}).get("value"), 4)
                    supp.append(
                        f"400 Hz ADXL345 FIFO vibration RMS exceeds baseline ({v_rms} g; 2–180 Hz dynamic band, gravity removed)"
                        if v_rms is not None
                        else "400 Hz ADXL345 FIFO dynamic vibration RMS exceeds expected baseline"
                    )
                    if live_orders:
                        ord_txt = ", ".join(f"{ok.replace('vib_o', '')}x={ov} g" for ok, ov in live_orders)
                        supp.append(f"400 Hz FIFO shaft-order RMS context: {ord_txt}")
                elif mode == "PHYSICAL":
                    av_v = _r((vals.get("accel_variability") or {}).get("value"), 4)
                    supp.append(
                        f"Total ADXL345 acceleration variability exceeds baseline ({av_v} g; coarse std-dev proxy, 400 Hz vibration RMS unavailable)"
                        if av_v is not None
                        else "Total ADXL345 acceleration variability exceeds expected baseline (coarse std-dev proxy, not 400 Hz vibration RMS)"
                    )
                else:
                    v_rms = _r((vals.get("vib_rms") or {}).get("value"), 4)
                    supp.append(f"Simulated vibration RMS exceeds expected baseline ({v_rms} g)" if v_rms is not None else "Simulated vibration RMS exceeds expected baseline")
            sound_db_val = (vals.get("sound_dbfs") or {}).get("value") if (vals.get("sound_dbfs") or {}).get("source") in (M.MEASURED, M.DERIVED) else None
            sound_f0_val = (vals.get("sound_dom_freq") or {}).get("value") if (vals.get("sound_dom_freq") or {}).get("source") in (M.MEASURED, M.DERIVED) else None
            if has_acoustic_anom and _fin(sound_db_val):
                f0_note = f", dominant {_r(sound_f0_val, 0)} Hz" if _fin(sound_f0_val) else ""
                supp.append(
                    f"Supporting acoustic context (INMP441, uncalibrated): {_r(sound_db_val, 1)} dBFS{f0_note} — diagnostic context only, not a standalone action trigger"
                )
            contra = []
            if pwm_saturated:
                duty_cap_str = f"{max_duty_pct:.1f}%" if max_duty_pct is not None else "configured max"
                contra.append(
                    f"Controller PWM is saturated at {duty_cap_str} duty under {supply_profile} supply — speed deficit may reflect the active PWM/supply ceiling rather than mechanical drag"
                )
            if mode == "PHYSICAL" and mot_k != "vib_rms":
                contra.append("Physical hardware currently reports total ADXL345 acceleration variability only (400 Hz FIFO vibration RMS & shaft-order FFT unavailable)")
            if mode == "PHYSICAL" and mot_k == "vib_rms":
                mot_phrase = "400 Hz FIFO dynamic vibration RMS" + (" and 1x/2x/3x shaft-order amplitudes" if live_orders else "")
            elif mode == "PHYSICAL":
                mot_phrase = "coarse total acceleration variability"
            else:
                mot_phrase = "simulated vibration"
            add_candidate(
                key="inspect_mechanical_resistance",
                category="mechanical_inspection",
                title="Inspect mechanical resistance, coupling alignment & mounting",
                explanation=(
                    f"Observed current demand and speed / {mot_phrase} behavior suggest possible mechanical drag, rotor resistance, shaft coupling misalignment, or loose mounting. This is a suspected physical cause, not a confirmed bearing failure."
                    + (f" Note: controller PWM is saturated at {max_duty_pct:.1f}% duty ({supply_profile} supply), so verify whether setpoint exceeds the active PWM/supply ceiling." if pwm_saturated and max_duty_pct is not None else "")
                ),
                action_type="mechanical_inspection",
                rationale=f"Simultaneous electrical load rise with speed drop or elevated {mot_phrase} under normal bus voltage commonly indicates mechanical resistance or looseness; physical confirmation is needed.",
                supporting=supp or ["Mechanical or coupled electro-mechanical anomaly flagged"],
                contradicting=contra,
                missing=["Direct mechanical inspection of shaft freedom, coupling set-screws, and mount fasteners"]
                + (["Validated speed-step diagnostic test (simulation-only)"] if mode == "PHYSICAL" else []),
                prerequisites=["De-energize motor / verify duty 0% before touching mechanical coupling"],
                limitations=[
                    "Cannot distinguish bearing wear, coupling bind, or looseness from scalar sensors alone without investigation.",
                    *(["Active PWM/supply ceiling (pwm_saturated=True) can limit top speed even without mechanical drag."] if pwm_saturated else []),
                    *(["400 Hz FIFO vibration RMS covers 2–180 Hz dynamic acceleration (distinct from coarse total acceleration variability); higher-frequency bearing race faults still require physical inspection."] if mode == "PHYSICAL" and mot_k == "vib_rms" else []),
                    *(["INMP441 acoustic dBFS / FFT is uncalibrated relative audio context only and never serves as a standalone motor action trigger or physical effectiveness metric."] if has_acoustic_anom and _fin(sound_db_val) else []),
                    *(["Physical anomaly detector awaits motor-specific healthy reference."] if mode == "PHYSICAL" and not ref.get("comparable") else []),
                ],
                verification_criteria=["Mechanical inspection recorded; post-inspection current/speed ratio returns within reference bounds during steady run."],
                applicability_status="SUPPORTED_INSPECTION",
                safety_eligibility="PASSIVE_SAFE",
                dims={
                    "evidence_relevance": (0.76 if pwm_saturated else 0.90) if high_curr_low_rpm else 0.79,
                    "expected_improvement": None,
                    "forecast_reliability": None,
                    "practical_feasibility": 0.72,
                },
                effort="Medium",
                reversibility="Non-intrusive inspection",
                disruption="Requires brief motor stop",
            )

        if pwm_saturated:
            duty_cap_str = f"{max_duty_pct:.1f}%" if max_duty_pct is not None else "configured max"
            add_candidate(
                key="adjust_setpoint_pwm_ceiling",
                category="hypothetical_adjustment",
                title=f"Target speed exceeds {duty_cap_str} PWM / {supply_profile} supply ceiling",
                explanation=(
                    f"Controller output is saturated at {duty_cap_str} max permitted PWM under the active {supply_profile} bus ({_r(volt_val, 2) or '—'} V); requested speed cannot be reached without raising permitted max duty or supply headroom."
                ),
                action_type="setpoint_ceiling_review",
                rationale="PWM saturation caps terminal voltage delivered to the motor, producing a speed deficit without requiring mechanical drag.",
                supporting=[
                    f"Controller pwm_saturated=True at {duty_cap_str} max duty",
                    f"Active supply profile {supply_profile} (voltage {_r(volt_val, 2) or '—'} V, band [{v_min:.1f}, {v_max:.1f}] V)",
                ],
                contradicting=(["Motor current is also elevated" if (_fin(cur_val) and float(cur_val) >= 2.5) else ""]),
                missing=[],
                prerequisites=["Review Hardware Manager max_duty_pct and bench PSU voltage setting before requesting higher RPM"],
                limitations=["Passive advisory only; does not alter firmware limits or motor setpoint."],
                verification_criteria=["Requested setpoint stays within achievable RPM under active max_duty_pct and supply voltage without sustained PWM saturation."],
                applicability_status="SUPPORTED_INSPECTION",
                safety_eligibility="PASSIVE_SAFE",
                dims={
                    "evidence_relevance": 0.88 if saturated_ceiling_only else 0.78,
                    "expected_improvement": None,
                    "forecast_reliability": None,
                    "practical_feasibility": 0.90,
                },
                effort="Low",
                reversibility="Fully reversible",
                disruption="None",
            )

        # ---------------------------------------------------------------- Category 1: Electrical Inspection
        # Emit for voltage-rail excursions, idle/wiring faults, or overcurrent without coupled mechanical speed drop.
        if has_volt_issue or ((has_elec_anom or has_curr_high) and not high_curr_low_rpm):
            supp_e = []
            if has_volt_issue and _fin(volt_val):
                supp_e.append(f"Bus voltage {_r(volt_val, 2)} V is outside [{v_min:.1f}, {v_max:.1f}] V protection window")
            if _fin(cur_val):
                supp_e.append(f"Current measured at {_r(cur_val, 2)} A (stop limit {i_stop:.1f} A)")
            if "power" in vals and _fin(vals["power"].get("value")):
                supp_e.append(f"Electrical input power {_r(vals['power']['value'], 1)} W ({prov_map.get('power')})")
            add_candidate(
                key="inspect_electrical_supply",
                category="electrical_inspection",
                title="Inspect power supply, terminals & BTS7960 electrical demand",
                explanation=(
                    "Review DC supply rail stability, terminal connections, INA219 sense wiring, and BTS7960 driver demand to isolate supply voltage sag/ripple from downstream load anomalies."
                ),
                action_type="electrical_inspection",
                rationale="Electrical anomalies or supply-band deviations affect both torque production and thermal dissipation.",
                supporting=supp_e or ["Electrical signal deviation detected"],
                contradicting=["No voltage dropout observed" if _fin(volt_val) and (v_min <= float(volt_val) <= v_max) else ""],
                missing=["Multimeter supply check under loaded vs unloaded step"],
                prerequisites=["Verify power supply voltage & polarity safely"],
                limitations=["Electrical inspection alone does not isolate internal brush wear or mechanical friction."],
                verification_criteria=[f"Supply voltage holds inside [{v_min:.1f}, {v_max:.1f}] V under load with reduced electrical deviation."],
                applicability_status="SUPPORTED_INSPECTION",
                safety_eligibility="PASSIVE_SAFE",
                dims={
                    "evidence_relevance": 0.91 if has_volt_issue else (0.76 if not high_curr_low_rpm else 0.70),
                    "expected_improvement": None,
                    "forecast_reliability": None,
                    "practical_feasibility": 0.84,
                },
                effort="Low",
                reversibility="Non-intrusive",
                disruption="Low",
            )

        # ---------------------------------------------------------------- Category 3: Thermal Management
        if has_temp_anom or (_fin(temp_val) and float(temp_val) >= t_warn - 4.0) or (_fin(hr_val) and float(hr_val) >= 2.0 and _fin(temp_val) and float(temp_val) >= 40.0):
            th_fc = forecasts.get("housing") or {}
            th_tc = th_fc.get("threshold_check") or {}
            th_supp = []
            if _fin(temp_val):
                th_supp.append(f"Housing temperature at {_r(temp_val, 1)} °C (warn {t_warn:.0f} °C / stop {t_stop:.0f} °C)")
            if _fin(hr_val):
                th_supp.append(f"Derived heating rate {float(hr_val):+.2f} °C/min")
            if th_tc.get("crossing_h_s") is not None:
                th_supp.append(f"Forecast trajectory approaches {th_tc.get('applicable_limit')} °C in ~+{th_tc['crossing_h_s']} s ({calib['uncertainty_type']})")

            th_rel_score: Optional[float] = None
            if th_tc.get("crossing_h_s") is not None:
                th_rel_score = 0.75 if (mode == "SIMULATION" and not calib["calibration_insufficient"]) else 0.35
            if calib["calibration_insufficient"]:
                th_supp.append(f"Calibration limit: {calib['reasons'][0]}" if calib["reasons"] else "Weak thermal interval calibration")

            add_candidate(
                key="inspect_cooling_thermal",
                category="thermal_management",
                title="Inspect cooling airflow, heatsink & sustained thermal rise",
                explanation=(
                    "Check fan airflow, heatsink seating, ventilation, and DS18B20 probe mounting. Sustained housing temperature rise may cross thermal limits even before mechanical faults stabilize."
                ),
                action_type="cooling_inspection",
                rationale="Thermal protection at 50 °C warn / 60 °C stop activates on hardware regardless of prediction calibration; physical airflow inspection is reversible and safe.",
                supporting=th_supp or ["Elevated housing thermal trend detected"],
                contradicting=[],
                missing=[],
                prerequisites=["Avoid touching hot housing (>50 °C) directly; confirm surface safety first"],
                limitations=[
                    calib["summary_note"],
                ],
                verification_criteria=["Heating rate flattens and housing stabilizes below 50 °C diagnostic warning band."],
                applicability_status="SUPPORTED_INSPECTION",
                safety_eligibility="PASSIVE_SAFE",
                dims={
                    "evidence_relevance": 0.90 if any(w.get("signal") == "housing" for w in warns) else 0.80,
                    "expected_improvement": None,
                    "forecast_reliability": th_rel_score,
                    "practical_feasibility": 0.88,
                },
                effort="Low",
                reversibility="Fully reversible",
                disruption="None / minimal",
            )

        # ---------------------------------------------------------------- Category 6: Hypothetical Operating Adjustments (Reusing Page 3 page4-whatif-contract-v1)
        if whatif.get("available") and isinstance(whatif.get("scenarios"), list) and len(whatif["scenarios"]) >= 2:
            sc_map = {s.get("scenario_type"): s for s in whatif["scenarios"] if s.get("scenario_type")}
            cont = sc_map.get("continue_current")
            red = sc_map.get("reduce_demand")
            stop_c = sc_map.get("stop_cool")

            for sc_key, sc_obj, action_tag, title_txt, feas_score in (
                (
                    "hypothetical_reduce_demand",
                    red,
                    "reduce_demand_whatif",
                    f"Compare hypothetical speed/demand reduction ({_r((red or {}).get('hypothetical_operating_change', {}).get('target_rpm'), 0) or 'reduced'} rpm)",
                    0.76,
                ),
                (
                    "hypothetical_stop_cool",
                    stop_c,
                    "stop_cool_whatif",
                    "Compare hypothetical drive stop & cooling coast-down",
                    0.62,
                ),
            ):
                if not sc_obj:
                    continue
                diffs = sc_obj.get("predicted_differences") or {}
                dT = diffs.get("delta_housing_c")
                dI = diffs.get("delta_current_a")
                dP = diffs.get("delta_power_w")
                eligible_sc = bool(sc_obj.get("comparison_eligible"))
                raw_imp = 0.0
                has_numeric_imp = False
                if _fin(dT) and float(dT) < 0:
                    raw_imp = max(raw_imp, _clamp(abs(float(dT)) / 12.0))
                    has_numeric_imp = True
                if _fin(dI) and float(dI) < 0:
                    raw_imp = max(raw_imp, _clamp(abs(float(dI)) / 2.0))
                    has_numeric_imp = True
                # Enforce Page 3 calibration limitation: never present uncalibrated or synthetic points as guaranteed physical outcome
                att_imp = round(raw_imp * calib["benefit_attenuation_factor"], 3) if has_numeric_imp else None
                unc_b = sc_obj.get("uncertainty") or {}
                lo_t = (unc_b.get("lo_housing") or [None])[-1]
                hi_t = (unc_b.get("hi_housing") or [None])[-1]

                can_sim_exec = bool(
                    mode == "SIMULATION"
                    and sim_wb.get("active")
                    and (sim_wb.get("gate") or {}).get("verdict") == "ACT"
                )
                exec_elig = "SIMULATION_COMMAND_ELIGIBLE" if (mode == "SIMULATION" and sim_wb.get("active")) else (
                    "PHYSICAL_EXECUTION_NOT_VALIDATED" if mode == "PHYSICAL" else "PASSIVE_SAFE"
                )
                app_status = (
                    "SIMULATION_ONLY_ACTION"
                    if (mode == "SIMULATION" and can_sim_exec)
                    else ("CONDITIONAL_HYPOTHETICAL" if eligible_sc else "PHYSICAL_EXECUTION_NOT_VALIDATED")
                )

                sup_list = [
                    f"Page 3 scenario {sc_obj.get('scenario_id')} vs continue_current (forecast {sc_obj.get('forecast_id')}, +{sc_obj.get('hypothetical_operating_change', {}).get('horizon_s', 60)} s horizon)",
                ]
                if _fin(dT):
                    sup_list.append(f"Exploratory thermal delta: {float(dT):+.2f} °C" + (f" (spread [{lo_t:.2f}..{hi_t:.2f}] °C)" if _fin(lo_t) and _fin(hi_t) else ""))
                if _fin(dI):
                    sup_list.append(f"Exploratory current delta: {float(dI):+.3f} A")
                if calib["calibration_insufficient"]:
                    sup_list.append(f"Treated as conditional/exploratory: {calib['summary_note']}")

                is_stop_sc = sc_obj.get("scenario_type") == "stop_cool"
                # Orthogonal criteria: evidence_relevance stays independent of forecast calibration;
                # urgent critical protection near stop limits (Situation G) elevates STOP clearly.
                has_issue = bool(active_anoms or warns or open_incs)
                if is_stop_sc and severe_fault and drive_active:
                    rel_score = 0.97
                    att_imp = 0.94
                    fc_rel = 0.92
                    feas_val = 0.96
                else:
                    rel_score = 0.74 if has_issue else 0.42
                    fc_rel = 0.28 if calib["calibration_insufficient"] else (0.58 if mode == "SIMULATION" else 0.45)
                    feas_val = feas_score if mode == "SIMULATION" else None
                sc_target_rpm = 0.0 if is_stop_sc else sc_obj.get("hypothetical_operating_change", {}).get("target_rpm")
                sim_act = None
                if mode == "SIMULATION":
                    sim_act = {
                        "action": "STOP" if is_stop_sc else "REDUCE_SPEED",
                        "target_rpm": sc_target_rpm,
                        "requires_deliberate_confirmation": True,
                        "gate_verdict": (sim_wb.get("gate") or {}).get("verdict"),
                        "pending_approval": bool(sim_wb.get("pending_approval")),
                    }
                cmd_prev = (
                    {"action": "STOP", "params": {}, "label": "STOP (coast to 0 rpm)"}
                    if is_stop_sc
                    else (
                        {"action": "SET_SPEED", "params": {"rpm": round(float(sc_target_rpm), 0)}, "label": f"SET_SPEED {int(round(float(sc_target_rpm)))} rpm"}
                        if _fin(sc_target_rpm) and float(sc_target_rpm) > 0
                        else None
                    )
                )
                prop_cond = (
                    {**curr_cond, "rpm": 0, "setpoint_rpm": 0, "duty_pct": 0.0, "drive_mode": "IDLE"}
                    if is_stop_sc
                    else ({**curr_cond, "rpm": _r(sc_target_rpm, 0), "setpoint_rpm": _r(sc_target_rpm, 0)} if _fin(sc_target_rpm) else None)
                )

                add_candidate(
                    key=sc_key,
                    category="hypothetical_adjustment",
                    title=title_txt,
                    explanation=(
                        f"Hypothetical counterfactual evaluation using Page 3 {sc_obj.get('model_version')} scenario comparison. Selecting this option reviews assumptions and does not send any command to the physical motor."
                    ),
                    action_type=action_tag,
                    rationale=sc_obj.get("applicability") or "Page 3 counterfactual comparison against continue_current baseline.",
                    supporting=sup_list,
                    contradicting=[],
                    missing=[] if eligible_sc else ["Validated physical action-conditioned outcome model for this motor"],
                    prerequisites=(
                        ["Use manual motor controls or record operator adjustment separately if applying physically."]
                        if mode == "PHYSICAL"
                        else ["Verify Decision Gate & Safety Supervisor checks before deliberate simulation dispatch."]
                    ),
                    limitations=list(sc_obj.get("limitations") or []) + calib["reasons"][:2],
                    verification_criteria=[
                        "If implemented manually or in simulation, verify actual recovery metrics over fresh post-intervention telemetry in Recovery Verification."
                    ],
                    applicability_status=app_status,
                    safety_eligibility=exec_elig,
                    expected_benefit={
                        "hypothetical_only": True,
                        "calibrated": bool((calib_readiness or {}).get("expected_benefit_calibrated")),
                        "delta_housing_c": dT,
                        "delta_current_a": dI,
                        "delta_rpm": diffs.get("delta_rpm"),
                        "delta_power_w": dP,
                        "delta_energy_j": diffs.get("delta_energy_j"),
                        "lo_housing_c": lo_t,
                        "hi_housing_c": hi_t,
                        "units": {"housing": "°C", "current": "A", "rpm": "rpm", "power": "W", "energy": "J"},
                        "baseline_scenario_id": (cont or {}).get("scenario_id"),
                    },
                    whatif_scenario=sc_obj,
                    simulation_action=sim_act,
                    proposed_condition=prop_cond,
                    command_preview=cmd_prev,
                    dims={
                        "evidence_relevance": _r(rel_score, 3),
                        "expected_improvement": att_imp,
                        "forecast_reliability": fc_rel,
                        "practical_feasibility": feas_val,
                    },
                    effort="Low (simulation)" if mode == "SIMULATION" else "Manual control decision",
                    reversibility="Reversible" if sc_obj.get("scenario_type") != "stop_cool" else "Stops operation",
                    disruption="Throughput reduction" if sc_obj.get("scenario_type") == "reduce_demand" else "Stops drive",
                )

        # ---------------------------------------------------------------- Category 5: Additional Diagnostic Evidence
        healthy_now = (not active_anoms and not warns and not open_incs and not missing_any_primary)
        need_evidence = bool(
            (not healthy_now)
            and (
                open_incs
                or active_anoms
                or has_recurring
                or has_contradiction
                or (mode == "PHYSICAL" and not ref.get("comparable"))
                or calib["calibration_insufficient"]
                or (sim_wb.get("gate") or {}).get("verdict") in ("RUN_DIAGNOSTIC_TEST", "REQUEST_MORE_DATA", "ESCALATE_HUMAN")
            )
        )
        if need_evidence:
            ev_supp = []
            if active_anoms:
                ev_supp.append(f"{len(active_anoms)} active anomaly condition(s) across current window")
            if has_recurring:
                ev_supp.append(f"Recurring abnormality observed ({rec_info.get('total_recurring', 1)} recurring pattern(s) across episodes)")
            if has_contradiction:
                ev_supp.append("Partial or conflicting multi-sensor / hypothesis evidence warrants structured root-cause isolation")
            if mode == "PHYSICAL" and not ref.get("comparable"):
                ev_supp.append(f"Healthy physical reference not matched/active ({ref.get('state', 'UNAVAILABLE')})")
            if calib["calibration_insufficient"]:
                ev_supp.append("Forecast uncertainty calibration requires additional empirical verification or investigation")
            if sim_wb.get("gate"):
                ev_supp.append(f"Simulation decision gate currently reports {sim_wb['gate'].get('verdict')}: {sim_wb['gate'].get('reason')}")
            add_candidate(
                key="collect_diagnostic_evidence",
                category="diagnostic_evidence",
                title="Open Diagnostic Investigation / collect targeted evidence window",
                explanation=(
                    "When multiple electrical, thermal, or mechanical explanations remain plausible—or forecast calibration, recurring episodes, and healthy-reference coverage remain incomplete—collect sustained observations or inspect deeper diagnostic evidence before acting."
                ),
                action_type="open_investigation",
                rationale="Evidence collection prevents premature corrective actions under ambiguous or recurring conditions.",
                supporting=ev_supp or ["Ongoing condition warrants deeper diagnostic verification"],
                contradicting=(["Competing sensor indications unresolved without targeted investigation"] if has_contradiction else []),
                missing=["Confirmed root-cause separation or validated healthy reference baseline"],
                prerequisites=[],
                limitations=["Page 4 summarizes evidence sufficiency without duplicating Page 5 causal root-cause ranking."],
                verification_criteria=["Evidence sufficiency resolves ambiguity or establishes comparable reference baseline."],
                applicability_status="SUPPORTED_EVIDENCE_COLLECTION",
                safety_eligibility="PASSIVE_SAFE",
                dims={
                    "evidence_relevance": (0.72 if mode == "SIMULATION" and not has_contradiction else (0.88 if (has_contradiction or has_recurring) else (0.84 if (not active_anoms or high_curr_low_rpm or calib["calibration_insufficient"]) else 0.72))),
                    "expected_improvement": None,
                    "forecast_reliability": None,
                    "practical_feasibility": 0.94,
                },
                effort="Minimal",
                reversibility="Non-intrusive",
                disruption="None (observation only)",
            )

        # ---------------------------------------------------------------- Category 6b: Supported Motor-Control Options (SET_SPEED / SET_PWM / SET_RAMP / STOP / START)
        # Always offer situation-adapted Options A/B/C/D when online (covering Situations A-H across running & IDLE states).
        has_any_issue = bool(
            active_anoms or warns or open_incs or has_curr_high or has_volt_issue
            or has_temp_anom or has_vib_anom or pwm_saturated or high_curr_low_rpm or speed_unstable
        )
        seen_cand_keys = {c["key"] for c in candidates}
        if online:
            exec_elig_ctrl = "SIMULATION_COMMAND_ELIGIBLE" if mode == "SIMULATION" else "PHYSICAL_EXECUTION_NOT_VALIDATED"
            app_ctrl = "SIMULATION_ONLY_ACTION" if mode == "SIMULATION" else "CONDITIONAL_HYPOTHETICAL"
            rel_speed = 0.86 if (mode == "SIMULATION" and has_any_issue) else (0.78 if has_any_issue else 0.66)
            rel_pwm = 0.79 if (speed_unstable or has_volt_issue or pwm_saturated) else (0.75 if has_any_issue else 0.64)
            rel_ramp = 0.86 if speed_unstable else (0.71 if has_any_issue else 0.62)
            rel_stop = 0.94 if (severe_fault and drive_active) else (0.78 if has_any_issue else 0.58)
            rpm_limit_max = float(self._limit_val(limits, "rpm", 3000.0, "max_rpm"))

            if drive_active:
                sp_val = curr_cond.get("setpoint_rpm")
                ref_rpm_src = float(rpm_val) if (_fin(rpm_val) and float(rpm_val) >= 450.0) else (float(sp_val) if (_fin(sp_val) and float(sp_val) >= 450.0) else 0.0)
                if "hypothetical_reduce_demand" not in seen_cand_keys and ref_rpm_src >= 450.0 and not missing_rpm and not speed_deficit_safe:
                    factor = 0.70 if has_any_issue else 0.85
                    target_rpm = float(round(max(300.0, ref_rpm_src * factor) / 50.0) * 50.0)
                    if target_rpm < ref_rpm_src - 20.0:
                        add_candidate(
                            key="hypothetical_reduce_demand",
                            category="hypothetical_adjustment",
                            title=f"Reduce shaft speed to {int(round(target_rpm))} rpm",
                            explanation="Lower the target speed so the motor runs smoothly under lower stress, heat, and vibration.",
                            action_type="reduce_demand_whatif",
                            rationale="Lower shaft speed reduces centrifugal vibration (~speed²) and electrical/thermal load.",
                            supporting=[f"Current speed {_r(rpm_val, 0) or '0'} rpm → proposed {int(round(target_rpm))} rpm"],
                            contradicting=[],
                            missing=([] if mode == "SIMULATION" else ["Validated physical outcome model for this motor"]),
                            prerequisites=(["Verify simulator response in Recovery Verification."] if mode == "SIMULATION" else ["Valid Hall speed feedback on GPIO 9 active."]),
                            limitations=calib["reasons"][:1] or ["Verify actual effect after settling in Recovery Verification."],
                            verification_criteria=["Shaft speed settles near target and anomaly/load drops cleanly."],
                            applicability_status=app_ctrl,
                            safety_eligibility=exec_elig_ctrl,
                            expected_benefit={"hypothetical_only": True, "calibrated": False, "delta_rpm": round(target_rpm - ref_rpm_src, 1), "units": {"rpm": "rpm"}},
                            whatif_scenario={"hypothetical_operating_change": {"scenario_type": "reduce_demand", "target_rpm": target_rpm, "horizon_s": 60}, "assumptions": {"initial_rpm": round(ref_rpm_src, 1)}},
                            simulation_action={"action": "REDUCE_SPEED", "target_rpm": target_rpm, "requires_deliberate_confirmation": True} if mode == "SIMULATION" else None,
                            proposed_condition={**curr_cond, "rpm": int(round(target_rpm)), "setpoint_rpm": int(round(target_rpm))},
                            command_preview={"action": "SET_SPEED", "params": {"rpm": target_rpm}, "label": f"SET_SPEED {int(round(target_rpm))} rpm"},
                            dims={"evidence_relevance": rel_speed, "expected_improvement": 0.62, "forecast_reliability": 0.45 if mode == "SIMULATION" else 0.35, "practical_feasibility": 0.86 if mode == "SIMULATION" else 0.72},
                            effort="Direct command",
                            reversibility="Reversible",
                            disruption="Lower speed output",
                        )

                # Situation D / F: Offer controlled target speed adjustment ONLY when supply, Hall feedback, load, and PWM ceiling permit
                if (speed_deficit_safe or healthy_now) and not missing_rpm and not pwm_saturated and not has_volt_issue and not high_curr_low_rpm and "adjust_speed_target" not in seen_cand_keys:
                    base_sp = float(sp_val) if _fin(sp_val) else (float(rpm_val) if _fin(rpm_val) else 1000.0)
                    adj_target = float(min(rpm_limit_max, round((base_sp if speed_deficit_safe else min(rpm_limit_max, max(500.0, base_sp))) / 50.0) * 50.0))
                    if healthy_now and abs(adj_target - base_sp) < 25.0:
                        adj_target = float(min(rpm_limit_max, base_sp + 100.0 if base_sp + 100.0 <= rpm_limit_max else max(400.0, base_sp - 100.0)))
                    add_candidate(
                        key="adjust_speed_target",
                        category="speed_target_adjustment",
                        title=f"Adjust target speed to {int(round(adj_target))} rpm",
                        explanation=(
                            "Supply voltage, Hall speed feedback, current draw, and PWM headroom are normal. You can set a new target speed safely."
                            if speed_deficit_safe
                            else "All monitored motor signals look healthy. Adjust the target speed only if the test run requires a different RPM."
                        ),
                        action_type="adjust_speed_target",
                        rationale="Speed adjustment is safe here because bus voltage, current, temperature, and speed feedback are all within operating limits.",
                        supporting=[f"Current speed {_r(rpm_val, 0) or '—'} rpm · bus {_r(volt_val, 1) or '—'} V · current {_r(cur_val, 2) or '—'} A"],
                        contradicting=[],
                        missing=[],
                        prerequisites=["Ensure mechanical load can safely track the requested RPM."],
                        limitations=["Avoid exceeding continuous rated speed or load limits."],
                        verification_criteria=["Motor tracks requested target speed with stable current and normal vibration."],
                        applicability_status=app_ctrl,
                        safety_eligibility=exec_elig_ctrl,
                        expected_benefit={"hypothetical_only": True, "calibrated": False, "delta_rpm": (round(adj_target - float(rpm_val), 1) if _fin(rpm_val) else None), "units": {"rpm": "rpm"}},
                        proposed_condition={**curr_cond, "rpm": int(round(adj_target)), "setpoint_rpm": int(round(adj_target))},
                        command_preview={"action": "SET_SPEED", "params": {"rpm": adj_target}, "label": f"SET_SPEED {int(round(adj_target))} rpm"},
                        dims={"evidence_relevance": 0.84 if speed_deficit_safe else 0.64, "expected_improvement": 0.48, "forecast_reliability": 0.45, "practical_feasibility": 0.88},
                        effort="Direct command",
                        reversibility="Reversible",
                        disruption="Adapts operating speed",
                    )

                if "adjust_pwm_duty" not in seen_cand_keys:
                    if _fin(duty_val) and float(duty_val) >= 22.0:
                        target_duty = round(max(15.0, min(float(duty_val) * 0.75, float(duty_val) - 10.0)), 1)
                    else:
                        target_duty = 25.0
                    if (not _fin(duty_val)) or abs(target_duty - float(duty_val)) >= 2.0:
                        add_candidate(
                            key="adjust_pwm_duty",
                            category="pwm_adjustment" if "hypothetical_adjustment" in {c.get("category") for c in candidates} else "hypothetical_adjustment",
                            title=f"Set PWM drive duty to {target_duty:.0f}%",
                            explanation="Cap motor drive voltage directly using fixed PWM duty so current draw and heat stabilize immediately.",
                            action_type="adjust_pwm",
                            rationale="Direct duty limiting stabilizes power draw when speed feedback is noisy, saturated, or thermally stressed.",
                            supporting=[f"Current PWM duty {_r(duty_val, 1) or '—'}% → proposed {target_duty:.0f}%"],
                            contradicting=[],
                            missing=([] if mode == "SIMULATION" else ["Validated physical outcome model for this motor"]),
                            prerequisites=["SET_PWM switches closed-loop control to steady fixed duty."],
                            limitations=["Speed changes smoothly according to load under fixed duty."],
                            verification_criteria=["Current and speed fluctuations steady after applying duty limit."],
                            applicability_status=app_ctrl,
                            safety_eligibility=exec_elig_ctrl,
                            expected_benefit={"hypothetical_only": True, "calibrated": False, "delta_duty_pct": (round(target_duty - float(duty_val), 1) if _fin(duty_val) else None), "units": {"duty": "%"}},
                            proposed_condition={**curr_cond, "duty_pct": target_duty, "drive_mode": "OPEN_LOOP"},
                            command_preview={"action": "SET_PWM", "params": {"duty_pct": target_duty}, "label": f"SET_PWM {target_duty:.1f}%"},
                            dims={"evidence_relevance": rel_pwm, "expected_improvement": 0.56, "forecast_reliability": 0.40, "practical_feasibility": 0.80 if mode == "SIMULATION" else 0.74},
                            effort="Direct command",
                            reversibility="Reversible",
                            disruption="Fixed duty operation",
                        )

                if "adjust_ramp_rate" not in seen_cand_keys:
                    ru_val, rd_val = (80.0, 120.0) if speed_unstable else ((100.0, 180.0) if (has_curr_high or has_vib_anom or has_any_issue) else (150.0, 220.0))
                    add_candidate(
                        key="adjust_ramp_rate",
                        category="ramp_adjustment" if "hypothetical_adjustment" in {c.get("category") for c in candidates} else "hypothetical_adjustment",
                        title=f"Soften speed transitions ({int(ru_val)} / {int(rd_val)})",
                        explanation="Slow down how fast the controller changes speed so surges, hunting, and vibration spikes settle cleanly.",
                        action_type="adjust_ramp",
                        rationale="Gentler acceleration and braking rates damp torque impulses and current peaks without stopping the motor.",
                        supporting=["Limits abrupt setpoint jumps and speed hunting" if speed_unstable else "Smooth ramp reduces current surges and mechanical shock"],
                        contradicting=[],
                        missing=[],
                        prerequisites=["Drive controller connected."],
                        limitations=["Takes effect cleanly on speed/duty changes without stopping the shaft."],
                        verification_criteria=["Speed and current transitions remain smooth with minimal overshoot."],
                        applicability_status=app_ctrl,
                        safety_eligibility=exec_elig_ctrl,
                        expected_benefit={"hypothetical_only": True, "calibrated": False},
                        proposed_condition={**curr_cond, "ramp_up": ru_val, "ramp_down": rd_val},
                        command_preview={"action": "SET_RAMP", "params": {"ramp_up": ru_val, "ramp_down": rd_val}, "label": f"SET_RAMP {int(ru_val)}/{int(rd_val)}"},
                        dims={"evidence_relevance": rel_ramp, "expected_improvement": 0.52 if speed_unstable else 0.45, "forecast_reliability": 0.44, "practical_feasibility": 0.90},
                        effort="Low (controller setting)",
                        reversibility="Fully reversible",
                        disruption="Smoother speed changes",
                    )

                if "hypothetical_stop_cool" not in seen_cand_keys:
                    add_candidate(
                        key="hypothetical_stop_cool",
                        category="safe_stop" if "hypothetical_reduce_demand" in seen_cand_keys else "hypothetical_adjustment",
                        title="Stop motor safely for inspection" if not severe_fault else "Stop motor immediately to prevent damage",
                        explanation="Remove motor drive power immediately so the shaft coasts to zero for safe cooling and inspection.",
                        action_type="stop_cool_whatif",
                        rationale="Safe shutdown halts mechanical wear, high current draw, and heat buildup.",
                        supporting=["Immediate passive-safe stop to 0 rpm" if not severe_fault else "Urgent protection priority due to critical operating warning"],
                        contradicting=[],
                        missing=[],
                        prerequisites=["Confirm halting rotation now is safe for your setup."],
                        limitations=["Stopping pauses work; verify recovery under normal load after inspection."],
                        verification_criteria=["Drive enters IDLE and current drops to idle draw."],
                        applicability_status=app_ctrl,
                        safety_eligibility=exec_elig_ctrl,
                        expected_benefit={"hypothetical_only": True, "calibrated": False, "delta_rpm": (-round(float(rpm_val), 1) if _fin(rpm_val) else None), "units": {"rpm": "rpm"}},
                        whatif_scenario={"hypothetical_operating_change": {"scenario_type": "stop_cool", "target_rpm": 0.0, "horizon_s": 60}, "assumptions": {"initial_rpm": _r(rpm_val, 1)}},
                        simulation_action={"action": "STOP", "target_rpm": 0.0, "requires_deliberate_confirmation": True} if mode == "SIMULATION" else None,
                        proposed_condition={**curr_cond, "rpm": 0, "setpoint_rpm": 0, "duty_pct": 0.0, "drive_mode": "IDLE"},
                        command_preview={"action": "STOP", "params": {}, "label": "STOP (coast to 0 rpm)"},
                        dims={"evidence_relevance": rel_stop, "expected_improvement": 0.72 if severe_fault else 0.58, "forecast_reliability": 0.50, "practical_feasibility": 0.94},
                        effort="Direct safe STOP",
                        reversibility="Requires manual restart",
                        disruption="Stops motor",
                    )
            else:
                # Motor is IDLE while connected: adapt options to supply status & safe low-duty test / ramp tuning.
                supply_present = (mode == "SIMULATION") or (not _fin(volt_val)) or float(volt_val) >= 2.0
                if (not supply_present) and "inspect_electrical_supply" not in seen_cand_keys:
                    add_candidate(
                        key="inspect_electrical_supply",
                        category="electrical_inspection",
                        title=f"Switch on motor power supply before driving ({_r(volt_val, 2)} V bus)",
                        explanation="Motor drive is currently IDLE and INA219 reports near-zero bus voltage. Switch on the 12V/20V motor supply before applying motion commands.",
                        action_type="electrical_inspection",
                        rationale="Without bus voltage present, motor commands cannot spin the rotor or generate Hall pulses.",
                        supporting=[f"Bus voltage reads {_r(volt_val, 2)} V while motor is IDLE"],
                        contradicting=[],
                        missing=["Active 12V/20V bench power rail"],
                        prerequisites=["Confirm wiring polarity and shaft clearance before energizing supply."],
                        limitations=["Manual supply verification required before running motor."],
                        verification_criteria=["INA219 bus voltage rises into normal supply range."],
                        applicability_status="SUPPORTED_INSPECTION",
                        safety_eligibility="PASSIVE_SAFE",
                        dims={"evidence_relevance": 0.86, "expected_improvement": None, "forecast_reliability": None, "practical_feasibility": 0.94},
                        effort="Low",
                        reversibility="Non-intrusive",
                        disruption="None",
                    )

                if supply_present and (not has_curr_high) and (not has_temp_anom) and "start_controlled_duty" not in seen_cand_keys:
                    start_duty = 25.0
                    add_candidate(
                        key="start_controlled_duty",
                        category="hypothetical_adjustment",
                        title=f"Start controlled low-duty test run ({start_duty:.0f}% PWM)",
                        explanation=f"Drive is currently IDLE with supply ready ({_r(volt_val, 1) or 'sim'} V). Apply a deliberate low-duty START ({start_duty:.0f}% PWM) to adapt smoothly and verify Hall pulse & load response.",
                        action_type="start_low_duty",
                        rationale="A low-duty open-loop start tests rotor spin-up, Hall pulse lock on GPIO 9, and current draw safely before full speed.",
                        supporting=[f"Drive IDLE · bus voltage {_r(volt_val, 2) or 'ready'} V"],
                        contradicting=[],
                        missing=([] if mode == "SIMULATION" else ["Live Hall & load telemetry once rotating"]),
                        prerequisites=["Ensure rotor area is clear before clicking Apply."],
                        limitations=["Deliberately starts the motor in open-loop low duty; stop anytime via STOP."],
                        verification_criteria=["Hall RPM rises cleanly above 0 and current stays within normal draw."],
                        applicability_status=app_ctrl,
                        safety_eligibility=exec_elig_ctrl,
                        expected_benefit={"hypothetical_only": True, "calibrated": False, "delta_duty_pct": start_duty, "units": {"duty": "%"}},
                        proposed_condition={**curr_cond, "duty_pct": start_duty, "drive_mode": "OPEN_LOOP"},
                        command_preview={"action": "START", "params": {"duty_pct": start_duty}, "label": f"START {start_duty:.0f}% PWM"},
                        dims={"evidence_relevance": 0.72 if has_any_issue else 0.64, "expected_improvement": 0.50, "forecast_reliability": 0.45, "practical_feasibility": 0.86},
                        effort="Direct deliberate START",
                        reversibility="Reversible via STOP",
                        disruption="Starts low-duty rotation",
                    )

                if "adjust_ramp_rate" not in seen_cand_keys:
                    ru_val, rd_val = (120.0, 200.0)
                    add_candidate(
                        key="adjust_ramp_rate",
                        category="hypothetical_adjustment",
                        title=f"Pre-configure smooth ramp rates ({int(ru_val)} / {int(rd_val)})",
                        explanation="Set smooth acceleration and deceleration ramp limits (120 / 200) via SET_RAMP while IDLE so the next drive start adapts gently.",
                        action_type="adjust_ramp",
                        rationale="Pre-tuning ramp rates bounds starting inrush current without energizing the motor immediately.",
                        supporting=["Drive is IDLE; ramp configuration applies cleanly for next motion"],
                        contradicting=[],
                        missing=[],
                        prerequisites=["Device link connected."],
                        limitations=["Does not rotate the motor on its own."],
                        verification_criteria=["Ramp values updated cleanly in controller telemetry."],
                        applicability_status=app_ctrl,
                        safety_eligibility=exec_elig_ctrl,
                        expected_benefit={"hypothetical_only": True, "calibrated": False},
                        proposed_condition={**curr_cond, "ramp_up": ru_val, "ramp_down": rd_val},
                        command_preview={"action": "SET_RAMP", "params": {"ramp_up": ru_val, "ramp_down": rd_val}, "label": f"SET_RAMP {int(ru_val)}/{int(rd_val)}"},
                        dims={"evidence_relevance": 0.66, "expected_improvement": 0.40, "forecast_reliability": 0.45, "practical_feasibility": 0.92},
                        effort="Minimal",
                        reversibility="Fully reversible",
                        disruption="None (parameter only)",
                    )

        # ---------------------------------------------------------------- Condition D: Normal Observed Behavior -> Continue Monitoring
        if not active_anoms and not warns and not open_incs and not missing_any_primary:
            mon_supp = [
                f"Active anomalies: 0; active predictive warnings: 0; open incidents: 0",
                f"Operating state: {op_ctx.get('operating_state', 'observed')} ({_r(rpm_val, 0) or '—'} rpm, {_r(cur_val, 2) or '—'} A, {_r(temp_val, 1) or '—'} °C)",
            ]
            if mode == "PHYSICAL" and not ref.get("comparable"):
                mon_supp.append("Note: physical motor reference comparison is not active yet; monitor rule checks while building healthy baseline.")
            add_candidate(
                key="continue_monitoring",
                category="diagnostic_evidence",
                title="Continue monitoring under current operating conditions",
                explanation=(
                    "All primary signals are measured cleanly with no active anomaly or threshold-crossing warning. No corrective intervention is justified; keep passive monitoring active."
                ),
                action_type="continue_monitoring",
                rationale="Avoid unnecessary disruption or fabricated maintenance when observations stay within active checks.",
                supporting=mon_supp,
                contradicting=[],
                missing=["Validated physical healthy reference (Page 7)" if mode == "PHYSICAL" and not ref.get("comparable") else ""],
                prerequisites=[],
                limitations=(["Continuous monitoring relies on device rules until physical reference is activated."] if mode == "PHYSICAL" and not ref.get("comparable") else ["Simulation data reflects synthetic runs only."]),
                verification_criteria=["Signals remain stable without incident reopening."],
                applicability_status="SUPPORTED_EVIDENCE_COLLECTION",
                safety_eligibility="PASSIVE_SAFE",
                related_anomalies=[],
                dims={
                    "evidence_relevance": 0.94,
                    "expected_improvement": None,
                    "forecast_reliability": None,
                    "practical_feasibility": 0.98,
                },
                effort="Minimal",
                reversibility="Non-intrusive",
                disruption="None",
            )

        # Strip empty string noise
        for c in candidates:
            c["supporting_evidence"] = [x for x in c["supporting_evidence"] if x]
            c["contradicting_evidence"] = [x for x in c["contradicting_evidence"] if x]
            c["missing_evidence"] = [x for x in c["missing_evidence"] if x]
            c["limitations"] = [x for x in c["limitations"] if x]

        return candidates

    # ------------------------------------------------------------------ Stage 1 & 2 Deterministic Ranking
    def _rank_candidates(
        self,
        candidates: List[Dict[str, Any]],
        calib: Dict[str, Any],
        st: _ModeStore,
        mode: str,
    ) -> List[Dict[str, Any]]:
        """Two-stage deterministic policy:
        Stage 1: Independent applicability & physical safety eligibility check.
        Stage 2: Normalized weighted scoring across valid dimensions (missing expected benefit excluded, not 0).
        """
        scored: List[Tuple[float, Dict[str, Any]]] = []
        for c in candidates:
            dims = c["_dims"]
            # Weight re-normalization over available (non-None) criteria + coverage penalty when sparse
            num_w = 0.0
            den_w = 0.0
            breakdown: Dict[str, Any] = {}
            for dk, w in RANK_WEIGHTS.items():
                v = dims.get(dk)
                if v is not None and _fin(v):
                    num_w += w * float(v)
                    den_w += w
                    breakdown[dk] = {"score": round(float(v), 3), "weight": w, "weighted_contribution": round(w * float(v), 4)}
                else:
                    breakdown[dk] = {"score": None, "weight": w, "weighted_contribution": None, "note": "unavailable (excluded rather than treated as zero)"}

            base_score = (num_w / den_w) if den_w > 0 else 0.0

            # Small applicability tier adjustment so validated inspections/evidence collection are not displaced by uncalibrated guesses
            tier_bonus = {
                "SUPPORTED_INSPECTION": 0.04,
                "SUPPORTED_EVIDENCE_COLLECTION": 0.03,
                "SUPPORTED_MAINTENANCE": 0.03,
                "SIMULATION_ONLY_ACTION": 0.01,
                "CONDITIONAL_HYPOTHETICAL": 0.04 if (c.get("key") == "hypothetical_stop_cool" and float(dims.get("evidence_relevance") or 0.0) >= 0.93) else (-0.04 if calib["calibration_insufficient"] else 0.0),
                "PHYSICAL_EXECUTION_NOT_VALIDATED": 0.04 if (c.get("key") == "hypothetical_stop_cool" and float(dims.get("evidence_relevance") or 0.0) >= 0.93) else -0.10,
                "INSUFFICIENT_SUPPORTING_EVIDENCE": -0.12,
            }.get(c["model_applicability"], 0.0)

            final_score = round(_clamp(base_score + tier_bonus, 0.0, 0.99), 4)
            c["ranking_score"] = final_score
            c["ranking_breakdown"] = breakdown
            c["ranking_weights"] = dict(RANK_WEIGHTS)
            c["tier_adjustment"] = round(tier_bonus, 3)
            scored.append((final_score, c))

        scored.sort(key=lambda item: (-item[0], item[1]["key"]))
        # Deduplicate by option key so distinct corrective commands (SET_SPEED, SET_PWM, SET_RAMP, STOP) remain available alongside inspections
        deduped_scored: List[Tuple[float, Dict[str, Any]]] = []
        seen_keys: set = set()
        for sc, c in scored:
            ck = str(c["key"])
            if ck in seen_keys:
                continue
            seen_keys.add(ck)
            deduped_scored.append((sc, c))

        ranked_out: List[Dict[str, Any]] = []
        for idx, (sc, c) in enumerate(deduped_scored):
            c["rank"] = idx + 1
            peers = [
                other["key"]
                for other_sc, other in deduped_scored
                if other["key"] != c["key"] and abs(other_sc - sc) <= TIE_EPS
            ]
            c["comparable_with"] = peers
            if idx == 0 and peers:
                c["comparative_note"] = f"Co-leading / comparable option within deterministic tie band (±{TIE_EPS:.3f}); review evidence side by side."
            elif idx == 0:
                c["comparative_note"] = "Highest deterministic priority score based on currently available evidence."
            elif peers:
                c["comparative_note"] = f"Comparable in support to {', '.join(peers)} (±{TIE_EPS:.3f})."
            else:
                c["comparative_note"] = "Ranked below higher-priority evidence/inspection options."

            c["ranking_rationale"] = self._build_ranking_rationale(c, calib)
            c.pop("_dims", None)
            ranked_out.append(c)

        return ranked_out

    @staticmethod
    def _build_ranking_rationale(c: Dict[str, Any], calib: Dict[str, Any]) -> str:
        parts = []
        if c.get("rank") == 1:
            parts.append("Top choice based on current motor readings and safety checks.")
        else:
            parts.append(f"Alternative option (#{c['rank']}) for current motor conditions.")
        eb = c.get("expected_benefit")
        if eb and _fin(eb.get("delta_housing_c")):
            parts.append(f"Estimated temperature change: {eb['delta_housing_c']:+.1f} °C.")
        elif eb and _fin(eb.get("delta_rpm")):
            parts.append(f"Proposed speed change: {eb['delta_rpm']:+.0f} rpm.")
        if c.get("missing_evidence"):
            parts.append(f"Still needed: {c['missing_evidence'][0]}")
        return " ".join(parts)

    # ------------------------------------------------------------------ Versioning & Deduplication
    def _sync_active_versions(
        self,
        st: _ModeStore,
        mode: str,
        ranked: List[Dict[str, Any]],
        digest: str,
        meas: Dict[str, Any],
    ) -> List[Dict[str, Any]]:
        now = self.wall()
        prev_by_key = {r["key"]: r for r in st.active_recs}
        preserved_status = ("accepted", "rejected", "deferred", "intervention_planned", "intervention_recorded", "awaiting_recovery_verification", "verified_outcome_referenced")

        # Mark obsolete active recommendations if their key disappeared on a material digest change
        if st.last_digest and st.last_digest != digest:
            new_keys = {r["key"] for r in ranked}
            for old in st.active_recs:
                if old["key"] not in new_keys:
                    if old.get("status") in preserved_status:
                        # Immutable historical accepted decision receipt preserved; flag note only in history
                        old["evidence_note"] = "Operating condition or telemetry changed since operator decision; decision preserved immutably."
                    else:
                        old["status"] = "no_longer_applicable" if not (meas.get("handshake") if mode == "PHYSICAL" else meas.get("running")) else "superseded"
                        old["status_reason"] = "Upstream telemetry, anomaly, or warning evidence changed."
                        old["updated_at"] = now
                    self._upsert_history(st, old)

        new_active: List[Dict[str, Any]] = []
        material_change = (st.last_digest != digest)
        for cand in ranked:
            old = prev_by_key.get(cand["key"])
            if old and not material_change:
                # In-place refresh without regenerating duplicate IDs
                updated = copy.deepcopy(old)
                updated.update({
                    "rank": cand["rank"],
                    "ranking_score": cand["ranking_score"],
                    "ranking_breakdown": cand["ranking_breakdown"],
                    "ranking_rationale": cand["ranking_rationale"],
                    "comparable_with": cand["comparable_with"],
                    "comparative_note": cand["comparative_note"],
                    "expected_benefit": cand["expected_benefit"],
                    "whatif_ref": cand["whatif_ref"],
                    "forecast_uncertainty": cand["forecast_uncertainty"],
                    "signal_provenance": cand["signal_provenance"],
                    "updated_at": now,
                })
                new_active.append(updated)
                continue

            if old and old.get("status") in preserved_status and material_change:
                # Preserve the accepted/decided version immutably in history; issue version + 1 if materially changed
                old_copy = copy.deepcopy(old)
                old_copy["evidence_note"] = "Original decided version preserved while new evidence produced an updated revision."
                self._upsert_history(st, old_copy)
                ver = int(old.get("version") or 1) + 1
                supersedes = old["recommendation_id"]
                status = "available_for_review"
            elif old:
                # Material update to unaccepted item -> supersede old in history cleanly
                old_copy = copy.deepcopy(old)
                old_copy["status"] = "evidence_changed"
                old_copy["status_reason"] = f"Superseded by v{int(old.get('version') or 1) + 1} due to updated telemetry/anomaly evidence."
                old_copy["updated_at"] = now
                self._upsert_history(st, old_copy)
                ver = int(old.get("version") or 1) + 1
                supersedes = old["recommendation_id"]
                status = "selected" if st.selected_id == old["recommendation_id"] else "available_for_review"
            else:
                ver = 1
                supersedes = None
                status = "available_for_review"

            st.rec_seq += 1
            rec_id = f"REC-{mode[:3]}-{st.rec_seq:04d}"
            rec = {
                **cand,
                "recommendation_id": rec_id,
                "version": ver,
                "supersedes": supersedes,
                "status": status,
                "status_reason": None,
                "operator_decision": None,
                "created_at": now,
                "updated_at": now,
            }
            new_active.append(rec)
            self._upsert_history(st, rec)
            if old is None:
                self._add_event(st, mode, "recommendation_generated", f"Generated {rec_id}: {rec['title']}", rec_id=rec_id, incident_id=rec.get("incident_id"))
            elif supersedes:
                self._add_event(st, mode, "recommendation_updated", f"Updated {rec['key']} → {rec_id} (v{ver}) after evidence change", rec_id=rec_id, incident_id=rec.get("incident_id"))

        # Maintain selected ID safely
        active_ids = {r["recommendation_id"] for r in new_active}
        if st.selected_id not in active_ids:
            st.selected_id = new_active[0]["recommendation_id"] if new_active else None
        st.active_recs = new_active
        st.last_digest = digest
        return new_active

    @staticmethod
    def _upsert_history(st: _ModeStore, rec: Dict[str, Any]) -> None:
        rid = rec["recommendation_id"]
        for idx, item in enumerate(st.history_recs):
            if item.get("recommendation_id") == rid:
                st.history_recs[idx] = copy.deepcopy(rec)
                return
        st.history_recs.append(copy.deepcopy(rec))
        del st.history_recs[:-MAX_RECS_PER_MODE]

    # ------------------------------------------------------------------ Comparison Matrix & Summary
    @staticmethod
    def _comparison_matrix(recs: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Normalized [0..1] criteria matrix using separate documented definitions & neutral None for missing values."""
        columns = [
            "Relev.",
            "Temp Δ",
            "Calib.",
            "Qual.",
            "Feas.",
            "Verify",
        ]
        col_keys = [
            "evidence_relevance",
            "expected_improvement",
            "forecast_reliability",
            "data_quality",
            "practical_feasibility",
            "historical_support",
        ]
        rows = [r["title"][:24] for r in recs]
        row_ids = [r["recommendation_id"] for r in recs]
        values: List[List[Optional[float]]] = []
        raw_notes: List[List[str]] = []
        for r in recs:
            bd = r.get("ranking_breakdown") or {}
            row_v = []
            row_n = []
            for ck in col_keys:
                cell = bd.get(ck) or {}
                sv = cell.get("score")
                row_v.append(round(float(sv), 2) if _fin(sv) else None)
                if ck == "expected_improvement" and r.get("expected_benefit"):
                    eb = r["expected_benefit"]
                    dt = eb.get("delta_housing_c")
                    row_n.append(
                        f"Exploratory thermal delta {dt:+.2f} °C ({'calibrated' if eb.get('calibrated') else 'uncalibrated/attenuated'})"
                        if _fin(dt)
                        else "No numeric benefit modeled"
                    )
                elif sv is None:
                    row_n.append(cell.get("note") or "Unavailable (neutral — never treated as zero or guaranteed gain)")
                else:
                    row_n.append(f"Normalized criterion {float(sv):.2f} (weight {cell.get('weight', 0):.2f})")
            values.append(row_v)
            raw_notes.append(row_n)
        return {
            "rows": rows,
            "row_ids": row_ids,
            "columns": columns,
            "values": values,
            "cell_notes": raw_notes,
            "unit": "score",
            "scale_note": "Normalized decision criteria [0.00–1.00]; '—' means unavailable (excluded, never zero benefit or fault probability).",
        }

    @staticmethod
    def _evidence_support_heatmap(meas: Dict[str, Any], anom: Dict[str, Any], pred: Dict[str, Any]) -> Dict[str, Any]:
        """Multi-signal support & provenance matrix (Measurement, Deviation, Forecast Coverage, Data Availability)."""
        vals_m = meas.get("values") or {}
        mot_k = M.motion_key(meas.get("mode", "PHYSICAL"), vals_m)
        signals: List[str] = ["rpm", "current", "voltage", "housing", mot_k]
        if (vals_m.get("sound_dbfs") or {}).get("source") in (M.MEASURED, M.DERIVED):
            signals.append("sound_dbfs")
        cols = ["Data", "Anomaly z", "Horizon", "Warning"]
        anom_s = operational_signals(anom)
        fcs = (pred or {}).get("forecasts") or {}
        warns_by_sig = {w.get("signal"): w for w in ((pred or {}).get("warnings") or []) if w.get("signal")}

        rows = []
        values: List[List[Optional[float]]] = []
        for sk in signals:
            m = vals_m.get(sk) or {}
            rows.append(m.get("label") or sk.title())
            src = m.get("source", M.UNAVAILABLE)
            dq = 1.0 if src in (M.MEASURED, M.SIMULATED) else (0.7 if src == M.DERIVED else (0.3 if src == M.STALE else None))
            z_raw = (anom_s.get(sk) or {}).get("robust_z")
            z_norm = round(_clamp(abs(float(z_raw)) / 4.0, 0.0, 1.5), 2) if _fin(z_raw) else None
            fc = fcs.get(sk) or {}
            fh = round(_clamp(float(fc.get("effective_horizon_s") or 0) / 120.0, 0.0, 1.0), 2) if fc.get("available") else None
            wn = warns_by_sig.get(sk)
            wr = 1.0 if (wn and wn.get("state") in ("active", "newly_generated", "increasing_concern")) else (0.15 if fc.get("available") else None)
            values.append([dq, z_norm, fh, wr])

        return {
            "rows": rows,
            "columns": cols,
            "values": values,
            "unit": "ratio",
            "scale_note": "Normalized support index (0–1+); '—' indicates unavailable telemetry/forecast channel.",
        }

    @staticmethod
    def _slim_history_rec(r: Dict[str, Any]) -> Dict[str, Any]:
        """Compact historical recommendation summary for state() without repeating heavy nested breakdowns."""
        return {
            "recommendation_id": r.get("recommendation_id"),
            "version": r.get("version"),
            "supersedes": r.get("supersedes"),
            "key": r.get("key"),
            "mode": r.get("mode"),
            "incident_id": r.get("incident_id"),
            "device_id": r.get("device_id"),
            "session_id": r.get("session_id"),
            "category": r.get("category"),
            "title": r.get("title"),
            "proposed_action_type": r.get("proposed_action_type"),
            "status": r.get("status"),
            "status_reason": r.get("status_reason"),
            "rank": r.get("rank"),
            "ranking_score": r.get("ranking_score"),
            "ranking_rationale": r.get("ranking_rationale"),
            "model_applicability": r.get("model_applicability"),
            "execution_eligibility": r.get("execution_eligibility"),
            "evidence_quality": r.get("evidence_quality"),
            "effort": r.get("effort"),
            "reversibility": r.get("reversibility"),
            "disruption": r.get("disruption"),
            "operator_decision": r.get("operator_decision"),
            "created_at": r.get("created_at"),
            "updated_at": r.get("updated_at"),
        }

    # ------------------------------------------------------------------ Public Evaluation & State
    def state(self, mode: str, incident_id: Optional[str] = None) -> Dict[str, Any]:
        return self.evaluate(mode, incident_id=incident_id, force=False)

    def refresh(self, mode: str, incident_id: Optional[str] = None) -> Dict[str, Any]:
        return self.evaluate(mode, incident_id=incident_id, force=True)

    def evaluate(
        self,
        mode: str,
        *,
        incident_id: Optional[str] = None,
        force: bool = False,
    ) -> Dict[str, Any]:
        mode = self._mode(mode)
        # Upstream reads happen BEFORE the engine lock (each upstream caches per analysis stamp) so concurrent requests do not serialise on them.
        meas = self.diag.measurements(mode)
        anom = self.diag.anomaly.state(mode) if hasattr(self.diag, "anomaly") else {}
        pred = self.diag.prediction.state(mode, horizon_s=60) if hasattr(self.diag, "prediction") else {}
        dev_op_class = None
        if mode == "PHYSICAL":
            try:
                oc = (self.diag.snapshot() or {}).get("operating_classification")
                dev_op_class = dict(oc) if isinstance(oc, dict) and oc.get("tier") else None
            except Exception:
                dev_op_class = None
        with self._mu:
            st = self._modes[mode]
            now = self.wall()
            online = bool(meas.get("handshake") and meas.get("telemetry_fresh") and meas.get("values")) if mode == "PHYSICAL" else bool(meas.get("running") and meas.get("sim_t") is not None)
            stamp = meas.get("analysis_stamp", meas.get("last_rx_unix")) if mode == "PHYSICAL" else meas.get("sim_t")
            sess_now = self._session_id(mode)

            # Isolate simulation session switches cleanly
            if mode == "SIMULATION" and sess_now and st.last_session_id and sess_now != st.last_session_id:
                st.active_recs.clear()
                st.last_digest = None
                st.last_whatif = None
                st.last_whatif_key = None
                st.selected_id = None
                st.cache_key = None
            st.last_session_id = sess_now

            if self._sync_device_commands(st, mode):
                st.cache_key = None
            # The open incidents are part of the cache key: the registry opens a new incident lazily, and a state computed before it opened (on a run that is
            # paused, so the telemetry stamp does not move) would otherwise keep every option attached to the previous run's incident.
            open_incs = self.diag.registry.list(mode, open_only=True) if hasattr(self.diag, "registry") else []
            if incident_id:
                open_incs = [i for i in open_incs if i["id"] == incident_id] or open_incs
            cache_key = (mode, online, stamp, sess_now, incident_id, len(st.interventions), len(st.decisions), st.selected_id, tuple(i["id"] for i in open_incs[:3]))
            if not force and st.cache_key == cache_key and st.cache_value is not None:
                return st.cache_value.thaw()

            # Throttle passive background ticks unless forced or offline transition / zero recs yet
            sim_wb = self._sim_workbench_context() if mode == "SIMULATION" else {"active": False}
            calib = self._calibration_assessment(mode, pred)
            calib_readiness = self._calibration_readiness(mode, calib)
            whatif = self._get_whatif(st, mode, meas, horizon_s=60)

            sq_now = (anom.get("sensor_quality") or {})
            miss_norm = [x["signal"] if isinstance(x, dict) else str(x) for x in (sq_now.get("unavailable") or sq_now.get("missing_signals") or [])]
            stale_norm = [x["signal"] if isinstance(x, dict) else str(x) for x in (sq_now.get("stale") or sq_now.get("stale_signals") or [])]
            comp_pct = sq_now.get("coverage_pct", sq_now.get("completeness_pct", 100.0 if online else 0.0))

            vals_digest = meas.get("values") or {}
            rpm_dig = (vals_digest.get("rpm") or {}).get("value")
            duty_dig = (vals_digest.get("duty") or {}).get("value")
            volt_dig = (vals_digest.get("voltage") or {}).get("value")
            digest_obj = {
                "online": online,
                "sess": sess_now,
                "inc": [(i["id"], i["state"], i["severity"], i.get("condition_active")) for i in open_incs[:3]],
                "anom": [(a.get("signature"), a.get("severity"), a.get("lifecycle")) for a in (anom.get("anomalies") or [])[:6]],
                "warn": [(w.get("signature"), w.get("state")) for w in (pred.get("warnings") or [])[:4]],
                "miss": miss_norm,
                "stale": stale_norm,
                "gate": (sim_wb.get("gate") or {}).get("verdict") if mode == "SIMULATION" else None,
                "calib": calib["level"],
                "pwm_sat": bool((vals_digest.get("duty") or {}).get("pwm_saturated") or (meas.get("command_status") or {}).get("pwm_saturated")),
                "vprof": (vals_digest.get("voltage") or {}).get("supply_profile"),
                "drive": (meas.get("command_status") or {}).get("control_mode"),
                "rpm_band": round(float(rpm_dig) / 150.0) if _fin(rpm_dig) else None,
                "duty_band": round(float(duty_dig) / 10.0) if _fin(duty_dig) else None,
                "volt_on": bool(_fin(volt_dig) and float(volt_dig) >= 2.0),
            }
            digest = _sig_digest(digest_obj)

            need_recompute = (
                force
                or not st.active_recs
                or st.last_digest != digest
                or (now - st.last_eval_wall) >= MIN_REFRESH_GAP_S
            )
            if need_recompute:
                prev_digest = st.last_digest
                cands = self._build_candidates(mode, st, meas, anom, pred, calib, open_incs, sim_wb, whatif, calib_readiness=calib_readiness)
                ranked = self._rank_candidates(cands, calib, st, mode)
                recs = self._sync_active_versions(st, mode, ranked, digest, meas)
                st.last_eval_wall = now
                if force or prev_digest != digest:
                    self._flush()
            else:
                recs = st.active_recs

            # Link recovery status cleanly without computing recovery verdict itself
            recs_out = self._attach_latest_recovery_state(st, mode, recs)
            selected = next((r for r in recs_out if r["recommendation_id"] == st.selected_id), recs_out[0] if recs_out else None)
            if selected and st.selected_id != selected["recommendation_id"]:
                st.selected_id = selected["recommendation_id"]

            latest_int = st.interventions[-1] if st.interventions else None
            pending_verify_count = sum(
                1 for iv in st.interventions
                if iv.get("verification_status") in ("pending_recovery_verification", "recovery_monitoring")
            )
            top = recs_out[0] if recs_out else None

            # Concise summary for Page 1 & overview
            vals_now = meas.get("values") or {}
            op_class = dev_op_class or (anom or {}).get("operating_classification") or classify_operating_severity(
                rpm=(vals_now.get("rpm") or {}).get("value"),
                requested_rpm=(meas.get("command_status") or {}).get("requested_rpm"),
                pwm_saturated=bool((meas.get("command_status") or {}).get("pwm_saturated")),
                online=online,
            )
            situation = self._situation_summary(mode, online, meas, open_incs, top, calib, recs_out, latest_int)
            overall = self._overall_status(mode, online, open_incs, recs_out, latest_int, calib, op_class)

            # What-if outcome comparison summary for expected outcomes chart
            whatif_summary = self._whatif_comparison_view(whatif, calib)

            payload = {
                "mode": mode,
                "generated_at": now,
                "online": online,
                "device_id": meas.get("device_id") if mode == "PHYSICAL" else "SIMULATOR",
                "session_id": sess_now,
                "operating_envelope": operating_envelope_dict(),
                "control_limits": {
                    "rpm_min": 300,
                    "rpm_max": int(round(self._limit_val(self._limits(), "rpm", 3000.0, "max_rpm"))),
                    "duty_min": 5,
                    "duty_max": int(round(duty_cap_val)) if (duty_cap_val := (meas.get("command_status") or {}).get("max_duty_pct")) else 95,
                    "ramp_min": 20,
                    "ramp_max": 500,
                },
                "operating_classification": op_class,
                "overall": overall,
                "situation": situation,
                "calibration": calib,
                "calibration_readiness": calib_readiness,
                "recommendations": recs_out,
                "selected_recommendation_id": selected["recommendation_id"] if selected else None,
                "selected_recommendation": selected,
                "comparison_matrix": self._comparison_matrix(recs_out),
                "evidence_heatmap": self._evidence_support_heatmap(meas, anom, pred),
                "whatif_comparison": whatif_summary,
                "sensor_quality": {
                    **sq_now,
                    "completeness_pct": round(float(comp_pct), 1),
                    "missing_signals": miss_norm,
                    "stale_signals": stale_norm,
                },
                "reference_status": (anom or {}).get("reference") or {},
                "active_incident_id": open_incs[0]["id"] if open_incs else None,
                "decision_summary": {
                    "available_options": len(recs_out),
                    "highest_priority_title": top["title"] if top else None,
                    "highest_priority_category": top["category"] if top else None,
                    "selected_status": selected.get("status") if selected else None,
                    "latest_intervention": latest_int,
                    "pending_verification_count": pending_verify_count,
                },
                "interventions": list(reversed(st.interventions[-20:])),
                "decision_history": list(reversed(st.decisions[-30:])),
                "recommendation_history": [self._slim_history_rec(r) for r in reversed(st.history_recs[-20:])],
                "timeline": st.events[-30:],
                "physical_commands": self._phys_commands_readonly() if mode == "PHYSICAL" else [],
                "simulation_workbench": sim_wb if mode == "SIMULATION" else None,
                "investigation_context": {
                    "contract": "page5-investigation-evidence-v1",
                    "suspected_only": True,
                    "incident_id": open_incs[0]["id"] if open_incs else None,
                    "related_anomaly_ids": [a.get("id") for a in (anom.get("anomalies") or []) if a.get("id")],
                    "related_warning_ids": [w.get("id") for w in (pred.get("warnings") or []) if w.get("id")],
                    "selected_recommendation_id": selected["recommendation_id"] if selected else None,
                    "supporting_observations": list(selected.get("supporting_evidence") or []) if selected else [],
                    "contradicting_observations": list(selected.get("contradicting_evidence") or []) if selected else [],
                    "missing_evidence": list(selected.get("missing_evidence") or []) if selected else [],
                    "previous_intervention_ids": [iv["intervention_id"] for iv in st.interventions[-5:]],
                    "page5_leading_hypothesis": (
                        lambda inv_store: {
                            "investigation_id": (inv_store.active_inv or {}).get("investigation_id"),
                            "hypothesis_id": inv_store.active_hyps[0].get("hypothesis_id"),
                            "category": inv_store.active_hyps[0].get("category"),
                            "title": inv_store.active_hyps[0].get("title"),
                            "status": inv_store.active_hyps[0].get("status"),
                            "qualitative_support": inv_store.active_hyps[0].get("qualitative_support"),
                        } if (inv_store and inv_store.active_hyps) else None
                    )(getattr(getattr(self.diag, "investigation", None), "_modes", {}).get(mode)),
                },
                "engine_meta": {
                    "version": ENGINE_VERSION,
                    "whatif_contract": CONTRACT_WHATIF,
                    "recovery_contract": CONTRACT_PAGE6,
                    "ranking_weights": dict(RANK_WEIGHTS),
                    "tie_band": TIE_EPS,
                    "score_meaning": "Deterministic decision priority index [0-1] (not a probability of recovery)",
                    "physical_autonomy_enabled": False,
                    "calibration_readiness": calib_readiness,
                },
            }
            st.cache_key = cache_key
            st.cache_value = Frozen(payload)
            return payload

    def _attach_latest_recovery_state(self, st: _ModeStore, mode: str, recs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Read authoritative recovery verdicts from Page 6 / IncidentRegistry (never computed by Page 4)."""
        out = clone(recs)
        inc_map = {i["id"]: i for i in (self.diag.registry.list(mode, limit=50) if hasattr(self.diag, "registry") else [])}
        rec6_by_iv: Dict[str, Dict[str, Any]] = {}
        try:
            rec_store = getattr(getattr(self.diag, "recovery", None), "_modes", {}).get(mode)
            for rr in (rec_store.records if rec_store else []):
                if rr.get("intervention_id"):
                    rec6_by_iv[rr["intervention_id"]] = rr
        except Exception:  # noqa: BLE001
            rec6_by_iv = {}
        for iv in st.interventions:
            r6 = rec6_by_iv.get(iv.get("intervention_id"))
            inc = inc_map.get(iv.get("incident_id"))
            if r6 and r6.get("verdict") not in (None, "WAITING_FOR_INTERVENTION"):
                iv["referenced_recovery_verdict"] = r6["verdict"]
                iv["verification_status"] = "verified_outcome_referenced" if r6["verdict"] in ("RECOVERED", "PARTIAL_RECOVERY", "NOT_RECOVERED", "DETERIORATED", "RECURRING") else "recovery_monitoring"
                if isinstance(iv.get("handover_contract"), dict):
                    iv["handover_contract"]["verification_status"] = r6["verdict"]
            elif inc and inc.get("state") in ("RECOVERED", "UNRESOLVED", "INCONCLUSIVE"):
                iv["referenced_recovery_verdict"] = inc["state"]
                iv["verification_status"] = "verified_outcome_referenced"
                if isinstance(iv.get("handover_contract"), dict):
                    iv["handover_contract"]["verification_status"] = inc["state"]
            elif inc and inc.get("state") == "RECOVERY_MONITORING":
                iv["verification_status"] = "recovery_monitoring"
        rec_iv = {iv.get("recommendation_id"): iv for iv in st.interventions if iv.get("recommendation_id")}
        for r in out:
            iv = rec_iv.get(r["recommendation_id"])
            if iv:
                r["linked_intervention_id"] = iv["intervention_id"]
                if iv.get("referenced_recovery_verdict") in ("RECOVERED", "UNRESOLVED", "INCONCLUSIVE", "PARTIAL_RECOVERY", "NOT_RECOVERED", "DETERIORATED", "RECURRING"):
                    r["status"] = "verified_outcome_referenced"
                    r["referenced_recovery_verdict"] = iv["referenced_recovery_verdict"]
                elif r.get("status") not in ("verified_outcome_referenced",):
                    r["status"] = "awaiting_recovery_verification"
        return out

    @staticmethod
    def _overall_status(
        mode: str,
        online: bool,
        open_incs: List[Dict[str, Any]],
        recs: List[Dict[str, Any]],
        latest_int: Optional[Dict[str, Any]],
        calib: Dict[str, Any],
        op_class: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        tier = (op_class or {}).get("tier")
        if not online:
            return {"state": "WAITING_FOR_TELEMETRY", "label": "Waiting for telemetry — communication check available", "tone": "off", "severity_tier": "UNAVAILABLE"}
        if tier == "CRITICAL":
            return {"state": "RECOMMENDATIONS_AVAILABLE", "label": "Critical protection condition — corrective options ranked", "tone": "crit", "severity_tier": "CRITICAL"}
        if latest_int and latest_int.get("verification_status") in ("pending_recovery_verification", "recovery_monitoring"):
            return {"state": "RECOVERY_VERIFICATION_PENDING", "label": "Intervention recorded — awaiting recovery verification", "tone": "info", "severity_tier": tier or "WARNING"}
        if any(r.get("status") == "accepted" for r in recs):
            return {"state": "OPERATOR_DECISION_RECORDED", "label": "Recommendation accepted — ready to record intervention", "tone": "ok", "severity_tier": tier or "NORMAL"}
        if open_incs or any(r["category"] != "diagnostic_evidence" and r["key"] != "continue_monitoring" for r in recs):
            tone = "warn" if (open_incs or calib["calibration_insufficient"] or tier == "WARNING") else "info"
            return {"state": "RECOMMENDATIONS_AVAILABLE", "label": f"{len(recs)} corrective / investigative option(s) ranked", "tone": tone, "severity_tier": tier or "WARNING"}
        return {
            "state": "MONITORING_RECOMMENDED",
            "label": "Continue passive monitoring",
            "tone": "warn" if tier == "WARNING" else "ok",
            "severity_tier": tier or "NORMAL",
        }

    @staticmethod
    def _situation_summary(mode: str, online: bool, meas: Dict[str, Any], open_incs: List[Dict[str, Any]], top: Optional[Dict[str, Any]], calib: Dict[str, Any], recs: List[Dict[str, Any]], latest_int: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        if not online:
            return {
                "what": "Live telemetry unavailable",
                "why": meas.get("reason") or "Device disconnected or simulation not running.",
                "next": top["title"] if top else "Restore device communication before evaluating live actions.",
                "uncertain": "Live motor state cannot be verified while telemetry is absent or stale.",
            }
        inc_txt = f"{open_incs[0]['id']} ({open_incs[0]['title']})" if open_incs else "Current multi-sensor observations"
        unc_txt = calib["summary_note"]
        return {
            "what": top["title"] if top else "No corrective action identified",
            "why": f"For {inc_txt}: {top['explanation']}" if top else "No anomaly or threshold crossing observed.",
            "next": (top.get("verification_criteria") or ["Review options or record operator inspection"])[0] if top else "Continue passive monitoring.",
            "uncertain": unc_txt,
        }

    @staticmethod
    def _whatif_comparison_view(whatif: Dict[str, Any], calib: Dict[str, Any]) -> Dict[str, Any]:
        if not whatif.get("available"):
            return {"available": False, "contract": CONTRACT_WHATIF, "reason": whatif.get("reason") or "Unavailable", "scenarios": []}
        out_scs = []
        for sc in whatif.get("scenarios") or []:
            diffs = sc.get("predicted_differences") or {}
            out_scs.append({
                "scenario_id": sc.get("scenario_id"),
                "forecast_id": sc.get("forecast_id"),
                "scenario_type": sc.get("scenario_type"),
                "label": sc.get("label"),
                "provenance": sc.get("provenance"),
                "comparison_eligible": bool(sc.get("comparison_eligible")),
                "model_version": sc.get("model_version"),
                "predicted_differences": diffs,
                "end_values": (sc.get("predicted_outcomes") or {}).get("end_values") or {},
                "uncertainty": sc.get("uncertainty") or {},
                "limitations": sc.get("limitations") or [],
            })
        return {
            "available": True,
            "contract": CONTRACT_WHATIF,
            "horizon_s": whatif.get("horizon_s", 60),
            "calibration_insufficient": calib["calibration_insufficient"],
            "calibration_note": calib["summary_note"],
            "scenarios": out_scs,
        }

    # ------------------------------------------------------------------ Operator Decisions & Versioning
    def get_recommendation(self, mode: str, rec_id: str) -> Dict[str, Any]:
        mode = self._mode(mode)
        with self._mu:
            st = self._modes[mode]
            for r in st.active_recs + st.history_recs:
                if r.get("recommendation_id") == rec_id:
                    return copy.deepcopy(r)
            raise RecommendationError(404, "NOT_FOUND", f"No recommendation {rec_id} in {mode} mode")

    def decide_recommendation(
        self,
        mode: str,
        rec_id: str,
        action: str,
        user: str,
        *,
        reason: str = "",
        observations: str = "",
        idempotency_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Record an operator decision (select / accept / reject / defer).
        Never modifies motor state or sends hardware commands."""
        mode = self._mode(mode)
        act = (action or "").strip().lower()
        if act not in DECISION_ACTIONS:
            raise RecommendationError(400, "BAD_DECISION", f"action must be one of {', '.join(DECISION_ACTIONS)}")

        with self._mu:
            if idempotency_key and idempotency_key in self._idempotency:
                return copy.deepcopy(self._idempotency[idempotency_key])

            st = self._modes[mode]
            target = next((r for r in st.active_recs if r.get("recommendation_id") == rec_id), None)
            if target is None:
                hist_hit = next((r for r in st.history_recs if r.get("recommendation_id") == rec_id), None)
                if hist_hit is not None:
                    raise RecommendationError(409, "STALE_RECOMMENDATION", f"Recommendation {rec_id} has been superseded or is no longer active.")
                raise RecommendationError(404, "NOT_FOUND", f"No recommendation {rec_id} in {mode} mode")

            now = self.wall()
            clean_reason = (reason or "").strip()[:500]
            clean_obs = (observations or "").strip()[:1000]

            if act == "select":
                st.selected_id = rec_id
                if target["status"] == "available_for_review":
                    target["status"] = "selected"
                target["updated_at"] = now
                self._upsert_history(st, target)
                self._flush()
                res = {"recommendation": copy.deepcopy(target), "receipt": None}
                return res

            # Immutable accepted/rejected/deferred receipt referencing snapshot evidence
            st.dec_seq += 1
            receipt_id = f"DEC-{mode[:3]}-{st.dec_seq:04d}"
            state_map = {"accept": "accepted", "reject": "rejected", "defer": "deferred"}
            new_status = state_map[act]
            target["status"] = new_status
            target["status_reason"] = clean_reason or f"{new_status} by {user}"
            target["updated_at"] = now

            receipt = {
                "decision_id": receipt_id,
                "recommendation_id": rec_id,
                "recommendation_version": target.get("version", 1),
                "mode": mode,
                "incident_id": target.get("incident_id"),
                "device_id": target.get("device_id"),
                "session_id": target.get("session_id"),
                "action": act,
                "new_status": new_status,
                "actor": user,
                "decided_at": now,
                "reason": clean_reason,
                "observations": clean_obs,
                "evidence_snapshot": {
                    "title": target["title"],
                    "category": target["category"],
                    "rank": target["rank"],
                    "ranking_score": target["ranking_score"],
                    "supporting_evidence": list(target["supporting_evidence"]),
                    "missing_evidence": list(target["missing_evidence"]),
                    "forecast_uncertainty": dict(target["forecast_uncertainty"]),
                    "expected_benefit": copy.deepcopy(target.get("expected_benefit")),
                    "model_applicability": target.get("model_applicability"),
                    "execution_eligibility": target.get("execution_eligibility"),
                },
            }
            target["operator_decision"] = {
                "decision_id": receipt_id,
                "action": act,
                "actor": user,
                "at": now,
                "reason": clean_reason,
            }
            if act == "accept":
                st.selected_id = rec_id

            st.decisions.append(receipt)
            del st.decisions[:-MAX_DECISIONS_PER_MODE]
            self._upsert_history(st, target)
            self._add_event(
                st,
                mode,
                f"decision_{new_status}",
                f"Operator {user} {new_status} {rec_id} ({target['title']})" + (f" — {clean_reason}" if clean_reason else ""),
                rec_id=rec_id,
                incident_id=target.get("incident_id"),
                actor=user,
            )

            if act == "accept" and target.get("incident_id") and hasattr(self.diag, "registry"):
                try:
                    self.diag.registry.add_note(mode, target["incident_id"], "decision", f"Accepted {rec_id}: {target['title']}" + (f" ({clean_reason})" if clean_reason else ""), user)
                except Exception:  # noqa: BLE001
                    pass

            st.cache_key = None
            self._flush()
            res = {"recommendation": copy.deepcopy(target), "receipt": copy.deepcopy(receipt)}
            if idempotency_key:
                self._idempotency[idempotency_key] = copy.deepcopy(res)
            return res

    # ------------------------------------------------------------------ Pre-intervention window & Interventions (Page 6 Handover)
    def _pre_intervention_window(self, mode: str, at_ts: float, meas: Dict[str, Any], window_s: float = 30.0) -> Dict[str, Any]:
        """Capture valid pre-intervention observation window before the intervention occurred (never chosen post-hoc)."""
        rows: List[Dict[str, Any]] = []
        if mode == "PHYSICAL":
            raw_hist, _ = self.diag._history() if hasattr(self.diag, "_history") else ([], [])
            rows = [r for r in raw_hist if _fin(r.get("t")) and (at_ts - window_s) <= float(r["t"]) <= at_ts]
            ts_base = at_ts
        else:
            o = getattr(getattr(self.diag, "service", None), "orch", None)
            sim_t = meas.get("sim_t")
            ts_base = float(sim_t) if _fin(sim_t) else at_ts
            if o is not None:
                for w in getattr(o, "buf", []):
                    if _fin(getattr(w, "t", None)) and (ts_base - window_s) <= float(w.t) <= ts_base:
                        rows.append({
                            "t": float(w.t),
                            "rpm": w.rpm if getattr(w, "valid", True) else None,
                            "current": w.current if getattr(w, "valid", True) else None,
                            "voltage": w.voltage if getattr(w, "valid", True) else None,
                            "housing": w.housing if getattr(w, "valid", True) else None,
                            "power": (w.voltage * w.current) if getattr(w, "valid", True) else None,
                        })

        if not rows:
            vals = meas.get("values") or {}
            snapshot_vals = {
                k: _r((vals.get(k) or {}).get("value"), 4 if k in ("vib_rms", "accel_variability", "vib_o1") else 3)
                for k in ("rpm", "current", "voltage", "housing", "power", "vib_rms", "accel_variability", "vib_o1", "sound_dbfs")
                if (vals.get(k) or {}).get("source") in (M.MEASURED, M.DERIVED, M.SIMULATED)
            }
            return {
                "available": bool(snapshot_vals),
                "sample_count": 1 if snapshot_vals else 0,
                "window_start_t": ts_base,
                "window_end_t": ts_base,
                "window_span_s": 0.0,
                "signal_means": snapshot_vals,
                "limitation": "In-memory sliding window did not retain a full pre-action history span; latest pre-action reading captured." if snapshot_vals else "Pre-intervention telemetry window unavailable (device offline or no history).",
            }

        means: Dict[str, Optional[float]] = {}
        for k in ("rpm", "current", "voltage", "housing", "power", "vib_rms", "accel_variability", "vib_o1", "sound_dbfs"):
            xs = [float(r[k]) for r in rows if _fin(r.get(k))]
            if xs or k in ("rpm", "current", "voltage", "housing", "power"):
                means[k] = round(sum(xs) / len(xs), 4 if k in ("vib_rms", "accel_variability", "vib_o1") else 3) if xs else None
        span = float(rows[-1]["t"]) - float(rows[0]["t"])
        return {
            "available": True,
            "sample_count": len(rows),
            "window_start_t": round(float(rows[0]["t"]), 3),
            "window_end_t": round(float(rows[-1]["t"]), 3),
            "window_span_s": round(span, 2),
            "signal_means": means,
            "limitation": None if len(rows) >= 5 else "Short pre-intervention sample window (< 5 frames).",
        }

    def record_intervention(
        self,
        mode: str,
        user: str,
        *,
        category: str,
        action_description: str,
        intended_result: str = "",
        recommendation_id: Optional[str] = None,
        incident_id: Optional[str] = None,
        observations: str = "",
        planned_only: bool = False,
        actual_intervention_at: Optional[float] = None,
        execution_state: Optional[str] = None,
        execution_provenance: Optional[str] = None,
        idempotency_key: Optional[str] = None,
        command_id: Any = None,
        command_action: Optional[str] = None,
        command_params: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Record an actual or planned operator intervention and build ``page6-intervention-contract-v1``.

        Physical automatic execution is not authorized: manual / maintenance inputs are always
        tagged ``OPERATOR_REPORTED`` (or ``PLANNED``) — never falsely promoted to ``EXECUTED``.
        """
        mode = self._mode(mode)
        cat = (category or "").strip().lower()
        if cat not in INTERVENTION_CATEGORIES:
            raise RecommendationError(400, "BAD_CATEGORY", f"category must be one of {', '.join(INTERVENTION_CATEGORIES)}")
        desc = (action_description or "").strip()[:600]
        if len(desc) < 3:
            raise RecommendationError(400, "BAD_DESCRIPTION", "action_description must have at least 3 characters")

        with self._mu:
            if idempotency_key and idempotency_key in self._idempotency:
                return copy.deepcopy(self._idempotency[idempotency_key])

            st = self._modes[mode]
            now = self.wall()
            meas = self.diag.measurements(mode)
            anom = self.diag.anomaly.state(mode) if hasattr(self.diag, "anomaly") else {}
            pred = self.diag.prediction.state(mode, horizon_s=60) if hasattr(self.diag, "prediction") else {}
            calib = self._calibration_assessment(mode, pred)
            vals = meas.get("values") or {}

            rec = None
            if recommendation_id:
                rec = next((r for r in st.active_recs + st.history_recs if r.get("recommendation_id") == recommendation_id), None)
                if rec is None:
                    raise RecommendationError(404, "BAD_RECOMMENDATION", f"Recommendation {recommendation_id} does not belong to {mode} mode")
                if rec.get("mode") != mode:
                    raise RecommendationError(404, "WRONG_MODE", "Recommendation mode mismatch")

            resolved_inc_id = incident_id or (rec.get("incident_id") if rec else None)
            if resolved_inc_id and hasattr(self.diag, "registry"):
                try:
                    self.diag.registry.get(mode, resolved_inc_id)
                except Exception as e:
                    raise RecommendationError(404, "BAD_INCIDENT", f"Incident {resolved_inc_id} invalid for {mode}: {e}")

            # A device command is linked by id and its state is read from the bridge's own record, never taken from the caller. This is the "device
            # transport confirmation" that the guard below asks for; an unknown id, another mode, or a non-motion command is refused.
            cmd_rec = None
            if command_id is not None:
                if mode != "PHYSICAL":
                    raise RecommendationError(400, "COMMAND_MODE_MISMATCH", "A device command can be linked to a Physical-mode record only; a simulation action is recorded by the simulation pipeline.")
                cmd_rec = self._device_command(command_id)
                if cmd_rec is None:
                    raise RecommendationError(404, "BAD_COMMAND", f"No device command {command_id} is known to the device bridge")
                if str(cmd_rec.get("action")) not in DEVICE_COMMAND_ACTIONS:
                    raise RecommendationError(400, "BAD_COMMAND_ACTION", f"Command {command_id} ({cmd_rec.get('action')}) is not a motion command")

            # Integrity on execution states: operator forms NEVER fabricate COMMAND_SENT / EXECUTED
            if cmd_rec is not None:
                exec_st = DEVICE_COMMAND_STATE.get(str(cmd_rec.get("state")), "EXECUTION_UNCONFIRMED")
            elif execution_state and execution_state in EXECUTION_STATES:
                if mode == "PHYSICAL" and execution_state in ("COMMAND_SENT", "ACKNOWLEDGED", "EXECUTED"):
                    raise RecommendationError(403, "PHYSICAL_EXECUTION_FORBIDDEN", "Physical intervention records cannot claim device command execution without device transport confirmation.")
                exec_st = execution_state
            else:
                exec_st = "PLANNED" if planned_only else "OPERATOR_REPORTED"

            prov = DEVICE_COMMAND_PROVENANCE if cmd_rec is not None else execution_provenance or ("OPERATOR_REPORTED" if exec_st == "OPERATOR_REPORTED" else ("SIMULATED_EXECUTION" if mode == "SIMULATION" and exec_st in ("COMMAND_SENT", "ACKNOWLEDGED", "EXECUTED") else "PLANNED"))

            act_ts = float(actual_intervention_at) if (not planned_only and _fin(actual_intervention_at)) else (None if planned_only else now)
            pre_win = self._pre_intervention_window(mode, act_ts or now, meas)

            st.int_seq += 1
            int_id = f"INT-{mode[:3]}-{st.int_seq:04d}"
            dev_id = meas.get("device_id") if mode == "PHYSICAL" else "SIMULATOR"
            sess_id = self._session_id(mode)

            op_conditions = {
                "rpm": _r((vals.get("rpm") or {}).get("value"), 1),
                "current": _r((vals.get("current") or {}).get("value"), 3),
                "voltage": _r((vals.get("voltage") or {}).get("value"), 2),
                "housing": _r((vals.get("housing") or {}).get("value"), 2),
                "duty_pct": _r((vals.get("duty") or {}).get("value"), 1),
                "operating_state": (anom.get("operating_context") or {}).get("operating_state"),
                "online": bool(meas.get("handshake") and meas.get("telemetry_fresh")) if mode == "PHYSICAL" else bool(meas.get("running")),
            }
            ref_ver = ((anom.get("reference") or {}).get("active_version")) or ("sim-c1" if mode == "SIMULATION" else None)

            if mode != "SIMULATION" or planned_only:
                sim_t_val = None
            elif _fin(actual_intervention_at) and float(actual_intervention_at) < 1e7:
                sim_t_val = float(actual_intervention_at)
            else:
                sim_t_val = float(meas["sim_t"]) if meas.get("sim_t") is not None else None

            handover = {
                "contract_version": CONTRACT_PAGE6,
                "intervention_id": int_id,
                "recommendation_id": recommendation_id,
                "incident_id": resolved_inc_id,
                "device_id": dev_id,
                "session_id": sess_id,
                "mode": mode,
                "actual_intervention_at": act_ts,
                "actual_intervention_sim_t": sim_t_val,
                "original_recommendation_evidence": {
                    "title": rec.get("title") if rec else desc,
                    "category": rec.get("category") if rec else cat,
                    "supporting_evidence": list(rec.get("supporting_evidence") or []) if rec else [],
                    "anomaly_ids": list(rec.get("related_anomaly_ids") or []) if rec else [a["id"] for a in (anom.get("anomalies") or [])[:4] if a.get("id")],
                },
                "pre_intervention_window": pre_win,
                "pre_intervention_telemetry_refs": {
                    "session_id": sess_id,
                    "window_start_t": pre_win.get("window_start_t"),
                    "window_end_t": pre_win.get("window_end_t"),
                    "sample_count": pre_win.get("sample_count"),
                },
                "healthy_reference_version": ref_ver,
                "expected_improvement": copy.deepcopy(rec.get("expected_benefit")) if rec else None,
                "prediction_refs": {
                    "forecast_ids": list(rec.get("related_forecast_ids") or []) if rec else [],
                    "warning_ids": list(rec.get("related_warning_ids") or []) if rec else [],
                },
                "whatif_refs": [rec["whatif_ref"]["scenario_id"]] if (rec and isinstance(rec.get("whatif_ref"), dict) and rec["whatif_ref"].get("scenario_id")) else [],
                "execution_provenance": prov,
                "execution_state": exec_st,
                "command_id": cmd_rec.get("id") if cmd_rec else None,
                "operating_conditions": op_conditions,
                "suggested_recovery_criteria": list(rec.get("verification_criteria") or []) if rec else [
                    "Compare sustained valid telemetry after intervention against pre-intervention window and active reference."
                ],
                "data_quality_limitations": [
                    *([] if pre_win.get("limitation") is None else [pre_win["limitation"]]),
                    *calib["reasons"][:2],
                ],
                "verification_status": "planned" if planned_only else "pending_recovery_verification",
                "learning_eligible": False,  # Unverified interventions never enter Page 7 model training
            }

            record = {
                "intervention_id": int_id,
                "recommendation_id": recommendation_id,
                "incident_id": resolved_inc_id,
                "device_id": dev_id,
                "session_id": sess_id,
                "mode": mode,
                "category": cat,
                "action_description": desc,
                "intended_result": (intended_result or "").strip()[:300] or "Reduce observed fault/thermal stress or restore telemetry",
                "operator": user,
                "planned_at": now,
                "actual_intervention_at": act_ts,
                "actual_intervention_sim_t": sim_t_val,
                "pre_intervention_evidence_refs": handover["pre_intervention_telemetry_refs"],
                "recorded_operating_conditions": op_conditions,
                "operator_observations": (observations or "").strip()[:1000],
                "execution_state": exec_st,
                "execution_provenance": prov,
                "command_id": cmd_rec.get("id") if cmd_rec else None,
                "command_action": cmd_rec.get("action") if cmd_rec else (command_action if mode == "SIMULATION" else None),
                "command_params": dict(cmd_rec.get("params") or {}) if cmd_rec else (copy.deepcopy(command_params) if (mode == "SIMULATION" and command_params) else None),
                "command_state": str(cmd_rec.get("state")) if cmd_rec else None,
                "expected_recovery_criteria": handover["suggested_recovery_criteria"],
                "verification_status": handover["verification_status"],
                "referenced_recovery_verdict": None,
                "learning_eligible": False,
                "handover_contract": handover,
            }

            st.interventions.append(record)
            del st.interventions[:-MAX_INTERVENTIONS_PER_MODE]

            if rec is not None:
                rec["status"] = "intervention_planned" if planned_only else "awaiting_recovery_verification"
                rec["linked_intervention_id"] = int_id
                rec["updated_at"] = now
                self._upsert_history(st, rec)

            self._add_event(
                st,
                mode,
                "intervention_planned" if planned_only else "intervention_recorded",
                f"{user} recorded {exec_st.lower()} {cat.replace('_', ' ')}: {desc[:120]}",
                rec_id=recommendation_id,
                int_id=int_id,
                incident_id=resolved_inc_id,
                actor=user,
            )

            if not planned_only and resolved_inc_id and hasattr(self.diag, "registry"):
                try:
                    self.diag.registry.add_note(mode, resolved_inc_id, "intervention", f"{int_id} ({exec_st}): {desc}", user)
                except Exception:  # noqa: BLE001
                    pass

            st.cache_key = None
            self._flush()
            res = {"intervention": copy.deepcopy(record), "handover_contract": copy.deepcopy(handover)}
            if idempotency_key:
                self._idempotency[idempotency_key] = copy.deepcopy(res)
            return res

    def apply_simulation_action(
        self,
        mode: str,
        user: str,
        *,
        action: str,
        params: Optional[Dict[str, Any]] = None,
        recommendation_id: Optional[str] = None,
        incident_id: Optional[str] = None,
        observations: str = "",
    ) -> Dict[str, Any]:
        """Execute a supported corrective command inside the isolated simulator ONLY (never touches physical DeviceBridge)."""
        mode = self._mode(mode)
        if mode != "SIMULATION":
            raise RecommendationError(403, "PHYSICAL_SIM_EXEC_FORBIDDEN", "apply_simulation_action is restricted to SIMULATION mode; physical commands must go through POST /api/torqva/device/commands.")
        act_up = str(action or "").strip().upper()
        if act_up in ("REDUCE_SPEED", "MAINTAIN_SPEED"):
            act_up = "SET_SPEED"
        if act_up not in DEVICE_COMMAND_ACTIONS and act_up != "SET_RAMP":
            raise RecommendationError(400, "UNSUPPORTED_SIM_ACTION", f"unsupported action '{action}'")
        p_in = dict(params or {})
        svc = getattr(self.diag, "service", None)
        if svc is None or getattr(svc, "orch", None) is None:
            raise RecommendationError(409, "NO_SIMULATION", "no simulation is currently running")

        meas_before = self.diag.measurements("SIMULATION")
        vals_b = meas_before.get("values") or {}
        pre_cond = {
            "rpm": _r((vals_b.get("rpm") or {}).get("value"), 1),
            "duty_pct": _r((vals_b.get("duty") or {}).get("value"), 1),
            "current_a": _r((vals_b.get("current") or {}).get("value"), 3),
            "voltage_v": _r((vals_b.get("voltage") or {}).get("value"), 2),
            "housing_c": _r((vals_b.get("housing") or {}).get("value"), 2),
            "sim_t": meas_before.get("sim_t"),
        }
        sim_t_before = float(meas_before.get("sim_t")) if _fin(meas_before.get("sim_t")) else None

        requested_cond: Dict[str, Any] = {"action": act_up, **p_in}
        cat = "simulation_corrective_action"
        if act_up == "STOP":
            svc.apply_controls(setpoint_rpm=0.0)
            desc = "Stopped simulated drive (STOP command; coast to 0 rpm)"
            intended = "Remove simulated drive torque to halt abnormal operation cleanly"
            requested_cond["rpm"] = 0.0
        elif act_up == "SET_SPEED":
            rpm_val = p_in.get("rpm", p_in.get("target_rpm"))
            if not _fin(rpm_val) or float(rpm_val) < 0.0 or float(rpm_val) > 3000.0:
                raise RecommendationError(422, "BAD_RPM", "SET_SPEED requires rpm in [0, 3000]")
            rpm_f = float(rpm_val)
            svc.apply_controls(setpoint_rpm=rpm_f)
            desc = f"Adjusted simulated speed target to {int(round(rpm_f))} rpm (SET_SPEED)"
            intended = f"Settle simulated motor speed at {int(round(rpm_f))} rpm and check anomaly/load response"
            requested_cond["rpm"] = round(rpm_f, 1)
        elif act_up in ("SET_PWM", "START"):
            duty_val = p_in.get("duty_pct", 25.0 if act_up == "START" else None)
            if not _fin(duty_val) or float(duty_val) < 0.0 or float(duty_val) > 100.0:
                raise RecommendationError(422, "BAD_DUTY", f"{act_up} requires duty_pct in [0, 100]")
            duty_f = float(duty_val)
            with svc.lock:
                if svc.orch is None:
                    raise RecommendationError(409, "NO_SIMULATION", "simulation stopped")
                dev = svc.orch.dev
                sim = dev.sim
                if duty_f <= 0.0:
                    sim.stop()
                    dev._mode = "IDLE"
                    svc.scenario["setpoint_rpm"] = 0.0
                else:
                    eq_rpm = round(min(3000.0, duty_f * sim.p.rpm_per_pct), 1)
                    sim.set_setpoint(eq_rpm)
                    dev._mode = "OPEN"
                    svc.scenario["setpoint_rpm"] = eq_rpm
            desc = f"{'Started' if act_up == 'START' else 'Adjusted'} simulated PWM duty at {duty_f:.1f}% ({act_up})"
            intended = f"{'Start low-duty test' if act_up == 'START' else 'Lower simulated PWM drive duty'} to {duty_f:.1f}% and observe electrical/thermal response"
            requested_cond["duty_pct"] = round(duty_f, 1)
        else:  # SET_RAMP
            ru = p_in.get("ramp_up")
            rd = p_in.get("ramp_down")
            if not _fin(ru) or float(ru) <= 0 or not _fin(rd) or float(rd) <= 0:
                raise RecommendationError(422, "BAD_RAMP", "SET_RAMP requires positive ramp_up and ramp_down")
            with svc.lock:
                if svc.orch is not None:
                    svc.scenario["ramp"] = {"ramp_up": float(ru), "ramp_down": float(rd)}
            # the value is only recorded on the scenario: nothing on this path hands it to the simulator, so the text must not claim an effect
            desc = f"Ramp rates recorded with this action: up {float(ru):.0f} %/s, down {float(rd):.0f} %/s (SET_RAMP). Not sent to the simulator, so the simulated motor keeps its current ramp"
            intended = "Record the requested ramp rates; no change in the simulated response is expected"
            requested_cond.update({"ramp_up": float(ru), "ramp_down": float(rd)})

        # Advance simulator briefly so post-command response is actually observed
        try:
            svc.step(4)
        except Exception:  # noqa: BLE001
            pass

        meas_after = self.diag.measurements("SIMULATION")
        vals_a = meas_after.get("values") or {}
        obs_cond = {
            "rpm": _r((vals_a.get("rpm") or {}).get("value"), 1),
            "duty_pct": _r((vals_a.get("duty") or {}).get("value"), 1),
            "current_a": _r((vals_a.get("current") or {}).get("value"), 3),
            "voltage_v": _r((vals_a.get("voltage") or {}).get("value"), 2),
            "housing_c": _r((vals_a.get("housing") or {}).get("value"), 2),
            "sim_t": meas_after.get("sim_t"),
        }

        rec_out = self.record_intervention(
            "SIMULATION",
            user,
            category=cat,
            action_description=desc,
            intended_result=intended,
            recommendation_id=recommendation_id,
            incident_id=incident_id,
            observations=observations or f"Simulated execution: {pre_cond.get('rpm')} rpm -> {obs_cond.get('rpm')} rpm",
            planned_only=False,
            actual_intervention_at=sim_t_before,
            execution_state="EXECUTED",
            execution_provenance="SIMULATED_EXECUTION",
            command_action=act_up,
            command_params=requested_cond,
        )
        rec_out["receipt"] = {
            "command_action": act_up,
            "params": p_in,
            "submission_status": "SUBMITTED",
            "ack_status": "ACKNOWLEDGED",
            "execution_status": "EXECUTED",
            "previous_condition": pre_cond,
            "requested_condition": requested_cond,
            "observed_condition": obs_cond,
            "provenance": "SIMULATED_EXECUTION",
        }
        rec_out["state"] = self.state("SIMULATION", incident_id=incident_id)
        return rec_out

    def get_handover_contract(self, mode: str, int_id: str) -> Dict[str, Any]:
        mode = self._mode(mode)
        with self._mu:
            st = self._modes[mode]
            iv = next((x for x in st.interventions if x.get("intervention_id") == int_id), None)
            if iv is None:
                raise RecommendationError(404, "NOT_FOUND", f"No intervention {int_id} in {mode} mode")
            # Refresh authoritative outcome if Page 6 / IncidentRegistry recorded one
            self._attach_latest_recovery_state(st, mode, [])
            return copy.deepcopy(iv["handover_contract"])

    def history(
        self,
        mode: str,
        *,
        category: str = "",
        status: str = "",
        q: str = "",
        limit: int = 80,
    ) -> Dict[str, Any]:
        mode = self._mode(mode)
        with self._mu:
            st = self._modes[mode]
            self._attach_latest_recovery_state(st, mode, [])
            cat_l = (category or "").strip().lower()
            st_l = (status or "").strip().lower()
            q_l = (q or "").strip().lower()

            ivs = list(reversed(st.interventions))
            if cat_l:
                ivs = [x for x in ivs if str(x.get("category", "")).lower() == cat_l]
            if st_l:
                ivs = [x for x in ivs if str(x.get("execution_state", "")).lower() == st_l or str(x.get("verification_status", "")).lower() == st_l]
            if q_l:
                ivs = [x for x in ivs if q_l in json.dumps(x, default=str).lower()]

            recs = list(reversed(st.history_recs))
            if cat_l:
                recs = [x for x in recs if str(x.get("category", "")).lower() == cat_l]
            if st_l:
                recs = [x for x in recs if str(x.get("status", "")).lower() == st_l]
            if q_l:
                recs = [x for x in recs if q_l in json.dumps(x, default=str).lower()]

            return {
                "mode": mode,
                "interventions": ivs[:limit],
                "decisions": list(reversed(st.decisions))[:limit],
                "recommendations": recs[:limit],
            }

    def evaluate_what_if(
        self,
        mode: str,
        *,
        target_rpm: Optional[float] = None,
        duty_delta_pct: Optional[float] = None,
        load_delta_a: float = 0.0,
        horizon_s: int = 60,
        scenario_type: str = "reduce_demand",
    ) -> Dict[str, Any]:
        """Directly expose Page 3's ``page4-whatif-contract-v1`` alongside uncertainty calibration."""
        mode = self._mode(mode)
        pred = self.diag.prediction.state(mode, horizon_s=horizon_s) if hasattr(self.diag, "prediction") else {}
        calib = self._calibration_assessment(mode, pred)
        wf = self.diag.prediction.run_what_if(
            mode,
            scenario_type=scenario_type,
            target_rpm=target_rpm,
            duty_delta_pct=duty_delta_pct,
            load_delta_a=load_delta_a,
            horizon_s=horizon_s,
        )
        wf.setdefault("contract", CONTRACT_WHATIF)
        return {**self._whatif_comparison_view(wf, calib), "raw_scenarios": wf.get("scenarios") or []}
