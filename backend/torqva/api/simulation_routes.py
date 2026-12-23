"""Simulation-only HTTP routes for TORQVA V2.0 physics configuration, mid-run controls, and virtual peripherals.

Strictly isolated from physical hardware (`SerialBridge`, COM ports, firmware). Every response carries
`provenance="SIMULATED"`. Mounted under `/api/torqva`.
"""
from __future__ import annotations

import re
from typing import Any, Callable, Dict, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, status
from pydantic import BaseModel, Field

from torqva.access.auth import Principal, TokenAuth
from torqva.access.hardening import without_paths
from torqva.models.schemas import Hypothesis, Role
from torqva.service import SimulationService
from torqva.simulation.jobs import SIM_KINDS
from torqva.sim_model_store import ModelUnavailable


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


class SimClockIn(BaseModel):
    action: str = Field(pattern="^(run|pause|rate|step|reset)$")
    rate: Optional[float] = Field(default=None, ge=0.0, le=1000.0, allow_inf_nan=False)
    steps: int = Field(default=1, ge=1, le=600)


class SimDriveIn(BaseModel):
    command: str = Field(pattern="^(START|SET_PWM|SET_SPEED|SET_RAMP|SET_OPMODE|STOP)$")
    duty_pct: Optional[float] = Field(default=None, allow_inf_nan=False)
    rpm: Optional[float] = Field(default=None, allow_inf_nan=False)
    ramp_up: Optional[float] = Field(default=None, allow_inf_nan=False)
    ramp_down: Optional[float] = Field(default=None, allow_inf_nan=False)
    mode: Optional[str] = Field(default=None, pattern="^(REGULAR|EXTENDED)$")


class SimFaultIn(BaseModel):
    kind: str = Field(min_length=1, max_length=40)
    severity: float = Field(gt=0.0, le=1.0, allow_inf_nan=False)
    start_s: Optional[float] = Field(default=None, ge=0.0, le=86400.0, allow_inf_nan=False)   # None = now
    duration_s: Optional[float] = Field(default=None, gt=0.0, le=86400.0, allow_inf_nan=False)
    ramp_s: float = Field(default=0.0, ge=0.0, le=86400.0, allow_inf_nan=False)
    intermittent_period_s: Optional[float] = Field(default=None, gt=0.0, le=3600.0, allow_inf_nan=False)
    intermittent_duty: float = Field(default=0.5, gt=0.0, le=1.0, allow_inf_nan=False)
    sensor: Optional[str] = Field(default=None, max_length=20)
    params: Dict[str, float] = Field(default_factory=dict, max_length=10)
    clears_below_rpm: Optional[float] = Field(default=None, ge=0.0, le=100000.0, allow_inf_nan=False)


class SimScenarioRunIn(BaseModel):
    require_human_approval: bool = False


class SimJobIn(BaseModel):
    kind: str = Field(pattern="^(sweep|dataset|evaluation)$")
    spec: Dict[str, Any] = Field(default_factory=dict)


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

    # ---------------- Physics Engine V2 (docs/architecture/SIMULATION_ENGINE.md section 7) ----------------
    def _sim(body: Any) -> Dict[str, Any]:
        return {"mode": "SIMULATION", "provenance": "SIMULATED", **body}

    def _errors(exc: Exception) -> HTTPException:
        if isinstance(exc, ModelUnavailable):
            return HTTPException(409, without_paths(f"model unavailable: {exc}"))
        if isinstance(exc, KeyError):
            return HTTPException(404, f"not found: {exc.args[0] if exc.args else ''}")
        if isinstance(exc, RuntimeError):
            return HTTPException(409, str(exc))
        return HTTPException(422, str(exc))

    @r.get("/simulation/models/status")
    def simulation_models_status(p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        """State of the simulation models: not_initialised / fitting / ready / failed, with version, supply, cache hit or fit, and any error. Read-only; starts no fit."""
        return _sim(service.model_status())

    @r.post("/simulation/models/warm")
    def simulation_models_warm(p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        """The operator entered the Simulation workspace: fit or load the simulation models in the background (idempotent). Touches no device."""
        return _sim(service.warm_models())

    @r.get("/simulation/engine")
    def simulation_engine(p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        """Physics Engine V2: equations, parameters with provenance labels, fault and sensor catalogues, templates."""
        return _sim(service.engine_info())

    @r.get("/simulation/clock")
    def simulation_clock(p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        return _sim({"clock": service.clock_status()})

    @r.post("/simulation/clock")
    def simulation_clock_command(body: SimClockIn, p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        try:
            st = service.clock_command(body.action, rate=body.rate, steps=body.steps)
        except (RuntimeError, ValueError) as exc:
            raise _errors(exc)
        if body.action in ("run", "reset", "rate"):
            _audit(p, "simulation_clock", action=body.action, rate=body.rate)
        return _sim({"clock": st})

    @r.post("/simulation/drive")
    def simulation_drive(body: SimDriveIn, p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        """Operator drive of the SIMULATED motor through the simulated device's firmware-mirroring validator. Never reaches hardware."""
        params = {k: v for k, v in body.model_dump().items() if k != "command" and v is not None}
        try:
            out = service.drive(body.command, params, user=p.user)
        except (RuntimeError, ValueError) as exc:
            raise _errors(exc)
        _audit(p, "simulation_drive", command=body.command, params=params, status=out["ack"].get("status"), reason=out["ack"].get("reason"))
        return _sim(out)

    @r.get("/simulation/faults")
    def simulation_faults(p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        return _sim({"faults": service.faults(), "note": "Ground truth: the experimenter's own injections. Never an input to any model."})

    @r.post("/simulation/faults")
    def simulation_fault_add(body: SimFaultIn, p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        spec = body.model_dump()
        if spec["start_s"] is None:
            st = service.clock_status()
            spec["start_s"] = float(st.get("t") or 0.0)
        try:
            out = service.add_fault(spec)
        except (RuntimeError, ValueError, TypeError) as exc:
            raise _errors(exc if not isinstance(exc, TypeError) else ValueError(str(exc)))
        _audit(p, "simulation_fault_add", fault_kind=body.kind, severity=body.severity, start_s=spec["start_s"])
        return _sim(out)

    @r.delete("/simulation/faults/{fid}")
    def simulation_fault_remove(fid: str, p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        try:
            out = service.remove_fault(fid)
        except (RuntimeError, ValueError, KeyError) as exc:
            raise _errors(exc)
        _audit(p, "simulation_fault_remove", fault=fid)
        return _sim(out)

    @r.get("/simulation/samples")
    def simulation_samples(sensor: Optional[str] = None, p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        """High-rate virtual sensor samples of the most recent simulated window (bounded)."""
        if sensor is not None and sensor not in ("hall", "ina219", "adxl345", "ds18b20", "inmp441"):
            raise HTTPException(422, "sensor must be hall, ina219, adxl345, ds18b20 or inmp441")
        return _sim({"samples": service.samples(sensor)})

    @r.get("/simulation/ground-truth")
    def simulation_ground_truth(last: int = 1, p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        if not 1 <= last <= 3600:
            raise HTTPException(422, "last must be in [1, 3600]")
        return _sim({"label": "Ground truth (hidden from AI)", "rows": service.ground_truth(last)})

    @r.get("/simulation/scenarios")
    def simulation_scenarios(p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        return _sim(service.scenarios())

    @r.post("/simulation/scenarios")
    def simulation_scenario_save(body: Dict[str, Any], p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        try:
            sc = service.scenario_save(body, p.user)
        except ValueError as exc:
            raise _errors(exc)
        _audit(p, "simulation_scenario_save", scenario=sc["id"])
        return _sim({"scenario": sc})

    @r.post("/simulation/scenarios/import")
    def simulation_scenario_import(body: Dict[str, Any], p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        spec = dict(body)
        spec["id"] = None                                   # an import always becomes a new saved scenario
        try:
            sc = service.scenario_save(spec, p.user)
        except ValueError as exc:
            raise _errors(exc)
        _audit(p, "simulation_scenario_import", scenario=sc["id"])
        return _sim({"scenario": sc})

    @r.post("/simulation/scenarios/{sid}/duplicate")
    def simulation_scenario_duplicate(sid: str, p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        try:
            sc = service.scenario_duplicate(sid, p.user)
        except (KeyError, ValueError) as exc:
            raise _errors(exc)
        _audit(p, "simulation_scenario_duplicate", source=sid, scenario=sc["id"])
        return _sim({"scenario": sc})

    @r.delete("/simulation/scenarios/{sid}")
    def simulation_scenario_delete(sid: str, p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        try:
            service.scenario_delete(sid, p.user)
        except (KeyError, ValueError) as exc:
            raise _errors(exc)
        _audit(p, "simulation_scenario_delete", scenario=sid)
        return _sim({"deleted": sid})

    @r.get("/simulation/scenarios/{sid}/export")
    def simulation_scenario_export(sid: str, p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        sc = service.scenario_get(sid)
        if sc is None:
            raise HTTPException(404, f"not found: {sid}")
        sc.pop("kind", None)
        return sc

    @r.post("/simulation/scenarios/{sid}/run")
    def simulation_scenario_run(sid: str, body: SimScenarioRunIn = SimScenarioRunIn(), p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        sc = service.scenario_get(sid)
        if sc is None:
            raise HTTPException(404, f"not found: {sid}")
        try:
            out = service.load_scenario(sc, body.require_human_approval)
        except (ValueError, ModelUnavailable) as exc:
            raise _errors(exc)
        _audit(p, "simulation_scenario_run", scenario=sid)
        return _sim(out)

    @r.post("/simulation/jobs")
    def simulation_job_submit(body: SimJobIn, p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        try:
            out = service.submit_job(body.kind, body.spec, p.user)
        except ValueError as exc:
            raise _errors(exc)
        return _sim(out)

    @r.get("/simulation/jobs")
    def simulation_jobs(p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        return _sim({"jobs": [j for j in service.jobs.list() if j["kind"] in SIM_KINDS]})

    @r.get("/simulation/jobs/{jid}")
    def simulation_job(jid: str, p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        j = service.jobs.get(jid)
        if j is None:
            raise HTTPException(404, f"not found: {jid}")
        return _sim({"job": j})

    @r.post("/simulation/jobs/{jid}/cancel")
    def simulation_job_cancel(jid: str, p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        if service.jobs.get(jid) is None:
            raise HTTPException(404, f"not found: {jid}")
        ok = service.jobs.cancel(jid)
        _audit(p, "simulation_job_cancel", job=jid, accepted=ok)
        return _sim({"cancel_requested": bool(ok), "job": service.jobs.get(jid)})

    @r.get("/simulation/datasets")
    def simulation_datasets(p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        from torqva.simulation import datasets as _ds
        return _sim({"datasets": _ds.list_datasets(service.sim_datasets_dir)})

    @r.get("/simulation/datasets/{did}/export")
    def simulation_dataset_export(did: str, format: str = "zip", p: Principal = Depends(need(Role.VIEWER))):
        from fastapi.responses import FileResponse, Response
        from torqva.simulation import datasets as _ds
        if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,79}", did) or ".." in did:
            raise HTTPException(422, "invalid dataset id")
        try:
            payload, media, filename = _ds.export_dataset(service.sim_datasets_dir, did, format)
        except (KeyError, ValueError) as exc:
            raise _errors(exc)
        headers = {"Content-Disposition": f'attachment; filename="{filename}"', "X-Torqva-Provenance": "SIMULATED"}
        if isinstance(payload, (bytes, bytearray)):
            return Response(content=bytes(payload), media_type=media, headers=headers)
        return FileResponse(str(payload), media_type=media, headers=headers)

    return r
