# Software Architecture & Flashing Guide

## 1. System Overview

The system consists of three main software tiers:
1. **ESP32-S3 Firmware** (`firmware/`, PlatformIO; the sole supported firmware)
2. **FastAPI Backend Server** (`backend/`)
3. **React + Vite Industrial Dashboard** (`frontend/`)

---

## 2. Firmware Prerequisites & PlatformIO Setup

> **Firmware status.** `firmware/` (PlatformIO) is the **sole supported firmware**. The old `smart_motor_monitor` Arduino sketch was retired from the current tree (it accepted an unauthenticated TCP `MOTOR_ON` and had no interlocks or watchdog); it exists only in Git history and must not be recovered, built or uploaded. Old serial text such as `STATUS: MOTOR OFF` is **not** valid TORQVA telemetry: the supported firmware must implement the current TORQVA device protocol. **The hardware is not ready for physical motor operation** until the remaining safety requirements in `docs/hardware/TORQVA_HARDWARE_READINESS.md` are met.


### Libraries
PlatformIO fetches the libraries declared in `firmware/platformio.ini` (Adafruit INA219, OneWire, DallasTemperature, U8g2). Nothing is installed by hand.

### Build and test (no upload):
```powershell
cd firmware
python -m platformio test -e native          # host unit tests
python -m platformio run -e esp32s3_uart     # Serial on UART0, reached through the USB-to-serial (CH343) connector
python -m platformio run -e esp32s3          # Serial on the native USB CDC connector
python -m platformio run -e fitl             # firmware-in-the-loop CLI used by the backend contract tests
```
The two device environments differ only in which port carries `Serial`; they are deliberately not merged. Uploading is a separate, explicitly authorised step (pre-flash checks in `docs/hardware/TORQVA_HARDWARE_READINESS.md`); there is no Wi-Fi configuration in the firmware, and the device talks to the backend over USB serial (Device page).

---

## 3. Backend Prerequisites & Execution

### Prerequisites:
- Python 3.10+
- Install dependencies:
  ```powershell
  cd backend
  pip install -r requirements.txt
  ```

### Start Backend Server:
```powershell
cd backend
python -m uvicorn main:app --reload --host 127.0.0.1 --port 8000 --no-proxy-headers      # --no-proxy-headers: the gateway's X-Forwarded-For must not replace the peer address. Loopback; the ESP32 TLS gateway connects from this machine. Another host needs its own token (LAN_WIFI_CONFIGURATION.md)
```
- Swagger API Docs: `http://localhost:8000/docs`, only when `TORQVA_API_DOCS=1` (the development launcher sets it on loopback)
- TCP Server automatically listens on Port `5001`.

### Run Pytest Test Suite:
```powershell
python -m pytest backend/tests -v
```

---

## 4. Frontend Dashboard Prerequisites & Execution

### Prerequisites:
- Node.js (v18+) & npm

### Start Frontend Dev Server:
```powershell
cd frontend
npm install
npm run dev
```
- Open browser at `http://localhost:5173`.

### Run Vitest Component & Unit Tests:
```powershell
cd frontend
npm test
```

> **Firmware status:** the supported firmware is `firmware`. Manual commands (START, STOP, SET_SPEED, SET_PWM, SET_RAMP) are authenticated, validated against the operating mode and sent through one writer over USB or Wi-Fi; see `docs/architecture/CONTROL_ARCHITECTURE.md`. Limits and link-loss behaviour are in `docs/architecture/OPERATING_LIMITS.md`.

> **Device bridge:** an admin can connect an ESP32 from the Device page (USB serial or Wi-Fi); the backend owns the link and streams telemetry over a WebSocket. Without a device the app stays in SIMULATION.

## Troubleshooting: "Access is denied" when connecting a serial port (Windows)

`PermissionError(13, 'Access is denied.', None, 5)` means **Windows refused to open the port**: another program already has it open, or the account lacks permission. It does not say which program. Observed case (COM7, USB-Enhanced-SERIAL CH343): with TORQVA fully stopped, a standalone `serial.Serial("COM7")` failed identically, and a read-only handle scan found the Arduino IDE helper `serial-monitor.exe` holding `\Device\Serial2`, which `HKLM\HARDWARE\DEVICEMAP\SERIALCOMM` maps to COM7. Closing the Serial Monitor panel is often not enough: **quit the Arduino IDE** (or disconnect its monitor), then press Connect again. The same applies to PlatformIO/VS Code monitors, PuTTY and Tera Term. TORQVA never kills processes; the Device page shows the exact error, recovery steps and "possible holders" (a hint, not proof).
Opening a port can reset an ESP32 board through the USB control lines; a board that has just reset needs a few seconds before it sends frames. "Port opened, waiting for the device handshake" means the port opened but no valid TORQVA status frame (wire protocol 1) has arrived yet; a connected WebSocket says nothing about USB.
