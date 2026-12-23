"""TORQVA Dataset & Recording Workspace FastAPI Router.

Exports `create_recording_router(service, recorder, auth, audit_fn) -> APIRouter`
mounted under `/api/torqva`. Enforces bearer-token RBAC and records privileged
actions via `audit_fn`. Never mutates existing session files on disk.
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel, Field

from torqva.access import security_log
from torqva.access.auth import Principal, TokenAuth
from torqva.analysis.report import generate_html_report
from torqva.models.schemas import Role
from torqva.telemetry.recording_workspace import MAX_IMPORT_ZIP_BYTES, validate_session_id


class AnnotateIn(BaseModel):
    notes: Optional[str] = Field(default=None, max_length=4000)
    tags: Optional[List[str]] = Field(default=None, max_length=24)
    experiment_template: Optional[str] = Field(default=None, max_length=64)
    experiment_params: Optional[Dict[str, Any]] = Field(default=None)
    fault_label: Optional[str] = Field(default=None, max_length=80)
    severity_label: Optional[str] = Field(default=None, max_length=40)
    suitability_notes: Optional[str] = Field(default=None, max_length=1000)


class CompareIn(BaseModel):
    session_ids: List[str] = Field(min_length=2, max_length=4)
    max_points: int = Field(default=180, ge=20, le=500)


class ImportJsonIn(BaseModel):
    name: str = Field(default="imported_dataset", max_length=100)
    mode: str = Field(default="PHYSICAL", max_length=24)
    notes: str = Field(default="", max_length=4000)
    readings_csv: str = Field(..., min_length=5, max_length=20_000_000)
    events_csv: Optional[str] = Field(default=None, max_length=5_000_000)
    tags: Optional[List[str]] = Field(default=None, max_length=24)
    experiment_template: Optional[str] = Field(default=None, max_length=64)


def create_recording_router(
    service: Any,
    recorder: Any,
    auth: TokenAuth,
    audit_fn: Optional[Callable[..., None]] = None,
) -> APIRouter:
    """Create the FastAPI APIRouter for dataset & recording workspace endpoints."""
    r = APIRouter(prefix="/api/torqva", tags=["torqva-recording"])

    def principal(authorization: Optional[str] = Header(default=None)) -> Principal:
        if not auth.configured:
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "authentication is not configured; TORQVA API is disabled",
            )
        token = (
            authorization[7:].strip()
            if authorization and authorization.lower().startswith("bearer ")
            else None
        )
        p = auth.authenticate(token)
        if p is None:
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED,
                "invalid or missing bearer token",
                headers={"WWW-Authenticate": "Bearer"},
            )
        return p

    def need(role: Role):
        def dep(p: Principal = Depends(principal)) -> Principal:
            if not p.at_least(role):
                if service is not None and getattr(service, "store", None) is not None:
                    service.store.audit("denied", p.user, {"needed": role.value, "had": p.role.value})
                raise HTTPException(status.HTTP_403_FORBIDDEN, f"requires role {role.value}")
            return p

        return dep

    def audit(p: Principal, kind: str, **detail: Any) -> None:
        if audit_fn is not None:
            audit_fn(p, kind, **detail)
        elif service is not None and getattr(service, "store", None) is not None:
            service.store.audit(kind, p.user, {"role": p.role.value, **detail})

    def _ws():
        return recorder.workspace()

    @r.get("/recording/status")
    def get_recording_status(p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        return recorder.get_status()

    def _start(mode: Optional[str]) -> str:
        config = None
        if str(mode or "").upper() == "PHYSICAL" and getattr(service, "bridge", None) is not None:
            try:                                  # firmware/config/calibration context so an operator-started physical recording can qualify later
                from torqva.telemetry.recording import device_config_snapshot
                config = device_config_snapshot(service.bridge.snapshot())
            except Exception:                     # noqa: BLE001 - starting a recording never fails because context could not be read
                config = None
        return recorder.start_session(mode or "MANUAL", config=config, trigger="operator_manual")

    @r.post("/recording/start")
    async def start_recording(
        request: Request,
        mode: Optional[str] = "MANUAL",
        p: Principal = Depends(need(Role.OPERATOR)),
    ) -> Dict[str, Any]:
        body: Dict[str, Any] = {}
        if "application/json" in (request.headers.get("content-type") or "").lower():
            try:
                parsed = await request.json()
                if isinstance(parsed, dict):
                    body = parsed
            except Exception:
                body = {}
        try:                                      # in a worker thread: a start first finalizes the previous recording (disk work), which must not stall every other request
            sid = await run_in_threadpool(_start, mode)
        except OSError as exc:
            raise HTTPException(507, f"the recording could not be started: {exc}")
        if any(k in body for k in ("notes", "tags", "experiment_template", "experiment_params", "fault_label", "severity_label")):
            try:
                _ws().annotate_session(sid, body, operator=p.user)
            except ValueError:
                pass
            except OSError as exc:                       # the recording runs; only its notes are missing, and the operator is told
                audit(p, "recording_started", session_id=sid)
                return {"ok": True, "session_id": sid, "warning": f"the recording is running, but its notes were not kept: {exc}"}
        audit(p, "recording_started", session_id=sid)
        return {"ok": True, "session_id": sid}

    @r.post("/recording/stop")
    def stop_recording(p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        res = recorder.stop_session()
        audit(p, "recording_stopped", session_id=(res or {}).get("session_id"))
        return {"ok": True, "session": res}

    @r.get("/recording/templates")
    def get_recording_templates(p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        return {"templates": _ws().get_templates()}

    @r.get("/recording/workspace")
    def get_recording_workspace(
        q: str = Query(default="", max_length=200),
        mode: str = Query(default="", max_length=32),
        classification: str = Query(default="", max_length=48),
        origin: str = Query(default="", max_length=48),
        fault: str = Query(default="", max_length=80),
        tag: str = Query(default="", max_length=48),
        template: str = Query(default="", max_length=64),
        has_audio: Optional[bool] = Query(default=None),
        has_vib: Optional[bool] = Query(default=None),
        has_rfid: Optional[bool] = Query(default=None),
        incomplete: Optional[bool] = Query(default=None),
        quality_min: Optional[float] = Query(default=None, ge=0.0, le=100.0),
        sort_by: str = Query(default="started_at_unix", max_length=32),
        sort_dir: str = Query(default="desc", max_length=8),
        page: int = Query(default=1, ge=1, le=10000),
        page_size: int = Query(default=25, ge=1, le=100),
        p: Principal = Depends(need(Role.VIEWER)),
    ) -> Dict[str, Any]:
        return _ws().query_workspace(
            q=q,
            mode=mode,
            classification=classification,
            origin=origin,
            fault=fault,
            tag=tag,
            template=template,
            has_audio=has_audio,
            has_vib=has_vib,
            has_rfid=has_rfid,
            incomplete=incomplete,
            quality_min=quality_min,
            sort_by=sort_by,
            sort_dir=sort_dir,
            page=page,
            page_size=page_size,
        )

    @r.get("/recording/sessions")
    def list_recording_sessions(
        limit: Optional[int] = Query(default=None, ge=1, le=2000),
        offset: int = Query(default=0, ge=0, le=100000),
        q: str = Query(default="", max_length=200),
        mode: str = Query(default="", max_length=32),
        classification: str = Query(default="", max_length=48),
        p: Principal = Depends(need(Role.VIEWER)),
    ) -> List[Dict[str, Any]]:
        sessions = _ws().list_indexed_sessions()
        if q or mode or classification:
            res = _ws().query_workspace(
                q=q,
                mode=mode,
                classification=classification,
                page=1,
                page_size=max(len(sessions), 1),
            )
            sessions = res["sessions"]
        if offset:
            sessions = sessions[offset:]
        if limit is not None:
            sessions = sessions[:limit]
        return sessions

    @r.get("/recording/sessions/{sid}")
    def get_recording_session(sid: str, p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        if not validate_session_id(sid):
            raise HTTPException(400, "Invalid session id")
        meta = recorder.get_session_meta(sid)
        if not meta:
            raise HTTPException(404, f"Session {sid} not found")
        enriched = next((s for s in _ws().list_indexed_sessions() if s["session_id"] == sid), None)
        if enriched:
            return {**meta, **enriched}
        return meta

    @r.get("/recording/sessions/{sid}/rows")
    def get_recording_session_rows(
        sid: str,
        max_points: int = 600,
        p: Principal = Depends(need(Role.VIEWER)),
    ) -> Dict[str, Any]:
        data = recorder.get_session_rows(sid, max_points)
        if data is None:
            raise HTTPException(404, f"Session {sid} not found")
        return data

    @r.get("/recording/sessions/{sid}/summary")
    def get_recording_session_summary(sid: str, p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        if recorder.resolve_session_dir(sid) is None:
            raise HTTPException(404, f"Session {sid} not found")
        return recorder.get_session_summary(sid)

    @r.get("/recording/summary")
    def get_active_summary(p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        return recorder.get_session_summary()

    @r.get("/recording/sessions/{sid}/quality")
    def get_recording_session_quality(sid: str, p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        if not validate_session_id(sid):
            raise HTTPException(400, "Invalid session id")
        q = _ws().get_session_quality(sid)
        if q is None:
            raise HTTPException(404, f"Session {sid} not found")
        return q

    @r.post("/recording/sessions/{sid}/annotate")
    def annotate_recording_session(
        sid: str,
        body: AnnotateIn,
        p: Principal = Depends(need(Role.OPERATOR)),
    ) -> Dict[str, Any]:
        if not validate_session_id(sid):
            raise HTTPException(400, "Invalid session id")
        try:
            res = _ws().annotate_session(sid, body.model_dump(exclude_unset=True), operator=p.user)
        except FileNotFoundError:
            raise HTTPException(404, f"Session {sid} not found")
        except ValueError as ve:
            raise HTTPException(422, str(ve))
        except OSError as exc:
            raise HTTPException(507, str(exc))
        audit(p, "recording_annotated", session_id=sid)
        return res

    @r.post("/recording/sessions/{sid}/recover")
    def recover_recording_session(
        sid: str,
        p: Principal = Depends(need(Role.OPERATOR)),
    ) -> Dict[str, Any]:
        if not validate_session_id(sid):
            raise HTTPException(400, "Invalid session id")
        try:
            res = _ws().recover_session(sid, operator=p.user)
        except FileNotFoundError:
            raise HTTPException(404, f"Session {sid} not found")
        except OSError as exc:
            raise HTTPException(507, str(exc))
        audit(
            p,
            "recording_recovered_nondestructive",
            session_id=sid,
            recovered_sample_count=res["recovery"]["recovered_sample_count"],
        )
        return res

    @r.post("/recording/compare")
    def compare_recording_sessions(
        body: CompareIn,
        p: Principal = Depends(need(Role.VIEWER)),
    ) -> Dict[str, Any]:
        for sid in body.session_ids:
            if not validate_session_id(sid):
                raise HTTPException(400, f"Invalid session id: {sid}")
        try:
            return _ws().compare_sessions(body.session_ids, max_points=body.max_points)
        except FileNotFoundError as fnf:
            raise HTTPException(404, str(fnf))
        except ValueError as ve:
            raise HTTPException(422, str(ve))

    @r.post("/recording/import")
    async def import_recording_dataset(
        request: Request,
        p: Principal = Depends(need(Role.OPERATOR)),
    ) -> Dict[str, Any]:
        ctype = (request.headers.get("content-type") or "").lower()
        try:
            if "multipart/form-data" in ctype:
                form = await request.form()
                upload = form.get("file")
                if upload is None or not hasattr(upload, "read"):
                    raise HTTPException(422, "Missing uploaded file field 'file'")
                raw = await upload.read(MAX_IMPORT_ZIP_BYTES + 1)
                if len(raw) > MAX_IMPORT_ZIP_BYTES:
                    raise HTTPException(413, "Uploaded archive exceeds 25 MB limit")
                tags_raw = str(form.get("tags") or "")
                tags = [t.strip() for t in tags_raw.split(",") if t.strip()] if tags_raw else None
                res = await run_in_threadpool(                  # unzipping, validating and writing up to 25 MB must not stall the event loop (live updates, STOP over the socket)
                    _ws().import_upload,
                    raw,
                    getattr(upload, "filename", "upload.zip") or "upload.zip",
                    name=str(form.get("name") or ""),
                    mode=str(form.get("mode") or "PHYSICAL"),
                    notes=str(form.get("notes") or ""),
                    tags=tags,
                    experiment_template=(str(form.get("experiment_template") or "") or None),
                    operator=p.user,
                )
            else:
                try:
                    raw_json = await request.json()
                except Exception as exc:
                    raise HTTPException(400, f"Invalid JSON payload: {exc}") from exc
                parsed = ImportJsonIn.model_validate(raw_json)
                res = await run_in_threadpool(_ws().import_json_payload, parsed.model_dump(), operator=p.user)
        except HTTPException as he:
            if he.status_code == 413:
                security_log.note("file_refused", p.user, reason="import_too_large")
            raise
        except ValueError as ve:
            security_log.note("file_refused", p.user, reason="import_invalid")
            raise HTTPException(422, str(ve))

        audit(p, "recording_dataset_imported", session_id=res["session_id"])
        return res

    @r.get("/recording/sessions/{sid}/export")
    def export_recording_session(
        sid: str,
        format: str = Query(default="zip", pattern=r"^(zip|csv|json)$"),
        p: Principal = Depends(need(Role.VIEWER)),
    ):
        if not validate_session_id(sid):
            raise HTTPException(400, "Invalid session id")
        if format == "csv":
            gen = recorder.stream_session_csv(sid)
            if gen is None:
                raise HTTPException(404, f"Session {sid} CSV not found")
            return StreamingResponse(
                gen,
                media_type="text/csv; charset=utf-8",
                headers={"Content-Disposition": f'attachment; filename="torqva_session_{sid}_readings.csv"'},
            )
        if format == "json":
            gen = _ws().stream_session_json(sid)
            if gen is None:
                raise HTTPException(404, f"Session {sid} not found")
            return StreamingResponse(
                gen,
                media_type="application/json",
                headers={"Content-Disposition": f'attachment; filename="torqva_session_{sid}.json"'},
            )
        gen = recorder.stream_session_zip(sid)
        if gen is None:
            raise HTTPException(404, f"Session {sid} export failed")
        return StreamingResponse(
            gen,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="torqva_session_{sid}.zip"'},
        )

    @r.get("/recording/sessions/{sid}/report", response_class=HTMLResponse)
    def get_recording_session_report(sid: str, p: Principal = Depends(need(Role.VIEWER))):
        if not validate_session_id(sid):
            raise HTTPException(400, "Invalid session id")
        session_dir = recorder.resolve_session_dir(sid)
        if session_dir is None:
            raise HTTPException(404, f"Session {sid} not found")
        try:
            html = generate_html_report(sid, base_dir=session_dir.parent)
            if html is None:
                raise HTTPException(404, f"Session {sid} not found")
            return HTMLResponse(content=html)
        except HTTPException:
            raise
        except FileNotFoundError:
            raise HTTPException(404, f"Session {sid} not found")
        except Exception as e:
            raise HTTPException(500, f"Error generating report: {e}")

    return r
