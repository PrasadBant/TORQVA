"""Which evaluated model a question is about, and which passage of which report speaks for that model.

Word overlap cannot tell the reports apart: the Phase 1 baseline, the Phase 2 experimental candidate and the detector that runs today all have a "false-positive rate". So the IDENTITY a
question names (status, phase, baseline number, model or engine version, dataset or experiment id) is read first and is a constraint, not a search term:

  * a passage's identity is taken from the most specific place that states it: the row or sentence, the table's column header, the section heading, the document's title and opening;
  * a passage that states a DIFFERENT identity is rejected, and one that states none is rejected too, so an unknown phase, version or dataset is declined instead of answered from a neighbour;
  * among the passages that remain, the evaluation quantity asked for must be stated, then provenance decides: a final result before a development or superseded one, unless the question asks for that one.
Nothing prefers a newer document: an older benchmark is selected when the question names it. Pure functions; no I/O and no document names.
"""
from __future__ import annotations

import re
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Optional, Tuple

from . import copilot_support as S

NOUN = re.compile(r"\b(?:detectors?|classifiers?|forecasters?|predictors?|hypothesis models?|(?:diagnosis|diagnostic|anomaly|detection|forecast\w*) models?)\b", re.I)
METRICS: Tuple[Tuple[str, "re.Pattern[str]"], ...] = (
    ("false-positive rate", re.compile(r"\bfalse[- ](?:positives?|alarms?)(?: rates?)?\b|\bFPR\b", re.I)),
    ("event recall", re.compile(r"\bevents? (?:recall|detection(?: rate)?)\b|\bdetection rate\b|\bevents? detected\b|\brecall\b", re.I)),
    ("precision", re.compile(r"\bprecision\b", re.I)),
    ("F1", re.compile(r"\bf1\b", re.I)),
    ("accuracy", re.compile(r"\baccura(?:cy|te)\b", re.I)),
    ("latency", re.compile(r"\blatency\b", re.I)),
    ("coverage", re.compile(r"\bcoverage\b", re.I)),
    ("AUROC", re.compile(r"\bauroc\b", re.I)),
)
_ASK_STATUS = (
    ("experimental", re.compile(r"\b(?:experimental|candidates?|selected|unpromoted)\b", re.I)),
    ("active", re.compile(r"\b(?:active|live|runtime|deployed|in use)\b", re.I)),
    ("baseline", re.compile(r"\b(?:baselines?(?!\s*\d)|existing)\b", re.I)),
)
_DOC_STATUS = (
    ("experimental", re.compile(r"\b(?:experimental|candidates?|selected|not promoted)\b", re.I)),
    ("active", re.compile(r"\b(?:active (?:runtime|live|detector|model)|live (?:service )?detector|runtime)\b", re.I)),
    ("baseline", re.compile(r"\b(?:baselines?|existing|as deployed|engine-fitted)\b", re.I)),
)
# "Selected" and "candidate" are ordinary words: another study's selected method is not the experimental candidate. They state that status only in a document that itself ties them to it.
WEAK_STATUS = re.compile(r"\b(?:candidates?|selected)\b", re.I)
STRONG_STATUS = re.compile(r"\b(?:experimental|not promoted)\b", re.I)
PHASE = re.compile(r"\bphase[ -]?(\d+)\b", re.I)
BASELINE_NO = re.compile(r"\bbaseline[ -]?(\d+)\b", re.I)
NAMED_VERSION = re.compile(r"\b[a-z][a-z-]*-\d+\.\d+(?:\.\d+)*\b", re.I)
BARE_VERSION = re.compile(r"\b(?:version |v)(\d+(?:\.\d+)+)\b", re.I)
DATASET = re.compile(r"\bsimds_[0-9a-f]+\b|\b[a-z]+(?:-[a-z]+)*-bench-v\d+\b", re.I)
VALUE = re.compile(r"\d+\.\d+|\d+ ?%|\b\d+ ?(?:/|of) ?\d+")
SELF = re.compile(r"\bcopilot\b", re.I)                                   # a report's section about the Copilot describes questions and answers; it is not evidence for any other subject
ASKS_SELF = re.compile(r"\b(?:copilot|assistant|chat ?bot|retriev\w+)\b", re.I)
COMPARED = re.compile(r"\b(?:over|than|against|versus|vs\.?|unlike) (?:the )?(?:existing|baseline|live|active|experimental|selected)\b(?: \w+)?", re.I)     # what a passage compares its subject WITH is not its subject
ASIDE = re.compile(r"\([^():]{1,40}: [^()]*\)")                              # "(Baseline 1: c4d7...)" gives another item's value beside the subject's
REJECTED = re.compile(r"\brejected\b", re.I)                               # a variant that was turned down is not the candidate the report selected
TRANSIENT = re.compile(r"\bhealthy[- ]transient\b", re.I)                   # a narrower condition than "healthy", like the out-of-distribution roles
ASKS_ID = re.compile(r"\b(?:ids?|identifiers?)\b|\b(?:which|what) dataset\b", re.I)
PER = re.compile(r"\bper (?:[a-z]+ )?(?:second|minute|hour|day|episode|run)\b", re.I)          # a rate asked for per hour is not answered by a rate per window
IDENTIFIER = re.compile(r"\b[a-z]+_[0-9a-f]{6,}\b", re.I)
GRAIN = re.compile(r"\b(event|window)s? (?:recall|detection|false|FPR|F1|precision)\b", re.I)          # an event recall and a window recall are different quantities
SIGNED = re.compile(r"(?<![\w.])[+\u2212-]\d+(?:\.\d+)? ?%?")                    # a signed number is a difference between two models, not the value of either
ASKS_CHANGE = re.compile(r"\b(?:gain|improve\w*|better|worse|differ\w*|change\w*|increase\w*|decrease\w*|bias|skill)\b", re.I)
SHIFTED = re.compile(r"\bout[- ]of[- ]distribution\b|\bood", re.I)
DEVELOPMENT = re.compile(r"\b(?:val|validation)\*{0,2} split|development (?:work|data|\(validation\))|\baudit\b", re.I)
ASKS_DEVELOPMENT = re.compile(r"\b(?:validation|development|audit)\b", re.I)
HISTORIC = re.compile(r"\bas shipped\b|\bpre-fix\b|\bbefore the fix\b|\bsuperseded\b", re.I)
ASKS_HISTORIC = re.compile(r"\b(?:shipped|before|superseded|earlier|previous(?:ly)?)\b", re.I)
YES_NO = re.compile(r"\s*(?:is|are|was|were|did|does|do|has|have|can)\b", re.I)
DEPENDENT = re.compile(r"(?:It|Its|They|Their|This|These|Those|Both)\b")
FACETS = ("status", "phase", "baseline", "version", "dataset")
LEVEL_WEIGHT = (1.0, 0.95, 0.92, 0.9, 0.75, 0.5)                         # row or sentence, column header, the paragraph's first sentence, section heading, document title and opening, a dataset id elsewhere in the document
Ident = Dict[str, FrozenSet[str]]


def _facets(text: str, status: Iterable[Tuple[str, "re.Pattern[str]"]]) -> Ident:
    t = ASIDE.sub(" ", COMPARED.sub(" ", text or ""))
    versions = {m.group(0).lower() for m in NAMED_VERSION.finditer(t)} | {m.group(1) for m in BARE_VERSION.finditer(t)}
    return {"status": frozenset(k for k, rx in status if rx.search(t)), "phase": frozenset(PHASE.findall(t)), "baseline": frozenset(BASELINE_NO.findall(t)),
            "version": frozenset(versions), "dataset": frozenset(m.group(0).lower() for m in DATASET.finditer(t))}


def question_identity(question: str) -> Optional[Dict[str, Any]]:
    """{'facets', 'metric', 'rest'} when the question asks about an identified evaluated model or evaluation, else None (every other question keeps the ordinary retrieval)."""
    q = question or ""
    facets = {k: v for k, v in _facets(q, _ASK_STATUS).items() if v}
    metric = next((m for m in METRICS if m[1].search(q)), None)
    if not facets or not (metric or NOUN.search(q) or facets.get("dataset") or facets.get("baseline") or (facets.get("phase") and facets.get("status"))):
        return None
    rest = q
    for rx in [r for _, r in _ASK_STATUS] + [PHASE, BASELINE_NO, DATASET, NAMED_VERSION, BARE_VERSION] + ([metric[1]] if metric else []):
        rest = rx.sub(" ", rest)
    loose = "experimental" in facets.get("status", ()) and not STRONG_STATUS.search(q)          # the question itself only says "selected" or "candidate", so a document that says the same may answer it
    return {"facets": facets, "loose": loose, "metric": metric[0] if metric else None, "rest": S.content_terms(rest)}


def label(identity: Dict[str, Any]) -> str:
    f = identity["facets"]
    words = {"experimental": "the selected candidate" if identity.get("loose") else "the experimental candidate", "active": "the active runtime model", "baseline": "the baseline (existing) model"}
    return ", ".join([words[s] for s in sorted(f.get("status", ()))] + [f"Phase {p}" for p in sorted(f.get("phase", ()))] + [f"Baseline {b}" for b in sorted(f.get("baseline", ()))]
                     + sorted(f.get("version", ())) + sorted(f.get("dataset", ())))


def _aliases(opening: str) -> List[Ident]:
    """A table row in a document's opening that names several identities ('Baseline 1 (Phase 1) | physics-2.0.0') says they are the same thing IN THAT DOCUMENT."""
    out = []
    for line in opening.splitlines():
        if line.lstrip().startswith("|"):
            f = {**_facets(line, ()), "status": frozenset()}
            if sum(1 for v in f.values() if v) >= 2:
                out.append(f)
    return out


def _expand(f: Ident, aliases: List[Ident]) -> Ident:
    hit = [a for a in aliases if any(f[k] & a[k] for k in FACETS)]
    return {k: f[k].union(*(a[k] for a in hit)) for k in FACETS} if hit else f


def parse_units(path: str, text: str) -> List[Dict[str, Any]]:
    """Every sentence and table row of a document, each with the places that say what it is about. Wrapped lines are joined first, so no unit is half a sentence."""
    lines = text.splitlines()
    title = next((ln.lstrip("# ").strip() for ln in lines if ln.startswith("#")), path)
    opening = text[:2500]
    aliases = _aliases(opening)
    bound = any(WEAK_STATUS.search(ln) and STRONG_STATUS.search(ln) for ln in lines)

    def facets(s: str) -> Ident:
        f = _facets(s if bound else WEAK_STATUS.sub(" ", s), _DOC_STATUS)
        return {**f, "status": f["status"] | {"selected"}} if not bound and WEAK_STATUS.search(COMPARED.sub(" ", s)) else f

    doc_f = facets(title)
    open_f = _facets(opening, ())
    doc_f = _expand({**doc_f, "version": doc_f["version"] | open_f["version"], "dataset": open_f["dataset"]}, aliases)
    mentioned = _facets(text, ())["dataset"]
    development = bool(DEVELOPMENT.search(title + "\n" + text[:900]))
    units: List[Dict[str, Any]] = []
    heading, header, caption, para = title, "", "", []

    def add(unit: str, cols: str, lead: str = "") -> None:
        unit = unit.strip()
        if len(unit) < 12:
            return
        levels = [_expand(facets(unit), aliases), _expand(facets(cols), aliases), _expand(facets(lead), aliases), _expand(facets(heading), aliases), doc_f,
                  {**{k: frozenset() for k in FACETS}, "dataset": mentioned}]
        units.append({"path": path, "title": title, "heading": heading, "header": cols, "unit": unit, "levels": levels, "development": development,
                      "t_unit": frozenset(S.terms(unit)), "t_header": frozenset(S.terms(cols)), "t_heading": frozenset(S.terms(heading + " " + title))})

    def flush() -> None:
        body = " ".join(para).replace("**", "").replace("`", "")
        para.clear()
        sents: List[str] = []
        for s in S.SENTENCE_END.split(body):
            if sents and (len(s) < 40 or DEPENDENT.match(s)):
                sents[-1] += " " + s                                              # "It does not run in the product." is only a statement together with the sentence that names its subject
            else:
                sents.append(s)
        for s in sents:
            add(s, "", sents[0] if s is not sents[0] else "")

    for i, raw in enumerate(lines):
        s = raw.strip()
        if s.startswith("|"):
            if para:                                                              # "Healthy FPR by role:" directly above a table says what its numbers are
                last = " ".join(para).replace("**", "").replace("`", "").strip()
                caption = S.SENTENCE_END.split(last)[-1] if last.endswith(":") else ""
            flush()
            row = " | ".join(c.strip() for c in s.strip("|").split("|")).replace("**", "").replace("`", "")
            if re.fullmatch(r"[|:\-\s]+", s):
                continue
            if i + 1 < len(lines) and re.fullmatch(r"\s*\|[|:\-\s]+", lines[i + 1]):
                header = (caption + " " if caption else "") + row
                continue
            add(row, header)
            continue
        header = ""
        if s:
            caption = ""
        if s.startswith("#"):
            flush()
            heading = s.lstrip("#").strip() or title
        elif not s:
            if para and para[-1].rstrip("* ").endswith(":"):
                caption = S.SENTENCE_END.split(" ".join(para).replace("**", "").replace("`", ""))[-1].strip()
            flush()
        else:
            if re.match(r"(?:[-*+]|\d+[.)])\s+", s):
                flush()
                s = re.sub(r"^(?:[-*+]|\d+[.)])\s+", "", s)
            para.append(s)
    flush()
    return units


def _support(want: Dict[str, FrozenSet[str]], levels: List[Ident], loose: bool = False) -> float:
    """How directly the passage states the identity asked for; 0 when the most specific place that states a facet states another value, or no place states it."""
    w = 1.0
    if "phase" in want and "baseline" not in want and not any(lv["phase"] for lv in levels[:4]) and any(lv["baseline"] for lv in levels[:4]):
        return 0.0                                                            # the phase comes only from the title, and the section is about a numbered baseline the document does not tie to that phase
    for facet, asked in want.items():
        for weight, lv in zip(LEVEL_WEIGHT, levels):
            have = lv[facet]
            if have:
                ok = asked <= have if facet != "version" else all(any(a == h or h.endswith("-" + a) for h in have) for a in asked)
                if not ok and loose and facet == "status" and "selected" in have:
                    ok, weight = True, 0.7 * weight                               # below any document that states the status itself
                if not ok:
                    return 0.0
                w *= weight
                break
        else:
            return 0.0
    return w


def _value_of(metric: "re.Pattern[str]", unit: str) -> bool:
    """The passage gives the metric a number: one follows it in the same clause, or closely precedes it ("0 % false alarms"). A number that belongs to another quantity of the row does not count."""
    for m in metric.finditer(unit):
        after = re.split(r"[;|]|\. ", unit[m.end():], maxsplit=2)
        cell = after[0] if VALUE.search(after[0]) or len(after) < 2 or "|" not in unit[m.end():m.end() + len(after[0]) + 2] else after[1]      # "FPR | 0.755": the value is the next cell
        if VALUE.search(cell[:90]) or VALUE.search(unit[max(0, m.start() - 25):m.start()]):
            return True
    return False


def rank(question: str, identity: Dict[str, Any], units: Iterable[Dict[str, Any]], idf: Callable[[str], float], k: int = 5) -> List[Dict[str, Any]]:
    """The best-supported units, at most one per document section, best first. Empty when no document states the asked-for fact about the named model."""
    want, rest = identity["facets"], identity["rest"]
    metric = next((rx for name, rx in METRICS if name == identity["metric"]), None)
    self_ok, dev_ok, old_ok, shifted = (bool(rx.search(question)) for rx in (ASKS_SELF, ASKS_DEVELOPMENT, ASKS_HISTORIC, SHIFTED))
    need_value = (metric is not None and not YES_NO.match(question)) or S.asks_quantity(question)
    total = sum(S._idf_of(idf, t) for t in rest)
    grain = (GRAIN.findall(question) or [""])[0].lower()
    per, change = PER.search(question), bool(ASKS_CHANGE.search(question))
    scored = []
    for u in units:
        if not self_ok and (SELF.search(u["heading"]) or SELF.search(u["unit"])):
            continue
        if need_value and not (VALUE.search(u["unit"]) if metric else re.search(r"\d", u["unit"])):
            continue
        if (REJECTED.search(u["unit"]) and not REJECTED.search(question)) or (ASKS_ID.search(question) and not IDENTIFIER.search(u["unit"])):
            continue
        grains = {g.lower() for g in GRAIN.findall(u["unit"] + " " + u["header"])}
        if grain and grains and grain not in grains:
            continue
        if per and per.group(0).split()[-1].lower() not in (u["unit"] + " " + u["header"]).lower():
            continue
        sup = _support(want, u["levels"], identity.get("loose", False))
        if not sup:
            continue
        if metric:
            stated = 1.0 if (_value_of(metric, u["unit"] if change else SIGNED.sub(" ", u["unit"])) if need_value else metric.search(u["unit"])) else 0.95 if metric.search(u["header"]) else 0.0
            if not stated:
                continue
        got = sum(S._idf_of(idf, t) * (1.0 if t in u["t_unit"] else 0.7 if t in u["t_header"] else 0.5 if t in u["t_heading"] else 0.0) for t in rest)
        cov = got / total if total else 1.0
        if not metric and cov < 0.5:
            continue
        s = sup * ((0.5 * stated + 0.5 * cov) if metric else cov)
        if u["development"] and not dev_ok:
            s *= 0.6
        if TRANSIENT.search(u["unit"]) and not TRANSIENT.search(question):
            s *= 0.6
        if HISTORIC.search(u["unit"]) and not old_ok:
            s *= 0.5
        if bool(SHIFTED.search(u["unit"] + " " + u["header"])) != shifted:
            s *= 0.6
        scored.append((s, u))
    scored.sort(key=lambda x: (-x[0], len(x[1]["unit"])))
    out, seen = [], set()
    for s, u in scored:
        key = (u["path"], u["heading"])
        if key in seen:
            continue
        seen.add(key)
        body = (f"Columns: {u['header']}\n" if u["header"] else "") + u["unit"]
        out.append({"path": u["path"], "heading": u["heading"], "text": body[:650], "full": body, "unit": u["unit"], "score": round(10 * s, 2), "klass": "research", "identity": label(identity)})
        if len(out) >= k:
            break
    return out


def answer(identity: Dict[str, Any], hits: List[Dict[str, Any]]) -> Dict[str, Any]:
    """The best hit quoted with its section and column names (a bare row of numbers does not say which model each number belongs to), or a decline that names what was looked for."""
    chosen = [h for h in hits if h.get("identity")]
    what = label(identity)
    if not chosen:
        return S._decline(f"no project document states {identity['metric'] or 'this'} for {what}")
    h = chosen[0]
    n = hits.index(h) + 1
    cols = f"Columns: {h['full'].splitlines()[0][9:]}\n" if h["full"].startswith("Columns: ") else ""
    conf = round(min(1.0, h["score"] / 10), 2)
    return {"answered": True, "text": f"About {what}, from \"{h['heading']}\":\n{cols}{h['unit']} [doc {n}]", "confidence": conf, "coverage": conf,
            "citations": [{"n": n, "path": h["path"], "heading": h["heading"], "unit": h["unit"]}], "reason": None}
