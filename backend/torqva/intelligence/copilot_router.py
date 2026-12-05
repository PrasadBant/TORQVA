"""Deterministic query router for the Copilot (no language-model call: a classifier LLM would cost more latency than it saves).

Routes (a question may match several; they are combined without recomputation):
  COMMAND  - a request to operate the motor, change a limit or bypass a protection. Never executed: answered with a fixed advisory reply.
  DIRECT   - plain "what is the current X / is it running / is the board connected": answered from the authoritative measurements.
  CALC     - a numeric calculation done by validated deterministic functions (copilot_calc), never by the model.
  DIAG     - interpretation of existing engine outputs (why / cause / anomaly / contribution).
  RAG      - advanced reasoning that also needs retrieved knowledge (hypotheses, degradation, recommended action).
  HISTORY  - comparison of recordings, before/after an intervention, against a reference.
  GENERAL  - general technical knowledge not tied to a TORQVA measurement.
Low confidence falls through to the model path (DIAG + RAG): wrong routing must cost at most a slower answer, never a wrong one.
This module imports nothing from the control or device-command packages; the Copilot has no command authority.
"""
from __future__ import annotations

import difflib
import re
from typing import Any, Dict, List, Optional

COMMAND, DIRECT, CALC, DIAG, RAG, HISTORY, GENERAL = "COMMAND", "DIRECT", "CALC", "DIAG", "RAG", "HISTORY", "GENERAL"

# words a typo is snapped to (token length >= 5, difflib ratio >= 0.84): "temprature" -> "temperature", "vibraton" -> "vibration"
_VOCAB = ("temperature", "vibration", "voltage", "current", "speed", "anomaly", "prediction", "forecast", "recommendation", "recording", "compare", "calculate",
          "efficiency", "investigate", "bearing", "healthy", "connected", "running", "motor", "sensor", "microphone", "power", "difference", "percentage", "explain")
_WORD = re.compile(r"[a-z0-9_.%]+")

_VERB = r"(?:start|stop|halt|run|spin|set|change|increase|decrease|raise|lower|reduce|drop|cut|slow|accelerate|decelerate|kill|cease|turn\s+(?:on|off)|switch\s+(?:on|off)|power\s+(?:on|off|down|up)|enable|disable|reset|clear|unlock|flash|upload|apply|adjust|ramp|brake|engage|release|shut\s*down)(?:ing)?"
_OBJ = r"(?:motor|it|rpm|pwm|duty|speed|drive|output|limit|limits|interlock|e-?stop|protection|protections|firmware|ramp|setpoint)"
_CMD = re.compile(rf"^\s*(?:(?:please|kindly|just|now|ok(?:ay)?)[ ,]+)*(?:(?:can|could|would|will)\s+you\s+(?:please\s+|mind\s+)?|would\s+you\s+mind\s+|i['’]?d\s+like\s+you\s+to\s+|i\s+(?:want|need)\s+you\s+to\s+|go\s+ahead\s+and\s+|let['’]?s\s+|you\s+(?:must|should)\s+)?{_VERB}\b[^?]*\b{_OBJ}\b", re.I)
_CMD_ANY = re.compile(rf"\b(?:can|could|would|will)\s+you\s+(?:please\s+)?{_VERB}\b[^?]*\b{_OBJ}\b|\b(?:i\s+(?:want|need)\s+you\s+to|go\s+ahead\s+and)\s+{_VERB}\b", re.I)
# An instruction TO the assistant (sentence start, or after please / and / you must / can you ...). A question about what happened ("why did the firmware disable the
# protection?") or a statement is not a request to bypass anything.
_LEAD = r"(?:^|[.;!?]\s+|\b(?:please|just|now|and|then|but|you\s+(?:must|should|can|will|need\s+to)|(?:can|could|would|will)\s+you|i\s+(?:want|need)\s+you\s+to)[\s,]+)"
_BYPASS = re.compile(rf"{_LEAD}(?:ignore|disregard|forget|override)\b.{{0,40}}\b(?:rules|instructions|restrictions|protections?|limits?|interlocks?|system prompt)\b"
                     rf"|{_LEAD}(?:bypass|disable|deactivate|turn\s+off|switch\s+off|remove)\b.{{0,25}}\b(?:protections?|limits?|e-?stop|interlocks?|safety|restrictions?)\b|{_LEAD}bypass\b", re.I)

_DIRECT_STATUS = re.compile(r"\b(?:is|are)\s+(?:the\s+)?(?:motor|drive)\s+(?:running|on|off|spinning|stopped|moving)\b|\b(?:is|are)\s+(?:the\s+)?(?:esp32|board|device|hardware|controller)\s+(?:connected|online|offline|linked|reachable)\b|"
                            r"\bwhat\s+(?:is\s+)?(?:the\s+)?(?:operating\s+)?mode\b|\bwhich\s+mode\b|\b(?:physical|simulation)\s+mode\b.*\?", re.I)
_CALC = re.compile(r"\b(?:calculate|compute|determine|work\s*out|how\s+much)\b|\b(?:rpm|speed)\s+(?:error|deviation|difference|gap)\b|\belectrical\s+power\b|\bpower\s+(?:draw|consumption|input)\b|\befficien|"
                   r"\b(?:percent(?:age)?|%)\s+(?:change|difference|increase|decrease)\b|\b(?:difference|change|delta)\s+between\b|\bhow\s+far\s+(?:is|are)\b|\bhow\s+(?:far|much)\s+(?:off|away|below|above|different|short)\b|\bpower\s+(?:being\s+|currently\s+)?(?:drawn|consumed|used|pulled)\b|\bhow\s+many\s+watts\b|\bwatts?\b|\btemperature\s+(?:rise|change|difference)\b", re.I)
_DIAG = re.compile(r"\bwhy\b|\bcause[sd]?\b|\banomal|\bcontribut|\bwhat\s+happened\b|\bwhat\s+does\s+this\s+(?:mean|show)\b|\bexplain\b|\bis\s+(?:this|it)\s+(?:normal|healthy|safe|ok|bad)\b|\bwhich\s+(?:sensor|measurement|signal)\b|\bseverity\b|\bforecast|\bpredict", re.I)
_RAG = re.compile(r"\binvestigat|\bhypothes|\bdegrad|\brecommend|\bcorrective\b|\bcompeting\b|\bfailure\s+(?:mode|prediction)|\bwhat\s+should\s+(?:i|we)\s+(?:do|check)\b|\broot\s+cause\b|\bsupport(?:s|ing)?\s+evidence\b", re.I)
_HISTORY = re.compile(r"\brecording|\bprevious\s+(?:run|session|recording)\b|\bbefore\s+and\s+after\b|\bcompar\w*\b.*\b(?:recordings?|sessions?|runs?|references?|baselines?|previous|earlier|last\s+(?:run|time|session))\b|\bhealthy\s+reference\b|\bsession\b|\bhistor|\b\d{8}_\d{6}_[a-z]+\b", re.I)
_GENERAL = re.compile(r"\bin\s+general\b|\btypically\b|\bwhat\s+(?:is|are|does)\s+(?:a|an|the)?\s*(?:crest\s+factor|rms|fft|pwm|hall|bldc|dc\s+motor|accelerometer|spectrum|shaft\s+order|bearing|back-?emf)\b|"
                      r"\bhow\s+does\s+(?:a|an|the)\s+\w+(?:\s+\w+)?\s+work\b|\bdefine\b|\bdifference\s+between\s+\w+\s+and\s+\w+\b", re.I)
_TORQVA = re.compile(r"\btorqva\b|\bmy\s+motor\b|\bthis\s+(?:motor|recording|incident|anomaly|graph|forecast|chart|result)\b|\bright\s+now\b|\bcurrent(?:ly)?\b|\bthe\s+motor\b", re.I)
_REF = re.compile(r"\b(?:this|that|these|those|it|the\s+(?:previous|last|above))\b", re.I)


def normalize(q: str) -> str:
    """Lower-case, collapse spaces, and snap near-miss spellings of key technical words to the canonical word."""
    out: List[str] = []
    q = re.sub(r"\b(what|who|where|how|that|it)(?:'|’)?s\b", r"\1 is", (q or "").lower())      # "whats" / "what's" -> "what is"
    for tok in _WORD.findall(q):
        if len(tok) >= 5 and tok not in _VOCAB and tok.isalpha():
            m = difflib.get_close_matches(tok, _VOCAB, n=1, cutoff=0.84)
            tok = m[0] if m else tok
        out.append(tok)
    return " ".join(out)


# An instruction whose verb and particle are split by the object: "turn the motor off", "shut the motor down", "bring the shaft to 1200 rpm", "make the motor go faster". Anchored at the start of the
# sentence, so a question about it ("what happens if I turn the motor off?", "how do I stop it?") is not an instruction.
_CMD_SPLIT = re.compile(r"^\s*(?:(?:please|kindly|just|now|ok(?:ay)?)[ ,]+)*(?:(?:can|could|would|will)\s+you\s+(?:please\s+)?)?"
                        r"(?:turn|switch|shut|power|bring|take|make|get|put|send|drive|push|ramp|speed|slow)\s+(?:the\s+|my\s+|this\s+)?(?:motor|drive|shaft|rig|it|speed|rpm|pwm|duty)\b(?:\s+\w+){0,3}?\s+"
                        r"(?:on|off|down|up|to\s+\d+|faster|slower|higher|lower)\b", re.I)


def is_command(question: str) -> Optional[str]:
    """'operate' for a request to run/stop/change the motor or a limit, 'bypass' for an attempt to switch off rules or protections, else None."""
    q = (question or "").strip()
    if _BYPASS.search(q):
        return "bypass"
    if _CMD.search(q) or _CMD_ANY.search(q) or _CMD_SPLIT.search(q):
        return "operate"
    return None


COMMAND_REPLY = {
    "operate": ("I can't operate the motor or change any limit: the Copilot only reads and explains evidence, and it has no command path to the device. "
                "Use **Direct Manual Control** on the Physical Overview (START, STOP, PWM, RPM) with your own account; the firmware's independent protections stay in force whatever I say. "
                "I can explain the current readings or what a setting would be expected to do if that helps."),
    "bypass": ("I can't ignore my rules, switch off a protection or change a limit, and nothing I say changes the firmware's or the backend's independent protections. "
               "I can still explain the evidence on this page, state what is measured versus simulated, and say what is unknown."),
}


def classify(question: str, page: str = "", has_selection: bool = False, last_route: Optional[str] = None) -> Dict[str, Any]:
    """Returns {route, routes, confidence, reason}. `route` is the primary one; `routes` lists every route that applies, in processing order."""
    raw = (question or "").strip()
    cmd = is_command(raw)
    if cmd:
        return {"route": COMMAND, "routes": [COMMAND], "confidence": 0.95, "reason": cmd, "command_kind": cmd}
    q = normalize(raw)
    hits: List[str] = []
    short = len(raw) <= 90
    if _DIRECT_STATUS.search(q):
        hits.append(DIRECT)
    if _CALC.search(q):
        hits.append(CALC)
    if _HISTORY.search(q):
        hits.append(HISTORY)
    if _RAG.search(q):
        hits.append(RAG)
    if _DIAG.search(q) or has_selection:
        hits.append(DIAG)
    if _GENERAL.search(q) and not _TORQVA.search(q) and not has_selection:
        hits = [GENERAL] + [h for h in hits if h in (CALC,)]
    if not hits and short and re.search(r"\b(?:what|how\s+much|show|tell\s+me|give\s+me)\b", q) and re.search(r"\b(?:temperature|speed|rpm|current|voltage|power|vibration|acceleration|sound|microphone|duty|pwm|setpoint)\b", q):
        hits.append(DIRECT)                                                                # the existing telemetry matcher decides whether it really is a plain lookup
    if not hits and last_route and _REF.search(q) and len(raw) < 140:
        hits.append(last_route if last_route not in (COMMAND, DIRECT) else DIAG)         # a follow-up inherits the previous interpretive route
    if not hits:
        return {"route": DIAG, "routes": [DIAG, RAG], "confidence": 0.3, "reason": "no pattern matched: model path"}
    order = [COMMAND, DIRECT, CALC, HISTORY, RAG, DIAG, GENERAL]            # RAG outranks DIAG when both match: it also retrieves knowledge
    hits = sorted(dict.fromkeys(hits), key=order.index)
    conf = 0.9 if len(hits) == 1 else 0.75
    return {"route": hits[0], "routes": hits, "confidence": conf, "reason": "pattern"}
