# Direct control architecture

```text
frontend/src/control/MotionPanel.jsx
  -> frontend/src/shared/api.js
  -> POST /api/torqva/device/commands
  -> backend/torqva/api/device_routes.py
  -> backend/torqva/control/manual.py
  -> DeviceBridge in backend/torqva/device/serial_bridge.py
  -> SerialTransport or WsTransport
  -> ESP32 USB/UART or Wi-Fi input
  -> firmware/lib/torqva_core/shared/device.cpp
  -> control/commands.cpp and control/control.cpp
  -> firmware/src/main.cpp
  -> BTS7960 RPWM and enable outputs
```

The backend API verifies the principal and calls the same command coordinator for both links. The coordinator validates the request and current operating state, preempts subsequent diagnostic steps, and sends the command through the bridge's single writer. The device validates the frame again and handles START, STOP, SET_SPEED, SET_PWM and SET_RAMP through its command dispatcher and drive controller. The backend checks the request against the operating policy before sending. STOP de-energizes the drive and cancels active diagnostics. **The current firmware source does not evaluate protective limits, has no start interlock or heartbeat cut-off, and requires no session for motion commands**: see [OPERATING_LIMITS.md](OPERATING_LIMITS.md). Authorization of an operator is not equipment protection.

**STOP priority.** A STOP is available to every signed-in role. `DeviceBridge.request_command` (`backend/torqva/device/serial_bridge.py`) serialises START, SET_SPEED, SET_PWM and the other commands on `_manual_lock`; a STOP does not take that lock. After the role and link checks, `submit_manual_command` (`backend/torqva/control/manual.py`) raises the bridge's stop epoch and takes `_command_wire_lock`, the writer of commands and heartbeats. Every motion command that arrived before the STOP is rejected with `SUPERSEDED_BY_STOP`, checked after the manual lock and again inside the wire lock, so no motion line follows the STOP on the wire; a command already being written goes before it. A command submitted after the STOP is an ordinary command. A STOP that is not authorised or finds no link supersedes nothing.

No command waits for a session renewal. With firmware that renews in place, the session stays active during a renewal and frames are signed as usual. During a new `hello` (the first session, or an idle renewal on older firmware) a command is written at once without session fields. The firmware accepts STOP without a session, and a repeated command id still stops the drive (`shared/device.cpp`, `control/commands.cpp`).

What a STOP can still wait for: a write already in progress (a command or heartbeat holding the wire lock; a renewal, hello or other system frame holding the transport writer lock), and, before it reaches the wire, short internal locks and the insert of its own command record into the in-memory command store. The locks are not first in, first out, so the bound is not "one write". `scripts/development/measure_stop_contention.py` measures the software part with an in-memory transport and no command store, and fails if a motion line follows a STOP. **Physical STOP latency is not measured.**

```text
Hall / INA219 / temperature / accelerometer / drive state
  -> ESP32 acquisition in firmware/src/main.cpp
  -> firmware core telemetry/device_telemetry.cpp and protocol ACK frames
  -> same USB or Wi-Fi transport
  -> backend/torqva/device/wire_protocol.py
  -> backend/torqva/telemetry/device_state.py and events.py
  -> FastAPI status/history and browser WebSocket
  -> frontend/src/telemetry and frontend/src/control
```

The bridge correlates ACKs with command IDs and records outcomes including rejection, timeout and an unknown outcome after link loss. PWM telemetry reports firmware output duty, while RPM is measured from usable Hall pulses. The production speed profile uses feedforward duty. The board configuration drives forward only. Verified physical motion requires the bench procedure.

[Firmware safety library notes](../../config/safety/README.md) and [operating limits and link-loss behaviour](OPERATING_LIMITS.md)
[Hardware acceptance](../../tests/hardware/README.md)
