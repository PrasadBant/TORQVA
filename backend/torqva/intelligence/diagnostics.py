"""Diagnostic Workflow coordinator (Page 1).

Answers "what is happening with the motor overall, what evidence is available, and what should be investigated next" by aggregating what already
exists. It owns no specialist engine:

* measurements      shared normaliser (``intelligence/measurements.py``)
* incidents         shared registry (``intelligence/incidents.py``)
* simulation        the existing orchestrator's incident, decision, prediction, command and outcome records (read only)
* workflow runs     the existing diagnostic test workflow (``analysis/workflow.py``), listed, never started from here
* references        the physical attestation registry (read only)
* recordings        the session recorder's files on disk (historical diagnosis)

Passive by construction: nothing in this module calls a bridge method that writes to the device, starts a workflow run or a test, or changes a limit.
``tests/test_torqva_diagnostics.py`` patches the bridge's write path and asserts that overview, analyze and history send nothing.

Deterministic rule checks used for physical incidents. Each one is a statement about this device's own reports or about its documented firmware
limits, never about a universal "normal" value:

  R1 firmware state       the status frame's own state is WARN or EMERGENCY_STOP (reason as reported)
  R2 drive stop reason    the device reported why the drive stopped (operator stops excluded)
  R3 sensor dropout       a primary sensor is invalid or stale while the drive is commanded
  R4 no shaft response    duty >= 15 % (the firmware's rpm_loss_duty_pct default, torqva_limits.h) held for 3 s while measured speed stays 0 rpm.
                          Bus voltage below the firmware's 20.0 V low-voltage trip default (volt_min_v) is reported as the likely reason.
"""
from __future__ import annotations

import csv
import math
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from torqva.intelligence import measurements as M
from torqva.intelligence.incidents import IncidentError, IncidentRegistry
from torqva.telemetry.device_state import (
    NOMINAL_RPM_MAX,
    OVERSPEED_PROTECT_RPM,
    classify_operating_severity,
    operating_envelope_dict,
)

RPM_LOSS_DUTY_PCT = 15.0        # firmware/lib/torqva_core/safety/torqva_limits.h: rpm_loss_duty_pct
CONDITION_FRESH_S = 300.0      # an open incident's condition counts as currently observed only if it was observed within this window
VOLT_MIN_V = 20.0               # firmware/lib/torqva_core/safety/torqva_limits.h: volt_min_v
NO_RESPONSE_HOLD_S = 3.0        # debounce for R4 (stated in the rule text)
PRIMARY = ("rpm", "current", "voltage", "housing")
BENIGN_STOPS = {"NONE", "", "OPERATOR_STOP"}

SIM_STATE = {
    "NORMAL": None, "UNFAMILIAR_OPERATING_POINT": "UNDER_INVESTIGATION", "SENSOR_UNRELIABLE": "UNDER_INVESTIGATION", "ANOMALY_SUSPECTED": "DETECTED",
    "INVESTIGATING": "UNDER_INVESTIGATION", "GATE_EVALUATION": "UNDER_INVESTIGATION", "AWAITING_MORE_DATA": "UNDER_INVESTIGATION",
    "DIAGNOSTIC_PROPOSED": "UNDER_INVESTIGATION", "DIAGNOSTIC_RUNNING": "UNDER_INVESTIGATION", "DIAGNOSTIC_ABORTED": "UNDER_INVESTIGATION",
    "ACTION_EVALUATION": "RECOMMENDATION_AVAILABLE", "AWAITING_APPROVAL": "RECOMMENDATION_AVAILABLE", "COMMAND_SENT": "ACTION_RECORDED",
    "AWAITING_ACK": "ACTION_RECORDED", "COMMAND_FAILED": "ACTION_RECORDED", "VERIFYING_RECOVERY": "RECOVERY_MONITORING", "RECOVERED": "RECOVERED",
    "UNRESOLVED": "UNRESOLVED", "INCONCLUSIVE": "INCONCLUSIVE", "HUMAN_INSPECTION_REQUIRED": "UNDER_INVESTIGATION", "EMERGENCY_STOP": "ACTION_RECORDED",
    "CLOSED": None,
}

PAGES = {"live": "Live Monitor", "diagnostics": "Anomaly Detection", "predictions": "Failure Prediction", "interventions": "Action Recommendations",
         "tests": "Diagnostic Investigation", "recovery": "Recovery Verification", "learning": "Continuous Intelligence", "evaluation": "Performance Evaluation",
         "device": "Hardware Manager", "scenario": "Scenario Studio"}


def _now() -> float:
    return time.time()


def _fnum(x: Any) -> Optional[float]:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


class DiagnosticsService:
    def __init__(self, service: Any, registry: Optional[IncidentRegistry] = None, wall: Callable[[], float] = _now,
                 sessions_dir: Optional[Path] = None, copilot_status: Optional[Callable[[], Dict[str, Any]]] = None):
        self.service = service
        self.registry = registry or IncidentRegistry(None, wall=wall)
        self.wall = wall
        self.sessions_dir = sessions_dir
        self.copilot_status = copilot_status
        self._mu = threading.RLock()
        self._meas_mu = threading.Lock()
        self._layers_cache: Dict[str, Any] = {}
        self._meas_cache: Dict[str, Tuple[Any, Dict[str, Any]]] = {}
        self._last_conn_ok: Optional[bool] = None
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        from torqva.shared.loop_health import LoopHealth
        self.loop_health = LoopHealth("diagnostic monitoring")
        self.last_observed: Dict[str, Optional[float]] = {"PHYSICAL": None, "SIMULATION": None}
        from torqva.intelligence.anomaly import AnomalyEngine
        from torqva.intelligence.prediction import PredictionEngine
        from torqva.intelligence.recommendation import RecommendationEngine
        from torqva.intelligence.investigation import InvestigationEngine
        from torqva.intelligence.recovery import RecoveryVerificationEngine
        self.anomaly = AnomalyEngine(self, wall=wall)
        self.prediction = PredictionEngine(self, wall=wall)
        self.recommendation = RecommendationEngine(self, wall=wall)
        self.investigation = InvestigationEngine(self, wall=wall)
        self.recovery = RecoveryVerificationEngine(self, wall=wall)
        from torqva.intelligence.learning_hub import ContinuousIntelligenceEngine
        self.continuous = ContinuousIntelligenceEngine(self, wall=wall)
        from torqva.intelligence.benchmark import PerformanceEvaluationEngine
        self.benchmark = PerformanceEvaluationEngine(self, wall=wall)

    # ------------------------------------------------------------------ background monitoring (live mode A)
    def start(self, period_s: float = 1.0) -> None:
        """Observe both modes about once per second. Cheap: physical normalisation is cached on the last received frame."""
        if self._thread is not None:
            return

        def loop() -> None:
            while not self._stop.wait(period_s):
                for m in ("PHYSICAL", "SIMULATION"):
                    try:
                        self.observe(m)
                        self.loop_health.ok()
                    except Exception as e:                              # noqa: BLE001 - monitoring must never take the API down; the failure is counted and shown
                        self.loop_health.failed(m, e)

        self._thread = threading.Thread(target=loop, name="torqva-diagnostics", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    # ------------------------------------------------------------------ data access (read only)
    def _bridge(self):
        return getattr(self.service, "bridge", None)

    def snapshot(self) -> Dict[str, Any]:
        b = self._bridge()
        return b.snapshot() if b is not None else {"connection": "DISCONNECTED", "handshake": False, "values": {}, "telemetry_fresh": False}

    def firmware_status(self) -> Dict[str, Any]:
        """The device's own status frame (raw fields). Freshness and trust come from telemetry/device_status.py via the snapshot's ``device_status``."""
        b = self._bridge()
        st = dict(getattr(getattr(b, "model", None), "status", None) or {})
        if not st:
            return {"available": False, "reason": "no status frame received from the device"}
        return {"available": True, "state": st.get("state"), "reason": st.get("reason") or None, "drive": st.get("drive") or None,
                "firmware": st.get("fw"), "device_id": st.get("dev")}

    def _history(self) -> Tuple[List[Dict[str, Any]], List[Tuple[float, Optional[float]]]]:
        model = getattr(self._bridge(), "model", None)
        for _ in range(3):                                               # a deque mutated during copy raises; retry briefly
            try:
                return list(getattr(model, "history", []) or []), list(getattr(model, "accel_history", []) or [])
            except RuntimeError:
                continue
        return [], []

    @staticmethod
    def _analysis_stamp(rx: Any) -> Optional[int]:
        """Analysis freshness quantum: engines cache their results per whole second of device time, not per 10 Hz frame, so a burst of page
        requests reuses one analysis instead of recomputing the whole specialist chain for every incoming frame."""
        return int(rx) if isinstance(rx, (int, float)) and math.isfinite(rx) else None

    def measurements(self, mode: str) -> Dict[str, Any]:
        """Normalised measurements, cached per received frame (physical) or simulated second (simulation)."""
        mode = mode.upper()
        if mode == "PHYSICAL":
            snap = self.snapshot()
            cmd_st = snap.get("command_status") or {}
            dev_bld = snap.get("device_build") or {}
            key = (
                snap.get("last_rx_unix"),
                snap.get("telemetry_fresh"),
                snap.get("stop_reason"),
                snap.get("handshake"),
                int(self.wall()),
                bool(cmd_st.get("pwm_saturated")),
                dev_bld.get("vprof"),
                dev_bld.get("vnom"),
            )
            hit = self._meas_cache.get(mode)
            if hit and hit[0] == key:
                return {**hit[1], "firmware": self.firmware_status()}
            with self._meas_mu:                                          # single flight: concurrent callers wait for one normalisation instead of repeating it
                hit = self._meas_cache.get(mode)
                if hit and hit[0] == key:
                    return {**hit[1], "firmware": self.firmware_status()}
                return self._measure_physical(snap, key, mode)
        return self._measure_other(mode)

    def _measure_physical(self, snap: Dict[str, Any], key: Any, mode: str) -> Dict[str, Any]:
        hist, acc = self._history()
        fresh = bool(snap.get("telemetry_fresh"))
        data = {"mode": "PHYSICAL", "connection": snap.get("connection"), "device_status": snap.get("device_status"), "state_label": snap.get("state_label"), "device_id": snap.get("device_id"),
                "origin": snap.get("origin"), "handshake": bool(snap.get("handshake")), "telemetry_fresh": fresh, "telemetry_age_s": snap.get("telemetry_age_s"),
                "last_rx_unix": snap.get("last_rx_unix"), "analysis_stamp": self._analysis_stamp(snap.get("last_rx_unix")), "transport": (snap.get("transport") or {}).get("kind"),
                "counters": {k: (snap.get("counters") or {}).get(k) for k in ("frames", "duplicates", "gaps", "missing", "malformed", "restarts")},
                "values": M.normalize_physical(snap, hist, acc, self.wall()) if snap.get("handshake") else {},
                "command_status": snap.get("command_status"),
                "device_build": snap.get("device_build"),
                "config": snap.get("config"),
                "sensor_health": snap.get("sensor_health"),
                "audio": snap.get("audio"),
                "vib": snap.get("vib"),
                "stop_reason": snap.get("stop_reason"), "firmware": self.firmware_status(), "history_rows": len(hist)}
        if not snap.get("handshake"):
            data["reason"] = "no physical device has completed the TORQVA handshake"
        elif snap.get("origin") != "physical_device":
            data["reason"] = "the device reports firmware simulation mode; its values are not physical measurements"
            data["values"] = {}
        data["availability"] = M.availability(data["values"]) if data["values"] else {}
        self._meas_cache[mode] = (key, data)
        return data

    def _measure_other(self, mode: str) -> Dict[str, Any]:
        svc = self.service
        tel = []
        try:
            tel = svc.telemetry(1) if getattr(svc, "orch", None) is not None else []
        except Exception:                                                # noqa: BLE001
            tel = []
        sample = tel[-1] if tel else None
        vals = M.normalize_simulated(sample)
        # A scenario can exist before its first telemetry window. It is not live evidence until an authoritative simulator sample exists.
        return {"mode": "SIMULATION", "running": bool(sample is not None and getattr(svc, "running", False) and getattr(svc, "orch", None) is not None),
                "sim_t": sample.get("t") if sample else None, "values": vals, "availability": M.availability(vals),
                "reason": None if sample else "no simulation is running; start a scenario in Scenario Studio"}

    def _references(self) -> Dict[str, Any]:
        """Physical reference readiness from the shared reference registry (intelligence/references.py)."""
        reg = getattr(self.service, "references", None)
        if reg is None:
            return {"readiness": {"state": "NO_REFERENCE", "detail": "no reference registry"}, "active": None}
        return {"readiness": reg.readiness(), "active": reg.active()}

    # ------------------------------------------------------------------ detection
    def observe(self, mode: str) -> Dict[str, Any]:
        mode = mode.upper()
        with self._mu:
            out = self._observe_physical() if mode == "PHYSICAL" else self._observe_simulation()
            try:
                anom = self.anomaly.evaluate(mode, sync_incidents=True)
                out["anomaly_state"] = anom["overall"]["state"]
                out["anomaly_count"] = len(anom["anomalies"])
            except Exception:                                            # noqa: BLE001 - anomaly enrichment must never break rule checks
                pass
            if hasattr(self, "prediction"):
                try:
                    pred = self.prediction.evaluate(mode, horizon_s=60, force=False)
                    out["prediction_state"] = pred["overall"]["state"]
                    out["warning_count"] = pred["active_warnings_count"]
                except Exception:                                        # noqa: BLE001
                    pass
            if hasattr(self, "recommendation"):
                try:
                    rec_s = self.recommendation.evaluate(mode, force=False)
                    out["recommendation_state"] = rec_s["overall"]["state"]
                    out["recommendation_count"] = len(rec_s["recommendations"])
                except Exception:                                        # noqa: BLE001
                    pass
            if hasattr(self, "investigation"):
                try:
                    inv_s = self.investigation.evaluate(mode, force=False)
                    out["investigation_state"] = inv_s["overall"]["state"]
                    out["investigation_hypotheses"] = len(inv_s["hypotheses"])
                except Exception:                                        # noqa: BLE001
                    pass
            if hasattr(self, "recovery"):
                try:
                    rec6 = self.recovery.evaluate(mode, force=False)
                    out["recovery_verdict"] = rec6["overall"]["verdict"]
                except Exception:                                        # noqa: BLE001
                    pass
            self.last_observed[mode] = self.wall()
            if mode == "PHYSICAL":
                try:
                    self._layers_cache = self._engine_layers(self.measurements("PHYSICAL"))
                except Exception:                                        # noqa: BLE001 - the status line must never break monitoring
                    pass
            return out

    # ------------------------------------------------------------------ physical analysis layers for the device status (replaces the legacy C1..C6 text)
    _LAYER_SOURCE = {"C1": "detection", "HYPOTHESES": "investigation", "C2": "prediction", "C4": "investigation", "C5": "recovery", "C6": "learning"}
    _STATE_WORD = {"ANALYSIS_AVAILABLE": "AVAILABLE", "REFERENCE_VALIDATED": "AVAILABLE", "LIMITED": "PARTIALLY AVAILABLE", "MODEL_VALIDATION_REQUIRED": "PARTIALLY AVAILABLE",
                   "COLLECTING_DATA": "MONITORING", "LEARNING_CANDIDATE": "MONITORING", "REFERENCE_UNAVAILABLE": "AWAITING REFERENCE",
                   "INSUFFICIENT_EVIDENCE": "INSUFFICIENT EVIDENCE", "WAITING_FOR_TELEMETRY": "AWAITING DATA"}

    def _engine_layers(self, meas: Dict[str, Any]) -> Dict[str, Any]:
        """What each analysis layer can honestly say about the CURRENT physical device, taken from the readiness the specialist pages use, so Hardware Manager,
        the Digital Twin and the Diagnostic Workflow can never disagree. Needing a healthy reference, an intervention or more evidence is a state, not a failure."""
        ready = {r["key"]: r for r in self.readiness("PHYSICAL", meas)}
        layers: Dict[str, Any] = {}
        for layer, key in self._LAYER_SOURCE.items():
            r = ready.get(key) or {}
            word = self._STATE_WORD.get(r.get("state"), "NOT AVAILABLE")
            reason = r.get("detail") or "no readiness information"
            if key == "recovery" and r.get("state") == "INSUFFICIENT_EVIDENCE":
                word, reason = "AWAITING INTERVENTION", "no intervention has been recorded yet; recovery is verified only from comparable before-and-after evidence"
            if layer == "C6" and word == "AWAITING REFERENCE":
                reason = "no qualified healthy recording exists yet; Continuous Intelligence learns only from verified physical sessions and activates a model only after validation"
            layers[layer] = {"basis": "physical_device", "status": word, "reason": reason, "page": r.get("page")}
        layers["C3"] = {"basis": "physical_device", "status": "DIRECT CONTROL ACTIVE", "reason": "operator direct motor control is enabled"}
        vals = meas.get("values") or {}
        missing = [k for k in ("rpm", "voltage", "current", "housing") if (vals.get(k) or {}).get("source") not in (M.MEASURED, M.DERIVED)]
        return {"basis": "physical_device", "state": "TELEMETRY VALID, ANALYSIS PARTIALLY AVAILABLE" if missing else "TELEMETRY VALID, ANALYSIS AVAILABLE",
                "reason": "measured signals are analysed by the engineering rules and statistical monitors; reference-dependent and validated-model results appear as their evidence becomes available",
                "missing_inputs": missing, "layers": layers, "source": "specialist engines"}

    def physical_layers(self) -> Optional[Dict[str, Any]]:
        """The latest physical layer summary (computed once a second by the monitor); None before the first observation."""
        return self._layers_cache or None

    def _observe_physical(self) -> Dict[str, Any]:
        meas = self.measurements("PHYSICAL")
        reg = self.registry
        fired: List[str] = []
        ok_now = bool(meas["handshake"] and meas["telemetry_fresh"] and meas.get("values"))
        if self._last_conn_ok is True and not ok_now:
            reg.note_all_open("PHYSICAL", "telemetry_lost", f"Telemetry lost ({meas.get('state_label') or meas.get('connection')}); the incident stays open until evidence says otherwise")
        self._last_conn_ok = ok_now
        if not ok_now:
            return {"fired": fired, "checked": False, "reason": meas.get("reason") or "telemetry is not fresh"}
        dev = meas.get("device_id")
        vals = meas["values"]
        fw = meas["firmware"]
        session = self._recording_session()
        # R1 firmware state
        if fw.get("available") and fw.get("state") in ("WARN", "EMERGENCY_STOP"):
            sig = f"FIRMWARE_{fw['state']}"
            reg.signal("PHYSICAL", sig, device_id=dev, session=session, severity="crit" if fw["state"] == "EMERGENCY_STOP" else "warn",
                       title="Firmware reports " + ("a protective fault" if fw["state"] == "EMERGENCY_STOP" else "a warning"),
                       summary=f"The device status frame reports {fw['state']}" + (f" (reason {fw['reason']})" if fw.get("reason") else ""),
                       evidence={"kind": "firmware_status", "source": "MEASURED", "rule": "R1", "key": f"R1|{fw['state']}|{fw.get('reason')}", "summary": f"status.state = {fw['state']}, reason = {fw.get('reason') or 'none'}", "data": fw})
            fired.append(sig)
        else:
            for s in ("FIRMWARE_WARN", "FIRMWARE_EMERGENCY_STOP"):
                reg.cleared("PHYSICAL", s, "The device status frame reports OK again", device_id=dev)
        # R2 stop reason
        sr = (meas.get("stop_reason") or "").strip()
        if sr and sr not in BENIGN_STOPS:
            sig = f"STOP_{sr}"
            link = sr in ("SESSION_LOST", "SESSION_REPLACED")
            reg.signal("PHYSICAL", sig, device_id=dev, session=session, severity="warn",
                       title="Drive stopped by a link or session change" if link else f"Drive stopped by the device ({sr})",
                       summary=f"The device reported stop reason {sr}" + (": the authenticated session ended or was replaced while the drive was running" if link else ""),
                       evidence={"kind": "stop_reason", "source": "MEASURED", "rule": "R2", "key": f"R2|{sr}", "summary": f"fast.stop_reason = {sr}", "data": {"stop_reason": sr}})
            fired.append(sig)
        # R3 sensor dropout while the drive is commanded
        duty = vals.get("duty", {})
        driving = duty.get("source") == M.COMMANDED and (duty.get("value") or 0) > 0
        for k in PRIMARY:
            sig = f"SENSOR_{k.upper()}"
            m = vals.get(k) or {}
            if driving and m.get("source") in (M.UNAVAILABLE, M.STALE):
                reg.signal("PHYSICAL", sig, device_id=dev, session=session, severity="crit" if k == "rpm" else "warn",
                           title=f"{m.get('label', k)} not available while the drive is commanded",
                           summary=f"{m.get('label', k)} is {m['source'].lower()} ({m.get('reason') or 'no reason given'}) while duty {duty.get('value'):.0f} % is commanded",
                           evidence={"kind": "sensor_dropout", "source": m["source"], "rule": "R3", "key": f"R3|{k}|{m['source']}", "summary": f"{k}: {m['source']} — {m.get('reason') or ''}".strip(" —"),
                                     "data": {"signal": k, "measurement": m, "duty_pct": duty.get("value")}})
                fired.append(sig)
            elif m.get("source") == M.MEASURED:
                reg.cleared("PHYSICAL", sig, f"{m.get('label', k)} is measured again ({M.num(m['value'])} {m.get('unit', '')}); measured data restored", device_id=dev)
        # R4 commanded but no shaft response
        hist, _ = self._history()
        hold = self._no_response(hist, self.wall())
        if hold is not None:
            v = vals.get("voltage") or {}
            v_min, _, _ = M.resolve_voltage_bounds(snapshot=self.snapshot(), meas=meas, history=hist)
            low = v.get("source") == M.MEASURED and v["value"] < v_min
            why = (f"; measured bus voltage {v['value']:.2f} V is below the active {v_min:.1f} V low-voltage trip threshold, so the motor supply is probably off or disconnected"
                   if low else "")
            reg.signal("PHYSICAL", "NO_SHAFT_RESPONSE", device_id=dev, session=session, severity="warn",
                       title="Drive commanded but the shaft is not turning",
                       summary=f"Duty ≥ {RPM_LOSS_DUTY_PCT:.0f} % has been commanded for {hold:.0f} s while measured speed is 0 rpm{why}",
                       evidence={"kind": "command_response", "source": "MEASURED", "rule": "R4", "key": f"R4|low_bus={low}",
                                 "summary": f"duty ≥ {RPM_LOSS_DUTY_PCT:.0f} % for {hold:.0f} s, speed 0 rpm" + (f", bus {v['value']:.2f} V" if v.get("source") == M.MEASURED else ""),
                                 "data": {"hold_s": round(hold, 1), "duty_pct": duty.get("value"), "voltage": v.get("value"), "voltage_source": v.get("source")}})
            fired.append("NO_SHAFT_RESPONSE")
        else:
            rpm = vals.get("rpm") or {}
            if rpm.get("source") == M.MEASURED and (rpm.get("value") or 0) > 0:
                reg.cleared("PHYSICAL", "NO_SHAFT_RESPONSE", f"Measured speed is {rpm['value']:.0f} rpm: the shaft responds", device_id=dev)
            elif not driving:
                reg.cleared("PHYSICAL", "NO_SHAFT_RESPONSE", "The drive is no longer commanded", device_id=dev)
        try:                              # R9 (optional): a persistent anomaly reported by the on-device neural model opens an ADVISORY incident; any failure here is ignored
            from torqva.edge_ai import evidence as _edge_evidence
            fired += _edge_evidence.observe(reg, (self.service.bridge.snapshot() or {}).get("edge"), dev, session)
        except Exception:
            pass
        return {"fired": fired, "checked": True}

    @staticmethod
    def _no_response(hist: List[Dict[str, Any]], now: float) -> Optional[float]:
        """Seconds for which duty >= RPM_LOSS_DUTY_PCT has been held with valid measured speed of 0, ending at the latest row (None if not held 3 s)."""
        if not hist:
            return None
        start = None
        for h in reversed(hist):
            d, r = _fnum(h.get("duty")), h.get("rpm")
            if d is None or d < RPM_LOSS_DUTY_PCT or r is None or not isinstance(r, (int, float)) or r != 0:
                break
            start = h.get("t")
        if start is None:
            return None
        held = (_fnum(hist[-1].get("t")) or now) - start
        return held if held >= NO_RESPONSE_HOLD_S and now - (_fnum(hist[-1].get("t")) or 0) <= M.FAST_STALE_S else None

    def _recording_session(self) -> Optional[str]:
        try:
            if hasattr(self.service, "recorder"):
                rec = getattr(self.service, "recorder", None)
                if rec is None:
                    return None
            else:
                from torqva.telemetry.recording import recorder as rec
            st = rec.get_status()
            return st.get("session_id") if (st.get("active") and str(st.get("mode") or "").upper() == "PHYSICAL") else None
        except Exception:                                                # noqa: BLE001
            return None

    def _observe_simulation(self) -> Dict[str, Any]:
        svc = self.service
        if getattr(svc, "orch", None) is None:
            return {"fired": [], "checked": False, "reason": "no simulation is running"}
        st = svc.state()
        o = svc.orch
        session = getattr(o, "session", None) or (o.records("incident")[-1].get("session") if o.records("incident") else None)
        incs = []
        for inc in list(getattr(o, "incidents_done", [])) + ([o.inc] if getattr(o, "inc", None) else []):
            incs.append(inc)
        fired = []
        # Incidents of an earlier simulation session can no longer be observed: say so (they stay open, without a verdict).
        for old in self.registry.list("SIMULATION", open_only=True):
            if old.get("condition_active") and old.get("session") and old["session"] != session:
                self.registry.cleared("SIMULATION", old["signature"], f"Simulation session {old['session']} ended (a new session {session} started); no verdict was reached in it")
        decisions = o.records("decision")
        preds = o.records("prediction")
        cmds = o.records("command")
        outs = o.records("outcome")
        for inc in incs:
            state = getattr(inc.state, "value", str(inc.state))
            mapped = SIM_STATE.get(state)
            sig = f"{session}:{inc.id}"
            if mapped is None:
                continue
            last_dec = decisions[-1] if decisions else None
            summary = f"Simulated incident {inc.id} in session {session} is {state.replace('_', ' ').lower()}"
            if last_dec:
                summary += f"; latest decision {last_dec.get('verdict')}"
            ev = {"kind": "simulation_record", "source": "SIMULATED", "key": f"{state}|{last_dec.get('verdict') if last_dec else None}", "summary": f"{inc.id}: {state}" + (f", decision {last_dec.get('verdict')}" if last_dec else ""),
                  "data": {"state": state, "transitions": [list(map(lambda x: getattr(x, 'value', x), h)) for h in inc.history][-12:],
                           "decision": {k: last_dec.get(k) for k in ("verdict", "reason", "reasons", "mandatory_stop") if k in last_dec} if last_dec else None,
                           "predictions": len(preds), "commands": len(cmds), "outcomes": len(outs), "sim_t": st.get("t")}}
            sev = "crit" if state in ("EMERGENCY_STOP", "UNRESOLVED") else "warn" if mapped in ("DETECTED", "UNDER_INVESTIGATION", "RECOMMENDATION_AVAILABLE") else "info"
            reg_inc = self.registry.signal("SIMULATION", sig, session=session, severity=sev, state=mapped,
                                           title=f"Simulated incident {session}/{inc.id}", summary=summary, evidence=ev,
                                           links={"simulation_incident": f"{session}/{inc.id}"})
            if mapped in ("RECOVERED", "UNRESOLVED", "INCONCLUSIVE") and reg_inc["open"]:
                self.registry.close("SIMULATION", reg_inc["id"], "simulation", f"Simulation verdict {state.lower()} recorded by the simulated recovery check")
            fired.append(sig)
        return {"fired": fired, "checked": True}

    # ------------------------------------------------------------------ readiness
    def readiness(self, mode: str, meas: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        mode = mode.upper()
        meas = meas or self.measurements(mode)
        vals = meas.get("values") or {}
        cop = self.copilot_status() if self.copilot_status else {"available": False, "reason": "not configured"}
        cop_item = {"key": "copilot", "label": "Copilot explanations", "page": None,
                    "state": "ANALYSIS_AVAILABLE" if cop.get("available") else "LIMITED",
                    "detail": f"local model {cop.get('model')} ready" if cop.get("available") else f"local language model unavailable ({cop.get('reason')}); evidence-based answers still work"}
        if mode == "SIMULATION":
            running = meas.get("running")
            base = "ANALYSIS_AVAILABLE" if running else "WAITING_FOR_TELEMETRY"
            why = "simulated telemetry is flowing" if running else "no simulation is running"
            return [
                {"key": "telemetry", "label": "Simulated telemetry", "page": "live", "state": base, "detail": why},
                {"key": "detection", "label": "Anomaly detection", "page": "diagnostics", "state": base, "detail": "simulation-trained detector on simulated data" if running else why},
                {"key": "prediction", "label": "Failure prediction", "page": "predictions", "state": base if running else "WAITING_FOR_TELEMETRY",
                 "detail": "intervention-outcome predictor (not validated by intervention experiments)" if running else why},
                {"key": "investigation", "label": "Diagnostic investigation", "page": "tests", "state": base, "detail": "competing hypotheses, evidence reasoning and simulation diagnostic experiments" if running else why},
                {"key": "recommendation", "label": "Action recommendations", "page": "interventions", "state": base, "detail": "deterministic decision gate" if running else why},
                {"key": "recovery", "label": "Recovery verification", "page": "recovery", "state": base, "detail": "verified from simulated telemetry after an action" if running else why},
                {"key": "learning", "label": "Continuous intelligence", "page": "learning", "state": "ANALYSIS_AVAILABLE", "detail": "simulation attestation workflow"},
                cop_item,
            ]
        live = meas.get("handshake") and meas.get("telemetry_fresh") and vals
        if not live:
            why = meas.get("reason") or f"telemetry is not fresh ({meas.get('state_label') or meas.get('connection')})"
            items = [{"key": k, "label": l, "page": p, "state": "WAITING_FOR_TELEMETRY", "detail": why} for k, l, p in (
                ("telemetry", "Physical telemetry", "live"), ("rules", "Device rule checks", None), ("derived", "Derived measurements", "live"),
                ("reference", "Healthy reference comparison", "learning"), ("detection", "Anomaly detection", "diagnostics"),
                ("prediction", "Failure prediction", "predictions"), ("investigation", "Diagnostic investigation", "tests"),
                ("recommendation", "Action recommendations", "interventions"), ("recovery", "Recovery verification", "recovery"),
                ("learning", "Continuous intelligence", "learning"))]
            return items + [cop_item]
        avail = M.availability(vals)
        missing = [vals[k]["label"] for k in PRIMARY if vals.get(k, {}).get("source") != M.MEASURED]
        mic_val = vals.get("sound_dbfs") or {}
        mic_note = (
            f"; microphone live ({mic_val['value']:.1f} dBFS, uncalibrated)"
            if mic_val.get("source") == M.MEASURED and mic_val.get("value") is not None
            else "; microphone inactive/unconfigured"
        )
        vib_val = vals.get("vib_rms") or {}
        vib_note = (
            f"; 400 Hz FIFO vibration active ({vib_val['value']:.4f} g)"
            if vib_val.get("source") in (M.MEASURED, M.DERIVED) and vib_val.get("value") is not None
            else ""
        )
        derived_ok = [
            vals[k]["label"]
            for k in ("power", "energy", "heating_rate", "speed_stability", "vib_rms", "vib_dom_freq", "vib_o1")
            if vals.get(k, {}).get("source") == M.DERIVED
        ]
        rr = self._references()["readiness"]
        ref_state = {"ACTIVE": "REFERENCE_VALIDATED", "VALIDATED": "REFERENCE_VALIDATED", "UNDER_EVALUATION": "LEARNING_CANDIDATE",
                     "CANDIDATE_PREPARED": "LEARNING_CANDIDATE", "COLLECTING": "COLLECTING_DATA"}.get(rr["state"], "REFERENCE_UNAVAILABLE")
        ref_detail = rr["detail"] + ("" if rr["state"] == "ACTIVE" else ("; activate it to use it" if rr["state"] == "VALIDATED" else ""))
        open_inc = [i for i in self.registry.list("PHYSICAL", open_only=True)]
        return [
            {"key": "telemetry", "label": "Physical telemetry", "page": "live", "state": "LIMITED" if missing else "ANALYSIS_AVAILABLE",
             "detail": f"{len(avail.get(M.MEASURED, []))} measured signals fresh{vib_note}{mic_note}" + (f"; not available: {', '.join(missing)}" if missing else "")},
            {"key": "rules", "label": "Device rule checks", "page": None, "state": "ANALYSIS_AVAILABLE",
             "detail": "firmware state, stop reasons, sensor dropout and command response are checked about once a second"},
            {"key": "derived", "label": "Derived measurements", "page": "live", "state": "ANALYSIS_AVAILABLE" if derived_ok else "COLLECTING_DATA",
             "detail": (", ".join(derived_ok) + " available") if derived_ok else "collecting enough history for power, energy, heating rate and speed stability"},
            {"key": "reference", "label": "Healthy reference comparison", "page": "learning", "state": ref_state, "detail": ref_detail},
            {"key": "detection", "label": "Anomaly detection", "page": "diagnostics",
             "state": "ANALYSIS_AVAILABLE" if rr["state"] == "ACTIVE" else "LIMITED",
             "detail": (
                 "4-layer hybrid anomaly detection active against validated physical reference"
                 if rr["state"] == "ACTIVE"
                 else "engineering rules, robust statistics and drift monitors are running; multivariate baseline scoring awaits a validated healthy reference"
             )},
            {"key": "prediction", "label": "Failure prediction", "page": "predictions",
             "state": "LIMITED",
             "detail": "statistical & physics thermal forecasting run on fresh telemetry while action-conditioned ML awaits validated physical motor runs"},
            {"key": "investigation", "label": "Diagnostic investigation", "page": "tests", "state": "ANALYSIS_AVAILABLE" if (open_inc or not missing) else "LIMITED",
             "detail": f"competing hypothesis reasoning active ({len(open_inc)} open incident(s))" if open_inc else "passive multisensor and rule-based root-cause workspace ready"},
            {"key": "recommendation", "label": "Action recommendations", "page": "interventions",
             "state": "LIMITED",
             "detail": "evidence-based corrective options ranked deterministically; physical execution stays manual and forecasts remain uncalibrated on hardware"},
            {"key": "recovery", "label": "Recovery verification", "page": "recovery",
             "state": "ANALYSIS_AVAILABLE" if any(i["state"] in ("ACTION_RECORDED", "RECOVERY_MONITORING") for i in open_inc) else "INSUFFICIENT_EVIDENCE",
             "detail": "an intervention is recorded; recovery can be checked" if any(i["state"] in ("ACTION_RECORDED", "RECOVERY_MONITORING") for i in open_inc) else "needs a recorded intervention"},
            {"key": "learning", "label": "Continuous intelligence", "page": "learning", "state": ref_state if ref_state != "REFERENCE_VALIDATED" else "ANALYSIS_AVAILABLE",
             "detail": "learning uses only operator-attested healthy sessions from this motor"},
            cop_item,
        ]

    # ------------------------------------------------------------------ overview (the page)
    def _workflow_runs(self, mode: str) -> List[Dict[str, Any]]:
        try:
            from torqva.analysis.workflow import _RUNS
        except Exception:                                                # noqa: BLE001
            return []
        runs = [w for w in list(_RUNS.values()) if w.get("mode") == mode]
        runs.sort(key=lambda w: w.get("created_at") or w.get("started_at") or 0, reverse=True)
        return [{k: w.get(k) for k in ("id", "status", "outcome", "headline", "created_at")} | {"pattern": (w.get("pattern") or {}).get("name")} for w in runs[:5]]

    def _sim_findings(self) -> Dict[str, Any]:
        o = getattr(self.service, "orch", None)
        if o is None:
            return {}
        dec = o.records("decision")
        pred = o.records("prediction")
        out = o.records("outcome")
        cmd = o.records("command")
        return {"decision": dec[-1] if dec else None, "prediction": pred[-1] if pred else None, "outcome": out[-1] if out else None, "command": cmd[-1] if cmd else None,
                "counts": {"decisions": len(dec), "predictions": len(pred), "outcomes": len(out), "commands": len(cmd)}}

    def overview(self, mode: str) -> Dict[str, Any]:
        mode = mode.upper()
        if mode not in ("PHYSICAL", "SIMULATION"):
            raise IncidentError(400, "BAD_MODE", "mode must be PHYSICAL or SIMULATION")
        meas = self.measurements(mode)
        ready = self.readiness(mode, meas)
        incs = self.registry.list(mode, limit=50)
        open_incs = [i for i in incs if i["open"]]
        cond = self._condition(mode, meas, open_incs, incs, ready)
        sim = self._sim_findings() if mode == "SIMULATION" else {}
        runs = self._workflow_runs(mode)
        op_class = self._operating_classification(mode, meas, open_incs, ready)
        return {
            "mode": mode, "generated_at": self.wall(), "last_observed_at": self.last_observed.get(mode),
            "condition": cond, "active_incidents": len(open_incs), "readiness": ready,
            "readiness_summary": self._readiness_summary(ready),
            "operating_envelope": operating_envelope_dict(),
            "operating_classification": op_class,
            "last_assessment": (self.registry.assessments(mode, 1) or [None])[0],
            "situation": self._situation(mode, meas, open_incs, cond, ready),
            "lifecycle": self._lifecycle(mode, meas, open_incs, ready, sim, runs),
            "findings": self._findings(mode, meas, open_incs, ready, sim, runs),
            "next_steps": self._next_steps(mode, meas, open_incs, ready),
            "incidents": incs[:20], "workflow_runs": runs,
            "measurements": meas,
            "edge_digest": self._edge_digest(mode),
            "learning": self._safe(lambda: self.continuous.summary(mode)), "evaluation": self._safe(lambda: self.benchmark.summary(mode)),
        }

    def _edge_digest(self, mode: str) -> Optional[Dict[str, Any]]:
        """Fail-soft bounded Edge Neural AI + L1-L5 acoustic digest for coordinator views; never blocks or alters fault state."""
        edge = getattr(self.service, "edge_ai", None)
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
    def _safe(fn: Callable[[], Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """Page 1 shows summaries owned by Pages 7 and 8; a failure there must never take the coordinator down."""
        try:
            return fn()
        except Exception:                                      # noqa: BLE001
            return None

    @staticmethod
    def _readiness_summary(ready: List[Dict[str, Any]]) -> Dict[str, int]:
        out: Dict[str, int] = {}
        for r in ready:
            out[r["state"]] = out.get(r["state"], 0) + 1
        return out

    def _operating_classification(
        self,
        mode: str,
        meas: Dict[str, Any],
        open_incs: List[Dict[str, Any]],
        ready: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        live = bool(meas.get("running") if mode == "SIMULATION" else (meas.get("handshake") and meas.get("telemetry_fresh") and meas.get("values")))
        if not live:
            return classify_operating_severity(online=False)
        vals = meas.get("values") or {}
        cmd_st = meas.get("command_status") or {}
        fw = meas.get("firmware") or {}
        rpm_m = vals.get("rpm") or {}
        duty_m = vals.get("duty") or {}
        sp_m = vals.get("setpoint") or {}
        v_m = vals.get("voltage") or {}
        i_m = vals.get("current") or {}
        t_m = vals.get("housing") or {}
        vib_m = vals.get("vib_rms") or vals.get("vibration") or {}
        ref_r = next((r for r in ready if r.get("key") == "reference"), {})
        qualified = True if mode == "SIMULATION" else (ref_r.get("state") == "REFERENCE_VALIDATED")
        fault_evs = [i["title"] for i in open_incs if i.get("condition_active")]
        return classify_operating_severity(
            rpm=rpm_m.get("value") if rpm_m.get("source") in (M.MEASURED, M.SIMULATED) else None,
            requested_rpm=cmd_st.get("requested_rpm") if _fnum(cmd_st.get("requested_rpm")) is not None else _fnum(sp_m.get("value")),
            drive_on=(bool(_fnum(duty_m.get("value")) and float(duty_m["value"]) > 0.0)),
            duty_pct=_fnum(duty_m.get("value")),
            pwm_saturated=bool(cmd_st.get("pwm_saturated") or duty_m.get("pwm_saturated")),
            voltage_v=_fnum(v_m.get("value")) if v_m.get("source") in (M.MEASURED, M.SIMULATED) else None,
            current_a=_fnum(i_m.get("value")) if i_m.get("source") in (M.MEASURED, M.SIMULATED) else None,
            temp_c=_fnum(t_m.get("value")) if t_m.get("source") in (M.MEASURED, M.SIMULATED) else None,
            vib_rms_g=_fnum(vib_m.get("value")) if vib_m.get("source") in (M.MEASURED, M.SIMULATED) else None,
            safety_state=fw.get("state") if fw.get("state") in ("EMERGENCY_STOP", "WARNING_LIMIT", "NORMAL") else None,
            stop_reason=meas.get("stop_reason"),
            fault_evidence=fault_evs,
            qualified=qualified,
            online=True,
            rpm_valid=rpm_m.get("source") not in (M.UNAVAILABLE, M.STALE),
        )

    def _condition(self, mode: str, meas: Dict[str, Any], open_incs: List[Dict[str, Any]], incs: List[Dict[str, Any]], ready: List[Dict[str, Any]]) -> Dict[str, Any]:
        live = (meas.get("running") if mode == "SIMULATION" else (meas.get("handshake") and meas.get("telemetry_fresh") and meas.get("values")))
        now = self.wall()
        op_class = self._operating_classification(mode, meas, open_incs, ready)
        # "Currently observed" needs a recent observation: a condition last seen long ago (motor stopped, so a driven check is inconclusive, or the
        # backend restarted and lost its clearing state) stays open for review but is not reported as present. Nothing is cleared or resolved here.
        active = [i for i in open_incs if i.get("condition_active") and now - float(i.get("last_observed_at") or i.get("updated_at") or 0.0) <= CONDITION_FRESH_S]
        unrechecked = [i for i in open_incs if i.get("condition_active") and i not in active]
        recovered = [i for i in incs if i["state"] == "RECOVERED" and now - i["updated_at"] < 3600]
        if active:
            worst = "crit" if (any(i["severity"] == "crit" for i in active) or op_class["tier"] == "CRITICAL") else "warn"
            return {"state": "ABNORMAL_BEHAVIOR_DETECTED", "label": "Abnormal behaviour detected", "tone": worst,
                    "severity_tier": "CRITICAL" if worst == "crit" else "WARNING",
                    "explanation": f"{len(active)} condition(s) currently observed: " + "; ".join(i["title"] for i in active[:3])}
        if open_incs:
            extra = (f"; {len(unrechecked)} were last observed more than {int(CONDITION_FRESH_S)} s ago and have not been re-checked since "
                     "(for example the motor stopped), so they are neither present nor recovered") if unrechecked else ""
            return {"state": "INVESTIGATION_ONGOING", "label": "Investigation ongoing", "tone": "info",
                    "severity_tier": op_class["tier"] if op_class["tier"] in ("WARNING", "CRITICAL") else "NORMAL",
                    "explanation": f"{len(open_incs)} open incident(s); the condition is not currently observed, so they stay open for review" + extra}
        if not live:
            return {"state": "TELEMETRY_UNAVAILABLE", "label": "Telemetry unavailable", "tone": "off",
                    "severity_tier": "UNAVAILABLE",
                    "explanation": meas.get("reason") or "telemetry is not fresh"}
        if recovered:
            return {"state": "IMPROVEMENT_OBSERVED", "label": "Improvement observed", "tone": "ok",
                    "severity_tier": op_class["tier"],
                    "explanation": f"{recovered[0]['id']} has a recovery verdict"}
        zone = op_class.get("zone")
        if zone == "IDLE":
            # A stopped drive proves nothing about driven behaviour: neither a fault nor demonstrated health.
            return {"state": "IDLE_NOT_ASSESSED", "label": "Motor idle: driven behaviour not assessed", "tone": "info",
                    "severity_tier": op_class["tier"],
                    "explanation": "the drive is stopped, so no abnormality is evidenced but healthy behaviour under load cannot be confirmed until the motor runs"}
        if op_class["tier"] in ("WARNING", "CRITICAL"):
            why = "; ".join(op_class.get("reasons") or [])[:240]
            band_only = zone in ("LOW", "HIGH")
            return {"state": "OPERATING_RANGE_NOTICE", "label": ("Speed band notice (no fault evidenced)" if band_only else "Operating limit reached"),
                    "tone": "info" if band_only else op_class["tone"], "severity_tier": op_class["tier"],
                    "explanation": (why + "; this is the Live Monitor speed-band display tier, not an anomaly or incident" if band_only else why) or "operating classification outside the normal range"}
        if mode == "PHYSICAL" and not any(r["key"] == "reference" and r["state"] == "REFERENCE_VALIDATED" for r in ready):
            return {"state": "INSUFFICIENT_EVIDENCE", "label": "No abnormality in the available checks", "tone": "info",
                    "severity_tier": op_class["tier"],
                    "explanation": "the device rule checks pass, but no validated healthy reference exists for this motor, so normal behaviour cannot be confirmed"}
        return {"state": "NORMAL_OBSERVED", "label": "Normal observed behaviour", "tone": op_class["tone"] if op_class["tier"] != "NORMAL" else "ok",
                "severity_tier": op_class["tier"],
                "explanation": "no incident is open and the available checks pass" + (" (simulated data)" if mode == "SIMULATION" else "")}

    def _situation(self, mode: str, meas: Dict[str, Any], open_incs: List[Dict[str, Any]], cond: Dict[str, Any], ready: List[Dict[str, Any]]) -> Dict[str, Any]:
        vals = meas.get("values") or {}
        ev = [f"{m['label']}: {M.num(m['value'])} {m['unit']} ({m['source'].lower()})" for k, m in vals.items()
              if k in ("rpm", "current", "voltage", "housing", "power", "duty", "vib_rms", "vib_dom_freq", "vib_o1", "sound_dbfs", "sound_dom_freq") and m.get("value") is not None]
        limited = [r for r in ready if r["state"] in ("MODEL_VALIDATION_REQUIRED", "REFERENCE_UNAVAILABLE", "LIMITED")]
        sensor_lims: List[str] = []
        if mode == "PHYSICAL":
            sh = meas.get("sensor_health") or {}
            for w in (sh.get("warnings") or []):
                msg = w.get("message")
                if msg and msg not in sensor_lims:
                    sensor_lims.append(msg)
            if (meas.get("audio") or {}).get("clipping") or (vals.get("sound_dbfs") or {}).get("clipping"):
                sensor_lims.append("INMP441 acoustic signal clipped (saturation); relative dBFS amplitude is bounded.")
            if ((meas.get("vib") or {}).get("overruns") or 0) > 0 or ((vals.get("vib_rms") or {}).get("overruns") or 0) > 0:
                sensor_lims.append("ADXL345 FIFO sample overruns detected; vibration spectral accuracy may be degraded.")
        lims = list(dict.fromkeys(sensor_lims + [r["detail"] for r in limited]))
        if open_incs:
            top = sorted(open_incs, key=lambda i: (i["severity"] != "crit", not i.get("condition_active"), -i["updated_at"]))[0]
            return {"what": top["title"], "why": top["summary"], "evidence": ev[:6], "incident": top["id"],
                    "next": "Open the incident below to review its evidence and history, then use the specialist page it points to.",
                    "limitations": lims[:6]}
        if cond["state"] == "TELEMETRY_UNAVAILABLE":
            return {"what": "No live telemetry", "why": cond["explanation"], "evidence": [],
                    "next": "Connect the device in Hardware Manager, or review a recorded session in History." if mode == "PHYSICAL" else "Start a scenario in Scenario Studio.",
                    "limitations": []}
        return {"what": cond["label"], "why": cond["explanation"], "evidence": ev[:6],
                "next": "Run Analyze Now for a timestamped assessment, or review recorded sessions in History." if mode == "PHYSICAL" else "Run Analyze Now, or inject a fault in Scenario Studio to exercise the pipeline.",
                "limitations": lims[:6]}

    def _lifecycle(self, mode, meas, open_incs, ready, sim, runs) -> List[Dict[str, Any]]:
        rs = {r["key"]: r for r in ready}
        states = {i["state"] for i in open_incs}
        all_states = {i["state"] for i in self.registry.list(mode, limit=50)}

        def st(cap: str, evidence_state: Optional[bool]) -> str:
            r = rs.get(cap, {}).get("state", "WAITING_FOR_TELEMETRY")
            if evidence_state:
                return "active"
            if r in ("ANALYSIS_AVAILABLE", "REFERENCE_VALIDATED"):
                return "available"
            if r in ("WAITING_FOR_TELEMETRY",):
                return "waiting"
            return "limited"

        tel = rs.get("telemetry", {})
        return [
            {"key": "collect", "label": "Data collection", "page": "live", "state": "active" if tel.get("state") in ("ANALYSIS_AVAILABLE", "LIMITED") else "waiting", "detail": tel.get("detail")},
            {"key": "detect", "label": "Anomaly detection", "page": "diagnostics", "state": st("detection", bool(open_incs and mode == "SIMULATION") or any(i.get("condition_active") for i in open_incs)),
             "detail": f"{len(open_incs)} open incident(s)" if open_incs else rs.get("detection", {}).get("detail")},
            {"key": "predict", "label": "Failure prediction", "page": "predictions", "state": st("prediction", bool(sim.get("prediction"))),
             "detail": f"{sim['counts']['predictions']} prediction record(s)" if sim.get("prediction") else rs.get("prediction", {}).get("detail")},
            {"key": "investigate", "label": "Investigation", "page": "tests", "state": st("investigation", "UNDER_INVESTIGATION" in states or bool(runs)),
             "detail": f"latest test workflow {runs[0]['id']}: {str(runs[0]['status']).lower()}" if runs else rs.get("investigation", {}).get("detail")},
            {"key": "recommend", "label": "Recommendations", "page": "interventions", "state": st("recommendation", "RECOMMENDATION_AVAILABLE" in states),
             "detail": rs.get("recommendation", {}).get("detail")},
            {"key": "intervene", "label": "Intervention", "page": "interventions", "state": "active" if "ACTION_RECORDED" in states else ("complete" if all_states & {"RECOVERY_MONITORING", "RECOVERED", "UNRESOLVED", "INCONCLUSIVE"} else "not_started"),
             "detail": "an action is recorded on an open incident" if "ACTION_RECORDED" in states else (
                 "an action was recorded; its outcome is being or has been verified" if all_states & {"RECOVERY_MONITORING", "RECOVERED", "UNRESOLVED", "INCONCLUSIVE"} else "no intervention recorded on an open incident")},
            {"key": "verify", "label": "Recovery verification", "page": "recovery", "state": "active" if "RECOVERY_MONITORING" in states else ("complete" if all_states & {"RECOVERED", "UNRESOLVED", "INCONCLUSIVE"} else st("recovery", None)),
             "detail": rs.get("recovery", {}).get("detail")},
            {"key": "learn", "label": "Learning", "page": "learning", "state": st("learning", None), "detail": rs.get("learning", {}).get("detail")},
        ]

    def _findings(self, mode, meas, open_incs, ready, sim, runs) -> List[Dict[str, Any]]:
        rs = {r["key"]: r for r in ready}
        out = []
        active = [i for i in open_incs if i.get("condition_active")]
        anom_snap = None
        if hasattr(self, "anomaly"):
            try:
                anom_snap = self.anomaly.state(mode)
            except Exception:  # noqa: BLE001
                anom_snap = None
        top_anom = ((anom_snap or {}).get("anomalies") or [None])[0]
        if active:
            det_head = active[0]["title"]
            det_det = active[0]["summary"]
            det_tone = "crit" if any(i["severity"] == "crit" for i in active) else "warn"
        elif top_anom:
            det_head = top_anom["title"]
            det_det = top_anom["summary"]
            det_tone = "crit" if top_anom.get("severity") == "crit" else ("warn" if top_anom.get("severity") == "warn" else "info")
        else:
            det_head = "No condition currently observed" if rs.get("telemetry", {}).get("state") != "WAITING_FOR_TELEMETRY" else "Waiting for telemetry"
            det_det = (anom_snap or {}).get("summary", {}).get("why") or rs.get("detection", {}).get("detail")
            det_tone = "info"
        out.append({"key": "detection", "label": "Detection", "page": "diagnostics", "tone": det_tone,
                    "headline": det_head,
                    "detail": det_det, "incident": active[0]["id"] if active else (top_anom.get("incident_id") if top_anom else None),
                    "source": "MEASURED" if mode == "PHYSICAL" else "SIMULATED"})
        p = sim.get("prediction")
        pred_snap = None
        if hasattr(self, "prediction"):
            try:
                pred_snap = self.prediction.state(mode)
            except Exception:  # noqa: BLE001
                pred_snap = None
        act_warns = [w for w in ((pred_snap or {}).get("warnings") or []) if w.get("state") in ("newly_generated", "active", "increasing_concern", "decreasing_concern")]
        if act_warns:
            w0 = act_warns[0]
            # A stored forecast can be older than the newest reading (paused or fast simulation): its crossing time may already lie in the past.
            now_t = meas.get("sim_t") if mode == "SIMULATION" else meas.get("last_rx_unix")
            cross_at = w0.get("estimated_crossing_at")
            passed = now_t is not None and cross_at is not None and float(now_t) > float(cross_at)
            when = "in an older forecast; that time has passed" if passed else f"(~+{w0.get('estimated_crossing_h_s')} s)"
            out.append({"key": "prediction", "label": "Prediction", "page": "predictions", "tone": "warn" if w0.get("severity") == "warn" else "info", "source": "PREDICTED",
                        "headline": f"Potential {w0.get('label', w0.get('signal', '')).lower()} crossing {when}" if w0.get("estimated_crossing_h_s") is not None else "Predictive warning active",
                        "detail": w0.get("summary") or (pred_snap or {}).get("summary", {}).get("why"),
                        "incident": w0.get("incident_id")})
        elif p:
            out.append({"key": "prediction", "label": "Prediction", "page": "predictions", "tone": "info", "source": "PREDICTED",
                        "headline": f"{str(p.get('action', '')).replace('_', ' ').lower()}: risk {p.get('risk'):.2f}" if _fnum(p.get("risk")) is not None else "Prediction recorded",
                        "detail": f"{p.get('status')}; validated by intervention experiments: {'yes' if p.get('validated_by_experiments') else 'no'}"})
        elif pred_snap and pred_snap.get("online") and pred_snap.get("max_supported_horizon_s", 0) > 0:
            out.append({"key": "prediction", "label": "Prediction", "page": "predictions", "tone": "info", "source": "PREDICTED",
                        "status": "MONITORING", "headline": (pred_snap.get("overall") or {}).get("label") or "Forecasting active",
                        "detail": (pred_snap.get("summary") or {}).get("why")})
        else:
            out.append({"key": "prediction", "label": "Prediction", "page": "predictions", "tone": "off", "source": None,
                        "status": "AWAITING DATA", "headline": "Awaiting data", "detail": rs.get("prediction", {}).get("detail")})
        inv_snap = None
        if hasattr(self, "investigation"):
            try:
                inv_snap = self.investigation.state(mode)
            except Exception:  # noqa: BLE001
                inv_snap = None
        lead_hyp = ((inv_snap or {}).get("hypotheses") or [None])[0]
        d = sim.get("decision")
        if lead_hyp and (open_incs or lead_hyp.get("category") != "unknown_insufficient_evidence"):
            inv_tone = "crit" if lead_hyp.get("status") == "STRONGLY_SUPPORTED" else ("warn" if lead_hyp.get("status") in ("SUPPORTED", "SUSPECTED") else "info")
            out.append({"key": "investigation", "label": "Investigation", "page": "tests", "tone": inv_tone, "source": "DERIVED",
                        "headline": lead_hyp.get("title") or "Under investigation",
                        "detail": f"{lead_hyp.get('qualitative_support', 'assessed')} ({len((inv_snap or {}).get('hypotheses') or [])} competing); " + ((inv_snap or {}).get("summary") or {}).get("next", ""),
                        "incident": lead_hyp.get("incident_id")})
        elif d:
            out.append({"key": "investigation", "label": "Investigation", "page": "tests", "tone": "warn" if d.get("verdict") not in ("ACT", None) else "info", "source": "DERIVED",
                        "headline": f"Decision {str(d.get('verdict')).replace('_', ' ').lower()}", "detail": d.get("reason") or "; ".join(d.get("reasons") or [])})
        else:
            out.append({"key": "investigation", "label": "Investigation", "page": "tests", "tone": "info" if open_incs else "off", "source": None,
                        "headline": f"{len(open_incs)} open incident(s)" if open_incs else "Nothing under investigation",
                        "detail": (f"latest test workflow {runs[0]['id']}: {runs[0].get('headline') or runs[0]['status']}" if runs else rs.get("investigation", {}).get("detail"))})
        rec_snap = None
        if hasattr(self, "recommendation"):
            try:
                rec_snap = self.recommendation.state(mode)
            except Exception:  # noqa: BLE001
                rec_snap = None
        top_rec = ((rec_snap or {}).get("recommendations") or [None])[0]
        ds = (rec_snap or {}).get("decision_summary") or {}
        if top_rec:
            rec_tone = "crit" if top_rec.get("execution_eligibility") == "PHYSICAL_EXECUTION_NOT_VALIDATED" and open_incs else ("warn" if open_incs else "info")
            rec_head = top_rec.get("title") or "Corrective option available"
            sel_st = ds.get("selected_status")
            pend_v = ds.get("pending_verification_count") or 0
            rec_det = (
                f"{ds.get('available_options', 1)} option(s) ranked ({top_rec.get('category', '').replace('_', ' ')})"
                + (f"; status {str(sel_st).replace('_', ' ')}" if sel_st else "")
                + (f"; {pend_v} awaiting recovery verification" if pend_v else "")
            )
            out.append({"key": "recommendation", "label": "Corrective options", "page": "interventions", "tone": rec_tone,
                        "source": "DERIVED", "headline": rec_head, "detail": rec_det, "incident": top_rec.get("incident_id")})
        else:
            out.append({"key": "recommendation", "label": "Corrective options", "page": "interventions", "tone": "info" if (d and d.get("proposal")) else "off",
                        "source": "DERIVED" if d and d.get("proposal") else None,
                        "headline": _proposal_headline(d.get("proposal")) if d and d.get("proposal") else "No corrective option recorded",
                        "detail": ((d["proposal"].get("rationale") if isinstance(d["proposal"], dict) else None) or "a corrective proposal is recorded")
                        if d and d.get("proposal") else rs.get("recommendation", {}).get("detail")})
        verdicts = [i for i in self.registry.list(mode, limit=50) if i["state"] in ("RECOVERED", "UNRESOLVED", "INCONCLUSIVE")]
        rec6_snap = None
        if hasattr(self, "recovery"):
            try:
                rec6_snap = self.recovery.state(mode)
            except Exception:  # noqa: BLE001
                rec6_snap = None
        ov6 = (rec6_snap or {}).get("overall") or {}
        rec6_v = ov6.get("verdict")
        o = sim.get("outcome")
        if rec6_v and rec6_v != "WAITING_FOR_INTERVENTION":
            r6_tone = ov6.get("tone") or "info"
            out.append({"key": "recovery", "label": "Recovery", "page": "recovery", "tone": r6_tone,
                        "source": "SIMULATED" if mode == "SIMULATION" else "MEASURED",
                        "headline": f"{(rec6_snap.get('selected_intervention_id') or 'Intervention')}: {rec6_v.replace('_', ' ').lower()}",
                        "detail": ov6.get("label") or rs.get("recovery", {}).get("detail"),
                        "incident": (rec6_snap.get("current_record") or {}).get("incident_id")})
        else:
            out.append({"key": "recovery", "label": "Recovery", "page": "recovery",
                        "tone": ("ok" if verdicts[0]["state"] == "RECOVERED" else "warn") if verdicts else "info",
                        "status": "VERDICT RECORDED" if verdicts else ("AWAITING INTERVENTION" if rs.get("recovery", {}).get("state") != "WAITING_FOR_TELEMETRY" else "AWAITING DATA"),
                        "source": ("SIMULATED" if mode == "SIMULATION" else "MEASURED") if verdicts else None,
                        "headline": f"{verdicts[0]['id']}: {verdicts[0]['state'].lower()}" if verdicts else ("Awaiting intervention" if rs.get("recovery", {}).get("state") != "WAITING_FOR_TELEMETRY" else "Awaiting data"),
                        "detail": (str(o.get("verdict") or o.get("status") or "")[:160] if o else None) or rs.get("recovery", {}).get("detail")})
        return out

    def _next_steps(self, mode, meas, open_incs, ready) -> List[Dict[str, Any]]:
        steps: List[Dict[str, Any]] = []
        rs = {r["key"]: r for r in ready}
        for i in [i for i in open_incs if i.get("condition_active")][:2]:
            sig = i["signature"]
            if sig.startswith("SENSOR_"):
                steps.append({"id": f"sensor-{i['id']}", "label": f"Check the {i['title'].split(' not available')[0].lower()} wiring and readings", "why": i["summary"], "action": {"type": "navigate", "page": "live"}, "incident": i["id"]})
            elif sig == "NO_SHAFT_RESPONSE":
                steps.append({"id": f"supply-{i['id']}", "label": "Check the motor supply and driver connection", "why": i["summary"], "action": {"type": "navigate", "page": "device"}, "incident": i["id"]})
            else:
                steps.append({"id": f"inv-{i['id']}", "label": f"Investigate {i['id']}", "why": i["summary"], "action": {"type": "incident", "id": i["id"]}, "incident": i["id"]})
        if open_incs:
            steps.append({"id": "investigate", "label": "Investigate root cause", "why": f"{len(open_incs)} open incident(s)", "action": {"type": "navigate", "page": "tests"}})
            steps.append({"id": "options", "label": "Review corrective options", "why": "see what the decision layer proposes for the open incident", "action": {"type": "navigate", "page": "interventions"}})
        if any(i["state"] in ("ACTION_RECORDED", "RECOVERY_MONITORING") for i in open_incs):
            steps.append({"id": "recovery", "label": "Review recovery", "why": "an intervention is recorded on an open incident", "action": {"type": "navigate", "page": "recovery"}})
        if rs.get("telemetry", {}).get("state") == "WAITING_FOR_TELEMETRY":
            steps.append({"id": "connect", "label": "Connect the device" if mode == "PHYSICAL" else "Start a simulation scenario", "why": rs["telemetry"]["detail"],
                          "action": {"type": "navigate", "page": "device" if mode == "PHYSICAL" else "scenario"}})
            steps.append({"id": "history", "label": "Diagnose a recorded session", "why": "recorded sessions can be analysed without live telemetry", "action": {"type": "history"}})
        if mode == "PHYSICAL" and rs.get("reference", {}).get("state") in ("REFERENCE_UNAVAILABLE", "LEARNING_CANDIDATE"):
            steps.append({"id": "reference", "label": "Prepare a healthy reference", "why": rs["reference"]["detail"], "action": {"type": "navigate", "page": "learning"}})
        if not steps or rs.get("telemetry", {}).get("state") in ("ANALYSIS_AVAILABLE", "LIMITED"):
            steps.append({"id": "analyze", "label": "Analyze now", "why": "record a timestamped assessment of the current evidence", "action": {"type": "analyze"}})
        seen, uniq = set(), []
        for s in steps:
            if s["id"] not in seen:
                seen.add(s["id"])
                uniq.append(s)
        return uniq[:6]

    # ------------------------------------------------------------------ Analyze Now (manual mode B): passive, never operates the motor
    def analyze(self, mode: str, user: str) -> Dict[str, Any]:
        mode = mode.upper()
        stages: List[Dict[str, Any]] = []

        def stage(name: str, fn: Callable[[], Tuple[str, str]]) -> None:
            t0 = self.wall()
            try:
                status, detail = fn()
            except Exception as e:                                       # noqa: BLE001 - a failing stage is reported, never hidden
                status, detail = "failed", f"{type(e).__name__}: {e}"
            stages.append({"stage": name, "status": status, "detail": detail, "started_at": t0, "finished_at": self.wall()})

        box: Dict[str, Any] = {}

        def read():
            box["meas"] = m = self.measurements(mode)
            if mode == "PHYSICAL":
                if not (m.get("handshake") and m.get("telemetry_fresh")):
                    return "unavailable", m.get("reason") or "telemetry is not fresh"
                return "completed", f"{len(m['availability'].get(M.MEASURED, []))} measured, {len(m['availability'].get(M.COMMANDED, []))} commanded signals"
            return ("completed", f"simulated sample at t = {m['sim_t']:.0f} s") if m.get("sim_t") is not None else ("unavailable", m.get("reason"))

        def quality():
            vals = box["meas"].get("values") or {}
            if not vals:
                return "unavailable", "no values to validate"
            bad = {k: v["source"] for k, v in vals.items() if v["source"] in (M.UNAVAILABLE, M.STALE) and k in PRIMARY}
            return ("limited", "not measured: " + ", ".join(f"{k} ({s.lower()})" for k, s in bad.items())) if bad else ("completed", "every primary signal is fresh and valid")

        def derived():
            vals = box["meas"].get("values") or {}
            ok = [k for k in ("power", "energy", "heating_rate", "speed_stability", "accel_variability") if vals.get(k, {}).get("source") in (M.DERIVED, M.SIMULATED)]
            no = [k for k in ("power", "energy", "heating_rate", "speed_stability") if k not in ok]
            if not vals:
                return "unavailable", "no values"
            return ("completed" if not no else "limited"), (f"available: {', '.join(ok) or 'none'}" + (f"; unavailable: {', '.join(no)}" if no else ""))

        def rules():
            r = self.observe(mode)
            box["obs"] = r
            if not r.get("checked"):
                return "unavailable", r.get("reason") or "not checked"
            return "completed", (f"conditions observed: {', '.join(r['fired'])}" if r["fired"] else "no rule fired")

        def reference():
            if mode == "SIMULATION":
                return "completed", "simulation detector baseline (simulated)"
            rr = self._references()["readiness"]
            return ("completed" if rr["state"] == "ACTIVE" else "unavailable"), f"reference readiness: {rr['state'].replace('_', ' ').lower()} ({rr['detail']})"

        def specialists():
            ready = self.readiness(mode, box.get("meas"))
            box["ready"] = ready
            lim = [r["label"] for r in ready if r["state"] in ("MODEL_VALIDATION_REQUIRED", "REFERENCE_UNAVAILABLE", "INSUFFICIENT_EVIDENCE", "WAITING_FOR_TELEMETRY")]
            return ("limited" if lim else "completed"), ("limited: " + ", ".join(lim)) if lim else "every capability has the data it needs"

        for name, fn in (("Read telemetry", read), ("Validate data quality", quality), ("Derived measurements", derived), ("Device rule checks", rules),
                         ("Healthy reference", reference), ("Specialist readiness", specialists)):
            stage(name, fn)
        ov = self.overview(mode)
        rec = self.registry.add_assessment(mode, {
            "kind": "manual", "requested_by": user, "at": self.wall(), "stages": stages, "condition": ov["condition"],
            "open_incidents": [i["id"] for i in ov["incidents"] if i["open"]], "fired": (box.get("obs") or {}).get("fired", []),
            "unavailable": [r["label"] for r in ov["readiness"] if r["state"] in ("MODEL_VALIDATION_REQUIRED", "REFERENCE_UNAVAILABLE", "WAITING_FOR_TELEMETRY", "INSUFFICIENT_EVIDENCE")],
            "summary": ov["situation"],
        })
        return {"assessment": rec, "overview": ov}

    # ------------------------------------------------------------------ historical diagnosis (mode C)
    def _sessions_dir(self) -> Path:
        if self.sessions_dir is not None:
            return Path(self.sessions_dir)
        from torqva.telemetry.recording import recorder
        return Path(recorder.base_dir)

    def _audit(self):
        from torqva.intelligence.recordings import RecordingAudit
        if getattr(self, "_rec_audit", None) is None or self._rec_audit.dirs != [self._sessions_dir()]:
            manifest = None if self.sessions_dir is not None else (Path(__file__).resolve().parents[2] / "data" / "recording_manifest.json")
            self._rec_audit = RecordingAudit(manifest, [self._sessions_dir()])
        return self._rec_audit

    def sessions(self, mode: str, include_excluded: bool = False) -> List[Dict[str, Any]]:
        """Recorded sessions of ``mode``. Test-generated, development and unknown-origin recordings are excluded from production history by default
        (logical exclusion from the audit manifest; the files are untouched); ``include_excluded`` lists them with their classification."""
        mode = mode.upper()
        base = self._sessions_dir()
        out = []
        if not base.exists():
            return out
        import json
        excluded = 0
        for p in sorted(base.iterdir(), reverse=True):
            meta_p = p / "session.json"
            if not p.is_dir() or not meta_p.is_file():
                continue
            try:
                meta = json.loads(meta_p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if str(meta.get("mode", "")).upper() != mode:
                continue
            cl = self._audit().lookup(p)
            if not include_excluded and not cl["allowed"].get("history"):
                excluded += 1
                continue
            out.append({"id": meta.get("session_id") or p.name, "mode": mode, "start": meta.get("started_at_unix"), "end": meta.get("stopped_at_unix"),
                        "duration_s": meta.get("duration_s"), "readings": meta.get("sample_count"), "events": meta.get("event_count"),
                        "active": meta.get("stopped_at_unix") is None, "class": cl["class"], "class_reason": cl["reason"], "allowed": cl["allowed"]})
        self.last_sessions_excluded = excluded
        return out[:200]

    def analyze_session(self, mode: str, sid: str, user: str, include_excluded: bool = False) -> Dict[str, Any]:
        mode = mode.upper()
        from torqva.telemetry.recording_workspace import validate_session_id      # also rejects drive-relative ids such as "D:x", which replace the base directory on Windows
        if not validate_session_id(sid):
            raise IncidentError(400, "BAD_SESSION", "invalid session id")
        d = self._sessions_dir() / sid
        meta_p, rd = d / "session.json", d / "readings.csv"
        if not meta_p.is_file() or not rd.is_file():
            raise IncidentError(404, "NOT_FOUND", f"no recorded session {sid}")
        import json
        meta = json.loads(meta_p.read_text(encoding="utf-8"))
        if str(meta.get("mode", "")).upper() != mode:
            raise IncidentError(404, "WRONG_MODE", f"{sid} is not a {mode.lower()} session")
        cl = self._audit().lookup(d)
        if not include_excluded and not cl["allowed"].get("history"):
            raise IncidentError(409, "EXCLUDED_RECORDING", f"{sid} is excluded from production history ({cl['class'].replace('_', ' ').lower()}: {cl['reason']}); "
                                "request it explicitly to inspect it")
        res = analyze_readings(rd, d / "events.csv", simulated=(mode == "SIMULATION"))
        # Only a recording that carries a provenance block naming a handshaken physical device is MEASURED physical data.
        res["source"] = "SIMULATED" if cl["class"] == "SIMULATION" else ("MEASURED" if cl["class"] == "VERIFIED_PHYSICAL" else "UNVERIFIED_RECORDING")
        res["classification"] = {"class": cl["class"], "reason": cl["reason"], "evidence": cl["evidence"], "allowed": cl["allowed"]}
        rec = self.registry.add_assessment(mode, {"kind": "historical", "session": sid, "requested_by": user, "at": self.wall(), **res,
                                                  "report_url": f"/recording/sessions/{sid}/report"})
        return rec


def _proposal_headline(p: Any) -> str:
    """A decision proposal in words ("Reduce speed to 910 rpm"), never its raw dictionary."""
    if not isinstance(p, dict):
        return "Corrective proposal recorded"
    act = str(p.get("action") or "action").replace("_", " ").lower().capitalize()
    rpm = _fnum((p.get("params") or {}).get("rpm"))
    return f"{act} to {rpm:.0f} rpm" if rpm is not None else act


# ------------------------------------------------------------------------------------------------ recorded-session analysis (pure, tested)

COLS = {"rpm": ("rpm[rpm]", "rpm_valid"), "current": ("current[A]", "current_valid"), "voltage": ("voltage[V]", "voltage_valid"),
        "power": ("power[W]", "power_valid"), "housing": ("housing_temp[C]", "housing_temp_valid"), "duty": ("duty[%]", "duty_valid")}


def analyze_readings(readings: Path, events: Optional[Path] = None, simulated: bool = False) -> Dict[str, Any]:
    """Deterministic diagnosis of one recorded session from its readings.csv. Invalid cells stay missing; nothing is interpolated."""
    rows: List[Dict[str, Optional[float]]] = []
    with open(readings, newline="", encoding="utf-8") as fh:
        rd = csv.DictReader(fh)
        for r in rd:
            t = _fnum(r.get("time_s"))
            if t is None:
                continue
            row: Dict[str, Optional[float]] = {"t": t}
            for k, (c, vflag) in COLS.items():
                row[k] = _fnum(r.get(c)) if r.get(vflag) == "1" else None
            rows.append(row)
    src = "SIMULATED" if simulated else "MEASURED"
    # Real recordings stamp rows with Unix time. Some files mix seconds-since-start with Unix time (recordings written by the test suite); the
    # minority time base is dropped and reported, so a duration is never computed across two clocks.
    time_note = None
    if rows:
        absolute = [r for r in rows if r["t"] >= 1e9]
        relative = [r for r in rows if r["t"] < 1e9]
        if absolute and relative:
            keep, drop = (absolute, relative) if len(absolute) >= len(relative) else (relative, absolute)
            time_note = (f"the recording mixes two time bases (Unix time and seconds since start); {len(drop)} of {len(rows)} rows on the minority base were excluded"
                         + ("; most rows use seconds since start, which real device recordings do not" if keep is relative else ""))
            rows = keep
    if not rows:
        return {"samples": 0, "findings": [{"rule": "data", "tone": "off", "summary": "the recording has no readings"}], "signals": {}, "source": src}
    t0, t1 = rows[0]["t"], rows[-1]["t"]
    sig: Dict[str, Any] = {}
    for k in COLS:
        vals = [r[k] for r in rows if r[k] is not None]
        sig[k] = {"valid_fraction": round(len(vals) / len(rows), 3), "min": min(vals) if vals else None, "max": max(vals) if vals else None,
                  "mean": (sum(vals) / len(vals)) if vals else None, "n": len(vals)}
    findings: List[Dict[str, Any]] = []
    if time_note:
        findings.append({"rule": "data", "tone": "warn", "summary": time_note})
    commanded = [r for r in rows if (r["duty"] or 0) > 0]
    cmd_s = 0.0
    for a, b in zip(rows, rows[1:]):
        if (a["duty"] or 0) > 0 and 0 < b["t"] - a["t"] <= M.FAST_STALE_S:
            cmd_s += b["t"] - a["t"]
    if not commanded:
        findings.append({"rule": "drive", "tone": "info", "summary": "the drive was not commanded during this recording (duty 0 % throughout)"})
    else:
        moving = [r for r in commanded if (r["rpm"] or 0) > 0]
        if not moving and all(r["rpm"] is not None for r in commanded):
            v = [r["voltage"] for r in commanded if r["voltage"] is not None]
            vmax = max(v) if v else None
            v_min_rec, _, _ = M.resolve_voltage_bounds(history=rows)
            why = (f"; measured bus voltage stayed at or below {vmax:.2f} V, under the {v_min_rec:.1f} V low-voltage threshold, so the motor supply was probably off"
                   if vmax is not None and vmax < v_min_rec else "")
            findings.append({"rule": "R4", "tone": "warn", "summary": f"duty up to {max(r['duty'] for r in commanded):.0f} % was commanded for {cmd_s:.0f} s but measured speed stayed 0 rpm{why}"})
        elif moving:
            rpms = [r["rpm"] for r in moving]
            findings.append({"rule": "drive", "tone": "info", "summary": f"the shaft turned for part of the recording: measured {min(rpms):.0f}–{max(rpms):.0f} rpm while commanded"})
            max_rpm = max(rpms)
            if max_rpm >= OVERSPEED_PROTECT_RPM:
                findings.append({"rule": "overspeed", "tone": "crit", "summary": f"shaft speed reached {max_rpm:.0f} rpm (>= {OVERSPEED_PROTECT_RPM:.0f} rpm overspeed protection limit)"})
            elif max_rpm > NOMINAL_RPM_MAX:
                findings.append({"rule": "overspeed", "tone": "warn", "summary": f"shaft speed reached {max_rpm:.0f} rpm (> {NOMINAL_RPM_MAX:.0f} rpm nominal ceiling)"})
        for k in PRIMARY:
            miss = [r for r in commanded if r[k] is None]
            if miss:
                findings.append({"rule": "R3", "tone": "warn", "summary": f"{M.LABELS[k][0].lower()} was invalid in {len(miss)} of {len(commanded)} samples while the drive was commanded"})
    e = integrate_energy_rows(rows)
    hr = M.heating_rate([(r["t"], r["housing"]) for r in rows], window_s=1e9)
    derived = {"energy_j": round(e["energy_j"], 2) if e["covered_s"] > 0 else None, "energy_covered_s": round(e["covered_s"], 1),
               "heating_rate_c_per_min": round(hr["value"], 4) if hr.get("available") else None,
               "heating_rate_stderr": round(hr["stderr"], 4) if hr.get("available") else None, "heating_rate_reason": None if hr.get("available") else hr.get("reason")}
    ev_list: List[Dict[str, Any]] = []
    if events is not None and events.is_file():
        with open(events, newline="", encoding="utf-8") as fh:
            for r in list(csv.DictReader(fh))[:200]:
                ev_list.append({k: r.get(k) for k in r.keys()})
    return {"samples": len(rows), "start_unix": t0, "end_unix": t1, "duration_s": round(t1 - t0, 1), "commanded_s": round(cmd_s, 1), "signals": sig,
            "derived": derived, "findings": findings, "events": ev_list, "source": src,
            "basis": "readings.csv as recorded; invalid cells are missing, never interpolated or zero-filled"}


def integrate_energy_rows(rows: List[Dict[str, Optional[float]]]) -> Dict[str, Any]:
    pts = [(r["t"], (r["voltage"] * r["current"]) if r.get("voltage") is not None and r.get("current") is not None else None) for r in rows]
    return M.integrate_energy(pts)
