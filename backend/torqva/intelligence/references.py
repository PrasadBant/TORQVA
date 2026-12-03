"""Physical healthy-reference registry: candidates captured from THIS motor's measured telemetry, gated on data provenance, validated on held-out data,
activated by a named operator. It replaces a reference that was written in code and marked VALIDATED (device_routes.py, audit finding A2).

Readiness (overall):  NO_REFERENCE -> COLLECTING -> CANDIDATE_PREPARED -> UNDER_EVALUATION -> VALIDATED -> ACTIVE
Candidate states:     CANDIDATE_PREPARED, UNDER_EVALUATION, VALIDATED, ACTIVE, REJECTED, REVOKED, SUPERSEDED

Eligibility gates (stated, configurable data-quality rules; none of them is a hidden "healthy" threshold):
  E1 measured      every primary signal (rpm, current, voltage, housing) MEASURED in >= ``min_measured_fraction`` of samples (no stale, estimated or missing data)
  E2 physical      the device completed the handshake as a PHYSICAL device (firmware simulation and fixtures are refused)
  E3 duration      at least ``min_duration_s`` seconds and ``min_samples`` samples
  E4 driven        the drive was commanded and the shaft measurably turned for the whole window (a reference of a stopped motor is meaningless)
  E5 steady        speed coefficient of variation <= ``max_rpm_cv_pct`` (steady-state only; transients are a different operating regime)
  E6 no incident   no physical incident condition observed during the window and no firmware trip reported
Validation: the window is split chronologically into a fit part (first 70 %) and a held-out part (last 30 %). The held-out means must lie within
``holdout_sigma`` standard deviations of the fit means for every signal. The operator who requests validation is recorded, but cannot override a failure.
Activation needs a VALIDATED candidate and a named operator.

Limitation recorded with every candidate: in direct-mode firmware the device does not evaluate trips, so E6 can only use what the device and the rule checks report.
"""
from __future__ import annotations

import copy
import json
import math
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from torqva.intelligence.snapshots import write_json_atomic

SIGNALS = ("rpm", "current", "voltage", "housing")
OPTIONAL_SIGNALS = ("vib_rms", "sound_dbfs", "sound_dom_freq")
DEFAULT_GATES = {"min_measured_fraction": 0.95, "min_duration_s": 30.0, "min_samples": 200, "max_rpm_cv_pct": 5.0, "holdout_sigma": 3.0}


class ReferenceError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def _finite(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _stats(xs: List[float]) -> Dict[str, Optional[float]]:
    if not xs:
        return {"mean": None, "std": None, "n": 0}
    m = sum(xs) / len(xs)
    return {"mean": m, "std": math.sqrt(sum((x - m) ** 2 for x in xs) / len(xs)), "n": len(xs)}


def _is_nonphysical_row(r: Dict[str, Any]) -> bool:
    orig = str(r.get("origin") or "").strip().lower()
    prov = str(r.get("provenance") or "").strip().upper()
    return (
        bool(r.get("simulated") is True)
        or orig in ("simulation", "device_firmware_simulation", "simulated", "synthetic")
        or prov in ("SIMULATED", "SYNTHETIC")
    )


def _hall_rpm_anomaly(rows: List[Dict[str, Any]]) -> Optional[str]:
    hi_rows = sum(
        1
        for r in rows
        if _finite(r.get("duty")) and float(r["duty"]) >= 10.0 and _finite(r.get("rpm")) and float(r["rpm"]) > 6500.0
    )
    if hi_rows >= 5:
        return f"Hall RPM exceeded 6500 RPM on {hi_rows} driven rows (implausible spike/inflation)"
    ratios: List[float] = []
    for r in rows:
        if (
            _finite(r.get("duty")) and float(r["duty"]) >= 10.0
            and _finite(r.get("rpm")) and float(r["rpm"]) >= 400.0
            and _finite(r.get("vib_dom_freq")) and float(r["vib_dom_freq"]) > 0.0
        ):
            ratios.append(float(r["rpm"]) / (float(r["vib_dom_freq"]) * 60.0))
    if len(ratios) >= 20:
        s = sorted(ratios)
        med = s[len(s) // 2] if len(s) % 2 else 0.5 * (s[len(s) // 2 - 1] + s[len(s) // 2])
        if med >= 1.75:
            return f"Hall RPM is {med:.2f}x higher than ADXL345 vibration fundamental across {len(ratios)} driven rows"
    return None


def eligibility(rows: List[Dict[str, Any]], *, physical: bool, device_id: Optional[str], incident_active: bool, trip_reported: Optional[str],
                gates: Dict[str, float]) -> Dict[str, Any]:
    """Pure: the six eligibility checks for a window of history rows (DeviceModel.history: wall time t, values or None)."""
    n = len(rows)
    span = (rows[-1]["t"] - rows[0]["t"]) if n > 1 else 0.0
    complete = [r for r in rows if all(_finite(r.get(k)) for k in SIGNALS)]
    frac = len(complete) / n if n else 0.0
    driven = n > 0 and all((r.get("duty") or 0) > 0 for r in rows) and all((r.get("rpm") or 0) > 0 for r in complete) and bool(complete)
    rpm = _stats([r["rpm"] for r in complete])
    cv = (100.0 * rpm["std"] / rpm["mean"]) if rpm["mean"] else None
    synthetic_rows = sum(1 for r in rows if isinstance(r, dict) and _is_nonphysical_row(r))
    hall_err = _hall_rpm_anomaly(rows)
    e1_ok = frac >= gates["min_measured_fraction"] and hall_err is None
    e1_detail = hall_err if hall_err is not None else f"{frac * 100:.1f} % of {n} samples have every primary signal measured (needs {gates['min_measured_fraction'] * 100:.0f} %)"
    e2_ok = bool(physical and device_id) and synthetic_rows == 0
    e2_detail = (
        f"excluded {synthetic_rows} non-physical/simulated row(s)"
        if synthetic_rows > 0
        else f"device {device_id or 'unknown'}; " + ("physical handshake" if physical else "not a physical device (firmware simulation, fixture or no handshake)")
    )
    checks = [
        {"id": "E1", "name": "measured data only", "passed": e1_ok, "detail": e1_detail},
        {"id": "E2", "name": "physical device", "passed": e2_ok, "detail": e2_detail},
        {"id": "E3", "name": "duration", "passed": span >= gates["min_duration_s"] and n >= gates["min_samples"],
         "detail": f"{span:.0f} s and {n} samples (needs {gates['min_duration_s']:.0f} s and {gates['min_samples']:.0f})"},
        {"id": "E4", "name": "driven and turning", "passed": driven, "detail": "duty commanded and measured speed above 0 throughout" if driven else "the drive was not commanded, or the shaft did not turn, for the whole window"},
        {"id": "E5", "name": "steady state", "passed": cv is not None and cv <= gates["max_rpm_cv_pct"],
         "detail": f"speed coefficient of variation {cv:.2f} % (limit {gates['max_rpm_cv_pct']:.1f} %)" if cv is not None else "no measured speed"},
        {"id": "E6", "name": "no incident or trip", "passed": not incident_active and trip_reported in (None, "OK"),
         "detail": ("a physical incident condition was observed" if incident_active else f"device reported {trip_reported}") if (incident_active or trip_reported not in (None, "OK"))
         else "no incident condition observed; device reported no trip (direct-mode firmware does not evaluate trips)"},
    ]
    return {"eligible": all(c["passed"] for c in checks), "checks": checks, "samples": n, "span_s": span, "complete_samples": len(complete)}


def _supply_profile(vs: List[float]) -> Optional[str]:
    if not vs:
        return None
    s = sorted(vs)
    n = len(s)
    med = s[n // 2] if n % 2 else 0.5 * (s[n // 2 - 1] + s[n // 2])
    n_12 = sum(1 for v in s if v <= 15.5)
    n_20 = sum(1 for v in s if v >= 16.5)
    if n_12 > 0 and n_20 > 0 and min(n_12, n_20) / n >= 0.05:
        return "MIXED"
    if med <= 15.5:
        return "12V"
    if med >= 16.5:
        return "20V"
    return "MIXED"


def summarize(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    complete = [r for r in rows if all(_finite(r.get(k)) for k in SIGNALS)]
    out: Dict[str, Any] = {k: _stats([float(r[k]) for r in complete]) for k in SIGNALS}
    out["power"] = _stats([float(r["voltage"]) * float(r["current"]) for r in complete])
    duty = [float(r["duty"]) for r in rows if _finite(r.get("duty"))]
    out["operating_point"] = {
        "duty_pct": _stats(duty)["mean"],
        "rpm": out["rpm"]["mean"],
        "supply_profile": _supply_profile([float(r["voltage"]) for r in complete]),
    }
    for k in OPTIONAL_SIGNALS:
        vals = [float(r[k]) for r in rows if _finite(r.get(k))]
        if vals:
            out[k] = _stats(vals)
    return out


def holdout_check(rows: List[Dict[str, Any]], sigma: float) -> Dict[str, Any]:
    complete = [r for r in rows if all(isinstance(r.get(k), (int, float)) and math.isfinite(r[k]) for k in SIGNALS)]
    cut = int(len(complete) * 0.7)
    fit, hold = complete[:cut], complete[cut:]
    if len(fit) < 10 or len(hold) < 10:
        return {"passed": False, "detail": "not enough complete samples for a held-out comparison", "signals": {}}
    sig = {}
    ok = True
    for k in SIGNALS:
        f, h = _stats([r[k] for r in fit]), _stats([r[k] for r in hold])
        tol = sigma * (f["std"] or 0.0) + 1e-9
        delta = abs(h["mean"] - f["mean"])
        mean_ok = delta <= max(tol, 1e-6 * abs(f["mean"] or 1.0))
        # Drift: the change explained by a linear trend over the whole window must stay within `sigma` residual standard deviations.
        # A steady linear drift (a motor still warming up) is not steady state, so it never validates.
        from torqva.intelligence.measurements import linear_slope
        fit_line = linear_slope([(r["t"], r[k]) for r in complete])
        if fit_line is None:
            drift, drift_tol, drift_ok = 0.0, 0.0, True
        else:
            span = complete[-1]["t"] - complete[0]["t"]
            n = len(complete)
            resid_std = (fit_line["stderr"] * math.sqrt(sum((r["t"] - sum(x["t"] for x in complete) / n) ** 2 for r in complete))) if math.isfinite(fit_line["stderr"]) else 0.0
            drift, drift_tol = abs(fit_line["slope"]) * span, sigma * resid_std + 1e-6 * abs(f["mean"] or 1.0)
            drift_ok = drift <= drift_tol
        good = mean_ok and drift_ok
        ok &= good
        sig[k] = {"fit_mean": f["mean"], "fit_std": f["std"], "holdout_mean": h["mean"], "delta": delta, "tolerance": tol, "mean_passed": mean_ok,
                  "drift": drift, "drift_tolerance": drift_tol, "drift_passed": drift_ok, "passed": good, "n_fit": f["n"], "n_holdout": h["n"]}
    return {"passed": ok, "detail": (f"held-out means within {sigma:g} fit standard deviations and no drift beyond {sigma:g} residual standard deviations"
                                     if ok else "held-out data differ from the fit data, or a signal drifts over the window"), "signals": sig}


class ReferenceRegistry:
    def __init__(self, path: Optional[Path] = None, wall: Callable[[], float] = time.time, gates: Optional[Dict[str, float]] = None):
        self.path = Path(path) if path else None
        self.wall = wall
        self.gates = {**DEFAULT_GATES, **(gates or {})}
        self._mu = threading.RLock()
        self.candidates: Dict[str, Dict[str, Any]] = {}
        self.collecting: Optional[Dict[str, Any]] = None
        self.active_version: Optional[int] = None
        self.history: List[Dict[str, Any]] = []
        self._load()

    # -------------------------------------------------------------- persistence (atomic JSON, same pattern as the incident registry)
    def _load(self) -> None:
        if self.path is None or not self.path.exists():
            return
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
            self.candidates = {c["id"]: c for c in d.get("candidates", []) if isinstance(c, dict) and c.get("id")}
            self.active_version = d.get("active_version")
            self.history = list(d.get("history", []))[-200:]
        except (OSError, ValueError, TypeError):
            try:
                self.path.replace(self.path.with_suffix(".corrupt"))
            except OSError:
                pass

    def _flush(self) -> None:
        if self.path is None:
            return
        data = {"version": 1, "active_version": self.active_version, "candidates": list(self.candidates.values()), "history": self.history[-200:]}
        write_json_atomic(self.path, data, prefix=self.path.name + ".")

    def _log(self, event: str, by: str, **kw: Any) -> None:
        self.history.append({"at": self.wall(), "event": event, "by": by, **kw})

    # -------------------------------------------------------------- reads
    def readiness(self) -> Dict[str, Any]:
        with self._mu:
            cs = list(self.candidates.values())
            if self.active_version is not None:
                return {"state": "ACTIVE", "detail": f"reference version {self.active_version} is active", "active_version": self.active_version}
            if any(c["state"] == "VALIDATED" for c in cs):
                return {"state": "VALIDATED", "detail": "a validated reference is ready to be activated by an operator", "active_version": None}
            if any(c["state"] == "UNDER_EVALUATION" for c in cs):
                return {"state": "UNDER_EVALUATION", "detail": "a candidate is being evaluated on held-out data", "active_version": None}
            if any(c["state"] == "CANDIDATE_PREPARED" for c in cs):
                return {"state": "CANDIDATE_PREPARED", "detail": "a candidate captured from this motor awaits evaluation", "active_version": None}
            if self.collecting:
                return {"state": "COLLECTING", "detail": f"collecting data since {self.collecting['since']:.0f}", "active_version": None}
            return {"state": "NO_REFERENCE", "detail": "no reference has been captured from this motor", "active_version": None}

    def active(self) -> Optional[Dict[str, Any]]:
        with self._mu:
            return next((copy.deepcopy(c) for c in self.candidates.values() if c["state"] == "ACTIVE"), None)

    def list(self) -> List[Dict[str, Any]]:
        with self._mu:
            return [{k: copy.deepcopy(v) for k, v in c.items() if k != "window"} for c in sorted(self.candidates.values(), key=lambda c: c["created_at"], reverse=True)]

    def get(self, cid: str) -> Dict[str, Any]:
        with self._mu:
            c = self.candidates.get(cid)
            if c is None:
                raise ReferenceError(404, "NOT_FOUND", f"no candidate {cid}")
            return {k: copy.deepcopy(v) for k, v in c.items() if k != "window"}

    def status(self) -> Dict[str, Any]:
        with self._mu:
            return {"readiness": self.readiness(), "gates": dict(self.gates), "collecting": copy.deepcopy(self.collecting), "active_version": self.active_version,
                    "candidates": self.list(), "history": copy.deepcopy(self.history[-50:])}

    # -------------------------------------------------------------- collecting window (the former "warm-up")
    def start_collecting(self, by: str, note: str = "") -> Dict[str, Any]:
        with self._mu:
            self.collecting = {"since": self.wall(), "by": by, "note": note[:200]}
            self._log("collecting_started", by)
            self._flush()
            return copy.deepcopy(self.collecting)

    def stop_collecting(self, by: str) -> Optional[Dict[str, Any]]:
        with self._mu:
            c, self.collecting = self.collecting, None
            if c:
                self._log("collecting_stopped", by)
                self._flush()
            return c

    # -------------------------------------------------------------- lifecycle
    def capture(self, rows: List[Dict[str, Any]], *, by: str, physical: bool, device_id: Optional[str], incident_active: bool, trip_reported: Optional[str],
                session: Optional[str] = None) -> Dict[str, Any]:
        """Capture a candidate from measured history rows. An ineligible window is still recorded (as REJECTED, with every failed gate), never silently dropped."""
        if self.collecting:
            rows = [r for r in rows if r.get("t", 0) >= self.collecting["since"]]
        elig = eligibility(rows, physical=physical, device_id=device_id, incident_active=incident_active, trip_reported=trip_reported, gates=self.gates)
        with self._mu:
            n = len(self.candidates) + 1
            cid = f"PHYS-REF-C{n:04d}"
            summ = summarize(rows)
            cand = {"id": cid, "created_at": self.wall(), "created_by": by, "device_id": device_id, "session": session, "provenance": "MEASURED",
                    "supply_profile": (summ.get("operating_point") or {}).get("supply_profile"),
                    "state": "CANDIDATE_PREPARED" if elig["eligible"] else "REJECTED", "eligibility": elig, "summary": summ,
                    "validation": None, "version": None, "window": rows[-6000:],
                    "limitations": ["direct-mode firmware does not evaluate trips, so the absence of a trip is as reported, not verified"],
                    "rejected_because": None if elig["eligible"] else [c["id"] + " " + c["name"] for c in elig["checks"] if not c["passed"]]}
            self.candidates[cid] = cand
            self.collecting = None
            self._log("captured", by, candidate=cid, eligible=elig["eligible"])
            self._flush()
            return self.get(cid)

    def evaluate(self, cid: str, by: str) -> Dict[str, Any]:
        """UNDER_EVALUATION -> VALIDATED or REJECTED on held-out data. The requester is recorded; a failure cannot be overridden."""
        with self._mu:
            c = self.candidates.get(cid)
            if c is None:
                raise ReferenceError(404, "NOT_FOUND", f"no candidate {cid}")
            if c["state"] != "CANDIDATE_PREPARED":
                raise ReferenceError(409, "WRONG_STATE", f"{cid} is {c['state'].lower()}; only a prepared candidate can be evaluated")
            c["state"] = "UNDER_EVALUATION"
            res = holdout_check(c.get("window") or [], self.gates["holdout_sigma"])
            c["validation"] = {"by": by, "at": self.wall(), **res}
            if res["passed"]:
                c["state"] = "VALIDATED"
                c["version"] = max([x.get("version") or 0 for x in self.candidates.values()] + [0]) + 1
            else:
                c["state"] = "REJECTED"
                c["rejected_because"] = [res["detail"]]
            self._log("evaluated", by, candidate=cid, result=c["state"])
            self._flush()
            return self.get(cid)

    def activate(self, version: int, by: str, reason: str = "") -> Dict[str, Any]:
        if not by:
            raise ReferenceError(400, "OPERATOR_REQUIRED", "activation needs a named operator")
        with self._mu:
            c = next((x for x in self.candidates.values() if x.get("version") == version), None)
            if c is None:
                raise ReferenceError(404, "NOT_FOUND", f"no reference version {version}")
            if c["state"] not in ("VALIDATED", "SUPERSEDED"):
                raise ReferenceError(409, "NOT_VALIDATED", f"version {version} is {c['state'].lower()}; only a validated reference can be activated")
            for x in self.candidates.values():
                if x["state"] == "ACTIVE":
                    x["state"] = "SUPERSEDED"
            c["state"] = "ACTIVE"
            c["activated"] = {"by": by, "at": self.wall(), "reason": reason[:200]}
            prev = self.active_version
            self.active_version = version
            self._log("activated", by, version=version, previous=prev)
            self._flush()
            return self.get(c["id"])

    def rollback(self, by: str, reason: str = "") -> Dict[str, Any]:
        with self._mu:
            act = [h for h in self.history if h["event"] == "activated"]
            prev = act[-1].get("previous") if act else None
            if prev is None:
                for x in self.candidates.values():
                    if x["state"] == "ACTIVE":
                        x["state"] = "VALIDATED"
                self.active_version = None
                self._log("rolled_back", by, to=None, reason=reason[:200])
                self._flush()
                return {"active_version": None}
        return {"active_version": self.activate(prev, by, reason or "rollback")["version"]}

    def reject(self, cid: str, by: str, reason: str) -> Dict[str, Any]:
        with self._mu:
            c = self.candidates.get(cid)
            if c is None:
                raise ReferenceError(404, "NOT_FOUND", f"no candidate {cid}")
            if c["state"] == "ACTIVE":
                raise ReferenceError(409, "ACTIVE", "revoke the active reference instead")
            c["state"], c["rejected_because"] = "REJECTED", [f"rejected by {by}: {reason[:200] or 'no reason given'}"]
            self._log("rejected", by, candidate=cid)
            self._flush()
            return self.get(cid)

    def revoke(self, cid: str, by: str, reason: str) -> Dict[str, Any]:
        with self._mu:
            c = self.candidates.get(cid)
            if c is None:
                raise ReferenceError(404, "NOT_FOUND", f"no candidate {cid}")
            if c["state"] == "ACTIVE":
                self.active_version = None
            c["state"] = "REVOKED"
            c["revoked"] = {"by": by, "at": self.wall(), "reason": reason[:200]}
            self._log("revoked", by, candidate=cid)
            self._flush()
            return self.get(cid)
