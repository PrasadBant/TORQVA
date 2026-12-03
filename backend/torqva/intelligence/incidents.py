"""One incident registry shared by every intelligence page.

* One primary incident id per diagnostic problem: ``PHY-INC-0001`` (physical) or ``SIM-INC-0001`` (simulation). The prefix is the mode, and every read
  is mode-checked, so a physical page can never receive a simulation incident or the reverse.
* Deduplication: while an incident for a signature (for example "speed sensor invalid while driving") is open, the same signal updates that incident
  instead of opening another.
* The lifecycle below is informational, not a compulsory sequence: any state can follow any other when evidence says so, and incidents can be reopened.
* An incident is never resolved because the motor stopped or the link dropped: those are recorded as events. Only recovery evidence (or an operator,
  recorded by name) sets a verdict.
* Persistence: a JSON file written atomically (the same pattern as the Wi-Fi provisioning job history). The in-memory SQLite store is not used because it
  is recreated at every backend start.
"""
from __future__ import annotations

import copy
import json
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from torqva.intelligence.snapshots import clone, write_json_atomic

LIFECYCLE = ("DETECTED", "UNDER_INVESTIGATION", "RECOMMENDATION_AVAILABLE", "ACTION_RECORDED", "RECOVERY_MONITORING", "RECOVERED", "UNRESOLVED", "INCONCLUSIVE")
VERDICTS = ("RECOVERED", "UNRESOLVED", "INCONCLUSIVE")
MODES = {"PHYSICAL": "PHY", "SIMULATION": "SIM"}
NOTE_KINDS = ("observation", "decision", "intervention")
MAX_EVIDENCE = 60
MAX_EVENTS = 200
MAX_INCIDENTS = 500
MAX_ASSESSMENTS = 50


class IncidentError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def _mode(mode: str) -> str:
    m = (mode or "").upper()
    if m not in MODES:
        raise IncidentError(400, "BAD_MODE", "mode must be PHYSICAL or SIMULATION")
    return m


class IncidentRegistry:
    def __init__(self, path: Optional[Path] = None, wall: Callable[[], float] = time.time):
        self.path = Path(path) if path else None
        self.wall = wall
        self._mu = threading.RLock()
        self._inc: Dict[str, Dict[str, Any]] = {}
        self._seq: Dict[str, int] = {m: 0 for m in MODES}
        self._assess: Dict[str, List[Dict[str, Any]]] = {m: [] for m in MODES}
        self._last_flush = 0.0
        self._load()

    # ------------------------------------------------------------------ persistence
    def _load(self) -> None:
        if self.path is None or not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            for inc in data.get("incidents", []):
                if isinstance(inc, dict) and isinstance(inc.get("id"), str) and inc.get("mode") in MODES:
                    self._inc[inc["id"]] = inc
            for m in MODES:
                self._seq[m] = int((data.get("seq") or {}).get(m, 0))
                self._assess[m] = list((data.get("assessments") or {}).get(m, []))[-MAX_ASSESSMENTS:]
        except (OSError, ValueError, TypeError):
            try:
                self.path.replace(self.path.with_suffix(".corrupt"))     # keep the unreadable file for inspection; start clean
            except OSError:
                pass

    def _touch(self, min_interval_s: float = 30.0) -> None:
        """Persist an in-place update (last seen time) at most every ``min_interval_s``: a sustained condition does not rewrite the file each second."""
        if self.wall() - self._last_flush >= min_interval_s:
            self._flush()

    def _flush(self) -> None:
        self._last_flush = self.wall()
        if self.path is None:
            return
        items = sorted(self._inc.values(), key=lambda i: i["opened_at"])[-MAX_INCIDENTS:]
        data = {"version": 1, "seq": self._seq, "incidents": items, "assessments": self._assess}
        try:
            write_json_atomic(self.path, data, prefix="torqva_inc_")
        except OSError:
            pass                                                       # best effort: the in-memory registry stays authoritative for this run

    # ------------------------------------------------------------------ helpers
    def _event(self, inc: Dict[str, Any], kind: str, summary: str, evidence_ref: Optional[str] = None, at: Optional[float] = None, **extra: Any) -> Dict[str, Any]:
        ev = {"id": f"{inc['id']}-E{len(inc['events']) + 1:03d}", "at": at if at is not None else self.wall(), "kind": kind, "summary": summary,
              "evidence_ref": evidence_ref, **{k: v for k, v in extra.items() if v is not None}}
        inc["events"].append(ev)
        del inc["events"][:-MAX_EVENTS]
        inc["updated_at"] = ev["at"]
        return ev

    def _evidence(self, inc: Dict[str, Any], item: Dict[str, Any]) -> str:
        n = inc.get("_ev_n", 0) + 1
        inc["_ev_n"] = n
        eid = f"{inc['id']}-EV{n:03d}"
        inc["evidence"].append({"id": eid, "at": item.get("at", self.wall()), **item})
        del inc["evidence"][:-MAX_EVIDENCE]
        return eid

    def _get(self, mode: str, incident_id: str) -> Dict[str, Any]:
        m = _mode(mode)
        inc = self._inc.get(incident_id)
        if inc is None:
            raise IncidentError(404, "NOT_FOUND", f"no incident {incident_id}")
        if inc["mode"] != m:
            raise IncidentError(404, "WRONG_MODE", f"{incident_id} is not a {m.lower()} incident")   # same answer shape as not found: modes never mix
        return inc

    @staticmethod
    def public(inc: Dict[str, Any]) -> Dict[str, Any]:
        return clone({k: v for k, v in inc.items() if not k.startswith("_")})

    # ------------------------------------------------------------------ signals from detectors
    def signal(self, mode: str, signature: str, *, title: str, summary: str, severity: str, evidence: Dict[str, Any], device_id: Optional[str] = None,
               session: Optional[str] = None, links: Optional[Dict[str, Any]] = None, state: Optional[str] = None) -> Dict[str, Any]:
        """A detector observed ``signature``. Opens an incident, or updates the open one with the same signature (deduplication).
        A new evidence item and event are added only when the evidence ``key`` changed or the condition had cleared. The key is the stable part of
        the evidence (rule, signal, source, coarse condition), never a counter such as hold time or age, so a sustained condition updates
        ``last_observed_at`` / ``observed_for_s`` in place and does not flood the history (checked over 300 ticks in the tests)."""
        m = _mode(mode)
        with self._mu:
            inc = next((i for i in self._inc.values() if i["mode"] == m and i["signature"] == signature and i["open"]
                        and (device_id is None or i.get("device_id") in (None, device_id))), None)
            now = self.wall()
            if inc is None:
                self._seq[m] += 1
                iid = f"{MODES[m]}-INC-{self._seq[m]:04d}"
                inc = {"id": iid, "mode": m, "signature": signature, "title": title, "summary": summary, "severity": severity, "device_id": device_id,
                       "session": session, "opened_at": now, "updated_at": now, "state": state or "DETECTED", "open": True, "condition_active": True,
                       "last_observed_at": now, "condition_since": now, "observed_for_s": 0.0, "evidence": [], "events": [], "notes": [], "links": dict(links or {}),
                       "learning": {"eligible": False, "reason": "only incidents with a verified recovery verdict can be considered for learning"}}
                self._inc[iid] = inc
                eid = self._evidence(inc, evidence)
                self._event(inc, "detected", summary, eid)
            else:
                key = evidence.get("key", evidence.get("summary"))
                last = inc["evidence"][-1] if inc["evidence"] else None
                changed = (last.get("key", last.get("summary")) != key) if last else True
                event_added = changed or not inc["condition_active"] or bool(state and state != inc["state"]) or bool(links and any(inc["links"].get(k) != v for k, v in links.items()))
                inc["last_observed_at"] = now
                inc["summary"], inc["severity"], inc["title"] = summary, severity, title
                if links:
                    for k, v in links.items():
                        inc["links"][k] = v
                if not inc["condition_active"]:
                    inc["condition_active"] = True
                    inc["condition_since"] = now
                    eid = self._evidence(inc, evidence)
                    self._event(inc, "observed_again", f"Observed again: {summary}", eid)
                elif changed:
                    eid = self._evidence(inc, evidence)
                    self._event(inc, "evidence_updated", summary, eid)
                if state and state != inc["state"]:
                    old = inc["state"]
                    inc["state"] = state
                    self._event(inc, "state_changed", f"{old.replace('_', ' ').lower()} → {state.replace('_', ' ').lower()}")
                inc["observed_for_s"] = round(now - inc.get("condition_since", inc["opened_at"]), 1)
                if not event_added:
                    self._touch()
                    return self.public(inc)
            self._flush()
            return self.public(inc)

    def cleared(self, mode: str, signature: str, reason: str, device_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """The condition is no longer observed. Recorded as an event; the incident stays open (no automatic resolution)."""
        m = _mode(mode)
        with self._mu:
            inc = next((i for i in self._inc.values() if i["mode"] == m and i["signature"] == signature and i["open"] and i["condition_active"]
                        and (device_id is None or i.get("device_id") in (None, device_id))), None)
            if inc is None:
                return None
            inc["condition_active"] = False
            self._event(inc, "condition_not_observed", reason)
            self._flush()
            return self.public(inc)

    def note_all_open(self, mode: str, kind: str, summary: str) -> int:
        """Adds one event to every open incident of ``mode`` (for example: telemetry lost). Changes no state."""
        m = _mode(mode)
        n = 0
        with self._mu:
            for inc in self._inc.values():
                if inc["mode"] == m and inc["open"]:
                    last = inc["events"][-1] if inc["events"] else None
                    if not (last and last["kind"] == kind and last["summary"] == summary):
                        self._event(inc, kind, summary)
                        n += 1
            if n:
                self._flush()
        return n

    # ------------------------------------------------------------------ operator and specialist updates
    def set_state(self, mode: str, incident_id: str, state: str, summary: str, *, by: Optional[str] = None, evidence: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        if state not in LIFECYCLE:
            raise IncidentError(400, "BAD_STATE", f"state must be one of {', '.join(LIFECYCLE)}")
        with self._mu:
            inc = self._get(mode, incident_id)
            eid = self._evidence(inc, evidence) if evidence else None
            old = inc["state"]
            inc["state"] = state
            self._event(inc, "state_changed", f"{old.replace('_', ' ').lower()} → {state.replace('_', ' ').lower()}: {summary}", eid, by=by)
            if state == "RECOVERED" and evidence:
                inc["learning"] = {"eligible": True, "reason": "a recovery verdict with evidence is recorded; learning still requires operator attestation"}
            self._flush()
            return self.public(inc)

    def add_note(self, mode: str, incident_id: str, kind: str, text: str, by: str) -> Dict[str, Any]:
        if kind not in NOTE_KINDS:
            raise IncidentError(400, "BAD_KIND", f"kind must be one of {', '.join(NOTE_KINDS)}")
        text = (text or "").strip()
        if not text or len(text) > 2000:
            raise IncidentError(400, "BAD_TEXT", "a note needs 1 to 2000 characters")
        with self._mu:
            inc = self._get(mode, incident_id)
            note = {"id": f"{incident_id}-N{len(inc['notes']) + 1:03d}", "at": self.wall(), "kind": kind, "text": text, "by": by}
            inc["notes"].append(note)
            self._event(inc, f"operator_{kind}", text[:200], note["id"], by=by)
            if kind == "intervention" and inc["state"] in ("DETECTED", "UNDER_INVESTIGATION", "RECOMMENDATION_AVAILABLE"):
                old = inc["state"]
                inc["state"] = "ACTION_RECORDED"
                self._event(inc, "state_changed", f"{old.replace('_', ' ').lower()} → action recorded (operator-reported intervention)", note["id"], by=by)
            self._flush()
            return self.public(inc)

    def reopen(self, mode: str, incident_id: str, by: str, reason: str = "") -> Dict[str, Any]:
        with self._mu:
            inc = self._get(mode, incident_id)
            inc["open"] = True
            if inc["state"] in VERDICTS:
                inc["state"] = "UNDER_INVESTIGATION"
            self._event(inc, "reopened", reason.strip()[:200] or "reopened by the operator", by=by)
            self._flush()
            return self.public(inc)

    def close(self, mode: str, incident_id: str, by: str, reason: str) -> Dict[str, Any]:
        reason = (reason or "").strip()
        if not reason:
            raise IncidentError(400, "REASON_REQUIRED", "closing an incident needs a reason, recorded with your name")
        with self._mu:
            inc = self._get(mode, incident_id)
            inc["open"] = False
            self._event(inc, "closed", reason[:200], by=by)
            self._flush()
            return self.public(inc)

    def add_evidence(self, mode: str, incident_id: str, evidence: Dict[str, Any], by: Optional[str] = None) -> Dict[str, Any]:
        """Attach evidence produced by a specialist page (for example measured before/after windows). Changes no lifecycle state."""
        with self._mu:
            inc = self._get(mode, incident_id)
            eid = self._evidence(inc, evidence)
            self._event(inc, "evidence_updated", str(evidence.get("summary", "evidence added"))[:200], eid, by=by)
            self._flush()
            return self.public(inc)

    def link(self, mode: str, incident_id: str, key: str, value: Any, summary: Optional[str] = None) -> Dict[str, Any]:
        with self._mu:
            inc = self._get(mode, incident_id)
            if inc["links"].get(key) == value:
                return self.public(inc)
            inc["links"][key] = value
            if summary:
                self._event(inc, "linked", summary)
            self._flush()
            return self.public(inc)

    # ------------------------------------------------------------------ reads
    def get(self, mode: str, incident_id: str) -> Dict[str, Any]:
        with self._mu:
            return self.public(self._get(mode, incident_id))

    def list(self, mode: str, *, open_only: bool = False, q: str = "", state: str = "", limit: int = 100) -> List[Dict[str, Any]]:
        m = _mode(mode)
        q = (q or "").strip().lower()
        with self._mu:
            items = [i for i in self._inc.values() if i["mode"] == m and (i["open"] or not open_only) and (not state or i["state"] == state)
                     and (not q or q in i["id"].lower() or q in i["title"].lower() or q in i["summary"].lower())]
            items.sort(key=lambda i: i["updated_at"], reverse=True)
            return [{k: copy.deepcopy(v) for k, v in i.items() if k not in ("evidence", "events", "notes") and not k.startswith("_")}
                    | {"n_evidence": len(i["evidence"]), "n_events": len(i["events"]), "n_notes": len(i["notes"])} for i in items[:max(1, min(limit, 500))]]

    def events(self, mode: str, incident_id: Optional[str] = None, limit: int = 200) -> List[Dict[str, Any]]:
        m = _mode(mode)
        with self._mu:
            if incident_id:
                incs = [self._get(m, incident_id)]
            else:
                incs = [i for i in self._inc.values() if i["mode"] == m]
            out = [{**copy.deepcopy(e), "incident": i["id"], "incident_title": i["title"]} for i in incs for e in i["events"]]
        out.sort(key=lambda e: e["at"], reverse=True)
        return out[:max(1, min(limit, 1000))]

    def evidence_item(self, mode: str, incident_id: str, evidence_id: str) -> Dict[str, Any]:
        with self._mu:
            inc = self._get(mode, incident_id)
            for e in inc["evidence"]:
                if e["id"] == evidence_id:
                    return copy.deepcopy(e)
        raise IncidentError(404, "NOT_FOUND", f"no evidence {evidence_id}")

    # ------------------------------------------------------------------ assessments (Analyze Now and historical analyses)
    def add_assessment(self, mode: str, record: Dict[str, Any]) -> Dict[str, Any]:
        m = _mode(mode)
        with self._mu:
            n = len(self._assess[m]) + 1
            rec = {"id": f"{MODES[m]}-AS-{int(self.wall())}-{n:02d}", "mode": m, **record}
            self._assess[m].append(rec)
            del self._assess[m][:-MAX_ASSESSMENTS]
            self._flush()
            return copy.deepcopy(rec)

    def assessments(self, mode: str, limit: int = 20) -> List[Dict[str, Any]]:
        m = _mode(mode)
        with self._mu:
            return copy.deepcopy(list(reversed(self._assess[m]))[:max(1, min(limit, MAX_ASSESSMENTS))])

    def summary_for_learning(self, mode: str) -> Dict[str, Any]:
        """Lightweight, mode-isolated metadata summary for continuous learning and governance."""
        m = _mode(mode)
        with self._mu:
            incs = sorted((i for i in self._inc.values() if i["mode"] == m), key=lambda i: i["updated_at"], reverse=True)
            by_state: Dict[str, int] = {}
            eligible_ids: List[str] = []
            items: List[Dict[str, Any]] = []
            for inc in incs:
                st = inc["state"]
                by_state[st] = by_state.get(st, 0) + 1
                learning = copy.deepcopy(inc.get("learning") or {"eligible": False, "reason": "not evaluated"})
                if learning.get("eligible"):
                    eligible_ids.append(inc["id"])
                items.append({
                    "id": inc["id"],
                    "signature": inc["signature"],
                    "title": inc["title"],
                    "state": st,
                    "severity": inc["severity"],
                    "open": inc["open"],
                    "condition_active": inc["condition_active"],
                    "opened_at": inc["opened_at"],
                    "updated_at": inc["updated_at"],
                    "device_id": inc.get("device_id"),
                    "session": inc.get("session"),
                    "learning": learning,
                    "n_evidence": len(inc.get("evidence", [])),
                    "n_events": len(inc.get("events", [])),
                    "n_notes": len(inc.get("notes", [])),
                })
            return {
                "mode": m,
                "total_incidents": len(incs),
                "open_incidents": sum(1 for i in incs if i["open"]),
                "active_conditions": sum(1 for i in incs if i["open"] and i["condition_active"]),
                "by_state": by_state,
                "learning_eligible_count": len(eligible_ids),
                "learning_eligible_ids": eligible_ids,
                "assessments_count": len(self._assess[m]),
                "incidents": items,
            }
