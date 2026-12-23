"""TORQVA Edge Neural AI API (read-only, advisory).

Mounted under /api/torqva/edge-ai. Every route needs only the viewer role because nothing here can change the device, a recording or a model:
there is no command, no deployment and no training endpoint. Failures answer `available: false` with a reason instead of an error, so an
Edge AI problem can never take another page down.
"""
from __future__ import annotations

import re
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from pydantic import BaseModel, Field

from torqva.access.auth import Principal, TokenAuth
from torqva.access.hardening import without_paths
from torqva.edge_ai import evidence as EV
from torqva.edge_ai.service import DEVICE_VERSION, SIM_VERSION, EdgeAiService
from torqva.models.schemas import Role


class CaptureIn(BaseModel):
    """Bounds are enforced here, again by the host assembler and a third time by the device; any one of them alone is enough to stop an unbounded request."""
    windows: int = Field(default=30, ge=1, le=120)
    every: int = Field(default=2, ge=2, le=20)
    capture_id: Optional[str] = Field(default=None, pattern=r"^[A-Za-z0-9]{1,12}$")


def create_edge_ai_router(service: Any, auth: TokenAuth) -> APIRouter:
    r = APIRouter(prefix="/api/torqva/edge-ai", tags=["torqva-edge-ai"])
    edge = EdgeAiService(service)

    def principal(authorization: Optional[str] = Header(default=None)) -> Principal:
        if not auth.configured:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "authentication is not configured; TORQVA API is disabled")
        token = authorization[7:].strip() if authorization and authorization.lower().startswith("bearer ") else None
        p = auth.authenticate(token)
        if p is None:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid or missing bearer token", headers={"WWW-Authenticate": "Bearer"})
        if not p.at_least(Role.VIEWER):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "requires role viewer")
        return p

    @r.get("/overview")
    def overview(mode: str = Query("PHYSICAL"), p: Principal = Depends(principal)) -> Dict[str, Any]:
        return edge.overview(mode)

    @r.get("/evidence")
    def evidence(mode: str = Query("PHYSICAL"), p: Principal = Depends(principal)) -> Dict[str, Any]:
        try:
            return EV.summary(edge, mode)
        except Exception as e:
            return {"available": False, "advisory": True, "source": "unavailable", "reason": without_paths(f"{type(e).__name__}: {e}"), "state": "UNAVAILABLE", "score": None}

    @r.get("/history")
    def history(mode: str = Query("PHYSICAL"), n: int = Query(240, ge=1, le=1800), p: Principal = Depends(principal)) -> Dict[str, Any]:
        return edge.history(mode, n)

    @r.get("/signal")
    def signal(mode: str = Query("PHYSICAL"), p: Principal = Depends(principal)) -> Dict[str, Any]:
        return edge.signal(mode)

    @r.get("/acoustic")
    def acoustic(mode: str = Query("PHYSICAL"), n: int = Query(240, ge=1, le=1800), view: str = Query("full"),
                 p: Principal = Depends(principal)) -> Dict[str, Any]:
        """Progressive availability: live acoustic monitoring, classical features, training readiness, validated and embedded neural levels.
        view=summary returns a bounded digest (no history or spectrum arrays) for the intelligence pages."""
        return edge.acoustic_summary(mode) if view == "summary" else edge.acoustic(mode, n)

    @r.get("/models")
    def models(p: Principal = Depends(principal)) -> Dict[str, Any]:
        return edge.models()

    @r.get("/models/{version}")
    def model_detail(version: str, p: Principal = Depends(principal)) -> Dict[str, Any]:
        if version not in (DEVICE_VERSION, SIM_VERSION):
            known = edge.models().get("models") or []
            if version not in {m["version"] for m in known}:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown model version")
        return edge.model_detail(version)

    @r.get("/evaluation/{version}")
    def evaluation(version: str, p: Principal = Depends(principal)) -> Dict[str, Any]:
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", version) or ".." in version:          # the version names a directory under the artifacts folder: no drive, separator or parent
            raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown model version")
        return edge.evaluation(version)

    @r.get("/datasets")
    def datasets(p: Principal = Depends(principal)) -> Dict[str, Any]:
        return edge.datasets()

    @r.get("/scenarios")
    def scenarios(p: Principal = Depends(principal)) -> Dict[str, Any]:
        return edge.scenarios()

    @r.get("/scenarios/{sid}")
    def run_scenario(sid: str, p: Principal = Depends(principal)) -> Dict[str, Any]:
        out = edge.run_scenario(sid)
        if out.get("reason") == "unknown scenario":
            raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown scenario")
        return out

    # ---- bounded raw acoustic capture: the ONLY write path in this router, admin only, authenticated end to end, needs no motor state and sends no motor command
    def admin(p: Principal = Depends(principal)) -> Principal:
        if not p.at_least(Role.ADMIN):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "requires role admin")
        return p

    @r.post("/capture/start")
    def capture_start(body: CaptureIn, p: Principal = Depends(admin)) -> Dict[str, Any]:
        return edge.capture_start(body.windows, body.every, body.capture_id, p.user, p.role)

    @r.post("/capture/stop")
    def capture_stop(p: Principal = Depends(admin)) -> Dict[str, Any]:
        return edge.capture_stop(p.user, p.role)

    @r.get("/capture/status")
    def capture_status(p: Principal = Depends(principal)) -> Dict[str, Any]:
        return edge.capture_status()

    @r.get("/capture/sessions")
    def capture_sessions(p: Principal = Depends(principal)) -> Dict[str, Any]:
        return edge.capture_sessions()

    @r.get("/readiness")
    def readiness(p: Principal = Depends(principal)) -> Dict[str, Any]:
        return edge.readiness()

    @r.get("/ledger")
    def ledger(p: Principal = Depends(principal)) -> Dict[str, Any]:
        return edge.ledger()

    r.edge_service = edge          # exposed for in-process consumers (copilot, tests)
    return r
