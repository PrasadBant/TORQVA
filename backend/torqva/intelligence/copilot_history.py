"""Historical recording intelligence for the Copilot: resolve which recordings a question means, check they are comparable, compare them deterministically.

Read-only: it lists recordings through ``diag.sessions`` and reads them with the pure ``analyze_readings`` (no incident or assessment is written).
Rules kept in code:
* A recording is only ever taken from the question's own mode (Physical and Simulation are never mixed; ``diag.sessions`` filters by mode).
* An ambiguous reference ("the previous one" with nothing selected) gets a short clarification and the list of candidates, never a guess.
* Recordings are compared with their provenance class; operating-speed, sample-count and duration differences are reported as limits, not hidden.
* Every number comes from the recordings' own statistics or from copilot_calc; the language model computes nothing.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from torqva.intelligence import copilot_calc

ID = re.compile(r"\b\d{8}_\d{6}_[a-z]+\b", re.I)
SIGNALS = ("rpm", "current", "voltage", "housing", "vib_rms", "duty")
UNITS = {"rpm": "rpm", "current": "A", "voltage": "V", "housing": "°C", "vib_rms": "g", "duty": "%"}
PREV = re.compile(r"\b(previous|prior|earlier|before|last)\s+(?:one|run|session|recording)?|\bprevious\b", re.I)
LATEST_TWO = re.compile(r"\b(?:last|latest|two\s+most\s+recent|most\s+recent\s+two|two\s+latest)\s+two\b|\btwo\s+(?:latest|most\s+recent|last)\b", re.I)


def _fmt(x: Optional[float]) -> str:
    if x is None:
        return "n/a"
    a = abs(x)
    return f"{x:.{0 if a >= 1000 else 1 if a >= 100 else 2 if a >= 1 else 3}f}"


def _candidates(recs: List[Dict[str, Any]], n: int = 5) -> str:
    return "; ".join(f"{r['id']} ({r.get('class', 'unclassified').replace('_', ' ').lower()}, {_fmt(r.get('duration_s'))} s)" for r in recs[:n]) or "none"


def resolve(diag: Any, mode: str, question: str, selection: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """{'ids': [a, b]} when two recordings are identified, else {'clarify': text}."""
    recs = diag.sessions(mode.upper())
    by_id = {r["id"].lower(): r for r in recs}
    if not recs:
        return {"clarify": f"There are no {mode.lower()} recordings available for production history, so there is nothing to compare."}
    named = [i.lower() for i in ID.findall(question or "")]
    unknown = [i for i in named if i not in by_id]
    if unknown:
        return {"clarify": f"I can't find {', '.join(unknown)} among the {mode.lower()} recordings. Available: {_candidates(recs)}."}
    sel = str((selection or {}).get("session") or "").lower()
    if sel and sel in by_id and sel not in named:
        named = [sel] + named
    if len(named) >= 2:
        return {"ids": [by_id[named[0]]["id"], by_id[named[1]]["id"]]}
    if len(named) == 1 and PREV.search(question or ""):
        ids = [r["id"] for r in recs]
        i = ids.index(by_id[named[0]]["id"])
        if i + 1 < len(ids):
            return {"ids": [ids[i], ids[i + 1]], "note": f"'previous' taken as the next older {mode.lower()} recording, {ids[i + 1]}"}
        return {"clarify": f"{named[0]} is the oldest {mode.lower()} recording, so there is no earlier one to compare with."}
    if LATEST_TWO.search(question or "") and len(recs) >= 2:
        return {"ids": [recs[0]["id"], recs[1]["id"]], "note": "the two most recent recordings"}
    if len(recs) == 1:
        return {"clarify": f"Only one {mode.lower()} recording exists ({recs[0]['id']}), so there is nothing to compare it with."}
    return {"clarify": f"Which recordings should I compare? Select one in the page or name two ids. Available {mode.lower()} recordings: {_candidates(recs)}."}


def _column_mean(path: Any, col: str, valid: str) -> Dict[str, Any]:
    """Mean of one recorded column over rows whose valid flag is 1 (invalid cells stay missing; nothing is interpolated or zero-filled)."""
    import csv
    vals: List[float] = []
    try:
        with open(path, newline="", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                if r.get(valid) == "1":
                    try:
                        vals.append(float(r[col]))
                    except (TypeError, ValueError, KeyError):
                        continue
    except OSError:
        pass
    return {"mean": (sum(vals) / len(vals)) if vals else None, "n": len(vals)}


def compare(diag: Any, mode: str, a_id: str, b_id: str) -> Dict[str, Any]:
    from torqva.intelligence.diagnostics import analyze_readings                                 # local import: diagnostics imports the Copilot package
    base = diag._sessions_dir()
    recs = {r["id"]: r for r in diag.sessions(mode.upper())}
    out: Dict[str, Any] = {}
    for key, sid in (("a", a_id), ("b", b_id)):
        d = base / sid
        res = analyze_readings(d / "readings.csv", d / "events.csv", simulated=(mode.upper() == "SIMULATION"))
        res.setdefault("signals", {}).setdefault("vib_rms", _column_mean(d / "readings.csv", "vib_rms[g]", "vib_rms_valid"))
        out[key] = {"id": sid, "meta": recs.get(sid, {}), "analysis": res}
    return out


def answer(diag: Any, mode: str, question: str, selection: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Deterministic comparison text. {'text', 'complete': bool, 'ids', 'inputs'}; complete=False means a clarification was asked."""
    r = resolve(diag, mode, question, selection)
    if "clarify" in r:
        return {"text": r["clarify"], "complete": False, "clarification": True}
    try:
        c = compare(diag, mode, *r["ids"])
    except (OSError, ValueError, KeyError) as e:
        return {"text": f"The recordings could not be read ({type(e).__name__}); nothing is compared.", "complete": False}
    A, B = c["a"], c["b"]
    sa, sb = A["analysis"].get("signals") or {}, B["analysis"].get("signals") or {}
    sim = mode.upper() == "SIMULATION"
    cls = lambda x: (x["meta"].get("class") or ("SIMULATED" if sim else "UNCLASSIFIED")).replace("_", " ").lower()  # noqa: E731
    lim: List[str] = []
    if cls(A) != cls(B):
        lim.append(f"the recordings have different provenance ({cls(A)} vs {cls(B)})")
    ra, rb = (sa.get("rpm") or {}).get("mean"), (sb.get("rpm") or {}).get("mean")
    if ra is not None and rb is not None and max(ra, rb) > 0 and abs(ra - rb) / max(ra, rb) > 0.15:
        lim.append(f"mean speed differs ({_fmt(ra)} vs {_fmt(rb)} rpm), so differences in other signals may reflect the operating point, not a change in the motor")
    if (ra is None) != (rb is None):
        lim.append("shaft speed is missing in one recording, so operating conditions cannot be matched")
    na, nb = A["analysis"].get("samples", 0), B["analysis"].get("samples", 0)
    if min(na, nb) < 30:
        lim.append(f"one recording is very short ({na} and {nb} samples)")
    if not any(k in sa and k in sb and sa[k].get("mean") is not None and sb[k].get("mean") is not None for k in SIGNALS):
        return {"text": f"No signal has valid data in both {A['id']} and {B['id']}, so they cannot be compared.", "complete": True, "ids": r["ids"], "inputs": []}
    rows = []
    nums: List[float] = []
    for k in SIGNALS:
        ma, mb = (sa.get(k) or {}).get("mean"), (sb.get(k) or {}).get("mean")
        if ma is None or mb is None:
            continue
        pc = copilot_calc.pct_change(ma, mb)
        rows.append(f"| {k} ({UNITS[k]}) | {_fmt(ma)} | {_fmt(mb)} | {_fmt(mb - ma)} | {'n/a' if pc is None else f'{pc:+.1f} %'} |")
        nums += [round(ma, 3), round(mb, 3)]
    src = "SIMULATED" if sim else "HISTORICAL"
    head = (f"**Comparison of two {mode.lower()} recordings** ({src}, mean of valid samples). A = {A['id']} ({cls(A)}, {na} samples, {_fmt(A['analysis'].get('duration_s'))} s); "
            f"B = {B['id']} ({cls(B)}, {nb} samples, {_fmt(B['analysis'].get('duration_s'))} s)." + (f" Note: {r['note']}." if r.get("note") else ""))
    table = "| Signal | A | B | B - A | change |\n|---|---|---|---|---|\n" + "\n".join(rows)
    tail = ("**Limitations:** " + "; ".join(lim) + ".") if lim else "**Limitations:** means over each whole recording; comparable operating speeds, but no load measurement exists, so a difference is a change in readings, not a diagnosed fault."
    if not sim and "unverified" in (cls(A) + cls(B)):
        tail += " At least one recording is not verified physical data."
    return {"text": f"{head}\n\n{table}\n\n{tail}", "complete": True, "ids": r["ids"], "inputs": [A["id"], B["id"]], "numbers": nums, "limitations": lim}
