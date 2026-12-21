"""Shared recovery evidence processing: ONE implementation used by the incident pipeline's verifier (C5, `analysis/recovery.py`) and by the Recovery workspace (Page 6,
`intelligence/recovery.py`), and the one vocabulary both are reported in.

What is shared (it was written twice, once in each engine):
  * window statistics on a (time, value) series: percentiles, lag-1 autocorrelation, effective sample size, gap and duplicate-timestamp handling, flatline detection, and the
    least-squares trend (`ols_slope`; C5's trend of the anomaly score and Page 6's trend per minute are the same estimator);
  * the missing-data rule: a window with too few valid samples, too short a span or a gap larger than the allowed one is not evidence (`window_problem`).
What is NOT shared, on purpose: how each engine decides "recovered". C5 asks whether fresh post-acknowledgement windows sit inside the learned anomaly band; Page 6 compares the windows
before and after the action with each other and with a healthy reference. They answer related but different questions, and neither is validated on a physical rig (REPORT.md section 3.4).

The five outcomes (`ASSESSMENTS`) are how a verdict from either engine is reported next to the other. Mapping a stored verdict to an outcome never changes the stored string: existing
records (the PHYSICAL store holds real ones) keep their verdicts and are mapped when read. An incident being closed is a lifecycle fact and is deliberately not an input to any mapping:
closing an incident never means it recovered.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

FLATLINE_MIN_SAMPLES = 15
FLATLINE_MIN_SPAN_S = 15.0


def finite(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(v)))


def ols_slope(xs: Sequence[float], ys: Sequence[float]) -> Optional[float]:
    """Least-squares slope of ys against xs, or None when xs has no spread (a slope through one instant is undefined)."""
    n = len(xs)
    if n < 2 or n != len(ys):
        return None
    xm = sum(xs) / n
    ym = sum(ys) / n
    den = sum((x - xm) ** 2 for x in xs)
    if den <= 1e-9:
        return None
    return sum((x - xm) * (y - ym) for x, y in zip(xs, ys)) / den


def window_problem(valid_times: Sequence[float], *, span_s: float, min_samples: int, min_span_s: float, max_gap_s: float) -> Optional[str]:
    """Why a post-action window is not evidence, or None when it is: too few valid samples, too short a span (``span_s`` is measured by the caller over ALL samples of the window,
    valid or not), or a gap between valid samples larger than ``max_gap_s``. Reasons are stored with outcomes, so their wording is part of the record."""
    n = len(valid_times)
    if n < min_samples or span_s < min_span_s:
        return f"insufficient_fresh_window:{n}/{min_samples} samples, {span_s:.0f}/{min_span_s:.0f}s"
    ts = sorted(valid_times)
    if any(b - a > max_gap_s for a, b in zip(ts, ts[1:])):
        return "gap_in_fresh_window"
    return None


def percentile(sorted_xs: Sequence[float], q: float) -> Optional[float]:
    if not sorted_xs:
        return None
    if len(sorted_xs) == 1:
        return float(sorted_xs[0])
    pos = clamp(q, 0.0, 1.0) * (len(sorted_xs) - 1)
    lo = int(math.floor(pos))
    hi = min(len(sorted_xs) - 1, lo + 1)
    frac = pos - lo
    return float(sorted_xs[lo]) * (1.0 - frac) + float(sorted_xs[hi]) * frac


def lag1_autocorr(xs: Sequence[float]) -> float:
    n = len(xs)
    if n < 5:
        return 0.0
    m = sum(xs) / n
    num = sum((xs[i] - m) * (xs[i - 1] - m) for i in range(1, n))
    den = sum((x - m) ** 2 for x in xs)
    if den <= 1e-12:
        return 0.0
    return clamp(num / den, -0.95, 0.95)


def signal_stats(rows: Sequence[Tuple[float, float]]) -> Optional[Dict[str, Any]]:
    """Robust time-series aware statistics on valid (t, value) pairs with irregular-dt, duplicate-ts & flatline guards."""
    raw_pts = [(float(t), float(v)) for t, v in rows if finite(t) and finite(v)]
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
    med = percentile(s_xs, 0.5)
    q25 = percentile(s_xs, 0.25)
    q75 = percentile(s_xs, 0.75)
    iqr = (q75 - q25) if (q75 is not None and q25 is not None) else 0.0
    var = sum((x - mean) ** 2 for x in xs) / n
    std = math.sqrt(max(0.0, var))
    mad = percentile(sorted(abs(x - med) for x in xs), 0.5) if med is not None else 0.0
    scaled_mad = (mad * 1.4826) if mad is not None else 0.0
    span_s = max(0.0, ts[-1] - ts[0]) if n > 1 else 0.0
    cv_pct = (100.0 * std / abs(mean)) if abs(mean) > 1e-6 else None

    dts = [ts[i] - ts[i - 1] for i in range(1, n) if ts[i] > ts[i - 1]]
    med_dt = percentile(sorted(dts), 0.5) if dts else None
    max_gap = max(dts) if dts else 0.0
    dt_mean = (sum(dts) / len(dts)) if dts else None
    dt_cv = (math.sqrt(sum((d - dt_mean) ** 2 for d in dts) / len(dts)) / dt_mean) if (dt_mean and dt_mean > 1e-6 and len(dts) >= 3) else 0.0
    eff_hz = (1.0 / med_dt) if (med_dt and med_dt > 1e-6) else None

    r1 = lag1_autocorr(xs)
    # Bartlett-like effective sample size adjustment: negative r1 never inflates n_eff beyond n
    n_eff = max(1.0, min(float(n), n * (1.0 - max(0.0, r1)) / (1.0 + max(0.0, r1))))
    se_eff = (std / math.sqrt(n_eff)) if n_eff > 0.0 else std
    ci95_hw = 1.96 * se_eff

    diffs = [abs(xs[i] - xs[i - 1]) for i in range(1, n) if abs(xs[i] - xs[i - 1]) > 1e-9]
    res_step = min(diffs) if diffs else 0.0
    flatlined = bool(n >= FLATLINE_MIN_SAMPLES and span_s >= FLATLINE_MIN_SPAN_S and std <= 1e-9)

    slope_per_min = None
    if n >= 4 and span_s >= 2.0:
        t0 = ts[0]
        slope_per_min = ols_slope([(t - t0) / 60.0 for t in ts], xs)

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


# ---------------------------------------------------------------------------------------------------------------- the outcome vocabulary

RECOVERY_SUPPORTED = "RECOVERY_SUPPORTED"
PARTIAL_RECOVERY = "PARTIAL_RECOVERY"
NO_RECOVERY = "NO_RECOVERY"
INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"
NOT_EVALUATED = "NOT_EVALUATED"
ASSESSMENTS = (RECOVERY_SUPPORTED, PARTIAL_RECOVERY, NO_RECOVERY, INSUFFICIENT_EVIDENCE, NOT_EVALUATED)

ASSESSMENT_WORD = {
    RECOVERY_SUPPORTED: "Recovery supported by the evidence",
    PARTIAL_RECOVERY: "Partial recovery",
    NO_RECOVERY: "No recovery",
    INSUFFICIENT_EVIDENCE: "Insufficient evidence",
    NOT_EVALUATED: "Recovery not evaluated",
}

# Page 6 verdicts (VERDICTS in intelligence/recovery.py). IMPROVED is relief at the commanded operating point with the fault repair unconfirmed, so it is a partial result;
# EARLY_IMPROVEMENT and MONITORING are not yet sustained, so they are not yet a result. DETERIORATED and RECURRING stay visible as the detail of NO_RECOVERY.
_PAGE6 = {
    "RECOVERED": RECOVERY_SUPPORTED,
    "IMPROVED": PARTIAL_RECOVERY,
    "PARTIAL_RECOVERY": PARTIAL_RECOVERY,
    "NOT_RECOVERED": NO_RECOVERY,
    "DETERIORATED": NO_RECOVERY,
    "RECURRING": NO_RECOVERY,
    "EARLY_IMPROVEMENT": INSUFFICIENT_EVIDENCE,
    "MONITORING": INSUFFICIENT_EVIDENCE,
    "WAITING_FOR_POST_EVIDENCE": INSUFFICIENT_EVIDENCE,
    "MONITORING_INTERRUPTED": INSUFFICIENT_EVIDENCE,
    "INCONCLUSIVE": INSUFFICIENT_EVIDENCE,
    "INSUFFICIENT_EVIDENCE": INSUFFICIENT_EVIDENCE,
    "NOT_COMPARABLE": INSUFFICIENT_EVIDENCE,
    "WAITING_FOR_INTERVENTION": NOT_EVALUATED,
}
# C5 reasons that mean the action never took effect or the motor is off: recovery was not evaluated rather than inconclusive.
_C5_NOT_EVALUATED = ("command_not_executed", "test_not_completed", "no_ack_time", "stopped_condition_not_verifiable_while_motor_off")


def assessment_of_page6(verdict: Optional[str]) -> str:
    """The outcome of a Page 6 verdict string. An unknown or missing verdict is NOT_EVALUATED, never RECOVERY_SUPPORTED."""
    return _PAGE6.get(str(verdict or "").upper(), NOT_EVALUATED)


def assessment_of_c5(outcome: Optional[str], reasons: Optional[Sequence[str]] = None) -> str:
    """The outcome of a C5 outcome string (RECOVERED, UNRESOLVED, INCONCLUSIVE, HUMAN_INSPECTION_REQUIRED) and its reasons."""
    o = str(outcome or "").upper()
    rs = [str(r) for r in (reasons or [])]
    if o == "RECOVERED":
        return RECOVERY_SUPPORTED
    if o == "UNRESOLVED":
        return NO_RECOVERY
    if o == "HUMAN_INSPECTION_REQUIRED":
        return NO_RECOVERY if "second_unresolved" in rs else INSUFFICIENT_EVIDENCE
    if o == "INCONCLUSIVE":
        return NOT_EVALUATED if any(r.startswith(_C5_NOT_EVALUATED) for r in rs) else INSUFFICIENT_EVIDENCE
    return NOT_EVALUATED


ENGINE_DIFFERENCE = (
    "The incident pipeline's verifier asks whether fresh readings after the acknowledgement sit inside the learned anomaly band and are not worsening. This workspace "
    "compares the readings before and after the action with each other and with a healthy reference, under comparable operating conditions. Different evidence, different settle times and "
    "different criteria, so they can disagree."
)
FROZEN_EVIDENCE = (
    "On 64 frozen simulation episodes (docs/reports/ai-intelligence-v2/REPORT.md section 3.4) the pipeline's final verdict was correct on 34 and this workspace's on 20. "
    "Neither recognised a worsening or a recurrence, and neither was tested on a physical rig."
)


def engine_comparison(mode: str, page6_verdict: Optional[str], c5_outcome: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Which engine is authoritative for this intervention, and what each says, with the reason when they differ. Neither verdict is changed by this comparison.

    PHYSICAL: Page 6 is the only recovery engine (C5 belongs to the simulated incident loop and has no hardware mode). SIMULATION with a recorded pipeline outcome: the pipeline's verifier
    is the authoritative verdict of the simulated incident loop (it judged the same post-acknowledgement windows that closed the loop, and was the more reliable on the frozen episodes);
    Page 6 stays the detailed before/after evidence and its verdict is shown beside it."""
    p6 = assessment_of_page6(page6_verdict)
    mode = str(mode or "").upper()
    if mode != "SIMULATION" or not c5_outcome:
        return {"authoritative": "page6", "authoritative_label": "This recovery workspace", "agree": None, "page6": {"verdict": page6_verdict, "assessment": p6}, "c5": None,
                "reason": ("In PHYSICAL mode this workspace is the only recovery engine." if mode == "PHYSICAL" else "No incident-pipeline verdict was recorded for this intervention, so this workspace's verdict is the only one."),
                "evidence": None}
    c5 = assessment_of_c5(c5_outcome.get("outcome"), c5_outcome.get("reasons"))
    agree = c5 == p6
    return {"authoritative": "c5", "authoritative_label": "The incident pipeline's verifier (the verdict of the simulated incident loop)", "agree": agree,
            "page6": {"verdict": page6_verdict, "assessment": p6}, "c5": {"outcome": c5_outcome.get("outcome"), "assessment": c5, "reasons": list(c5_outcome.get("reasons") or [])},
            "reason": ("The two engines agree." if agree else "The two engines reach different outcomes for this intervention. " + ENGINE_DIFFERENCE), "evidence": FROZEN_EVIDENCE}
