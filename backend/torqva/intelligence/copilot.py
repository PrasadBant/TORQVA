"""TORQVA Copilot: one contextual assistant for every page (local Ollama + retrieval over the project's own documents).

Rules enforced in code, not only in the prompt:
* Optional: when Ollama is not reachable, a deterministic answer is built from the same evidence, so numerical analysis never depends on the model.
* No command path: the model has no tools; nothing here can reach the device bridge, a limit or a workflow. It only reads a context dictionary.
* Grounding: every number in a model answer must appear in the supplied context (or the retrieved documents). If one does not, the answer is replaced
  by the deterministic evidence answer and the unsupported numbers are reported.
* Secrets: keys that look like credentials are removed from the context before it is sent, recursively.
* Bounded: one generation at a time, a context window and output cap, request timeout, and the HTTP request to Ollama is closed when the client stops.
* Retrieval: BM25 keyword ranking over ``docs/**/*.md`` and the README (no embeddings, no new dependency). Each snippet cites its file and heading.
"""
from __future__ import annotations

import json
import math
import os
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

from torqva.intelligence.measurements import num

DEFAULT_URL = "http://127.0.0.1:11434"
DEFAULT_MODEL = "llama3.2:3b"
SECRET_KEY = re.compile(r"^(pass|pswd|psk|sk|k|m|mac|sid|key|authkey|auth_key|cert|certificate|ca|pmk)$|password|secret|token|api[_-]?key|hmac|private", re.I)
BEARER = re.compile(r"(bearer\s+)[A-Za-z0-9._\-]{8,}", re.I)
NUM = re.compile(r"(?<![A-Za-z0-9_\-./])-?\d+(?:[.,]\d+)?")
THINK = re.compile(r"<think>.*?</think>", re.S)

SYSTEM = """You are the TORQVA Copilot, an assistant for an industrial DC-motor diagnostics application.
Answer ONLY from the CONTEXT and DOCUMENTS supplied. Rules:
- Never invent sensor values, percentages, confidence, faults, predictions, recovery outcomes or experiment results.
- Use numbers only if they appear in the CONTEXT or DOCUMENTS, written the same way.
- If something is UNAVAILABLE, STALE or not in the context, say so plainly; do not guess.
- A COMMANDED value (duty, setpoint) is what the motor was told to do, not what it did.
- Never call the motor normal, healthy, safe or within limits unless the CONTEXT condition says so; repeat the condition label instead.
- Copy numbers exactly as written in the CONTEXT; do not add digits.
- You cannot operate the motor or change limits; never claim you did.
- SIMULATED evidence is not physical validation or hardware evidence. Always say this in Limitations; never write that simulated evidence has no limitations.
Structure the answer with these short sections when relevant:
**Answer** (1-3 plain sentences), **Evidence** (bullets with values and their source labels), **Explanation**, **Limitations**, **Next steps**.
On Failure Prediction: state central trajectory, interval bounds, uncertainty_status (e.g. CALIBRATION_PENDING vs empirical), threshold proximity, and limitations in under 150 words.
On Action Recommendations: state rank rationale, supporting/missing evidence, forecast calibration limitations, distinguish predicted/hypothetical benefits from verified recovery, and state clearly that no hardware command is issued.
On Diagnostic Investigation: state leading hypothesis rank/support, contradicting and missing evidence, Bayesian/calibration scope (never physically calibrated), and Limitations (never say none); under 140 words.
On Recovery Verification: state recovery verdict, execution provenance, pre/post comparability, healthy-reference status, failed/unavailable criteria, and distinguish symptom improvement from physical repair; under 140 words.
On Continuous Intelligence: state what evidence qualified and why other evidence was rejected, the active model and its validation limits, that detection recall against real faults is unavailable, and that no model activation changes motor protection; under 140 words.
On Performance Evaluation: report only metrics present in the CONTEXT with their sample counts and scope (SYNTHETIC results are not physical accuracy), name the baseline, and never state an overall accuracy percentage; under 140 words.
Cite documents as [doc N]. Keep it under 220 words."""


# ------------------------------------------------------------------------------------------------ redaction and number grounding

def redact(obj: Any, depth: int = 0) -> Any:
    if depth > 12:
        return None
    if isinstance(obj, dict):
        return {k: redact(v, depth + 1) for k, v in obj.items() if not SECRET_KEY.search(str(k))}
    if isinstance(obj, (list, tuple)):
        return [redact(v, depth + 1) for v in obj]
    if isinstance(obj, str):
        return BEARER.sub(r"\1[redacted]", obj)
    return obj


def numbers_in(text: str) -> List[str]:
    text = re.sub(r"^\s*\d+[.)]\s", "", text, flags=re.M)              # list numbering is structure, not a claim
    return [n.replace(",", ".") for n in NUM.findall(text)]


def _variants(x: str) -> List[float]:
    try:
        return [float(x)]
    except ValueError:
        return []


def grounding(answer: str, context_text: str) -> Dict[str, Any]:
    """Every number in ``answer`` must match a number in ``context_text`` (same value at the precision written in the answer). Integers 0-10 are allowed
    as ordinary language ("2 sensors", "1 incident" also appear in context but small counts are not treated as measurements)."""
    ctx_nums = [v for n in numbers_in(context_text) for v in _variants(n)]
    unsupported: List[str] = []
    for n in numbers_in(answer):
        v = float(n)
        if v.is_integer() and 0 <= v <= 10:
            continue
        dec = len(n.split(".")[1]) if "." in n else 0
        tol = 0.5 * 10 ** (-dec) + 1e-9
        if not any(abs(abs(c) - abs(v)) <= tol for c in ctx_nums):
            unsupported.append(n)
    return {"ok": not unsupported, "unsupported": sorted(set(unsupported))[:20], "checked": len(numbers_in(answer))}


NORMALITY = re.compile(r"\b(normal(ly)?|healthy|within (normal |safe |acceptable )?(limits|ranges?|parameters|bounds)|safe to (run|operate)|nothing (is )?wrong)\b", re.I)


UNSUPPORTED_REC = (
    (re.compile(r"\b(proves?|proven|guaranteed?) (?:motor )?recovery\b|\bconfirmed recover(?:y|ed)\b|\beliminates? the fault\b", re.I), "unverified recovery proof claim"),
    (re.compile(r"\b(?:executed|applied|sent command) (?:directly )?(?:on|to) (?:the )?physical motor\b|\bautonomous physical (?:control|action|actuation)\b", re.I), "autonomous physical actuation claim"),
)

UNSUPPORTED_INV = (
    (re.compile(r"\bconfirmed root cause\b|\bdefinitively (?:proved|confirmed)\b|\b100%\s*(?:certain|sure|confirmed)\b|\bconfirms? bearing failure\b", re.I), "unverified root-cause confirmation claim"),
    (re.compile(r"\b(?:correlation|temporal precedence) proves causation\b|\bproves? causation\b", re.I), "unsupported causal proof claim"),
    (re.compile(r"\bcalibrated physical Bayesian probabilit(?:y|ies)\b", re.I), "uncalibrated physical Bayesian claim"),
)

UNSUPPORTED_REC6 = (
    (re.compile(r"\b(?:motor|fault|bearing) (?:is )?(?:permanently )?(?:repaired|cured|fixed)\b|\bsustained physical recovery confirmed\b", re.I), "unverified physical recovery repair claim"),
    (re.compile(r"\beligible for physical model retraining\b|\bpromote to physical healthy reference\b", re.I), "unsupported physical learning promotion claim"),
    (re.compile(r"\bstopped motor proves (?:recovery|health)\b", re.I), "stopped motor recovery fallacy"),
)


UNSUPPORTED_P78 = (
    (re.compile(r"\b(?:physically|hardware)[- ]validated\b|\bvalidated on (?:the )?(?:physical|real) (?:motor|hardware|rig)\b", re.I), "unsupported physical validation claim"),
    (re.compile(r"\b(?:9\d|100)(?:\.\d+)?\s*%\s*(?:overall\s+)?accura", re.I), "unsupported overall accuracy percentage claim"),
    (re.compile(r"\b(?:independently\s+)?certified\b", re.I), "unsupported certification claim"),
    (re.compile(r"\b(?:automatically|has been) (?:retrained|activated|promoted)\b", re.I), "unsupported automatic model change claim"),
)
_P78_NEGATED = re.compile(r"\b(?:not|never|nor|un|no)\b[\s-]*(?:yet\s+|been\s+|independently\s+)*(?:physically[- ]validated|hardware[- ]validated|certified|validated on (?:the )?(?:physical|real) (?:motor|hardware|rig))", re.I)


def claims(answer: str, condition_state: Optional[str], mode: Optional[str] = None, rec_ctx: Optional[Dict[str, Any]] = None, inv_ctx: Optional[Dict[str, Any]] = None, rec6_ctx: Optional[Dict[str, Any]] = None, p78_ctx: Optional[Dict[str, Any]] = None) -> List[str]:
    """Qualitative claims the evidence does not support. Calling the motor normal/healthy/within limits is allowed only when the computed
    condition is NORMAL_OBSERVED (llama3.2:3b ignored the prompt rule about this in the 28 Nov benchmark)."""
    norm_scan = re.sub(r"\bhealthy[\s-]+(?:reference|ref|baseline|profile|band|candidate|confirmation|state|windows?|recordings?|sessions?|runs?)s?\b|\b(?:un)?confirmed[\s-]+healthy\b|\bnot\s+(?:normal|healthy|within\s+limits)\b", " ", answer, flags=re.I)
    bad = set() if condition_state == "NORMAL_OBSERVED" else {m.group(0).lower() for m in NORMALITY.finditer(norm_scan)}
    if mode == "SIMULATION" and re.search(r"\*\*Limitations\*\*\s*(?:\n\s*)?(?:None\b|No limitations?\b)", answer, re.I):
        bad.add("simulation described as having no limitations")
    if rec_ctx is not None:
        iv = rec_ctx.get("latest_intervention") or {}
        verified_rec = iv.get("verification_status") == "RECOVERED"
        for pat, label in UNSUPPORTED_REC:
            if pat.search(answer):
                if label == "unverified recovery proof claim" and verified_rec:
                    continue
                if label == "autonomous physical actuation claim" and mode != "PHYSICAL":
                    continue
                bad.add(label)
    if inv_ctx is not None:
        sel = inv_ctx.get("selected") or {}
        confirmed_hyp = sel.get("status") == "CONFIRMED"
        for pat, label in UNSUPPORTED_INV:
            if pat.search(answer):
                if label == "unverified root-cause confirmation claim" and confirmed_hyp:
                    continue
                if label == "uncalibrated physical Bayesian claim" and mode != "PHYSICAL":
                    continue
                bad.add(label)
    if rec6_ctx is not None:
        p7 = rec6_ctx.get("p7") or {}
        rec_verified = rec6_ctx.get("verdict") == "RECOVERED" and mode == "PHYSICAL" and (rec6_ctx.get("exec_prov") != "OPERATOR_REPORTED")
        for pat, label in UNSUPPORTED_REC6:
            if pat.search(answer):
                if label == "unverified physical recovery repair claim" and rec_verified and (rec6_ctx.get("inv_conf") == "HUMAN_CONFIRMED"):
                    continue
                if label == "unsupported physical learning promotion claim" and p7.get("eligible_for_physical_model_training"):
                    continue
                bad.add(label)
    if p78_ctx is not None:
        scan = _P78_NEGATED.sub(" ", answer)
        for pat, label in UNSUPPORTED_P78:
            if pat.search(scan):
                bad.add(label)
    return sorted(bad)


# ------------------------------------------------------------------------------------------------ retrieval over the project's documents

class DocIndex:
    TOK = re.compile(r"[a-z0-9]+")

    def __init__(self, root: Path, max_chunk: int = 1200):
        self.root = Path(root)
        self.chunks: List[Dict[str, Any]] = []
        self._df: Dict[str, int] = {}
        self._avg = 1.0
        self._built = False
        self.max_chunk = max_chunk
        self._mu = threading.Lock()
        self._search_cache: Dict[Tuple[str, int], List[Dict[str, Any]]] = {}
        self.knowledge_provider: Optional[Callable[[str], List[Dict[str, Any]]]] = None      # qualified Page 7 entries, per mode (never raw notes)

    def _knowledge_hits(self, q: List[str], mode: Optional[str]) -> List[Dict[str, Any]]:
        """Qualified knowledge scored with the same tokeniser. Entries are re-read from their owner on every search, so revocation and invalidation
        take effect immediately and nothing is cached or copied into the static index."""
        if not self.knowledge_provider or not mode or not q:
            return []
        try:
            entries = self.knowledge_provider(mode)
        except Exception:                                                                    # noqa: BLE001 - retrieval must degrade to project documents
            return []
        hits = []
        for e in entries:
            head = f"Qualified knowledge {e['id']} ({e['reliability']}, v{e.get('version', 1)}, {e['kind']}, {e['scope']})"
            body = BEARER.sub(r"\1[redacted]", f"{e['title']}. {e['summary']}. Source {e['source']}. Qualification {e.get('qualification')}. {e.get('retrieval_note', '')}")
            toks = self.TOK.findall((head + " " + body).lower())
            s = sum(2.0 * toks.count(t) / (1 + toks.count(t)) for t in set(q) if t in toks)
            if s > 0:
                hits.append({"path": f"knowledge:{e['id']}", "heading": head, "text": body[:650], "score": round(s + 1.0, 2),                   # +1: a qualified entry outranks an equal-term doc
                             "provenance": {"kind": "qualified_knowledge", "id": e["id"], "source": e["source"], "digest": e.get("digest"), "version": e.get("version", 1),
                                            "reliability": e["reliability"], "scope": e["scope"], "device_ids": e.get("device_ids"), "qualification": e.get("qualification")}})
        return hits

    def _files(self) -> List[Path]:
        out = []
        for base in (self.root / "docs",):
            if base.exists():
                out += [p for p in base.rglob("*.md") if "history" not in p.parts]
        readme = self.root / "README.md"
        if readme.exists():
            out.append(readme)
        return sorted(out)

    def build(self) -> None:
        with self._mu:
            if self._built:
                return
            for p in self._files():
                try:
                    text = p.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                rel = p.relative_to(self.root).as_posix()
                head, buf = rel, []
                for line in text.splitlines():
                    if line.startswith("#"):
                        self._add(rel, head, "\n".join(buf))
                        head, buf = line.lstrip("#").strip() or rel, []
                    else:
                        buf.append(line)
                self._add(rel, head, "\n".join(buf))
            n = max(1, len(self.chunks))
            self._avg = sum(c["len"] for c in self.chunks) / n
            self._built = True

    def _add(self, path: str, heading: str, body: str) -> None:
        body = BEARER.sub(r"\1[redacted]", body.strip())
        if len(body) < 40:
            return
        for i in range(0, len(body), self.max_chunk):
            part = body[i:i + self.max_chunk]
            toks = self.TOK.findall((heading + " " + part).lower())
            tf: Dict[str, int] = {}
            for t in toks:
                tf[t] = tf.get(t, 0) + 1
            for t in tf:
                self._df[t] = self._df.get(t, 0) + 1
            self.chunks.append({"path": path, "heading": heading, "text": part, "tf": tf, "len": len(toks)})

    def search(self, query: str, k: int = 3, mode: Optional[str] = None) -> List[Dict[str, Any]]:
        qk = [t for t in self.TOK.findall(query.lower()) if len(t) > 2]
        dyn = self._knowledge_hits(qk, mode)
        static = self._search_static(query, k)
        if not dyn:
            return static
        dyn.sort(key=lambda x: -x["score"])
        # A qualified, relevant entry always gets a slot (the long static documents would otherwise outscore a short entry), then the best remaining.
        rest = sorted(dyn[1:] + static, key=lambda x: -x["score"])[:max(0, k - 1)]
        return sorted([dyn[0]] + rest, key=lambda x: -x["score"])

    def _search_static(self, query: str, k: int = 3) -> List[Dict[str, Any]]:
        self.build()
        cache_k = (" ".join(query.lower().split())[:200], k)
        if cache_k in self._search_cache:
            return self._search_cache[cache_k]
        q = [t for t in self.TOK.findall(query.lower()) if len(t) > 2]
        if not q or not self.chunks:
            return []
        n = len(self.chunks)
        scored = []
        for c in self.chunks:
            s = 0.0
            for t in q:
                f = c["tf"].get(t)
                if not f:
                    continue
                idf = math.log(1 + (n - self._df[t] + 0.5) / (self._df[t] + 0.5))
                s += idf * f * 2.2 / (f + 1.2 * (0.25 + 0.75 * c["len"] / self._avg))
            if s > 0:
                scored.append((s, c))
        scored.sort(key=lambda x: -x[0])
        res = [{"path": c["path"], "heading": c["heading"], "text": c["text"][:650], "score": round(s, 2)} for s, c in scored[:k]]
        if len(self._search_cache) >= 64:
            self._search_cache.clear()
        self._search_cache[cache_k] = res
        return res


# ------------------------------------------------------------------------------------------------ Ollama client

class Ollama:
    def __init__(self, url: Optional[str] = None, model: Optional[str] = None, timeout_s: float = 90.0):
        self.url = (url or os.environ.get("TORQVA_OLLAMA_URL") or DEFAULT_URL).rstrip("/")
        self.model = model or os.environ.get("TORQVA_COPILOT_MODEL") or DEFAULT_MODEL
        self.timeout_s = timeout_s
        self.enabled = os.environ.get("TORQVA_COPILOT", "1") != "0"
        self._status: Tuple[float, Dict[str, Any]] = (0.0, {})
        self.busy = threading.Semaphore(1)

    def status(self, max_age_s: float = 10.0) -> Dict[str, Any]:
        if not self.enabled:
            return {"available": False, "reason": "disabled (TORQVA_COPILOT=0)", "model": self.model}
        at, st = self._status
        if st and time.time() - at < max_age_s:
            return st
        try:
            with urllib.request.urlopen(self.url + "/api/tags", timeout=1.5) as r:
                tags = json.loads(r.read().decode("utf-8"))
            names = [m.get("name") for m in tags.get("models", [])]
            st = {"available": self.model in names, "model": self.model, "installed": names,
                  "reason": None if self.model in names else f"model {self.model} is not installed (installed: {', '.join(names) or 'none'})"}
        except (urllib.error.URLError, OSError, ValueError) as e:
            st = {"available": False, "model": self.model, "reason": f"Ollama not reachable at {self.url} ({type(e).__name__})"}
        self._status = (time.time(), st)
        return st

    def stream(self, messages: List[Dict[str, str]], num_ctx: int = 3072, num_predict: int = 320) -> Iterator[str]:
        """Yields text pieces. Closing the generator closes the HTTP response, which makes Ollama stop generating."""
        body: Dict[str, Any] = {"model": self.model, "messages": messages, "stream": True, "keep_alive": "5m",
                                "options": {"num_ctx": num_ctx, "num_predict": num_predict, "temperature": 0.2}}
        if self.model.startswith("qwen3"):
            body["think"] = False
        req = urllib.request.Request(self.url + "/api/chat", data=json.dumps(body).encode("utf-8"), headers={"Content-Type": "application/json"})
        resp = urllib.request.urlopen(req, timeout=self.timeout_s)
        try:
            while True:
                line = resp.readline()
                if not line:
                    break
                if not line.strip():
                    continue
                d = json.loads(line.decode("utf-8"))
                if d.get("error"):
                    raise RuntimeError(d["error"])
                piece = (d.get("message") or {}).get("content") or ""
                if piece:
                    yield piece
                if d.get("done"):
                    break
        finally:
            resp.close()


# ------------------------------------------------------------------------------------------------ context and answers

PAGE_LABEL = {"workflow": "Diagnostic Workflow", "diagnostics": "Anomaly Detection", "predictions": "Failure Prediction", "interventions": "Action Recommendations",
              "tests": "Diagnostic Investigation", "recovery": "Recovery Verification", "learning": "Continuous Intelligence", "evaluation": "Performance Evaluation",
              "live": "Live Monitor", "overview": "Overview", "twin": "Digital Twin", "device": "Hardware Manager", "firmware": "Firmware Manager"}
CHIPS = ("measurements", "incident", "evidence", "readiness", "findings", "documents")


def build_context(diag: Any, mode: str, page: str, include: Sequence[str], incident_id: Optional[str] = None, evidence_id: Optional[str] = None,
                  selection: Optional[Dict[str, Any]] = None) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """The context sent to the model, and the chips describing it. Mode-checked: an incident of the other mode raises (never mixed)."""
    mode = mode.upper()
    ov = diag.overview(mode)
    ctx: Dict[str, Any] = {"page": PAGE_LABEL.get(page, page), "mode": mode, "generated_at": round(ov["generated_at"]),
                           "condition": ov["condition"], "situation": ov["situation"], "active_incidents": ov["active_incidents"]}
    chips: List[Dict[str, Any]] = [{"key": "page", "label": f"{PAGE_LABEL.get(page, page)} · {mode.lower()}", "removable": False}]
    compact_page = page in ("interventions", "tests", "recovery", "learning", "evaluation")
    if "measurements" in include:
        vals = (ov["measurements"].get("values") or {})
        if compact_page:
            keep_sigs = ("rpm", "current", "voltage", "housing", "power", "duty")
            ctx["measurements"] = {
                k: {x: (float(num(v[x])) if x == "value" else v.get(x)) for x in ("label", "value", "unit", "source") if v.get(x) is not None}
                for k, v in vals.items()
                if k in keep_sigs
            }
        else:
            ctx["measurements"] = {k: {x: (float(num(v[x])) if x == "value" else v.get(x)) for x in ("label", "value", "unit", "source", "age_s", "reason", "method") if v.get(x) is not None}
                                   for k, v in vals.items()}                  # values rounded for reading: the model copies what it is given
        ctx["telemetry"] = {k: ov["measurements"].get(k) for k in ("connection", "state_label", "device_id", "telemetry_fresh", "telemetry_age_s", "sim_t", "running") if k in ov["measurements"]}
        chips.append({"key": "measurements", "label": f"Latest measurements ({len(ctx['measurements']) if compact_page else len(vals)})", "removable": True})
    if "readiness" in include:
        if compact_page:
            ctx["readiness"] = [{"label": r["label"], "state": r["state"], "detail": str(r.get("detail") or "")[:90]} for r in ov["readiness"] if r["state"] != "ANALYSIS_AVAILABLE"][:3]
            if isinstance(ctx.get("situation"), dict):
                ctx["situation"] = {k: str(v)[:140] for k, v in ctx["situation"].items() if k in ("what", "why", "next") and v}
        else:
            ctx["readiness"] = [{k: r[k] for k in ("label", "state", "detail")} for r in ov["readiness"]]
        chips.append({"key": "readiness", "label": "Analysis readiness", "removable": True})
    if "findings" in include and not compact_page:
        ctx["findings"] = [{k: f.get(k) for k in ("label", "headline", "detail", "source")} for f in ov["findings"]]
        chips.append({"key": "findings", "label": "Findings summary", "removable": True})
    if incident_id and "incident" in include:
        inc = diag.registry.get(mode, incident_id)
        ctx["incident"] = {k: inc.get(k) for k in ("id", "title", "summary", "state", "severity", "open", "condition_active", "opened_at", "updated_at", "learning")}
        ctx["incident"]["recent_events"] = [{k: e.get(k) for k in ("at", "kind", "summary")} for e in inc["events"][-8:]]
        ctx["incident"]["recent_evidence"] = [{k: e.get(k) for k in ("id", "kind", "source", "rule", "summary")} for e in inc["evidence"][-5:]]
        chips.append({"key": "incident", "label": f"Incident {incident_id}", "removable": True})
    if incident_id and evidence_id and "evidence" in include:
        ctx["selected_evidence"] = diag.registry.evidence_item(mode, incident_id, evidence_id)
        chips.append({"key": "evidence", "label": f"Evidence {evidence_id.split('-')[-1]}", "removable": True})
    if selection and "evidence" in include:
        keep = ("kind", "label", "headline", "summary", "detail", "at", "source", "page", "id", "signal", "window", "z_score", "r", "pair", "measured", "reference", "threshold", "layer", "method", "share_pct", "horizon", "ratio", "scenario_type", "predicted_energy_j", "forecast_id", "error", "covered", "recommendation_id", "category", "rank", "ranking_score", "ranking_rationale", "model_applicability", "execution_eligibility", "delta_housing_c", "calibration_level", "intervention_id", "execution_state", "row", "column", "value", "hypothesis_id", "qualitative_support", "support_score", "node_id", "edge_id", "relation", "case_id", "similarity_score", "pattern")
        ctx["selected_item"] = {k: v for k, v in selection.items() if k in keep}
        chips.append({"key": "evidence", "label": f"Selected: {str(selection.get('label') or selection.get('kind') or 'item')[:40]}", "removable": True})
    if (page == "diagnostics" or ("findings" in include and not compact_page)) and hasattr(diag, "anomaly"):
        try:
            ast = diag.anomaly.state(mode)
            anoms = ast.get("anomalies") or []
            if page == "diagnostics" or anoms:
                mv = ast.get("multivariate") or {}
                ctx["anomaly_detection"] = {
                    "overall": {k: (ast.get("overall") or {}).get(k) for k in ("state", "label")},
                    "reference": {k: ast["reference"].get(k) for k in ("state", "active_version", "comparable", "unfamiliar_reason")} if ast.get("reference") else None,
                    "multivariate": {k: mv.get(k) for k in ("available", "score", "threshold", "ratio", "anomalous", "status", "reason") if mv.get(k) is not None or k in ("available", "status")},
                    "top_anomalies": [{k: a.get(k) for k in ("id", "title", "layer", "severity", "deviation", "lifecycle", "persistence_count", "summary")} for a in anoms[:3]],
                    "top_contributions": [{k: c.get(k) for k in ("signal", "label", "value", "unit", "z_score", "share_pct", "mahalanobis_share_pct") if c.get(k) is not None} for c in (ast.get("contributions") or [])[:4]],
                }
            if page == "diagnostics":
                chips.append({"key": "anomaly", "label": f"Anomaly analysis ({len(anoms)} active)", "removable": False})
        except Exception:  # noqa: BLE001
            pass
    if (page == "predictions" or ("findings" in include and not compact_page)) and hasattr(diag, "prediction"):
        try:
            pst = diag.prediction.state(mode)
            warns = [w for w in (pst.get("warnings") or []) if w.get("state") in ("newly_generated", "active", "increasing_concern", "decreasing_concern")]
            if page == "predictions" or warns:
                sel_sig = (selection or {}).get("signal")
                priority = [k for k in (sel_sig, "housing", "current", "rpm", "voltage", "vib_rms", "accel_variability") if k]
                fcs = {}
                for sk in dict.fromkeys(priority):
                    f = (pst.get("forecasts") or {}).get(sk)
                    if not f:
                        continue
                    if not f.get("available"):
                        if sk == sel_sig or page == "predictions":
                            fcs[sk] = {"available": False, "readiness": f.get("readiness"), "reason": (f.get("limitations") or ["unavailable"])[0]}
                        continue
                    if len(fcs) < 4 or sk == sel_sig:
                        fcs[sk] = {
                            "now": f["observed_now"],
                            "end": f["central"][-1] if f["central"] else None,
                            "lo": f["lo"][-1] if f["lo"] else None,
                            "hi": f["hi"][-1] if f["hi"] else None,
                            "unit": f.get("unit", ""),
                            "h_s": f["effective_horizon_s"],
                            "unc_type": f.get("uncertainty_type") or f.get("uncertainty_status"),
                            "unc": f["uncertainty_status"],
                            "lim": (f.get("threshold_check") or {}).get("applicable_limit"),
                        }
                ctx["prediction"] = {
                    "overall": {k: (pst.get("overall") or {}).get(k) for k in ("state", "label")},
                    "max_h_s": pst.get("max_supported_horizon_s"),
                    "rec_h_s": pst.get("recommended_horizon_s"),
                    "forecasts": fcs,
                    "warnings": [{k: w.get(k) for k in ("id", "signal", "crossing_type", "estimated_crossing_h_s", "applicable_threshold", "state")} for w in warns[:3]],
                    "verified_count": (pst.get("reliability") or {}).get("verified_count", 0),
                    "rul_supported": False,
                }
            if page == "predictions":
                chips.append({"key": "prediction", "label": f"Forecasts ({len(warns)} warnings)", "removable": False})
        except Exception:  # noqa: BLE001
            pass
    if page == "interventions" and hasattr(diag, "recommendation"):
        try:
            rst = diag.recommendation.state(mode, incident_id=incident_id)
            recs = rst.get("recommendations") or []
            sel_obj = selection if isinstance(selection, dict) else {}
            sel_rid = sel_obj.get("recommendation_id") or rst.get("selected_recommendation_id")
            sel_rec = next((r for r in recs if r.get("recommendation_id") == sel_rid), recs[0] if recs else None)
            calib = rst.get("calibration") or {}
            ds = rst.get("decision_summary") or {}
            compact_recs = [
                {
                    "id": r.get("recommendation_id"),
                    "rank": r.get("rank"),
                    "score": r.get("ranking_score"),
                    "title": str(r.get("title") or "")[:64],
                    "app": r.get("model_applicability"),
                    "status": r.get("status"),
                }
                for r in recs[:3]
            ]
            sel_compact = None
            if sel_rec:
                eb = sel_rec.get("expected_benefit") or {}
                sel_compact = {
                    "id": sel_rec.get("recommendation_id"),
                    "rank": sel_rec.get("rank"),
                    "title": str(sel_rec.get("title") or "")[:64],
                    "cat": sel_rec.get("category"),
                    "rationale": str(sel_rec.get("ranking_rationale") or "")[:100],
                    "support": [str(x)[:90] for x in (sel_rec.get("supporting_evidence") or [])[:1]],
                    "missing": [str(x)[:90] for x in (sel_rec.get("missing_evidence") or [])[:1]],
                    "delta_c": eb.get("delta_housing_c"),
                    "scenario_id": (sel_rec.get("whatif_ref") or {}).get("scenario_id") if isinstance(sel_rec.get("whatif_ref"), dict) else None,
                    "status": sel_rec.get("status"),
                }
            iv_latest = ds.get("latest_intervention") or {}
            sel_iv_id = sel_obj.get("intervention_id")
            sel_iv = None
            if sel_iv_id:
                hist = diag.recommendation.history(mode=mode, limit=25).get("interventions") or []
                match_iv = next((x for x in hist if x.get("intervention_id") == sel_iv_id), None)
                if match_iv:
                    sel_iv = {k: match_iv.get(k) for k in ("intervention_id", "recommendation_id", "category", "execution_state", "verification_status", "referenced_recovery_verdict") if match_iv.get(k) is not None}
            sel_cell = None
            if sel_obj.get("matrix_cell"):
                sel_cell = sel_obj.get("matrix_cell")
            elif sel_obj.get("kind") in ("decision_matrix_cell", "evidence_heatmap_cell"):
                sel_cell = {k: sel_obj.get(k) for k in ("kind", "row", "column", "value") if sel_obj.get(k) is not None}
            ov_rec = rst.get("overall") or {}
            ctx["recommendation"] = {
                "overall": {"state": ov_rec.get("state"), "label": ov_rec.get("label")},
                "calib": {k: calib.get(k) for k in ("level", "calibration_insufficient", "uncertainty_type", "observed_thermal_coverage", "verified_forecast_count")},
                "top_options": compact_recs,
                "selected": sel_compact,
                **({"selected_cell": sel_cell} if sel_cell else {}),
                **({"selected_intervention": sel_iv} if sel_iv else {}),
                "latest_intervention": {k: iv_latest.get(k) for k in ("intervention_id", "category", "execution_state", "verification_status", "referenced_recovery_verdict") if iv_latest.get(k) is not None} if iv_latest else None,
                "pending_verify": ds.get("pending_verification_count", 0),
                "phys_autonomy": False,
            }
            chips.append({"key": "recommendation", "label": f"Recommendations ({len(recs)})", "removable": False})
        except Exception:  # noqa: BLE001
            pass
    if page == "tests" and hasattr(diag, "investigation"):
        try:
            ist = diag.investigation.state(mode, incident_id=incident_id)
            hyps = ist.get("hypotheses") or []
            sel_obj = selection if isinstance(selection, dict) else {}
            sel_hid = sel_obj.get("hypothesis_id") or ist.get("selected_hypothesis_id")
            sel_h = next((h for h in hyps if h.get("hypothesis_id") == sel_hid), hyps[0] if hyps else None)
            bayes = ist.get("bayesian_inference") or {}
            iv_revs = ist.get("revisions") or []
            sim_cs = (ist.get("similar_cases") or {}).get("cases") or []
            disc = ist.get("next_evidence_plan") or []
            cfa = ist.get("concurrent_fault_analysis") or {}
            ctx["investigation"] = {
                "id": ist.get("investigation_id"),
                "online": bool(ist.get("online")),
                "overall": {k: (ist.get("overall") or {}).get(k) for k in ("state", "label")},
                "bayes": {
                    "available": bool(bayes.get("available")),
                    "scope": bayes.get("scope"),
                    "prob_calibrated": bool(bayes.get("probability_calibrated")),
                    "top": bayes.get("top"),
                    "top_p": bayes.get("top_p"),
                    "label": bayes.get("label"),
                    "ood": bayes.get("ood"),
                    "conflict": bayes.get("conflict"),
                },
                "multi_label": {
                    "applicable": bool(cfa.get("multi_label_applicable")),
                    "coexisting": [c.get("category") for c in (cfa.get("coexisting_causes") or [])[:3]],
                },
                "top_hypotheses": [
                    {
                        "rank": h.get("rank"),
                        "score": h.get("support_score"),
                        "qual": h.get("qualitative_support"),
                        "status": h.get("status"),
                        "title": str(h.get("title") or "")[:40],
                    }
                    for h in hyps[:3]
                ],
                "selected": {
                    "id": sel_h.get("hypothesis_id"),
                    "ver": sel_h.get("hypothesis_version", 1),
                    "rank": sel_h.get("rank"),
                    "title": str(sel_h.get("title") or "")[:44],
                    "status": sel_h.get("status"),
                    "qual": sel_h.get("qualitative_support"),
                    "uncalib_p": sel_h.get("synthetic_posterior"),
                    "groups": sel_h.get("independent_evidence_groups") or [],
                    "support": [str(e.get("summary") or "")[:65] for e in (sel_h.get("supporting_evidence") or [])[:1]],
                    "contra": [str(e.get("summary") or "")[:65] for e in (sel_h.get("contradicting_evidence") or [])[:1]],
                    "missing": [str(x)[:65] for x in (sel_h.get("missing_evidence") or [])[:1]],
                    "lim": [str(x)[:70] for x in (sel_h.get("limitations") or [])[:1]],
                } if sel_h else None,
                **({"selected_graph": {k: sel_obj.get(k) for k in ("kind", "id", "label", "type", "source", "target", "relation", "row", "column", "value", "case_id") if sel_obj.get(k) is not None}}
                   if sel_obj.get("kind") in ("graph_node", "graph_edge", "evidence_matrix_cell", "historical_case") else {}),
                "next_evidence": str(disc[0].get("action") or "")[:75] if disc else None,
                "similar_top": {k: sim_cs[0].get(k) for k in ("case_id", "similarity_score", "provenance", "verified_physical", "non_discriminative_only")} if sim_cs else None,
                "latest_rev": (iv_revs[0].get("changes") or [])[:1] if iv_revs else [],
            }
            chips.append({"key": "investigation", "label": f"Investigation ({len(hyps)} hypotheses)", "removable": False})
        except Exception:  # noqa: BLE001
            pass
    if page == "recovery" and hasattr(diag, "recovery"):
        try:
            rst6 = diag.recovery.state(mode)
            ov6 = rst6.get("overall") or {}
            cr = rst6.get("current_record") or {}
            iv6 = rst6.get("selected_intervention") or {}
            inv6 = rst6.get("investigation_snapshot") or {}
            ref6 = rst6.get("three_way_comparison") or {}
            p7 = rst6.get("page7_handover") or {}
            crits = rst6.get("criteria") or []
            ba = rst6.get("before_after") or []
            sel_obj = selection if isinstance(selection, dict) else {}
            ctx["recovery_verification"] = {
                "online": bool(rst6.get("online")),
                "verdict": ov6.get("verdict"),
                "label": str(ov6.get("label") or "")[:110],
                "attr": ov6.get("attribution_scope"),
                "passed": ov6.get("criteria_passed", 0),
                "eval": ov6.get("criteria_evaluated", 0),
                "int_id": iv6.get("intervention_id"),
                "exec_prov": iv6.get("execution_provenance"),
                "inv_snap": inv6.get("snapshot_id"),
                "inv_conf": inv6.get("confirmation_provenance"),
                "comp": (cr.get("comparability") or {}).get("classification"),
                "post_s": cr.get("post_coverage_s"),
                "ref_ver": ref6.get("reference_version"),
                "gap_cl": ref6.get("gap_closure"),
                "ba_top": [
                    {"sig": r.get("signal"), "pre": (r.get("before") or {}).get("median"), "post": (r.get("after") or {}).get("median"), "d": r.get("abs_delta_median"), "u": r.get("unit")}
                    for r in ba[:3]
                ],
                "crit_fail": [c.get("name") for c in crits if c.get("status") in ("FAILED", "UNAVAILABLE")][:3],
                "pva_contradicts": bool((rst6.get("predicted_vs_actual") or {}).get("contradicts_prediction")),
                "p7": {k: p7.get(k) for k in ("learning_suitability", "eligible_for_physical_model_training", "eligible_candidate_healthy_reference") if k in p7},
                "p7_why": (p7.get("eligibility_reasons") or [])[:2],
                **({"selected": {k: sel_obj.get(k) for k in ("kind", "label", "criterion_id", "status", "row", "column", "value", "signal", "recovery_id") if sel_obj.get(k) is not None}}
                   if sel_obj.get("kind") in ("recovery_criterion", "recovery_heatmap_cell", "recovery_record", "three_way_signal") else {}),
            }
            chips.append({"key": "recovery", "label": f"Recovery ({ov6.get('verdict') or 'active'})", "removable": False})
        except Exception:  # noqa: BLE001
            pass
    if page == "learning" and hasattr(diag, "continuous"):
        try:
            p7s = diag.continuous.state(mode)
            sel7 = selection if isinstance(selection, dict) else {}
            act = p7s.get("active_model") or {}
            ctx["continuous_intelligence"] = {
                "readiness": (p7s.get("readiness") or {}).get("state"),
                "readiness_detail": str((p7s.get("readiness") or {}).get("detail") or "")[:140],
                "scope": "PHYSICAL" if mode == "PHYSICAL" else "SIMULATION_RESEARCH",
                "funnel": [{"stage": f["stage"], "count": f["count"]} for f in (p7s.get("qualification") or {}).get("funnel", [])],
                "classes": (p7s.get("qualification") or {}).get("class_counts"),
                "active_model": act.get("id"),
                "active_false_alarm_validation": ((act.get("validation") or {}).get("false_alarm") or {}).get("rate"),
                "models": len(p7s.get("models") or []),
                "drift": (p7s.get("drift") or {}).get("status"),
                "drift_psi": (p7s.get("drift") or {}).get("psi"),
                "limits": [str(x)[:120] for x in (p7s.get("limitations") or [])[:3]],
                **({"selected": {k: sel7.get(k) for k in ("kind", "label", "id", "session", "stage", "status") if sel7.get(k) is not None}}
                   if sel7.get("kind") in ("p7_session", "p7_model", "p7_stage", "p7_heatmap_cell", "p7_dataset") else {}),
            }
            chips.append({"key": "learning", "label": f"Learning ({(p7s.get('readiness') or {}).get('state', 'state')})", "removable": False})
        except Exception:  # noqa: BLE001
            pass
    if page == "evaluation" and hasattr(diag, "benchmark"):
        try:
            p8s = diag.benchmark.state(mode)
            lat = p8s.get("latest") or {}
            res = lat.get("results") or {}
            an = res.get("anomaly_vs_thresholds") or {}
            sel8 = selection if isinstance(selection, dict) else {}

            def arm(a: Dict[str, Any]) -> Dict[str, Any]:
                if not a:
                    return {}
                return {"recall": (a.get("recall") or {}).get("value"), "fpr": (a.get("false_positive_rate") or {}).get("value"), "n": a.get("n"),
                        "tp": (a.get("matrix") or {}).get("tp"), "fp": (a.get("matrix") or {}).get("fp"), "fn": (a.get("matrix") or {}).get("fn"), "tn": (a.get("matrix") or {}).get("tn")}

            ctx["performance_evaluation"] = {
                "run": lat.get("id"),
                "scope": "SYNTHETIC scenarios only; physical accuracy UNAVAILABLE",
                "physical_validation": (p8s.get("physical_validation") or {}).get("status"),
                "verified_physical": (p8s.get("physical_validation") or {}).get("verified_physical_sessions"),
                "page2": arm(an.get("torqva_page2") or {}),
                "baseline": arm(an.get("fixed_threshold_baseline") or {}),
                "not_run": [n["title"] for n in (p8s.get("catalogue") or {}).get("not_run", [])][:5],
                "forecast": {k: {"mae": round(v["mae"], 3), "persistence": round(v["persistence_mae"], 3), "coverage": round(v["observed_interval_coverage"], 2), "origins": v["origins"]}
                             for k, v in ((res.get("forecast_vs_persistence") or {}).get("by_signal") or {}).items() if v.get("mae") is not None and v.get("persistence_mae") is not None
                             and v.get("observed_interval_coverage") is not None},
                **({"selected": {k: sel8.get(k) for k in ("kind", "label", "id", "suite", "status", "row", "column", "value") if sel8.get(k) is not None}}
                   if sel8.get("kind") in ("p8_case", "p8_matrix_cell", "p8_suite", "p8_run", "p8_signal") else {}),
            }
            chips.append({"key": "evaluation", "label": f"Evaluation ({lat.get('id') or 'no run yet'})", "removable": False})
        except Exception:  # noqa: BLE001
            pass
    return redact(ctx), chips


def deterministic_answer(ctx: Dict[str, Any], question: str) -> str:
    """An evidence answer built without a language model. Same structure as the model's, every value copied from the context."""
    sit = ctx.get("situation") or {}
    cond = ctx.get("condition") or {}
    lines = ["**Answer**", f"{sit.get('what') or cond.get('label')}: {sit.get('why') or cond.get('explanation')}"]
    sel = ctx.get("selected_evidence") or ctx.get("selected_item")
    if sel:
        lines += ["", "**Selected evidence**", f"- {sel.get('summary') or sel.get('headline') or sel.get('detail')}" + (f" ({sel.get('source')})" if sel.get("source") else "")]
    inc = ctx.get("incident")
    if inc:
        lines += ["", "**Incident**", f"- {inc['id']}: {inc['title']} — {inc['state'].replace('_', ' ').lower()}" + ("" if inc.get("condition_active") else " (condition not currently observed)")]
        lines += [f"- {e['summary']}" for e in (inc.get("recent_evidence") or [])[-3:]]
    anom = ctx.get("anomaly_detection")
    if anom:
        mv = anom.get("multivariate") or {}
        top_a = anom.get("top_anomalies") or []
        contribs = anom.get("top_contributions") or []
        anom_lines = []
        if mv.get("available") and mv.get("score") is not None:
            anom_lines.append(f"- Multivariate score: {mv['score']} (threshold {mv.get('threshold')}, status {mv.get('status')})")
        elif mv.get("reason"):
            anom_lines.append(f"- Multivariate baseline: unavailable ({mv['reason']})")
        for a in top_a[:3]:
            anom_lines.append(f"- {a.get('title')} [{a.get('layer')}]: {a.get('deviation')} ({a.get('lifecycle')})")
        if contribs:
            c_txt = ", ".join(f"{c['label']} {c['z_score']:+}σ ({c['share_pct']}%)" for c in contribs[:3] if c.get("z_score") is not None)
            if c_txt:
                anom_lines.append(f"- Top contributors: {c_txt}")
        if anom_lines:
            lines += ["", "**Anomaly analysis**"] + anom_lines
    pred = ctx.get("prediction")
    if pred:
        p_lines = [f"- Overall predictive state: {(pred.get('overall') or {}).get('label')}; max supported horizon +{pred.get('max_h_s', pred.get('max_supported_horizon_s'))} s"]
        for sk, fv in list((pred.get("forecasts") or {}).items())[:3]:
            if fv.get("available") is False:
                p_lines.append(f"- Forecast {sk}: unavailable ({fv.get('reason') or fv.get('readiness')})")
            else:
                p_lines.append(f"- Forecast {sk} (+{fv.get('h_s')} s): {fv.get('now')} → {fv.get('end')} [{fv.get('lo')}–{fv.get('hi')}] {fv.get('unit', '')} ({fv.get('unc_type') or fv.get('unc')})")
        for w in (pred.get("warnings") or [])[:2]:
            p_lines.append(f"- Warning {w.get('id')} ({w.get('signal')}): est +{w.get('estimated_crossing_h_s')} s vs {w.get('applicable_threshold')} limit ({w.get('state')})")
        lines += ["", "**Failure prediction**"] + p_lines
    rec_ctx = ctx.get("recommendation")
    if rec_ctx:
        cal = rec_ctx.get("calib") or {}
        r_lines = [
            f"- Decision state: {(rec_ctx.get('overall') or {}).get('label')}; calibration {cal.get('level')} ({cal.get('uncertainty_type')})"
            + (f"; observed thermal coverage {cal['observed_thermal_coverage']}" if cal.get("observed_thermal_coverage") is not None else "")
        ]
        sr = rec_ctx.get("selected")
        if sr:
            r_lines.append(f"- Selected rank #{sr.get('rank')}: {sr.get('title')} ({sr.get('status')}) — {sr.get('rationale')}")
            if sr.get("delta_c") is not None:
                r_lines.append(f"- Exploratory scenario outcome delta: {sr['delta_c']} °C (prediction only, not verified improvement; ref {sr.get('scenario_id')})")
        else:
            for ro in (rec_ctx.get("top_options") or [])[:3]:
                r_lines.append(f"- Rank #{ro.get('rank')}: {ro.get('title')} (score {ro.get('score')}, {ro.get('app')})")
        iv = rec_ctx.get("selected_intervention") or rec_ctx.get("latest_intervention")
        if iv:
            r_lines.append(f"- Intervention {iv.get('intervention_id')}: {iv.get('execution_state')} · verification {iv.get('verification_status')}")
        sc = rec_ctx.get("selected_cell")
        if isinstance(sc, dict):
            r_lines.append(f"- Matrix cell ({sc.get('criterion') or sc.get('column')}, {sc.get('title') or sc.get('recommendation_id') or sc.get('row')}): {sc.get('score') if sc.get('score') is not None else sc.get('value')}")
        lines += ["", "**Action recommendations**"] + r_lines
    inv_ctx = ctx.get("investigation")
    if inv_ctx:
        by = inv_ctx.get("bayes") or {}
        i_lines = [
            f"- Investigation {(inv_ctx.get('overall') or {}).get('label')} (Bayes calibrated: {by.get('prob_calibrated')}, scope: {by.get('scope')})"
        ]
        sh = inv_ctx.get("selected")
        if sh:
            i_lines.append(f"- Selected rank #{sh.get('rank')}: {sh.get('title')} — {sh.get('qual')} ({sh.get('status')})")
            for s in sh.get("support") or []:
                i_lines.append(f"- Supports: {s}")
            for c in sh.get("contra") or []:
                i_lines.append(f"- Contradicts: {c}")
            for m in sh.get("missing") or []:
                i_lines.append(f"- Missing evidence (not contradiction): {m}")
        else:
            for th in (inv_ctx.get("top_hypotheses") or [])[:3]:
                i_lines.append(f"- Rank #{th.get('rank')}: {th.get('title')} ({th.get('qual')}, score {th.get('score')})")
        sg = inv_ctx.get("selected_graph")
        if isinstance(sg, dict):
            i_lines.append(f"- Selected graph/matrix item: {sg.get('label') or (sg.get('row', '') + ' / ' + sg.get('column', ''))} ({sg.get('kind')})")
        if inv_ctx.get("next_evidence"):
            i_lines.append(f"- Next discriminating check: {inv_ctx['next_evidence']}")
        lines += ["", "**Diagnostic investigation**"] + i_lines
    r6_ctx = ctx.get("recovery_verification")
    if r6_ctx:
        r6_lines = [
            f"- Verdict: {r6_ctx.get('verdict')} ({r6_ctx.get('comp') or 'regime unchecked'}; provenance: {r6_ctx.get('exec_prov') or 'none'})",
            f"- Criteria satisfied: {r6_ctx.get('passed')}/{r6_ctx.get('eval')} · post window {r6_ctx.get('post_s') or 0} s",
        ]
        for b in r6_ctx.get("ba_top") or []:
            r6_lines.append(f"- {b.get('sig')}: before {b.get('pre')} → after {b.get('post')} {b.get('u') or ''} (Δ {b.get('d')})")
        if r6_ctx.get("ref_ver"):
            r6_lines.append(f"- Healthy reference {r6_ctx['ref_ver']} gap closure: {r6_ctx.get('gap_cl')}")
        if r6_ctx.get("crit_fail"):
            r6_lines.append(f"- Unmet/unavailable criteria: {', '.join(r6_ctx['crit_fail'])}")
        p7 = r6_ctx.get("p7") or {}
        if p7:
            r6_lines.append(f"- Learning handover (Page 7): {p7.get('learning_suitability')} (physical training eligible: {p7.get('eligible_for_physical_model_training')})")
        lines += ["", "**Recovery verification**"] + r6_lines
    ci_ctx = ctx.get("continuous_intelligence")
    if ci_ctx:
        c_lines = [f"- Readiness: {ci_ctx.get('readiness')} — {ci_ctx.get('readiness_detail')}", f"- Scope: {ci_ctx.get('scope')}"]
        c_lines += [f"- {f['stage']}: {f['count']}" for f in (ci_ctx.get("funnel") or [])]
        c_lines.append(f"- Models in registry: {ci_ctx.get('models')}; active: {ci_ctx.get('active_model') or 'none'}")
        if ci_ctx.get("drift"):
            c_lines.append(f"- Drift status: {ci_ctx.get('drift')}" + (f" (PSI {ci_ctx['drift_psi']})" if ci_ctx.get("drift_psi") is not None else ""))
        c_lines += [f"- Limit: {x}" for x in (ci_ctx.get("limits") or [])]
        if ci_ctx.get("selected"):
            c_lines.append(f"- Selected: {ci_ctx['selected'].get('label') or ci_ctx['selected'].get('id')} ({ci_ctx['selected'].get('kind')})")
        lines += ["", "**Continuous intelligence**"] + c_lines
    pe_ctx = ctx.get("performance_evaluation")
    if pe_ctx:
        e_lines = [f"- Scope: {pe_ctx.get('scope')}", f"- Latest run: {pe_ctx.get('run') or 'none yet'}; physical validation: {pe_ctx.get('physical_validation')} ({pe_ctx.get('verified_physical')} verified physical recordings)"]
        for label, key in (("Page 2 anomaly detection", "page2"), ("Fixed-threshold baseline", "baseline")):
            a = pe_ctx.get(key) or {}
            if a:
                e_lines.append(f"- {label}: recall {a.get('recall')}, false-positive rate {a.get('fpr')} over n={a.get('n')} (TP {a.get('tp')}, FP {a.get('fp')}, FN {a.get('fn')}, TN {a.get('tn')})")
        for sig, v in (pe_ctx.get("forecast") or {}).items():
            e_lines.append(f"- Forecast {sig}: MAE {v['mae']} vs persistence {v['persistence']}; interval coverage {v['coverage']} over {v['origins']} origins")
        if pe_ctx.get("not_run"):
            e_lines.append(f"- Not evaluated: {', '.join(pe_ctx['not_run'])}")
        if pe_ctx.get("selected"):
            e_lines.append(f"- Selected: {pe_ctx['selected'].get('label') or pe_ctx['selected'].get('id')} ({pe_ctx['selected'].get('kind')})")
        lines += ["", "**Performance evaluation**"] + e_lines
    meas = ctx.get("measurements") or {}
    ev = [f"- {m['label']}: {num(m['value'])} {m.get('unit', '')} ({m['source'].lower()})" for m in meas.values() if m.get("value") is not None][:8]
    un = [f"- {m['label']}: unavailable — {m.get('reason', '')}" for m in meas.values() if m.get("source") == "UNAVAILABLE"][:4]
    if ev or un:
        lines += ["", "**Evidence**"] + ev + un
    lim = [r for r in (ctx.get("readiness") or []) if r["state"] not in ("ANALYSIS_AVAILABLE", "REFERENCE_VALIDATED")]
    if lim:
        lines += ["", "**Limitations**"] + [f"- {r['label']}: {r['detail']}" for r in lim[:4]]
    if sit.get("next"):
        lines += ["", "**Next steps**", f"- {sit['next']}"]
    lines += ["", "_Evidence-based answer generated without the language model; the question was not interpreted beyond selecting this evidence._"]
    return "\n".join(lines)


class Copilot:
    def __init__(self, diag: Any, root: Path, client: Optional[Ollama] = None):
        self.diag = diag
        self.client = client or Ollama()
        self.docs = DocIndex(root)
        self.docs.knowledge_provider = self._qualified_knowledge

    def _qualified_knowledge(self, mode: str) -> List[Dict[str, Any]]:
        cont = getattr(self.diag, "continuous", None)
        if cont is None:
            return []
        dev = None
        if mode == "PHYSICAL":
            try:
                dev = (self.diag.snapshot() or {}).get("device_id")
            except Exception:                                                                # noqa: BLE001
                dev = None
        return cont.retrievable_knowledge(mode, dev)

    def status(self) -> Dict[str, Any]:
        return self.client.status()

    def chat(self, *, mode: str, page: str, question: str, include: Sequence[str], incident: Optional[str] = None, evidence: Optional[str] = None,
             selection: Optional[Dict[str, Any]] = None, history: Sequence[Dict[str, str]] = (), use_model: bool = True) -> Iterator[Dict[str, Any]]:
        """Yields events: meta, token*, final (or error). The caller stops iterating to cancel; closing this generator closes the model request."""
        question = (question or "").strip()[:2000]
        include = [c for c in include if c in CHIPS]
        ctx, chips = build_context(self.diag, mode, page, include, incident, evidence, selection)
        docs = self.docs.search(question + " " + str((ctx.get("incident") or {}).get("title", "")), k=2, mode=mode.upper()) if "documents" in include else []
        if docs:
            chips.append({"key": "documents", "label": f"Project documents ({len(docs)})", "removable": True})
        sources = [{"n": i + 1, "path": d["path"], "heading": d["heading"]} for i, d in enumerate(docs)]
        st = self.client.status() if use_model else {"available": False, "reason": "model not requested"}
        yield {"type": "meta", "context": chips, "sources": sources, "model": st.get("model") if st.get("available") else None,
               "model_reason": None if st.get("available") else st.get("reason"), "generated_at": ctx.get("generated_at")}
        ctx_text = json.dumps(ctx, ensure_ascii=False, default=str)
        doc_text = "\n\n".join(f"[doc {i + 1}] {d['path']} — {d['heading']}\n{d['text'][:420]}" for i, d in enumerate(docs))
        fallback = deterministic_answer(ctx, question)
        # Immediate deterministic authoritative response on disconnected hardware (Page 5/6) or empty waiting state avoids unnecessary ~15s LLM stalls
        inv_s = ctx.get("investigation") or {}
        rec6_s = ctx.get("recovery_verification") or {}
        if page == "tests" and inv_s and inv_s.get("online") is False and (inv_s.get("overall") or {}).get("state") == "WAITING_FOR_TELEMETRY":
            yield {
                "type": "final",
                "text": fallback,
                "fallback": False,
                "fast_path": "deterministic_offline_authoritative",
                "reason": None,
                "validation": {"ok": True, "unsupported": [], "checked": 0},
            }
            return
        if page == "recovery" and rec6_s and ((not rec6_s.get("online") and not rec6_s.get("int_id")) or rec6_s.get("verdict") == "WAITING_FOR_INTERVENTION"):
            yield {
                "type": "final",
                "text": fallback,
                "fallback": False,
                "fast_path": "deterministic_offline_authoritative",
                "reason": None,
                "validation": {"ok": True, "unsupported": [], "checked": 0},
            }
            return
        if not st.get("available"):
            yield {"type": "final", "text": fallback, "fallback": True, "reason": st.get("reason"), "validation": {"ok": True, "unsupported": [], "checked": 0}}
            return
        if not self.client.busy.acquire(blocking=False):
            yield {"type": "final", "text": fallback, "fallback": True, "reason": "the local model is busy with another answer", "validation": {"ok": True, "unsupported": [], "checked": 0}}
            return
        try:
            msgs = [{"role": "system", "content": SYSTEM}]
            for h in list(history)[-6:]:
                if h.get("role") in ("user", "assistant") and isinstance(h.get("content"), str):
                    msgs.append({"role": h["role"], "content": h["content"][:1500]})
            msgs.append({"role": "user", "content": f"CONTEXT (JSON):\n{ctx_text}\n\nDOCUMENTS:\n{doc_text or 'none'}\n\nQUESTION: {question}"})
            parts: List[str] = []
            t0 = time.time()
            gen = self.client.stream(msgs)
            try:
                for piece in gen:
                    parts.append(piece)
                    yield {"type": "token", "text": piece}
            finally:
                gen.close()
            text = THINK.sub("", "".join(parts)).strip()
            val = grounding(text, ctx_text + "\n" + doc_text)
            bad_claims = claims(text, (ctx.get("condition") or {}).get("state"), mode, rec_ctx=ctx.get("recommendation"), inv_ctx=ctx.get("investigation"), rec6_ctx=ctx.get("recovery_verification"), p78_ctx=(ctx.get("continuous_intelligence") or ctx.get("performance_evaluation")))
            if bad_claims:
                val = {**val, "ok": False, "unsupported_claims": bad_claims}
            if not text:
                yield {"type": "final", "text": fallback, "fallback": True, "reason": "the model returned no text", "validation": val}
            elif not val["ok"]:
                yield {"type": "final", "text": fallback, "fallback": True, "model_text": text, "validation": val,
                       "reason": (f"the model's answer contained numbers not found in the evidence ({', '.join(val['unsupported'])})" if val.get("unsupported") else
                                  f"the model made an unsupported claim ('{val['unsupported_claims'][0]}') that the evidence ({(ctx.get('condition') or {}).get('label')}) does not support")
                                 + "; the evidence answer is shown instead"}
            else:
                yield {"type": "final", "text": text, "fallback": False, "validation": val, "elapsed_s": round(time.time() - t0, 2)}
        except (urllib.error.URLError, OSError, RuntimeError, ValueError) as e:
            yield {"type": "final", "text": fallback, "fallback": True, "reason": f"the local model failed ({type(e).__name__}: {str(e)[:120]})", "validation": {"ok": True, "unsupported": [], "checked": 0}}
        finally:
            self.client.busy.release()
