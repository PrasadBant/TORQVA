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

The backend API verifies the principal and calls the same command coordinator for both links. The coordinator validates the request and current operating state, preempts subsequent diagnostic steps, and sends the command through the bridge's single writer. The device validates the frame again and handles START, STOP, SET_SPEED, SET_PWM and SET_RAMP through its command dispatcher and drive controller. START and SET_SPEED may enable drive inside the operating envelope. STOP de-energizes the drive and cancels active diagnostics. Hardware protection can disable drive at any time.

**STOP priority.** `DeviceBridge.request_command` (`backend/torqva/device/serial_bridge.py`) serialises START, SET_SPEED, SET_PWM and the other commands on `_manual_lock`, and a command that arrives during an idle session renewal waits there for up to `SESSION_RENEWAL_WAIT_S` (1.5 s). A STOP does not take that lock. It raises the bridge's stop epoch, which supersedes every motion command that arrived before it (they are rejected with `SUPERSEDED_BY_STOP`, never sent after the STOP), and it goes straight to `_command_wire_lock`, the single writer. Nothing is written concurrently; the one remaining wait is a write already in progress. The firmware accepts STOP without a session (`control/commands.cpp`), so a STOP sent during a renewal needs no waiting. A command submitted after the STOP carries the newer epoch and is an ordinary command. These are in-process software figures; the physical STOP latency is not measured.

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
