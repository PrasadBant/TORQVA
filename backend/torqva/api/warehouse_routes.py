"""HTTP access to the data platform, below /api/torqva/warehouse. Reading needs a viewer, running a job an operator, removing a source an admin.

Nothing here can reach the motor, the firmware, a learned model or a recording: jobs read recordings and write only below the warehouse folder, and queries are read-only (analytics.py).
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from torqva.access import security_log
from torqva.access.auth import Principal, TokenAuth
from torqva.models.schemas import Role
from torqva.simulation.jobs import WAREHOUSE_KINDS
from torqva.warehouse.catalog import WriterBusy
from torqva.warehouse.store import DamagedFile

_SOURCE = re.compile(r"^(rec|sim|eval):[A-Za-z0-9_.-]{1,120}$")


class JobIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["update", "reprocess"] = "update"
    sources: Optional[List[str]] = Field(default=None, max_length=2000)


class DatasetIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(max_length=48)
    kind: str = Field(default="telemetry", max_length=20)
    sources: List[str] = Field(min_length=1, max_length=2000)
    format: str = Field(default="parquet", max_length=10)
    split: Optional[Dict[str, Any]] = None
    description: str = Field(default="", max_length=500)


class QueryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sql: str = Field(min_length=1, max_length=10_000)
    limit: int = Field(default=1000, ge=1, le=5000)
    include_excluded: bool = False


class LiveIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    on: bool


def create_warehouse_router(service: Any, auth: TokenAuth) -> APIRouter:
    r = APIRouter(prefix="/api/torqva/warehouse", tags=["torqva-warehouse"])

    def principal(authorization: Optional[str] = Header(default=None)) -> Principal:
        if not auth.configured:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "authentication is not configured; TORQVA API is disabled")
        p = auth.authenticate(authorization[7:].strip() if authorization and authorization.lower().startswith("bearer ") else None)
        if p is None:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid or missing bearer token", headers={"WWW-Authenticate": "Bearer"})
        return p

    def need(role: Role):
        def dep(p: Principal = Depends(principal)) -> Principal:
            if not p.at_least(role):
                service.store.audit("denied", p.user, {"needed": role.value, "had": p.role.value})
                raise HTTPException(status.HTTP_403_FORBIDDEN, f"requires role {role.value}")
            return p
        return dep

    def audit(p: Principal, kind: str, **detail: Any) -> None:
        service.store.audit(kind, p.user, {"role": p.role.value, **detail})

    def known(sid: str) -> str:
        if not _SOURCE.match(sid):
            raise HTTPException(422, "invalid source id")
        return sid

    def submit(p: Principal, kind: str, spec: Dict[str, Any]) -> Dict[str, Any]:
        try:
            return {"job_id": service.submit_warehouse_job(kind, spec, p.user)}
        except ValueError as e:                                        # a wrong specification or a full queue
            raise HTTPException(422, str(e)) from e

    wh = service.warehouse

    @r.get("/overview")
    def warehouse_overview(p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        return wh.overview()

    @r.get("/sources")
    def warehouse_sources(p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        return {"sources": wh.sources()}

    @r.get("/sources/{sid}/quality")
    def warehouse_quality(sid: str, p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        try:
            return wh.quality(known(sid))
        except KeyError as e:
            raise HTTPException(404, f"no quality result for {sid}") from e

    @r.get("/sources/{sid}/lineage")
    def warehouse_lineage(sid: str, p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        try:
            return wh.lineage(known(sid))
        except KeyError as e:
            raise HTTPException(404, f"not in the warehouse: {sid}") from e

    @r.post("/sources/{sid}/forget")
    def warehouse_forget(sid: str, p: Principal = Depends(need(Role.ADMIN))) -> Dict[str, Any]:
        """Remove the rows of one source from the warehouse. The recording itself is not touched and can be ingested again."""
        try:
            out = wh.forget(known(sid), p.user)
        except KeyError as e:
            raise HTTPException(404, f"not in the warehouse: {sid}") from e
        except (WriterBusy, DamagedFile) as e:
            raise HTTPException(409, str(e)) from e
        audit(p, "warehouse_forget", source=sid)
        return out

    @r.get("/schemas")
    def warehouse_schemas(p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        return wh.schemas()

    @r.get("/tables")
    def warehouse_tables(p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        return wh.tables()

    @r.get("/runs/{run_id}")
    def warehouse_run(run_id: str, p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        out = wh.pipe.catalog.run(run_id) if wh.exists else None
        if out is None:
            raise HTTPException(404, f"no run {run_id}")
        return out

    @r.get("/runs")
    def warehouse_runs(limit: int = 50, p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        return {"runs": wh.pipe.catalog.runs(max(1, min(limit, 200))) if wh.exists else []}

    @r.post("/query")
    def warehouse_query(body: QueryIn, p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        from torqva.warehouse.analytics import QueryBusy, QueryRefused
        if not wh.exists:
            raise HTTPException(409, "the warehouse is empty; run the pipeline first")
        try:
            return wh.analytics.query(body.sql, limit=body.limit, include_excluded=body.include_excluded)
        except QueryRefused as e:
            if e.reason:
                security_log.note("query_refused", p.user, reason=e.reason)
            raise HTTPException(422, str(e)) from e
        except QueryBusy as e:
            raise HTTPException(429, str(e)) from e

    # ---------------------------------------------------------------- jobs
    @r.post("/jobs")
    def warehouse_job(body: JobIn, p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        out = submit(p, "warehouse", {"action": body.action, "sources": [known(s) for s in body.sources] if body.sources is not None else None})
        audit(p, "warehouse_job", job=out["job_id"], action=body.action, sources=len(body.sources) if body.sources is not None else "all")
        return out

    @r.get("/jobs")
    def warehouse_jobs(p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        return {"jobs": [j for j in service.jobs.list() if j["kind"] in WAREHOUSE_KINDS]}

    @r.post("/jobs/{jid}/cancel")
    def warehouse_job_cancel(jid: str, p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        j = service.jobs.get(jid)
        if j is None or j["kind"] not in WAREHOUSE_KINDS:
            raise HTTPException(404, f"no job {jid}")
        ok = service.jobs.cancel(jid)
        audit(p, "warehouse_job_cancel", job=jid, accepted=ok)
        return {"cancel_requested": ok}

    @r.post("/live")
    def warehouse_live(body: LiveIn, p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        audit(p, "warehouse_live", on=body.on)
        return wh.live(body.on)

    # ---------------------------------------------------------------- dataset versions
    @r.get("/datasets")
    def warehouse_datasets(p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        from torqva.warehouse.datasets import Builder
        return {"datasets": Builder(wh.pipe).versions() if wh.exists else []}

    @r.post("/datasets")
    def warehouse_dataset_build(body: DatasetIn, p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        spec = {k: v for k, v in body.model_dump().items() if v is not None}
        for s in body.sources:
            known(s)
        out = submit(p, "warehouse_dataset", spec)
        audit(p, "warehouse_dataset", job=out["job_id"], name=body.name)
        return out

    @r.get("/datasets/{name}/{version}/{part}")
    def warehouse_dataset_file(name: str, version: int, part: Literal["data", "labels", "manifest"], p: Principal = Depends(need(Role.VIEWER))) -> FileResponse:
        from torqva.warehouse.datasets import Builder
        try:
            if not wh.exists:
                raise KeyError(name)
            b = Builder(wh.pipe)
            d = b.folder(name, version)
            m = next(v for v in b.versions(name) if v["version"] == version)
            file = "manifest.json" if part == "manifest" else m["files"][part]["name"]
        except KeyError as e:
            raise HTTPException(404, f"no {part} in {name} v{version}") from e
        return FileResponse(d / file, filename=f"{name}_v{version}_{file}", headers={"X-Torqva-Mode": m["mode"], "X-Torqva-Content-Hash": m["content_hash"]})

    return r
