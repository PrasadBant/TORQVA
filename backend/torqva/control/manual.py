"""Normal physical command submission and diagnostic preemption."""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Any, Callable, Dict, Optional

from torqva.access.auth import manual_command_denial
from torqva.control.commands import CmdState, CommandRecord, validate_motion_parameters
from torqva.models.schemas import Role
from torqva.safety.operating_policy import clamp_pwm_request
from torqva.telemetry.recording import recorder

log = logging.getLogger("torqva.control")

if TYPE_CHECKING:
    from torqva.device.serial_bridge import DeviceBridge


MOTION_ACTIONS = ("START", "SET_SPEED", "SET_PWM")                 # the commands that can make the drive turn (SET_SPEED on an idle drive starts it)
SUPERSEDED = "SUPERSEDED_BY_STOP"


def is_stop_action(action: str) -> bool:
    return action in ("STOP", "STOP_MOTOR", "HALT")


def submit_manual_command(bridge: DeviceBridge, action: str, params: Optional[Dict[str, Any]], user: str, role: Role, diagnostic_guard: Optional[tuple],
                          arrival_epoch: Optional[int] = None) -> CommandRecord:
    """arrival_epoch: the bridge's stop epoch when a motion command arrived. If an authorised STOP has been issued since, the command is rejected instead of
    sent: a command that was waiting (for the manual lock or for a session renewal) must not start the drive again after the operator stopped it. A command
    submitted after the STOP carries the newer epoch and is an ordinary, deliberate command."""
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

    if action == "STOP":
        # An authorised STOP supersedes every motion command that arrived before it (they are rejected, never sent after it), cancels future diagnostic steps, and goes
        # to the wire without taking the manual lock and without waiting for a session renewal: the firmware honours STOP with no session (commands.cpp, device.cpp), so
        # nothing is gained by waiting, and a command that is waiting must not delay it. The only thing a STOP still waits for is the single writer (_command_wire_lock),
        # because two writers on one transport would interleave lines; that wait is the write already in progress, not a renewal.
        rec.state = CmdState.AUTHORIZED
        bridge._supersede_pending_motion(cancel_diagnostic_steps=diagnostic_guard is None)
        with bridge._command_wire_lock:
            out = bridge._write_command(rec, action, params, transport)
        _record_drive_command(bridge, action, params)
        return out
    if action in MOTION_ACTIONS and arrival_epoch is not None and bridge._stop_epoch != arrival_epoch:
        return bridge._reject(rec, [SUPERSEDED])                       # a STOP was issued while this command waited for the manual lock
    if diagnostic_guard is None:
        bridge._bump_manual_revision()
    rec.state = CmdState.AUTHORIZED
    superseded_now = (lambda: bridge._stop_epoch != arrival_epoch) if action in MOTION_ACTIONS and arrival_epoch is not None else None
    _await_session_renewal(bridge, abandon=superseded_now)             # a superseded command stops waiting at once, so it does not hold the manual lock against the next, deliberate one
    if superseded_now is not None and superseded_now():
        return bridge._reject(rec, [SUPERSEDED])                       # a STOP was issued during the renewal wait
    if action not in ("RFID_ENROLL", "RFID_REMOVE", "SET_OPMODE"):          # key management and a mode switch are not drive commands and must not appear in the drive log
        _record_drive_command(bridge, action, params)             # before the write, as it always was (the drive's own acknowledgement can arrive before the call returns). A STOP that lands in the few
                                                                  # milliseconds between this line and the wire lock leaves a recorded drive command that was then superseded; the recording is advisory
    with bridge._command_wire_lock:
        # The decisive check: STOP raises the epoch before it queues for this lock, so a motion command can reach the wire only if no STOP arrived after it, and a STOP that
        # arrives later queues behind the write in progress. Wire order is therefore: motion that was already sending, then the STOP, never motion after it.
        if action in MOTION_ACTIONS and arrival_epoch is not None and bridge._stop_epoch != arrival_epoch:
            superseded = True
        else:
            superseded = False
            out = bridge._write_command(rec, action, params, transport)
    if superseded:
        return bridge._reject(rec, [SUPERSEDED])
    return out


SESSION_RENEWAL_WAIT_S = 1.5


def _await_session_renewal(bridge: DeviceBridge, timeout: float = SESSION_RENEWAL_WAIT_S, abandon: Optional[Callable[[], bool]] = None) -> None:
    """A command that arrives while an idle session renewal is in flight waits briefly for the new session and its first heartbeat instead of being sent
    unauthenticated (the device would refuse it). A wait, not a gate: on timeout the command is sent anyway and the device's acknowledgement decides."""
    if (bridge._auth or {}).get("state") not in ("wait_challenge", "wait_ok"):
        return
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if abandon is not None and abandon():
            return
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
