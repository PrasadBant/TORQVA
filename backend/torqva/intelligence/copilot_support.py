"""Question understanding, extractive answers and claim-level validation for the Copilot's document path.

The model is not trusted to pick the right passage or to stay on topic, so three things are done in code:
  * ``content_terms``: what a question is actually asking about (stop words, question words and generic rig words removed, words stemmed);
  * ``extract_answer``: when the retrieved passages really cover those terms, the answer is the supporting sentences themselves, cited, never a paraphrase;
    when they do not, ``abstain`` says so and names what was searched;
  * ``validate_answer``: a model-written answer is accepted only if each sentence is RELEVANT to the question and each number in it sits next to the same topic words in ONE
    passage. A number that merely appears somewhere in the retrieved text, or a citation that exists, is not support.
No network, no model, no I/O: every function is deterministic and unit-testable.
"""
from __future__ import annotations

import re
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

TOKEN = re.compile(r"[a-z0-9]+")
STOP = frozenset("""a about above after again all also am an and any are as at be because been before being below between both but by can could did do does doing down during each few for from further had has have having
he her here hers him his how i if in into is it its itself just me more most my no nor not now of off on once only or other our out over own same she should so some such than that the their them then there these they
this those through to too under until up very was we were what when where which while who whom why will with would you your yours tell please give show explain describe list mean means meant used use using uses get gets""".split())
GENERIC = frozenset("""rig rigs torqva project system systems application app software tool thing things one two three four many much long big high low new old good bad make made makes work works working
happens happen make made number count amount value values type kind part threshold thresholds""".split())
NUMBER = re.compile(r"(?<![a-z0-9.])(\d+(?:[.,]\d+)?)(?![a-z0-9])", re.I)
SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9*`(\[|-])")
LIVE = re.compile(r"\b(?:right now|currently|at the moment|at this moment|live|latest|just now|today'?s? reading|this run|this session|this recording|this incident|the current (?:state|status|reading|value|run)|"
                  r"is the (?:motor|shaft|rig|drive|board|device)|are the (?:motor|sensors?)|why is (?:the|my) |why did (?:the|my) |has (?:the )?(?:motor|rig|drive) (?:been|started|stopped)|how healthy|health score|anomaly score|"
                  r"is (?:there|it) (?:an?|any) (?:anomaly|fault|problem|alarm|issue)|what is (?:wrong|happening) with|is anything wrong|"
                  r"(?:present|current) (?:state|status|condition)|state of the (?:rig|motor|system)|(?:what|anything) should i (?:check|look at|inspect)|check next|"
                  r"the current (?:housing|motor|shaft|bus|supply|vibration|temperature|speed|rpm|voltage|trend)|(?:housing|motor|vibration|temperature|speed|voltage) trend)\b", re.I)


RARE_IDF = 2.5          # an index term in roughly 1 chunk in 12 or rarer; below this a word is background ("motor", "check", "next")


def stem(w: str) -> str:
    full = w
    if len(w) <= 3 or w.isdigit() or any(ch.isdigit() for ch in w):
        return w
    if w.endswith("ies") and len(w) > 4:
        w = w[:-3] + "y"
    elif w.endswith(("sses", "xes", "ches", "shes")):
        w = w[:-2]
    elif w.endswith("ing") and len(w) > 5:
        w = w[:-3]
    elif w.endswith("ed") and len(w) > 4:
        w = w[:-2]
    elif w.endswith("s") and not w.endswith(("ss", "us", "is")) and len(w) > 3:
        w = w[:-1]
    if w != full and full.endswith(("ing", "ed")) and len(w) > 3 and w[-1] == w[-2] and w[-1] not in "aeioulsz":
        w = w[:-1]                                                              # running -> run, tripped -> trip (install, pass and buzz keep their double letter)
    if w.endswith("e") and len(w) > 3:
        w = w[:-1]
    return w


COMPOUND = re.compile(r"[a-z0-9]+(?:[_-][a-z0-9]+)+")


def norm(text: str) -> str:
    return (text or "").lower().replace("’", "'")


def _emit(tok: str, out: List[str]) -> None:
    if tok in STOP or (len(tok) <= 2 and not tok.isdigit()):
        return
    out.append(stem(tok))


def terms(text: str) -> List[str]:
    """Stemmed terms with stop words removed (digits kept: '70', '2000', 'esp32' carry meaning).

    A compound identifier ('RPM_LOSS', 'rpm-loss', 'Wi-Fi', 'over-current') yields its parts AND the joined form ('rpmloss', 'wifi', 'overcurrent'), so a question that writes it one way
    finds a document that writes it another way. The same function runs on the question and on the documents."""
    out: List[str] = []
    t = norm(text)
    for m in COMPOUND.finditer(t):
        joined = re.sub(r"[_-]", "", m.group(0))
        if len(joined) > 3:
            _emit(joined, out)
    for tok in TOKEN.findall(t):
        _emit(tok, out)
    return out


def content_terms(question: str) -> List[str]:
    seen: List[str] = []
    for t in terms(question):
        if t in GENERIC or stem(t) in GENERIC:
            continue
        if t not in seen:
            seen.append(t)
    return seen


def is_live_question(question: str) -> bool:
    """A question about THIS run, THIS moment or THIS device: it needs the measurements, not the documents."""
    return bool(LIVE.search(question or ""))


TELEMETRY = re.compile(r"condition|health|anomal|fault|trend|vibrat|temperat|\bcurrent\b|voltage|\brpm\b|\bspeed\b|power\b|torque|\bload\b|noise|audio|sound|measur|reading|evidence|incident|finding|recommend|"
                       r"check next|should i check|happening|status|overall|telemetry|missing|stale|fresh|baseline|drift|stable|wrong|problem|alarm|abnormal|degrad|bearing|fail(?:ed|s|ure|ing)?\b|faulty|broken|damage|healthy|defect|malfunction|limit(?:s|ing)?\b", re.I)


def is_measurement_question(question: str) -> bool:
    """True when the question is in the vocabulary of the live measurements and findings, so the evidence answer for the current run is a relevant response to it."""
    return bool(TELEMETRY.search(question or ""))


# ---------------------------------------------------------------------------------------------------------------- extractive answers

def split_units(text: str) -> List[str]:
    """Lines and sentences (a Markdown table row or bullet is one unit; long paragraphs split at sentence ends)."""
    units: List[str] = []
    for line in (text or "").splitlines():
        s = line.strip()
        if not s or re.fullmatch(r"[|:\-\s]+", s):
            continue
        s = re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+", "", s)
        s = s.strip("| ").replace("**", "").replace("`", "")
        if len(s) > 260:
            units.extend(p.strip() for p in SENTENCE_END.split(s) if p.strip())
        else:
            units.append(s)
    return [u for u in units if len(u) >= 12]


def _idf_of(idf: Callable[[str], float], t: str) -> float:
    try:
        return max(0.05, float(idf(t)))
    except Exception:                                                                     # noqa: BLE001
        return 1.0


def coverage(q_terms: Sequence[str], text: str, idf: Callable[[str], float]) -> float:
    """Share (0..1) of the question's content terms, weighted by rarity, that the text contains."""
    if not q_terms:
        return 0.0
    have = set(terms(text))
    tot = sum(_idf_of(idf, t) for t in q_terms)
    return sum(_idf_of(idf, t) for t in q_terms if t in have) / tot if tot else 0.0


def unit_coverage(q_terms: Sequence[str], heading: str, unit: str, idf: Callable[[str], float]) -> float:
    """Coverage of a sentence by the question's terms; a term that only the section heading carries counts half (the heading says what the section is about, the sentence is what it says)."""
    if not q_terms:
        return 0.0
    have, head = set(terms(unit)), set(terms(heading))
    tot = sum(_idf_of(idf, t) for t in q_terms)
    got = sum(_idf_of(idf, t) * (1.0 if t in have else 0.5 if t in head else 0.0) for t in q_terms)
    return got / tot if tot else 0.0


def unknown_terms(q_terms: Sequence[str], known: Callable[[str], bool]) -> List[str]:
    """Question terms that occur nowhere in the indexed documents (a name, a place, a price: nothing here can answer them)."""
    return [t for t in q_terms if not known(t)]


QUANTITY = re.compile(r"\bhow (?:many|much|long|big|large|small|often|fast|high|low|wide)\b|\bwhat (?:port|size|length|duration|period|frequency|timeout|threshold|limit|speed|current|voltage|rate|version|number)\b|"
                      r"\bwhat (?:is|are) (?:the|each) [\w\s-]{0,30}?(?:size|length|duration|period|frequency|timeout|threshold|limit|rate|port|count|capacity|window)\b", re.I)


def asks_quantity(question: str) -> bool:
    return bool(QUANTITY.search(question or ""))


SPECIFICATION = re.compile(r"\b(?:threshold|limit|limits|trip|time-?out|protection|partition|window|frequency|rating|rated|maximum|minimum|default|configured|configuration|handled|handle|version|capacity)\b", re.I)


def asks_specification(question: str) -> bool:
    """A question for a documented design value (a threshold, a limit, a partition size): the answer is in the documents or nowhere, never in the live telemetry summary."""
    return bool(SPECIFICATION.search(question or "")) or asks_quantity(question)


# ---------------------------------------------------------------------------------------------------------------- what kind of question this is

# A question can be about the rig and still ask for something no engineering document records: a price, a running cost, a warranty, a head count, the weather. The retrieval score cannot tell,
# because the word "cost" also labels a compute-time row of a report and "manager" also names the Firmware Manager. So the KIND of the answer is decided from the question first, and a passage
# is quoted as the answer only when it states that kind of fact (a monetary amount for a money question), not when it merely shares the word.
COMPUTE_SENSE = re.compile(r"\b(?:compute|computational|inference|latency|run-?time|wall[- ]?time|memory|cpu|gpu|training|flops|milliseconds?|complexity)\b", re.I)
MONEY_ASK = re.compile(r"\b(?:prices?|priced|pricing|costs?|costly|expens\w*|cheap\w*|tariffs?|budgets?|invoices?|billing|roi|return on investment|payback|pay-?back|salar(?:y|ies)|wages?|subscriptions?|"
                       r"licen[cs]e fees?|quotes?|afford\w*|money|spend|spent|how much (?:does|would|will|is|are|do)\b[^?]{0,60}\b(?:run|operate|operating|running|buy|pay|charge))\b|[$€£₹]", re.I)
MONEY_EVIDENCE = re.compile(r"[$€£₹]\s?\d|\b\d[\d.,]*\s?(?:usd|eur|gbp|inr|rs\.?|rupees?|dollars?|euros?|pounds?|cents?)\b|(?:\bper|/)\s?kwh\b", re.I)
BUSINESS_ATTR = re.compile(r"\b(?:warrant(?:y|ies)|staff(?:ing)?|head ?count|technicians?|personnel|manpower|suppliers?|vendors?|sellers?|purchas\w*|delivery|lead time|in stock|serial numbers?|part numbers?|"
                           r"lifespans?|life-?times?|project managers?|sponsors?|customers?|clients?)\b", re.I)
EXTERNAL_ASK = re.compile(r"\b(?:weather|rain(?:ing|s)?|snow(?:ing)?|sunny|climate (?:outside|today)|news|stock market|share price|football|cricket|soccer|movies?|recipes?|capital of|ceo of|prime minister|"
                          r"president of|who (?:invented|founded|wrote|discovered)|airline|flights?|hotels?|holiday|vacation|horoscope|lottery|jokes?|poems?|translate)\b|\b(?:outside|outdoors?) (?:the )?(?:lab|building|temperature)|"
                          r"\btemperature outside\b", re.I)
RESEARCH_ASK = re.compile(r"\b(?:frozen|held-?out|test set|validation set|false[- ]positives?|false[- ]alarms?|false recovery|event recall|recall|precision|f1|accuracy|accurate|benchmarks?|evaluations?|evaluated|phase 2|"
                          r"ablation|confidence interval|selected (?:detector|model)|experimental (?:detectors?|models?|candidates?)|candidates?|baselines?|study|experiments?|episodes?|rejected|promoted|detection (?:rate|target)|targets?|scored|layer b|c5|"
                          r"which (?:\w+ ){0,4}(?:is|was) (?:more|most) (?:accurate|reliable))\b", re.I)


RESEARCH_ROUTE = re.compile(r"\b(?:frozen|held-?out|test set|validation set|false[- ]positive rate|false recovery|event recall|confidence interval|selected (?:detector|model)|experimental (?:detectors?|models?|candidates?)|phase 2|detection target|"
                            r"which (?:\w+ ){0,4}(?:is|was) (?:more|most) (?:accurate|reliable)|more (?:accurate|reliable) (?:engine|detector|model))\b", re.I)


def asks_research(question: str, strict: bool = False) -> bool:
    """The question is about an evaluation (a frozen test set, a detector's false-positive rate, which engine is more accurate): research reports are then retrieved at full weight.
    ``strict`` is the narrow form used to decide that such a question is NOT about the live run: a word like "evaluation" alone also names the live Performance Evaluation page."""
    return bool((RESEARCH_ROUTE if strict else RESEARCH_ASK).search(question or ""))


def classify_scope(question: str) -> Dict[str, Any]:
    """{'kind': None | 'external' | 'money' | 'business', 'terms': [...]}: what sort of fact the question needs, decided from the question alone."""
    q = question or ""
    ext = EXTERNAL_ASK.search(q)
    if ext:
        return {"kind": "external", "terms": [ext.group(0).lower()]}
    biz = [m.group(0).lower() for m in BUSINESS_ATTR.finditer(q)]
    money = [m.group(0).lower() for m in MONEY_ASK.finditer(q)]
    if money and not COMPUTE_SENSE.search(q):
        return {"kind": "money", "terms": money, "business": biz}
    if biz:
        return {"kind": "business", "terms": biz}
    return {"kind": None, "terms": []}


def attribute_gap(question: str, text: str, scope: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """What the question asks for that the quoted text does not state, or None when the text states it.
    A money question needs a monetary amount in the passage (a table row labelled 'Cost' that holds seconds is not one); a business attribute (warranty, head count, supplier) needs
    the attribute named in the passage; an external question (weather, news) is never answered from the rig's documents."""
    sc = scope or classify_scope(question)
    kind = sc["kind"]
    if kind is None:
        return None
    if kind == "external":
        return "this is outside what the rig's documents and data cover"
    if kind == "money":
        return None if MONEY_EVIDENCE.search(text or "") else "money"
    have = set(terms(text or ""))
    miss = [t for t in sc["terms"] if not (set(terms(t)) <= have)]
    return ("the documents do not state its " + ", ".join(miss)) if miss else None


def missing_information(question: str, scope: Dict[str, Any], consumption: Optional[str] = None) -> str:
    """Why a money or business question is declined, naming what would be needed."""
    if scope["kind"] == "money":
        msg = ("a cost needs a monetary rate (a price per unit, or an electricity tariff in a currency) and, for a running cost, the operating hours. "
               "No project document or measurement records a tariff, a price or any other monetary amount for this")
        if consumption:
            msg += f". What is recorded is consumption, not money: {consumption}. Multiply it by a tariff you supply to get a cost"
        return msg
    if scope["kind"] == "business":
        return "the project documents do not record " + ", ".join(f"'{t}'" for t in scope["terms"][:3]) + ", which is business information rather than engineering data"
    return "this is outside what the rig's documents and data cover"


def _decline(reason: str, cov: float = 0.0) -> Dict[str, Any]:
    return {"answered": False, "reason": reason, "coverage": round(cov, 2), "confidence": round(cov, 2), "citations": [], "text": ""}


_UNIT_RULES = (
    (re.compile(r"\b(?:speed|rpm|revolutions?|rotation)\b", re.I), re.compile(r"\d\s*(?:rpm|r/min|/min)\b", re.I)),
    (re.compile(r"\b(?:current|amps?|amperes?)\b", re.I), re.compile(r"\d\s*(?:m?A|amps?|amperes?)\b")),
    (re.compile(r"\b(?:voltage|volts?)\b", re.I), re.compile(r"\d\s*(?:m?V|volts?)\b")),
    (re.compile(r"\b(?:temperature|degrees)\b", re.I), re.compile(r"\d\s*(?:°\s*C|degrees|C\b)")),
    (re.compile(r"\b(?:time-?outs?|duration|delay|interval|how long|latency)\b", re.I), re.compile(r"\d\s*(?:ms|milliseconds?|s|sec|seconds?|min|minutes?|h|hours?)\b", re.I)),
    (re.compile(r"\b(?:partition|bytes?|memory|flash)\b", re.I), re.compile(r"\d\s*(?:[KMG]i?B|bytes?)\b", re.I)),
    (re.compile(r"\b(?:frequency|sample rate|sampling rate)\b", re.I), re.compile(r"\d\s*(?:[kM]?Hz|samples?)\b", re.I)),
)


def wanted_units(question: str) -> List["re.Pattern[str]"]:
    """The units a numeric answer must be written in, when the question names the quantity ("trip speed" -> rpm, "over-current trip" -> A). Empty when it names none."""
    return [rx for noun, rx in _UNIT_RULES if noun.search(question or "")]


def extract_answer(question: str, hits: Sequence[Dict[str, Any]], idf: Callable[[str], float], known: Callable[[str], bool], *,
                   min_unit: float = 0.5, max_units: int = 3, strict: bool = False) -> Dict[str, Any]:
    """The supporting sentences from the retrieved passages, or a decline when no single sentence answers the question.

    A sentence qualifies only if it covers at least ``min_unit`` of the question's content terms (weighted by rarity) INCLUDING the rarest one, and, for a question that asks for a
    quantity, contains a number. Sharing a few common words with the question is not an answer. ``strict`` (measurement-vocabulary questions) also demands a rare covered term.
    Returns {answered, text, confidence, coverage, citations:[{n,path,heading,unit}], reason}.
    """
    q = content_terms(question)
    if not q:
        return _decline("the question has no specific subject to look up")
    unk = unknown_terms(q, known)
    if unk and len(unk) >= max(1, (len(q) + 1) // 2):                                    # most of what is asked about appears in no document at all
        return _decline("the documents do not mention " + ", ".join(f"'{u}'" for u in unk[:3]))
    joined = {a + b for a in q for b in q if a != b}                                      # 'rpmloss' is 'rpm' + 'loss' written as one word: a document may spell it either way
    rarest = max([t for t in q if t not in joined] or q, key=lambda t: _idf_of(idf, t) if known(t) else 0.0)
    need_number = asks_quantity(question) or bool(SPECIFICATION.search(question) and re.match(r"\s*(?:what|which)\b", question, re.I))      # "What is the overspeed trip speed?" is answered by a value
    want_units = wanted_units(question) if need_number else []
    cands: List[Tuple[float, int, str, Dict[str, Any]]] = []
    for n, h in enumerate(hits, 1):
        head = str(h.get("heading", ""))
        for u in split_units(h.get("full") or h.get("text") or ""):
            if need_number and not re.search(r"\d", u):
                continue
            if want_units and not any(rx.search(u) for rx in want_units):
                continue                                                               # a number in the wrong unit (5 %, 4 A) is not the speed that was asked for
            cands.append((unit_coverage(q, head, u, idf), n, u, h))
    if not cands:
        return _decline("no retrieved passage states a value for what was asked" if need_number else "no passage was retrieved")
    cands.sort(key=lambda x: -x[0])
    best_c, best_n, best_u, best_h = cands[0]
    best_doc = max(coverage(q, f"{h.get('heading', '')} {h.get('full') or h.get('text') or ''}", idf) for h in hits)
    if best_c < min_unit:
        return _decline("no single passage sentence covers what was asked", best_doc)
    if rarest not in set(terms(f"{best_h.get('heading', '')} {best_u}")):
        return _decline(f"no passage sentence mentions '{rarest}' together with the rest of the question", best_doc)
    covered = set(terms(best_u + " " + str(best_h.get("heading", "")))) & set(q)
    if strict and not any(_idf_of(idf, t) >= RARE_IDF for t in covered):
        return _decline("only common words matched, no specific subject of the question is covered", best_doc)
    chosen = [(best_c, best_n, best_u, best_h)]
    for sc, n, u, h in cands[1:]:                                                        # more sentences only when they add a question term the first one lacks
        new = set(terms(u)) & set(q) - covered
        if new and sc >= 0.35 and len(chosen) < max_units and (n == best_n or sc >= min_unit):                  # a second sentence corroborates the first (same passage) or is itself a real answer; a stray row that shares one rare word is not added
            chosen.append((sc, n, u, h))
            covered |= new
    chosen.sort(key=lambda x: (x[1], -x[0]))
    lines, cites, seen = [], [], set()
    for sc, n, u, h in chosen:
        if u in seen:
            continue
        seen.add(u)
        lines.append(f"{u.rstrip()} [doc {n}]")
        cites.append({"n": n, "path": h.get("path"), "heading": h.get("heading"), "unit": u})
    return {"answered": True, "text": "\n".join(lines), "confidence": round(min(1.0, 0.6 * best_c + 0.4 * best_doc), 2), "coverage": round(best_doc, 2), "citations": cites, "reason": None}


def abstention(question: str, why: str, searched: int = 0, nearest: Optional[Sequence[Dict[str, Any]]] = None) -> str:
    near = ""
    if nearest:
        near = " Closest documents: " + "; ".join(sorted({f"{h['path']}" for h in nearest[:2]})) + " (they do not answer it)."
    return (f"I can't answer this from the project's documents or the rig's data: {why}." + near +
            " I only report what the documents, the firmware source and the live measurements say, and I will not guess.")


# ---------------------------------------------------------------------------------------------------------------- claim-level validation

def _sentences(text: str) -> List[str]:
    out = []
    for block in re.split(r"\n+", text or ""):
        b = re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+", "", block.strip())
        if not b or b.startswith("**") and b.endswith("**") and len(b) < 40:
            continue
        out.extend(p for p in SENTENCE_END.split(b) if p.strip())
    return [s.strip() for s in out if len(s.strip()) > 3]


def _numbers(s: str) -> List[str]:
    return [m.group(1).replace(",", ".") for m in NUMBER.finditer(re.sub(r"\[doc\s*\d+\]", "", s, flags=re.I))]


CLOSES = re.compile(r"[.!?;:|]\s*$|\|\s*$")
STARTS = re.compile(r"\s*(?:[-*+>|#]|\d+[.)]\s)")


def _windows(passages: Iterable[str], span: int = 2) -> List[str]:
    """Units small enough that 'in the same unit' means 'about the same thing': a line, plus its neighbour for wrapped table rows (``span`` lines for the measurement JSON, where a value and its label sit on neighbouring lines)."""
    out: List[str] = []
    for p in passages:
        lines = [l for l in (p or "").splitlines() if l.strip()]
        out.extend(lines)
        for k in range(2, span + 1):
            for i in range(0, max(0, len(lines) - k + 1)):
                block = lines[i:i + k]
                # a finished sentence, a table row or a heading ends a statement: the next line is a different statement and must not lend it numbers
                if all(not CLOSES.search(l.rstrip()) and not STARTS.match(nxt) for l, nxt in zip(block, block[1:])):
                    out.append(" ".join(block))
    return out


CLAUSE_SPLIT = re.compile(r"\s*(?:[,;]|\bwhile\b|\bwhereas\b|\bbut\b)\s*", re.I)


def _topic_terms(s: str) -> List[str]:
    s = re.sub(r"\*\*[^*]{1,40}\*\*", " ", s)                                   # a bold section label ("**Answer**") is layout, not a claim
    return [t for t in set(terms(re.sub(r"\[doc\s*\d+\]", "", s, flags=re.I))) if t not in GENERIC and not t.isdigit()]


def _claims(sents: Sequence[str]) -> List[str]:
    """One claim per clause when a sentence states values for different things ("speed is 900 rpm while duty is 30 %"): each value is checked against its own topic words.
    A clause that carries a number but no topic word of its own is checked as part of the whole sentence, so a bare "3000 rpm" can never pass unchecked."""
    out: List[str] = []
    for s in sents:
        if len(_numbers(s)) < 2:
            out.append(s)
            continue
        parts = [p for p in CLAUSE_SPLIT.split(s) if p and p.strip()]
        if len(parts) < 2 or any(_numbers(p) and not _topic_terms(p) for p in parts):
            out.append(s)
        else:
            out.extend(p for p in parts if _numbers(p) or _topic_terms(p))
    return out


ABSTAINS = re.compile(r"can.?t answer|cannot answer|do(?:es)? not (?:contain|mention|record|say|specify|cover|include)|no (?:relevant )?(?:information|evidence)|not (?:documented|recorded|available|in the)|i don.?t (?:know|have)", re.I)


def validate_answer(answer: str, question: str, passages: Sequence[str], idf: Callable[[str], float], *, ctx_text: str = "", min_relevance: float = 0.25) -> Dict[str, Any]:
    """Claim-level check of a model-written answer. ``ok`` is False when any sentence is off-topic or states a number that no single passage links to the same topic words.

    issues: [{kind: 'irrelevant'|'unsupported_number'|'unsupported_sentence', sentence, detail}]
    """
    ans = (answer or "").strip()
    if not ans:
        return {"ok": False, "issues": [{"kind": "empty", "sentence": "", "detail": "no text"}], "checked": 0, "relevance": 0.0}
    q = content_terms(question)
    wins = _windows(list(passages), 2) + (_windows([ctx_text], 6) if ctx_text else [])
    win_terms = [set(terms(w)) for w in wins]
    issues: List[Dict[str, str]] = []
    checked = 0
    sents = _sentences(ans)
    rel_all = coverage(q, ans, idf) if q else 1.0
    if ABSTAINS.search(ans) and len(sents) <= 2:
        return {"ok": True, "issues": [], "checked": len(sents), "relevance": round(rel_all, 2), "abstained": True}
    if q and rel_all < min_relevance:
        issues.append({"kind": "irrelevant", "sentence": sents[0][:120] if sents else ans[:120], "detail": f"the answer shares {rel_all:.0%} of the question's subject terms ({', '.join(q[:5])})"})
    for s in _claims(sents):
        st = _topic_terms(s)
        nums = _numbers(s)
        if not st and not nums:
            continue
        checked += 1
        support = 0.0
        weights = {t: _idf_of(idf, t) for t in st}
        total = sum(weights.values()) or 1.0
        rarest = max(st, key=lambda t: weights[t]) if st else None
        for wt, w in zip(win_terms, wins):
            if not st:
                support = max(support, 1.0)
                break
            frac = sum(weights[t] for t in st if t in wt) / total
            if rarest is not None and rarest not in wt:
                frac = min(frac, 0.0)                                                      # the sentence's most specific word is nowhere in this window: the window is about something else
            if nums:
                if all(re.search(rf"(?<![0-9.]){re.escape(n)}(?![0-9])", w.replace(",", ".")) for n in nums):
                    support = max(support, frac)
            else:
                support = max(support, frac)
        if nums and support < 0.6:
            issues.append({"kind": "unsupported_number", "sentence": s[:140], "detail": f"{', '.join(nums)} is not stated next to this topic in any one retrieved passage"})
        elif not nums and st and support < 0.5 and len(st) >= 3:
            issues.append({"kind": "unsupported_sentence", "sentence": s[:140], "detail": "no retrieved passage covers the topic words of this sentence"})
    return {"ok": not issues, "issues": issues, "checked": checked, "relevance": round(rel_all, 2)}
