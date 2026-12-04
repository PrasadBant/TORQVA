"""Hardware Manager HTTP surface: inventory, pin mapping, calibration, motor / peripheral configuration, backup, diagnostics, recovery and saved networks.

Every route is a read of the one hardware registry (``torqva.device.hardware_registry``) or of the bridge snapshot, or a write to a host-side record (calibration,
wiring inspection, saved network). Nothing here sends a motion command, opens a port on its own, flashes firmware or changes a protection. Credentials are never
returned, logged, audited or exported.
"""
from __future__ import annotations

import json
import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional

from fastapi import Depends, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field

from torqva.access.auth import Principal
from torqva.device import calibration as cal
from torqva.device import hardware_config as hcfg
from torqva.device import hardware_diag as hdiag
from torqva.device import hardware_registry as hr
from torqva.device.hardware_watch import pin_signature
from torqva.device.operation_lock import DEVICE_OPERATIONS, OperationBusy
from torqva.device.provisioning import ProvisioningError
from torqva.device.saved_networks import NetworkError
from torqva.models.schemas import Role
from torqva.safety.limits_manager import limits_mgr

_COMPONENT = re.compile(r"^[a-z0-9_]{1,24}$")


class VerifyIn(BaseModel):
    component: str = Field(max_length=24, pattern=r"^[a-z0-9_]+$")
    note: str = Field(default="", max_length=300)


class CaptureIn(BaseModel):
    seconds: float = Field(default=8.0, ge=3.0, le=60.0, allow_inf_nan=False)


class PointIn(BaseModel):
    reference: Optional[float] = Field(default=None, allow_inf_nan=False)
    unit: Optional[str] = Field(default=None, max_length=8)
    measured: float = Field(allow_inf_nan=False)
    std: Optional[float] = Field(default=None, ge=0, allow_inf_nan=False)
    n: Optional[int] = Field(default=None, ge=0, le=100000)
    stable: Optional[bool] = None


class CalibrationIn(BaseModel):
    points: List[PointIn] = Field(max_length=20)
    context: Dict[str, Any] = Field(default_factory=dict)


class RestoreRecordIn(BaseModel):
    record_id: str = Field(max_length=32, pattern=r"^[a-f0-9]+$")


class RestoreIn(BaseModel):
    document: Dict[str, Any]
    apply: bool = False


class NetworkIn(BaseModel):
    ssid: str = Field(min_length=1, max_length=32)
    password: Optional[str] = Field(default=None, max_length=63)


class DisconnectIn(BaseModel):
    transport: Optional[str] = Field(default=None, pattern=r"^(usb|wifi)$")


def add_hardware_routes(r, service, need: Callable, audit: Callable) -> None:
    bridge = service.bridge
    watch = service.hardware_watch
    calib = service.calibration
    saved = service.saved_networks
    follower = service.laptop_follower
    recovery_lock = threading.Lock()

    def snap_now() -> Dict[str, Any]:
        return bridge.snapshot()

    def _cal_err(e: cal.CalibrationError) -> HTTPException:
        return HTTPException(e.status, {"code": e.code, "message": e.message})

    # ------------------------------------------------------------------ inventory and pins
    @r.get("/hardware/descriptor")
    def hardware_descriptor(request: Request, p: Principal = Depends(need(Role.VIEWER))):
        """What does not change while the firmware source is the same: component descriptions, GPIO configuration, detection methods, the board. Revalidated with
        its content hash (ETag): a browser that has it gets a 304 and no body."""
        d = hr.descriptor()
        etag = f'"{d["revision"]}"'
        headers = {"ETag": etag, "Cache-Control": "private, no-cache"}
        if etag in [t.strip() for t in request.headers.get("if-none-match", "").split(",")]:
            return Response(status_code=304, headers=headers)
        return JSONResponse(d, headers=headers)

    @r.get("/hardware/states")
    def hardware_states(p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        """What changes: the state of each component with its evidence and freshness, the counts and the device's own report. Small, so it can be read often."""
        out = hr.states_view(watch.evaluate(snap_now()))
        out["history_count"] = len(watch.events(limit=500))
        return out

    @r.get("/hardware/pins")
    def hardware_pins(p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        snap = snap_now()
        inv = watch.evaluate(snap)
        t = hr.pin_table()
        verification = {i["id"]: i["verification"] for i in inv["items"]}
        for row in t["rows"]:
            row["verification"] = verification.get(row["component"], {}).get("status", "verification_required")
        return {**t, "sync": inv["sync"], "pin_signature": pin_signature(t), "device": inv["device"], "verification": verification,
                "notice": "GPIO numbers are the firmware SOURCE configuration. Physical wiring is NOT VERIFIED unless a component shows an operator inspection."}

    @r.get("/hardware/pins/export")
    def hardware_pins_export(format: str = Query("csv", pattern=r"^(csv|md|json)$"), p: Principal = Depends(need(Role.VIEWER))):
        body, media, name = hr.export_pins(format)
        return PlainTextResponse(body, media_type=media, headers={"Content-Disposition": f"attachment; filename={name}"})

    @r.get("/hardware/events")
    def hardware_events(limit: int = Query(200, ge=1, le=500), component: Optional[str] = Query(None, max_length=24), type: Optional[str] = Query(None, max_length=48),
                        search: str = Query("", max_length=80), p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        return {"events": [{**e, "text": hdiag.redact(e["text"])} for e in watch.events(limit, component, type, search)]}

    @r.post("/hardware/verification")
    def hardware_verify(body: VerifyIn, p: Principal = Depends(need(Role.ADMIN))) -> Dict[str, Any]:
        snap = snap_now()
        try:
            rec = watch.attest(body.component, p.user, body.note, snap.get("wiring_id") if snap.get("handshake") else None)
        except ValueError:
            raise HTTPException(404, "unknown component")
        audit(p, "hardware_wiring_inspected", component=body.component)
        return {"ok": True, "record": rec}

    @r.delete("/hardware/verification/{component}")
    def hardware_unverify(component: str, p: Principal = Depends(need(Role.ADMIN))) -> Dict[str, Any]:
        if not _COMPONENT.match(component):
            raise HTTPException(422, "invalid component")
        had = watch.revoke_attestation(component, p.user)
        audit(p, "hardware_wiring_inspection_withdrawn", component=component)
        return {"ok": True, "withdrawn": had}

    # ------------------------------------------------------------------ calibration
    def _latest_raw(channel: str, snap: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        spec = cal.CHANNELS[channel]
        if snap.get("origin") != "physical_device":
            return None
        with bridge._lock:
            try:
                pts = bridge.model.history_series(spec["signal"], 4.0, time.time())
            except ValueError:
                return None
        pts = [x for x in pts if x[1] is not None]
        return {"value": pts[-1][1], "at": pts[-1][0]} if pts else None

    @r.get("/hardware/calibration")
    def calibration_overview(p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        snap = snap_now()
        inv = watch.evaluate(snap)
        by_id = {i["id"]: i for i in inv["items"]}
        dev, fw = (snap.get("device_id") if snap.get("handshake") else None), (snap.get("firmware") if snap.get("handshake") else None)
        facts = hr.firmware_source_facts()
        out = []
        for ch, spec in cal.CHANNELS.items():
            comp = by_id.get(spec["sensor"], {})
            rec = calib.active(ch)
            app = calib.applicability(ch, dev, fw, facts)
            raw = _latest_raw(ch, snap)
            corrected = None
            if rec and raw and app["status"] in ("applicable", "review"):
                v = cal.corrected(rec, raw["value"])
                corrected = None if v is None else {"value": v, "provenance": "DERIVED", "from": "raw MEASURED value × gain + offset; telemetry, safety and recordings keep the raw value"}
            out.append({"channel": ch, "sensor": spec["sensor"], "label": spec["label"], "unit": spec["unit"], "kind": spec["kind"], "reference": spec["reference"], "min_points": spec["min_points"],
                        "sensor_state": comp.get("state"), "sensor_state_label": comp.get("state_label"), "needs_shunt": bool(spec.get("needs_shunt")),
                        "live": {"raw": raw, "provenance": "MEASURED" if raw else None}, "corrected": corrected, "active": rec, "applicability": app,
                        "history": [{k: h.get(k) for k in ("id", "at", "by", "action", "fit", "before", "after", "n_points", "superseded_at")} for h in calib.history(ch)][:12],
                        "status": "not_calibrated" if rec is None else ("calibrated" if app["status"] == "applicable" else ("review" if app["status"] == "review" else "recalibrate"))})
        return {"channels": out, "device": inv["device"], "source": {"shunt_ohm": facts.get("shunt_ohm"), "hall_pulses_per_rev": facts.get("hall_pulses_per_rev")},
                "functional": [{"sensor": "rc522", "text": "The RC522 reader has no numerical calibration. Its functional check is in Configuration → Peripherals."}],
                "applies_as": "DERIVED", "load_problem": calib.load_problem}

    @r.post("/hardware/calibration/{channel}/capture")
    def calibration_capture(channel: str, body: CaptureIn, p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        if channel not in cal.CHANNELS:
            raise HTTPException(404, "unknown calibration channel")
        snap = snap_now()
        with bridge._lock:
            try:
                series = bridge.model.history_series(cal.CHANNELS[channel]["signal"], body.seconds, time.time())
            except ValueError:
                raise HTTPException(422, "unsupported signal")
        try:
            return cal.capture(channel, snap, series, body.seconds)
        except cal.CalibrationError as e:
            raise _cal_err(e)

    def _preview(channel: str, body: CalibrationIn) -> Dict[str, Any]:
        if channel not in cal.CHANNELS:
            raise HTTPException(404, "unknown calibration channel")
        try:
            return cal.preview(channel, [x.model_dump() for x in body.points], body.context)
        except cal.CalibrationError as e:
            raise _cal_err(e)

    @r.post("/hardware/calibration/{channel}/preview")
    def calibration_preview(channel: str, body: CalibrationIn, p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        return _preview(channel, body)

    @r.post("/hardware/calibration/{channel}/save")
    def calibration_save(channel: str, body: CalibrationIn, p: Principal = Depends(need(Role.ADMIN))) -> Dict[str, Any]:
        snap = snap_now()
        pv = _preview(channel, body)                          # the fit is recomputed here: a client-supplied fit is never trusted
        if cal.CHANNELS[channel]["kind"] != "baseline" and snap.get("origin") != "physical_device":
            raise HTTPException(409, {"code": "NOT_PHYSICAL", "message": "a calibration is saved only against a physical device"})
        dev, fw = (snap.get("device_id") if snap.get("handshake") else None), (snap.get("firmware") if snap.get("handshake") else None)
        if not dev:
            raise HTTPException(409, {"code": "NO_DEVICE", "message": "connect the device so the calibration is stored against its identity"})
        try:
            rec = calib.save(channel, pv, p.user, dev, fw)
        except cal.CalibrationError as e:
            raise _cal_err(e)
        audit(p, "hardware_calibration_saved", channel=channel, record=rec["id"])
        watch.record("calibration_applicability_changed", f"{channel}: a new calibration is active", component=cal.CHANNELS[channel]["sensor"], device_id=dev,
                     evidence=[f"record {rec['id']}", f"saved by {p.user}"], quiet=True)
        return {"ok": True, "record": rec}

    @r.post("/hardware/calibration/{channel}/restore")
    def calibration_restore(channel: str, body: RestoreRecordIn, p: Principal = Depends(need(Role.ADMIN))) -> Dict[str, Any]:
        if channel not in cal.CHANNELS:
            raise HTTPException(404, "unknown calibration channel")
        try:
            rec = calib.restore(channel, body.record_id, p.user)
        except cal.CalibrationError as e:
            raise _cal_err(e)
        audit(p, "hardware_calibration_restored", channel=channel, record=rec["id"], restored_from=rec.get("restored_from"))
        return {"ok": True, "record": rec}

    # ------------------------------------------------------------------ configuration views and backup
    @r.get("/hardware/motor")
    def hardware_motor(p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        snap = snap_now()
        oc = getattr(bridge, "operating_config", None)
        record = None
        if oc is not None:
            try:
                record = oc.get_config().get("limits") if hasattr(oc, "get_config") else None
            except Exception:                                   # noqa: BLE001 - the record is informational here
                record = None
        return hcfg.motor_config(snap, limits_mgr.get_limits(), record)

    @r.get("/hardware/peripherals")
    def hardware_peripherals(p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        snap = snap_now()
        return hcfg.peripheral_config(snap, watch.evaluate(snap))

    @r.get("/hardware/backup")
    def hardware_backup(p: Principal = Depends(need(Role.ADMIN))):
        snap = snap_now()
        doc = hcfg.make_backup(snap, watch, calib, [n["ssid"] for n in saved.list()], limits_mgr.get_limits())
        audit(p, "hardware_config_exported")
        return PlainTextResponse(json.dumps(doc, indent=2), media_type="application/json", headers={"Content-Disposition": "attachment; filename=torqva_hardware_config.json"})

    @r.post("/hardware/restore")
    def hardware_restore(body: RestoreIn, p: Principal = Depends(need(Role.ADMIN))) -> Dict[str, Any]:
        snap = snap_now()
        plan = hcfg.plan_restore(body.document, snap, pin_signature())
        if not plan["valid"] or not body.apply:
            return {"applied": False, "plan": plan}
        if not (plan["sections"]["calibration"]["applicable"] or plan["sections"]["wiring_inspections"]["applicable"]):
            return {"applied": False, "plan": plan, "message": "nothing in this backup applies to the current hardware, so nothing was changed"}
        done = hcfg.apply_restore(body.document, plan, watch, calib, p.user)
        audit(p, "hardware_config_restored", calibration=done["calibration"], inspections=done["wiring_inspections"])
        watch.record("configuration_changed", "configuration restored from a backup", evidence=[f"calibration channels: {', '.join(done['calibration']) or 'none'}", f"inspections: {done['wiring_inspections']}"])
        return {"applied": True, "plan": plan, "done": done}

    # ------------------------------------------------------------------ diagnostics
    def _comms(snap: Dict[str, Any]) -> Dict[str, Any]:
        return hdiag.comms_health(snap, bridge.autoconnect.status() if bridge.autoconnect else None)

    @r.get("/hardware/comms")
    def hardware_comms(p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        return _comms(snap_now())

    @r.post("/hardware/check")
    def hardware_check(p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        """Passive, non-motion hardware check. Reads the snapshot and the registry; sends nothing to the device."""
        snap = snap_now()
        oc = getattr(bridge, "operating_config", None)
        confirmed = bridge.limits_confirmed() if hasattr(bridge, "limits_confirmed") else None
        res = hdiag.run_check(snap, watch.evaluate(snap), hr.pin_table(), _comms(snap), snap.get("readiness"), operating_config_confirmed=confirmed if oc is not None else None)
        audit(p, "hardware_check_run", overall=res["overall"])
        return res

    @r.get("/hardware/logs")
    def hardware_logs(limit: int = Query(300, ge=1, le=1000), search: str = Query("", max_length=80), source: Optional[str] = Query(None, max_length=40),
                      p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        return {"logs": _logs(p, limit, search, source)}

    def _logs(p: Principal, limit: int, search: str, source: Optional[str]) -> List[Dict[str, Any]]:
        snap = snap_now()
        admin = p.at_least(Role.ADMIN)
        return hdiag.build_logs(snap, watch.events(500), bridge.get_serial_logs(limit=400) if admin else [], service.provisioner.history_list(30), admin=admin, limit=limit, search=search,
                                types=[source] if source else None)

    @r.get("/hardware/logs/export")
    def hardware_logs_export(format: str = Query("csv", pattern=r"^(csv|jsonl)$"), search: str = Query("", max_length=80), source: Optional[str] = Query(None, max_length=40),
                             p: Principal = Depends(need(Role.VIEWER))):
        body, media, name = hdiag.export_logs(_logs(p, 1000, search, source), format)
        return PlainTextResponse(body, media_type=media, headers={"Content-Disposition": f"attachment; filename={name}"})

    @r.get("/hardware/recovery")
    def hardware_recovery_plan(p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        snap = snap_now()
        return hdiag.recovery_plan(snap, snap.get("readiness"), bridge.autoconnect.status() if bridge.autoconnect else None)

    @r.post("/hardware/recovery")
    def hardware_recovery(p: Principal = Depends(need(Role.ADMIN))) -> Dict[str, Any]:
        if not recovery_lock.acquire(blocking=False):
            raise HTTPException(409, {"code": "RECOVERY_RUNNING", "message": "a recovery is already running"})
        try:
            try:
                held = DEVICE_OPERATIONS.try_acquire("connection_recovery")
            except OperationBusy as busy:
                raise HTTPException(409, {"code": "BUSY", "message": f"{busy.active} is running; recovery would compete with it"})
            try:
                from torqva.device.discovery import DeviceDiscoveryManager
                disc = DeviceDiscoveryManager()
                audit(p, "hardware_recovery_started")
                res = hdiag.run_recovery(service, p.user, discover=lambda: disc.discover(bridge=bridge, timeout_s=1.0),
                                         record=lambda t, text, ev: watch.record(t, hdiag.redact(text), evidence=ev, quiet=True))
                audit(p, "hardware_recovery_finished", recovered=res["recovered"])
                return res
            finally:
                held.release()
        finally:
            recovery_lock.release()

    # ------------------------------------------------------------------ transport actions that belong to the Hardware Manager
    @r.get("/device/ports/identified")
    def device_ports_identified(p: Principal = Depends(need(Role.ADMIN))) -> Dict[str, Any]:
        """Serial ports with what Windows reports about them. A likely-ESP32 flag is a HINT from the USB vendor id; only a TORQVA handshake proves a board."""
        try:
            from serial.tools import list_ports
        except ImportError:
            return {"ports": [], "error": "pyserial is not installed"}
        from torqva.device.autoconnect import KNOWN_VIDS
        snap = snap_now()
        in_use = (snap.get("transport") or {}).get("port") if snap.get("transport") else None
        ports = []
        for x in list_ports.comports()[:64]:
            vid = getattr(x, "vid", None)
            ports.append({"device": x.device, "description": x.description, "manufacturer": getattr(x, "manufacturer", None), "vid": vid, "pid": getattr(x, "pid", None),
                          "likely_esp32": bool(vid in KNOWN_VIDS), "in_use": bool(in_use and in_use == x.device)})
        ports.sort(key=lambda d: (not d["likely_esp32"], d["device"]))
        return {"ports": ports, "note": "likely_esp32 comes from the USB vendor id (CH340/CH343, CP210x, FTDI, Espressif). It is a hint: the TORQVA handshake is the proof."}

    @r.post("/device/wifi-link/hold")
    def wifi_link_hold(p: Principal = Depends(need(Role.ADMIN))) -> Dict[str, Any]:
        """Wireless disconnect: end the Wi-Fi link and refuse the board's redials until an operator reconnects. The board and its saved network are untouched."""
        links = getattr(bridge, "link", None)
        if links is None:
            raise HTTPException(409, "Wi-Fi device links are not enabled in this backend")
        snap = snap_now()
        if (snap.get("transport") or {}).get("kind") == "wifi" and str(snap.get("drive") or "IDLE").upper() != "IDLE":
            raise HTTPException(409, {"code": "NOT_SAFE_STATE", "message": "the motor drive is not idle; ending the link would stop it. Stop it first."})
        links.hold(p.user)
        audit(p, "device_wifi_link_hold")
        return {"held": True}

    @r.post("/device/wifi-link/release")
    def wifi_link_release(p: Principal = Depends(need(Role.ADMIN))) -> Dict[str, Any]:
        links = getattr(bridge, "link", None)
        if links is None:
            raise HTTPException(409, "Wi-Fi device links are not enabled in this backend")
        links.release()
        audit(p, "device_wifi_link_release")
        return {"held": False, "note": "the board redials by itself within a few seconds; nothing is replayed"}

    # ------------------------------------------------------------------ saved networks
    def _net_http(e: NetworkError) -> HTTPException:
        return HTTPException(e.status, {"code": e.code, "message": e.message})

    def _active_ssid(snap: Dict[str, Any]) -> Optional[str]:
        ws = snap.get("wifi_state") or {}
        return ws.get("active_ssid") or (snap.get("net_info") or {}).get("ssid") or None

    @r.get("/device/networks")
    def networks_list(p: Principal = Depends(need(Role.ADMIN))) -> Dict[str, Any]:
        snap = snap_now()
        active = _active_ssid(snap)
        jobs = service.provisioner.history_list(100)
        return {"networks": saved.view(active, jobs), "active_ssid": active, "previous_working": saved.previous_working(active, jobs),
                "board_keeps_one_network": "The board stores exactly one working network in its own memory and keeps it across power cycles; saved networks live on this computer and are sent only when you press Connect."}

    @r.get("/device/networks/laptop")
    def networks_laptop(ssid: str = Query("", max_length=32), adapter: str = Query("", max_length=64), p: Principal = Depends(need(Role.ADMIN))) -> Dict[str, Any]:
        """How this computer would take part in a switch to ``ssid`` (read-only: nothing is changed, joined or added). A target that cannot work is reported, not raised."""
        snap = snap_now()
        try:
            plan = follower.assess(snap, ssid.strip(), adapter.strip())
        except ProvisioningError as exc:
            return {"ok": False, "code": exc.code, "message": exc.message}
        out = plan.public()
        out["adapters"] = [{"name": a["name"], "ssid": a.get("ssid"), "address": a.get("ipv4"), "category": a.get("category")} for a in follower.wifi.adapters()]
        return out

    @r.post("/device/networks")
    def networks_save(body: NetworkIn, p: Principal = Depends(need(Role.ADMIN))) -> Dict[str, Any]:
        try:
            rec = saved.save(body.ssid, body.password)
        except NetworkError as e:
            raise _net_http(e)
        audit(p, "device_network_saved", ssid=rec["ssid"], has_password=rec["has_password"])
        return rec

    @r.delete("/device/networks/{net_id}")
    def networks_remove(net_id: str, p: Principal = Depends(need(Role.ADMIN))) -> Dict[str, Any]:
        if not re.match(r"^[a-f0-9]{6,16}$", net_id):
            raise HTTPException(422, "invalid id")
        ok = saved.remove(net_id)
        if not ok:
            raise HTTPException(404, "no such saved network")
        audit(p, "device_network_removed")
        return {"removed": True}

    @r.post("/device/networks/{net_id}/connect")
    def networks_connect(net_id: str, p: Principal = Depends(need(Role.ADMIN))) -> Dict[str, Any]:
        """One-click switch to a saved network through the existing staged switch (the working network is kept until the new one is verified)."""
        if not re.match(r"^[a-f0-9]{6,16}$", net_id):
            raise HTTPException(422, "invalid id")
        try:
            ssid, pw = saved.credentials(net_id)
        except NetworkError as e:
            raise _net_http(e)
        if not pw:
            raise HTTPException(422, {"code": "PASSWORD_NEEDED", "message": f"no password is stored for {ssid!r}; enter it once in the form and save again"})
        snap = snap_now()
        try:
            job = service.network_switcher.start(device_id=str(snap.get("device_id") or ""), ssid=ssid, password=pw, base_url="", user=p.user, snapshot=snap)
        except ProvisioningError as exc:
            raise HTTPException(exc.status, {"code": exc.code, "message": exc.message})
        saved.note_attempt(net_id, job["id"])
        audit(p, "device_wifi_network_switch_started", job=job["id"], device=job["device_id"], ssid=job["ssid"], base_url=job["base_url"], saved=True)
        return job
