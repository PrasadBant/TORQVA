"""Hardware diagnostics: a passive, non-motion check, honest link-quality figures, structured logs and a bounded connection recovery.

Nothing in this module sends a motion command, opens a serial port by itself, flashes anything or writes to the board. ``run_check`` reads the bridge snapshot and the
registry; it adds no traffic. Every metric says how it is measured, and a metric the firmware or the link does not provide is ``None`` ("not reported"), never 0.
"""
from __future__ import annotations

import csv
import io
import json
import re
import time
from typing import Any, Callable, Dict, List, Optional

from torqva.access.hardening import spreadsheet_safe


PASS, WARN, FAIL, INFO, NOT_TESTED = "pass", "warn", "fail", "info", "not_tested"
TELEMETRY_FRESH_S = 3.0

_SECRET = re.compile(r"(?i)\b(pass(?:word|phrase)?|psk|secret|token|key|hmac|sk|bearer)\b\s*[=:]\s*\S+")
_BEARER = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{6,}")
_BLOB = re.compile(r"\b[A-Za-z0-9+/=_-]{40,}\b")


def redact(text: Any) -> str:
    """Remove anything that looks like a credential or key from a log line before it leaves the backend."""
    s = str(text)
    s = _BEARER.sub(lambda m: m.group(1) + " [redacted]", s)
    s = _SECRET.sub(lambda m: m.group(1) + "=[redacted]", s)
    return _BLOB.sub("[redacted]", s)


def _chk(cid: str, label: str, status: str, summary: str, *, how: str, detail: str = "", next_step: str = "", stage: str = "components") -> Dict[str, Any]:
    return {"id": cid, "label": label, "status": status, "summary": summary, "how": how, "detail": detail, "next_step": next_step, "stage": stage}


# --------------------------------------------------------------------------------------------------------------------------------------------------
# Link quality
# --------------------------------------------------------------------------------------------------------------------------------------------------
def comms_health(snap: Dict[str, Any], autoconnect: Optional[Dict[str, Any]] = None, now: Optional[float] = None) -> Dict[str, Any]:
    """Measured communication facts. Each metric: value (None = not reported), unit, and how it is obtained."""
    now = time.time() if now is None else now
    tr = snap.get("transport") or None
    kind = tr.get("kind") if tr else None
    since = tr.get("since") if tr else None
    c = snap.get("counters") or {}
    lq = snap.get("link_quality") or {}
    rtt = lq.get("heartbeat_rtt_ms")
    net = snap.get("net_info") or {}
    wl = snap.get("wifi_link") or {}
    frames = c.get("frames")
    missing = c.get("missing")
    sent, acked = lq.get("heartbeats_sent"), lq.get("heartbeats_acked")
    rssi = net.get("rssi") if kind == "wifi" or net.get("rssi") not in (None, 0) else None
    last_cmd = (snap.get("command_status") or {}).get("updated_unix") if isinstance(snap.get("command_status"), dict) else None
    sess = snap.get("session") or {}
    loss_t = (100.0 * missing / (frames + missing)) if isinstance(frames, int) and isinstance(missing, int) and (frames + missing) > 0 else None
    # Heartbeats still in flight are not losses: allow the most recent one.
    loss_h = (100.0 * max(0, sent - acked - 1) / sent) if isinstance(sent, int) and isinstance(acked, int) and sent >= 5 else None
    m = lambda value, unit, how, extra=None: {"value": value, "unit": unit, "how": how, **(extra or {})}     # noqa: E731
    return {
        "active_transport": m(kind, None, "the transport the backend is reading and writing right now"),
        "connection_duration_s": m(None if not since else max(0.0, round(now - float(since), 1)), "s", "time since the active transport was attached"),
        "last_packet_age_s": m(snap.get("telemetry_age_s") if snap.get("telemetry_age_s") is None else round(float(snap["telemetry_age_s"]), 2), "s", "time since the newest telemetry frame arrived"),
        "last_command_response_unix": m(last_cmd, "unix", "time of the newest command acknowledgement from the device"),
        "latency_ms": m(rtt, "ms", "heartbeat round trip: host sends an authenticated heartbeat, the device acknowledges; includes the device's loop time. Needs an active session.",
                        {"samples": (rtt or {}).get("samples") if isinstance(rtt, dict) else None}),
        "telemetry_loss_pct": m(None if loss_t is None else round(loss_t, 2), "%", "frames the device numbered but the host never received: missing / (received + missing), from the sequence counter"),
        "heartbeat_loss_pct": m(None if loss_h is None else round(loss_h, 2), "%", "authenticated heartbeats the host sent that were never acknowledged (the newest one may still be in flight)"),
        "sequence_gaps": m(c.get("gaps") if snap.get("handshake") else None, "count", "times the frame sequence number jumped forward since this device connected"),
        "device_restarts": m(c.get("restarts") if snap.get("handshake") else None, "count", "times the sequence number went backwards (the board restarted)"),
        "wifi_rssi_dbm": m(rssi, "dBm", "signal strength the BOARD reports for its own Wi-Fi link (net_info frame); not measured by the laptop"),
        "reconnection_attempts": m((wl.get("attempts") if wl else None), "count",
                                   "Wi-Fi device-link connection attempts seen by the backend" + ("" if not autoconnect else f"; USB auto-connect attempts: {autoconnect.get('attempts')}"),
                                   {"usb_autoconnect_attempts": (autoconnect or {}).get("attempts")}),
        "authentication": m({"state": sess.get("state"), "active": bool(sess.get("active")), "expires_in_s": sess.get("expires_in_s")}, None, "the per-device key session with the board"),
    }


# --------------------------------------------------------------------------------------------------------------------------------------------------
# Hardware check (passive)
# --------------------------------------------------------------------------------------------------------------------------------------------------
def run_check(snap: Dict[str, Any], inventory: Dict[str, Any], pins: Dict[str, Any], comms: Dict[str, Any], readiness: Optional[Dict[str, Any]] = None,
              operating_config_confirmed: Optional[bool] = None, now: Optional[float] = None) -> Dict[str, Any]:
    """Evaluate the supported non-motion checks from what the backend already knows. Adds no traffic; the motor is never involved."""
    now = time.time() if now is None else now
    checks: List[Dict[str, Any]] = []
    tr = snap.get("transport") or None
    kind = tr.get("kind") if tr else None
    handshake = bool(snap.get("handshake"))
    sess = snap.get("session") or {}
    wl = snap.get("wifi_link") or {}

    # --- stage 1: connection
    if kind == "usb" and handshake:
        checks.append(_chk("usb", "USB communication", PASS, f"USB link up on {tr.get('port') or 'a serial port'} and the device handshake was received.", how="a valid TORQVA status frame arrived over the serial port", stage="connection"))
    elif kind == "usb":
        checks.append(_chk("usb", "USB communication", FAIL, "The serial port is open but no valid TORQVA handshake has arrived.", how="a valid TORQVA status frame arrived over the serial port",
                           detail=str((snap.get("error") or {}).get("message") or ""), next_step="Check that the board runs TORQVA firmware and that the right connector (CH343 UART or native USB) is used.", stage="connection"))
    else:
        checks.append(_chk("usb", "USB communication", INFO if kind == "wifi" else NOT_TESTED, "USB is not the active transport." if kind == "wifi" else "No USB link is open.",
                           how="whether the serial port is open and handshaken", next_step="" if kind == "wifi" else "Choose a COM port in Connections and press Connect USB.", stage="connection"))
    if kind == "wifi":
        rd = readiness or {}
        ok = bool(rd.get("ready"))
        checks.append(_chk("wifi", "Wireless communication", PASS if ok else WARN, "Authenticated Wi-Fi link is routing commands." if ok else f"Wi-Fi link attached but not command-ready: {rd.get('label') or 'unknown state'}.",
                           how="the device's TLS WebSocket is attached, handshaken and its key session is active", detail="; ".join(rd.get("reasons") or []), stage="connection"))
    elif wl.get("enabled"):
        sb = wl.get("standby")
        checks.append(_chk("wifi", "Wireless communication", INFO, ("A Wi-Fi standby link is attached." if sb else "Wi-Fi device links are accepted; none is attached."),
                           how="whether the device's WebSocket is attached to the backend", next_step="" if sb else "The board joins the Wi-Fi network by itself; if it does not appear, check Saved networks.", stage="connection"))
    else:
        checks.append(_chk("wifi", "Wireless communication", NOT_TESTED, "Wi-Fi device links are not enabled in this backend (TORQVA_DEVICE_LINK is not set).", how="backend configuration", stage="connection"))
    ident = str(snap.get("identity") or "unknown")
    if not handshake:
        checks.append(_chk("identity", "Device identity", NOT_TESTED, "No device is connected.", how="the device id in the status frame and the keyed identity proof", stage="connection"))
    elif ident == "mismatch":
        checks.append(_chk("identity", "Device identity", FAIL, "The connected device is not the expected one.", how="device id compared with the expected id", next_step="Connect the intended board or clear the expected device id.", stage="connection"))
    elif ident == "verified":
        checks.append(_chk("identity", "Device identity", PASS, f"{snap.get('device_id')} identity is proven ({snap.get('identity_source') or 'key'}).", how="the keyed identity proof or the configured expected id", stage="connection"))
    else:
        checks.append(_chk("identity", "Device identity", WARN, f"{snap.get('device_id')} is claimed in the status frame but not proven.", how="the keyed identity proof", next_step="Authentication proves it once the session is active.", stage="connection"))
    if not handshake:
        checks.append(_chk("auth", "Authentication", NOT_TESTED, "No device is connected.", how="the per-device key session", stage="connection"))
    elif sess.get("active"):
        checks.append(_chk("auth", "Authentication", PASS, "Authenticated session is active.", how="the per-device key session with the board", stage="connection"))
    elif not sess.get("key_provisioned"):
        checks.append(_chk("auth", "Authentication", FAIL, "No device key is provisioned on this computer for this board.", how="the per-device key session with the board", detail=str(sess.get("error") or ""),
                           next_step="Provision the device key (USB, once) before commands can be authenticated.", stage="connection"))
    else:
        checks.append(_chk("auth", "Authentication", WARN, f"The session is not active ({sess.get('state')}).", how="the per-device key session with the board", detail=str(sess.get("error") or ""),
                           next_step="Recover Connection restarts authentication while the drive is idle.", stage="connection"))
    age = snap.get("telemetry_age_s")
    if not handshake:
        checks.append(_chk("telemetry", "Telemetry freshness", NOT_TESTED, "No device is connected.", how="age of the newest telemetry frame", stage="connection"))
    elif snap.get("telemetry_fresh"):
        checks.append(_chk("telemetry", "Telemetry freshness", PASS, f"Telemetry is fresh ({age:.1f} s old)." if isinstance(age, (int, float)) else "Telemetry is fresh.", how="age of the newest telemetry frame", stage="connection"))
    else:
        checks.append(_chk("telemetry", "Telemetry freshness", FAIL, "Telemetry is stale: the device stopped sending, or the link is down.", how="age of the newest telemetry frame",
                           next_step="Recover Connection, or check power and the cable.", stage="connection"))

    # --- stage 2: components
    live = inventory["device"]["live"]
    sens = [i for i in inventory["items"] if i["kind"] == "sensor"]
    if not live:
        checks.append(_chk("sensors", "Sensor response", NOT_TESTED, "No fresh device data, so no sensor can be assessed. Last known states are stale, not faulty.", how="the firmware's sensor-health states and reading validity", stage="components"))
    else:
        bad = [i for i in sens if i["state"] in ("unresponsive", "invalid_readings", "unidentified")]
        wait = [i for i in sens if i["state"] in ("awaiting_motion", "awaiting_measurement")]
        okc = [i for i in sens if i["state"] in ("signal_valid", "responding")]
        if bad:
            checks.append(_chk("sensors", "Sensor response", FAIL, "; ".join(f"{i['short']}: {i['state_label'].lower()}" for i in bad) + ".", how="the firmware's sensor-health states and reading validity",
                               detail="The firmware cannot tell a disconnected sensor from a wiring, power or part fault.", next_step="Check the wiring and supply of the named sensor(s) with power isolated.", stage="components"))
        elif wait:
            checks.append(_chk("sensors", "Sensor response", WARN if len(okc) == 0 else INFO, f"{len(okc)} of {len(sens)} sensors responding; " + "; ".join(f"{i['short']}: {i['state_label'].lower()}" for i in wait) + ".",
                               how="the firmware's sensor-health states and reading validity", detail="The Hall sensor can only show a signal while the shaft turns; a hardware check never starts the motor.", stage="components"))
        else:
            checks.append(_chk("sensors", "Sensor response", PASS, f"All {len(okc)} measuring sensors are responding with valid readings.", how="the firmware's sensor-health states and reading validity", stage="components"))
    rc = next((i for i in inventory["items"] if i["id"] == "rc522"), None)
    if not live:
        checks.append(_chk("peripherals", "Peripheral communication", NOT_TESTED, "No fresh device data.", how="RC522 probe result reported by the firmware", stage="components"))
    elif rc and rc["state"] == "detected":
        checks.append(_chk("peripherals", "Peripheral communication", PASS, "RC522 reader answered its SPI probe. The display, LEDs and buzzer are output-only: their presence cannot be confirmed from software.", how="RC522 probe result reported by the firmware", stage="components"))
    elif rc and rc["state"] == "unresponsive":
        checks.append(_chk("peripherals", "Peripheral communication", FAIL, "RC522 reader did not answer its SPI probe.", how="RC522 probe result reported by the firmware", next_step="Check the five SPI wires and the 3.3 V supply with power isolated.", stage="components"))
    else:
        checks.append(_chk("peripherals", "Peripheral communication", INFO, "RC522 reader health is not determined yet.", how="RC522 probe result reported by the firmware", stage="components"))
    findings = [f for f in pins["findings"] if f["level"] in ("error", "warning")]
    sync = inventory["sync"]
    cons_bad = bool(findings) or sync.get("firmware_matches_source") is False or sync.get("wiring_id_matches_source") is False
    parts = []
    if findings:
        parts += [f["text"] for f in findings[:3]]
    if sync.get("firmware_matches_source") is False:
        parts.append(f"running firmware {sync['running_firmware']} differs from the source {sync['source_firmware']}: the pin table shown is the SOURCE, not necessarily what runs")
    if sync.get("wiring_id_matches_source") is False:
        parts.append(f"running wiring id {sync['running_wiring_id']} differs from the source {sync['source_wiring_id']}")
    if operating_config_confirmed is False and handshake:
        parts.append("the approved operating limits are not confirmed on the device")
    checks.append(_chk("config", "Configuration consistency", WARN if cons_bad or (operating_config_confirmed is False and handshake) else PASS,
                       "; ".join(parts) if parts else "The pin table has no conflicts and the running firmware matches the source." if handshake else "The pin table has no conflicts. The running firmware was not compared (no device).",
                       how="pin-table analysis of the firmware source, and the running firmware version / wiring id against the source", stage="components"))
    lat = comms["latency_ms"]["value"]
    if isinstance(lat, dict):
        checks.append(_chk("latency", "Communication latency", PASS if lat["p95"] < 250 else WARN, f"Heartbeat round trip median {lat['median']} ms, 95th percentile {lat['p95']} ms ({lat['samples']} samples).",
                           how=comms["latency_ms"]["how"], stage="components"))
    else:
        checks.append(_chk("latency", "Communication latency", NOT_TESTED, "No heartbeat round trip has been measured yet (needs an active authenticated session).", how=comms["latency_ms"]["how"], stage="components"))
    tl, hl = comms["telemetry_loss_pct"]["value"], comms["heartbeat_loss_pct"]["value"]
    if tl is None and hl is None:
        checks.append(_chk("loss", "Packet loss", NOT_TESTED, "Not enough traffic has been counted yet.", how=comms["telemetry_loss_pct"]["how"], stage="components"))
    else:
        worst = max(v for v in (tl, hl) if v is not None)
        checks.append(_chk("loss", "Packet loss", PASS if worst < 1.0 else (WARN if worst < 5.0 else FAIL),
                           f"Telemetry loss {'not measurable' if tl is None else f'{tl}%'}; heartbeat loss {'not measurable' if hl is None else f'{hl}%'}.", how=comms["telemetry_loss_pct"]["how"] + "; " + comms["heartbeat_loss_pct"]["how"],
                           detail=f"sequence gaps: {comms['sequence_gaps']['value']}", stage="components"))
    ds = snap.get("safety_state")
    health = []
    if snap.get("stop_reason"):
        health.append(f"last stop reason: {snap['stop_reason']}")
    net = snap.get("net_info") or {}
    if net.get("heap") is not None:
        health.append(f"free heap {net['heap']} B")
    if net.get("reset_reason"):
        health.append(f"last reset: {net['reset_reason']}")
    if not handshake:
        checks.append(_chk("health", "Device health", NOT_TESTED, "No device is connected.", how="safety state and the board's own health report", stage="components"))
    else:
        checks.append(_chk("health", "Device health", WARN if ds not in (None, "READY", "IDLE", "RUNNING", "NORMAL", "OK") and str(ds).upper().startswith(("TRIP", "FAULT", "EMERGENCY", "LATCHED")) else PASS,
                           f"Safety state {ds or 'not reported'}" + ("; " + "; ".join(health) if health else "") + ".", how="safety state and the board's own health report", stage="components"))

    # --- stage 3: evaluation
    counts = {k: sum(1 for c in checks if c["status"] == k) for k in (PASS, WARN, FAIL, INFO, NOT_TESTED)}
    # A host-side pass (the pin table) says nothing about the hardware: with no handshaken device the overall result is never PASS.
    overall = FAIL if counts[FAIL] else (WARN if counts[WARN] else (PASS if (counts[PASS] and handshake) else NOT_TESTED))
    problems = [c for c in checks if c["status"] in (FAIL, WARN)]
    return {"at": now, "overall": overall, "counts": counts, "checks": checks,
            "stages": [{"name": "Checking connection", "ids": [c["id"] for c in checks if c["stage"] == "connection"]},
                       {"name": "Checking components", "ids": [c["id"] for c in checks if c["stage"] == "components"]},
                       {"name": "Evaluating results", "ids": []}],
            "summary": ("No problems found in what could be checked." if overall == PASS else
                        "; ".join(f"{c['label']}: {c['summary']}" for c in problems[:3]) if problems else "Nothing could be checked: no device is connected."),
            "motor_started": False, "traffic_sent": False,
            "not_verified": ["Wiring and connector contacts (a hardware check cannot see them)", "Hall pulses while the shaft is stopped (needs the motor to run: start it deliberately from Live Monitor)",
                             "Reference accuracy of any sensor (needs an external instrument: Sensor Calibration)", "Output-only parts: BTS7960, SH1106 display, LEDs, buzzer",
                             "The board model and the running image's pin table"]}


# --------------------------------------------------------------------------------------------------------------------------------------------------
# Logs
# --------------------------------------------------------------------------------------------------------------------------------------------------
def build_logs(snap: Dict[str, Any], watch_events: List[Dict[str, Any]], device_logs: List[Dict[str, Any]], jobs: List[Dict[str, Any]], *, admin: bool, limit: int = 300,
               search: str = "", types: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """One structured, redacted, newest-first log of hardware, transport, provisioning and (admin only) device-console events."""
    rows: List[Dict[str, Any]] = []
    for e in watch_events:
        rows.append({"at": e["at"], "type": e["type"], "source": "hardware", "device_id": e.get("device_id"), "transport": e.get("transport"), "component": e.get("component"),
                     "text": redact(e["text"]), "error": None, "recovery": None, "detail": redact("; ".join(e.get("evidence") or []))})
    for e in (snap.get("wifi_link") or {}).get("events", []) or []:
        rows.append({"at": e.get("at"), "type": "link_" + str(e.get("kind")), "source": "transport", "device_id": snap.get("device_id"), "transport": "wifi", "component": None,
                     "text": redact(f"{e.get('kind')}" + (f" from {e.get('remote')}" if e.get("remote") else "")), "error": redact(e.get("reason")) if e.get("reason") else None, "recovery": None, "detail": ""})
    for j in jobs:
        rows.append({"at": j.get("finished_at") or j.get("started_at") or j.get("created_at"), "type": "network_" + str(j.get("kind") or "job"), "source": "provisioning", "device_id": j.get("device_id"),
                     "transport": "wifi", "component": None, "text": redact(f"Wi-Fi {j.get('kind') or 'job'} to '{j.get('ssid')}': {j.get('state')}"),
                     "error": redact(j.get("error")) if j.get("error") else None, "recovery": redact(j.get("recovery") or j.get("detail") or "") or None, "detail": redact(j.get("message") or "")})
    if admin:
        for r in device_logs:
            rows.append({"at": r.get("ts_unix"), "type": "console_" + str(r.get("level", "info")).lower(), "source": "device console", "device_id": snap.get("device_id"), "transport": r.get("transport"),
                         "component": None, "text": redact(r.get("msg", "")), "error": None, "recovery": None, "detail": ""})
    rows = [r for r in rows if r["at"]]
    if types:
        rows = [r for r in rows if r["source"] in types]
    q = search.strip().lower()
    if q:
        rows = [r for r in rows if q in json.dumps(r).lower()]
    rows.sort(key=lambda r: r["at"], reverse=True)
    return rows[:limit]


def export_logs(rows: List[Dict[str, Any]], fmt: str) -> "tuple[str, str, str]":
    # Redacted again at the door: an export is the one place a log leaves the backend, so it does not rely on every producer having redacted.
    rows = [{k: (redact(v) if isinstance(v, str) else v) for k, v in r.items()} for r in rows]
    if fmt == "csv":
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\n")
        w.writerow(["time", "type", "source", "device_id", "transport", "component", "text", "error", "recovery"])
        for r in rows:
            w.writerow([spreadsheet_safe(c) for c in (time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r["at"])), r["type"], r["source"], r["device_id"] or "", r["transport"] or "", r["component"] or "",
                                                      r["text"], r["error"] or "", r["recovery"] or "")])
        return buf.getvalue(), "text/csv", "torqva_hardware_log.csv"
    return "\n".join(json.dumps(r, sort_keys=True) for r in rows), "application/x-ndjson", "torqva_hardware_log.jsonl"


# --------------------------------------------------------------------------------------------------------------------------------------------------
# Recovery
# --------------------------------------------------------------------------------------------------------------------------------------------------
def recovery_plan(snap: Dict[str, Any], readiness: Optional[Dict[str, Any]], autoconnect: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """What Recover Connection would do from the current state, in order, and why. Pure: no side effects."""
    steps: List[Dict[str, str]] = []
    rd = readiness or {}
    if rd.get("ready"):
        return {"needed": False, "state": rd.get("state"), "steps": [], "note": "The connection is command-ready; there is nothing to recover."}
    tr = snap.get("transport")
    idle = str(snap.get("drive") or "IDLE").upper() == "IDLE"
    if not tr:
        if autoconnect and autoconnect.get("paused"):
            steps.append({"id": "resume_autoconnect", "text": "Lift the pause left by your manual Disconnect so the board can be reconnected (you asked to recover)."})
        steps.append({"id": "usb_connect", "text": "Open the single USB-serial board if exactly one is plugged in."})
        steps.append({"id": "discover", "text": "Look for the board on the network (mDNS) and report whether it is reachable."})
    elif not snap.get("handshake"):
        steps.append({"id": "discover", "text": "The link is open but silent: look for the board on the network and report."})
    elif not (snap.get("session") or {}).get("active"):
        steps.append({"id": "reauth", "text": "Restart the authenticated session" + ("" if idle else " (skipped while the drive is running: a new session would stop it)") + "."})
    elif not snap.get("telemetry_fresh"):
        steps.append({"id": "discover", "text": "Telemetry is stale: look for the board on the network and report."})
    return {"needed": True, "state": rd.get("state"), "steps": steps,
            "never": ["flash or replace firmware", "send any motion command", "replay a command from before the interruption", "change the saved Wi-Fi network"]}


def run_recovery(service: Any, user: str, *, discover: Optional[Callable[[], Dict[str, Any]]] = None, record: Optional[Callable[[str, str, List[str]], None]] = None,
                 wait: Callable[[float], None] = time.sleep, window_s: float = 6.0) -> Dict[str, Any]:
    """Bounded, non-motion recovery. Returns what was tried and the verified result. Never flashes, never sends motion."""
    bridge = service.bridge
    ac = bridge.autoconnect
    log: List[Dict[str, Any]] = []
    snap = bridge.snapshot()
    plan = recovery_plan(snap, snap.get("readiness"), ac.status() if ac else None)
    if not plan["needed"]:
        return {"recovered": True, "attempted": [], "state": plan["state"], "message": plan["note"]}

    def step(sid: str, ok: Optional[bool], text: str) -> None:
        log.append({"id": sid, "ok": ok, "text": text})
        if record:
            record("recovery_step", f"{sid}: {text}", [f"result {ok}"])

    for s in plan["steps"]:
        sid = s["id"]
        if sid == "resume_autoconnect" and ac is not None:
            ac.resume()
            step(sid, True, "USB auto-connect resumed at your request.")
        elif sid == "usb_connect" and ac is not None:
            if bridge.connected:
                step(sid, True, "a link is already open")
            else:
                tried = ac.try_once()
                step(sid, bool(tried and bridge.connected), "connected to the USB-serial board." if (tried and bridge.connected) else (ac.last_error or "no single USB-serial board is available to open."))
        elif sid == "discover":
            try:
                res = (discover or (lambda: {}))()
                found = res.get("devices") or res.get("found") or []
                step(sid, bool(found), f"the board answered on the network at {', '.join(str(d.get('ip') or d.get('host')) for d in found[:2])}." if found else "the board was not seen on the network.")
            except Exception as e:                          # discovery is advisory
                step(sid, None, f"network discovery could not run ({type(e).__name__}).")
        elif sid == "reauth":
            ok, why = bridge.retry_authentication()
            step(sid, ok, why)
    t_end = time.monotonic() + window_s
    snap2 = bridge.snapshot()
    while time.monotonic() < t_end and not (snap2.get("readiness") or {}).get("ready"):
        wait(0.5)
        snap2 = bridge.snapshot()
    rd = snap2.get("readiness") or {}
    recovered = bool(rd.get("ready"))
    return {"recovered": recovered, "attempted": log, "state": rd.get("state"), "state_label": rd.get("label"),
            "message": "Connection recovered and verified command-ready." if recovered else
            ("Not recovered: " + (" ".join(rd.get("reasons") or []) or "the device did not come back within the window.")),
            "next_step": "" if recovered else _next_step(snap2, ac),
            "motor_started": False}


def _next_step(snap: Dict[str, Any], ac: Optional[Any]) -> str:
    if not snap.get("transport"):
        return "No link could be opened. Check that the board is powered and, for USB, that the cable and COM port are present; for Wi-Fi, that the board can reach the network (Saved networks)."
    if not (snap.get("session") or {}).get("key_provisioned"):
        return "Provision the device key over USB once; wireless and authenticated control need it."
    return "If the board stays silent, power-cycle it; the link re-establishes by itself and nothing is replayed."
