"""Normal physical command submission and diagnostic preemption."""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Any, Dict, Optional

from torqva.access.auth import manual_command_denial
from torqva.control.commands import CmdState, CommandRecord, validate_motion_parameters
from torqva.models.schemas import Role
from torqva.safety.operating_policy import clamp_pwm_request
from torqva.telemetry.device_state import Conn
from torqva.telemetry.recording import recorder

log = logging.getLogger("torqva.control")

if TYPE_CHECKING:
    from torqva.device.serial_bridge import DeviceBridge


def submit_manual_command(bridge: DeviceBridge, action: str, params: Optional[Dict[str, Any]], user: str, role: Role, diagnostic_guard: Optional[tuple]) -> CommandRecord:
    transport = bridge._transport
    params = dict(params or {})
    if action in ("MAINTAIN_SPEED", "REDUCE_SPEED", "APPLY_RECOMMENDATION"):
        action = "SET_SPEED"
    elif action in ("STOP_MOTOR", "HALT"):
        action = "STOP"
    if action == "SET_SPEED" and "rpm" not in params:
        if "target_rpm" in params:
            params["rpm"] = params["target_rpm"]
        elif "target" in params:
            params["rpm"] = params["target"]
    rec = bridge._record(action, params, user, role)
    if action not in ("STOP", "START", "SET_SPEED", "SET_PWM", "SET_RAMP", "RESET_ESTOP", "SET_OPMODE", "RFID_ENROLL", "RFID_REMOVE"):
        return bridge._reject(rec, ["UNSUPPORTED_COMMAND"])
    if reason := manual_command_denial(action, role):
        return bridge._reject(rec, [reason])

    if diagnostic_guard is not None and diagnostic_guard != (bridge._manual_revision, bridge._transport, bridge._auth.get("sid")):
        return bridge._reject(rec, ["DIAGNOSTIC_INTERRUPTED"])

    if action in ("START", "SET_PWM") and isinstance(params.get("duty_pct"), (int, float)) and not isinstance(params.get("duty_pct"), bool):
        # The displayed capability (up to 100% in EXTENDED) is not the validated protection limit: a request above it is clamped, never forwarded, and said so.
        applied, note = clamp_pwm_request(float(params["duty_pct"]), bridge.model.operating_mode())
        if note:
            params["requested_duty_pct"], params["duty_pct"] = params["duty_pct"], applied
            rec.params, rec.notes = params, [note]
    reason = validate_motion_parameters(action, params, bridge.policy, bridge.model.operating_mode())
    if reason:
        return bridge._reject(rec, [reason])

    if not bridge.connected or transport is None:
        return bridge._reject(rec, ["DEVICE NOT CONNECTED"])

    if diagnostic_guard is None:
        bridge._manual_revision += 1
    rec.state = CmdState.AUTHORIZED
    if action == "STOP":                                              # STOP goes to the wire first: nothing (recording, analysis) can delay or prevent it
        with bridge._command_wire_lock:
            out = bridge._write_command(rec, action, params, transport)
        _record_drive_command(bridge, action, params)
        return out
    if action not in ("RFID_ENROLL", "RFID_REMOVE", "SET_OPMODE"):          # key management and a mode switch are not drive commands and must not appear in the drive log
        _record_drive_command(bridge, action, params)
    _await_session_renewal(bridge)
    with bridge._command_wire_lock:
        return bridge._write_command(rec, action, params, transport)


SESSION_RENEWAL_WAIT_S = 1.5


def _await_session_renewal(bridge: DeviceBridge, timeout: float = SESSION_RENEWAL_WAIT_S) -> None:
    """A command that arrives while an idle session renewal is in flight waits briefly for the new session and its first heartbeat instead of being sent
    unauthenticated (the device would refuse it). A wait, not a gate: on timeout the command is sent anyway and the device's acknowledgement decides."""
    if (bridge._auth or {}).get("state") not in ("wait_challenge", "wait_ok"):
        return
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        a = bridge._auth or {}
        if a.get("state") == "active" and bridge._hb_last >= a.get("established", float("inf")):
            return
        if a.get("state") not in ("wait_challenge", "wait_ok", "active"):
            return
        time.sleep(0.02)


def _record_drive_command(bridge: DeviceBridge, action: str, params: Dict[str, Any]) -> None:
    """Recording is advisory bookkeeping: a failure here never affects the command."""
    try:
        recorder.notify_drive_command("PHYSICAL", action, params, config=bridge.recording_config_snapshot())
    except Exception:                                                 # noqa: BLE001
        log.exception("drive-command recording failed (command unaffected)")
