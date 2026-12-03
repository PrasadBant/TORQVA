"""HTTP + WebSocket surface of the USB serial bridge. Mounted by torqva.api.routes.create_router. The backend owns the serial port; these routes only call the bridge.

Authority: every route needs a bearer token (WebSocket: an `auth` first message). Connect/disconnect/port listing are admin-only; motion commands need operator; STOP needs any
authenticated role (it can only make things safer and is NOT an emergency stop). Commands go through DeviceBridge.request_command (direct operator control,
dispatcher) and are never executed inside the WebSocket handler: the WebSocket is read-only.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time
from typing import Any, Callable, Dict, List, Optional

from fastapi import Depends, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from torqva.access.auth import Principal, TokenAuth
from torqva.device.discovery import DeviceDiscoveryManager
from torqva.analysis.physical_adapter import compute_physical_diagnostics  # honest capability report (no scores)
from torqva.models.schemas import Role
from torqva.device.transport import ERROR_HELP, SerialTransport, TransportError, possible_port_holders
from torqva.telemetry.device_state import Conn

_PORT = re.compile(r"^(COM[0-9]{1,3}|/dev/(tty|cu)[A-Za-z0-9._-]{1,40})$")
WS_AUTH_TIMEOUT_S = 5.0
WS_PUSH_INTERVAL_S = 0.2                      # at most 5 telemetry updates per second per client
WS_MAX_CLIENT_MSG = 2048


class ConnectIn(BaseModel):
    port: str = Field(max_length=64)
    baud: int = Field(default=115200, ge=9600, le=921600)
    expected_device_id: Optional[str] = Field(default=None, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")


class RfidEnrollIn(BaseModel):
    window_s: int = Field(default=20, ge=3, le=60)


class RfidRemoveIn(BaseModel):
    slot: int = Field(ge=0, le=8)


class CommandIn(BaseModel):
    action: str = Field(max_length=32)
    duty_pct: Optional[float] = Field(default=None, allow_inf_nan=False, ge=0, le=100)
    rpm: Optional[float] = Field(default=None, allow_inf_nan=False, ge=0, le=100000)
    target_rpm: Optional[float] = Field(default=None, allow_inf_nan=False, ge=0, le=100000)
    ramp_up: Optional[float] = Field(default=None, allow_inf_nan=False, ge=0.001)
    ramp_down: Optional[float] = Field(default=None, allow_inf_nan=False, ge=0.001)
    duration_s: Optional[float] = Field(default=None, allow_inf_nan=False, ge=0, le=3600)
    mode: Optional[str] = Field(default=None, max_length=16)             # SET_OPMODE: REGULAR | EXTENDED


class TestRunIn(BaseModel):
    test: str = Field(default="T1", max_length=16)
    target_rpm: Optional[float] = Field(default=None, allow_inf_nan=False, ge=0, le=100000)


def add_device_routes(r, service, need: Callable, audit: Callable, auth: TokenAuth) -> None:
    bridge = service.bridge

    @r.get("/device/status")
    def device_status(p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        s = bridge.snapshot()
        if p.at_least(Role.ADMIN):                      # rejected lines can contain device log text (SSID, addresses...): admins only
            s["rejected_samples"] = list(bridge.model.samples)
        return s

    @r.get("/device/history")
    def device_history(signal: str = Query("rpm", max_length=24), seconds: float = Query(60, gt=0, le=600), p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        import time
        try:
            pts = bridge.model.history_series(signal, seconds, time.time())
        except ValueError:
            raise HTTPException(422, "unsupported signal")
        return {"signal": signal, "seconds": seconds, "points": pts, "note": "null = invalid reading (a gap), never zero", "origin": bridge.snapshot()["origin"]}

    @r.get("/device/histories")
    def device_histories(signals: List[str] = Query(["rpm"]), seconds: float = Query(60, gt=0, le=600), p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        sig_list = [s.strip() for item in signals for s in item.split(",") if s.strip()]
        if not sig_list or len(sig_list) > 32:
            raise HTTPException(422, "invalid signals list")
        now_wall = time.time()
        with bridge._lock:
            try:
                series = bridge.model.histories(sig_list, seconds, now_wall)
            except ValueError:
                raise HTTPException(422, "unsupported signal")
            st = bridge.model.status or {}
            handshake = bridge.model.conn in (Conn.CONNECTED, Conn.STALE) and bridge.model.status is not None
            physical = bool(handshake and st.get("mode") == "HW" and bridge.model.identity != "mismatch")
            origin = "physical_device" if physical else ("device_firmware_simulation" if handshake else "none")
        return {"series": series, "seconds": seconds, "note": "null = invalid reading (a gap), never zero", "origin": origin}

    @r.get("/device/ports")
    def device_ports(p: Principal = Depends(need(Role.ADMIN))) -> Dict[str, Any]:
        """Lists serial ports without opening any of them."""
        try:
            from serial.tools import list_ports
        except ImportError:
            return {"ports": [], "error": "pyserial is not installed"}
        return {"ports": [{"device": x.device, "description": x.description} for x in list_ports.comports()][:64]}

    @r.post("/device/connect")
    def device_connect(p: Principal = Depends(need(Role.ADMIN)), body: ConnectIn = None) -> Dict[str, Any]:
        if body is None or not _PORT.match(body.port):
            raise HTTPException(422, "unsupported port name")
        if bridge.connected:
            raise HTTPException(409, "a serial connection is already open")
        bridge.model.expected_device_id = body.expected_device_id
        audit(p, "device_connect", port=body.port, baud=body.baud)
        if bridge.autoconnect is not None:
            bridge.autoconnect.resume()
        try:
            bridge.connect(SerialTransport(body.port, body.baud))
        except RuntimeError as e:                                  # an attempt is in progress, or the port is already owned: never a second open
            raise HTTPException(409, str(e))
        except TransportError as e:
            summary = ERROR_HELP.get(e.code, (str(e), []))[0]
            holders = possible_port_holders() if e.code == "ACCESS_DENIED" else []
            hint = f" Possible holders running (hint only, not proof): {', '.join(holders)}." if holders else ""
            raise HTTPException(502, f"{e.code}: {summary} [{e.detail}]{hint}")
        return {"state": "CONNECTING", "note": "connecting to device"}

    @r.post("/device/disconnect")
    def device_disconnect(p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        if not p.at_least(Role.ADMIN):
            raise HTTPException(403, "requires role admin")
        audit(p, "device_disconnect")
        if bridge.autoconnect is not None:
            bridge.autoconnect.pause()                              # an operator disconnect is respected: no automatic reconnect until an operator connects again
        bridge.disconnect("requested by " + p.user)
        return {"state": "DISCONNECTED"}

    @r.post("/device/commands")
    def device_command(body: CommandIn, p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        needed = Role.OPERATOR
        if body.action != "STOP" and not p.at_least(needed):
            audit(p, "denied", needed=needed.value, action=body.action)
            raise HTTPException(403, f"requires role {needed.value}")
        params: Dict[str, Any] = {}
        if body.duty_pct is not None:
            params["duty_pct"] = body.duty_pct
        if body.rpm is not None:
            params["rpm"] = body.rpm
        elif body.target_rpm is not None:
            params["rpm"] = body.target_rpm
        if body.ramp_up is not None:
            params["ramp_up"] = body.ramp_up
        if body.ramp_down is not None:
            params["ramp_down"] = body.ramp_down
        if body.duration_s is not None:
            params["duration_s"] = body.duration_s
        if body.mode is not None:
            params["mode"] = body.mode.upper()
        audit(p, "device_command_requested", action=body.action, params=params)
        rec = bridge.request_command(body.action, params, p.user, p.role)
        return rec.public()

    # ---- RFID key management: authenticated device commands (the same MAC-bound path as motor commands). None of them moves the motor.
    @r.post("/device/rfid/enroll")
    def rfid_enroll(body: RfidEnrollIn, p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        """Open a short enrolment window on the device: the first distinct card presented to the reader inside it is registered."""
        audit(p, "rfid_enroll_requested", window_s=body.window_s)
        return bridge.request_command("RFID_ENROLL", {"window_s": body.window_s}, p.user, p.role).public()

    @r.post("/device/rfid/cancel")
    def rfid_cancel(p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        audit(p, "rfid_enroll_cancelled")
        return bridge.request_command("RFID_ENROLL", {"window_s": 0}, p.user, p.role).public()

    @r.post("/device/rfid/remove")
    def rfid_remove(body: RfidRemoveIn, p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        """Remove one registered key by slot (1-8), or every key with slot 0."""
        audit(p, "rfid_key_remove_requested", slot=body.slot)
        return bridge.request_command("RFID_REMOVE", {"slot": body.slot}, p.user, p.role).public()

    @r.get("/device/diagnostics")
    def device_diagnostics(p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        snap = bridge.snapshot()
        diag = compute_physical_diagnostics(snap, bridge.model)
        return {"snapshot": snap, **diag}

    @r.post("/device/test/run")
    def device_test_run(body: TestRunIn, p: Principal = Depends(need(Role.OPERATOR))) -> Dict[str, Any]:
        snap = bridge.snapshot()
        conn_val = getattr(bridge, "connected", False)
        is_conn = conn_val() if callable(conn_val) else bool(conn_val)
        if not is_conn:
            raise HTTPException(400, "Device is disconnected")
        tid = f"test-{body.test.lower()}-{int(time.time())}"
        vals = snap.get("values", {})
        curr_sp = float((vals.get("setpoint") or {}).get("value") or 0.0)
        target = float(body.target_rpm) if body.target_rpm is not None and float(body.target_rpm) > 0 else curr_sp
        if not (0 < target <= 3000):
            # Never invent a speed to drive the motor at: an explicit target (or a current setpoint) is needed.
            raise HTTPException(400, "a target speed is needed: give target_rpm (1-3000 rpm) or set a speed first")

        started = time.time()
        cmd_rec = None
        guard = bridge.diagnostic_guard()
        if body.test == "T1":
            bridge.request_command("SET_SPEED", {"rpm": target}, p.user, p.role, diagnostic_guard=guard)
            time.sleep(1.5)
            step_target = round(target * 0.7)
            cmd_rec = bridge.request_command("SET_SPEED", {"rpm": step_target}, p.user, p.role, diagnostic_guard=guard)
            time.sleep(1.5)
        elif body.test == "T4":
            bridge.request_command("SET_SPEED", {"rpm": target}, p.user, p.role, diagnostic_guard=guard)
            time.sleep(1.5)
            cmd_rec = bridge.request_command("STOP", {}, p.user, p.role, diagnostic_guard=guard)
            time.sleep(1.5)
        elif body.test == "SWEEP":
            bridge.request_command("SET_SPEED", {"rpm": target}, p.user, p.role, diagnostic_guard=guard)
            time.sleep(1.0)
            bridge.request_command("SET_SPEED", {"rpm": round(target * 0.7)}, p.user, p.role, diagnostic_guard=guard)
            time.sleep(1.0)
            cmd_rec = bridge.request_command("SET_SPEED", {"rpm": round(target * 0.85)}, p.user, p.role, diagnostic_guard=guard)
            time.sleep(1.0)
        elif body.test in ("T3", "BASELINE", "ADAPTIVE"):
            cmd_rec = bridge.request_command("SET_SPEED", {"rpm": target}, p.user, p.role, diagnostic_guard=guard)
            time.sleep(2.0)

        hist = [h for h in list(bridge.model.history)[-30:] if h["t"] >= started]
        series = [
            {"t": h["t"] - hist[0]["t"], **{key: h.get(key) for key in ("rpm", "setpoint", "current", "voltage", "housing")}}
            for h in hist
        ]

        fresh_snap = bridge.snapshot()
        fresh_vals = fresh_snap.get("values", {})
        def reading(key: str):
            value = fresh_vals.get(key) or {}
            return value.get("value") if value.get("valid") and not value.get("stale") else None

        def mean(key: str):
            observed = [row[key] for row in series if row[key] is not None]
            return sum(observed) / len(observed) if observed else None

        return {
            "test_id": tid,
            "test": body.test,
            "status": cmd_rec.state.value if cmd_rec else "NOT_SENT",
            "command": cmd_rec.public() if cmd_rec else None,
            "series": series,
            "observations": {
                "settled_rpm": reading("rpm"),
                "mean_current": mean("current"),
                "mean_voltage": mean("voltage"),
                "housing_temp": reading("housing"),
                "vibration_g": None,
            },
            "summary": f"Device command result and recent telemetry for diagnostic test {body.test}.",
            "c1_score": None,
            "diagnosis": "No diagnosis: no anomaly or diagnosis model has been validated on physical data from this motor",
        }

    @r.get("/device/commands")
    def device_commands(p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        return {"commands": bridge.command_list()}

    discovery = DeviceDiscoveryManager()

    @r.get("/device/discover")
    def device_discover(timeout_s: float = Query(1.0, gt=0.1, le=3.0), p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        return discovery.discover(bridge=bridge, timeout_s=timeout_s)

    @r.post("/device/connect-ip")
    def device_connect_ip(body: Dict[str, Any], p: Principal = Depends(need(Role.ADMIN))) -> Dict[str, Any]:
        host = str(body.get("host") or body.get("ip") or "").strip()
        port = int(body.get("port") or 80)
        try:
            res = discovery.probe_ip(host=host, port=port, bridge=bridge)
        except ValueError as ve:
            raise HTTPException(422, str(ve))
        audit(p, "device_probe_ip", host=host, port=port, reachable=res.get("reachable"))
        return res

    @r.get("/device/wifi")
    def device_wifi(p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        snap = bridge.snapshot()
        return {
            "net_info": snap.get("net_info"),
            "wifi_link": snap.get("wifi_link"),
            "transport": snap.get("transport"),
            "session_active": bool((snap.get("session") or {}).get("active")),
        }

    @r.post("/device/wifi")
    def device_wifi_update(body: Dict[str, Any], p: Principal = Depends(need(Role.ADMIN))) -> Dict[str, Any]:
        ssid = str(body.get("ssid") or "").strip()
        password = str(body.get("password") or "")
        base_url = str(body.get("base_url") or "").strip()
        ws = bridge.snapshot().get("wifi_state") or {}
        if ws.get("supported"):
            # This overwrites the working network at once and has no way back if the new one fails. A board that can stage a change must use the staged route.
            raise HTTPException(409, {"code": "USE_STAGED_CHANGE", "message": "This board supports staged network changes, which keep the working network until the new one is verified. "
                                                                              "Use Configure Wi-Fi (Change Network) instead of the direct update."})
        ok, why = bridge.request_wifi_config(ssid, password, base_url, p.user, p.role)
        if not ok:
            raise HTTPException(409, why)
        audit(p, "device_wifi_updated", ssid=ssid, has_base_url=bool(base_url))
        return {"ok": True, "message": f"Wi-Fi credentials for {ssid!r} sent to device."}

    @r.post("/device/restart")
    def device_restart(p: Principal = Depends(need(Role.ADMIN))) -> Dict[str, Any]:
        ok, why = bridge.request_restart(p.user, p.role)
        if not ok:
            raise HTTPException(409, why)
        audit(p, "device_remote_restart")
        return {"ok": True, "message": "Remote restart command sent to device."}

    @r.get("/device/logs")
    def device_logs(limit: int = Query(300, ge=1, le=2000), search: str = Query("", max_length=120), level: str = Query("", max_length=16), p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        return {"logs": bridge.get_serial_logs(limit=limit, search=search, level=level)}

    @r.get("/device/logs/download")
    def device_logs_download(format: str = Query("txt", max_length=8), p: Principal = Depends(need(Role.VIEWER))):
        logs = bridge.get_serial_logs(limit=2000)
        if format == "jsonl":
            text = "\n".join(json.dumps(r, sort_keys=True) for r in logs)
            return PlainTextResponse(text, media_type="application/x-ndjson", headers={"Content-Disposition": "attachment; filename=torqva_device_logs.jsonl"})
        lines = [f"[{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(r['ts_unix']))}] [{r['level']}] ({r['transport']}) {r['msg']}" for r in logs]
        return PlainTextResponse("\n".join(lines), media_type="text/plain", headers={"Content-Disposition": "attachment; filename=torqva_device_logs.txt"})

    # ---------------------------------------------------------------- physical specialist data (honest until each page is redesigned)
    # These replace bodies that substituted 0 rpm / 12 V / 25 °C, invented detector and recovery results, cited a TMP102 sensor the rig does not
    # have and seeded a "VALIDATED" reference written in code (audit findings A1, A2). See intelligence/physical_pages.py and references.py.
    from torqva.intelligence import physical_pages
    from torqva.intelligence.references import ReferenceError as _RefErr
    refs = service.references

    def _ref_http(e: "_RefErr") -> HTTPException:
        return HTTPException(e.status, {"code": e.code, "message": e.message})

    @r.get("/evaluation/physical")
    def evaluation_physical(p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        """Measured performance statistics of the physical device from the in-memory history. No detector or benchmark result is claimed."""
        return physical_pages.evaluation(service.diagnostics)

    @r.get("/recovery/physical")
    def recovery_physical(p: Principal = Depends(need(Role.VIEWER))):
        """Measured before/after windows around operator-recorded interventions. No recovery verdict is computed yet."""
        return physical_pages.recovery(service.diagnostics)

    @r.post("/recovery/verify-physical")
    def recovery_verify_physical(p: Principal = Depends(need(Role.OPERATOR))):
        """Records the current before/after measured evidence on each incident with an intervention. Never declares recovery."""
        out = physical_pages.recovery(service.diagnostics)
        for c in out["cases"]:
            if c["comparison"]:
                service.diagnostics.registry.add_evidence("PHYSICAL", c["incident"], {
                    "kind": "recovery_evidence", "source": "MEASURED", "rule": "before/after", "key": f"recovery|{c['intervention']['id']}|{int(service.diagnostics.wall())}",
                    "summary": f"measured before/after windows around intervention {c['intervention']['id']} reviewed by {p.user}; no verdict computed",
                    "data": c["comparison"]}, by=p.user)
        audit(p, "physical_recovery_evidence_reviewed", cases=len(out["cases"]))
        return out

    def _capture_inputs() -> Dict[str, Any]:
        snap = bridge.snapshot()
        rows, _ = service.diagnostics._history()
        ds = snap.get("device_status") or {}
        open_active = [i for i in service.diagnostics.registry.list("PHYSICAL", open_only=True) if i.get("condition_active")]
        try:
            from torqva.telemetry.recording import recorder
            st = recorder.get_status()
            session = st.get("session_id") if st.get("active") else None
        except Exception:                                               # noqa: BLE001
            session = None
        return {"rows": rows, "physical": bool(snap.get("handshake") and snap.get("origin") == "physical_device"), "device_id": snap.get("device_id"),
                "incident_active": bool(open_active), "trip_reported": ds.get("state"), "session": session}

    @r.get("/attestation/physical/candidates")
    def att_phys_candidates(p: Principal = Depends(need(Role.VIEWER))):
        return refs.list()

    @r.get("/attestation/physical/candidates/{cid}")
    def att_phys_one(cid: str, p: Principal = Depends(need(Role.VIEWER))):
        try:
            return refs.get(cid)
        except _RefErr as e:
            raise _ref_http(e)

    @r.post("/attestation/physical/capture")
    def att_phys_capture(p: Principal = Depends(need(Role.OPERATOR))):
        """Capture a candidate from the measured history. Ineligible windows are recorded as REJECTED with every failed gate."""
        out = refs.capture(by=p.user, **_capture_inputs())
        audit(p, "physical_reference_captured", candidate=out["id"], state=out["state"])
        return out

    @r.post("/attestation/physical/candidates/{cid}/attest")
    def att_phys_attest(cid: str, body: Dict[str, Any], p: Principal = Depends(need(Role.OPERATOR))):
        """Evaluate a prepared candidate on held-out data (VALIDATED or REJECTED). The requester is recorded and cannot override a failure."""
        try:
            out = refs.evaluate(cid, p.user)
        except _RefErr as e:
            raise _ref_http(e)
        audit(p, "physical_reference_evaluated", candidate=cid, state=out["state"])
        return out

    @r.post("/attestation/physical/candidates/{cid}/reject")
    def att_phys_reject(cid: str, body: Dict[str, Any], p: Principal = Depends(need(Role.OPERATOR))):
        try:
            out = refs.reject(cid, p.user, str((body or {}).get("reason", "")))
        except _RefErr as e:
            raise _ref_http(e)
        audit(p, "physical_reference_rejected", candidate=cid)
        return out

    @r.post("/attestation/physical/candidates/{cid}/revoke")
    def att_phys_revoke(cid: str, body: Dict[str, Any], p: Principal = Depends(need(Role.OPERATOR))):
        try:
            out = refs.revoke(cid, p.user, str((body or {}).get("reason", "")))
        except _RefErr as e:
            raise _ref_http(e)
        audit(p, "physical_reference_revoked", candidate=cid)
        return out

    @r.get("/attestation/physical/references")
    def att_phys_refs(p: Principal = Depends(need(Role.VIEWER))):
        return refs.status()

    @r.post("/attestation/physical/references/{version}/activate")
    def att_phys_activate(version: int, body: Dict[str, Any], p: Principal = Depends(need(Role.OPERATOR))):
        try:
            out = refs.activate(version, p.user, str((body or {}).get("reason", "")))
        except _RefErr as e:
            raise _ref_http(e)
        audit(p, "physical_reference_activated", version=version)
        return out

    @r.post("/attestation/physical/references/rollback")
    def att_phys_rollback(body: Dict[str, Any], p: Principal = Depends(need(Role.OPERATOR))):
        out = refs.rollback(p.user, str((body or {}).get("reason", "")))
        audit(p, "physical_reference_rollback", to=out.get("active_version"))
        return out

    @r.get("/attestation/physical/warmup")
    def att_phys_warmup_status(p: Principal = Depends(need(Role.VIEWER))):
        return {"active": refs.collecting is not None, "info": refs.collecting, "readiness": refs.readiness()}

    @r.post("/attestation/physical/warmup/start")
    def att_phys_warmup_start(body: Dict[str, Any], p: Principal = Depends(need(Role.OPERATOR))):
        info = refs.start_collecting(p.user, str((body or {}).get("note", "")))
        audit(p, "physical_reference_collecting")
        return {"active": True, "info": info, "readiness": refs.readiness()}

    @r.post("/attestation/physical/warmup/end")
    def att_phys_warmup_end(p: Principal = Depends(need(Role.OPERATOR))):
        """Ends the collecting window and captures it as a candidate (eligibility gates applied)."""
        if refs.collecting is None:
            raise HTTPException(409, {"code": "NOT_COLLECTING", "message": "no collecting window is open"})
        out = refs.capture(by=p.user, **_capture_inputs())
        audit(p, "physical_reference_captured", candidate=out["id"], state=out["state"])
        return {"active": False, "candidate": out, "readiness": refs.readiness()}

    # ---- device link: the ESP32's own WebSocket over TLS (reached only through scripts/development/ota_https_gateway.py; this backend listens on 127.0.0.1).
    # No bearer token: a device has none. Authentication is the device protocol's own mutual challenge-response with the per-device key, run by the bridge
    # exactly as on USB; a link that does not complete it within dl.LINK_AUTH_TIMEOUT_S is closed. See torqva/device_link.py.
    from torqva.device import device_link as dl
    from torqva.device.device_link import DeviceLinkManager, WsTransport, link_enabled
    if getattr(bridge, "link", None) is None:
        bridge.link = DeviceLinkManager(bridge)
    links: DeviceLinkManager = bridge.link

    @r.websocket("/device/link")
    async def device_link(websocket: WebSocket):
        if not link_enabled():
            await websocket.close(code=4404)                       # Wi-Fi device links are off (TORQVA_DEVICE_LINK=1 enables them; never in dev:sim)
            return
        peer = websocket.client.host if websocket.client else "?"
        fwd = websocket.headers.get("x-forwarded-for", "")
        remote = fwd.split(",")[0].strip() if peer in ("127.0.0.1", "::1") and fwd else peer   # the gateway is the only local peer that forwards
        await websocket.accept()
        ok, why = await asyncio.to_thread(links.admit, remote)
        if not ok:
            await websocket.close(code=4409, reason=why[:120])
            return
        tr = WsTransport(asyncio.get_running_loop(), remote)
        if why == dl.STANDBY:
            tr.mode = "standby"                                    # USB holds the command session: nothing is sent on this link until it is promoted
        else:
            try:
                await asyncio.to_thread(bridge.connect, tr)
            except (RuntimeError, TransportError) as e:
                await websocket.close(code=4409, reason=str(e)[:120])
                return
        links.attached(tr)
        reason = "closed by the device"

        async def sender():
            while True:
                item = await tr.next_batch(dl.LINK_MAX_MSG - 24)     # several lines per message, always below the board's 1024-byte receive limit
                if item is None:
                    return
                await websocket.send_text(item)

        async def watchdog():
            loop = asyncio.get_running_loop()
            t0 = loop.time()
            while True:
                await asyncio.sleep(0.5)
                if links.silent(tr):
                    return f"no data from the device for {dl.LINK_SILENT_S:.0f} s (dead link)"
                if tr.mode == "standby":
                    ch = links.standby_challenge(tr)
                    if ch is not None:
                        try:
                            tr.write(ch.encode("utf-8"))            # the only write a standby link ever gets (identity proof; no session effect)
                        except TransportError:
                            pass
                    if await asyncio.to_thread(links.try_promote, tr):
                        t0 = loop.time()                           # the authentication deadline starts at promotion
                    continue
                current = getattr(bridge, "_transport", None) is tr
                if not current:
                    return "replaced or disconnected by the backend"
                # The session is renewed about every 10 minutes (a new hello ~30 s before it expires); for the ~0.5 s of that handshake no session is active.
                # Measured on RIG-1 (27 Nov, 16:27:37): checking "is a session active right now" closed a healthy link at exactly such a renewal. The deadline
                # is therefore for a CONTINUOUS absence of a session: t0 restarts every time one is active.
                if await asyncio.to_thread(bridge.session_active):
                    t0 = loop.time()
                elif loop.time() - t0 > dl.LINK_AUTH_TIMEOUT_S:
                    return "no authenticated session (device key handshake did not complete)"

        async def receiver():
            while True:
                text = await websocket.receive_text()
                if len(text) > dl.LINK_MAX_MSG:
                    return "message too large"
                tr.last_rx, tr.rx_msgs = time.monotonic(), tr.rx_msgs + 1
                if tr.mode == "standby":
                    links.standby_feed(tr, text)
                else:
                    tr.feed(text)

        tasks = [asyncio.create_task(c) for c in (sender(), watchdog(), receiver())]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for t in done:
                try:
                    reason = t.result() or reason
                except WebSocketDisconnect:
                    reason = "closed by the device"
                except Exception as e:                             # noqa: BLE001 - any socket error ends this link only
                    reason = f"link error: {type(e).__name__}"
        finally:
            for t in tasks:
                t.cancel()
            tr.gone(reason)
            links.detached(tr, reason)
            try:
                await websocket.close(code=1000)
            except RuntimeError:
                pass

    # ---- read-only WebSocket (authentication by first message: browsers cannot set headers on a WebSocket)
    @r.websocket("/ws")
    async def ws(websocket: WebSocket):
        origin = websocket.headers.get("origin")
        allowed = [o.strip() for o in os.environ.get("TORQVA_CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(",") if o.strip() and o.strip() != "*"]
        host = websocket.headers.get("host", "")
        if origin and origin not in allowed and not origin.endswith("//" + host):
            await websocket.close(code=4403)                       # cross-site WebSocket from an unlisted origin
            return
        await websocket.accept()
        if not auth.configured:
            await websocket.close(code=4503)
            return
        try:
            raw = await asyncio.wait_for(websocket.receive_text(), WS_AUTH_TIMEOUT_S)
            if len(raw) > WS_MAX_CLIENT_MSG:
                raise ValueError("oversize")
            msg = json.loads(raw)
            token = msg.get("token") if isinstance(msg, dict) and msg.get("type") == "auth" else None
            principal = auth.authenticate(token) if isinstance(token, str) else None
        except (asyncio.TimeoutError, ValueError, WebSocketDisconnect):
            principal = None
        if principal is None:
            try:
                await websocket.close(code=4401)
            except RuntimeError:
                pass
            return
        client = bridge.hub.subscribe()
        try:
            await websocket.send_json({"type": "snapshot", "data": bridge.snapshot(), "commands": bridge.command_list()[:20]})

            async def sender():
                while True:
                    await asyncio.sleep(WS_PUSH_INTERVAL_S)
                    for ev in client.drain(include_telemetry=True):
                        await websocket.send_json(ev)

            async def receiver():
                while True:
                    text = await websocket.receive_text()
                    try:
                        m = json.loads(text) if len(text) <= WS_MAX_CLIENT_MSG else None
                    except ValueError:
                        m = None
                    if not isinstance(m, dict) or m.get("type") != "ping":
                        await websocket.close(code=4400)           # the socket is read-only: anything else (including commands) is refused
                        return
                    await websocket.send_json({"type": "pong"})

            tasks = [asyncio.create_task(sender()), asyncio.create_task(receiver())]
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
            for t in done:
                t.exception()
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            bridge.hub.unsubscribe(client)
