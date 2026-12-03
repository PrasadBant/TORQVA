"""Evidence-grounded report generation for the Copilot.

Reports are assembled deterministically from the existing engines' outputs (``build_context`` is read-only) and the recordings' own statistics: the
language model writes no number and no finding in a report. Each report separates measured, simulated, predicted and unavailable items, lists
missing evidence, and states what has NOT been validated. Nothing here touches the device, the incident registry or any limit.
"""
from __future__ import annotations

import re
import time
from typing import Any, Dict, List, Optional, Tuple

from torqva.intelligence import copilot_history
from torqva.intelligence.pdf_report import render_pdf

KINDS: Dict[str, Tuple[str, str]] = {                       # kind -> (page used for the context, title)
    "health": ("overview", "Overall motor health assessment"),
    "anomaly": ("diagnostics", "Anomaly detection report"),
    "prediction": ("predictions", "Failure prediction report"),
    "recommendations": ("interventions", "Action recommendations report"),
    "investigation": ("tests", "Diagnostic investigation report"),
    "recovery": ("recovery", "Recovery verification report"),
    "continuous": ("learning", "Continuous intelligence report"),
    "evaluation": ("evaluation", "Performance evaluation report"),
    "comparison": ("overview", "Historical recording comparison"),
    "simulation": ("workflow", "Simulation experiment analysis"),
}
SIM_LIMIT = "All values come from the simulator. They are not physical measurements and are not physical validation of the motor, the sensors or the algorithms."
COMMON_LIMITS = [
    "The Copilot and this report are advisory: they do not operate the motor, change a limit or approve any action.",
    "Predicted values are model outputs with the stated uncertainty, not observations. A recommendation is not evidence that an action was taken or that it worked.",
    "No fault probability or accuracy percentage is stated unless the engine supplied it with its sample scope; none is invented here.",
]
CLEAN = re.compile(r"\*\*")


def _tag(v: Dict[str, Any]) -> str:
    s = str(v.get("source") or "").upper()
    age = f", {v['age_s']:.1f} s old" if isinstance(v.get("age_s"), (int, float)) else ""
    return f"{s.lower()}{age}" if s else "source unknown"


def _fmt(x: Any) -> str:
    if isinstance(x, (int, float)):
        a = abs(x)
        return f"{x:.{0 if a >= 1000 else 1 if a >= 100 else 2 if a >= 1 else 3}f}"
    return str(x)


def build(diag: Any, mode: str, kind: str, *, sessions: Optional[List[str]] = None, incident: Optional[str] = None) -> Dict[str, Any]:
    """Returns {title, subtitle, sections:[(heading, [lines])], markdown, meta}. Raises KeyError for an unknown kind."""
    from torqva.intelligence.copilot import build_context, deterministic_answer             # local import: copilot imports this package
    page, title = KINDS[kind]
    mode = mode.upper()
    sim = mode == "SIMULATION"
    chips = ["measurements", "readiness", "findings"] + (["incident"] if incident else [])
    ctx, _ = build_context(diag, mode, page, chips, incident, None, None)
    tel = ctx.get("telemetry") or {}
    meas = ctx.get("measurements") or {}
    live = bool(meas) and any(v.get("source") in ("MEASURED", "DERIVED", "SIMULATED") for v in meas.values())
    cond = ctx.get("condition") or {}
    sit = ctx.get("situation") or {}
    sections: List[Tuple[str, List[str]]] = []

    sections.append(("1. Executive summary", [
        f"Condition: {cond.get('label') or 'not determined'}." + (f" {cond.get('explanation')}" if cond.get("explanation") else ""),
        *(f"{k.capitalize()}: {sit[k]}" for k in ("what", "why", "next") if isinstance(sit, dict) and sit.get(k)),
    ]))
    conn = tel.get("connection")
    sections.append(("2. Operating context and data source", [
        f"Mode: {mode.lower()}. Page basis: {title}.",
        ("Data source: SIMULATED. " + SIM_LIMIT) if sim else
        (f"Data source: physical device ({conn or 'not connected'}); telemetry {'fresh' if tel.get('telemetry_fresh') else 'not fresh or unavailable'}"
         + (f", {tel['telemetry_age_s']:.1f} s old" if isinstance(tel.get("telemetry_age_s"), (int, float)) else "") + "."
         + ("" if live else " No live physical measurement is available, so this report contains no current physical readings; recorded history can still be analysed separately.")),
        f"Generated from the application state at {time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime(ctx.get('generated_at') or time.time()))} UTC.",
    ]))
    ml = [f"{v.get('label', k)}: {_fmt(v['value'])} {v.get('unit', '')} [{_tag(v)}]".replace("  ", " ") for k, v in meas.items() if v.get("value") is not None]
    mu = [f"{v.get('label', k)}: unavailable" + (f" ({v['reason']})" if v.get("reason") else "") for k, v in meas.items() if v.get("value") is None]
    sections.append(("3. Measurements", (ml or ["No measurement is available."]) + mu))

    if kind == "comparison":
        h = copilot_history.answer(diag, mode, "compare the last two recordings", {"session": sessions[0]} if sessions else None) if not (sessions and len(sessions) >= 2) \
            else copilot_history.answer(diag, mode, f"compare {sessions[0]} and {sessions[1]}", None)
        sections.append(("4. Engineering findings", [CLEAN.sub("", ln) for ln in h["text"].splitlines() if ln.strip()]))
        findings_ok = h.get("complete", False)
    else:
        body = [CLEAN.sub("", ln) for ln in deterministic_answer(ctx, f"{title}").splitlines() if ln.strip()]
        sections.append(("4. Engineering findings and supporting evidence", body or ["No finding is available for this page."]))
        findings_ok = bool(body)

    unc = []
    for r in ctx.get("readiness") or []:
        if r.get("state") not in ("ANALYSIS_AVAILABLE", None):
            unc.append(f"{r['label']}: {str(r['state']).replace('_', ' ').lower()}" + (f" - {r['detail']}" if r.get("detail") else ""))
    pred = ctx.get("prediction") or {}
    if pred:
        unc.append(f"Forecast uncertainty status per signal: {', '.join(sorted({str(f.get('unc')) for f in (pred.get('forecasts') or {}).values() if isinstance(f, dict) and f.get('unc')})) or 'not stated'}; remaining-useful-life is not supported.")
    sections.append(("5. Uncertainty and missing evidence", unc or ["No missing-evidence flag was raised by the readiness checks."]))

    rec = [f"{r.get('rank')}. {r.get('title')} (status {r.get('status')}; applicability {r.get('app')})" for r in (ctx.get("recommendation") or {}).get("top_options", [])] if isinstance(ctx.get("recommendation"), dict) else []
    sections.append(("6. Recommendations", rec or ["No recommendation is made from this page's evidence. Any action is a human decision made with Direct Manual Control and the device's own protections."]))

    verified = [l for l in ml if "measured" in l or "derived" in l]
    sections.append(("7. Verification status", [
        f"Measured or derived values listed: {len(verified)}." if not sim else "Verified physical findings: none (simulation).",
        "Predicted, simulated and unavailable items are labelled where they appear and are not verified findings.",
        "A finding is 'verified' here only when it is a direct reading from a verified physical source; an engine's interpretation is evidence-based but unverified.",
    ]))
    lim = list(COMMON_LIMITS) + ([SIM_LIMIT] if sim else []) + (["No live physical measurements existed when this report was generated."] if not sim and not live else [])
    sections.append(("8. Limitations", lim))
    sections.append(("9. Further validation required", [
        "Confirm any finding on the physical rig with calibrated instruments before acting on it." if not sim else "Repeat the experiment on the physical rig; simulated agreement is not physical agreement.",
        "Detection recall and false-alarm rates against real faults need labelled physical fault data, which this report does not have.",
    ]))
    md = [f"# {title}", f"_Mode: {mode.lower()} · {'SIMULATED' if sim else 'physical device'} · advisory, not a certified document_", ""]
    for h, body in sections:
        md += [f"## {h}", *[(b if b.startswith("|") or b.startswith("-") else f"- {b}") for b in body], ""]
    return {"title": title, "subtitle": f"TORQVA Copilot report · {mode.lower()} mode · advisory, not a certified document", "sections": sections, "markdown": "\n".join(md),
            "meta": {"kind": kind, "mode": mode, "page": page, "has_findings": findings_ok, "live_measurements": live}}


def pdf(report: Dict[str, Any]) -> bytes:
    return render_pdf(report["title"], report["subtitle"], [(h, [CLEAN.sub("", b) for b in body]) for h, body in report["sections"]])
