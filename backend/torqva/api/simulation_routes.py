"""Simulation-only HTTP routes for TORQVA V2.0 physics configuration, mid-run controls, and virtual peripherals.

Strictly isolated from physical hardware (`SerialBridge`, COM ports, firmware). Every response carries
`provenance="SIMULATED"`. Mounted under `/api/torqva`.
"""
from __future__ import annotations

from typing import Any, Callable, Dict, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, status
from pydantic import BaseModel, Field

from torqva.access.auth import Principal, TokenAuth
from torqva.models.schemas import Hypothesis, Role
from torqva.service import SimulationService


class SimControlsIn(BaseModel):
    setpoint_rpm: Optional[float] = Field(default=None, ge=0.0, le=3000.0, allow_inf_nan=False)
    load_torque_nm: Optional[float] = Field(default=None, ge=0.0, le=1.0, allow_inf_nan=False)
    ambient_c: Optional[float] = Field(default=None, ge=-10.0, le=80.0, allow_inf_nan=False)
    cooling_factor: Optional[float] = Field(default=None, ge=0.05, le=5.0, allow_inf_nan=False)
    noise_scale: Optional[float] = Field(default=None, ge=0.0, le=10.0, allow_inf_nan=False)
    fault: Optional[str] = Field(default=None, max_length=40)
    severity: Optional[float] = Field(default=None, ge=0.0, le=1.0, allow_inf_nan=False)
    clears_below_rpm: Optional[float] = Field(default=None, ge=0.0, le=100000.0, allow_inf_nan=False)
    clear_fault: bool = False
    sensor_dropouts: Optional[Dict[str, bool]] = None
    sound_clipping_test: Optional[bool] = None


class SimRfidTapIn(BaseModel):
    authorized: Optional[bool] = None
    tag_id: str = Field(default="SIM-795860dc", min_length=1, max_length=64)


def create_simulation_router(
    service: SimulationService,
    auth: TokenAuth,
    audit_fn: Optional[Callable[..., None]] = None,
) -> APIRouter:
    """Create the isolated Simulation Mode API router (`/api/torqva/simulation/*`)."""
    r = APIRouter(prefix="/api/torqva", tags=["torqva-simulation"])

    def principal(authorization: Optional[str] = Header(default=None)) -> Principal:
        if not auth.configured:
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "authentication is not configured; TORQVA API is disabled",
            )
        token = authorization[7:].strip() if authorization and authorization.lower().startswith("bearer ") else None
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
                service.store.audit("denied", p.user, {"needed": role.value, "had": p.role.value})
                raise HTTPException(status.HTTP_403_FORBIDDEN, f"requires role {role.value}")
            return p

        return dep

    def _audit(p: Principal, kind: str, **detail: Any) -> None:
        if audit_fn is not None:
            audit_fn(p, kind, **detail)
        else:
            service.store.audit(kind, p.user, {"role": p.role.value, **detail})

    @r.get("/simulation/config")
    def simulation_config(p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        """Return current physics/thermal/noise assumptions, active parameters, and scenario presets."""
        return service.sim_config()

    @r.post("/simulation/controls")
    def simulation_controls(body: SimControlsIn, p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        """Apply mid-run simulation adjustments (speed, load, ambient, cooling, noise, fault, sensor dropouts)."""
        if body.fault is not None:
            try:
                Hypothesis(body.fault)
            except ValueError:
                raise HTTPException(422, f"unknown fault '{body.fault}'")
        if body.sensor_dropouts is not None:
            allowed_sensors = {"hall", "accel", "acoustic", "temp", "ina"}
            unknown = set(body.sensor_dropouts) - allowed_sensors
            if unknown:
                raise HTTPException(422, f"unknown sensor dropout keys: {sorted(unknown)}")
        try:
            applied = service.apply_controls(
                setpoint_rpm=body.setpoint_rpm,
                load_torque_nm=body.load_torque_nm,
                ambient_c=body.ambient_c,
                cooling_factor=body.cooling_factor,
                noise_scale=body.noise_scale,
                fault=body.fault,
                severity=body.severity,
                clears_below_rpm=body.clears_below_rpm,
                clear_fault=body.clear_fault,
                sensor_dropouts=body.sensor_dropouts,
                sound_clipping_test=body.sound_clipping_test,
            )
        except RuntimeError as exc:
            raise HTTPException(409, str(exc))
        _audit(p, "simulation_controls", applied=applied)
        return {"mode": "SIMULATION", "provenance": "SIMULATED", "applied": applied, "state": service.state()}

    @r.post("/simulation/rfid/tap")
    def simulation_rfid_tap(body: SimRfidTapIn, p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        """Trigger an isolated virtual RC522 RFID tap (1500 RPM toggle or DENIED) in Simulation mode only."""
        try:
            ev = service.tap_rfid(tag_id=body.tag_id, authorized=body.authorized)
        except RuntimeError as exc:
            raise HTTPException(409, str(exc))
        _audit(p, "simulation_rfid_tap", tag_id=body.tag_id, authorized=ev.get("authorized"), action=ev.get("action"))
        return {"mode": "SIMULATION", "provenance": "SIMULATED", "event": ev, "state": service.state()}

    return r
