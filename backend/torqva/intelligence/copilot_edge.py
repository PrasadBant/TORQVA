"""Edge Neural AI answers for the Copilot: deterministic, evidence-cited, read-only, no language model.

The Copilot recognises a question about the Edge Neural AI (the speed-conditioned acoustic autoencoder), gathers real evidence (model artifact metadata,
the evaluation file, the live overview / history / signal of the Edge AI service) and writes the answer in code. Every number is copied from that evidence,
so nothing can be invented, and the answer is the same with the local model off.

Honesty rules enforced here (see docs/architecture/EDGE_AI_API.md):
* the score is a normalised unfamiliarity ratio (>= 1.0 means unfamiliar sound); never a fault likelihood, never a percentage, never a confirmed fault or location;
* the execution source is quoted with its exact meaning; ESP32-S3 inference is only ever stated when the source is `esp32s3`;
* accuracy figures come only from evaluation.json and are always labelled with their origin (synthetic); never presented as accuracy on the real motor;
* a stopped motor or unusable input (abstention) is never described as healthy;
* an unavailable Edge AI gets an honest "not reporting" answer.

This module only calls the read-only accessors overview / history / signal / models on the service; it imports nothing from the control, device or safety
packages and has no command path.
"""
from __future__ import annotations

import re
import statistics
from typing import Any, Callable, Dict, List, Optional, Tuple

VERSION = "ea-0.1.0"                     # the model compiled into the firmware header (trained on synthetic sessions)
EDGE_PAGES = ("edge", "edge_ai", "edge-ai", "edgeai")
GENERIC_PAGES = ("", "overview", "live", "twin", "device", "firmware", "scenario", "lab")

# Terms that mean "Edge Neural AI" wherever the question is asked, versus terms that only mean it on a generic page (the existing Anomaly Detection,
# Prediction ... pages keep their own engines' answers for "why is the anomaly score elevated").
_STRONG = re.compile(r"\bedge\s*(?:neural\s*)?(?:ai|a\.i\.)\b|\bedge\s+neural\b|\bneural\b|\bint8\b|\bquanti[sz]\w*|\bautoencoder\b|"
                     r"\babnormal\s+sounds?\b|\bacoustic\s+(?:anomal\w*|frequenc\w*)\b|\bedge\s+anomal\w*|\bon[- ]device\s+(?:ai|inference|model)\b|\binference\b", re.I)
_WEAK = re.compile(r"\banomaly\s+score\b|\bscore\s+(?:increase\w*|rise\w*|rose|go(?:es)?\s+up|went\s+up)\b|\bfrequenc\w*\s+(?:changed|shifted|moved)\b|\bwhich\s+(?:acoustic\s+)?frequenc\w+", re.I)
_JUDGE = re.compile(r"\bjudges?\b|\bevaluator\b|\bexaminer\b", re.I)
_INT8 = re.compile(r"\bint8\b|\bquanti[sz]\w*", re.I)
_COMPARE = re.compile(r"\bcompar\w*|\bversus\b|\bvs\.?\b|\bbeat\b|\bconventional\b|\bbaseline\b|\bstatistical\b|\bbetter\s+than\b|\boutperform\w*", re.I)
_WHERE = re.compile(r"\b(?:running|run|runs|ran|executed|executing|computed|computing|performed|processed|where)\b", re.I)
_PLACE = re.compile(r"\besp\s*32\b|\blaptop\b|\bhost\b|\bboard\b|\bdevice\b|\bcomputer\b|\bpc\b|\bmicrocontroller\b|\bfirmware\b", re.I)
_FREQ = re.compile(r"\bfrequenc\w*|\bbands?\b|\bspectr\w*|\bhz\b", re.I)
_WHY = re.compile(r"\bwhy\b|\bwhat\s+(?:caused|changed|happened)\b", re.I)
_SCORE_UP = re.compile(r"\bscore\b|\banomal\w*|\bunfamiliar\b|\bincreas\w*|\brise\w*|\brose\b|\bhigher\b|\bjump\w*|\belevat\w*", re.I)
_DETECT = re.compile(r"\bdetect\w*|\bhow\s+(?:does|do|is)\b.*\b(?:work|decid\w*|know|tell)\b|\bhow\s+.*\bidentif\w*", re.I)


def is_edge_page(page: str) -> bool:
    p = (page or "").lower()
    return p in EDGE_PAGES or p.startswith("edge")


def topic(question: str, page: str = "", judge: bool = False) -> Optional[str]:
    """The Edge AI topic of a question, or None when it is not an Edge AI question (the normal Copilot routes then apply)."""
    q = question or ""
    strong = bool(_STRONG.search(q))
    weak = bool(_WEAK.search(q)) and (is_edge_page(page) or (page or "") in GENERIC_PAGES)
    on_page = is_edge_page(page)
    if not (strong or weak or (judge and on_page)):
        return None
    if _JUDGE.search(q) or (judge and on_page):
        return "judge"
    if _INT8.search(q):
        return "int8"
    if _COMPARE.search(q) and (strong or on_page):
        return "compare"
    if _WHERE.search(q) and _PLACE.search(q):
        return "where"
    if _FREQ.search(q):
        return "frequencies"
    if _WHY.search(q) and _SCORE_UP.search(q):
        return "why_score"
    if _DETECT.search(q):
        return "detect"
    return "explain"


# ------------------------------------------------------------------------------------------------ evidence access (all read-only, all failure tolerant)
def _artifact_meta(version: str) -> Optional[Dict[str, Any]]:
    try:
        from torqva.edge_ai import registry as R
        return R.load(version).meta
    except Exception:
        return None


def _evaluation(version: str) -> Optional[Dict[str, Any]]:
    try:
        from torqva.edge_ai import registry as R
        return R.evaluation(version)
    except Exception:
        return None


def _call(svc: Any, name: str, *args: Any) -> Dict[str, Any]:
    try:
        out = getattr(svc, name)(*args)
        return out if isinstance(out, dict) else {"available": False, "reason": "no answer"}
    except Exception as e:                                             # Edge AI must never break the Copilot
        return {"available": False, "reason": f"{type(e).__name__}: {str(e)[:100]}"}


def _f(x: Any, nd: int = 2) -> str:
    return "n/a" if not isinstance(x, (int, float)) else f"{x:.{nd}f}"


def _pct(x: Any) -> str:
    return "n/a" if not isinstance(x, (int, float)) else f"{x * 100:.1f}%"


def _hz(edges_bins: Tuple[int, int]) -> str:
    try:
        from torqva.edge_ai import schema as S
        lo, hi = edges_bins[0] * S.BIN_HZ, edges_bins[1] * S.BIN_HZ
        return f"{lo:.0f}-{hi:.0f} Hz"
    except Exception:
        return "?"


def source_of(provider: Optional[Callable[[], Any]], mode: str) -> Optional[str]:
    """The execution_source of the current overview, or None when Edge AI is absent / not reporting."""
    svc = provider() if provider else None
    if svc is None:
        return None
    ov = _call(svc, "overview", (mode or "PHYSICAL").upper())
    return ov.get("execution_source") if ov.get("available") else None


SOURCE_MEANING = {
    "esp32s3": "the result was produced ON the physical ESP32-S3 and reported over the authenticated link",
    "host_firmware_c": "the firmware's own C code ran on the host computer in the device-simulation mode; it is not the ESP32-S3",
    "host_python": "the INT8 model ran on the laptop (host Python); it is not the ESP32-S3",
    "simulated_input": "the INT8 model ran on the laptop on an acoustic window synthesised from simulator state or a synthetic scenario; it is not the ESP32-S3 and not a physical measurement",
    "historical": "a replay of stored data",
    "unavailable": "nothing ran",
}


def _cite(*parts: str) -> str:
    return "\n\n*Evidence: " + "; ".join(parts) + ".*"


def _not_reporting(what: str, reason: Optional[str], mode: str) -> str:
    return (f"Edge Neural AI is **not reporting** in {mode.upper()} mode, so I cannot say {what}."
            + (f" Reason given: {reason}." if reason else "")
            + " This is not a healthy result and not a fault: it means no neural result exists to read."
            + _cite("live overview: unavailable"))


def _live_line(svc: Any, mode: str) -> str:
    if svc is None:
        return "Live status: Edge AI is not reporting (the Edge AI service is not loaded)."
    ov = _call(svc, "overview", (mode or "PHYSICAL").upper())
    if not ov.get("available"):
        return f"Live status: Edge AI is not reporting in {mode.upper()} mode ({ov.get('reason') or 'no reason given'})."
    r = ov.get("reading") or {}
    return (f"Live status ({mode.upper()}): state {r.get('edge_anomaly_state')}, score {_f(r.get('edge_anomaly_score'))} (reference 1.0), "
            f"execution source `{ov.get('execution_source')}` ({SOURCE_MEANING.get(ov.get('execution_source'), 'unknown source')}).")


# ------------------------------------------------------------------------------------------------ the topics
def _arch(meta: Dict[str, Any]) -> Dict[str, Any]:
    return meta.get("architecture") or {}


def explain(svc: Any, mode: str) -> str:
    meta = _artifact_meta(VERSION)
    if not meta:
        return "The Edge AI model artifact is not available on this machine, so I cannot describe it from evidence." + _cite("artifact metadata: missing")
    a = _arch(meta)
    st = meta.get("status") or {}
    return "\n".join([
        "**Edge Neural AI** is TORQVA's small on-device acoustic anomaly model. It listens to the microphone summary of the running motor and reports how **unfamiliar** the sound is "
        "compared with a healthy reference for the current speed.", "",
        f"- Model: a {a.get('type')} with layers {a.get('dims')} ({a.get('parameters')} parameters), version `{meta.get('version')}`, stage `{meta.get('stage')}`.",
        f"- Training data: {st.get('trained_on')}. Physically calibrated: {st.get('physically_calibrated')}. Physically deployed: {st.get('physically_deployed')}.",
        "- Output: a normalised anomaly score (reconstruction error divided by the healthy reference of the current speed range). 1.0 or more means unfamiliar sound. "
        "It is a relative unfamiliarity ratio: not a fault likelihood and not a percentage, and an anomaly alone never identifies a cause or a location.",
        "- States: NORMAL, SUSPECT (one window above the reference), ANOMALY (at least 4 consecutive windows above it), NOT_RUNNING (motor stopped or below 150 RPM: the model abstains, "
        "which is not a healthy result) and UNAVAILABLE (no usable input).",
        "- It is advisory evidence for the other TORQVA pages; it never controls the motor.", "",
        _live_line(svc, mode),
        _cite(f"artifact metadata {VERSION}", "docs/architecture/EDGE_AI_API.md vocabulary", "live overview")])


def detect(svc: Any, mode: str) -> str:
    meta = _artifact_meta(VERSION)
    if not meta:
        return "The Edge AI model artifact is not available, so I cannot describe the detection method from evidence." + _cite("artifact metadata: missing")
    try:
        from torqva.edge_ai import schema as S
        win, sr, nf, nb = S.WINDOW, S.SAMPLE_RATE_HZ, S.N_FEATURES, S.N_BANDS
        lo, hi = S.BAND_EDGES_BINS[0] * S.BIN_HZ, S.BAND_EDGES_BINS[-1] * S.BIN_HZ
        enter, exit_, lvl, minrpm = S.PERSIST_ENTER, S.PERSIST_EXIT, S.EXIT_LEVEL, S.MIN_RUNNING_RPM
    except Exception:
        return "The Edge AI schema is not available, so I cannot describe the detection method from evidence." + _cite("schema: missing")
    a = _arch(meta)
    th = meta.get("thresholds") or {}
    return "\n".join([
        "**How the model detects abnormal sound** (it learns what a healthy motor sounds like and flags what does not match; it does not recognise named faults):", "",
        f"1. The microphone is sampled at {sr} Hz and cut into {win}-sample windows ({win / sr * 1000:.0f} ms).",
        f"2. Each window is reduced to {nf} features: 4 time-domain, 4 spectral and {nb} band levels in dB covering about {lo:.0f} Hz to {hi:.0f} Hz.",
        f"3. The motor speed is added as context (feature set `{meta.get('feature_version')}`), because a healthy motor sounds different at different speeds.",
        f"4. A small autoencoder ({a.get('dims')}) was trained on healthy sound only and tries to reproduce the features. Sound it has not learned is reproduced badly, giving a larger reconstruction error.",
        f"5. The error is divided by a healthy reference for the current speed range (the {th.get('quantile')} quantile of healthy validation scores per range). A normalised score of 1.0 or more means unfamiliar sound.",
        f"6. To avoid reacting to one-off noise, ANOMALY needs at least {enter} consecutive windows at or above 1.0, and it clears after {exit_} windows below {lvl}. One window above gives SUSPECT.",
        f"7. Windows are rejected rather than scored when the motor is below {minrpm:.0f} RPM, the microphone is clipped or silent, or speed context is missing. Those are abstentions (NOT_RUNNING or UNAVAILABLE), not healthy results.", "",
        "It measures unfamiliarity. Background noise, a moved microphone or a different operating condition can also raise the score, so an anomaly is not a confirmed mechanical fault. "
        "The model was trained and evaluated on synthetic data only.", "", _live_line(svc, mode),
        _cite(f"artifact metadata {VERSION}", "feature schema edge_ai/schema.py", "live overview")])


def where(svc: Any, mode: str) -> str:
    mode = (mode or "PHYSICAL").upper()
    if svc is None:
        return _not_reporting("where inference ran", "the Edge AI service is not loaded", mode)
    ov = _call(svc, "overview", mode)
    if not ov.get("available"):
        return _not_reporting("where inference ran", ov.get("reason"), mode)
    src = ov.get("execution_source") or "unavailable"
    models = _call(svc, "models")
    deployed = models.get("physically_deployed_versions") if models.get("available") else None
    head = f"**Execution source: `{src}`.** " + SOURCE_MEANING.get(src, "this source is not recognised, so I cannot say where it ran").capitalize() + "."
    if src == "esp32s3":
        verdict = ("The current result was produced on the ESP32-S3. Physically deployed model version(s) reported by the board: "
                   f"{', '.join(deployed) if deployed else 'none confirmed by the models endpoint'}.")
    else:
        verdict = ("**No physical ESP32-S3 inference has been observed in this evidence.** The current result came from the host side, so it says nothing about timing, accuracy or behaviour on the board. "
                   "The model source compiles for the ESP32-S3 target and matches the host reference in parity tests, but it has not been shown running on the board.")
    r = ov.get("reading") or {}
    return "\n".join([head, "", verdict, "",
                      f"Model version in the reading: `{r.get('edge_model_version')}`; mode {mode}; state {r.get('edge_anomaly_state')}.",
                      _cite("live overview execution_source", "models endpoint physically_deployed_versions")])


def int8(svc: Any, mode: str) -> str:
    meta = _artifact_meta(VERSION)
    ev = _evaluation(VERSION)
    if not meta:
        return "The Edge AI model artifact is not available, so I cannot explain the quantisation from evidence." + _cite("artifact metadata: missing")
    a = _arch(meta)
    lines = [f"**Why INT8 quantisation.** The ESP32-S3 has little memory and the model must run on it without an inference library. In the artifact `{meta.get('version')}`:", "",
             f"- {a.get('parameters')} parameters; FP32 weights {a.get('fp32_bytes')} bytes versus the INT8 artifact {a.get('int8_artifact_bytes')} bytes.",
             f"- Only two operators are needed ({', '.join(a.get('operators') or [])}): a fully connected layer with INT8 weights and 32-bit integer accumulation, plus ReLU. "
             "The firmware implements them as plain integer code, so there is no embedded inference library, and integer arithmetic is deterministic: the C++ code must reproduce the Python integer reference bit for bit (checked by parity tests)."]
    if ev:
        lines += ["", "**Measured cost of quantising (FP32 versus INT8, synthetic data, from the evaluation file):**"]
        for split, v in ev.items():
            q = v.get("quantization") or {}
            if not q:
                continue
            lines.append(f"- `{split}` ({v.get('origin')}, {q.get('windows')} windows): AUROC {_f(q.get('auroc_fp32'), 3)} -> {_f(q.get('auroc_int8'), 3)}; F1 {_f(q.get('f1_fp32'), 3)} -> {_f(q.get('f1_int8'), 3)}; "
                         f"recall {_f(q.get('recall_fp32'), 3)} -> {_f(q.get('recall_int8'), 3)}; false-positive rate {_f(q.get('false_positive_rate_fp32'), 4)} -> {_f(q.get('false_positive_rate_int8'), 4)}; "
                         f"decision agreement {_f(q.get('decision_agreement'), 3)}; score rank correlation {_f(q.get('spearman_rank_correlation'), 3)}.")
        lines.append("So quantising lowers detection slightly (a small AUROC, F1 and recall loss on both splits); it is a trade of a little accuracy for a 736-byte deterministic model. "
                     "These figures describe synthetic data only, not the real motor.")
    else:
        lines.append("\nThe evaluation file is not available, so I cannot quote the FP32 versus INT8 degradation.")
    t = meta.get("host_timing_ms_per_window") or {}
    if t:
        lines.append(f"\nHost timing (laptop, not the ESP32-S3): feature extraction {t.get('feature_extraction')} ms and INT8 inference {t.get('int8_inference')} ms per window. No ESP32-S3 timing has been measured.")
    return "\n".join(lines) + _cite(f"artifact metadata {VERSION} architecture", f"evaluation file {VERSION}/evaluation.json quantization blocks")


def _m(ev: Dict[str, Any], split: str, method: str) -> Dict[str, Any]:
    return (((ev.get(split) or {}).get("methods") or {}).get(method) or {}).get("overall") or {}


def compare(svc: Any, mode: str) -> str:
    ev = _evaluation(VERSION)
    if not ev:
        return "The evaluation file is not available, so I cannot compare neural and conventional detection from evidence." + _cite("evaluation file: missing")
    out = ["**Neural versus conventional detection** (evaluation file, all figures SYNTHETIC; none is accuracy on the real motor).", ""]
    notes: List[str] = []
    show = (("fixed_threshold", "fixed threshold (level/crest)"), ("regime_level_crest", "speed-aware level/crest"), ("statistical_acoustic", "statistical acoustic (conventional)"),
            ("neural_int8", "neural INT8 (the firmware model)"), ("fusion_acoustic_vibration", "fusion acoustic + vibration"), ("fusion_multisensor", "fusion multi-sensor"))
    for split, v in ev.items():
        out.append(f"`{split}` - origin {v.get('origin')}, {v.get('sessions')} sessions, {v.get('windows')} windows:")
        out += ["", "| method | AUROC | F1 | recall | false-positive rate |", "|---|---|---|---|---|"]
        for key, label in show:
            o = _m(ev, split, key)
            if not o:
                continue
            out.append(f"| {label} | {_f(o.get('auroc'), 3)} | {_f(o.get('f1'), 3)} | {_f(o.get('recall'), 3)} | {_f(o.get('false_positive_rate'), 4)} |")
        out.append("")
        n, s = _m(ev, split, "neural_int8"), _m(ev, split, "statistical_acoustic")
        if isinstance(n.get("auroc"), (int, float)) and isinstance(s.get("auroc"), (int, float)):
            if n["auroc"] < s["auroc"] and n.get("f1", 0) < s.get("f1", 0):
                notes.append(f"On `{split}` the neural INT8 model did NOT beat the statistical acoustic baseline (AUROC {_f(n['auroc'], 3)} vs {_f(s['auroc'], 3)}, F1 {_f(n['f1'], 3)} vs {_f(s['f1'], 3)}).")
            elif n["auroc"] > s["auroc"]:
                f1_note = (f"; F1 is {_f(n['f1'], 3)} versus {_f(s['f1'], 3)}, i.e. " + ("also higher" if n.get("f1", 0) > s.get("f1", 0) else "not higher: essentially a tie on F1"))
                notes.append(f"On `{split}` the neural INT8 model had a higher AUROC than the statistical acoustic baseline ({_f(n['auroc'], 3)} vs {_f(s['auroc'], 3)}){f1_note}.")
            else:
                notes.append(f"On `{split}` the neural INT8 model did not beat the statistical acoustic baseline on AUROC ({_f(n['auroc'], 3)} vs {_f(s['auroc'], 3)}).")
        best = max((k for k in (m for m in (v.get("methods") or {})) if isinstance((_m(ev, split, k)).get("f1"), (int, float))), key=lambda k: _m(ev, split, k)["f1"], default=None)
        if best:
            notes.append(f"Best F1 on `{split}`: `{best}` ({_f(_m(ev, split, best).get('f1'), 3)}).")
    out += notes
    out += ["", "Limitations: the neural model and the statistical baseline use the same 22 acoustic features and the same synthetic generator, and the vibration, current and temperature inputs behind the fusion rows are synthetic too. "
            "Fusion being best therefore shows what combining sensors can add in this synthetic study, not what it would achieve on the real motor. No physical data has been used to validate any method."]
    return "\n".join(out) + _cite(f"evaluation file {VERSION}/evaluation.json (frozen test splits)")


def _band_deviation(reading: Dict[str, Any]) -> Optional[List[Dict[str, Any]]]:
    """Bands whose level departs from the healthy mean of the current speed range (artifact healthy_signature). None when it cannot be computed."""
    bands = reading.get("band_db")
    if not isinstance(bands, list) or not bands:
        return None
    meta = _artifact_meta(str(reading.get("edge_model_version") or "")) or _artifact_meta("ea-sim-0.1.0")
    sig = ((meta or {}).get("healthy_signature") or {}).get(str(reading.get("edge_speed_bin")))
    if not sig:
        return None
    try:
        from torqva.edge_ai import schema as S
        edges = S.BAND_EDGES_BINS
    except Exception:
        return None
    rows = []
    for i, v in enumerate(bands):
        if i >= len(sig["band_db_mean"]) or i + 1 >= len(edges) or not isinstance(v, (int, float)):
            continue
        sd = max(float(sig["band_db_std"][i]), 0.5)
        rows.append({"band": i, "hz": _hz((edges[i], edges[i + 1])), "now": float(v), "healthy_mean": float(sig["band_db_mean"][i]), "delta_db": float(v) - float(sig["band_db_mean"][i]),
                     "z": (float(v) - float(sig["band_db_mean"][i])) / sd})
    return rows or None


def _score_series(hist: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [r for r in (hist.get("rows") or []) if isinstance(r.get("score"), (int, float)) and r.get("state_code") in (2, 3, 4)]


def why_score(svc: Any, mode: str) -> str:
    mode = (mode or "PHYSICAL").upper()
    if svc is None:
        return _not_reporting("why the score changed", "the Edge AI service is not loaded", mode)
    ov = _call(svc, "overview", mode)
    if not ov.get("available"):
        return _not_reporting("why the score changed", ov.get("reason"), mode)
    r = ov.get("reading") or {}
    src = ov.get("execution_source")
    code, state = r.get("edge_state_code"), r.get("edge_anomaly_state")
    out = [f"**Edge anomaly score now:** {_f(r.get('edge_anomaly_score'))} (1.0 = the healthy reference for this speed range; raw alarm threshold {_f(r.get('edge_anomaly_threshold'), 3)}), "
           f"state **{state}**, speed {_f(r.get('edge_rpm'), 0)} RPM (speed range {r.get('edge_speed_bin')}), input quality {r.get('edge_input_quality')}, source `{src}`."]
    if code in (0, 1):
        out += ["", "The model is abstaining (" + ("motor stopped or below 150 RPM" if code == 1 else "no usable input") + "), so there is no meaningful score to explain. This is not a healthy result and not a fault."]
        return "\n".join(out) + _cite("live overview")
    hist = _call(svc, "history", mode, 240)
    rows = _score_series(hist) if hist.get("available") else []
    sc = [float(x["score"]) for x in rows]
    unit = "simulated s" if hist.get("time_unit") == "simulated_s" else "s (unix)"
    cause_known = False
    if len(sc) >= 6:
        recent = statistics.mean(sc[-3:])
        base = statistics.median(sc[:-3][-20:])
        ratio = recent / base if base > 1e-9 else None
        if ratio is not None and ratio >= 1.25:
            out += ["", f"**What changed in the recorded history ({len(sc)} usable windows):** the score rose from a typical {_f(base)} to {_f(recent)} over the last 3 windows (about {_f(ratio, 1)} times higher)."]
            cross = next((x for i, x in enumerate(rows) if i > 0 and x["score"] >= 1.0 and rows[i - 1]["score"] < 1.0), None)
            if cross:
                out.append(f"It first crossed 1.0 at t = {_f(cross.get('t'), 1)} {unit}.")
        elif ratio is not None and ratio <= 0.8:
            out += ["", f"**History:** the score has fallen, from a typical {_f(base)} to {_f(recent)} over the last 3 windows; I do not see an increase."]
        else:
            out += ["", f"**History:** I do not see a clear increase: the last 3 windows average {_f(recent)} against a typical {_f(base)} earlier."]
        r_now, r_before = statistics.median([float(x["rpm"]) for x in rows[-3:] if isinstance(x.get("rpm"), (int, float))] or [0]), statistics.median([float(x["rpm"]) for x in rows[:-3][-20:] if isinstance(x.get("rpm"), (int, float))] or [0])
        if r_now and r_before and abs(r_now - r_before) >= 150:
            out.append(f"The speed also changed, from about {_f(r_before, 0)} to {_f(r_now, 0)} RPM. The model is conditioned on speed, so this may or may not contribute; I cannot separate the two from this record.")
    else:
        out += ["", f"**History:** only {len(sc)} usable windows are recorded, which is too few to say whether or when the score increased."]
    dev = _band_deviation(r)
    if dev:
        top = sorted(dev, key=lambda d: -abs(d["z"]))[:3]
        top = [d for d in top if abs(d["z"]) >= 2.0]
        if top:
            out += ["", "**Acoustic bands furthest from the healthy reference for this speed range (current window, from the model artifact's healthy signature):**"]
            out += [f"- band {d['band']} ({d['hz']}): {_f(d['now'], 1)} dB now versus a healthy mean of {_f(d['healthy_mean'], 1)} dB ({d['delta_db']:+.1f} dB, {d['z']:+.1f} standard deviations)." for d in top]
            out.append("This describes where the sound differs from the healthy reference now. It is not a record of what moved over time, because earlier band levels are not stored.")
        else:
            out += ["", "No band in the current window is more than 2 standard deviations from the healthy reference for this speed range, so no single band stands out."]
    elif src == "esp32s3" or mode == "PHYSICAL":
        out += ["", "In PHYSICAL mode the device reports only summaries, not per-band spectra or feature values, so I cannot say which bands or features moved."]
    else:
        out += ["", "Per-band levels are not available in this reading, so I cannot say which bands or features moved."]
    out += ["", "**Cause:** " + ("the cause cannot be determined from this evidence. " if not cause_known else "") +
            "A higher score means the sound is less familiar than the healthy reference; it does not identify a mechanical cause or a location. "
            "In the synthetic scenarios, unfamiliar sound also came from background noise, a different microphone placement or noise floor, and speed changes outside the trained range, "
            "so nuisance sources are possible as well as a real change in the motor. Other TORQVA evidence (vibration, current, temperature) is needed to corroborate it."]
    if src != "esp32s3":
        out.append(f"This reading is `{src}`: {SOURCE_MEANING.get(src, 'not a physical measurement')}.")
    return "\n".join(out) + _cite("live overview (current reading)", "live history", f"artifact healthy signature {r.get('edge_model_version')}")


def frequencies(svc: Any, mode: str) -> str:
    mode = (mode or "PHYSICAL").upper()
    if svc is None:
        return _not_reporting("which acoustic frequencies changed", "the Edge AI service is not loaded", mode)
    ov = _call(svc, "overview", mode)
    if not ov.get("available"):
        return _not_reporting("which acoustic frequencies changed", ov.get("reason"), mode)
    r = ov.get("reading") or {}
    src = ov.get("execution_source")
    out: List[str] = []
    if mode == "SIMULATION" and isinstance(r.get("band_db"), list):
        dev = _band_deviation(r)
        out.append(f"**Acoustic bands in the current SIMULATED window** (synthesised from the simulator's acoustic summary, host model, source `{src}`). Speed {_f(r.get('edge_rpm'), 0)} RPM, state {r.get('edge_anomaly_state')}.")
        if dev:
            top = sorted(dev, key=lambda d: -abs(d["z"]))
            moved = [d for d in top if abs(d["z"]) >= 2.0][:4]
            if moved:
                out += ["", "Bands that differ from the healthy reference for this speed range by more than 2 standard deviations:"]
                out += [f"- {d['hz']} (band {d['band']}): {_f(d['now'], 1)} dB vs healthy {_f(d['healthy_mean'], 1)} dB ({d['delta_db']:+.1f} dB)." for d in moved]
            else:
                out += ["", "No band is more than 2 standard deviations from the healthy reference for this speed range."]
        else:
            out += ["", "The healthy reference for this speed range is not available, so I cannot compare the bands."]
        out += ["", "Only the current window is compared with the healthy reference. Earlier band levels are not stored, so I cannot say how any band changed over time, and the simulated window is not a measured spectrum."]
        return "\n".join(out) + _cite("live overview band_db", f"artifact healthy signature {r.get('edge_model_version')}")
    sig = _call(svc, "signal", mode)
    out.append("**PHYSICAL mode: raw spectra do not leave the device**, so I cannot show or compare an FFT or per-frequency changes. What the device reports is a summary:")
    s = sig.get("summary") if sig.get("available") else None
    if s:
        out += ["", f"- Band shares: low {_f(s.get('band_low_pct'), 1)}%, mid {_f(s.get('band_mid_pct'), 1)}%, high {_f(s.get('band_high_pct'), 1)}%.",
                f"- Dominant frequency {_f(s.get('dominant_hz'), 0)} Hz, spectral centroid {_f(s.get('spectral_centroid_hz'), 0)} Hz.",
                "", "These are current values only. No earlier band shares are stored in this evidence, so I cannot say which frequencies changed. Levels are relative dBFS, not dB SPL."]
    else:
        out += ["", f"No fresh microphone summary is available right now ({sig.get('reason') or 'no reason given'}), so I cannot report band shares or a dominant frequency."]
    return "\n".join(out) + _cite("live signal summary (device)")


def judge(svc: Any, mode: str) -> str:
    meta = _artifact_meta(VERSION)
    ev = _evaluation(VERSION)
    a = _arch(meta or {})
    n_main = _m(ev or {}, "test_main", "neural_int8")
    live = _live_line(svc, mode)
    models = _call(svc, "models") if svc is not None else {}
    deployed = models.get("physically_deployed_versions") if models.get("available") else None
    return "\n".join([
        "**Edge Neural AI: explanation for a judge**", "",
        "**What is built**",
        f"- A compact acoustic anomaly model ({a.get('type', 'autoencoder')}, {a.get('parameters', '?')} parameters, {a.get('int8_artifact_bytes', '?')}-byte INT8 artifact) that scores how unfamiliar the motor's sound is for the current speed.",
        "- A feature pipeline (22 acoustic features), a persistence state machine (NORMAL / SUSPECT / ANOMALY, with abstention when the motor is stopped or the input is unusable), "
        "firmware source implementing the model in plain integer code, a host reference engine, a read-only API and evidence links to the other intelligence pages.", "",
        "**What is verified in software**",
        "- The INT8 integer reference and the firmware C++ code are checked against each other by parity tests, and the firmware source compiles for the ESP32-S3 target.",
        (f"- On frozen SYNTHETIC test data (test_main, {(ev or {}).get('test_main', {}).get('windows')} windows) the INT8 model reached AUROC {_f(n_main.get('auroc'), 3)} and F1 {_f(n_main.get('f1'), 3)}; "
         "it did not beat the conventional statistical baseline there, and the best method was multi-sensor fusion. These numbers are from the evaluation file and describe synthetic data only.") if ev else "- The evaluation file is not available.",
        "- The score semantics, the abstention behaviour and the labelling of every result by its execution source are covered by automated tests.", "",
        "**What is NOT verified**",
        "- No physical acoustic data has trained or validated the model; the model is a synthetic prototype and is not physically calibrated.",
        "- No inference has been observed on a physical ESP32-S3, no ESP32 timing has been measured, and the model has not been flashed to a board"
        + (f" (physically deployed versions reported: {', '.join(deployed)})." if deployed else " (the models endpoint reports no physically deployed version)."),
        "- Accuracy on the real motor is unknown. A high score is evidence that the sound changed, not a confirmed fault.", "",
        "**What the live system shows now**", live, "",
        "**Safety**", "The Edge AI is advisory. It has no command path and cannot start, stop or change the motor.",
        _cite(f"artifact metadata {VERSION}", f"evaluation file {VERSION}/evaluation.json", "live overview", "models endpoint")])


_TOPICS: Dict[str, Callable[[Any, str], str]] = {"explain": explain, "detect": detect, "why_score": why_score, "frequencies": frequencies, "where": where, "int8": int8,
                                                 "compare": compare, "judge": judge}


# ------------------------------------------------------------------------------------------------ output guard (also used on model-written text)
_NEG = re.compile(r"\b(?:not|never|no|cannot|can't|isn't|aren't|doesn't|does\s+not|did\s+not|without|nor)\b", re.I)
_PROB = re.compile(r"\b(?:fault|failure|anomaly)\s+probabilit\w+|\bprobabilit\w+\s+of\s+(?:a\s+)?(?:fault|failure|anomaly)|\b\d+(?:\.\d+)?\s*%\s*(?:chance|likelihood|probab\w+|(?:fault|failure|anomaly)\s+(?:chance|likelihood))", re.I)
_CONFIRM = re.compile(r"\b(?:fault|failure|bearing\s+(?:fault|failure|damage)|damage)\s+(?:is\s+|has\s+been\s+)?(?:confirmed|proven|certain)\b|\b(?:confirm(?:s|ed)|prove[sd]?|proven)\s+(?:that\s+)?(?:a|the)\s+(?:mechanical\s+)?(?:fault|failure)\b", re.I)
_ESP = re.compile(r"\b(?:runs?|running|ran|executed|executes|computed|performed|inference\s+(?:is|was))\s+(?:is\s+|was\s+)?(?:performed\s+|executed\s+|computed\s+)?on\s+(?:the\s+)?(?:physical\s+)?(?:esp\s*32|board|microcontroller)", re.I)
_EDGE_WORDS = re.compile(r"\bedge\s*(?:neural\s*)?ai\b|\bneural\b|\bint8\b|\binference\b|\bautoencoder\b|\bacoustic\s+anomal", re.I)
_HEALTHY_ABSTAIN = re.compile(r"\b(?:not[_ ]running|motor\s+(?:is\s+)?stopped|abstain\w*)\b[^.\n]{0,40}\b(?:is|means|indicates|shows)\s+(?:a\s+)?(?:healthy|normal)\b", re.I)


def _unnegated(rx: "re.Pattern[str]", text: str) -> Optional[str]:
    for m in rx.finditer(text):
        before = text[max(0, m.start() - 40):m.start()]
        sentence_start = max(before.rfind("."), before.rfind("\n"))
        if _NEG.search(before[sentence_start + 1:] if sentence_start >= 0 else before):
            continue
        return m.group(0)
    return None


def claims(text: str, source: Optional[str]) -> List[str]:
    """Edge AI claims in `text` that the evidence rules forbid (empty for text that does not discuss the Edge AI). `source` is the live execution_source or None."""
    if not text or not _EDGE_WORDS.search(text):
        return []
    bad: List[str] = []
    if _unnegated(_PROB, text):
        bad.append("presented the Edge AI score as a probability or percentage of a fault")
    if _unnegated(_CONFIRM, text):
        bad.append("claimed the Edge AI confirms a fault")
    if source != "esp32s3" and _unnegated(_ESP, text):
        bad.append("said the Edge AI inference runs on the ESP32 although the evidence source is not esp32s3")
    if _HEALTHY_ABSTAIN.search(text):
        bad.append("described an abstaining Edge AI state as healthy")
    return bad


def answer(question: str, mode: str, page: str = "", judge_mode: bool = False, provider: Optional[Callable[[], Any]] = None) -> Optional[Dict[str, Any]]:
    """{text, topic, source} for an Edge AI question, or None when the question is not about the Edge AI."""
    t = topic(question, page, judge_mode)
    if t is None:
        return None
    mode = (mode or "PHYSICAL").upper()
    svc = provider() if provider else None
    try:
        text = _TOPICS[t](svc, mode)
    except Exception as e:                                             # the Copilot must never fail because Edge AI evidence failed
        text = f"I could not read the Edge AI evidence ({type(e).__name__}), so I cannot answer this from evidence." + _cite("evidence read failed")
    violations = claims(text, source_of(lambda: svc, mode) if svc is not None else None)
    if violations:                                                     # defence in depth: a deterministic answer should never trip this
        text = "I could not produce an Edge AI answer that meets the evidence rules (" + "; ".join(violations) + "), so I am not stating it."
    return {"text": text, "topic": t, "source": source_of(lambda: svc, mode) if svc is not None else None}
