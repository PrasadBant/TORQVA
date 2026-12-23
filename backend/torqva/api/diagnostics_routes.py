"""Diagnostic Workflow coordinator and Copilot routes (read-only with respect to the device).

Every route here reads existing results or records an assessment, a note or a lifecycle event in the incident registry. None of them sends a frame
to the device, starts a workflow run or a test, or changes a limit (tests/test_torqva_diagnostics.py checks this with the bridge's write path patched).
"""
from __future__ import annotations

import asyncio
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, List, Optional

from fastapi import Depends, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from torqva.access.auth import Principal
from torqva.access.hardening import without_paths
from torqva.intelligence.copilot import Cancel
from torqva.intelligence.copilot_models import ModelFitError
from torqva.intelligence.incidents import IncidentError
from torqva.intelligence.investigation import InvestigationError
from torqva.intelligence.recommendation import RecommendationError
from torqva.intelligence.benchmark import BenchmarkError
from torqva.intelligence.learning_hub import LearningError
from torqva.intelligence.recovery import RecoveryError
from torqva.models.schemas import Role


COPILOT_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="copilot")   # bounded and separate from asyncio's shared executor


class NoteIn(BaseModel):
    kind: str = Field("observation")
    text: str = Field(..., max_length=2000)


class WhatIfIn(BaseModel):
    scenario_type: str = Field("continue_current", max_length=32)
    target_rpm: Optional[float] = Field(None, ge=0.0, le=5000.0)
    duty_delta_pct: Optional[float] = Field(None, ge=-100.0, le=100.0)
    load_delta_a: float = Field(0.0, ge=-10.0, le=20.0)
    horizon_s: int = Field(60, ge=10, le=300)


class ReasonIn(BaseModel):
    reason: str = Field("", max_length=500)


class DecideIn(BaseModel):
    action: str = Field(..., max_length=24)
    reason: str = Field("", max_length=500)
    observations: str = Field("", max_length=1000)
    idempotency_key: Optional[str] = Field(None, max_length=128)


class InterventionIn(BaseModel):
    category: str = Field(..., max_length=48)
    action_description: str = Field(..., min_length=3, max_length=600)
    intended_result: str = Field("", max_length=300)
    recommendation_id: Optional[str] = Field(None, max_length=48)
    incident_id: Optional[str] = Field(None, max_length=48)
    observations: str = Field("", max_length=1000)
    planned_only: bool = False
    actual_intervention_at: Optional[float] = None
    execution_state: Optional[str] = Field(None, max_length=32)
    execution_provenance: Optional[str] = Field(None, max_length=48)
    idempotency_key: Optional[str] = Field(None, max_length=128)
    command_id: Optional[int] = Field(None, ge=0)                    # the device command this action produced; its state comes from the bridge, not from the caller


class SimApplyIn(BaseModel):
    action: str = Field(..., max_length=32)
    params: Dict[str, Any] = Field(default_factory=dict)
    recommendation_id: Optional[str] = Field(None, max_length=48)
    incident_id: Optional[str] = Field(None, max_length=48)
    observations: str = Field("", max_length=1000)


class RecWhatIfIn(BaseModel):
    scenario_type: str = Field("reduce_demand", max_length=32)
    target_rpm: Optional[float] = Field(None, ge=0.0, le=5000.0)
    duty_delta_pct: Optional[float] = Field(None, ge=-100.0, le=100.0)
    load_delta_a: float = Field(0.0, ge=-10.0, le=20.0)
    horizon_s: int = Field(60, ge=10, le=300)


class InvestigateIn(BaseModel):
    incident_id: Optional[str] = Field(None, max_length=48)
    method: Optional[str] = Field(None, max_length=48)
    objective: str = Field("", max_length=400)


class ObservationIn(BaseModel):
    category: str = Field(..., max_length=48)
    observation: str = Field(..., min_length=3, max_length=1200)
    target_hypothesis_id: Optional[str] = Field(None, max_length=48)
    incident_id: Optional[str] = Field(None, max_length=48)
    idempotency_key: Optional[str] = Field(None, max_length=128)


class ConfirmHypothesisIn(BaseModel):
    verification_source: str = Field(..., min_length=3, max_length=120)
    evidence_ref: str = Field(..., min_length=3, max_length=200)
    notes: str = Field("", max_length=500)


class InvExperimentIn(BaseModel):
    pattern: str = Field("T1", max_length=24)
    budget: int = Field(2, ge=1, le=3)
    steps: Optional[List[Dict[str, Any]]] = None
    stop_when_confident: bool = True


class VerifyRecoveryIn(BaseModel):
    intervention_id: Optional[str] = Field(None, max_length=48)
    incident_id: Optional[str] = Field(None, max_length=48)
    window_start_t: Optional[float] = None
    window_end_t: Optional[float] = None
    custom_label: str = Field("", max_length=120)
    idempotency_key: Optional[str] = Field(None, max_length=128)


class ReevaluateIn(BaseModel):
    note: str = Field("", max_length=300)


class LearnIn(BaseModel):
    seed: int = Field(7, ge=0, le=1_000_000)
    incident_id: Optional[str] = Field(None, max_length=48)


class DatasetIn(BaseModel):
    task: str = Field("healthy_reference", max_length=32)
    seed: int = Field(7, ge=0, le=1_000_000)


class TrainIn(BaseModel):
    dataset_id: Optional[str] = Field(None, max_length=48)
    seed: int = Field(7, ge=0, le=1_000_000)


class ModelActionIn(BaseModel):
    reason: str = Field("", max_length=300)


class KnowledgeIn(BaseModel):
    kind: str = Field(..., max_length=32)
    ref: str = Field(..., min_length=1, max_length=64)


class BenchmarkIn(BaseModel):
    suites: Optional[List[str]] = Field(None, max_length=24)
    seed: int = Field(20260101, ge=0, le=2_000_000_000)


class ChatIn(BaseModel):
    mode: str
    page: str = Field("workflow", max_length=32)
    question: str = Field(..., min_length=1, max_length=2000)
    include: List[str] = Field(default_factory=lambda: ["measurements", "incident", "evidence", "readiness", "findings", "documents"])
    incident: Optional[str] = Field(None, max_length=32)
    evidence: Optional[str] = Field(None, max_length=48)
    selection: Optional[Dict[str, Any]] = None
    history: List[Dict[str, str]] = Field(default_factory=list, max_length=12)
    use_model: bool = True
    model: Optional[str] = Field(None, max_length=64)
    speed: Optional[str] = Field(None, pattern="^(fast|balanced|deep)$")
    judge: bool = False


class ReportIn(BaseModel):
    mode: str
    kind: str = Field(..., max_length=24)
    sessions: List[str] = Field(default_factory=list, max_length=2)
    incident: Optional[str] = Field(None, max_length=32)
    format: str = Field("markdown", pattern="^(markdown|pdf)$")


class ModelSelectIn(BaseModel):
    model: Optional[str] = Field(None, max_length=64)                    # None / "auto" = automatic selection
    speed: Optional[str] = Field(None, pattern="^(fast|balanced|deep)$")
    force: bool = False                                                  # "use anyway" for a model that would not fit in free memory


class CopilotModelActionIn(BaseModel):
    model: str = Field(..., max_length=64)
    action: str = Field(..., pattern="^(warm|unload)$")


class FeedbackIn(BaseModel):
    mode: str
    rating: str = Field(..., pattern="^(up|down)$")
    question: str = Field("", max_length=2000)
    answer_excerpt: str = Field("", max_length=600)
    fallback: bool = False
    comment: str = Field("", max_length=500)


def add_diagnostics_routes(r, service, need: Callable, audit: Callable) -> None:
    diag = service.diagnostics
    cop = service.copilot
    cop.edge_provider = lambda: getattr(service, "edge_ai", None)       # Edge Neural AI evidence for the Copilot (read-only; absent until main.py attaches it)

    def _http(exc: IncidentError) -> HTTPException:
        return HTTPException(exc.status, {"code": exc.code, "message": exc.message})

    def _mode(mode: str) -> str:
        m = (mode or "").upper()
        if m not in ("PHYSICAL", "SIMULATION"):
            raise HTTPException(400, {"code": "BAD_MODE", "message": "mode must be PHYSICAL or SIMULATION"})
        return m

    def _report_headers(response: Response, fmt: str, out: Dict[str, Any]) -> Dict[str, Any]:
        """Attach consistent cache and filename headers for deterministic JSON/CSV/PDF report exports."""
        response.headers["Cache-Control"] = "no-store"
        if isinstance(out, dict):
            if fmt in ("pdf", "csv"):
                response.headers["X-Torqva-Report-Format"] = fmt
            if out.get("filename"):
                response.headers["Content-Disposition"] = f'inline; filename="{out["filename"]}"'
        return out

    @r.get("/diagnostics/overview")
    def diag_overview(mode: str = Query(...), p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        try:
            return diag.overview(_mode(mode))
        except IncidentError as e:
            raise _http(e)

    @r.get("/diagnostics/measurements")
    def diag_measurements(mode: str = Query(...), p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        """The shared normalised measurements (source classification, inputs, freshness, fallback) for any page."""
        return diag.measurements(_mode(mode))

    @r.post("/diagnostics/analyze")
    def diag_analyze(mode: str = Query(...), p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        """Analyze Now: passive assessment of the current evidence. Never operates the motor."""
        m = _mode(mode)
        out = diag.analyze(m, p.user)
        audit(p, "diagnostic_assessment", mode=m, assessment=out["assessment"]["id"])
        return out

    @r.get("/diagnostics/assessments")
    def diag_assessments(mode: str = Query(...), limit: int = Query(20, ge=1, le=50), p: Principal = Depends(need(Role.VIEWER))) -> List[Dict[str, Any]]:
        return diag.registry.assessments(_mode(mode), limit)

    @r.get("/diagnostics/incidents")
    def diag_incidents(mode: str = Query(...), q: str = Query("", max_length=80), state: str = Query("", max_length=32), open_only: bool = False,
                       limit: int = Query(100, ge=1, le=500), p: Principal = Depends(need(Role.VIEWER))) -> List[Dict[str, Any]]:
        return diag.registry.list(_mode(mode), q=q, state=state, open_only=open_only, limit=limit)

    @r.get("/diagnostics/incidents/{iid}")
    def diag_incident(iid: str, mode: str = Query(...), p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        try:
            return diag.registry.get(_mode(mode), iid)
        except IncidentError as e:
            raise _http(e)

    @r.post("/diagnostics/incidents/{iid}/notes")
    def diag_note(iid: str, body: NoteIn, mode: str = Query(...), p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        try:
            out = diag.registry.add_note(_mode(mode), iid, body.kind, body.text, p.user)
        except IncidentError as e:
            raise _http(e)
        audit(p, "incident_note", incident=iid, kind=body.kind)
        return out

    @r.post("/diagnostics/incidents/{iid}/reopen")
    def diag_reopen(iid: str, body: ReasonIn, mode: str = Query(...), p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        try:
            out = diag.registry.reopen(_mode(mode), iid, p.user, body.reason)
        except IncidentError as e:
            raise _http(e)
        audit(p, "incident_reopened", incident=iid)
        return out

    @r.post("/diagnostics/incidents/{iid}/close")
    def diag_close(iid: str, body: ReasonIn, mode: str = Query(...), p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        try:
            out = diag.registry.close(_mode(mode), iid, p.user, body.reason)
        except IncidentError as e:
            raise _http(e)
        audit(p, "incident_closed", incident=iid, reason=body.reason[:200])
        return out

    @r.get("/diagnostics/timeline")
    def diag_timeline(mode: str = Query(...), incident: Optional[str] = Query(None, max_length=32), limit: int = Query(200, ge=1, le=1000),
                      p: Principal = Depends(need(Role.VIEWER))) -> List[Dict[str, Any]]:
        try:
            return diag.registry.events(_mode(mode), incident, limit)
        except IncidentError as e:
            raise _http(e)

    @r.get("/diagnostics/sessions")
    def diag_sessions(mode: str = Query(...), include_excluded: bool = False, p: Principal = Depends(need(Role.VIEWER))) -> List[Dict[str, Any]]:
        """Recorded sessions with their provenance class. Test-generated, development and unknown-origin recordings are excluded unless asked for."""
        out = diag.sessions(_mode(mode), include_excluded)
        return out

    @r.post("/diagnostics/sessions/{sid}/analyze")
    def diag_session_analyze(sid: str, mode: str = Query(...), include_excluded: bool = False, p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        try:
            out = diag.analyze_session(_mode(mode), sid, p.user, include_excluded)
        except IncidentError as e:
            raise _http(e)
        audit(p, "diagnostic_history_assessment", session=sid, assessment=out["id"])
        return out

    # ---------------------------------------------------------------- Copilot
    @r.get("/diagnostics/recordings/audit")
    def diag_recordings_audit(p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        """Counts per provenance class, the folders audited, and any recorded file that changed since the manifest was written."""
        a = diag._audit()
        m = a.load()
        # Counts are always current (incremental index, re-classified whenever a file or the classification rules change). The stored manifest is the
        # tamper-evidence baseline; its own counts are reported separately and flagged stale when written under older rules.
        counts = a.build()["counts"]
        return {"counts": counts, "manifest": bool(m), "generated_at": (m or {}).get("generated_at"), "folders": [str(d) for d in a.dirs],
                "manifest_counts": (m or {}).get("counts"), "manifest_stale": a.manifest_stale(),
                "changed_since_manifest": a.changed_since_manifest() if m else [], "uses": ["history", "physical_learning", "diagnostic_evaluation", "benchmarking"]}

    @r.get("/copilot/status")
    def copilot_status(p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        st = dict(cop.status())
        st.pop("installed", None) if not st.get("installed") else None
        return st

    @r.post("/copilot/chat")
    async def copilot_chat(body: ChatIn, request: Request, p: Principal = Depends(need(Role.VIEWER))):
        """Streams NDJSON events: meta, token*, final. Disconnecting stops generation (the model request is closed)."""
        m = _mode(body.mode)
        loop = asyncio.get_running_loop()
        cancel, gen_lock, sentinel = Cancel(), threading.Lock(), object()
        try:
            gen = cop.chat(mode=m, page=body.page, question=body.question, include=body.include, incident=body.incident, evidence=body.evidence,
                           selection=body.selection, history=body.history, use_model=body.use_model, model=body.model, speed=body.speed, judge=body.judge, cancel=cancel)

            def step() -> Any:                                                # the lock: a generator cannot be closed while another thread is inside it
                with gen_lock:
                    return sentinel if cancel.cancelled else next(gen, sentinel)

            def close() -> None:
                with gen_lock:
                    gen.close()

            first = await loop.run_in_executor(COPILOT_POOL, step)            # Copilot work runs on its own small pool, never on the shared default executor
        except IncidentError as e:
            raise _http(e)
        audit(p, "copilot_question", mode=m, page=body.page, incident=body.incident)

        async def stream():
            try:
                yield json.dumps(first, default=str) + "\n"
                while True:
                    if await request.is_disconnected():
                        break
                    ev = await loop.run_in_executor(COPILOT_POOL, step)
                    if ev is sentinel:
                        break
                    yield json.dumps(ev, default=str) + "\n"
            finally:
                cancel.cancel()                                               # aborts a read waiting on the model; harmless after a completed answer
                COPILOT_POOL.submit(close)                                    # not awaited: on a disconnect this task is already cancelled

        return StreamingResponse(stream(), media_type="application/x-ndjson", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    @r.post("/copilot/report")
    async def copilot_report_route(body: ReportIn, response: Response, p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        """Deterministic, evidence-grounded report (markdown or PDF). Read-only: no device, limit or registry write."""
        from torqva.intelligence import copilot_report
        m = _mode(body.mode)
        if body.kind not in copilot_report.KINDS:
            raise HTTPException(400, {"code": "BAD_KIND", "message": f"kind must be one of {', '.join(sorted(copilot_report.KINDS))}"})
        try:
            rep = await asyncio.get_running_loop().run_in_executor(COPILOT_POOL, lambda: copilot_report.build(diag, m, body.kind, sessions=body.sessions, incident=body.incident))
        except IncidentError as e:
            raise _http(e)
        audit(p, "copilot_report", mode=m, report=body.kind, format=body.format)
        if body.format == "pdf":
            from torqva.intelligence.pdf_report import pdf_response
            out = pdf_response(f"torqva-{body.kind}-{m.lower()}-{int(time.time())}.pdf", copilot_report.pdf(rep))
            return _report_headers(response, "pdf", out)
        return _report_headers(response, body.format, {"title": rep["title"], "markdown": rep["markdown"], "meta": rep["meta"]})

    # ---- Model Manager: affects only the Copilot's own settings; the motor, telemetry and control paths never read any of this.
    @r.get("/copilot/models")
    def copilot_models(p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        return cop.manager.diagnostics()

    @r.post("/copilot/models/select")
    def copilot_models_select(body: ModelSelectIn, p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        try:
            sel = cop.manager.select(body.model if body.model is not None else (None if body.speed is None else cop.manager.selection()["model"] or "auto"), body.speed, force=body.force)
        except ModelFitError as e:
            raise HTTPException(409, {"code": "MODEL_TOO_LARGE", "message": str(e), "fallback": e.fallback})
        except ValueError as e:
            raise HTTPException(400, {"code": "BAD_MODEL", "message": str(e)})
        audit(p, "copilot_model_select", model=sel["model"], speed=sel["mode"], forced=body.force)
        return sel

    @r.post("/copilot/models/action")
    def copilot_models_action(body: CopilotModelActionIn, p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        if body.model not in [m["name"] for m in cop.manager.discover(max_age_s=0).get("models", [])]:
            raise HTTPException(400, {"code": "BAD_MODEL", "message": f"model {body.model} is not installed"})
        if body.action == "warm":
            f = cop.manager.fit(body.model)
            if f["level"] == "too_large" and not cop.manager.selection().get("forced"):
                raise HTTPException(409, {"code": "MODEL_TOO_LARGE", "message": f"{body.model} {f['reason']}", "fallback": cop.manager.fallback_for(body.model)})
            cop.manager.warm_async(body.model)
            ok = True
        else:
            ok = cop.manager.unload(body.model)
        audit(p, "copilot_model_" + body.action, model=body.model)
        return {"model": body.model, "action": body.action, "accepted": ok}

    @r.post("/copilot/feedback")
    def copilot_feedback(body: FeedbackIn, p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        audit(p, "copilot_feedback", mode=_mode(body.mode), rating=body.rating, fallback=body.fallback, question=body.question[:200],
              answer=body.answer_excerpt[:300], comment=body.comment[:300])
        return {"recorded": True}

    # ---------------------------------------------------------------- Page 2: Anomaly Detection (passive with respect to the device)
    @r.get("/anomaly/state")
    def anomaly_state(mode: str = Query(...), p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        return diag.anomaly.state(_mode(mode))

    @r.post("/anomaly/analyze")
    def anomaly_analyze(mode: str = Query(...), p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        m = _mode(mode)
        out = diag.anomaly.evaluate(m, sync_incidents=True)
        audit(p, "anomaly_analyze", mode=m, state=out["overall"]["state"], count=len(out["anomalies"]))
        return out

    @r.get("/anomaly/correlation")
    def anomaly_correlation(mode: str = Query(...), p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        return diag.anomaly.state(_mode(mode))["correlation"]

    @r.post("/anomaly/acknowledge/{aid}")
    def anomaly_acknowledge(aid: str, body: ReasonIn, mode: str = Query(...), p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        m = _mode(mode)
        out = diag.anomaly.acknowledge(m, aid, p.user, body.reason)
        audit(p, "anomaly_acknowledged", mode=m, anomaly=out["anomaly_id"], signature=out["signature"])
        return out

    @r.post("/anomaly/sessions/{sid}/analyze")
    def anomaly_session_analyze(sid: str, mode: str = Query(...), p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        m = _mode(mode)
        try:
            out = diag.anomaly.analyze_session(m, sid)
        except FileNotFoundError as e:
            raise HTTPException(404, {"code": "NOT_FOUND", "message": str(e)})
        except ValueError as e:
            raise HTTPException(400, {"code": "BAD_SESSION", "message": str(e)})
        audit(p, "anomaly_session_analyze", mode=m, session=sid, anomalies=len(out["anomalies"]))
        return out

    # ---------------------------------------------------------------- Page 3: Failure Prediction (passive forecasting)
    @r.get("/prediction/state")
    def pred_state(mode: str = Query(...), horizon_s: int = Query(60, ge=10, le=900), p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        return diag.prediction.state(_mode(mode), horizon_s=horizon_s)

    @r.post("/prediction/generate")
    def pred_generate(mode: str = Query(...), horizon_s: int = Query(60, ge=10, le=900), target: Optional[str] = Query(None, max_length=32), p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        m = _mode(mode)
        out = diag.prediction.generate(m, horizon_s=horizon_s, target=target)
        audit(p, "prediction_generated", mode=m, horizon_s=horizon_s, state=out["overall"]["state"], warnings=out["active_warnings_count"])
        return out

    @r.post("/prediction/what-if")
    def pred_what_if(body: WhatIfIn, mode: str = Query(...), p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        m = _mode(mode)
        out = diag.prediction.run_what_if(m, scenario_type=body.scenario_type, target_rpm=body.target_rpm, duty_delta_pct=body.duty_delta_pct, load_delta_a=body.load_delta_a, horizon_s=body.horizon_s)
        audit(p, "prediction_what_if", mode=m, scenario=body.scenario_type, horizon_s=body.horizon_s)
        return out

    @r.post("/prediction/sessions/{sid}/backtest")
    def pred_session_backtest(sid: str, mode: str = Query(...), horizon_s: int = Query(30, ge=10, le=120), p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        m = _mode(mode)
        try:
            out = diag.prediction.analyze_session(m, sid, horizon_s=horizon_s)
        except FileNotFoundError as e:
            raise HTTPException(404, {"code": "NOT_FOUND", "message": str(e)})
        except ValueError as e:
            raise HTTPException(400, {"code": "BAD_SESSION", "message": str(e)})
        audit(p, "prediction_session_backtest", mode=m, session=sid, evaluated=out["evaluated"])
        return out

    # ---------------------------------------------------------------- Page 4: Action Recommendations (passive decision intelligence)
    def _rec_http(exc: RecommendationError) -> HTTPException:
        return HTTPException(exc.status, {"code": exc.code, "message": exc.message})

    @r.get("/recommendations/state")
    def rec_state(mode: str = Query(...), incident: Optional[str] = Query(None, max_length=48), p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        try:
            return diag.recommendation.state(_mode(mode), incident_id=incident)
        except RecommendationError as e:
            raise _rec_http(e)

    @r.post("/recommendations/refresh")
    def rec_refresh(mode: str = Query(...), incident: Optional[str] = Query(None, max_length=48), p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        m = _mode(mode)
        try:
            out = diag.recommendation.refresh(m, incident_id=incident)
        except RecommendationError as e:
            raise _rec_http(e)
        audit(p, "recommendations_refreshed", mode=m, count=len(out["recommendations"]))
        return out

    @r.post("/recommendations/what-if")
    def rec_what_if(body: RecWhatIfIn, mode: str = Query(...), p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        m = _mode(mode)
        try:
            out = diag.recommendation.evaluate_what_if(
                m,
                scenario_type=body.scenario_type,
                target_rpm=body.target_rpm,
                duty_delta_pct=body.duty_delta_pct,
                load_delta_a=body.load_delta_a,
                horizon_s=body.horizon_s,
            )
        except RecommendationError as e:
            raise _rec_http(e)
        audit(p, "recommendation_what_if", mode=m, scenario=body.scenario_type, horizon_s=body.horizon_s)
        return out

    @r.get("/recommendations/interventions/history")
    def rec_history(
        mode: str = Query(...),
        category: str = Query("", max_length=48),
        status: str = Query("", max_length=48),
        q: str = Query("", max_length=80),
        limit: int = Query(80, ge=1, le=200),
        p: Principal = Depends(need(Role.VIEWER)),
    ) -> Dict[str, Any]:
        try:
            return diag.recommendation.history(_mode(mode), category=category, status=status, q=q, limit=limit)
        except RecommendationError as e:
            raise _rec_http(e)

    @r.post("/recommendations/interventions")
    def rec_intervention(body: InterventionIn, mode: str = Query(...), p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        m = _mode(mode)
        try:
            out = diag.recommendation.record_intervention(
                m,
                p.user,
                category=body.category,
                action_description=body.action_description,
                intended_result=body.intended_result,
                recommendation_id=body.recommendation_id,
                incident_id=body.incident_id,
                observations=body.observations,
                planned_only=body.planned_only,
                actual_intervention_at=body.actual_intervention_at,
                execution_state=body.execution_state,
                execution_provenance=body.execution_provenance,
                idempotency_key=body.idempotency_key,
                command_id=body.command_id,
            )
        except RecommendationError as e:
            raise _rec_http(e)
        audit(p, "intervention_recorded", mode=m, intervention_id=out["intervention"]["intervention_id"], category=body.category)
        return out

    @r.post("/recommendations/interventions/apply-simulation")
    def rec_apply_simulation(body: SimApplyIn, mode: str = Query(...), p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        m = _mode(mode)
        if m != "SIMULATION":
            raise HTTPException(403, {"code": "PHYSICAL_SIM_EXEC_FORBIDDEN", "message": "apply-simulation is restricted to SIMULATION mode; physical commands use /device/commands."})
        try:
            out = diag.recommendation.apply_simulation_action(
                m,
                p.user,
                action=body.action,
                params=body.params,
                recommendation_id=body.recommendation_id,
                incident_id=body.incident_id,
                observations=body.observations,
            )
        except RecommendationError as e:
            raise _rec_http(e)
        audit(p, "simulation_intervention_applied", mode=m, action=body.action, intervention_id=(out.get("intervention") or {}).get("intervention_id"))
        return out

    @r.get("/recommendations/handover/{int_id}")
    def rec_handover(int_id: str, mode: str = Query(...), p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        try:
            return diag.recommendation.get_handover_contract(_mode(mode), int_id)
        except RecommendationError as e:
            raise _rec_http(e)

    @r.get("/recommendations/{rec_id}")
    def rec_get(rec_id: str, mode: str = Query(...), p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        try:
            return diag.recommendation.get_recommendation(_mode(mode), rec_id)
        except RecommendationError as e:
            raise _rec_http(e)

    @r.post("/recommendations/{rec_id}/decide")
    def rec_decide(rec_id: str, body: DecideIn, mode: str = Query(...), p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        m = _mode(mode)
        try:
            out = diag.recommendation.decide_recommendation(
                m,
                rec_id,
                body.action,
                p.user,
                reason=body.reason,
                observations=body.observations,
                idempotency_key=body.idempotency_key,
            )
        except RecommendationError as e:
            raise _rec_http(e)
        audit(p, "recommendation_decision", mode=m, rec_id=rec_id, action=body.action)
        return out

    # ---------------------------------------------------------------- Page 5: Diagnostic Investigation (passive root-cause reasoning + sim experiments)
    def _inv_http(exc: InvestigationError) -> HTTPException:
        return HTTPException(exc.status, {"code": exc.code, "message": exc.message})

    @r.get("/investigation/state")
    def inv_state(mode: str = Query(...), incident: Optional[str] = Query(None, max_length=48), p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        try:
            return diag.investigation.state(_mode(mode), incident_id=incident)
        except InvestigationError as e:
            raise _inv_http(e)

    @r.post("/investigation/run")
    def inv_run(body: InvestigateIn, mode: str = Query(...), p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        m = _mode(mode)
        try:
            out = diag.investigation.refresh(m, incident_id=body.incident_id, method=body.method, objective=body.objective)
        except InvestigationError as e:
            raise _inv_http(e)
        audit(p, "investigation_run", mode=m, method=body.method or "auto", hypotheses=len(out["hypotheses"]))
        return out

    @r.post("/investigation/hypotheses/{hid}/select")
    def inv_select_hyp(hid: str, mode: str = Query(...), p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        try:
            return diag.investigation.select_hypothesis(_mode(mode), hid)
        except InvestigationError as e:
            raise _inv_http(e)

    @r.post("/investigation/hypotheses/{hid}/confirm")
    def inv_confirm_hyp(hid: str, body: ConfirmHypothesisIn, mode: str = Query(...), p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        m = _mode(mode)
        try:
            out = diag.investigation.confirm_hypothesis(m, hid, p.user, verification_source=body.verification_source, evidence_ref=body.evidence_ref, notes=body.notes)
        except InvestigationError as e:
            raise _inv_http(e)
        audit(p, "hypothesis_confirmed", mode=m, hypothesis_id=hid, source=body.verification_source)
        return out

    @r.get("/investigation/similar")
    def inv_similar(mode: str = Query(...), incident: Optional[str] = Query(None, max_length=48), p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        try:
            return diag.investigation.similar_cases(_mode(mode), target_incident_id=incident)
        except InvestigationError as e:
            raise _inv_http(e)

    @r.post("/investigation/observations")
    def inv_record_observation(body: ObservationIn, mode: str = Query(...), p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        m = _mode(mode)
        try:
            out = diag.investigation.record_observation(
                m,
                p.user,
                category=body.category,
                observation=body.observation,
                target_hypothesis_id=body.target_hypothesis_id,
                incident_id=body.incident_id,
                idempotency_key=body.idempotency_key,
            )
        except InvestigationError as e:
            raise _inv_http(e)
        audit(p, "investigation_observation", mode=m, observation_id=out["observation"]["observation_id"], category=body.category)
        return out

    @r.post("/investigation/experiments")
    def inv_run_experiment(body: InvExperimentIn, mode: str = Query(...), p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        m = _mode(mode)
        try:
            out = diag.investigation.run_simulation_experiment(m, p.user, pattern=body.pattern, budget=body.budget, steps=body.steps, stop_when_confident=body.stop_when_confident)
        except InvestigationError as e:
            raise _inv_http(e)
        audit(p, "investigation_experiment", mode=m, pattern=body.pattern, status=out["experiment"]["status"])
        return out

    @r.get("/investigation/history")
    def inv_history(mode: str = Query(...), q: str = Query("", max_length=80), status: str = Query("", max_length=32), limit: int = Query(50, ge=1, le=200), p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        try:
            return diag.investigation.history(_mode(mode), q=q, status=status, limit=limit)
        except InvestigationError as e:
            raise _inv_http(e)

    @r.get("/investigation/report")
    def inv_report(mode: str = Query(...), p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        try:
            return diag.investigation.report_bundle(_mode(mode))
        except InvestigationError as e:
            raise _inv_http(e)

    @r.get("/investigation/handover")
    def inv_handover(
        mode: str = Query(...),
        intervention_id: Optional[str] = Query(None, max_length=48),
        snapshot_id: Optional[str] = Query(None, max_length=48),
        freeze: bool = Query(False),
        p: Principal = Depends(need(Role.VIEWER)),
    ) -> Dict[str, Any]:
        try:
            return diag.investigation.page6_handover(_mode(mode), intervention_id=intervention_id, snapshot_id=snapshot_id, freeze=freeze)
        except InvestigationError as e:
            raise _inv_http(e)

    # ---------------- Page 6 — Recovery Verification ----------------
    def _rec6_http(e: RecoveryError) -> HTTPException:
        return HTTPException(e.status, {"error": e.code, "message": e.message})

    @r.get("/recovery/state")
    def rec6_state(
        mode: str = Query(...),
        incident: Optional[str] = Query(None, max_length=48),
        intervention_id: Optional[str] = Query(None, max_length=48),
        p: Principal = Depends(need(Role.VIEWER)),
    ) -> Dict[str, Any]:
        try:
            return diag.recovery.evaluate(_mode(mode), intervention_id=intervention_id, incident_id=incident, force=False)
        except RecoveryError as e:
            raise _rec6_http(e)

    @r.post("/recovery/verify")
    def rec6_verify(body: Optional[VerifyRecoveryIn] = None, mode: str = Query(...), p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        m = _mode(mode)
        b = body or VerifyRecoveryIn()
        try:
            out = diag.recovery.verify_manual(
                m, p.user,
                intervention_id=b.intervention_id,
                incident_id=b.incident_id,
                window_start_t=b.window_start_t,
                window_end_t=b.window_end_t,
                custom_label=b.custom_label,
                idempotency_key=b.idempotency_key,
            )
        except RecoveryError as e:
            raise _rec6_http(e)
        audit(p, "recovery_verified", mode=m, verdict=(out.get("overall") or {}).get("verdict"), intervention_id=out.get("selected_intervention_id"))
        return out

    @r.post("/recovery/records/{rid}/reevaluate")
    def rec6_reevaluate(rid: str, body: Optional[ReevaluateIn] = None, mode: str = Query(...), p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        m = _mode(mode)
        b = body or ReevaluateIn()
        try:
            out = diag.recovery.reevaluate_record(m, rid, p.user, note=b.note)
        except RecoveryError as e:
            raise _rec6_http(e)
        audit(p, "recovery_reevaluated", mode=m, recovery_id=rid)
        return out

    @r.get("/recovery/history")
    def rec6_history(
        mode: str = Query(...),
        verdict: str = Query("", max_length=32),
        incident_id: str = Query("", max_length=48),
        q: str = Query("", max_length=80),
        limit: int = Query(60, ge=1, le=200),
        p: Principal = Depends(need(Role.VIEWER)),
    ) -> Dict[str, Any]:
        try:
            return diag.recovery.history(_mode(mode), verdict=verdict, incident_id=incident_id, q=q, limit=limit)
        except RecoveryError as e:
            raise _rec6_http(e)

    @r.get("/recovery/records/{rid}")
    def rec6_record(rid: str, mode: str = Query(...), p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        try:
            return diag.recovery.get_record(_mode(mode), rid)
        except RecoveryError as e:
            raise _rec6_http(e)

    @r.get("/recovery/report")
    def rec6_report(
        response: Response,
        mode: str = Query(...),
        recovery_id: Optional[str] = Query(None, max_length=48),
        format: str = Query("json", pattern="^(json|csv|pdf)$"),
        p: Principal = Depends(need(Role.VIEWER)),
    ) -> Dict[str, Any]:
        try:
            return _report_headers(response, format, diag.recovery.export_report(_mode(mode), recovery_id=recovery_id, fmt=format))
        except RecoveryError as e:
            raise _rec6_http(e)

    @r.get("/recovery/handover")
    def rec6_handover(
        mode: str = Query(...),
        recovery_id: Optional[str] = Query(None, max_length=48),
        p: Principal = Depends(need(Role.VIEWER)),
    ) -> Dict[str, Any]:
        try:
            return diag.recovery.page7_handover(_mode(mode), recovery_id=recovery_id)
        except RecoveryError as e:
            raise _rec6_http(e)

    # ---------------- Page 7 — Continuous Intelligence (never writes to the device) ----------------
    def _p7_http(e: LearningError) -> HTTPException:
        return HTTPException(e.status, {"error": e.code, "message": e.message})

    def _p7(fn: Callable[[], Dict[str, Any]]) -> Dict[str, Any]:
        try:
            return fn()
        except LearningError as e:
            raise _p7_http(e)

    cont = diag.continuous

    @r.get("/continuous/state")
    def p7_state(mode: str = Query(...), p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        return _p7(lambda: cont.state(_mode(mode)))

    @r.post("/continuous/learn")
    def p7_learn(body: Optional[LearnIn] = None, mode: str = Query(...), p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        m = _mode(mode)
        b = body or LearnIn()
        out = _p7(lambda: cont.learn_from_results(m, p.user, seed=b.seed, incident_id=b.incident_id))
        audit(p, "continuous_learn", mode=m, status=(out.get("assessment") or {}).get("status"))
        return out

    @r.post("/continuous/datasets")
    def p7_dataset(body: Optional[DatasetIn] = None, mode: str = Query(...), p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        m = _mode(mode)
        b = body or DatasetIn()
        out = _p7(lambda: cont.build_dataset(m, p.user, task=b.task, seed=b.seed))
        audit(p, "continuous_dataset", mode=m, dataset=out.get("id"), status=out.get("status"))
        return out

    @r.post("/continuous/training")
    def p7_train(body: Optional[TrainIn] = None, mode: str = Query(...), p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        m = _mode(mode)
        b = body or TrainIn()
        out = _p7(lambda: cont.start_training(m, p.user, dataset_id=b.dataset_id, seed=b.seed))
        audit(p, "continuous_training", mode=m, job=out.get("id"), status=out.get("status"))
        return out

    @r.get("/continuous/jobs/{jid}")
    def p7_job(jid: str, mode: str = Query(...), p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        return _p7(lambda: cont.get_job(_mode(mode), jid))

    @r.post("/continuous/jobs/{jid}/cancel")
    def p7_cancel(jid: str, mode: str = Query(...), p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        m = _mode(mode)
        out = _p7(lambda: cont.cancel_job(m, jid, p.user))
        audit(p, "continuous_cancel", mode=m, job=jid)
        return out

    @r.get("/continuous/models/{mid}")
    def p7_model(mid: str, mode: str = Query(...), p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        return _p7(lambda: cont.get_model(_mode(mode), mid))

    @r.post("/continuous/models/{mid}/compare")
    def p7_compare(mid: str, mode: str = Query(...), p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        m = _mode(mode)
        out = _p7(lambda: cont.compare(m, mid, p.user))
        audit(p, "continuous_compare", mode=m, model=mid, verdict=out.get("verdict"))
        return out

    @r.post("/continuous/models/{mid}/shadow")
    def p7_shadow(mid: str, mode: str = Query(...), p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        m = _mode(mode)
        out = _p7(lambda: cont.shadow_evaluate(m, mid, p.user))
        audit(p, "continuous_shadow", mode=m, model=mid)
        return out

    @r.post("/continuous/models/{mid}/activate")
    def p7_activate(mid: str, body: Optional[ModelActionIn] = None, mode: str = Query(...), p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        m = _mode(mode)
        out = _p7(lambda: cont.activate(m, mid, p.user, (body or ModelActionIn()).reason))
        audit(p, "continuous_activate", mode=m, model=mid)
        return out

    @r.post("/continuous/models/{mid}/reject")
    def p7_reject(mid: str, body: Optional[ModelActionIn] = None, mode: str = Query(...), p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        m = _mode(mode)
        out = _p7(lambda: cont.reject(m, mid, p.user, (body or ModelActionIn()).reason))
        audit(p, "continuous_reject", mode=m, model=mid)
        return out

    @r.post("/continuous/rollback")
    def p7_rollback(body: Optional[ModelActionIn] = None, mode: str = Query(...), p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        m = _mode(mode)
        out = _p7(lambda: cont.rollback(m, p.user, (body or ModelActionIn()).reason))
        audit(p, "continuous_rollback", mode=m)
        return out

    @r.post("/continuous/knowledge/{kid}/revoke")
    def p7_knowledge_revoke(kid: str, body: Optional[ModelActionIn] = None, mode: str = Query(...), p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        m = _mode(mode)
        out = _p7(lambda: cont.revoke_knowledge(m, kid, p.user, (body or ModelActionIn()).reason))
        audit(p, "continuous_knowledge_revoke", mode=m, entry=kid)
        return out

    @r.post("/continuous/knowledge")
    def p7_knowledge(body: KnowledgeIn, mode: str = Query(...), p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        m = _mode(mode)
        out = _p7(lambda: cont.publish_knowledge(m, p.user, body.kind, body.ref))
        audit(p, "continuous_knowledge", mode=m, entry=out.get("id"))
        return out

    # ---------------- Page 8 — Performance Evaluation (isolated; never touches active models, recordings or the device) ----------------
    bench = diag.benchmark

    def _p8(fn: Callable[[], Dict[str, Any]]) -> Dict[str, Any]:
        try:
            return fn()
        except BenchmarkError as e:
            raise HTTPException(e.status, {"error": e.code, "message": e.message})

    @r.get("/evaluation/state")
    def p8_state(mode: str = Query(...), p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        return _p8(lambda: bench.state(_mode(mode)))

    @r.get("/evaluation/applied")
    def p8_applied(p: Principal = Depends(need(Role.VIEWER))) -> Optional[Dict[str, Any]]:
        """Phase 2 applied-intelligence benchmark results (SIMULATION ONLY, read-only): the file TORQVA_P2_APPLIED_RESULTS names, else the committed
        evidence copy docs/reports/ai-intelligence-v2/evidence/applied_results.json. null when neither exists; a file of another schema is refused."""
        import os
        from pathlib import Path
        env = os.environ.get("TORQVA_P2_APPLIED_RESULTS")
        f = Path(env) if env else Path(__file__).resolve().parents[3] / "docs" / "reports" / "ai-intelligence-v2" / "evidence" / "applied_results.json"
        if not f.is_file():
            return None
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise HTTPException(500, {"code": "BAD_RESULTS_FILE", "message": without_paths(f"applied results file is not readable JSON: {e}")})
        if not (isinstance(data, dict) and str(data.get("schema", "")).startswith("torqva.p2.applied.results/")):
            raise HTTPException(500, {"code": "BAD_RESULTS_FILE", "message": "applied results file has an unexpected schema"})
        return data

    @r.post("/evaluation/runs")
    def p8_start(body: Optional[BenchmarkIn] = None, mode: str = Query(...), p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        m = _mode(mode)
        b = body or BenchmarkIn()
        out = _p8(lambda: bench.start(m, p.user, suite_ids=b.suites, seed=b.seed))
        audit(p, "evaluation_run", mode=m, run=out.get("id"))
        return out

    @r.get("/evaluation/runs/{rid}")
    def p8_run(rid: str, mode: str = Query(...), p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        return _p8(lambda: bench.get_run(rid, _mode(mode)))

    @r.post("/evaluation/runs/{rid}/cancel")
    def p8_cancel(rid: str, mode: str = Query(...), p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        m = _mode(mode)
        out = _p8(lambda: bench.cancel(rid, p.user, m))
        audit(p, "evaluation_cancel", mode=m, run=rid)
        return out

    @r.get("/evaluation/runs/{rid}/report")
    def p8_report(response: Response, rid: str, mode: str = Query(...), format: str = Query("json", pattern="^(json|csv|pdf)$"), p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        return _report_headers(response, format, _p8(lambda: bench.export(rid, format, _mode(mode))))

    @r.get("/continuous/report")
    def p7_report(response: Response, mode: str = Query(...), format: str = Query("json", pattern="^(json|pdf)$"), p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        return _report_headers(response, format, _p7(lambda: cont.export_report(_mode(mode), format)))
