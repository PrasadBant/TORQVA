"""Honest data sources for the physical specialist pages until each is redesigned (Performance Evaluation, Recovery Verification).

They replace endpoint bodies that substituted 0 rpm / 12 V / 25 °C, assumed a 12 V nominal bus, reported a detector "NOMINAL" with an invented noise
margin, claimed TMP102 sensors and declared recovery verified from a command being sent. Every number here is computed from measured history rows
(``DeviceModel.history``) or counters; anything that cannot be computed is None with the reason.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

from torqva.intelligence import measurements as M


def _vals(rows: List[Dict[str, Any]], k: str) -> List[float]:
    return [float(r[k]) for r in rows if isinstance(r.get(k), (int, float)) and math.isfinite(r[k])]


def _stats(xs: List[float]) -> Optional[Dict[str, float]]:
    if not xs:
        return None
    m = sum(xs) / len(xs)
    return {"mean": round(m, 4), "std": round(math.sqrt(sum((x - m) ** 2 for x in xs) / len(xs)), 4), "min": round(min(xs), 4), "max": round(max(xs), 4), "n": len(xs)}


def evaluation(diag: Any) -> Dict[str, Any]:
    meas = diag.measurements("PHYSICAL")
    rows, _ = diag._history()
    live = bool(meas.get("handshake") and meas.get("telemetry_fresh"))
    n = len(rows)
    span = (rows[-1]["t"] - rows[0]["t"]) if n > 1 else 0.0
    running = [r for r in rows if (r.get("duty") or 0) > 0]
    vals = meas.get("values") or {}
    out = {
        "provenance": "MEASURED", "honest": True, "live": live, "device_id": meas.get("device_id"), "connection": meas.get("connection"),
        "basis": f"{n} rows of the in-memory history ({span:.0f} s; at most about 6 minutes)" if n else "no telemetry history",
        "sample_count": n,
        "speed": {"measured": _stats(_vals(rows, "rpm")), "while_driven": _stats(_vals(running, "rpm")),
                  "stability": vals.get("speed_stability")},
        "electrical": {"current_a": _stats(_vals(rows, "current")), "bus_voltage_v": _stats(_vals(rows, "voltage")),
                       "power_w": _stats(_vals(rows, "power")), "energy": vals.get("energy")},
        "thermal": {"housing_c": _stats(_vals(rows, "housing")), "heating_rate": vals.get("heating_rate")},
        "motion": {"acceleration": vals.get("acceleration"), "variability": vals.get("accel_variability"), "vibration_rms": vals.get("vib_rms")},
        "link": {k: (meas.get("counters") or {}).get(k) for k in ("frames", "duplicates", "gaps", "missing", "malformed", "restarts")},
        "validity": {k: (round(len(_vals(rows, k)) / n, 3) if n else None) for k in ("rpm", "current", "voltage", "housing")},
        "detector": {"status": "NOT_AVAILABLE", "reason": "no anomaly detector has been validated on physical data from this motor"},
        "benchmark": {"status": "NOT_AVAILABLE", "reason": "scientific benchmarking needs labelled physical runs (Page 8); none exist"},
        "workflow_runs": diag._workflow_runs("PHYSICAL"),
    }
    if not n:
        out["reason"] = meas.get("reason") or "no telemetry has been received"
    return out


def _window(rows: List[Dict[str, Any]], t0: float, t1: float) -> List[Dict[str, Any]]:
    return [r for r in rows if t0 <= r.get("t", 0) < t1]


def recovery(diag: Any, window_s: float = 30.0) -> Dict[str, Any]:
    """Before/after measured comparison around each operator-recorded intervention that the in-memory history still covers. No verdict is produced
    here (Recovery Verification, Page 6, will define and validate the verdict rules)."""
    rows, _ = diag._history()
    first = rows[0]["t"] if rows else None
    cases = []
    for inc in diag.registry.list("PHYSICAL"):
        full = diag.registry.get("PHYSICAL", inc["id"])
        for note in [x for x in full["notes"] if x["kind"] == "intervention"]:
            t = note["at"]
            before, after = _window(rows, t - window_s, t), _window(rows, t, t + window_s)
            covered = first is not None and first <= t - window_s
            comp = {k: {"before": _stats(_vals(before, k)), "after": _stats(_vals(after, k))} for k in ("rpm", "current", "voltage", "housing")}
            cases.append({"incident": inc["id"], "title": inc["title"], "intervention": note, "condition_observed_now": inc.get("condition_active"),
                          "history_covers_window": covered, "comparison": comp if (before or after) else None,
                          "verdict": None, "verdict_reason": "recovery verdict rules are defined in the Recovery Verification phase; this is measured evidence only",
                          "evidence_note": None if (before and after) else "the in-memory history no longer covers this intervention, or no data was received after it"})
    state = "EVIDENCE_AVAILABLE" if any(c["comparison"] for c in cases) else ("INSUFFICIENT_EVIDENCE" if cases else "NO_INTERVENTION_RECORDED")
    return {"provenance": "MEASURED", "honest": True, "state": state, "cases": cases, "window_s": window_s,
            "reason": {"NO_INTERVENTION_RECORDED": "recovery can be assessed only after an intervention is recorded on an incident",
                       "INSUFFICIENT_EVIDENCE": "an intervention is recorded but the measured history around it is not available",
                       "EVIDENCE_AVAILABLE": "measured before/after windows are shown; no verdict is computed yet"}[state]}
