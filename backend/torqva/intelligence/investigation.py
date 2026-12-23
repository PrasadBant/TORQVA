"""Diagnostic Investigation engine (Page 5 — Root-Cause & Competing Hypothesis Reasoning).

Authoritative owner for Page 5 (`#/tests`) in both PHYSICAL and SIMULATION modes:
- Consumes Page 1 measurements/registry/sessions, Page 2 anomaly & correlation results, Page 3 forecast
  applicability & calibration limits, and Page 4 `page5-investigation-evidence-v1` handovers without
  re-implementing detectors, forecasters, recommendation rankers, or recovery verifiers.
- Layer A: Dynamic engineering rule synthesis across 16 fault/unknown categories (never static templates).
- Layer B: Multisensor evidence dependency grouping (`voltage` + `current` + derived `power` never triple-counted).
- Layer C: Validated Bayesian reasoning (SIMULATION ONLY, clearly labeled with OOD/conflict/entropy) vs
  qualitative evidence support in PHYSICAL mode (`probability_calibrated: False`, zero fabricated priors).
- Layer D: Temporal precedence cues from shared history windows (precedence != causal proof).
- Layer E: Historical incident & recorded session similarity strictly respecting mode, provenance,
  minimum feature overlap (>= 3), regime compatibility, and temporal ordering.
- Layer F: Consistent hypothesis status (`SUSPECTED` .. `CONFIRMED` requiring documented independent
  verification), missing-vs-contradicting separation, revision history, deterministic fault knowledge graph,
  interactive evidence support matrix, and supported simulation diagnostic experiment execution.
- Passive-by-construction in PHYSICAL mode: zero hardware writes or active physical test triggers.
"""
from __future__ import annotations

import collections
import copy
import hashlib
import json
import math
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import torqva.safety.operating_policy as _operating_policy
from torqva.analysis.diagnostics import DiagnosticsModel
from torqva.analysis.hypotheses import HYPS
from torqva.intelligence.anomaly import operational_signals
from torqva.intelligence.snapshots import Frozen, clone, load_json_store, write_json_atomic
from torqva.intelligence import measurements as M
from torqva.telemetry.device_state import classify_operating_severity, operating_envelope_dict

REGULAR_RPM_MAX = float(getattr(_operating_policy, "REGULAR_RPM_MAX", 2400.0))
NOMINAL_RPM_MAX = float(getattr(_operating_policy, "NOMINAL_RPM_MAX", 3000.0))
OVERSPEED_WARN_RPM = float(getattr(_operating_policy, "OVERSPEED_WARN_RPM", 3150.0))
OVERSPEED_PROTECT_RPM = float(getattr(_operating_policy, "OVERSPEED_PROTECT_RPM", 3600.0))

ENGINE_VERSION = "page5-inv-v2"
CONTRACT_PAGE4_IN = "page5-investigation-evidence-v1"
CONTRACT_PAGE6_OUT = "page6-investigation-outcome-v1"

MIN_REFRESH_GAP_S = 2.0
MAX_ACTIVE_HYPS = 12
MAX_HISTORY_INVS = 80
MAX_REVISIONS = 120
MAX_OBSERVATIONS = 100
MAX_EXPERIMENTS = 40
MAX_EVENTS = 120
MAX_HANDOVER_SNAPSHOTS = 60

OBSERVATION_CATEGORIES = (
    "visual_inspection",
    "mechanical_check",
    "sound_reported",
    "sensor_mounting",
    "electrical_connection",
    "cooling_check",
    "maintenance_note",
    "custom_note",
)

HYPOTHESIS_STATUSES = (
    "SUSPECTED",
    "SUPPORTED",
    "STRONGLY_SUPPORTED",
    "CONTRADICTED",
    "CONFIRMED",
    "UNRESOLVED",
    "INSUFFICIENT_EVIDENCE",
    "SUPERSEDED",
)

SUPPORT_GROUP_WEIGHTS: Dict[str, float] = {
    "electrical_bus": 0.22,
    "electrical_demand": 0.22,
    "mechanical_speed": 0.24,
    "thermal_state": 0.22,
    "vibration_motion": 0.16,
    "sensor_health": 0.24,
    "temporal_sequence": 0.10,
    "operator_observation": 0.18,
    "historical_precedent": 0.08,
    "simulation_bayes": 0.20,
}

EVIDENCE_COLUMNS = (
    "Current",
    "RPM",
    "Voltage",
    "Temp",
    "Motion",
    "Temporal",
    "Quality",
    "History",
    "Operator",
)

SIM_TO_CATEGORY = {
    "overload": "mechanical_resistance_demand",
    "imbalance": "mechanical_imbalance",
    "looseness": "mechanical_mounting_looseness",
    "cooling_failure": "insufficient_cooling_thermal",
    "supply_voltage": "power_supply_instability",
    "sensor_fault": "rpm_sensor_issue",
}


class InvestigationError(Exception):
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


def _qualitative_band(score: float, has_contra: bool, has_missing: bool, low_data: bool) -> str:
    if has_contra and score < 0.45:
        return "Contradicted"
    if low_data and score < 0.55:
        return "Inconclusive"
    if score >= 0.72 and not has_contra:
        return "Strong support"
    if score >= 0.50:
        return "Moderate support"
    if score >= 0.28:
        return "Limited support"
    return "Inconclusive"


_GAIN_MEMO_SIZE = 32
_gain_memo: "collections.OrderedDict[Tuple[Any, ...], Tuple[Any, float]]" = collections.OrderedDict()
_gain_memo_mu = threading.Lock()


class _MemoInfoGain:
    """A DiagnosticsModel as the discrimination plan sees it, with expected_info_gain remembered.

    The gain is a seeded Monte Carlo estimate (tens of milliseconds of interpreter time) that depends only on the learned signatures of one test and on the
    posterior's probabilities and OOD flag, and one plan asks for the same value up to three times. The key holds exactly those inputs, so a new posterior,
    a refitted model or another model is computed afresh. At most _GAIN_MEMO_SIZE values are kept."""

    def __init__(self, dm: DiagnosticsModel) -> None:
        self._dm = dm

    def __getattr__(self, name: str) -> Any:
        return getattr(self._dm, name)

    def expected_info_gain(self, post: Any, test: str, n_mc: int = 200, seed: int = 0) -> float:
        dm = self._dm
        om = dm.models[test]
        key = (id(om), dm.version, test, tuple(float(post.probs[h]) for h in HYPS), bool(post.ood), bool(getattr(dm, "ood_sticky", False)), n_mc, seed)
        with _gain_memo_mu:                                  # held while computing: concurrent callers wait for one result instead of each computing it
            hit = _gain_memo.get(key)
            if hit is None or hit[0] is not om:
                hit = _gain_memo[key] = (om, dm.expected_info_gain(post, test, n_mc=n_mc, seed=seed))
                while len(_gain_memo) > _GAIN_MEMO_SIZE:
                    _gain_memo.popitem(last=False)
            _gain_memo.move_to_end(key)
            return hit[1]

    def best_test(self, post: Any, allowed: Any, cost: Any = None) -> Any:
        return DiagnosticsModel.best_test(self, post, allowed, cost)


def info_gain_memo(dm: Any) -> Any:
    """Only the plain DiagnosticsModel is wrapped: a variant with its own behaviour is used as it is."""
    return _MemoInfoGain(dm) if type(dm) is DiagnosticsModel else dm


class _ModeInvStore:
    def __init__(self) -> None:
        self.active_inv: Optional[Dict[str, Any]] = None
        self.active_hyps: List[Dict[str, Any]] = []
        self.history_invs: List[Dict[str, Any]] = []
        self.revisions: List[Dict[str, Any]] = []
        self.observations: List[Dict[str, Any]] = []
        self.experiments: List[Dict[str, Any]] = []
        self.events: List[Dict[str, Any]] = []
        self.selected_hypothesis_id: Optional[str] = None
        self.last_digest: Optional[str] = None
        self.last_session_id: Optional[str] = None
        self.last_eval_wall: float = 0.0
        self.inv_seq: int = 0
        self.hyp_seq: int = 0
        self.obs_seq: int = 0
        self.exp_seq: int = 0
        self.rev_seq: int = 0
        self.handover_seq: int = 0
        self.handover_snapshots: Dict[str, Dict[str, Any]] = {}      # oldest first
        self.cache_key: Optional[Any] = None
        self.cache_value: Optional[Frozen] = None
        self._last_similar_cache: Optional[Tuple[Any, Dict[str, Any]]] = None

    def trim_handover_snapshots(self) -> None:
        """Keep the newest snapshots and, for every intervention, the latest one that covers it: that one is its frozen evidence and is looked up by intervention."""
        snaps = self.handover_snapshots
        if len(snaps) <= MAX_HANDOVER_SNAPSHOTS:
            return
        keep = set(list(snaps)[-MAX_HANDOVER_SNAPSHOTS:])
        latest = {iv: sid for sid, s in snaps.items() for iv in (s.get("related_intervention_ids") or [])}
        keep.update(latest.values())
        for sid in [k for k in snaps if k not in keep]:
            del snaps[sid]

    def to_dict(self) -> Dict[str, Any]:
        # Keep most recent handover snapshots bounded cleanly
        snaps = self.handover_snapshots
        if len(snaps) > MAX_HANDOVER_SNAPSHOTS:
            keys = sorted(snaps.keys(), key=lambda k: snaps[k].get("frozen_at") or 0.0)[-MAX_HANDOVER_SNAPSHOTS:]
            snaps = {k: snaps[k] for k in keys}
        return {
            "active_inv": self.active_inv,
            "active_hyps": self.active_hyps,
            "history_invs": self.history_invs[-MAX_HISTORY_INVS:],
            "revisions": self.revisions[-MAX_REVISIONS:],
            "observations": self.observations[-MAX_OBSERVATIONS:],
            "experiments": self.experiments[-MAX_EXPERIMENTS:],
            "events": self.events[-MAX_EVENTS:],
            "selected_hypothesis_id": self.selected_hypothesis_id,
            "last_digest": self.last_digest,
            "last_session_id": self.last_session_id,
            "inv_seq": self.inv_seq,
            "hyp_seq": self.hyp_seq,
            "obs_seq": self.obs_seq,
            "exp_seq": self.exp_seq,
            "rev_seq": self.rev_seq,
            "handover_seq": self.handover_seq,
            "handover_snapshots": snaps,
        }


class InvestigationEngine:
    """Authoritative Page 5 — Diagnostic Investigation Engine."""

    def __init__(self, diag: Any, wall=_now, store_path: Optional[Path] = None):
        self.diag = diag
        self.wall = wall
        self._mu = threading.RLock()
        self._modes: Dict[str, _ModeInvStore] = {"PHYSICAL": _ModeInvStore(), "SIMULATION": _ModeInvStore()}
        self._idempotency: Dict[str, Dict[str, Any]] = {}
        self._session_feat_cache: Dict[str, Dict[str, Any]] = {}

        env_p = os.environ.get("TORQVA_INVESTIGATIONS_FILE")
        if store_path is not None:
            self.store_path: Optional[Path] = Path(store_path)
        elif env_p:
            self.store_path = Path(env_p)
        else:
            from torqva.storage_paths import default_store      # no persistence unless the composition root registered a data directory
            self.store_path = default_store("diagnostic_investigations.json")
        self._load()

    # ------------------------------------------------------------------ Persistence
    def _load(self) -> None:
        if self.store_path is None:
            return
        load_json_store(self.store_path, self._apply_stored, reset=lambda: self._modes.update({m: _ModeInvStore() for m in self._modes}),
                        lists=('active_hyps', 'history_invs', 'revisions', 'observations', 'experiments', 'events'), maps=('active_inv', 'handover_snapshots'))

    def _apply_stored(self, raw: Dict[str, Any]) -> None:
        for m in ("PHYSICAL", "SIMULATION"):
            md = (raw.get("modes") or {}).get(m) or {}
            st = self._modes[m]
            st.active_inv = md.get("active_inv")
            st.active_hyps = list(md.get("active_hyps") or [])[:MAX_ACTIVE_HYPS]
            st.history_invs = list(md.get("history_invs") or [])[-MAX_HISTORY_INVS:]
            st.revisions = list(md.get("revisions") or [])[-MAX_REVISIONS:]
            st.observations = list(md.get("observations") or [])[-MAX_OBSERVATIONS:]
            st.experiments = list(md.get("experiments") or [])[-MAX_EXPERIMENTS:]
            st.events = list(md.get("events") or [])[-MAX_EVENTS:]
            st.selected_hypothesis_id = md.get("selected_hypothesis_id")
            st.last_digest = md.get("last_digest")
            st.last_session_id = md.get("last_session_id")
            st.inv_seq = int(md.get("inv_seq") or len(st.history_invs))
            st.hyp_seq = int(md.get("hyp_seq") or len(st.active_hyps))
            st.obs_seq = int(md.get("obs_seq") or len(st.observations))
            st.exp_seq = int(md.get("exp_seq") or len(st.experiments))
            st.rev_seq = int(md.get("rev_seq") or len(st.revisions))
            st.handover_seq = int(md.get("handover_seq") or len(md.get("handover_snapshots") or {}))
            if isinstance(md.get("handover_snapshots"), dict):
                st.handover_snapshots = dict(md["handover_snapshots"])

    def _flush(self) -> None:
        if self.store_path is None:
            return
        try:
            self.store_path.parent.mkdir(parents=True, exist_ok=True)
            data = {"schema_version": ENGINE_VERSION, "saved_at": self.wall(), "modes": {m: s.to_dict() for m, s in self._modes.items()}}
            write_json_atomic(self.store_path, data, prefix="torqva_inv_")
        except OSError:
            pass

    @staticmethod
    def _mode(mode: str) -> str:
        m = str(mode or "PHYSICAL").strip().upper()
        if m not in ("PHYSICAL", "SIMULATION"):
            raise InvestigationError(400, "BAD_MODE", f"Unsupported mode '{mode}'")
        return m

    def _session_id(self, mode: str) -> Optional[str]:
        if mode == "SIMULATION":
            o = getattr(getattr(self.diag, "service", None), "orch", None)
            return getattr(o, "session", None) if o is not None else None
        try:
            svc = getattr(self.diag, "service", None)
            rec = getattr(svc, "recorder", None) if svc is not None else None
            if rec is not None and hasattr(rec, "get_status"):
                st_rec = rec.get_status() or {}
                if st_rec.get("active") and str(st_rec.get("mode") or "").upper() == "PHYSICAL" and st_rec.get("session_id"):
                    return str(st_rec["session_id"])
            return "physical-live"
        except Exception:  # noqa: BLE001
            return "physical-live"

    def _add_event(
        self,
        st: _ModeInvStore,
        mode: str,
        kind: str,
        summary: str,
        *,
        inv_id: Optional[str] = None,
        hyp_id: Optional[str] = None,
        incident_id: Optional[str] = None,
        actor: str = "system",
    ) -> None:
        ev = {
            "id": f"IEV-{mode[:3]}-{len(st.events) + 1:04d}",
            "t": round(self.wall(), 3),
            "lane": 0 if kind.startswith("investigation") else (1 if kind.startswith("hypothesis") else 2),
            "kind": kind,
            "summary": summary,
            "label": summary[:90],
            "investigation_id": inv_id,
            "hypothesis_id": hyp_id,
            "incident_id": incident_id,
            "actor": actor,
        }
        st.events.append(ev)
        del st.events[:-MAX_EVENTS]

    # ------------------------------------------------------------------ Upstream State & Mode Helpers
    def _read_upstream(self, mode: str) -> Dict[str, Any]:
        meas = self.diag.measurements(mode)
        anom = self.diag.anomaly.state(mode) if hasattr(self.diag, "anomaly") else {}
        pred = self.diag.prediction.state(mode, horizon_s=60) if hasattr(self.diag, "prediction") else {}
        rec = {}
        if hasattr(self.diag, "recommendation"):
            try:
                # Read recommendation state safely (recommendation calls anomaly/prediction, NOT investigation)
                rec = self.diag.recommendation.state(mode)
            except Exception:  # noqa: BLE001
                rec = {}
        open_incs = self.diag.registry.list(mode, open_only=True) if hasattr(self.diag, "registry") else []
        all_incs = self.diag.registry.list(mode, open_only=False, limit=50) if hasattr(self.diag, "registry") else []
        snap = self.diag.snapshot() if (mode == "PHYSICAL" and hasattr(self.diag, "snapshot")) else {}
        audio_meta = (snap.get("audio") or {}) if isinstance(snap, dict) else {}
        return {"meas": meas, "anom": anom, "pred": pred, "rec": rec, "open_incs": open_incs, "all_incs": all_incs, "audio_meta": audio_meta,
                "op_class": (snap.get("operating_classification") if isinstance(snap, dict) else None) or None}

    def _window_rows(self, mode: str, meas: Dict[str, Any]) -> List[Dict[str, Any]]:
        if mode == "PHYSICAL":
            rows, _ = self.diag._history() if hasattr(self.diag, "_history") else ([], [])
            return [r for r in rows[-120:] if _fin(r.get("t"))]
        o = getattr(getattr(self.diag, "service", None), "orch", None)
        if o is None:
            return []
        rows = []
        for w in list(getattr(o, "buf", []))[-120:]:
            rows.append({
                "t": float(w.t),
                "rpm": w.rpm if getattr(w, "valid", True) else None,
                "current": w.current if getattr(w, "valid", True) else None,
                "voltage": w.voltage if getattr(w, "valid", True) else None,
                "housing": w.housing if getattr(w, "valid", True) else None,
                "power": (w.voltage * w.current) if getattr(w, "valid", True) else None,
                "vib_rms": getattr(w, "vib_rms", None),
                "setpoint": getattr(w, "setpoint", None),
                "duty": None,
            })
        return rows

    def _sim_bayesian_snapshot(self, mode: str) -> Dict[str, Any]:
        if mode != "SIMULATION":
            return {
                "available": False,
                "scope": "UNAVAILABLE_PHYSICAL",
                "probability_calibrated": False,
                "reason": "Physical Bayesian priors and likelihood tables are unavailable (0 verified physical fault recordings); reporting evidence-weighted qualitative support instead of fabricated probabilities.",
                "probs": {},
                "ranked": [],
            }
        svc = getattr(self.diag, "service", None)
        o = getattr(svc, "orch", None) if svc is not None else None
        if o is None or getattr(o, "post", None) is None:
            return {
                "available": False,
                "scope": "SIMULATION_SYNTHETIC_ONLY",
                "probability_calibrated": False,
                "reason": "Simulation Bayesian posterior has not accumulated enough anomalous signature windows yet.",
                "probs": {},
                "ranked": [],
            }
        post = o.post
        probs = {h.value: round(float(p), 4) for h, p in post.probs.items()}
        ranked = [(h.value, round(float(p), 4)) for h, p in post.ranked()]
        ev_rows = []
        try:
            from torqva.analysis import workbench as wb
            Z = wb._evidence_matrix(o)
            ev_rows = wb.hypothesis_evidence(o.hm, Z, post, o.dm)
        except Exception:  # noqa: BLE001
            ev_rows = []
        hm = getattr(o, "hm", None)
        is_calib = bool(getattr(hm, "calibrated_on_disjoint_val", False))
        scope = "SIMULATION_SYNTHETIC_CALIBRATED" if is_calib else "SIMULATION_SYNTHETIC_MODEL_DEPENDENT"
        return {
            "available": True,
            "scope": scope,
            "probability_calibrated": is_calib,
            "posterior_estimate_type": "temperature_calibrated_synthetic_posterior" if is_calib else "uncalibrated_synthetic_gaussian_posterior",
            "temperature": round(float(getattr(hm, "temp", 1.0)), 3) if hm is not None else 1.0,
            "model_version": f"sim-gaussian-v{getattr(hm, 'version', 0)}",
            "label": post.label(),
            "top": post.top.value,
            "top_p": round(float(post.top_p), 4),
            "margin": round(float(post.margin), 4),
            "entropy_nats": round(float(post.entropy), 4),
            "n_windows": int(post.n_windows),
            "ood": bool(post.ood),
            "conflict": bool(post.conflict),
            "uncorroborated": bool(post.uncorroborated),
            "probs": probs,
            "ranked": ranked,
            "likelihood_evidence": ev_rows,
            "note": (
                "Temperature-calibrated solely on simulated disjoint validation signatures; never valid for physical motor probabilities."
                if is_calib
                else "Model-dependent synthetic Gaussian posterior (assumes conditional independence & uniform simulation prior; not independently calibrated on a disjoint validation split). Never valid for physical motor probabilities."
            ),
        }

    # ------------------------------------------------------------------ Layer D: Temporal Precedence
    def _temporal_analysis(
        self,
        rows: List[Dict[str, Any]],
        mode: str,
        *,
        v_min: Optional[float] = None,
        v_max: Optional[float] = None,
    ) -> Dict[str, Any]:
        if len(rows) < 6:
            return {"available": False, "events": [], "cues": [], "note": "Insufficient time-series history (< 6 samples) to establish temporal sequence."}

        if v_min is None or v_max is None:
            v_min, v_max, _ = M.resolve_voltage_bounds(history=rows)

        def _first_cross(key: str, pred_fn) -> Optional[float]:
            for r in rows:
                v = r.get(key)
                if _fin(v) and pred_fn(float(v)):
                    return float(r["t"])
            return None

        # Baseline from earliest quartile
        q = max(3, len(rows) // 4)
        base_rows = rows[:q]
        rpm0 = [float(r["rpm"]) for r in base_rows if _fin(r.get("rpm"))]
        cur0 = [float(r["current"]) for r in base_rows if _fin(r.get("current"))]
        tmp0 = [float(r["housing"]) for r in base_rows if _fin(r.get("housing"))]
        m_rpm = (sum(rpm0) / len(rpm0)) if rpm0 else None
        m_cur = (sum(cur0) / len(cur0)) if cur0 else None
        m_tmp = (sum(tmp0) / len(tmp0)) if tmp0 else None

        onsets: List[Tuple[str, float, str]] = []
        t_volt = _first_cross("voltage", lambda v: v < v_min or v > v_max)
        if t_volt is not None:
            onsets.append(("voltage_deviation", t_volt, f"Supply voltage exited [{v_min:.1f}, {v_max:.1f}] V"))
        if m_cur is not None:
            t_cur = _first_cross("current", lambda v: v >= max(m_cur + 0.6, m_cur * 1.35))
            if t_cur is not None:
                onsets.append(("current_surge", t_cur, "Motor current rose materially above baseline"))
        if m_rpm is not None and m_rpm > 300.0:
            t_rpm = _first_cross("rpm", lambda v: v <= m_rpm * 0.78)
            if t_rpm is not None:
                onsets.append(("speed_drop", t_rpm, "Measured shaft speed dropped >= 22%"))
        if m_tmp is not None:
            t_tmp = _first_cross("housing", lambda v: v >= max(m_tmp + 3.0, 48.0))
            if t_tmp is not None:
                onsets.append(("thermal_rise", t_tmp, "Housing temperature rose >= 3 °C or >= 48 °C"))

        # Check RPM dropout onset
        for r in rows[q:]:
            if r.get("rpm") is None and _fin(r.get("current")) and float(r["current"]) > 0.2:
                onsets.append(("rpm_dropout", float(r["t"]), "Hall RPM reading became unavailable while motor remained energized"))
                break

        onsets.sort(key=lambda x: x[1])
        cues: List[str] = []
        by_k = {k: ts for k, ts, _ in onsets}
        if "voltage_deviation" in by_k and "speed_drop" in by_k and by_k["voltage_deviation"] <= by_k["speed_drop"]:
            cues.append(f"Voltage deviation preceded speed drop by {by_k['speed_drop'] - by_k['voltage_deviation']:.1f} s (precedence supports supply explanation, not standalone proof).")
        if "current_surge" in by_k and "thermal_rise" in by_k and by_k["current_surge"] < by_k["thermal_rise"]:
            cues.append(f"Current surge preceded housing heating by {by_k['thermal_rise'] - by_k['current_surge']:.1f} s (secondary Joule heating plausible vs cooling failure).")
        if "rpm_dropout" in by_k:
            cues.append("RPM telemetry dropped out while current remained measurable (sensor fault precedence cue).")
        if not cues and onsets:
            cues.append(f"Earliest observed shift: {onsets[0][2]}.")
        return {
            "available": True,
            "span_s": round(float(rows[-1]["t"]) - float(rows[0]["t"]), 2),
            "onsets": [{"event": k, "t": round(ts, 2), "detail": desc} for k, ts, desc in onsets],
            "cues": cues,
            "note": "Temporal ordering narrows plausibility; precedence never independently proves causation.",
        }

    # ------------------------------------------------------------------ Layer E: Historical Case Similarity
    def _read_session_meta_summary(self, sid: str, mode: str) -> Tuple[Optional[float], Dict[str, Any]]:
        if sid in self._session_feat_cache:
            c = self._session_feat_cache[sid]
            return c.get("ended"), c.get("summary") or {}
        base = self.diag._sessions_dir() if hasattr(self.diag, "_sessions_dir") else None
        if base is None:
            return None, {}
        # Find directory matching folder name or session_id inside session.json
        sdir = base / sid
        if not sdir.is_dir() and getattr(self.diag, "sessions_dir", None) is None:
            try:
                from torqva.telemetry.recording import recorder
                cand = recorder.resolve_session_dir(sid)
                if cand is not None:
                    sdir = cand
            except Exception:  # noqa: BLE001
                pass
        meta: Dict[str, Any] = {}
        if sdir.is_dir() and (sdir / "session.json").is_file():
            try:
                meta = json.loads((sdir / "session.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                meta = {}
        else:
            try:
                for p in base.iterdir():
                    mp = p / "session.json"
                    if p.is_dir() and mp.is_file():
                        m = json.loads(mp.read_text(encoding="utf-8"))
                        if (m.get("session_id") or m.get("id") or p.name) == sid:
                            meta = m
                            sdir = p
                            break
            except (OSError, ValueError):
                meta = {}
        ended = meta.get("stopped_at_unix") or meta.get("ended_at") or meta.get("started_at_unix") or meta.get("started_at")
        summ = dict(meta.get("summary") or {})
        if not summ and sdir.is_dir() and (sdir / "readings.csv").is_file():
            try:
                import csv
                col_specs = {
                    "rpm": (("rpm[rpm]", "rpm"), "rpm_valid"),
                    "current": (("current[A]", "current"), "current_valid"),
                    "voltage": (("voltage[V]", "voltage"), "voltage_valid"),
                    "housing": (("housing_temp[C]", "housing_temp", "housing"), "housing_temp_valid"),
                    "duty": (("duty[%]", "duty"), "duty_valid"),
                    "vib_rms": (("vib_rms[g]", "vib_rms"), "vib_rms_valid"),
                    "vibration": (("vibration", "accel_mag[g]"), "accel_valid"),
                }
                acc: Dict[str, List[float]] = {k: [] for k in col_specs}
                with (sdir / "readings.csv").open("r", encoding="utf-8", errors="replace") as fh:
                    reader = csv.DictReader(fh)
                    fieldnames = set(reader.fieldnames or ())
                    active_cols: Dict[str, Tuple[str, Optional[str]]] = {}
                    for k, (cands, vflag) in col_specs.items():
                        cname = next((c for c in cands if c in fieldnames), None)
                        if cname:
                            active_cols[k] = (cname, vflag if vflag in fieldnames else None)
                    for idx, row in enumerate(reader):
                        if idx > 600:
                            break
                        if idx % 3 != 0:
                            continue
                        for k, (cname, vflag) in active_cols.items():
                            if vflag is not None and row.get(vflag) not in ("1", "True", "true"):
                                continue
                            v = row.get(cname)
                            if v not in (None, "", "nan", "None"):
                                try:
                                    fv = float(v)
                                    if math.isfinite(fv):
                                        acc[k].append(fv)
                                except ValueError:
                                    pass
                if acc["rpm"]:
                    summ["rpm_mean"] = sum(acc["rpm"]) / len(acc["rpm"])
                if acc["current"]:
                    summ["current_mean"] = sum(acc["current"]) / len(acc["current"])
                if acc["voltage"]:
                    summ["voltage_mean"] = sum(acc["voltage"]) / len(acc["voltage"])
                if acc["housing"]:
                    summ["housing_mean"] = sum(acc["housing"]) / len(acc["housing"])
                if acc["duty"]:
                    summ["duty_mean"] = sum(acc["duty"]) / len(acc["duty"])
                if acc["vib_rms"]:
                    summ["vib_mean"] = sum(acc["vib_rms"]) / len(acc["vib_rms"])
                elif acc["vibration"]:
                    summ["accel_var_mean"] = sum(acc["vibration"]) / len(acc["vibration"])
            except OSError:
                pass
        self._session_feat_cache[sid] = {"ended": ended, "summary": summ}
        return ended, summ

    def similar_cases(self, mode: str, *, target_incident_id: Optional[str] = None, max_cases: int = 8) -> Dict[str, Any]:
        mode = self._mode(mode)
        up = self._read_upstream(mode)
        meas = up["meas"]
        vals = meas.get("values") or {}
        now_vals = {
            k: float((vals.get(k) or {}).get("value"))
            for k in ("rpm", "current", "voltage", "housing", "duty")
            if _fin((vals.get(k) or {}).get("value"))
        }
        motion_k = M.motion_key(mode, vals)
        if _fin((vals.get(motion_k) or {}).get("value")):
            now_vals["motion"] = float(vals[motion_k]["value"])

        _, _, v_nom_sim = M.resolve_voltage_bounds(meas=meas)
        scales = {"rpm": 1800.0, "current": 2.0, "voltage": v_nom_sim, "housing": 40.0, "duty": 50.0, "motion": 0.25}
        now_t = self.wall()
        st = self._modes[mode]

        audit_map: Dict[str, str] = {}
        try:
            a = self.diag._audit() if hasattr(self.diag, "_audit") else None
            if a is not None:
                m = a.load()
                if m:
                    for row in (m.get("sessions") or []):
                        audit_map[row.get("id", "")] = row.get("provenance", "UNKNOWN")
        except Exception:  # noqa: BLE001
            audit_map = {}

        sessions = []
        try:
            sessions = self.diag.sessions(mode, include_excluded=True)
        except Exception:  # noqa: BLE001
            sessions = []

        sess_count = len(sessions)
        cache_sig = (
            mode, target_incident_id, max_cases, sess_count, len(up["all_incs"]),
            len(st.history_invs), round(now_vals.get("rpm", -1), -1), round(now_vals.get("current", -1), 1),
            round(now_vals.get("housing", -1), 0), len((up["anom"] or {}).get("anomalies") or []),
        )
        if st._last_similar_cache is not None:
            c_sig, c_ts, c_res = st._last_similar_cache
            if c_sig == cache_sig and (now_t - c_ts) < 10.0:
                return clone(c_res)

        inc_list = [i for i in up["all_incs"] if i["id"] != target_incident_id]
        ref_cur_sess = self._session_id(mode)
        cur_dev_id = meas.get("device_id") if mode == "PHYSICAL" else "SIMULATOR"
        ref_blk = (up["anom"] or {}).get("reference") or {}
        cur_ref_ver = (up["pred"].get("engine_meta") or {}).get("reference_version") or (ref_blk.get("active_version") if isinstance(ref_blk, dict) else None)

        # Separate operating-regime context channels from fault-discriminative channels so 3 nominal setpoint values never look like a High fault match
        CONTEXT_CHANNELS = {"rpm", "voltage", "duty"}
        DISCRIMINATIVE_CHANNELS = {"current", "housing", "motion"}
        HEALTHY_NOMINAL = {"rpm": 1800.0, "current": 1.0, "voltage": v_nom_sim, "housing": 32.0, "duty": 50.0, "motion": 0.03}

        candidates: List[Dict[str, Any]] = []
        for s in sessions[-30:]:
            sid = s.get("id")
            if not sid or sid == ref_cur_sess:
                continue
            s_mode = str(s.get("mode") or ("SIMULATION" if "sim" in sid.lower() else "PHYSICAL")).upper()
            if s_mode != mode:
                continue
            ended = s.get("end") or s.get("ended_at") or s.get("start") or s.get("started_at")
            summ = dict(s.get("summary") or {})
            if not summ or not ended:
                m_end, m_sum = self._read_session_meta_summary(sid, mode)
                ended = ended or m_end
                if not summ:
                    summ = m_sum
            if _fin(ended) and float(ended) > now_t:
                continue  # Temporal leakage prevention
            prov = s.get("class") or s.get("provenance") or audit_map.get(sid) or ("SIMULATION" if mode == "SIMULATION" else "PHYSICAL_UNVERIFIED")
            s_dev = s.get("device_id") or summ.get("device_id")
            hw_compatible = bool(mode == "SIMULATION" or not cur_dev_id or not s_dev or s_dev == cur_dev_id)
            feat = {
                "rpm": summ.get("rpm_mean") or summ.get("mean_rpm"),
                "current": summ.get("current_mean") or summ.get("mean_current"),
                "voltage": summ.get("voltage_mean") or summ.get("mean_voltage"),
                "housing": summ.get("housing_max") or summ.get("housing_mean"),
                "duty": summ.get("duty_mean"),
                "motion": summ.get("vib_mean") if mode == "SIMULATION" else summ.get("accel_var_mean"),
            }
            feat = {k: float(v) for k, v in feat.items() if _fin(v)}
            overlap = sorted(set(now_vals) & set(feat))
            if len(overlap) < 3:
                continue
            # Regime compatibility guard: avoid pairing stopped vs high-speed sessions
            if "rpm" in overlap and abs(now_vals["rpm"] - feat["rpm"]) > 900.0:
                continue

            # Compare deviation residuals from nominal baseline when computing discriminative alignment
            v1 = [(now_vals[k] - HEALTHY_NOMINAL[k]) / scales[k] for k in overlap]
            v2 = [(feat[k] - HEALTHY_NOMINAL[k]) / scales[k] for k in overlap]
            n1 = math.sqrt(sum(x * x for x in v1))
            n2 = math.sqrt(sum(x * x for x in v2))
            cos_dev = (sum(a * b for a, b in zip(v1, v2)) / (n1 * n2)) if (n1 > 0.12 and n2 > 0.12) else 0.0
            dist_raw = math.sqrt(sum(((now_vals[k] - feat[k]) / scales[k]) ** 2 for k in overlap) / len(overlap))

            disc_overlap = [k for k in overlap if k in DISCRIMINATIVE_CHANNELS]
            non_disc_only = len(disc_overlap) == 0 or (n1 <= 0.18 and n2 <= 0.18)
            matching = [k for k in overlap if abs(now_vals[k] - feat[k]) <= 0.2 * scales[k]]
            different = [k for k in overlap if abs(now_vals[k] - feat[k]) > 0.2 * scales[k]]

            # Guard against opposite fault signatures matching merely via common RPM/voltage setpoint
            if non_disc_only:
                score = round(_clamp(0.32 + 0.20 * math.exp(-1.5 * dist_raw), 0.15, 0.52), 3)
            else:
                score = round(_clamp(0.55 * max(0.0, cos_dev) + 0.45 * math.exp(-1.8 * dist_raw), 0.0, 0.99), 3)
            if not hw_compatible:
                score = round(score * 0.75, 3)

            matched_inc = next((i for i in inc_list if i.get("session") == sid), None)
            prev_inv = next((h for h in st.history_invs if h.get("session_id") == sid), None)
            verified_phys = (prov == "VERIFIED_PHYSICAL")
            s_ref_ver = summ.get("reference_version")
            qual_m = (
                "Low (regime proximity only)" if non_disc_only
                else ("High" if score >= 0.80 else ("Moderate" if score >= 0.58 else "Low"))
            )
            candidates.append({
                "case_id": sid,
                "case_type": "recorded_session",
                "incident_id": matched_inc["id"] if matched_inc else None,
                "provenance": prov,
                "verified_physical": verified_phys,
                "overlap_features": overlap,
                "discriminative_features": disc_overlap,
                "overlap_count": len(overlap),
                "matching_features": matching,
                "different_features": different,
                "regime_compatible": True,
                "hardware_compatible": hw_compatible,
                "reference_compatible": bool(not cur_ref_ver or not s_ref_ver or cur_ref_ver == s_ref_ver),
                "non_discriminative_only": non_disc_only,
                "method": "residual_direction_and_feature_overlap",
                "similarity_score": score,
                "qualitative_match": qual_m,
                "previous_conclusion": (prev_inv or {}).get("leading_title") or (matched_inc or {}).get("title") or summ.get("headline") or "No prior root-cause conclusion stored",
                "previous_intervention": (matched_inc or {}).get("latest_note") or "None recorded",
                "verified_outcome": matched_inc["state"] if (matched_inc and matched_inc.get("state") in ("RECOVERED", "UNRESOLVED", "INCONCLUSIVE")) else "UNVERIFIED",
                "limitations": (
                    "Only common nominal operating channels match; insufficient discriminative fault alignment."
                    if non_disc_only
                    else ("Simulated or unverified run; similarity is feature proximity, not probability of shared root cause." if not verified_phys else "Feature overlap only; confirm with independent evidence.")
                ),
            })

        # Also compare closed/historical incidents in same mode when snapshot measurements exist
        for inc in inc_list[-20:]:
            if any(c.get("incident_id") == inc["id"] for c in candidates):
                continue
            opened = inc.get("opened_at")
            if _fin(opened) and float(opened) > now_t:
                continue
            ev_sigs = {e.get("signal") for e in (inc.get("evidence") or []) if e.get("signal")}
            active_sigs = {a.get("signature", "").split(":")[0] for a in ((up["anom"] or {}).get("anomalies") or [])}
            shared = sorted(ev_sigs & active_sigs) if (ev_sigs and active_sigs) else []
            if not shared and not inc.get("notes"):
                continue
            sim_val = round(_clamp(0.42 + 0.14 * len(shared), 0.30, 0.78), 3)
            candidates.append({
                "case_id": inc["id"],
                "case_type": "historical_incident",
                "incident_id": inc["id"],
                "provenance": "SIMULATION" if mode == "SIMULATION" else "PHYSICAL_UNVERIFIED",
                "verified_physical": False,
                "overlap_features": shared or ["incident_signature"],
                "overlap_count": max(1, len(shared)),
                "matching_features": shared,
                "different_features": [],
                "regime_compatible": True,
                "method": "signature_and_signal_overlap",
                "similarity_score": sim_val,
                "qualitative_match": "Moderate" if sim_val >= 0.58 else "Low",
                "previous_conclusion": inc.get("title"),
                "previous_intervention": (inc.get("notes") or [{}])[-1].get("text", "None recorded") if inc.get("notes") else "None recorded",
                "verified_outcome": inc["state"] if inc.get("state") in ("RECOVERED", "UNRESOLVED", "INCONCLUSIVE") else "UNVERIFIED",
                "limitations": "Historical incident signature comparison without full timeseries alignment; unverified physical ground truth.",
            })

        # Sort verified physical first (if any), then hardware-compatible & discriminative cases, then score
        candidates.sort(key=lambda c: (not c["verified_physical"], not c.get("hardware_compatible", True), bool(c.get("non_discriminative_only")), -c["similarity_score"], c["case_id"]))
        res_sim = {
            "mode": mode,
            "verified_physical_available": any(c["verified_physical"] for c in candidates),
            "total_evaluated": len(candidates),
            "cases": candidates[:max_cases],
            "note": (
                "Similarity scores measure residual direction & discriminative feature proximity (not fault probability). Physical and Simulation histories remain strictly isolated."
                if candidates
                else "No compatible historical session/incident with >= 3 overlapping normalized features exists yet in this mode."
            ),
        }
        st._last_similar_cache = (cache_sig, now_t, clone(res_sim))
        return res_sim

    # ------------------------------------------------------------------ Layers A, B, C, F: Competing Hypothesis Synthesis
    def _build_hypotheses(
        self,
        mode: str,
        st: _ModeInvStore,
        up: Dict[str, Any],
        temporal: Dict[str, Any],
        bayes: Dict[str, Any],
        sim_cases: Dict[str, Any],
    ) -> List[Dict[str, Any]]:
        now = self.wall()
        meas = up["meas"]
        anom = up["anom"]
        pred = up["pred"]
        rec = up["rec"]
        open_incs = up["open_incs"]
        vals = meas.get("values") or {}
        sq = (anom or {}).get("sensor_quality") or {}
        op_ctx = (anom or {}).get("operating_context") or {}
        ref = (anom or {}).get("reference") or {}
        calib = (rec or {}).get("calibration") or {}
        inv_ctx = (rec or {}).get("investigation_context") or {}
        online = bool(meas.get("handshake") and meas.get("telemetry_fresh") and vals) if mode == "PHYSICAL" else bool(meas.get("running") and meas.get("sim_t") is not None)
        dev_id = meas.get("device_id") if mode == "PHYSICAL" else "SIMULATOR"
        sess_id = self._session_id(mode)
        inc_id = open_incs[0]["id"] if open_incs else inv_ctx.get("incident_id")
        ref_ver = ref.get("active_version")

        def _val(k: str) -> Tuple[Optional[float], str]:
            m = vals.get(k) or {}
            v = m.get("value")
            return (float(v) if _fin(v) else None, str(m.get("source") or M.UNAVAILABLE))

        rpm_v, rpm_src = _val("rpm")
        cur_v, cur_src = _val("current")
        volt_v, volt_src = _val("voltage")
        temp_v, temp_src = _val("housing")
        pow_v, pow_src = _val("power")
        hr_v, _ = _val("heating_rate")
        spstab_v, _ = _val("speed_stability")
        duty_v, _ = _val("duty")
        setp_v, _ = _val("setpoint")
        mot_key = M.motion_key(mode, vals)
        mot_v, mot_src = _val(mot_key)
        vib_rms_v, vib_rms_src = _val("vib_rms")
        vib_pk_v, vib_pk_src = _val("vib_peak")
        vib_f0_v, vib_f0_src = _val("vib_dom_freq")
        vib_o1_v, vib_o1_src = _val("vib_o1")
        vib_o2_v, vib_o2_src = _val("vib_o2")
        vib_o3_v, vib_o3_src = _val("vib_o3")
        has_400hz_vib = vib_rms_v is not None and vib_rms_src in (M.MEASURED, M.DERIVED, M.SIMULATED)
        snd_v, snd_src = _val("sound_dbfs")
        sdf_v, sdf_src = _val("sound_dom_freq")
        scent_v, scent_src = _val("sound_centroid")
        audio_meta = up.get("audio_meta") or {}
        audio_clipping = bool(audio_meta.get("clipping"))

        miss_sigs = {x["signal"] if isinstance(x, dict) else str(x) for x in (sq.get("unavailable") or sq.get("missing_signals") or [])}
        stale_sigs = {x["signal"] if isinstance(x, dict) else str(x) for x in (sq.get("stale") or sq.get("stale_signals") or [])}
        anoms = list((anom or {}).get("anomalies") or [])
        warns = [w for w in ((pred or {}).get("warnings") or []) if w.get("state") in ("newly_generated", "active", "increasing_concern", "decreasing_concern")]
        fw = self.diag.firmware_status() if (mode == "PHYSICAL" and hasattr(self.diag, "firmware_status")) else {}

        non_sensor_anoms = [a for a in anoms if not str(a.get("signature", "")).startswith("SENSOR_")]
        sig_text = " ".join(f"{a.get('signature', '')} {a.get('title', '')} {a.get('summary', '')}" for a in non_sensor_anoms).lower()
        warn_sigs = {str(w.get("signal", "")).lower() for w in warns}

        # Evidence flags (clean physical + simulation thresholds; distinguish speed increases/healthy regimes from deficits)
        stat_sigs = operational_signals(anom)
        cur_z = (stat_sigs.get("current") or {}).get("robust_z")
        rpm_z = (stat_sigs.get("rpm") or {}).get("robust_z")
        v_min, v_max, v_nom = M.resolve_voltage_bounds(
            meas=meas,
            history=self._window_rows(mode, meas),
            ref_summary=(ref.get("active") or {}).get("signals") if isinstance(ref.get("active"), dict) else None,
        )
        duty_m = vals.get("duty") or {}
        cmd_st = meas.get("command_status") or {}
        pwm_saturated = bool(duty_m.get("pwm_saturated") or cmd_st.get("pwm_saturated"))
        max_duty_pct = duty_m.get("max_duty_pct") if _fin(duty_m.get("max_duty_pct")) else (cmd_st.get("max_duty_pct") if _fin(cmd_st.get("max_duty_pct")) else None)
        high_speed_regime = bool(
            rpm_v is not None and 1950.0 <= rpm_v <= NOMINAL_RPM_MAX
            and not pwm_saturated
            and (volt_v is None or v_min <= volt_v <= v_max)
            and (temp_v is None or temp_v < 50.0)
            and (cur_v is None or cur_v < 2.5)
        )
        cur_up_anom = any(
            a.get("signature") in ("ANOMALY_OVERCURRENT", "ANOMALY_IDLE_CURRENT", "ANOMALY_ELECTRO_MECH_COUPLE")
            or (a.get("signature") == "ANOMALY_STAT_CURRENT" and _fin(cur_z) and float(cur_z) >= 2.5 and cur_v is not None and cur_v >= 1.8)
            for a in non_sensor_anoms
        )
        high_cur = cur_v is not None and not high_speed_regime and (cur_v >= 2.5 or "overcurrent" in sig_text or "current" in warn_sigs or cur_up_anom)
        low_rpm_raw = (rpm_v is not None and not high_speed_regime and (
            (setp_v is not None and setp_v > 300.0 and rpm_v < setp_v * 0.80 and (cur_v is None or cur_v >= 1.5))
            or (duty_v is not None and duty_v >= 20.0 and rpm_v < 250.0)
            or "no shaft response" in sig_text or "stall" in sig_text
            or (_fin(rpm_z) and float(rpm_z) <= -2.5 and (cur_v is None or cur_v >= 1.5))
            or any(a.get("signature") == "ANOMALY_ELECTRO_MECH_COUPLE" for a in non_sensor_anoms)
        ))
        volt_anom = volt_v is not None and (volt_v < v_min or volt_v > v_max or "volt" in sig_text or "voltage" in warn_sigs)
        volt_droop = volt_v is not None and volt_v < v_min
        temp_high = temp_v is not None and (
            temp_v >= 46.0
            or (hr_v is not None and hr_v >= 1.5 and temp_v >= 40.0)
            or "housing" in warn_sigs
            or any("THERMAL" in str(a.get("signature", "")) or "TEMP" in str(a.get("signature", "")) for a in non_sensor_anoms)
        )
        snd_anom = any("SOUND" in str(a.get("signature", "")) for a in non_sensor_anoms) or (
            _fin((stat_sigs.get("sound_dbfs") or {}).get("robust_z")) and abs(float(stat_sigs["sound_dbfs"]["robust_z"])) >= 4.0
        )
        vib_order_peak = max(
            (v for v, s in ((vib_o1_v, vib_o1_src), (vib_o2_v, vib_o2_src), (vib_o3_v, vib_o3_src)) if v is not None and s in (M.MEASURED, M.DERIVED, M.SIMULATED)),
            default=0.0,
        )
        mot_high = (
            (mot_v is not None and ((mode == "PHYSICAL" and mot_v >= 0.14) or (mode == "SIMULATION" and mot_v >= 0.25)))
            or (mode == "PHYSICAL" and has_400hz_vib and vib_order_peak >= 0.10)
            or "vib" in sig_text or "imbalance" in sig_text or "looseness" in sig_text or "accel" in sig_text
        )
        # When PWM is saturated without high current/vibration/stall, speed deficit reflects the active PWM/supply ceiling
        pwm_ceiling_only = bool(
            pwm_saturated
            and not high_cur
            and not mot_high
            and not ("no shaft response" in sig_text or "stall" in sig_text)
            and not any(a.get("signature") == "ANOMALY_ELECTRO_MECH_COUPLE" for a in non_sensor_anoms)
        )
        low_rpm = bool(low_rpm_raw and not pwm_ceiling_only)
        unfamiliar = op_ctx.get("operating_state") == "UNFAMILIAR_OPERATING_CONDITION" or "unfamiliar" in sig_text or bool(bayes.get("ood"))
        driven = bool((duty_v is not None and duty_v >= 15.0) or (setp_v is not None and setp_v >= 300.0))

        # Check operator observations & verified confirmations in store
        recent_obs = [o for o in st.observations[-15:] if not inc_id or o.get("incident_id") in (None, inc_id)]

        bay_probs = bayes.get("probs") or {}
        bay_rows = {row.get("hypothesis"): row for row in (bayes.get("likelihood_evidence") or []) if row.get("hypothesis")}
        calib_note = (
            f"Page 3 forecast interval coverage was only {round(float(calib['observed_thermal_coverage']) * 100, 1)}% on empirical backtest; thermal predictions are contextual only."
            if calib.get("observed_thermal_coverage") is not None
            else "Thermal/outcome calibration on physical hardware is unverified (0 verified physical recordings)."
        )

        # Prior persisted hypotheses by category (to preserve version continuity & independent confirmations)
        prev_by_cat = {h.get("category"): h for h in st.active_hyps}

        def ev_item(
            text: str,
            rel: str,  # SUPPORTS | CONTRADICTS | NEUTRAL | MISSING | UNAVAILABLE | LOW_QUALITY | CONTEXT_DEPENDENT
            group: str,
            signal: str = "",
            val_str: str = "",
            prov: str = "MEASURED",
            weight_mult: float = 1.0,
        ) -> Dict[str, Any]:
            return {
                "summary": text,
                "relation": rel,
                "evidence_group": group,
                "signal": signal,
                "value": val_str,
                "provenance": prov if mode == "PHYSICAL" else ("SIMULATED" if prov == "MEASURED" else prov),
                "weight_mult": round(weight_mult, 2),
                "at": now,
            }

        cands: List[Dict[str, Any]] = []

        def add_hyp(
            category: str,
            title: str,
            explanation: str,
            rationale: str,
            ev_items: List[Dict[str, Any]],
            missing_list: List[str],
            next_evidence: List[str],
            limitations: List[str],
            sim_key: Optional[str] = None,
            method_tag: str = "engineering_rule + multisensor_dependency",
            is_unknown: bool = False,
        ) -> None:
            # Layer B: aggregate per independent evidence_group with strict deduplication so derived/repeated copies never inflate support
            grp_sup: Dict[str, float] = {}
            grp_con: Dict[str, float] = {}
            supporting: List[Dict[str, Any]] = []
            contradicting: List[Dict[str, Any]] = []
            neutral_other: List[Dict[str, Any]] = []
            seen_ev_keys: set = set()
            seen_obs_cats: set = set()

            for item in ev_items:
                rel = item["relation"]
                grp = item["evidence_group"]
                sig_k = item.get("signal") or item.get("summary", "")[:32]
                dedup_k = (grp, sig_k, rel)
                if dedup_k in seen_ev_keys:
                    continue
                seen_ev_keys.add(dedup_k)

                prov_u = str(item.get("provenance") or "MEASURED").upper()
                # Derived/predicted items inside a group stay contextual; STALE/UNAVAILABLE never act as fresh supporting truth
                if rel == "SUPPORTS":
                    if prov_u in ("STALE", "ESTIMATED"):
                        w_eff = min(0.60, 0.45 * item.get("weight_mult", 1.0))
                    elif prov_u == "PREDICTED":
                        w_eff = min(0.40, 0.35 * item.get("weight_mult", 1.0))
                    else:
                        w_eff = min(1.0, 0.65 * item.get("weight_mult", 1.0) + 0.25)
                    supporting.append(item)
                    grp_sup[grp] = max(grp_sup.get(grp, 0.0), w_eff)
                elif rel == "CONTEXT_DEPENDENT":
                    supporting.append(item)
                    cap = 0.32 if prov_u == "PREDICTED" else 0.45
                    grp_sup[grp] = max(grp_sup.get(grp, 0.0), min(cap, 0.45 * item.get("weight_mult", 1.0)))
                elif rel == "CONTRADICTS":
                    contradicting.append(item)
                    grp_con[grp] = max(grp_con.get(grp, 0.0), min(1.0, 0.65 * item.get("weight_mult", 1.0) + 0.20))
                else:
                    neutral_other.append(item)

            # Match operator observations mentioning relevant keywords (deduplicated per observation category so repeats cannot stack)
            cat_kw = category.replace("_", " ").split()
            for obs in reversed(recent_obs):
                obs_cat = str(obs.get("category") or "custom_note")
                if obs.get("target_category") == category or any(kw in obs.get("observation", "").lower() for kw in cat_kw if len(kw) > 4):
                    if obs_cat in seen_obs_cats:
                        continue
                    seen_obs_cats.add(obs_cat)
                    item = ev_item(
                        f"Operator ({obs_cat.replace('_', ' ')}): {obs['observation']}",
                        "SUPPORTS",
                        "operator_observation",
                        signal=f"operator:{obs_cat}",
                        prov="OPERATOR_REPORTED",
                        weight_mult=0.85,
                    )
                    supporting.append(item)
                    grp_sup["operator_observation"] = max(grp_sup.get("operator_observation", 0.0), 0.72)

            # Add Simulation Bayesian term only when SIM_KEY is valid in SIMULATION mode
            sim_p = None
            bay_detail = None
            is_sim_calib = bool(mode == "SIMULATION" and bayes.get("available") and sim_key and bayes.get("probability_calibrated"))
            if mode == "SIMULATION" and bayes.get("available") and sim_key and sim_key in bay_probs:
                sim_p = float(bay_probs[sim_key])
                row_b = bay_rows.get(sim_key) or {}
                bay_detail = {
                    "hypothesis": sim_key,
                    "posterior_p": sim_p,
                    "calibrated": is_sim_calib,
                    "posterior_estimate_type": bayes.get("posterior_estimate_type"),
                    "temperature": bayes.get("temperature"),
                    "label": bayes.get("label"),
                    "ood": bayes.get("ood"),
                    "conflict": bayes.get("conflict"),
                    "uncorroborated": bayes.get("uncorroborated"),
                    "model_version": bayes.get("model_version"),
                    "supporting_z": row_b.get("supporting") or [],
                    "contradicting_z": row_b.get("contradicting") or [],
                }
                if sim_p >= 0.40 and not bayes.get("ood"):
                    grp_sup["simulation_bayes"] = _clamp(sim_p, 0.4, 0.95)
                    supporting.append(ev_item(
                        f"Simulation Bayesian synthetic posterior favors '{sim_key}' at {sim_p * 100:.1f}% ({bayes.get('label')}, sim model only).",
                        "CONTEXT_DEPENDENT" if bayes.get("conflict") or bayes.get("uncorroborated") or not is_sim_calib else "SUPPORTS",
                        "simulation_bayes",
                        signal="sim_posterior",
                        val_str=f"{sim_p:.3f}",
                        prov="DERIVED",
                        weight_mult=_clamp(sim_p + 0.15, 0.45, 0.95),
                    ))
                elif sim_p <= 0.08 and not bayes.get("ood"):
                    grp_con["simulation_bayes"] = 0.55
                    contradicting.append(ev_item(
                        f"Simulation Bayesian synthetic posterior assigns low mass ({sim_p * 100:.1f}%) to '{sim_key}'.",
                        "CONTRADICTS",
                        "simulation_bayes",
                        signal="sim_posterior",
                        val_str=f"{sim_p:.3f}",
                        prov="DERIVED",
                        weight_mult=0.75,
                    ))

            # Independent weighted aggregation across non-redundant evidence groups
            sup_num = sum(SUPPORT_GROUP_WEIGHTS.get(g, 0.14) * s for g, s in grp_sup.items())
            sup_den = sum(SUPPORT_GROUP_WEIGHTS.get(g, 0.14) for g in SUPPORT_GROUP_WEIGHTS if g in grp_sup or g in grp_con)
            con_pen = sum(SUPPORT_GROUP_WEIGHTS.get(g, 0.14) * c for g, c in grp_con.items())
            raw_score = ((sup_num - 0.85 * con_pen) / max(0.35, sup_den)) if sup_den > 0 else 0.20
            if is_unknown:
                raw_score = min(0.76, max(0.30, raw_score))
            support_score = round(_clamp(raw_score, 0.04, 0.95), 4)

            prev = prev_by_cat.get(category)
            confirmed_ref = prev.get("confirmation_record") if (prev and prev.get("status") == "CONFIRMED") else None

            if confirmed_ref:
                status = "CONFIRMED"
            elif not online and category != "communication_telemetry_issue":
                status = "INSUFFICIENT_EVIDENCE"
            elif is_unknown and not any(e.get("relation") == "SUPPORTS" for e in supporting):
                status = "INSUFFICIENT_EVIDENCE" if supporting else "UNRESOLVED"
            elif is_unknown and (not supporting or len(cands) == 0):
                status = "UNRESOLVED"
            elif len(grp_con) >= len(grp_sup) and contradicting:
                status = "CONTRADICTED"
            elif support_score >= 0.72 and len(grp_sup) >= 2 and not contradicting and not missing_list:
                status = "STRONGLY_SUPPORTED"
            elif support_score >= 0.48 and len(grp_sup) >= 1:
                status = "SUPPORTED"
            elif len(supporting) == 0 and missing_list:
                status = "INSUFFICIENT_EVIDENCE"
            else:
                status = "SUSPECTED"

            if status == "INSUFFICIENT_EVIDENCE":
                qual_label = "Inconclusive"
            else:
                qual_label = _qualitative_band(support_score, bool(contradicting), bool(missing_list), not online)
            rel_signals = {}
            for sk in ("rpm", "current", "voltage", "housing", "power", "heating_rate", "speed_stability", mot_key):
                sv, ssrc = _val(sk)
                if sv is not None or ssrc == M.UNAVAILABLE:
                    rel_signals[sk] = {"value": _r(sv, 3), "source": ssrc, "unit": M.UNITS_OK.get(sk, "")}
            for sk in ("vib_rms", "vib_peak", "vib_dom_freq", "vib_o1", "vib_o2", "vib_o3", "sound_dbfs", "sound_dom_freq", "sound_centroid"):
                if sk in rel_signals:
                    continue
                sv, ssrc = _val(sk)
                if sv is not None and ssrc in (M.MEASURED, M.DERIVED, M.SIMULATED):
                    rel_signals[sk] = {"value": _r(sv, 3), "source": ssrc, "unit": M.UNITS_OK.get(sk, "")}

            st.hyp_seq += 1
            hid = (prev["hypothesis_id"] if prev else f"HYP-{mode[:3]}-{st.hyp_seq:04d}")
            prev_ver = int((prev or {}).get("hypothesis_version") or 1)
            h_ver = (prev_ver + 1) if (prev and (prev.get("status") != status or abs(float(prev.get("support_score") or 0.0) - support_score) >= 0.05)) else prev_ver
            prov_counts = dict(collections.Counter(str(e.get("provenance") or "UNKNOWN") for e in supporting + contradicting))
            cands.append({
                "hypothesis_id": hid,
                "hypothesis_version": h_ver,
                "category": category,
                "title": title,
                "explanation": explanation,
                "engineering_rationale": rationale,
                "status": status,
                "qualitative_support": qual_label,
                "support_score": support_score,
                "support_score_meaning": "Deterministic multi-group evidence support index [0-1] (NOT a fault probability)",
                "probability_calibrated": bool(is_sim_calib),
                "calibrated_probability": sim_p if is_sim_calib else None,
                "synthetic_posterior": sim_p if (mode == "SIMULATION" and bayes.get("available") and sim_key) else None,
                "probability_scope": (bayes.get("scope") if (mode == "SIMULATION" and bayes.get("available") and sim_key) else "UNAVAILABLE_USE_QUALITATIVE"),
                "provenance_counts": prov_counts,
                "independent_evidence_groups": sorted(grp_sup.keys()),
                "contradicting_groups": sorted(grp_con.keys()),
                "supporting_evidence": supporting,
                "contradicting_evidence": contradicting,
                "missing_evidence": list(missing_list),
                "context_and_neutral_evidence": neutral_other,
                "evidence_quality": "high" if (online and not miss_sigs and not stale_sigs) else ("limited" if online else "unavailable"),
                "relevant_measurements": rel_signals,
                "applicable_operating_conditions": {
                    "operating_state": op_ctx.get("operating_state"),
                    "rpm": _r(rpm_v, 1),
                    "duty_pct": _r(duty_v, 1),
                    "setpoint_rpm": _r(setp_v, 1),
                },
                "evidence_dependencies": [
                    "Derived electrical power (W = V × I) is grouped with current/voltage rather than counted as separate confirmation.",
                    calib_note,
                ],
                "method_used": method_tag,
                "bayesian_detail": bay_detail,
                "prior_assumptions": (
                    f"Simulation uniform prior + empirical likelihoods ({bayes.get('model_version')})"
                    if bay_detail
                    else "Qualitative evidence-group priors (no empirical physical fault probabilities exist yet)"
                ),
                "suggested_diagnostic_evidence": next_evidence,
                "related_historical_cases": [c["case_id"] for c in (sim_cases.get("cases") or [])[:3]],
                "reference_version": ref_ver,
                "model_version": ENGINE_VERSION,
                "created_at": prev["created_at"] if prev else now,
                "updated_at": now,
                "confirmation_record": confirmed_ref,
                "limitations": list(limitations),
                "incident_id": inc_id,
                "device_id": dev_id,
                "session_id": sess_id,
                "mode": mode,
            })

        # ------------------------------------------------------------------ Dynamic Trigger Rules
        has_any_issue = bool(anoms or warns or open_incs or high_cur or low_rpm or volt_anom or temp_high or mot_high or miss_sigs or stale_sigs or not online)

        # 13. Communication / telemetry issue
        if not online or stale_sigs or str(fw.get("state") or "").upper() in ("WARN", "EMERGENCY_STOP") and "timeout" in str(fw.get("reason") or "").lower():
            ev = []
            if not online:
                ev.append(ev_item(meas.get("reason") or "Live telemetry disconnected or not running", "SUPPORTS", "sensor_health", signal="connection", val_str=str(meas.get("connection")), prov="MEASURED", weight_mult=1.15))
            if stale_sigs:
                ev.append(ev_item(f"Stale channels beyond freshness window: {', '.join(sorted(stale_sigs))}", "SUPPORTS", "sensor_health", signal="stale", val_str=",".join(sorted(stale_sigs)), prov="STALE", weight_mult=1.0))
            if anoms or open_incs:
                ev.append(ev_item("Prior anomaly/incident state cannot be cleared without fresh link frames", "CONTEXT_DEPENDENT", "temporal_sequence"))
            add_hyp(
                category="communication_telemetry_issue",
                title="Communication or telemetry link degradation",
                explanation="Telemetry is offline, stopped, or exceeding freshness limits; motor fault state cannot be evaluated cleanly until fresh frames resume.",
                rationale="Hardware link drops or stale timestamps prevent reliable observation of speed, current, and temperature.",
                ev_items=ev,
                missing_list=["Fresh continuous telemetry frames across RPM, current, voltage, and housing sensors"],
                next_evidence=["Verify USB/Wi-Fi link stability in Hardware Manager", "Check device counters (gaps, malformed, restarts)"],
                limitations=["Communication interruption masks actual mechanical/electrical motor state while disconnected."],
            )

        # 9. RPM sensor failure or mounting issue
        if "rpm" in miss_sigs or "rpm" in stale_sigs or (driven and rpm_v is not None and rpm_v < 80.0 and cur_v is not None and cur_v < 2.2):
            ev = []
            miss_r = []
            if "rpm" in miss_sigs or "rpm" in stale_sigs:
                ev.append(ev_item("Measured Hall RPM is unavailable/stale while drive or other sensors report readings", "SUPPORTS", "sensor_health", signal="rpm", val_str=rpm_src, prov=rpm_src, weight_mult=1.15))
            else:
                ev.append(ev_item(f"Driven PWM ({_r(duty_v, 0)}%) with zero/near-zero Hall speed ({_r(rpm_v, 0)} rpm) and modest current ({_r(cur_v, 2)} A)", "SUPPORTS", "sensor_health", signal="rpm", val_str=f"{_r(rpm_v, 0)} rpm", weight_mult=1.05))
            if cur_v is not None and cur_v >= 2.8:
                ev.append(ev_item(f"Elevated current ({_r(cur_v, 2)} A) also suggests actual rotor braking/stall rather than sensor failure alone", "CONTRADICTS", "electrical_demand", signal="current", val_str=f"{_r(cur_v, 2)} A", weight_mult=0.95))
            if volt_v is not None and volt_v >= 20.5:
                ev.append(ev_item(f"Bus voltage nominal ({_r(volt_v, 1)} V) — rules out total bus undervoltage as cause of zero pulses", "CONTEXT_DEPENDENT", "electrical_bus", signal="voltage", val_str=f"{_r(volt_v, 1)} V", weight_mult=0.7))
            miss_r.append("Visual/tachometer confirmation of physical shaft rotation & A3144 Hall gap inspection")
            add_hyp(
                category="rpm_sensor_issue",
                title="Hall-effect RPM sensor loss or magnet alignment issue",
                explanation="Absent or zero Hall RPM while other channels stay valid and current remains moderate is consistent with sensor/magnet gap failure (or true stalled rotor if current spikes).",
                rationale="A3144 Hall pulses fail cleanly to zero on open circuit or magnet misalignment; moderate current helps distinguish missing pulses from heavy locked-rotor torque.",
                ev_items=ev,
                missing_list=miss_r,
                next_evidence=["Confirm whether shaft physically rotates under operator visual check", "Inspect A3144 magnet clearance and pull-up wiring"],
                limitations=["Software cannot tell an open Hall wire apart from a physically jammed shaft at zero current without independent check."],
                sim_key="sensor_fault",
            )

        # 10 / 11 / 12 Individual sensor issues when INA219 / DS18B20 / ADXL345 missing or stale
        if "current" in miss_sigs or "voltage" in miss_sigs or "current" in stale_sigs or "voltage" in stale_sigs:
            affected_elec = sorted((miss_sigs | stale_sigs) & {"current", "voltage"})
            is_stale_only = not (miss_sigs & {"current", "voltage"})
            ev = [ev_item(
                f"Electrical sensor {'stale' if is_stale_only else 'unavailable/invalid'}: {', '.join(affected_elec)}",
                "SUPPORTS",
                "sensor_health",
                signal="ina219",
                prov=M.STALE if is_stale_only else M.UNAVAILABLE,
                weight_mult=1.05 if is_stale_only else 1.1,
            )]
            if rpm_v is not None:
                ev.append(ev_item(f"Shaft speed remains measured ({_r(rpm_v, 0)} rpm), isolating gap to INA219 I2C measurement", "SUPPORTS", "mechanical_speed", signal="rpm", val_str=f"{_r(rpm_v, 0)} rpm", weight_mult=0.7))
            add_hyp(
                category="electrical_sensor_issue",
                title="Current or voltage sensing fault (INA219 I2C path)",
                explanation="Missing or stale electrical readings while other channels remain live points to INA219 wiring/I2C dropout rather than motor load fault.",
                rationale="I2C pull-ups or shunt continuity issues affect voltage/current frames while Hall speed and DS18B20 temperature remain independent.",
                ev_items=ev,
                missing_list=["Valid INA219 voltage/current frames"],
                next_evidence=["Inspect INA219 SDA/SCL wires and 24 V shunt terminal", "Check bench PSU voltage/current meters independently"],
                limitations=["Electrical load abnormalities are unobservable while current/voltage readings are absent or stale."],
            )
        if "housing" in miss_sigs or "housing" in stale_sigs:
            h_stale = "housing" not in miss_sigs
            ev = [ev_item(
                f"DS18B20 housing temperature channel is {'stale' if h_stale else 'unavailable or invalid'}",
                "SUPPORTS",
                "sensor_health",
                signal="housing",
                prov=M.STALE if h_stale else M.UNAVAILABLE,
                weight_mult=1.05 if h_stale else 1.1,
            )]
            add_hyp(
                category="temperature_sensor_issue",
                title="Housing temperature probe (DS18B20) dropout or wiring fault",
                explanation="Housing temperature probe is missing/stale; thermal state cannot be fabricated or monitored.",
                rationale="1-Wire probe disconnect leaves mechanical/electrical channels intact while removing thermal visibility.",
                ev_items=ev,
                missing_list=["Valid DS18B20 housing temperature frames"],
                next_evidence=["Inspect DS18B20 1-Wire probe contact and pull-up resistor", "Verify motor housing temperature with external IR thermometer"],
                limitations=["Thermal safety margins cannot be assessed electronically until DS18B20 recovers."],
            )
        if ("acceleration" in miss_sigs or "vib_rms" in miss_sigs or "acceleration" in stale_sigs or "vib_rms" in stale_sigs) and mode == "PHYSICAL":
            m_stale = not ("acceleration" in miss_sigs or "vib_rms" in miss_sigs)
            ev = [ev_item(
                f"ADXL345 motion telemetry is {'stale' if m_stale else 'unavailable'}",
                "SUPPORTS",
                "sensor_health",
                signal="acceleration",
                prov=M.STALE if m_stale else M.UNAVAILABLE,
                weight_mult=0.95 if m_stale else 1.0,
            )]
            add_hyp(
                category="accelerometer_issue",
                title="Accelerometer (ADXL345) communication or mounting gap",
                explanation="Motion channel unavailable or stale; mechanical vibration/looseness discrimination is withheld.",
                rationale="Loss of ADXL345 readings disables motion-related checks without interrupting electrical or thermal telemetry.",
                ev_items=ev,
                missing_list=["ADXL345 3-axis acceleration samples"],
                next_evidence=["Check ADXL345 I2C/SPI wiring and chassis adhesive mount"],
                limitations=["Motion anomalies cannot be detected while ADXL345 is offline or stale."],
            )

        # 6 / 7 Supply voltage instability / electrical connection
        if volt_anom or ("supply" in sig_text) or (low_rpm and not ("rpm" in miss_sigs)):
            if volt_anom:
                ev = [ev_item(f"Bus voltage {_r(volt_v, 2)} V outside nominal [{v_min:.1f}, {v_max:.1f}] V", "SUPPORTS", "electrical_bus", signal="voltage", val_str=f"{_r(volt_v, 2)} V", weight_mult=1.15)]
                if low_rpm:
                    ev.append(ev_item(f"Concurrent speed droop ({_r(rpm_v, 0)} rpm) aligns physically with reduced back-EMF headroom", "SUPPORTS", "mechanical_speed", signal="rpm", val_str=f"{_r(rpm_v, 0)} rpm", weight_mult=0.95))
                if cur_v is not None and cur_v < 2.2:
                    ev.append(ev_item(f"Current remains non-excessive ({_r(cur_v, 2)} A), favoring supply sag over mechanical jam", "SUPPORTS", "electrical_demand", signal="current", val_str=f"{_r(cur_v, 2)} A", weight_mult=0.8))
                for cue in temporal.get("cues") or []:
                    if "voltage" in cue.lower():
                        ev.append(ev_item(cue, "SUPPORTS", "temporal_sequence", signal="temporal", weight_mult=0.9))
                add_hyp(
                    category="power_supply_instability",
                    title="DC bus power supply instability or undervoltage sag",
                    explanation="Observed supply excursion explains reduced shaft speed via lowered terminal voltage without necessarily requiring mechanical overload.",
                    rationale="In permanent-magnet DC motors, steady no-load speed scales near terminal voltage minus IR drop.",
                    ev_items=ev,
                    missing_list=["Independent bench PSU terminal voltage & current-limit confirmation"],
                    next_evidence=["Review bus voltage trace for sag timing relative to speed drop", "Verify bench PSU current-limit LED / droop"],
                    limitations=["Telemetry alone cannot separate external PSU voltage sag from high-resistance BTS7960 supply harness drop."],
                    sim_key="supply_voltage",
                )
                if volt_droop and cur_v is not None and cur_v >= 1.5:
                    add_hyp(
                        category="electrical_connection_issue",
                        title="High-resistance supply wiring or BTS7960 terminal drop",
                        explanation="Voltage drop under moderate/high current may indicate loose XT60/screw terminal or driver path resistance.",
                        rationale="Ohmic line loss ΔV = I · R_line mimics PSU sag specifically under load current.",
                        ev_items=[
                            ev_item(f"Bus voltage {_r(volt_v, 2)} V dropped while current is {_r(cur_v, 2)} A", "SUPPORTS", "electrical_bus", signal="voltage", val_str=f"{_r(volt_v, 2)} V", weight_mult=0.9),
                        ],
                        missing_list=["Voltage measurement directly at bench PSU output vs BTS7960 input terminals"],
                        next_evidence=["Compare PSU display voltage against INA219 reported bus voltage"],
                        limitations=["Requires voltmeter comparison between PSU terminals and INA219 sense resistor."],
                    )

        if pwm_saturated and (pwm_ceiling_only or low_rpm_raw):
            duty_cap_str = f"{max_duty_pct:.1f}%" if max_duty_pct is not None else "configured max"
            ev_sat = [
                ev_item(f"Controller PWM saturated at {duty_cap_str} duty ceiling", "SUPPORTS", "electrical_bus", signal="duty", val_str=f"{_r(duty_v, 1) or duty_cap_str}%", weight_mult=1.05),
            ]
            if rpm_v is not None and setp_v is not None and setp_v > 0:
                ev_sat.append(ev_item(f"Measured speed {_r(rpm_v, 0)} rpm below requested {_r(setp_v, 0)} rpm while at PWM ceiling", "SUPPORTS", "mechanical_speed", signal="rpm", val_str=f"{_r(rpm_v, 0)} rpm", weight_mult=0.9))
            if cur_v is not None and not high_cur:
                ev_sat.append(ev_item(f"Current remains non-excessive ({_r(cur_v, 2)} A), consistent with PWM/supply ceiling rather than mechanical drag", "SUPPORTS", "electrical_demand", signal="current", val_str=f"{_r(cur_v, 2)} A", weight_mult=0.85))
            add_hyp(
                category="pwm_supply_ceiling",
                title=f"Active PWM / supply ceiling reached ({duty_cap_str} max duty)",
                explanation=(
                    f"Controller output is saturated at {duty_cap_str} max permitted PWM on the {int(round(v_nom))} V supply, capping shaft speed below the requested setpoint without requiring mechanical drag."
                ),
                rationale="At max permitted duty, back-EMF plus IR drop cannot reach higher speed unless permitted duty or supply voltage increases.",
                ev_items=ev_sat,
                missing_list=[],
                next_evidence=["Compare requested setpoint against achievable free-run RPM at active max_duty_pct and supply voltage"],
                limitations=["PWM saturation does not independently rule out mild load if current is near the regime ceiling."],
            )

        # 1 / 5 Mechanical resistance / overload vs abnormal electrical demand
        if high_cur or (low_rpm and not volt_droop and "rpm" not in miss_sigs) or bay_probs.get("overload", 0.0) >= 0.25:
            ev = []
            if cur_v is not None and high_cur:
                ev.append(ev_item(f"Motor current {_r(cur_v, 2)} A elevated above expected regime demand", "SUPPORTS", "electrical_demand", signal="current", val_str=f"{_r(cur_v, 2)} A", weight_mult=1.15))
            if pow_v is not None and high_cur:
                # Explicitly placed in the SAME electrical_demand group as `current` to prevent triple counting
                ev.append(ev_item(f"Derived input power {_r(pow_v, 1)} W tracks elevated current (V × I; grouped with current, not independent)", "NEUTRAL", "electrical_demand", signal="power", val_str=f"{_r(pow_v, 1)} W", prov=pow_src, weight_mult=0.5))
            if low_rpm and rpm_v is not None:
                ev.append(ev_item(f"Measured speed {_r(rpm_v, 0)} rpm depressed under drive — classic torque-loading signature", "SUPPORTS", "mechanical_speed", signal="rpm", val_str=f"{_r(rpm_v, 0)} rpm", weight_mult=1.1))
            if pwm_saturated:
                duty_cap_str = f"{max_duty_pct:.1f}%" if max_duty_pct is not None else "max"
                ev.append(ev_item(f"Controller PWM saturated at {duty_cap_str} — speed deficit may reflect active PWM/supply ceiling", "CONTRADICTS", "electrical_bus", signal="duty", val_str=f"{duty_cap_str}", weight_mult=0.80))
            if volt_v is not None and not volt_anom:
                ev.append(ev_item(f"Bus voltage steady ({_r(volt_v, 1)} V) — contradicts external supply sag", "CONTEXT_DEPENDENT", "electrical_bus", signal="voltage", val_str=f"{_r(volt_v, 1)} V", weight_mult=0.75))
            elif volt_droop:
                ev.append(ev_item(f"Low bus voltage ({_r(volt_v, 1)} V) could partially explain reduced speed cleanly", "CONTRADICTS", "electrical_bus", signal="voltage", val_str=f"{_r(volt_v, 1)} V", weight_mult=0.85))
            if mot_high and mot_v is not None:
                if has_400hz_vib:
                    order_bits = [f"{lbl}={_r(val, 3)}g" for lbl, val, src in (("1x", vib_o1_v, vib_o1_src), ("2x", vib_o2_v, vib_o2_src), ("3x", vib_o3_v, vib_o3_src)) if val is not None and src in (M.MEASURED, M.DERIVED, M.SIMULATED)]
                    vib_detail = f"400 Hz dynamic vibration RMS {_r(vib_rms_v, 3)} g" + (f" (peak {_r(vib_pk_v, 3)} g)" if vib_pk_v is not None else "") + (f" @ {_r(vib_f0_v, 1)} Hz" if vib_f0_v is not None else "") + (f" [{', '.join(order_bits)}]" if order_bits else "")
                    ev.append(ev_item(vib_detail, "SUPPORTS", "vibration_motion", signal="vib_rms", val_str=f"{_r(vib_rms_v, 3)} g", prov=vib_rms_src, weight_mult=0.90))
                else:
                    ev.append(ev_item(f"Motion signal elevated ({_r(mot_v, 3)} g)", "SUPPORTS", "vibration_motion", signal=mot_key, val_str=f"{_r(mot_v, 3)} g", prov=mot_src, weight_mult=0.85))
            if (snd_anom or audio_clipping) and snd_v is not None and snd_src in (M.MEASURED, M.DERIVED):
                # Strictly contextual & grouped with vibration_motion so uncalibrated INMP441 audio never self-confirms
                aud_note = (
                    f"INMP441 acoustic context: {_r(snd_v, 1)} dBFS (uncalibrated"
                    + ("; CLIPPING DETECTED — saturated frame, low trust" if audio_clipping else "")
                    + f"; peak {_r(sdf_v, 0) or '—'} Hz, centroid {_r(scent_v, 0) or '—'} Hz)"
                )
                ev.append(ev_item(aud_note, "CONTEXT_DEPENDENT", "vibration_motion", signal="sound_dbfs", val_str=f"{_r(snd_v, 1)} dBFS", prov="LOW_QUALITY" if audio_clipping else snd_src, weight_mult=0.35 if audio_clipping else 0.60))
            miss = [] if online else ["Live current and RPM telemetry"]
            if mode == "PHYSICAL":
                miss.append("Shaft torque sensor or free-spin manual drag inspection (unmeasured on bench rig)")
            add_hyp(
                category="mechanical_resistance_demand",
                title="Increased mechanical resistance or shaft load demand",
                explanation="Elevated current paired with reduced shaft speed under normal bus voltage strongly suggests mechanical drag, binding, or higher driven load — not a confirmed bearing failure.",
                rationale="DC motor torque τ = K_t · I rises with current while opposing mechanical friction slows steady RPM.",
                ev_items=ev,
                missing_list=miss,
                next_evidence=["Manually inspect shaft coupling drag / rub with power off", "Run speed-step / coast-down test in simulator or compare free-run current"],
                limitations=["No shaft torque sensor is installed; motor current reflects combined mechanical drag and electrical winding losses."],
                sim_key="overload",
            )

            # Competing electrical demand explanation only when speed is NOT depressed by mechanical drag
            if (not low_rpm and high_cur) or mode == "SIMULATION":
                ev_el = [
                    ev_item(f"Elevated current ({_r(cur_v, 2) or 'flagged'} A) without mechanical drag speed deficit", "SUPPORTS", "electrical_demand", signal="current", val_str=f"{_r(cur_v, 2) or '—'} A", weight_mult=0.9),
                ]
                if not low_rpm and rpm_v is not None and setp_v is not None and rpm_v >= setp_v * 0.9:
                    ev_el.append(ev_item(f"Speed remains near target ({_r(rpm_v, 0)} rpm) despite elevated current", "SUPPORTS", "mechanical_speed", signal="rpm", val_str=f"{_r(rpm_v, 0)} rpm", weight_mult=0.85))
                add_hyp(
                    category="abnormal_electrical_demand",
                    title="Abnormal electrical demand (BTS7960 / winding draw)",
                    explanation="Sustained excess electrical draw could stem from BTS7960 driver heating, switching distortion, or commutator/winding anomaly rather than pure external shaft friction.",
                    rationale="Electrical drive inefficiencies raise INA219 bus current even under modest mechanical load.",
                    ev_items=ev_el,
                    missing_list=["No-load decoupled motor current baseline & BTS7960 IS current-sense pin comparison"],
                    next_evidence=["Measure motor current with mechanical load decoupled if safe", "Inspect motor brushes & BTS7960 heat sink"],
                    limitations=["Decoupled no-load current measurement is required to isolate electrical draw from mechanical load."],
                )

        # 2 / 3 / 4 Motion / Imbalance / Looseness / Alignment (explicitly honest on PHYSICAL!)
        if mot_high or bay_probs.get("imbalance", 0.0) >= 0.22 or bay_probs.get("looseness", 0.0) >= 0.22:
            o1_ok = vib_o1_v is not None and vib_o1_src in (M.MEASURED, M.DERIVED, M.SIMULATED)
            o2_val = vib_o2_v if (vib_o2_v is not None and vib_o2_src in (M.MEASURED, M.DERIVED, M.SIMULATED)) else 0.0
            o3_val = vib_o3_v if (vib_o3_v is not None and vib_o3_src in (M.MEASURED, M.DERIVED, M.SIMULATED)) else 0.0
            harm_sum = o2_val + o3_val
            o1_dom = bool(has_400hz_vib and o1_ok and vib_o1_v >= 0.08 and vib_o1_v > 1.2 * harm_sum)
            harm_dom = bool(has_400hz_vib and harm_sum >= 0.08 and (not o1_ok or harm_sum > 1.2 * vib_o1_v))

            if has_400hz_vib:
                ev_imb = [ev_item(f"400 Hz vibration RMS {_r(vib_rms_v, 4)} g" + (f" (peak {_r(vib_pk_v, 3)} g)" if vib_pk_v is not None else "") + (f" @ {_r(vib_f0_v, 1)} Hz" if vib_f0_v is not None else ""), "SUPPORTS", "vibration_motion", signal="vib_rms", val_str=f"{_r(vib_rms_v, 4)} g", prov=vib_rms_src, weight_mult=1.0 if o1_dom else (0.75 if harm_dom else 0.9))]
                if o1_ok:
                    ev_imb.append(ev_item(f"1x shaft-order vibration vib_o1 = {_r(vib_o1_v, 4)} g" + (" (dominant vs 2x+3x)" if o1_dom else ""), "SUPPORTS", "vibration_motion", signal="vib_o1", val_str=f"{_r(vib_o1_v, 4)} g", prov=vib_o1_src, weight_mult=1.0 if o1_dom else 0.80))
                ev_loos = [ev_item(f"400 Hz vibration RMS {_r(vib_rms_v, 4)} g" + (f" @ {_r(vib_f0_v, 1)} Hz" if vib_f0_v is not None else ""), "SUPPORTS", "vibration_motion", signal="vib_rms", val_str=f"{_r(vib_rms_v, 4)} g", prov=vib_rms_src, weight_mult=1.0 if harm_dom else (0.75 if o1_dom else 0.9))]
                if vib_o2_v is not None and vib_o2_src in (M.MEASURED, M.DERIVED, M.SIMULATED):
                    ev_loos.append(ev_item(f"2x shaft-order vibration vib_o2 = {_r(vib_o2_v, 4)} g" + (f", 3x vib_o3 = {_r(vib_o3_v, 4)} g" if vib_o3_v is not None else ""), "SUPPORTS", "vibration_motion", signal="vib_o2", val_str=f"{_r(vib_o2_v, 4)} g", prov=vib_o2_src, weight_mult=1.0 if harm_dom else 0.80))
                elif vib_o3_v is not None and vib_o3_src in (M.MEASURED, M.DERIVED, M.SIMULATED):
                    ev_loos.append(ev_item(f"3x shaft-order vibration vib_o3 = {_r(vib_o3_v, 4)} g", "SUPPORTS", "vibration_motion", signal="vib_o3", val_str=f"{_r(vib_o3_v, 4)} g", prov=vib_o3_src, weight_mult=1.0 if harm_dom else 0.80))
            else:
                ev_imb = [ev_item(f"Elevated motion ({mot_key}: {_r(mot_v, 4) or 'flagged'} g)", "SUPPORTS", "vibration_motion", signal=mot_key, val_str=f"{_r(mot_v, 4) or '—'} g", weight_mult=0.9)]
                ev_loos = [ev_item(f"Elevated motion variability ({mot_key}: {_r(mot_v, 4) or 'flagged'} g)", "SUPPORTS", "vibration_motion", signal=mot_key, val_str=f"{_r(mot_v, 4) or '—'} g", weight_mult=0.9)]

            phys_lim = (
                (
                    "Physical 400 Hz ADXL345 FIFO vibration spectrum (2–180 Hz) supplies dynamic RMS and 1x/2x/3x orders without shaft phase or bearing-fault ground truth; physical vibration thresholds remain uncalibrated."
                    if has_400hz_vib
                    else "Physical ADXL345 telemetry supplies total acceleration variability only (no FFT 1x/2x/3x vibration harmonics or shaft phase), so imbalance, mounting looseness, and coupling misalignment cannot be discriminated electronically."
                )
                if mode == "PHYSICAL"
                else "Simulator separates 1x vs 2x+3x speed scaling in T1 speed-step tests; real-motor discrimination requires real harmonic data."
            )
            add_hyp(
                category="mechanical_imbalance",
                title="Rotor or attached mass imbalance",
                explanation="Excess oscillatory motion at running speed may indicate rotor/hub mass imbalance.",
                rationale="Centrifugal imbalance force scales approximately with speed squared (ω²).",
                ev_items=ev_imb,
                missing_list=(
                    (["Cross-speed 1x scaling check & rotor physical balance inspection"] if has_400hz_vib else ["Speed-step 1x vs harmonic vibration spectrum (unavailable on physical rig)"])
                    if mode == "PHYSICAL" else ["T1 speed-step scaling check if not yet run"]
                ),
                next_evidence=["Inspect rotor disc/propeller/coupling symmetry visually", "Run simulated T1 speed-step test (Simulation only)" if mode == "SIMULATION" else "Observe 1x order vs RPM across stationary speeds"],
                limitations=[phys_lim],
                sim_key="imbalance",
            )
            add_hyp(
                category="mechanical_mounting_looseness",
                title="Mechanical mounting or fastener looseness",
                explanation="Rattling/variable chassis acceleration can arise from loose motor bracket bolts or fixture play.",
                rationale="Structural looseness generates impact harmonics less proportional to ω² than pure mass imbalance.",
                ev_items=ev_loos,
                missing_list=["Physical fastener torque check & mounting stiffness inspection"],
                next_evidence=["Check motor mount screws and bench rig clamps while powered off"],
                limitations=[phys_lim],
                sim_key="looseness",
            )
            if cur_v is not None and cur_v >= 2.0 and mot_high:
                ev_align = [ev_item(f"Coincident motion ({mot_key}: {_r(mot_v, 3)} g) and current ({_r(cur_v, 2)} A)", "SUPPORTS", "vibration_motion", signal=mot_key, val_str=f"{_r(mot_v, 3)} g", weight_mult=0.9)]
                if has_400hz_vib and vib_o2_v is not None and vib_o2_src in (M.MEASURED, M.DERIVED, M.SIMULATED):
                    ev_align.append(ev_item(f"2x harmonic component vib_o2 = {_r(vib_o2_v, 4)} g", "SUPPORTS", "vibration_motion", signal="vib_o2", val_str=f"{_r(vib_o2_v, 4)} g", prov=vib_o2_src, weight_mult=0.9))
                add_hyp(
                    category="coupling_alignment",
                    title="Shaft coupling or alignment mismatch",
                    explanation="Combined motion variability and elevated current can point to shaft/hub binding or angular misalignment.",
                    rationale="Misalignment adds cyclic radial reaction load, raising both frame vibration and average torque current.",
                    ev_items=ev_align,
                    missing_list=["Shaft concentricity / coupling inspection"],
                    next_evidence=["Inspect shaft collar alignment and free rotation by hand"],
                    limitations=[phys_lim],
                )

        # 8. Insufficient cooling or abnormal thermal behavior
        if temp_high or bay_probs.get("cooling_failure", 0.0) >= 0.22:
            ev_t = []
            if temp_v is not None and temp_v >= 46.0:
                ev_t.append(ev_item(f"Housing temperature {_r(temp_v, 1)} °C approaching/exceeding 50 °C warn band", "SUPPORTS", "thermal_state", signal="housing", val_str=f"{_r(temp_v, 1)} °C", weight_mult=1.1))
            if hr_v is not None and hr_v >= 1.5:
                ev_t.append(ev_item(f"Positive heating rate +{_r(hr_v, 2)} °C/min", "SUPPORTS", "thermal_state", signal="heating_rate", val_str=f"{_r(hr_v, 2)} °C/min", prov="DERIVED", weight_mult=0.95))
            if cur_v is not None and cur_v < 2.2:
                ev_t.append(ev_item(f"Electrical current modest ({_r(cur_v, 2)} A), favoring poor heat dissipation over excess Joule heating", "SUPPORTS", "electrical_demand", signal="current", val_str=f"{_r(cur_v, 2)} A", weight_mult=0.9))
            elif cur_v is not None and cur_v >= 2.8:
                ev_t.append(ev_item(f"High electrical current ({_r(cur_v, 2)} A) suggests Joule heating I²R drives part of temperature rise", "CONTEXT_DEPENDENT", "electrical_demand", signal="current", val_str=f"{_r(cur_v, 2)} A", weight_mult=0.8))
            for cue in temporal.get("cues") or []:
                if "heating" in cue.lower():
                    ev_t.append(ev_item(cue, "SUPPORTS", "temporal_sequence", signal="temporal", weight_mult=0.85))
            if any(w.get("signal") == "housing" for w in warns):
                ev_t.append(ev_item(f"Failure Prediction projects potential housing threshold crossing ({calib_note})", "CONTEXT_DEPENDENT", "thermal_state", signal="forecast", prov="PREDICTED", weight_mult=0.6))
            add_hyp(
                category="insufficient_cooling_thermal",
                title="Insufficient cooling or blocked airflow (thermal buildup)",
                explanation="Sustained housing temperature rise without proportionate electrical overcurrent supports reduced thermal dissipation/airflow.",
                rationale="Thermal steady state T_ss = T_base + I²R · R_th depends directly on thermal resistance R_th (cooling effectiveness).",
                ev_items=ev_t,
                missing_list=["Physical fan/airflow inspection"],
                next_evidence=["Verify fan/ventilation obstruction manually", "Watch the housing heating rate at constant load" + (" or run T3 thermal hold (Simulation)" if mode == "SIMULATION" else "")],
                limitations=[calib_note],
                sim_key="cooling_failure",
            )

        # 14. Unfamiliar operating condition
        if unfamiliar:
            ev_u = [ev_item(f"Operating point ({_r(rpm_v, 0) or '—'} rpm, {_r(duty_v, 0) or '—'}%) falls outside active healthy baseline coverage", "SUPPORTS", "sensor_health", signal="regime", weight_mult=1.1)]
            add_hyp(
                category="unfamiliar_operating_condition",
                title="Unfamiliar operating regime outside reference coverage",
                explanation="Apparent deviations may reflect an unmodeled speed/load operating regime rather than physical component failure.",
                rationale="Baseline detectors only cover speeds and loads present in the active healthy reference.",
                ev_items=ev_u,
                missing_list=["Verified healthy reference samples at current speed/duty bin"],
                next_evidence=["Check Healthy Reference status in Continuous Intelligence / Diagnostics", "Do not treat unreferenced regimes as proven motor faults"],
                limitations=["Reference gap prevents reliable statistical attribution at this setpoint."],
            )

        # 15. Multiple concurrent abnormalities (truly independent subsystems; coupled V->RPM droop alone stays single supply domain)
        indep_load = 1 if (high_cur or (low_rpm and not volt_anom)) else 0
        indep_supply = 1 if volt_anom else 0
        indep_thermal = 1 if temp_high else 0
        indep_motion = 1 if mot_high else 0
        active_domains = indep_load + indep_supply + indep_thermal + indep_motion
        if active_domains >= 2 or (active_domains >= 2 and len(anoms) >= 3):
            w_mc = 0.95 if active_domains >= 3 else 0.72
            ev_mc = [ev_item(f"{active_domains} independent physical/electrical subsystems show concurrent deviation ({len(anoms)} active anomaly findings)", "SUPPORTS", "temporal_sequence", signal="multi", weight_mult=w_mc)]
            if active_domains >= 3:
                if indep_load:
                    ev_mc.append(ev_item("Concurrent mechanical/current deviation present", "SUPPORTS", "mechanical_speed", signal="rpm", weight_mult=0.95))
                if indep_supply:
                    ev_mc.append(ev_item("Concurrent supply voltage deviation present", "SUPPORTS", "electrical_bus", signal="voltage", weight_mult=0.95))
                if indep_thermal:
                    ev_mc.append(ev_item("Concurrent thermal rise present", "SUPPORTS", "thermal_state", signal="housing", weight_mult=0.95))
                if indep_motion:
                    ev_mc.append(ev_item("Concurrent motion variability present", "SUPPORTS", "vibration_motion", signal=mot_key, weight_mult=0.90))
            add_hyp(
                category="multiple_concurrent_abnormalities",
                title="Multiple concurrent abnormalities interacting across subsystems",
                explanation="Observed electrical, thermal, and motion signals may reflect interacting disturbances rather than a single isolated fault.",
                rationale="Single-fault normalization assumes mutual exclusivity; multi-domain excursions violate single-cause assumptions.",
                ev_items=ev_mc,
                missing_list=["Targeted isolation across voltage stability, mechanical drag, and thermal dissipation"],
                next_evidence=["Compare temporal sequence onset order to see which deviation appeared first"],
                limitations=["Single-fault Bayesian probabilities in simulation are normalized to sum to 1 and do not natively represent simultaneous multi-fault combinations."],
            )

        # 16. Unknown / insufficient evidence (retained honestly whenever open ambiguity exists or nothing is active)
        uncorroborated_sound = bool((snd_anom or audio_clipping) and not (high_cur or low_rpm or volt_anom or temp_high or mot_high))
        if not cands or active_domains >= 1 or bool(open_incs) or not ref.get("comparable") or bool(bayes.get("ood")) or bool(bayes.get("conflict")) or uncorroborated_sound:
            ev_unk = []
            if not has_any_issue and not uncorroborated_sound:
                ev_unk.append(ev_item("All monitored primary channels sit within active checks; no confirmed fault trigger", "NEUTRAL", "sensor_health"))
            else:
                if uncorroborated_sound and snd_v is not None:
                    ev_unk.append(ev_item(
                        f"Uncorroborated INMP441 acoustic shift ({_r(snd_v, 1)} dBFS uncalibrated"
                        + ("; CLIPPING DETECTED" if audio_clipping else "")
                        + f", peak {_r(sdf_v, 0) or '—'} Hz, centroid {_r(scent_v, 0) or '—'} Hz) — insufficient without electrical/speed/vibration confirmation",
                        "CONTEXT_DEPENDENT",
                        "vibration_motion",
                        signal="sound_dbfs",
                        val_str=f"{_r(snd_v, 1)} dBFS",
                        prov="LOW_QUALITY" if audio_clipping else snd_src,
                        weight_mult=0.35 if audio_clipping else 0.45,
                    ))
                if mode == "PHYSICAL" and not ref.get("comparable") and has_any_issue:
                    ev_unk.append(ev_item("No calibrated physical healthy baseline exists for statistical attribution", "SUPPORTS", "sensor_health", signal="reference", weight_mult=0.9))
                if bayes.get("ood"):
                    ev_unk.append(ev_item("Simulation evidence flagged out-of-distribution (unlike any learned fault signature)", "SUPPORTS", "simulation_bayes", signal="ood", weight_mult=1.1))
                if bayes.get("conflict"):
                    ev_unk.append(ev_item("Simulation test evidence conflicted with prior anomaly-driven top hypothesis", "SUPPORTS", "simulation_bayes", signal="conflict", weight_mult=1.1))
            add_hyp(
                category="unknown_insufficient_evidence",
                title="Normal / No fault observed" if (not has_any_issue and not uncorroborated_sound) else "Unknown or insufficient discriminating evidence",
                explanation=(
                    "Live telemetry shows no active fault signature or incident; retain baseline passive monitoring."
                    if (not has_any_issue and not uncorroborated_sound)
                    else (
                        "Uncorroborated INMP441 acoustic level changes (uncalibrated dBFS) without electrical, speed, thermal, or vibration confirmation cannot identify a motor fault; retain passive monitoring."
                        if uncorroborated_sound and not cands
                        else "Available telemetry does not uniquely confirm a single fault mechanism; retain unresolved uncertainty until separating evidence is gathered."
                    )
                ),
                rationale="Honest diagnostic abstention prevents forcing unsubstantiated fault labels onto incomplete, ambient-noise, or out-of-distribution observations.",
                ev_items=ev_unk,
                missing_list=(["Independent physical baseline & physical fault validation dataset"] if mode == "PHYSICAL" else ["Separating test/observation beyond current signature"]),
                next_evidence=["Continue passive evidence collection or record operator inspection observations"],
                limitations=["Zero verified physical failure cases exist on disk."],
                is_unknown=True,
            )

        # Deterministic ranking by support_score descending (unknown keeps honest baseline spot when healthy)
        cands.sort(key=lambda h: (h["status"] == "INSUFFICIENT_EVIDENCE" and not online, -h["support_score"], h["category"]))
        for idx, h in enumerate(cands):
            h["rank"] = idx + 1
        return cands[:MAX_ACTIVE_HYPS]

    # ------------------------------------------------------------------ Interactive Visualizations (Graph + Matrix)
    def _build_knowledge_graph(
        self,
        mode: str,
        up: Dict[str, Any],
        hyps: List[Dict[str, Any]],
        temporal: Dict[str, Any],
        sim_cases: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Deterministic 5-column engineering DAG/network (fixed coordinates prevent random scatter on updates)."""
        nodes: List[Dict[str, Any]] = []
        edges: List[Dict[str, Any]] = []
        seen_n = set()
        seen_e = set()
        meas = up["meas"]
        vals = meas.get("values") or {}
        anoms = list((up["anom"] or {}).get("anomalies") or [])
        warns = [w for w in ((up["pred"] or {}).get("warnings") or []) if w.get("state") in ("newly_generated", "active", "increasing_concern", "decreasing_concern")]

        COL_X = {"col0": 90, "col1": 295, "col2": 520, "col3": 745, "col4": 965}
        col_y: Dict[str, int] = {k: 48 for k in COL_X}

        def add_node(nid: str, col: str, ntype: str, label: str, detail: str = "", extra: Optional[Dict[str, Any]] = None) -> None:
            if nid in seen_n:
                return
            seen_n.add(nid)
            y = col_y[col]
            col_y[col] += 66
            nodes.append({
                "id": nid,
                "type": ntype,
                "label": label[:42],
                "detail": detail,
                "x": COL_X[col],
                "y": y,
                "layer": col,
                **(extra or {}),
            })

        def add_edge(src: str, dst: str, etype: str, label: str = "", extra: Optional[Dict[str, Any]] = None) -> None:
            key = (src, dst, etype)
            if key in seen_e or src not in seen_n or dst not in seen_n:
                return
            seen_e.add(key)
            edges.append({
                "id": f"E-{len(edges) + 1:03d}",
                "source": src,
                "target": dst,
                "type": etype,
                "label": label or etype.replace("_", " "),
                **(extra or {}),
            })

        # Col 0: Observed anomalies & warnings
        for a in anoms[:4]:
            aid = f"anom:{a.get('id') or a.get('signature')}"
            add_node(aid, "col0", "observed_anomaly", a.get("title") or a.get("signature") or "Anomaly", a.get("summary") or "", {"severity": a.get("severity")})
        for w in warns[:2]:
            wid = f"warn:{w.get('id') or w.get('signal')}"
            add_node(wid, "col0", "warning", f"Warning: {w.get('signal')}", w.get("summary") or "", {"severity": w.get("severity")})
        if not anoms and not warns:
            add_node("obs:status", "col0", "observed_anomaly", "Telemetry check (normal/offline)", meas.get("reason") or "No active anomaly")

        # Col 1: Core sensor measurements & derived feature
        mot_k = M.motion_key(mode, vals)
        col1_sigs = ["current", "rpm", "voltage", "housing", mot_k, "power"]
        if (vals.get("sound_dbfs") or {}).get("value") is not None and (
            any("SOUND" in str(a.get("signature", "")) for a in anoms) or bool((up.get("audio_meta") or {}).get("clipping"))
        ):
            col1_sigs.append("sound_dbfs")
        for sk in col1_sigs:
            m = vals.get(sk) or {}
            if not m and sk != "rpm":
                continue
            v = m.get("value")
            src = str(m.get("source") or M.UNAVAILABLE)
            lbl = f"{M.LABELS.get(sk, (sk, ''))[0]}: {M.num(v) if _fin(v) else src} {M.UNITS_OK.get(sk, '')}".strip()
            ntype = "derived_feature" if sk in ("power", "vib_rms") else ("missing_evidence" if src == M.UNAVAILABLE else "sensor_measurement")
            add_node(f"sig:{sk}", "col1", ntype, lbl, f"source={src}", {"signal": sk, "provenance": src})
        if "sig:current" in seen_n and "sig:power" in seen_n:
            add_edge("sig:current", "sig:power", "derived_from", "V × I input (non-independent)")
        if "sig:voltage" in seen_n and "sig:power" in seen_n:
            add_edge("sig:voltage", "sig:power", "derived_from", "V × I input (non-independent)")

        # Temporal precedence edge
        onsets = temporal.get("onsets") or []
        if len(onsets) >= 2:
            ev0, ev1 = onsets[0]["event"], onsets[1]["event"]
            map_sig = {"voltage_deviation": "sig:voltage", "current_surge": "sig:current", "speed_drop": "sig:rpm", "thermal_rise": "sig:housing", "rpm_dropout": "sig:rpm"}
            if map_sig.get(ev0) in seen_n and map_sig.get(ev1) in seen_n and map_sig[ev0] != map_sig[ev1]:
                add_edge(map_sig[ev0], map_sig[ev1], "observed_before", f"preceded by {onsets[1]['t'] - onsets[0]['t']:.1f}s")

        # Link anomalies to related measurement signals
        for a in anoms[:4]:
            aid = f"anom:{a.get('id') or a.get('signature')}"
            txt = f"{a.get('signature', '')} {a.get('title', '')}".lower()
            for sk in ("current", "rpm", "voltage", "housing", mot_k):
                if (sk in txt or (sk == "housing" and "temp" in txt) or (sk == mot_k and "vib" in txt)) and f"sig:{sk}" in seen_n:
                    add_edge(f"sig:{sk}", aid, "depends_on", "measured basis")

        # Col 3: Competing Hypotheses + Col 2: Supporting / Contradicting / Missing Evidence + Col 4: Methods / History
        for h in hyps[:6]:
            hid = h["hypothesis_id"]
            add_node(hid, "col3", "candidate_hypothesis", h["title"], h["explanation"], {
                "hypothesis_id": hid,
                "category": h["category"],
                "status": h["status"],
                "support_score": h["support_score"],
                "qualitative_support": h["qualitative_support"],
            })
            for e in (h.get("supporting_evidence") or [])[:2]:
                eid = f"ev:{_sig_digest(e['summary'])}"
                add_node(eid, "col2", "supporting_evidence", e["summary"], e["evidence_group"], {"hypothesis_id": hid, "provenance": e.get("provenance")})
                add_edge(eid, hid, "supports", "supports", {"hypothesis_id": hid})
                if e.get("signal") and f"sig:{e['signal']}" in seen_n:
                    add_edge(f"sig:{e['signal']}", eid, "derived_from", "signal")
            for e in (h.get("contradicting_evidence") or [])[:2]:
                eid = f"con:{_sig_digest(e['summary'])}"
                add_node(eid, "col2", "contradicting_evidence", e["summary"], e["evidence_group"], {"hypothesis_id": hid})
                add_edge(eid, hid, "contradicts", "contradicts", {"hypothesis_id": hid})
                if e.get("signal") and f"sig:{e['signal']}" in seen_n:
                    add_edge(f"sig:{e['signal']}", eid, "derived_from", "signal")
            for m_txt in (h.get("missing_evidence") or [])[:1]:
                mid = f"miss:{_sig_digest(m_txt)}"
                add_node(mid, "col2", "missing_evidence", f"Missing: {m_txt}", m_txt, {"hypothesis_id": hid})
                add_edge(hid, mid, "requires_evidence", "needs evidence", {"hypothesis_id": hid})
            for nxt in (h.get("suggested_diagnostic_evidence") or [])[:1]:
                nid_m = f"meth:{_sig_digest(nxt)}"
                add_node(nid_m, "col4", "suggested_method", nxt, h["method_used"], {"hypothesis_id": hid})
                add_edge(nid_m, hid, "experiment_evaluates" if "T1" in nxt or "T3" in nxt or "sim" in nxt.lower() else "may_explain", "evaluates", {"hypothesis_id": hid})

        for c in (sim_cases.get("cases") or [])[:2]:
            cid = f"case:{c['case_id']}"
            add_node(cid, "col4", "historical_case", f"Case {c['case_id']} ({c['similarity_score']})", c["previous_conclusion"], {"provenance": c["provenance"]})
            if hyps:
                add_edge(cid, hyps[0]["hypothesis_id"], "previously_associated_with", f"sim {c['similarity_score']}")

        max_y = max(col_y.values(), default=280) + 28
        return {
            "width": 1120,
            "height": max(320, max_y),
            "nodes": nodes,
            "edges": edges,
            "legend": [
                {"type": "observed_anomaly", "label": "Observed Anomaly / Warning"},
                {"type": "sensor_measurement", "label": "Measured / Derived Signal"},
                {"type": "supporting_evidence", "label": "Supporting Evidence"},
                {"type": "contradicting_evidence", "label": "Contradicting Evidence"},
                {"type": "missing_evidence", "label": "Missing Evidence (not contradiction)"},
                {"type": "candidate_hypothesis", "label": "Candidate Fault Hypothesis"},
                {"type": "suggested_method", "label": "Next Evidence / History"},
            ],
            "note": "Stable deterministic network distinguishing engineering relationships and missing checks from observed evidence (no unverified causal arrows).",
        }

    def _build_evidence_matrix(self, mode: str, up: Dict[str, Any], hyps: List[Dict[str, Any]], st: _ModeInvStore) -> Dict[str, Any]:
        """Rows = competing hypotheses, Columns = evidence channels, Values in [-1, +1] (None = unavailable/missing)."""
        cols = list(EVIDENCE_COLUMNS)
        rows = [h["title"][:34] for h in hyps[:7]]
        row_ids = [h["hypothesis_id"] for h in hyps[:7]]
        values: List[List[Optional[float]]] = []
        cell_notes: List[List[str]] = []
        cell_states: List[List[str]] = []
        vals = (up["meas"] or {}).get("values") or {}

        col_sig = {
            "Current": "current",
            "RPM": "rpm",
            "Voltage": "voltage",
            "Temp": "housing",
            "Motion": M.motion_key(mode, vals),
        }

        for h in hyps[:7]:
            r_vals: List[Optional[float]] = []
            r_notes: List[str] = []
            r_states: List[str] = []
            sup_sigs = {e.get("signal"): e for e in (h.get("supporting_evidence") or [])}
            con_sigs = {e.get("signal"): e for e in (h.get("contradicting_evidence") or [])}
            neu_sigs = {e.get("signal"): e for e in (h.get("context_and_neutral_evidence") or [])}
            for col in cols:
                sk = col_sig.get(col)
                if col == "Quality":
                    q_v = {"high": 1.0, "limited": 0.4, "unavailable": -0.5}.get(h["evidence_quality"], 0.0)
                    r_vals.append(q_v)
                    r_states.append("SUPPORTS" if q_v > 0.5 else ("LOW_QUALITY" if q_v >= 0 else "UNAVAILABLE"))
                    r_notes.append(f"Telemetry quality: {h['evidence_quality']}")
                elif col == "History":
                    if h["related_historical_cases"]:
                        r_vals.append(0.45)
                        r_states.append("CONTEXT_DEPENDENT")
                        r_notes.append(f"Similar cases: {', '.join(h['related_historical_cases'])}")
                    else:
                        r_vals.append(None)
                        r_states.append("UNAVAILABLE")
                        r_notes.append("No compatible historical case overlap >= 3 features")
                elif col == "Operator":
                    if "operator" in sup_sigs:
                        r_vals.append(0.8)
                        r_states.append("SUPPORTS")
                        r_notes.append(sup_sigs["operator"]["summary"])
                    else:
                        r_vals.append(None)
                        r_states.append("MISSING")
                        r_notes.append("No operator inspection recorded for this hypothesis")
                elif col == "Temporal":
                    if "temporal" in sup_sigs:
                        r_vals.append(0.7)
                        r_states.append("SUPPORTS")
                        r_notes.append(sup_sigs["temporal"]["summary"])
                    else:
                        r_vals.append(0.0)
                        r_states.append("NEUTRAL")
                        r_notes.append("No decisive temporal precedence cue")
                elif sk and (vals.get(sk) or {}).get("source") in (None, M.UNAVAILABLE, M.STALE):
                    r_vals.append(None)
                    src_l = (vals.get(sk) or {}).get("source") or M.UNAVAILABLE
                    r_states.append("UNAVAILABLE" if src_l == M.UNAVAILABLE else "LOW_QUALITY")
                    r_notes.append(f"{sk} signal {src_l.lower()} (never treated as contradiction)")
                elif sk and sk in con_sigs:
                    r_vals.append(-0.85)
                    r_states.append("CONTRADICTS")
                    r_notes.append(con_sigs[sk]["summary"])
                elif sk and sk in sup_sigs:
                    ev = sup_sigs[sk]
                    sc = 0.85 if ev["relation"] == "SUPPORTS" else 0.45
                    r_vals.append(sc)
                    r_states.append(ev["relation"])
                    r_notes.append(ev["summary"])
                elif sk and sk in neu_sigs:
                    r_vals.append(0.1)
                    r_states.append("NEUTRAL")
                    r_notes.append(neu_sigs[sk]["summary"])
                else:
                    r_vals.append(0.0)
                    r_states.append("NEUTRAL")
                    r_notes.append("Neutral / non-discriminating for this hypothesis")
            values.append(r_vals)
            cell_notes.append(r_notes)
            cell_states.append(r_states)

        return {
            "rows": rows,
            "row_ids": row_ids,
            "columns": cols,
            "values": values,
            "cell_notes": cell_notes,
            "cell_states": cell_states,
            "domain": [-1.0, 1.0],
            "scale_note": "Signed support matrix [-1.0 contradicts, 0 neutral, +1.0 supports]; '—' denotes unavailable/missing evidence (never treated as contradiction).",
        }

    # ------------------------------------------------------------------ Methods & Next-Evidence Discrimination
    def _discrimination_plan(self, mode: str, hyps: List[Dict[str, Any]], up: Dict[str, Any]) -> List[Dict[str, Any]]:
        if len(hyps) < 2:
            return []
        h1, h2 = hyps[0], hyps[1]
        pair_cats = {h1["category"], h2["category"]}
        recs: List[Dict[str, Any]] = []

        if "power_supply_instability" in pair_cats or "mechanical_resistance_demand" in pair_cats or "abnormal_electrical_demand" in pair_cats:
            recs.append({
                "action": "Inspect bus voltage vs terminal load & free-spin current",
                "separates": [h1["title"], h2["title"]],
                "rationale": "Constant nominal bus voltage with elevated current points toward mechanical drag or winding draw rather than external supply sag; decoupling shaft load separates mechanical drag from electrical draw.",
                "safety": "Passive measurement / unpowered hand inspection only",
                "expected_info_gain_nats": None,
            })
        if "rpm_sensor_issue" in pair_cats:
            recs.append({
                "action": "Verify physical rotor rotation vs Hall pulse integrity",
                "separates": [h1["title"], h2["title"]],
                "rationale": "Visual rotor check / Hall magnet gap inspection cleanly separates a missing pulse wire from a jammed rotor.",
                "safety": "Visual / unpowered gap check",
                "expected_info_gain_nats": None,
            })
        if mode == "SIMULATION":
            try:
                from torqva.analysis import workbench as wb
                o = getattr(getattr(self.diag, "service", None), "orch", None)
                if o is not None:
                    pl = wb.plan(o, info_gain_memo(o.dm), o.hm)
                    nt = pl.get("recommended_test")
                    if nt and nt.get("test"):
                        recs.insert(0, {
                            "action": f"Run simulated {nt['test']} test on simulator copy",
                            "separates": [h1["title"], h2["title"]],
                            "rationale": pl.get("sufficiency", {}).get("reason") or "Maximizes expected posterior entropy reduction across learned simulation models.",
                            "safety": "Runs strictly on copied simulated motor (SIMULATION ONLY)",
                            "expected_info_gain_nats": nt.get("expected_info_gain_nats"),
                            "test_id": nt.get("test"),
                        })
            except Exception:  # noqa: BLE001
                pass
        if not recs:
            recs.append({
                "action": (h1.get("suggested_diagnostic_evidence") or ["Collect additional steady observations"])[0],
                "separates": [h1["title"], h2["title"]],
                "rationale": f"Reduces missing evidence overlap ({', '.join((h1.get('missing_evidence') or [])[:2]) or 'domain inspection'}).",
                "safety": "Passive monitoring / operator inspection only",
                "expected_info_gain_nats": None,
            })
        return recs[:4]

    def _method_catalog(self, mode: str, up: Dict[str, Any], bayes: Dict[str, Any]) -> List[Dict[str, Any]]:
        online = bool((up["meas"] or {}).get("handshake") and (up["meas"] or {}).get("telemetry_fresh")) if mode == "PHYSICAL" else bool((up["meas"] or {}).get("running"))
        has_corr = bool(((up["anom"] or {}).get("correlation") or {}).get("available"))
        has_ref = bool(((up["anom"] or {}).get("reference") or {}).get("comparable"))
        return [
            {
                "method_id": "engineering_rules",
                "name": "Engineering domain rule reasoning",
                "purpose": "Maps observed electrical, speed, thermal, and sensor states to physically plausible hypotheses.",
                "required_evidence": ["Any live or recent channel / firmware state"],
                "applicable": True,
                "status": "ACTIVE",
                "output": "Triggered candidate categories with physical rationale",
                "limitations": "Rule consistency cannot independently prove root cause.",
                "cost": "Minimal (< 1 ms)",
            },
            {
                "method_id": "multisensor_dependency",
                "name": "Dependency-aware multisensor evaluation",
                "purpose": "Prevents derived channels (power = V × I) and correlated signals from triple-counting as independent proof.",
                "required_evidence": ["Telemetry channel metadata & provenance"],
                "applicable": online,
                "status": "ACTIVE" if online else "WAITING_TELEMETRY",
                "output": "Independent supporting & contradicting evidence groups",
                "limitations": "Missing sensors remain neutral/unavailable, never contradicted.",
                "cost": "Minimal (< 1 ms)",
            },
            {
                "method_id": "temporal_precedence",
                "name": "Temporal onset & precedence check",
                "purpose": "Evaluates whether supply sag or current surge preceded speed droop or temperature rise.",
                "required_evidence": [">= 6 historical window timestamps"],
                "applicable": online,
                "status": "ACTIVE" if online else "WAITING_TELEMETRY",
                "output": "Ordered onset timeline and precedence cues",
                "limitations": "Temporal precedence does not independently establish causation.",
                "cost": "Low (< 2 ms)",
            },
            {
                "method_id": "correlation_evidence",
                "name": "Page 2 cross-signal correlation",
                "purpose": "Reuses Page 2 Pearson pairwise signal correlation (association only).",
                "required_evidence": [">= 6 aligned samples"],
                "applicable": has_corr,
                "status": "ACTIVE" if has_corr else "INSUFFICIENT_SAMPLES",
                "output": "Signal coupling context",
                "limitations": "Association is not causation.",
                "cost": "Reused (0 extra compute)",
            },
            {
                "method_id": "healthy_reference",
                "name": "Healthy-reference comparability check",
                "purpose": "Checks whether observations match a validated healthy baseline for this speed/regime.",
                "required_evidence": ["Active comparable healthy reference"],
                "applicable": has_ref,
                "status": "ACTIVE" if has_ref else "REFERENCE_UNAVAILABLE",
                "output": "In-regime vs unfamiliar-operating-point classification",
                "limitations": "Zero verified physical healthy references active unless calibrated in Page 7." if mode == "PHYSICAL" else "Simulation reference only.",
                "cost": "Reused",
            },
            {
                "method_id": "bayesian_sim",
                "name": "Simulation Bayesian likelihood update",
                "purpose": "Computes calibrated simulation class posteriors, OOD, conflict, and entropy across learned simulator fault styles.",
                "required_evidence": ["SIMULATION mode + active orchestrator model"],
                "applicable": mode == "SIMULATION" and bayes.get("available", False),
                "status": ("ACTIVE (SIM ONLY)" if (mode == "SIMULATION" and bayes.get("available")) else "UNAVAILABLE_PHYSICAL"),
                "output": "Simulation posterior ranking & relative log-likelihoods",
                "limitations": "Strictly invalid for real physical hardware until real labelled fault priors exist.",
                "cost": "Low (< 3 ms)",
            },
            {
                "method_id": "historical_similarity",
                "name": "Historical incident & session similarity",
                "purpose": "Compares normalized feature vectors against compatible same-mode sessions & incidents.",
                "required_evidence": [">= 3 overlapping normalized signals"],
                "applicable": True,
                "status": "ACTIVE",
                "output": "Top similar historical sessions/incidents with provenance",
                "limitations": "Feature proximity is not fault probability; 0 verified physical recordings exist.",
                "cost": "Low (< 5 ms)",
            },
            {
                "method_id": "sim_diagnostic_experiment",
                "name": "Simulation active test sequences (T1/T3/T4/profile/adaptive)",
                "purpose": "Runs controlled speed-step, thermal-hold, or coast-down tests on an isolated simulator copy.",
                "required_evidence": ["SIMULATION mode running motor"],
                "applicable": mode == "SIMULATION" and online,
                "status": "AVAILABLE (SIM ONLY)" if (mode == "SIMULATION" and online) else "DISABLED_IN_PHYSICAL",
                "output": "Measured test signature update & posterior revision",
                "limitations": "Never executes commands on physical hardware.",
                "cost": "Moderate (~50–400 ms on simulator copy)",
            },
        ]

    @staticmethod
    def _slim_revision(r: Dict[str, Any]) -> Dict[str, Any]:
        """Keep revision metadata & changes for state() without repeating full hypothesis snapshots."""
        return {
            "revision_id": r.get("revision_id"),
            "investigation_id": r.get("investigation_id"),
            "incident_id": r.get("incident_id"),
            "at": r.get("at"),
            "trigger": r.get("trigger"),
            "changes": r.get("changes") or [],
            "initial_leading": r.get("initial_leading"),
            "current_leading": r.get("current_leading"),
            "current_status": r.get("current_status"),
        }

    # ------------------------------------------------------------------ Public Evaluation & Passive Observe
    def state(self, mode: str, *, incident_id: Optional[str] = None) -> Dict[str, Any]:
        return self.evaluate(mode, incident_id=incident_id, force=False)

    def refresh(self, mode: str, *, incident_id: Optional[str] = None, method: Optional[str] = None, objective: str = "") -> Dict[str, Any]:
        mode = self._mode(mode)
        with self._mu:
            st = self._modes[mode]
            if method or objective:
                self._add_event(
                    st, mode, "investigation_manual",
                    f"Manual investigation triggered ({method or 'auto'})" + (f": {objective[:90]}" if objective else ""),
                    inv_id=(st.active_inv or {}).get("investigation_id"),
                    incident_id=incident_id,
                    actor="operator",
                )
            return self.evaluate(mode, incident_id=incident_id, force=True, selected_method=method, objective=objective)

    def evaluate(
        self,
        mode: str,
        *,
        incident_id: Optional[str] = None,
        force: bool = False,
        selected_method: Optional[str] = None,
        objective: str = "",
    ) -> Dict[str, Any]:
        mode = self._mode(mode)
        up = self._read_upstream(mode)  # slow upstream reads happen before the engine lock so concurrent requests do not queue behind them
        with self._mu:
            st = self._modes[mode]
            now = self.wall()
            meas = up["meas"]
            anom = up["anom"]
            pred = up["pred"]
            rec = up["rec"]
            open_incs = up["open_incs"]
            vals = meas.get("values") or {}
            online = bool(meas.get("handshake") and meas.get("telemetry_fresh") and vals) if mode == "PHYSICAL" else bool(meas.get("running") and meas.get("sim_t") is not None)
            stamp = meas.get("analysis_stamp", meas.get("last_rx_unix")) if mode == "PHYSICAL" else meas.get("sim_t")
            sess_now = self._session_id(mode)

            # Isolate simulation session switches cleanly
            if mode == "SIMULATION" and sess_now and st.last_session_id and sess_now != st.last_session_id:
                st.active_hyps.clear()
                st.active_inv = None
                st.last_digest = None
                st.cache_key = None
            st.last_session_id = sess_now

            inc_target = incident_id or (open_incs[0]["id"] if open_incs else (rec.get("investigation_context") or {}).get("incident_id"))
            cache_key = (mode, online, stamp, sess_now, inc_target, len(st.observations), len(st.experiments), st.selected_hypothesis_id)
            if not force and st.cache_key == cache_key and st.cache_value is not None:
                return st.cache_value.thaw()

            sq = (anom or {}).get("sensor_quality") or {}
            miss_norm = sorted(x["signal"] if isinstance(x, dict) else str(x) for x in (sq.get("unavailable") or sq.get("missing_signals") or []))
            stale_norm = sorted(x["signal"] if isinstance(x, dict) else str(x) for x in (sq.get("stale") or sq.get("stale_signals") or []))

            # Check coarse discretized telemetry flags for digest (never rebuild on sub-noise jitter!)
            cur_v = (vals.get("current") or {}).get("value")
            volt_v = (vals.get("voltage") or {}).get("value")
            temp_v = (vals.get("housing") or {}).get("value")
            rpm_v = (vals.get("rpm") or {}).get("value")
            mot_k_dig = M.motion_key(mode, vals)
            mot_v_dig = (vals.get(mot_k_dig) or {}).get("value")
            audio_meta = up.get("audio_meta") or {}
            audio_clip = bool(audio_meta.get("clipping"))
            bayes = self._sim_bayesian_snapshot(mode)

            rows = self._window_rows(mode, meas)
            v_min_ev, v_max_ev, _ = M.resolve_voltage_bounds(meas=meas, history=rows)
            pwm_sat_ev = bool((vals.get("duty") or {}).get("pwm_saturated") or (meas.get("command_status") or {}).get("pwm_saturated"))
            vprof_ev = (vals.get("voltage") or {}).get("supply_profile")

            digest_obj = {
                "online": online,
                "sess": sess_now,
                "inc": [(i["id"], i["state"], i["severity"], i.get("condition_active")) for i in open_incs[:3]],
                "anom": [(a.get("signature"), a.get("severity"), a.get("lifecycle")) for a in ((anom or {}).get("anomalies") or [])[:6]],
                "warn": [(w.get("signature"), w.get("state")) for w in ((pred or {}).get("warnings") or [])[:4]],
                "miss": miss_norm,
                "stale": stale_norm,
                "obs_n": len(st.observations),
                "exp_n": len(st.experiments),
                "bayes_top": bayes.get("top") if bayes.get("available") else None,
                "cur_band": round(float(cur_v) * 2) / 2 if _fin(cur_v) else None,
                "volt_bad": bool(_fin(volt_v) and (volt_v < v_min_ev or volt_v > v_max_ev)),
                "temp_band": round(float(temp_v) / 2) * 2 if _fin(temp_v) else None,
                "rpm_zero": bool(_fin(rpm_v) and rpm_v < 80.0),
                "mot_band": (mot_k_dig, round(float(mot_v_dig) * 10) / 10 if _fin(mot_v_dig) else None),
                "audio_clip": audio_clip,
                "pwm_sat": pwm_sat_ev,
                "vprof": vprof_ev,
            }
            digest = _sig_digest(digest_obj)

            need_recompute = (
                force
                or not st.active_hyps
                or st.last_digest != digest
                or (now - st.last_eval_wall) >= MIN_REFRESH_GAP_S
            )

            temporal = self._temporal_analysis(rows, mode, v_min=v_min_ev, v_max=v_max_ev)
            if need_recompute or st._last_similar_cache is None:
                sim_cases = self.similar_cases(mode, target_incident_id=inc_target)
            else:
                sim_cases = clone(st._last_similar_cache[2])

            state_dirty = False
            if need_recompute:
                prev_digest = st.last_digest
                prev_map = {h["category"]: clone(h) for h in st.active_hyps}
                hyps = self._build_hypotheses(mode, st, up, temporal, bayes, sim_cases)
                st.last_eval_wall = now

                # Check meaningful hypothesis change -> record immutable revision & snapshot
                lead = hyps[0] if hyps else None
                inv_id = (st.active_inv or {}).get("investigation_id")
                is_new_inv = st.active_inv is None or st.active_inv.get("incident_id") != inc_target or st.active_inv.get("session_id") != sess_now
                if is_new_inv:
                    st.inv_seq += 1
                    inv_id = f"INV-{mode[:3]}-{st.inv_seq:04d}"
                    st.active_inv = {
                        "investigation_id": inv_id,
                        "incident_id": inc_target,
                        "device_id": meas.get("device_id") if mode == "PHYSICAL" else "SIMULATOR",
                        "session_id": sess_now,
                        "mode": mode,
                        "created_at": now,
                        "updated_at": now,
                        "initial_leading_category": lead["category"] if lead else None,
                        "initial_leading_title": lead["title"] if lead else None,
                        "initial_status": lead["status"] if lead else None,
                        "leading_category": lead["category"] if lead else None,
                        "leading_title": lead["title"] if lead else None,
                        "revision_count": 0,
                    }
                    self._add_event(st, mode, "investigation_created", f"Investigation {inv_id} initialized ({len(hyps)} competing hypothesis(es))", inv_id=inv_id, incident_id=inc_target)

                # Detect status/leader delta for Hypothesis Revision History
                changed_msgs: List[str] = []
                for h in hyps:
                    p = prev_map.get(h["category"])
                    if p is None and prev_map:
                        changed_msgs.append(f"+ {h['title']}: added ({h['status']}, score {h['support_score']})")
                    elif p is not None and p.get("status") != h["status"]:
                        changed_msgs.append(f"{h['title']}: {p.get('status')} → {h['status']} (score {p.get('support_score')} → {h['support_score']})")
                for old_cat, old_h in prev_map.items():
                    if all(h["category"] != old_cat for h in hyps):
                        changed_msgs.append(f"- {old_h['title']}: superseded (condition no longer active)")

                if changed_msgs or (prev_digest != digest and prev_digest is not None):
                    st.rev_seq += 1
                    rev_id = f"REV-{mode[:3]}-{st.rev_seq:04d}"
                    rev_rec = {
                        "revision_id": rev_id,
                        "investigation_id": inv_id,
                        "incident_id": inc_target,
                        "at": now,
                        "trigger": objective or selected_method or "evidence_update",
                        "changes": changed_msgs or [f"Updated evidence evaluation ({lead['title'] if lead else 'none'}: {lead['qualitative_support'] if lead else '—'})"],
                        "initial_leading": st.active_inv.get("initial_leading_title") if st.active_inv else None,
                        "current_leading": lead["title"] if lead else None,
                        "current_status": lead["status"] if lead else None,
                        "hypothesis_snapshot": [
                            {"hypothesis_id": h["hypothesis_id"], "category": h["category"], "title": h["title"], "status": h["status"], "support_score": h["support_score"], "qualitative_support": h["qualitative_support"]}
                            for h in hyps[:6]
                        ],
                    }
                    st.revisions.append(rev_rec)
                    del st.revisions[:-MAX_REVISIONS]
                    if st.active_inv:
                        st.active_inv["updated_at"] = now
                        st.active_inv["leading_category"] = lead["category"] if lead else None
                        st.active_inv["leading_title"] = lead["title"] if lead else None
                        st.active_inv["revision_count"] = int(st.active_inv.get("revision_count") or 0) + 1
                        self._upsert_inv_history(st, st.active_inv)
                    if changed_msgs:
                        self._add_event(st, mode, "hypothesis_revised", "; ".join(changed_msgs[:2]), inv_id=inv_id, hyp_id=lead["hypothesis_id"] if lead else None, incident_id=inc_target)

                st.active_hyps = hyps
                st.last_digest = digest
                state_dirty = bool(is_new_inv or changed_msgs or prev_digest != digest)
                if state_dirty:
                    if st.active_inv:
                        self._upsert_inv_history(st, st.active_inv)
                    self._flush()
            else:
                hyps = st.active_hyps

            sel = next((h for h in hyps if h["hypothesis_id"] == st.selected_hypothesis_id), hyps[0] if hyps else None)
            if sel and st.selected_hypothesis_id != sel["hypothesis_id"]:
                st.selected_hypothesis_id = sel["hypothesis_id"]

            lead = hyps[0] if hyps else None
            disc = self._discrimination_plan(mode, hyps, up)
            methods = self._method_catalog(mode, up, bayes)
            graph = self._build_knowledge_graph(mode, up, hyps, temporal, sim_cases)
            matrix = self._build_evidence_matrix(mode, up, hyps, st)

            # Multi-label concurrent fault summary (distinguishing independent coexisting subsystems)
            coexisting = [
                {
                    "hypothesis_id": h["hypothesis_id"],
                    "category": h["category"],
                    "title": h["title"],
                    "status": h["status"],
                    "support_score": h["support_score"],
                    "independent_evidence_groups": h["independent_evidence_groups"],
                }
                for h in hyps
                if h["category"] not in ("unknown_insufficient_evidence", "multiple_concurrent_abnormalities")
                and h["status"] in ("SUPPORTED", "STRONGLY_SUPPORTED", "CONFIRMED")
            ]
            has_multi = any(h["category"] == "multiple_concurrent_abnormalities" for h in hyps) or len(coexisting) >= 2
            concurrent_summary = {
                "multi_label_applicable": bool(has_multi),
                "coexisting_count": len(coexisting),
                "coexisting_causes": coexisting[:5],
                "single_fault_exclusivity_holds": not has_multi,
                "note": (
                    f"{len(coexisting)} independently supported cause(s) across separate physical/sensor/electrical/thermal domains; single-fault mutual exclusivity does not apply."
                    if has_multi
                    else "Single isolated mechanism or insufficient multi-domain excursion."
                ),
            }

            # Plain-language situation summary (ground-truth anchored, no C-ids)
            competing_count = len([h for h in hyps if h["category"] != "unknown_insufficient_evidence"])
            op_class = up.get("op_class") or (anom or {}).get("operating_classification") or classify_operating_severity(
                rpm=(vals.get("rpm") or {}).get("value"),
                requested_rpm=(meas.get("command_status") or {}).get("requested_rpm"),
                pwm_saturated=bool((meas.get("command_status") or {}).get("pwm_saturated")),
                online=online,
            )
            overall = self._overall_status(mode, online, hyps, lead, bayes, miss_norm, op_class, stale_norm=stale_norm)
            summary = self._plain_summary(mode, online, lead, hyps, disc, miss_norm, rec)

            handover_snap = self.page6_handover(
                mode,
                freeze=bool(state_dirty or not st.handover_snapshots),
                _internal_precomputed=(st.active_inv, lead, inc_target, rec),
            )

            payload = {
                "mode": mode,
                "generated_at": now,
                "online": online,
                "device_id": meas.get("device_id") if mode == "PHYSICAL" else "SIMULATOR",
                "session_id": sess_now,
                "investigation_id": (st.active_inv or {}).get("investigation_id"),
                "incident_id": inc_target,
                "operating_envelope": operating_envelope_dict(),
                "operating_classification": op_class,
                "overall": overall,
                "summary": summary,
                "selected_hypothesis_id": sel["hypothesis_id"] if sel else None,
                "selected_hypothesis": sel,
                "hypotheses": hyps,
                "concurrent_fault_analysis": concurrent_summary,
                "competing_count": competing_count,
                "knowledge_graph": graph,
                "evidence_matrix": matrix,
                "temporal_analysis": temporal,
                "bayesian_inference": bayes,
                "next_evidence_plan": disc,
                "methods": methods,
                "similar_cases": sim_cases,
                "revisions": [self._slim_revision(r) for r in reversed(st.revisions[-15:])],
                "initial_vs_current": (
                    {
                        "initial_leading": (st.active_inv or {}).get("initial_leading_title"),
                        "initial_status": (st.active_inv or {}).get("initial_status"),
                        "current_leading": lead["title"] if lead else None,
                        "current_status": lead["status"] if lead else None,
                        "revision_count": (st.active_inv or {}).get("revision_count", 0),
                    }
                    if st.active_inv
                    else None
                ),
                "observations": list(reversed(st.observations[-20:])),
                "experiments": list(reversed(st.experiments[-12:])),
                "timeline": st.events[-30:],
                "history_investigations": list(reversed(st.history_invs[-12:])),
                "sensor_quality": {
                    **sq,
                    "missing_signals": miss_norm,
                    "stale_signals": stale_norm,
                    "degraded": list(sq.get("degraded") or []),
                    "vib_overruns": int(sq.get("vib_overruns") or ((meas.get("vib") or {}).get("overruns") or 0)),
                    "essential_ok": bool(sq.get("essential_ok", True)),
                    "motion_signal": mot_k_dig,
                    "audio_clipping": audio_clip,
                    "audio_calibration": "UNCALIBRATED_DBFS" if (vals.get("sound_dbfs") or {}).get("value") is not None else None,
                },
                "edge_digest": self._edge_digest(mode),
                "calibration_readiness": self._calibration_readiness(mode, bayes),
                "page4_handover": rec.get("investigation_context") or {},
                "page6_handover": handover_snap,
                "engine_meta": {
                    "version": ENGINE_VERSION,
                    "page4_contract": CONTRACT_PAGE4_IN,
                    "page6_contract": CONTRACT_PAGE6_OUT,
                    "probability_calibrated": bool(mode == "SIMULATION" and bayes.get("available") and bayes.get("probability_calibrated")),
                    "physical_autonomy_enabled": False,
                    "overall_confidence_fabricated": False,
                    "calibration_readiness": self._calibration_readiness(mode, bayes),
                },
            }
            st.cache_key = cache_key
            st.cache_value = Frozen(payload)
            return payload

    def _calibration_readiness(self, mode: str, bayes: Dict[str, Any]) -> Dict[str, Any]:
        verified_phys = 0
        cont = getattr(self.diag, "continuous", None)
        if cont is not None:
            try:
                if hasattr(cont, "verified_physical_count"):
                    verified_phys = int(cont.verified_physical_count() or 0)
                elif hasattr(cont, "summary"):
                    verified_phys = int((cont.summary("PHYSICAL") or {}).get("verified_physical_sessions") or 0)
                elif hasattr(cont, "qualify"):
                    verified_phys = int(((cont.qualify("PHYSICAL") or {}).get("class_counts") or {}).get("VERIFIED_PHYSICAL") or 0)
            except Exception:  # noqa: BLE001
                verified_phys = 0
        return {
            "probability_calibrated": bool(mode == "SIMULATION" and bayes.get("available") and bayes.get("probability_calibrated")),
            "physical_probability_calibrated": False,
            "verified_physical_sessions": verified_phys,
            "regular_rpm_range": [0.0, float(REGULAR_RPM_MAX)],
            "extended_rpm_range": [float(REGULAR_RPM_MAX), float(NOMINAL_RPM_MAX)],
            "nominal_rpm_range": [0.0, float(NOMINAL_RPM_MAX)],
            "overspeed_warn_rpm": float(OVERSPEED_WARN_RPM),
            "overspeed_protect_rpm": float(OVERSPEED_PROTECT_RPM),
            "future_physical_learning_requirements": [
                "Collect >= 20 VERIFIED_PHYSICAL recordings with independently confirmed fault labels (workshop-induced faults or confirmed repairs) to calibrate physical fault priors and likelihoods.",
                "Capture steady-speed 400 Hz ADXL345 FIFO harmonics (vib_o1/vib_o2/vib_o3) and comparable-regime baselines across 0–3000 RPM.",
                "Keep INMP441 acoustic features (sound_dbfs, sound_dom_freq, sound_centroid) contextual until physical microphone SPL calibration and fault-label datasets exist.",
            ],
        }

    def _upsert_inv_history(self, st: _ModeInvStore, inv: Dict[str, Any]) -> None:
        iid = inv.get("investigation_id")
        st.history_invs = [x for x in st.history_invs if x.get("investigation_id") != iid]
        st.history_invs.append(clone(inv))
        del st.history_invs[:-MAX_HISTORY_INVS]

    def _edge_digest(self, mode: str) -> Optional[Dict[str, Any]]:
        """Fail-soft Edge Neural AI + L1-L5 acoustic digest for advisory context; never auto-confirms a cause."""
        edge = getattr(getattr(getattr(self, "diag", None), "service", None), "edge_ai", None)
        if edge is None:
            return None
        try:
            from torqva.edge_ai import evidence as edge_ev

            ev = edge_ev.summary(edge, mode)
            ac = edge.acoustic_summary(mode) if hasattr(edge, "acoustic_summary") else None
            return {"evidence": ev, "acoustic": ac}
        except Exception:                                      # noqa: BLE001
            return None

    @staticmethod
    def _overall_status(
        mode: str,
        online: bool,
        hyps: List[Dict[str, Any]],
        lead: Optional[Dict[str, Any]],
        bayes: Dict[str, Any],
        miss_norm: List[str],
        op_class: Optional[Dict[str, Any]] = None,
        stale_norm: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        tier = (op_class or {}).get("tier")
        if not online:
            return {"state": "WAITING_FOR_TELEMETRY", "label": "Waiting for telemetry — communication check leading", "tone": "off", "severity_tier": "UNAVAILABLE"}
        if tier == "CRITICAL":
            return {"state": "INVESTIGATION_ACTIVE", "label": f"Critical operating condition — {(lead or {}).get('title', 'protection review')}", "tone": "crit", "severity_tier": "CRITICAL"}
        if lead and lead["status"] == "CONFIRMED":
            return {"state": "ROOT_CAUSE_CONFIRMED", "label": f"Confirmed (documented verification): {lead['title']}", "tone": "ok", "severity_tier": tier or "WARNING"}
        if lead and lead["category"] == "unknown_insufficient_evidence" and lead["status"] in ("UNRESOLVED", "INSUFFICIENT_EVIDENCE") and len(hyps) <= 1 and not miss_norm and not stale_norm:
            return {
                "state": "MONITORING_BASELINE",
                "label": "No abnormality requiring fault isolation",
                "tone": "warn" if tier == "WARNING" else "ok",
                "severity_tier": tier or "NORMAL",
            }
        degraded_list = list(miss_norm or []) + [f"{s} (stale)" for s in (stale_norm or []) if s not in (miss_norm or [])]
        if degraded_list:
            return {"state": "LIMITED_BY_MISSING_SENSORS", "label": f"{len(hyps)} hypotheses ranked (limited by degraded/missing: {', '.join(degraded_list)})", "tone": "warn", "severity_tier": "WARNING"}
        if lead and lead["status"] in ("STRONGLY_SUPPORTED", "SUPPORTED"):
            return {"state": "INVESTIGATION_ACTIVE", "label": f"Leading hypothesis: {lead['title']} ({lead['qualitative_support']})", "tone": "warn", "severity_tier": "WARNING"}
        return {
            "state": "AMBIGUOUS_COMPETING",
            "label": f"{len(hyps)} competing explanations — additional evidence advised",
            "tone": "warn" if tier == "WARNING" else "info",
            "severity_tier": tier or "WARNING",
        }

    @staticmethod
    def _plain_summary(mode: str, online: bool, lead: Optional[Dict[str, Any]], hyps: List[Dict[str, Any]], disc: List[Dict[str, Any]], miss_norm: List[str], rec: Dict[str, Any]) -> Dict[str, Any]:
        if not online:
            return {
                "what": "Live telemetry unavailable",
                "leading": lead["title"] if lead else "None",
                "alternatives": [],
                "contradicting": [],
                "missing": ["Fresh live sensor frames across primary channels"],
                "next": "Reconnect hardware or start a simulation scenario to evaluate root causes.",
            }
        alts = [h["title"] for h in hyps[1:4] if h["category"] != "unknown_insufficient_evidence"]
        contras = [e["summary"] for e in ((lead or {}).get("contradicting_evidence") or [])[:2]]
        miss = list((lead or {}).get("missing_evidence") or [])[:3]
        if miss_norm and f"Missing signals: {', '.join(miss_norm)}" not in miss:
            miss.append(f"Unavailable telemetry channels: {', '.join(miss_norm)}")
        rec_sel = (rec or {}).get("selected_recommendation") or {}
        return {
            "what": f"{len(hyps)} explanation(s) evaluated from shared anomaly, prediction & Page 4 handoff" + (f" (following '{rec_sel['title']}', treated as suspected only)" if rec_sel.get("title") else ""),
            "leading": f"{lead['title']} — {lead['qualitative_support']} ({lead['status'].replace('_', ' ').lower()})" if lead else "None",
            "alternatives": alts,
            "contradicting": contras,
            "missing": miss,
            "next": disc[0]["action"] if disc else "Continue passive observation or log operator inspection findings.",
        }

    # ------------------------------------------------------------------ Operator Actions, Observations & Simulation Tests
    def record_observation(
        self,
        mode: str,
        user: str,
        *,
        category: str,
        observation: str,
        target_hypothesis_id: Optional[str] = None,
        incident_id: Optional[str] = None,
        idempotency_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        mode = self._mode(mode)
        cat = str(category or "").strip().lower()
        if cat not in OBSERVATION_CATEGORIES:
            raise InvestigationError(400, "BAD_CATEGORY", f"observation category must be one of {', '.join(OBSERVATION_CATEGORIES)}")
        txt = (observation or "").strip()[:1200]
        if len(txt) < 3:
            raise InvestigationError(400, "EMPTY_OBSERVATION", "observation must be at least 3 characters")

        with self._mu:
            if idempotency_key and idempotency_key in self._idempotency:
                return clone(self._idempotency[idempotency_key])

            st = self._modes[mode]
            st.obs_seq += 1
            oid = f"OBS-{mode[:3]}-{st.obs_seq:04d}"
            hyp = next((h for h in st.active_hyps if h["hypothesis_id"] == target_hypothesis_id), None)
            inc = incident_id or (hyp.get("incident_id") if hyp else (st.active_inv or {}).get("incident_id"))
            now = self.wall()

            record = {
                "observation_id": oid,
                "mode": mode,
                "incident_id": inc,
                "investigation_id": (st.active_inv or {}).get("investigation_id"),
                "target_hypothesis_id": hyp["hypothesis_id"] if hyp else None,
                "target_category": hyp["category"] if hyp else None,
                "category": cat,
                "observation": txt,
                "operator": user,
                "at": now,
                "provenance": "OPERATOR_REPORTED",
                "limitation": (
                    "Operator-reported acoustic observation preserved separately from measured INMP441 microphone I2S telemetry; never promotes subjective notes into sensor readings or confirmed bearing faults."
                    if cat == "sound_reported"
                    else "Operator observation preserved separately from measured sensors; does not automatically confirm root cause."
                ),
            }
            st.observations.append(record)
            del st.observations[:-MAX_OBSERVATIONS]

            self._add_event(
                st, mode, "operator_observation",
                f"{user} logged {cat.replace('_', ' ')}: {txt[:100]}",
                inv_id=(st.active_inv or {}).get("investigation_id"),
                hyp_id=hyp["hypothesis_id"] if hyp else None,
                incident_id=inc,
                actor=user,
            )
            if inc and hasattr(self.diag, "registry"):
                try:
                    self.diag.registry.add_note(mode, inc, "investigation_observation", f"{oid} ({cat}): {txt}", user)
                except Exception:  # noqa: BLE001
                    pass

            st.cache_key = None
            state_after = self.evaluate(mode, incident_id=inc, force=True, objective=f"operator observation {oid}")
            res = {"observation": clone(record), "investigation": state_after}
            if idempotency_key:
                self._idempotency[idempotency_key] = clone(res)
            return res

    def confirm_hypothesis(
        self,
        mode: str,
        hypothesis_id: str,
        user: str,
        *,
        verification_source: str,
        evidence_ref: str,
        notes: str = "",
    ) -> Dict[str, Any]:
        """Mark CONFIRMED strictly when documented independent verification evidence is attached (never automatic)."""
        mode = self._mode(mode)
        vsrc = (verification_source or "").strip()
        eref = (evidence_ref or "").strip()
        if len(vsrc) < 3 or len(eref) < 3:
            raise InvestigationError(400, "VERIFICATION_REQUIRED", "CONFIRMED requires documented independent verification_source and evidence_ref")

        with self._mu:
            st = self._modes[mode]
            hyp = next((h for h in st.active_hyps if h["hypothesis_id"] == hypothesis_id), None)
            if hyp is None:
                raise InvestigationError(404, "NOT_FOUND", f"No active hypothesis {hypothesis_id} in {mode}")
            now = self.wall()
            hyp["status"] = "CONFIRMED"
            hyp["confirmation_record"] = {
                "actor": user,
                "verification_source": vsrc[:120],
                "evidence_ref": eref[:200],
                "notes": (notes or "").strip()[:500],
                "at": now,
                "provenance": "HUMAN_CONFIRMED",
            }
            hyp["updated_at"] = now
            self._add_event(
                st, mode, "hypothesis_confirmed",
                f"{user} documented confirmation of {hyp['title']} via {vsrc} ({eref[:60]})",
                inv_id=(st.active_inv or {}).get("investigation_id"),
                hyp_id=hypothesis_id,
                incident_id=hyp.get("incident_id"),
                actor=user,
            )
            st.cache_key = None
            self._flush()
            return {"hypothesis": clone(hyp), "state": self.evaluate(mode, force=True, objective=f"confirmed {hypothesis_id}")}

    def select_hypothesis(self, mode: str, hypothesis_id: str) -> Dict[str, Any]:
        mode = self._mode(mode)
        with self._mu:
            st = self._modes[mode]
            hyp = next((h for h in st.active_hyps if h["hypothesis_id"] == hypothesis_id), None)
            if hyp is None:
                raise InvestigationError(404, "NOT_FOUND", f"No active hypothesis {hypothesis_id} in {mode}")
            st.selected_hypothesis_id = hypothesis_id
            st.cache_key = None
            return self.state(mode)

    def run_simulation_experiment(
        self,
        mode: str,
        user: str,
        *,
        pattern: str = "T1",
        budget: int = 2,
        steps: Optional[List[Dict[str, Any]]] = None,
        stop_when_confident: bool = True,
    ) -> Dict[str, Any]:
        """Execute a supported simulation diagnostic experiment strictly in SIMULATION mode on a copied motor."""
        mode = self._mode(mode)
        if mode != "SIMULATION":
            raise InvestigationError(400, "SIMULATION_ONLY", "Active diagnostic experiments (T1/T3/T4/profile/adaptive) are restricted to SIMULATION mode; physical powered test paths are disabled.")
        svc = getattr(self.diag, "service", None)
        o = getattr(svc, "orch", None) if svc is not None else None
        if o is None:
            raise InvestigationError(409, "NO_SIMULATION", "No active simulation running")

        pat = str(pattern or "T1").strip().upper()
        if pat not in ("T1", "T3", "T4", "PROFILE", "ADAPTIVE"):
            raise InvestigationError(400, "BAD_PATTERN", f"Unsupported experiment pattern '{pattern}'")

        with self._mu:
            st = self._modes["SIMULATION"]
            st.exp_seq += 1
            exp_id = f"EXP-SIM-{st.exp_seq:04d}"
            started_at = self.wall()

            try:
                from torqva.analysis import workbench as wb
                lock = getattr(svc, "lock", self._mu)
                with lock:
                    if pat == "ADAPTIVE":
                        raw = wb.run_adaptive(o, o.dm, o.hm, budget=max(1, min(int(budget), 3)), user=user, scenario=getattr(svc, "scenario", None))
                        status = "COMPLETED" if raw.get("status") != "INVALID_INPUT" else "INCONCLUSIVE"
                    else:
                        seq = steps if (pat == "PROFILE" and steps) else [{"type": pat}]
                        raw = wb.run_sequence(o, o.dm, o.hm, seq, stop_when_confident=stop_when_confident, user=user, scenario=getattr(svc, "scenario", None))
                        cat = (raw.get("assessment") or {}).get("category")
                        status = "FAILED" if cat == "aborted" else ("INCONCLUSIVE" if cat in ("inconclusive", "invalid") else "COMPLETED")
            except Exception as exc:  # noqa: BLE001
                rec_fail = {
                    "experiment_id": exp_id,
                    "pattern": pat,
                    "status": "FAILED",
                    "error": str(exc),
                    "started_at": started_at,
                    "completed_at": self.wall(),
                    "provenance": "SIMULATED",
                }
                st.experiments.append(rec_fail)
                del st.experiments[:-MAX_EXPERIMENTS]
                self._flush()
                raise InvestigationError(409, "EXPERIMENT_FAILED", str(exc))

            # Propagate updated posterior safely when simulation orchestrator updated
            exp_rec = {
                "experiment_id": exp_id,
                "workbench_run_id": raw.get("id"),
                "pattern": pat,
                "status": status,
                "executed_on": raw.get("executed_on") or "copy of simulated motor (live run unchanged)",
                "provenance": "SIMULATED",
                "started_at": started_at,
                "completed_at": self.wall(),
                "posterior_start": raw.get("posterior_start"),
                "posterior_final": raw.get("posterior_final"),
                "assessment": raw.get("assessment"),
                "reason": raw.get("reason") or (raw.get("assessment") or {}).get("detail"),
                "results": raw.get("results") or raw.get("stages") or [],
                "scenario_truth": raw.get("scenario_truth"),
                "limitations": "Executed on a deep-copied software simulation; does not prove physical root cause.",
            }
            st.experiments.append(exp_rec)
            del st.experiments[:-MAX_EXPERIMENTS]
            self._add_event(
                st, "SIMULATION", "experiment_completed",
                f"Sim experiment {exp_id} ({pat}): {status} — {(exp_rec.get('reason') or '')[:90]}",
                inv_id=(st.active_inv or {}).get("investigation_id"),
                actor=user,
            )
            st.cache_key = None
            state_after = self.evaluate("SIMULATION", force=True, selected_method="sim_diagnostic_experiment", objective=f"sim experiment {pat}")
            return {"experiment": exp_rec, "investigation": state_after}

    # ------------------------------------------------------------------ Page 6 Handover Contract & History
    def _build_handover_payload(
        self,
        mode: str,
        active_inv: Optional[Dict[str, Any]],
        lead: Optional[Dict[str, Any]],
        inc_id: Optional[str],
        rec: Optional[Dict[str, Any]],
        now: float,
    ) -> Dict[str, Any]:
        ivs = [
            iv for iv in ((rec or {}).get("interventions") or [])
            if not inc_id or iv.get("incident_id") in (None, inc_id)
        ]
        iv_ids = [iv["intervention_id"] for iv in ivs if iv.get("intervention_id")]
        conf = (lead or {}).get("confirmation_record")
        cat = (lead or {}).get("category")
        v_min, v_max, _ = M.resolve_voltage_bounds()
        criteria_map = {
            "mechanical_resistance_demand": ["Current returns toward speed-regime nominal band", "Steady RPM tracks setpoint without excess PWM saturation"],
            "power_supply_instability": [f"Bus voltage stabilizes inside [{v_min:.1f}, {v_max:.1f}] V under load", "Speed recovers smoothly without bus droop"],
            "insufficient_cooling_thermal": ["Housing temperature stops rising (dT/dt <= 0 °C/min) below 50 °C", "Thermal steady state stabilizes"],
            "mechanical_imbalance": ["Speed-synchronous motion RMS drops below baseline threshold"],
            "mechanical_mounting_looseness": ["Chassis acceleration variability drops across normal operating speeds"],
        }
        rec_criteria = criteria_map.get(str(cat or ""), ["Abnormal signature clears across fresh telemetry frames", "Primary sensor channels remain valid and stable"])
        body = {
            "contract_version": CONTRACT_PAGE6_OUT,
            "mode": mode,
            "investigation_id": (active_inv or {}).get("investigation_id"),
            "incident_id": inc_id,
            "device_id": (lead or {}).get("device_id") or (active_inv or {}).get("device_id") or ("SIMULATOR" if mode == "SIMULATION" else None),
            "session_id": (lead or {}).get("session_id") or (active_inv or {}).get("session_id"),
            "hypothesis_id": lead["hypothesis_id"] if lead else None,
            "hypothesis_version": (lead or {}).get("hypothesis_version", 1),
            "hypothesis_category": cat,
            "hypothesis_status": lead["status"] if lead else "INSUFFICIENT_EVIDENCE",
            "confirmation_provenance": (conf or {}).get("provenance") if conf else "UNCONFIRMED_SUSPECTED_ONLY",
            "confirmation_record": clone(conf) if conf else None,
            "supporting_evidence": [clone(e) for e in ((lead or {}).get("supporting_evidence") or [])[:6]],
            "contradicting_evidence": [clone(e) for e in ((lead or {}).get("contradicting_evidence") or [])[:4]],
            "missing_evidence": list((lead or {}).get("missing_evidence") or [])[:5],
            "applicable_reference": (lead or {}).get("reference_version"),
            "related_intervention_ids": iv_ids[-5:],
            "expected_evidence_changes": list((lead or {}).get("suggested_diagnostic_evidence") or []),
            "recovery_criteria": rec_criteria,
            "model_applicability": {
                "probability_calibrated": bool((lead or {}).get("probability_calibrated", False)),
                "probability_scope": (lead or {}).get("probability_scope", "UNAVAILABLE_USE_QUALITATIVE"),
                "eligible_learning_evidence": bool(conf is not None and mode == "SIMULATION"),
            },
            "remaining_uncertainty": list((lead or {}).get("limitations") or ["Independent verification in Recovery Verification (Page 6) required."]),
            "verification_required": True,
            "recovery_verdict_computed": False,
            "frozen_at": now,
        }
        body["snapshot_digest"] = _sig_digest({k: v for k, v in body.items() if k != "frozen_at"})
        return body

    def page6_handover(
        self,
        mode: str,
        *,
        intervention_id: Optional[str] = None,
        snapshot_id: Optional[str] = None,
        freeze: bool = False,
        _internal_precomputed=None,
    ) -> Dict[str, Any]:
        mode = self._mode(mode)
        st = self._modes[mode]
        if snapshot_id and snapshot_id in st.handover_snapshots:
            return clone(st.handover_snapshots[snapshot_id])
        if intervention_id:
            for snap in reversed(list(st.handover_snapshots.values())):
                if intervention_id in (snap.get("related_intervention_ids") or []):
                    return clone(snap)

        if _internal_precomputed is not None:
            active_inv, lead, inc_id, rec = _internal_precomputed
        else:
            st_data = self.state(mode)
            active_inv = st.active_inv
            lead = st_data.get("selected_hypothesis") or (st_data.get("hypotheses") or [None])[0]
            inc_id = st_data.get("incident_id")
            rec = self._read_upstream(mode)["rec"]

        now = self.wall()
        body = self._build_handover_payload(mode, active_inv, lead, inc_id, rec, now)
        # Preserve frozen immutable snapshots per intervention/digest so later hypothesis revisions never overwrite historical intervention handovers
        if freeze or (body.get("related_intervention_ids") and all(
            s.get("snapshot_digest") != body["snapshot_digest"] for s in st.handover_snapshots.values()
        )):
            existing = next((s for s in st.handover_snapshots.values() if s.get("snapshot_digest") == body["snapshot_digest"]), None)
            if existing is not None:
                return clone(existing)
            st.handover_seq += 1
            sid = f"HO-{mode[:3]}-{st.handover_seq:04d}"
            body["snapshot_id"] = sid
            st.handover_snapshots[sid] = clone(body)
            st.trim_handover_snapshots()
            self._flush()
        else:
            body["snapshot_id"] = None
        return body

    def history(self, mode: str, *, q: str = "", status: str = "", limit: int = 50) -> Dict[str, Any]:
        mode = self._mode(mode)
        with self._mu:
            st = self._modes[mode]
            ql = (q or "").strip().lower()
            sl = (status or "").strip().upper()
            invs = list(reversed(st.history_invs))
            revs = list(reversed(st.revisions))
            exps = list(reversed(st.experiments))
            obs = list(reversed(st.observations))
            if ql:
                invs = [x for x in invs if ql in json.dumps(x, default=str).lower()]
                revs = [x for x in revs if ql in json.dumps(x, default=str).lower()]
                obs = [x for x in obs if ql in json.dumps(x, default=str).lower()]
            if sl:
                revs = [x for x in revs if sl in str(x.get("current_status", "")).upper()]
                exps = [x for x in exps if str(x.get("status", "")).upper() == sl]
            return {
                "mode": mode,
                "investigations": invs[:limit],
                "revisions": revs[:limit],
                "observations": obs[:limit],
                "experiments": exps[:limit],
            }

    def report_bundle(self, mode: str) -> Dict[str, Any]:
        mode = self._mode(mode)
        st_data = self.state(mode)
        return {
            "report_schema": ENGINE_VERSION,
            "generated_at": st_data["generated_at"],
            "mode": mode,
            "investigation_id": st_data.get("investigation_id"),
            "incident_id": st_data.get("incident_id"),
            "overall": st_data.get("overall"),
            "summary": st_data.get("summary"),
            "initial_vs_current": st_data.get("initial_vs_current"),
            "hypotheses": st_data.get("hypotheses"),
            "temporal_analysis": st_data.get("temporal_analysis"),
            "bayesian_inference": st_data.get("bayesian_inference"),
            "similar_cases": st_data.get("similar_cases"),
            "revisions": st_data.get("revisions"),
            "observations": st_data.get("observations"),
            "experiments": st_data.get("experiments"),
            "page4_handover": st_data.get("page4_handover"),
            "page6_handover": st_data.get("page6_handover"),
        }
