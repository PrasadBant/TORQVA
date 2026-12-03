"""Optional Edge Neural AI evidence for the eight intelligence pages.

One adapter, no rewrite of any engine. When Edge AI is unavailable every function returns an `available: false` record and the pages behave exactly
as before. The wording is deliberately restrained: acoustic neural evidence says "the sound is unfamiliar", never "the machine has fault X".

Rules the adapter enforces:
* a neural anomaly alone never confirms a mechanical fault, a location or a cause;
* corroboration is reported (other open incidents from the existing engines) but is never double-counted into a combined score;
* motor shutdown, microphone dropout or missing data are never reported as recovery or as a healthy sound;
* a host or simulated result is never presented as ESP32 inference.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from . import schema as S

SIGNATURE = "EDGE_NEURAL_ACOUSTIC_ANOMALY"

LIMITATIONS = [
    "Trained and evaluated on synthetic data only; no physical validation of this motor exists yet.",
    "The score is an unfamiliarity measure relative to a healthy reference for the current speed, not a fault probability.",
    "Relative dBFS is uncalibrated and is not dB SPL.",
]


def _statement(state: int, score: Optional[float], sev: Optional[int], quality: str, source: str) -> str:
    where = "on the ESP32-S3" if source == "esp32s3" else ("by the host model on simulated input" if source == "simulated_input" else "by the host model")
    if state == S.ST_ANOMALY:
        return (f"The acoustic neural monitor ({where}) reports a persistent unfamiliar sound, about {score:.1f}x the healthy reference for this speed "
                f"(severity {sev}). This is evidence that the sound changed; it does not identify a cause or a location.")
    if state == S.ST_SUSPECT:
        return f"One recent window ({where}) was above the healthy reference ({score:.1f}x). It is not yet persistent, so it is treated as a watch item."
    if state == S.ST_NORMAL:
        return f"The sound matches the healthy reference for this speed ({where})."
    if state == S.ST_NOT_RUNNING:
        return "The motor is stopped or too slow, so the acoustic neural monitor abstains. This is not a healthy result."
    return f"The acoustic neural monitor has no usable result ({quality.replace('_', ' ').lower()}). This is not a healthy result and not a fault."


def _corroboration(svc: Any, mode: str) -> Dict[str, Any]:
    try:
        reg = svc.diagnostics.registry
        rows = [r for r in reg.list(mode, open_only=True) if r.get("signature") != SIGNATURE]
        return {"open_incidents": [{"signature": r["signature"], "title": r["title"], "severity": r["severity"]} for r in rows[:8]],
                "note": "Reported alongside, not merged into the neural score, so correlated evidence is not counted twice."}
    except Exception:
        return {"open_incidents": [], "note": "other engines' incidents were not available"}


def summary(edge_service: Any, mode: str) -> Dict[str, Any]:
    """The compact record every page embeds."""
    ov = edge_service.overview(mode)
    base = {"mode": (mode or "PHYSICAL").upper(), "advisory": True, "limitations": LIMITATIONS, "stage": "synthetic_prototype"}
    if not ov.get("available"):
        return {**base, "available": False, "source": "unavailable", "reason": ov.get("reason"), "statement": "Edge Neural AI is not reporting for this mode.",
                "state": "UNAVAILABLE", "score": None}
    r = ov["reading"]
    code = r.get("edge_state_code", S.ST_UNAVAILABLE)
    score = r.get("edge_anomaly_score")
    src = ov["execution_source"]
    model_ver = r.get("edge_model_version")
    lims = list(LIMITATIONS)
    stage = base["stage"]
    if model_ver:
        try:
            from . import registry as R
            st_meta = (R.load(str(model_ver)).meta or {}).get("status") or {}
            if st_meta.get("physically_calibrated") or st_meta.get("validated") == "physical_independent_evaluation":
                stage = "physical_candidate"
                lims = [
                    "Trained on qualified physical captures; independent evaluation exists, not yet promoted without operator review.",
                    *LIMITATIONS[1:],
                ]
        except Exception:
            pass
    out = {**base, "stage": stage, "limitations": lims, "available": True, "source": src, "state": S.STATE_NAMES.get(code, "UNAVAILABLE"),
           "state_code": code, "score": score, "severity": r.get("edge_severity"),
           "quality": r.get("edge_input_quality"), "model_version": model_ver, "rpm": r.get("edge_rpm"),
           "statement": _statement(code, score or 0.0, r.get("edge_severity") or 0, r.get("edge_input_quality") or "", src),
           "label": ov.get("label")}
    if src != "esp32s3":
        out["stage"] = r.get("stage") or "host_reference"
        out["limitations"] = lims + ["This result was not produced on the physical device."]
    svc = getattr(edge_service, "svc", None)
    if svc is not None:
        out["corroboration"] = _corroboration(svc, base["mode"])
    try:
        ac_fn = getattr(edge_service, "acoustic_summary", None)
        ac_sum = ac_fn(base["mode"]) if callable(ac_fn) else None
        if isinstance(ac_sum, dict):
            out["hybrid_context"] = {
                "advisory_only": True,
                "merged_into_physical_metrics": False,
                "classical_available": bool(ac_sum.get("available")),
                "classical_stats_state": (ac_sum.get("stats") or {}).get("state"),
                "spectrum_available": bool(ac_sum.get("spectrum_available")),
                "corroboration_open_count": len((out.get("corroboration") or {}).get("open_incidents") or []),
            }
    except Exception:
        pass
    return out


def recovery_comparison(before: Optional[float], after: Optional[float], after_state: str, same_regime: bool) -> Dict[str, Any]:
    """Before/after neural score for Recovery Verification under compatible conditions; shutdown or dropout is never recovery."""
    if after_state in ("NOT_RUNNING", "UNAVAILABLE"):
        return {"verdict": "not_assessable", "reason": "the after-action result is a stopped motor or an unusable input; that is not recovery"}
    if not same_regime or before is None or after is None:
        return {"verdict": "not_comparable", "reason": "before and after were not measured under compatible speed regimes"}
    return {"verdict": "lower" if after < before * 0.8 else ("higher" if after > before * 1.2 else "similar"), "before": before, "after": after}


def observe(reg: Any, edge: Optional[Dict[str, Any]], dev: Optional[str], session: Optional[str]) -> List[str]:
    """Incident-registry hook (Diagnostic Workflow / Investigation): a persistent anomaly reported by the REAL device opens an advisory incident.

    Only the physical board's own frames qualify; severity is capped at `warn` because acoustic evidence alone never justifies more.
    """
    if not edge or edge.get("execution_source") != "esp32s3" or edge.get("stale"):
        return []
    code = edge.get("state_code")
    if code == S.ST_ANOMALY:
        reg.signal("PHYSICAL", SIGNATURE, device_id=dev, session=session, severity="warn",
                   title="Acoustic neural monitor reports an unfamiliar sound (advisory)",
                   summary=f"The on-device neural model reports a persistent unfamiliar sound, {float(edge.get('score') or 0):.1f}x its healthy reference for the current speed",
                   evidence={"kind": "edge_neural", "source": "MEASURED_ON_DEVICE", "rule": "R9", "key": f"R9|sev{edge.get('severity')}",
                             "summary": f"edge anomaly state ANOMALY, score {float(edge.get('score') or 0):.2f}, model {edge.get('model_version')}",
                             "data": {"model_version": edge.get("model_version"), "score": edge.get("score"), "severity": edge.get("severity"), "rpm": edge.get("rpm"),
                                      "execution_source": "esp32s3", "caveat": "unfamiliarity measure; not a confirmed fault; trained on synthetic data"}})
        return [SIGNATURE]
    if code == S.ST_NORMAL:
        reg.cleared("PHYSICAL", SIGNATURE, "The on-device neural model reports a familiar sound again", device_id=dev)
    return []
