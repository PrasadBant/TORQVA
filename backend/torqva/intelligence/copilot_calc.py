"""Deterministic engineering calculations for the Copilot. The language model never computes a number: it is handed these results, or the
question is answered here directly. Every result carries its formula, its inputs and the provenance of each input.

Rules kept in code:
* Electrical input power (V x I) is not mechanical output power. Efficiency needs shaft torque, which the rig does not measure, so it is never claimed.
* A calculation uses only inputs whose source is MEASURED, DERIVED or COMMANDED (setpoint), never UNAVAILABLE; a STALE input is used but labelled stale.
* Units and the age of each input travel with the answer.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

LIVE = ("MEASURED", "DERIVED", "SIMULATED")
USABLE = LIVE + ("STALE", "COMMANDED")
_NUM = r"(-?\d+(?:\.\d+)?)"


def _fmt(x: float) -> str:
    a = abs(x)
    return f"{x:.{0 if a >= 1000 else 1 if a >= 100 else 2 if a >= 1 else 3}f}"


def _val(vals: Dict[str, Any], key: str) -> Optional[Dict[str, Any]]:
    v = (vals or {}).get(key)
    if not v or v.get("value") is None or v.get("source") not in USABLE:
        return None
    return {**v, "key": key}


def _prov(v: Dict[str, Any]) -> str:
    age = f", {v['age_s']:.1f} s old" if v.get("age_s") is not None else ""
    return f"{v.get('label', 'value')} {_fmt(float(v['value']))} {v.get('unit', '')} ({str(v.get('source')).lower()}{age})".replace("  ", " ")


def electrical_power(v: float, i: float) -> float:
    return v * i


def rpm_error(measured: float, setpoint: float) -> Dict[str, float]:
    err = measured - setpoint
    return {"error_rpm": err, "error_pct": (err / setpoint * 100.0) if setpoint else float("nan")}


def pct_change(a: float, b: float) -> Optional[float]:
    return None if a == 0 else (b - a) / abs(a) * 100.0


def _result(text: str, formula: str, inputs: List[Dict[str, Any]], numbers: List[float]) -> Dict[str, Any]:
    return {"text": text, "formula": formula, "inputs": [{"key": i.get("key"), "label": i.get("label"), "value": i.get("value"), "unit": i.get("unit"), "source": i.get("source"), "age_s": i.get("age_s")} for i in inputs],
            "numbers": numbers, "route": "CALC", "deterministic": True}


def calc_answer(question: str, vals: Dict[str, Any], mode: str = "") -> Optional[Dict[str, Any]]:
    """Answer a calculation question from the measurements, or None when the question is not a calculation this module owns."""
    q = (question or "").lower()
    stale_note = lambda *vs: " One input is STALE (not live)." if any(v.get("source") == "STALE" for v in vs) else ""  # noqa: E731
    sim = " These are SIMULATED values, not physical measurements." if (mode or "").upper() == "SIMULATION" else ""

    # explicit two-number percentage change: "percentage change from 0.30 to 0.42", "% change between 0.3 and 0.42"
    m = re.search(rf"(?:change|difference|increase|decrease)\s+(?:from|between)\s+{_NUM}\s*(?:[a-z%/°]+)?\s+(?:to|and)\s+{_NUM}", q)
    if m and re.search(r"percent|%", q):
        a, b = float(m.group(1)), float(m.group(2))
        pc = pct_change(a, b)
        if pc is None:
            return _result(f"The percentage change from {_fmt(a)} to {_fmt(b)} is undefined because the starting value is 0 (absolute change {_fmt(b - a)}).", "(b - a) / |a| x 100", [], [b - a])
        return _result(f"Change from {_fmt(a)} to {_fmt(b)}: {_fmt(b - a)} absolute, {pc:+.1f} % (formula (b - a) / |a| x 100). The units are those of the two numbers you gave.", "(b - a) / |a| x 100", [], [b - a, round(pc, 1)])

    if re.search(r"efficien|mechanical\s+(?:power|output)|shaft\s+(?:power|torque)|torque\s+output", q):
        return _result("Mechanical efficiency cannot be calculated: it needs measured shaft torque (mechanical output power = torque x angular speed), and this rig does not measure torque. "
                       "Electrical input power (voltage x current) is available and is not mechanical output power; a PWM duty or speed alone does not give efficiency.", "not computable: shaft torque unavailable", [], [])

    if re.search(r"(?:rpm|speed)\s+(?:error|deviation|difference|gap)|how\s+far\b.*\b(?:speed|rpm|setpoint|requested)|\b(?:speed|rpm)\b.*\b(?:from|vs|versus|against)\b.*\b(?:setpoint|requested|target|commanded)"
                 r"|how\s+(?:far|much)\s+(?:off|away|below|above|under|over|short|different|apart)\b.*\b(?:speed|rpm)|\b(?:speed|rpm)\b.*\b(?:differ\w*|off|short|below|above)\b.*\b(?:setpoint|target|requested|commanded)", q):
        rpm, sp = _val(vals, "rpm"), _val(vals, "setpoint")
        if not rpm:
            return _result("Speed error cannot be calculated: no shaft speed reading is available" + (f" ({(vals.get('rpm') or {}).get('reason')})" if (vals.get("rpm") or {}).get("reason") else "") + ".", "unavailable input: rpm", [], [])
        if not sp:
            return _result("Speed error cannot be calculated: no speed setpoint is available (the motor may not be commanded).", "unavailable input: setpoint", [], [])
        e = rpm_error(float(rpm["value"]), float(sp["value"]))
        return _result(f"Speed error = measured - setpoint = {_fmt(float(rpm['value']))} - {_fmt(float(sp['value']))} = {e['error_rpm']:+.0f} rpm ({e['error_pct']:+.1f} % of the setpoint). Inputs: {_prov(rpm)}; {_prov(sp)}." + stale_note(rpm, sp) + sim,
                       "error = rpm - setpoint", [rpm, sp], [round(e["error_rpm"]), round(e["error_pct"], 1)])

    if re.search(r"electrical\s+power|power\s+(?:draw|consumption|input)|\bwatts?\b|calculate\s+(?:the\s+)?power|how\s+much\s+power"
                 r"|power\s+(?:being\s+|currently\s+)?(?:drawn|consumed|used|pulled)|(?:compute|work\s+out|determine|find|calculate)\s+(?:the\s+)?(?:motor\s+)?power|how\s+many\s+watts", q):
        pw, vv, ii = _val(vals, "power"), _val(vals, "voltage"), _val(vals, "current")
        if vv and ii and vv.get("source") != "COMMANDED" and ii.get("source") != "COMMANDED":
            p = electrical_power(float(vv["value"]), float(ii["value"]))
            return _result(f"Electrical input power = voltage x current = {_fmt(float(vv['value']))} V x {_fmt(float(ii['value']))} A = {_fmt(p)} W. Inputs: {_prov(vv)}; {_prov(ii)}. "
                           "This is electrical input power, not mechanical output power, and it is not an efficiency." + stale_note(vv, ii) + sim, "P = V x I", [vv, ii], [round(p, 1)])
        if pw:
            return _result(f"{pw.get('label', 'Electrical input power')}: {_fmt(float(pw['value']))} W ({str(pw.get('source')).lower()}). This is electrical input power, not mechanical output power." + stale_note(pw) + sim, "reported value", [pw], [])
        return _result("Electrical power cannot be calculated: voltage and current are not both available" + (f" ({(vals.get('current') or {}).get('reason')})" if (vals.get("current") or {}).get("reason") else "") + ".", "unavailable inputs", [], [])

    return None
