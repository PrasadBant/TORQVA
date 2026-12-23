<div align="center">

# TORQVA

**Motor monitoring, diagnostics and authenticated control for an ESP32-S3 + BTS7960 test rig.**

One cockpit for a small motor rig. It shows what was requested, what the board acknowledged, what the sensors measured, and what is only simulated or predicted, and it never presents a missing reading as a number.

[![Repository integrity](https://github.com/PrasadBant/TORQVA/actions/workflows/integrity.yml/badge.svg)](.github/workflows/integrity.yml)
![Backend](https://img.shields.io/badge/backend-FastAPI-009688?logo=fastapi&logoColor=white)
![Frontend](https://img.shields.io/badge/frontend-React_18_·_Vite_5-61DAFB?logo=react&logoColor=black)
![Firmware](https://img.shields.io/badge/firmware-ESP32--S3_·_PlatformIO-E7352C?logo=platformio&logoColor=white)
![Physical motor operation](https://img.shields.io/badge/physical_motor_operation-not_verified-orange)

[Quick start](#getting-started) · [Features](#key-features) · [Architecture](#system-architecture) · [API](#api) · [Testing](#testing-and-validation) · [Safety status](#security-safety-and-known-limitations) · [Docs](#documentation)

<br>

<img src="docs/reports/digital_twin/final/final-scene.png" alt="TORQVA Digital Twin: a 3D model of the rig with sensor readouts and a component inspector" width="900">

<sub>The Digital Twin with no device connected. Readouts show <code>UNAVAILABLE</code> instead of zero.</sub>

</div>

> **Firmware status.** `firmware/` (PlatformIO) is the **sole supported firmware**. The old `smart_motor_monitor` sketch was retired from the current tree, together with its backend (unauthenticated `/api/motor`, `/api/ingest`, TCP port 5001); they exist only in Git history and must not be recovered, built or uploaded. Old serial text such as `STATUS: MOTOR OFF` is **not** valid TORQVA telemetry; the supported firmware must implement the current TORQVA device protocol.
>
> **Hardware readiness is unverified; the hardware is not ready for physical motor operation.** Software builds and simulated tests do not prove physical motor behaviour, and the limits of the image on the board have not been read back ([what the source defines](docs/architecture/OPERATING_LIMITS.md)). The software architecture is direct manual control (see [the control architecture](docs/architecture/CONTROL_ARCHITECTURE.md)): START, STOP, manual RPM/PWM, ramps and the Regular/Extended modes are available to an authenticated operator. **The current firmware source stores and reports electrical and thermal limits but does not evaluate them**: no protective trip, start interlock or heartbeat cut-off, and no session check on motion commands ([operating limits](docs/architecture/OPERATING_LIMITS.md)). Do not rely on this software to protect the rig or a person. Firmware and integration history is in [TORQVA_HARDWARE_READINESS.md](docs/hardware/TORQVA_HARDWARE_READINESS.md).

## Contents

[Overview](#overview) · [Key features](#key-features) · [Product showcase](#product-showcase) · [System architecture](#system-architecture) · [How it works](#how-it-works) · [Technology stack](#technology-stack) · [Core modules](#core-modules) · [Engineering highlights](#engineering-highlights) · [Repository structure](#repository-structure) · [Getting started](#getting-started) · [Configuration](#configuration) · [Usage](#usage-guide) · [API](#api) · [Testing](#testing-and-validation) · [Performance](#performance-and-measurements) · [Security and limitations](#security-safety-and-known-limitations) · [Deployment](#deployment) · [Roadmap](#roadmap) · [Contributing](#contributing) · [License](#license) · [Authors](#authors)

## Overview

TORQVA is a motor monitoring, diagnostics and control application for an ESP32-S3 and BTS7960/IBT-2 motor-driver test rig. A React cockpit talks to an authenticated FastAPI service. The service reaches the board over USB serial or an authenticated outbound Wi-Fi WebSocket, forwards operator commands, and streams telemetry back.

**The problem.** A small motor rig is easy to run and hard to trust. A dashboard can show a requested speed as if it were the real speed, show a dead sensor as zero, or let a stop command wait behind other traffic. Each of these hides what the equipment is doing.

**The approach.** TORQVA keeps those distinctions visible and validates every command in two places.

- Every value carries its origin: measured, derived, commanded, simulated or predicted.
- Commands report **SENT**, **ACKNOWLEDGED** and **EXECUTED** separately.
- The backend validates every command and the firmware validates its type and range again. The firmware does not currently enforce current, voltage, temperature, overspeed, RPM-loss or heartbeat protections.
- **Physical** and **Simulation** are separate modes with separate data paths.

**Who it is for:** engineers and students who build, bench-test and diagnose small motor rigs, and reviewers who need to see exactly what has and has not been verified.

## Key features

| Area | Capability |
|---|---|
| **Direct manual control** | Authenticated operators send START, STOP, SET_SPEED, SET_PWM and SET_RAMP. Role checks, backend validation and firmware validation all apply. |
| **Prioritised STOP** | A STOP does not queue behind other commands, and no motion command that arrived before it reaches the wire after it. API sign-in and the single-writer rule are unchanged. |
| **Live Monitor** | Time-series charts with event marks, provenance, and stale or invalid-data warnings for Hall RPM, PWM, current, bus voltage, power and temperature. |
| **Digital Twin** | Three.js 3D view with a 2D fallback, component inspection, section and exploded views, and a status layer built only from real readings. |
| **Diagnostic Intelligence** | Eight pages: Diagnostic Summary, Anomaly Detection, Failure Prediction (continue, reduce-speed and stop what-ifs), Root Cause Analysis, Action Recommendations, Recovery Verification, Continuous Intelligence and Performance Evaluation. |
| **Hardware Manager** | USB and Wi-Fi connections, hardware inventory, pin mapping, sensor calibration, motor configuration, diagnostics, and configuration backup and restore. |
| **Firmware Manager** | PlatformIO build, ECDSA-signed OTA, guarded USB flash, a code editor and release history. |
| **Wi-Fi link** | Authenticated outbound WebSocket with staged network switching and rollback. USB and Wi-Fi share one command protocol. |
| **Edge Neural AI** | A software-only acoustic-model workflow with parity checks. It is trained on synthetic data and is not deployed to any chip. |
| **Simulation mode** | A clearly labelled, software-only mode for scenarios, workflows and evaluation. |
| **Accessibility** | Text and status colours meet WCAG 4.5:1 in both themes on all 19 routes, with preserved keyboard focus indicators. |

## Product showcase

<table>
  <tr>
    <td width="50%"><img src="docs/reports/hardware-manager-v3/screenshots/after/connections_physical_dark_1440x900.png" alt="Hardware Manager, Connections tab: USB and wireless connection panels with no device connected"></td>
    <td width="50%"><img src="docs/reports/firmware-manager-v2/screenshots/after/update-firmware_dark_1440x900.png" alt="Firmware Manager, Update Firmware tab: file checks and a choice of Wi-Fi OTA or USB flashing"></td>
  </tr>
  <tr>
    <td align="center"><sub><b>Hardware Manager.</b> USB and Wi-Fi connections with real readiness states.</sub></td>
    <td align="center"><sub><b>Firmware Manager.</b> Signed images, automatic checks, Wi-Fi OTA or USB.</sub></td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/reports/hardware-manager-v3/screenshots/after/3d/07-assembled_dark_1440x900.png" alt="Simplified 3D pin twin of the ESP32-S3 board and wiring in the Hardware Manager"></td>
    <td width="50%"><img src="docs/reports/digital_twin/final/final-evidence.png" alt="Digital Twin with the evidence view open"></td>
  </tr>
  <tr>
    <td align="center"><sub><b>Pin mapping</b> on the simplified 3D twin.</sub></td>
    <td align="center"><sub><b>Digital Twin</b> evidence view.</sub></td>
  </tr>
</table>

> These screenshots were captured on 4 Dec 2026 with no device connected. Several predate the final navigation names (for example "Diagnostic Workflow" is now "Diagnostic Summary", and "Diagnostic Investigation" is now "Root Cause Analysis"). Current captures of the eight diagnostic pages are being kept with the Diagnostic Intelligence V2 reports and are not linked here until they are committed.

## System architecture

```mermaid
flowchart LR
    subgraph Browser["Browser"]
        UI["React cockpit<br/>Physical and Simulation modes"]
    end
    subgraph Backend["FastAPI backend"]
        API["Authenticated REST API<br/>and WebSocket"]
        RBAC["Token auth and roles<br/>viewer, operator, admin"]
        CMD["Command coordinator<br/>control/manual.py"]
        BR["DeviceBridge<br/>single writer"]
        TEL["Telemetry<br/>recording and decimation"]
        AN["Analysis and intelligence<br/>diagnostics, prediction, recovery"]
        SIM["Simulation service"]
    end
    subgraph Rig["Test rig"]
        FW["ESP32-S3 firmware<br/>validation and drive control"]
        DRV["BTS7960 driver and motor"]
        SEN["Sensors<br/>Hall, current, voltage, temperature"]
    end
    UI <-->|"REST + WebSocket"| API
    API --> RBAC --> CMD --> BR
    BR <-->|"USB serial or TLS WebSocket<br/>JSON lines"| FW
    FW --> DRV
    SEN --> FW
    BR --> TEL --> API
    TEL --> AN --> API
    SIM --> API
```

The Physical path is served under `/api/torqva/device/*` and the WebSocket `/api/torqva/ws`. The Simulation path is a separate deterministic simulator and shares no data with it. Firmware updates use a third path: signed images that the board downloads over HTTPS, verifies (ECDSA and SHA-256) and confirms or rolls back.

### How it works

```mermaid
sequenceDiagram
    autonumber
    actor Op as Operator
    participant UI as Cockpit
    participant API as Backend API
    participant BR as DeviceBridge
    participant FW as Firmware
    Op->>UI: Set speed 1000 rpm
    UI->>API: POST /device/commands (bearer token)
    API->>API: Role check, then validate the command
    API->>BR: Authenticated command
    BR->>FW: JSON line with sequence number (and HMAC in a session)
    FW->>FW: Validate type and range
    FW-->>BR: ack ACCEPTED, then COMPLETED
    BR-->>API: SENT, ACKNOWLEDGED, EXECUTED
    FW-->>API: Telemetry frames (measured RPM, PWM, current)
    API-->>UI: WebSocket updates with REST reconciliation
    Note over Op,FW: STOP takes a priority path: it supersedes earlier motion commands and goes straight to the single writer
```

1. The cockpit sends a command with the operator's bearer token.
2. The backend checks the role (STOP is allowed for every signed-in role), validates the request, and queues it on the single device writer.
3. The firmware validates the frame again and either accepts or rejects it. The backend reports the real state: **SENT** (the transport accepted the write), **ACKNOWLEDGED** (the ESP32 accepted the request) or **EXECUTED** (the ESP32 reported completion).
4. Telemetry returns on the same link. The cockpit shows measured values separately from requested ones, so a requested speed is never presented as evidence that the speed was reached.

## Technology stack

| Layer | Technology |
|---|---|
| **Frontend** | React 18, Vite 5, Recharts 2, Three.js 0.186 (lazy-loaded 3D), Lucide icons, Vitest and Testing Library |
| **Backend** | Python, FastAPI, Pydantic 2, Uvicorn, WebSockets, pyserial, `cryptography`, esptool 4.x and `esp-idf-nvs-partition-gen` (USB provisioning), NumPy; in-memory SQLite for the analysis store |
| **Firmware** | C++ on PlatformIO for the ESP32-S3 (N16R8); a portable `torqva_core` library with host-side unit tests |
| **Hardware** | ESP32-S3, BTS7960/IBT-2 motor driver, A3144 Hall speed sensor, INA219 current and voltage monitor, DS18B20 temperature probes, SH1106 OLED |
| **Transport** | USB serial (UART or native USB-CDC) and an authenticated outbound TLS WebSocket; mDNS discovery |
| **Edge AI (software only)** | PyTorch, ONNX and ONNX Runtime, scikit-learn, SciPy (`backend/requirements-edge-ai.txt`) |
| **Quality** | pytest, Vitest, PlatformIO native tests, Chrome-driven browser scenarios, a repository integrity check and GitHub Actions |

## Core modules

| Module | Responsibility |
|---|---|
| `backend/torqva/control/manual.py` | Validates manual commands, applies the stop-epoch rule and writes through the bridge's single writer |
| `backend/torqva/device/serial_bridge.py` | `DeviceBridge`: authenticated session, command records, USB and Wi-Fi transports, link-loss handling |
| `backend/torqva/device/wire_protocol.py` | Parses and builds the line-based device protocol |
| `backend/torqva/safety/` | Operating limits, operating policy and device configuration |
| `backend/torqva/telemetry/` | Device state, recording, decimation and events |
| `backend/torqva/analysis/` and `intelligence/` | Anomaly detection, prediction, root-cause hypotheses, recovery verification, the Diagnostic Workflow and the Copilot |
| `backend/torqva/edge_ai/` | The Edge Neural AI workflow: dataset, features, model, parity and verification |
| `backend/torqva/simulation/` | The deterministic simulator behind Simulation mode |
| `backend/torqva/warehouse/` | The data platform: checked Parquet tables from recordings, read-only SQL, dataset versions ([details](docs/architecture/DATA_PLATFORM.md)) |
| `firmware/lib/torqva_core/` | Shared firmware core: communication, control, drivers, safety and telemetry |
| `frontend/src/pages/` | The diagnostic pages, the Digital Twin and the physical overview |
| `frontend/src/device/` | Hardware Manager, Firmware Manager, Wi-Fi provisioning |

## Engineering highlights

- **A stop that does not queue.** No command waits for a session renewal. A STOP does not take the lock that serialises the other commands, raises a stop epoch that rejects motion commands which arrived before it (`SUPERSEDED_BY_STOP`), and goes to the single writer; it can still wait for a write already in progress and short internal locks. An earlier design made motion commands wait for a renewal and a STOP queue behind them; that wait is gone ([details](docs/architecture/CONTROL_ARCHITECTURE.md)).
- **One definition of "target reached".** The band is the larger of 2 % of the target and 1.5 times the firmware's proportional deadband (0.4 % of target, clamped to 3 to 12 rpm), so ±20 rpm at 1,000 rpm. The speed must also stay inside the band on fresh readings. The 40 rpm / 3 % figure that the backend uses to detect a saturated controller is no longer used as a "reached" test.
- **Honest data semantics.** Invalid or missing readings are `null` or `UNAVAILABLE`. A per-frame quality bitmask marks each channel invalid in the data itself.
- **Authenticated device link.** Board and backend prove a per-device key. Configuration, OTA and Wi-Fi requests are checked against it; motion commands carry the HMAC but the current firmware does not require it. Wi-Fi uses TLS, and a standby Wi-Fi link must prove its key before it can take over from USB.
- **Safe Wi-Fi switching.** The board keeps its working network until the new one is verified, and the computer follows and rolls back on failure.
- **Signed firmware.** OTA images are ECDSA-signed and SHA-256-checked. The board confirms the new image after self-tests or rolls back automatically.
- **Layered diagnosis.** In Simulation, a baseline-based anomaly layer, Bayesian fault ranking, conformal prediction intervals and a deterministic decision gate are evaluated end to end. Physical diagnosis makes no model-based claim, because no validated physical model exists yet.
- **Isolation by construction.** Physical and Simulation page modules never import each other, and a test enforces it.

## Repository structure

```text
TORQVA/
├── backend/                 FastAPI service
│   ├── main.py              entry point
│   ├── torqva/
│   │   ├── api/             REST and WebSocket routes
│   │   ├── control/         command validation and the single-writer path
│   │   ├── device/          bridge, transports, wire protocol, Wi-Fi, provisioning, firmware tooling
│   │   ├── access/ safety/  authentication and roles; limits and operating policy
│   │   ├── telemetry/       device state, recording, decimation
│   │   ├── analysis/ intelligence/ edge_ai/ incident_pipeline/ simulation/ research/
│   │   └── models/ shared/
│   └── tests/               pytest suite
├── frontend/                React and Vite cockpit
│   ├── src/                 pages, device, control, telemetry, shared (charts, 3D twin)
│   └── e2e/                 browser scenarios
├── firmware/                PlatformIO project
│   ├── src/                 board entry point
│   ├── lib/torqva_core/     shared firmware core
│   └── test/                host-side tests
├── config/                  defaults and safety notes
├── scripts/                 development, setup, build and test utilities
├── docker/                  toolchain image for isolated experiment builds
├── tests/                   system and hardware-acceptance index
└── docs/                    architecture, hardware, testing, reports, history
```

The file-level map is in [the repository structure](docs/architecture/REPOSITORY_STRUCTURE.md).

## Getting started

**Prerequisites:** Python (developed on 3.13), Node.js with npm (developed on 24) and, for firmware work, PlatformIO. Windows is the primary development platform.

```powershell
python -m pip install -r backend/requirements.txt
cd frontend
npm ci
npm run dev:sim
```

Open **http://localhost:5173**. `npm run dev:sim` starts the backend on `127.0.0.1:8000` and the website with no device access: it never scans or opens a serial port and never touches a motor. In development the launcher supplies a loopback-only token, so the app signs you in automatically.

<details>
<summary><b>Run with the real rig</b></summary>

```powershell
cd frontend
npm run dev
```

This starts the same stack plus USB auto-connect and the outbound Wi-Fi device link.

- With exactly one USB-serial board present (CH340/CH343, CP210x, FTDI or Espressif), the backend connects by itself. `TORQVA_AUTOCONNECT=0` turns this off and `TORQVA_DEVICE_PORT=COMx` pins one port.
- Over Wi-Fi, the board also needs the TLS gateway and provisioned network settings: see [the Wi-Fi setup guide](docs/hardware/WIFI_SETUP_GUIDE.md).
- The backend sends commands only to a connected board that completed the TORQVA handshake. The firmware does not require an authenticated session for motion commands.
- `TORQVA_FORCE_UNLOCK`, `TORQVA_DIRECT_MODE` and `TORQVA_REMOVE_BLOCKERS` do not enable a bypass.
- Follow [the hardware bring-up checklist](docs/hardware/TORQVA_HARDWARE_BRINGUP_CHECKLIST.md) with motor power isolated before any powered run.
</details>

<details>
<summary><b>Backend only</b></summary>

```powershell
cd backend
python -m uvicorn main:app --host 127.0.0.1 --port 8000 --no-proxy-headers
```

Set `TORQVA_TOKENS` first. The API fails closed: without configured tokens it answers 503, and 401 to an unknown token. API docs at `/docs` are off unless `TORQVA_API_DOCS=1`. Full steps: [installation](docs/deployment/INSTALLATION.md). Keep `--no-proxy-headers` whenever the HTTPS gateway fronts this backend: the gateway names the board in `X-Forwarded-For`, and uvicorn's default would rewrite the peer address to it, so the backend would refuse the board's link as "not the local gateway" (`PEER_NOT_ALLOWED`).
</details>

<details>
<summary><b>Firmware: build and test (uploading is always an explicit action)</b></summary>

```powershell
cd firmware
python -m platformio test -e native           # host unit tests
python -m platformio run -e esp32s3_uart      # Serial on UART0 (the "UART" USB connector)
python -m platformio run -e esp32s3_wireless  # production profile: outbound Wi-Fi link and HTTPS OTA
python -m platformio run -e esp32s3           # Serial on the native USB connector
python -m platformio run -e fitl              # firmware-in-the-loop binary used by the backend tests
```

Upload with `python -m platformio run -e esp32s3_uart -t upload --upload-port COMx`. Stop the backend and close serial monitors first, because the backend holds the port. The GPIO map is `firmware/lib/torqva_core/drivers/pinmap.h`, and [the firmware README](firmware/README.md) has the details.

`pio test -e native` deletes the `fitl` and `edge_host` builds. Rebuild them before the backend suite, or the tests that depend on them skip silently.
</details>

## Configuration

Settings are environment variables read by the backend. The common ones:

| Variable | Purpose |
|---|---|
| `TORQVA_TOKENS` | JSON list of `{sha256, user, role}` entries (SHA-256 of each token). Required; the API fails closed without it |
| `TORQVA_CORS_ORIGINS` | Allowed browser origins; default the local Vite development server, a wildcard is ignored |
| `TORQVA_ALLOWED_HOSTS` | Host names and addresses answered besides loopback. Until an address is listed, a browser that uses it is refused for everything, STOP included |
| `TORQVA_API_DOCS` | `1` serves `/docs` (off by default) |
| `TORQVA_DATA_DIR` | Data root other than `backend/data` |
| `TORQVA_AUTOCONNECT` | `0` disables USB auto-connect |
| `TORQVA_DEVICE_PORT` | Pin one serial port, for example `COM7` |
| `TORQVA_DEVICE_LINK` | `1` accepts the outbound Wi-Fi device link |
| `TORQVA_OTA_PUBLIC_BASE_URL` · `TORQVA_OTA_PUBLIC_KEY` | Optional override of the device-facing HTTPS address (unset locally: the gateway address is resolved automatically; a stale override is reported), and the release public key it trusts |
| `TORQVA_OTA_SIGNING_KEY` · `TORQVA_OTA_SIGNING_PASSPHRASE_FILE` | Release signing key and passphrase file (keep out of the repository) |
| `TORQVA_TLS_CERT` · `TORQVA_TLS_KEY` | Certificate and key for the device-facing TLS gateway |
| `TORQVA_AI_BASE_URL` · `TORQVA_AI_MODEL` · `TORQVA_AI_API_KEY` | Optional AI provider for the Firmware Manager's code assistant. Source is sent only after explicit consent |
| `TORQVA_SHUNT_OHM` | Shunt resistance the firmware is built with; calibration checks compare against it |

Runtime state and secrets belong outside source control; see `config/README.md`. Never commit tokens, signing keys or passphrases.

## Usage guide

**1. Explore without hardware.** Run `npm run dev:sim`, switch the header to **Simulation mode**, open **Diagnostic Summary** and press **Run Diagnostic Workflow**. The pages share one incident and one context, so you can follow it through Anomaly Detection, Failure Prediction, Root Cause Analysis and Action Recommendations.

**2. Operate the motor (authenticated operator, real rig).**

1. Connect the board and wait for the handshake and authenticated session. Confirm the ESP32 accepted the operating limits.
2. On **Overview / Direct Manual Control**, enter a duty percentage and press **START**. While the drive is active, apply PWM, set a requested RPM, or set the ramp-up and ramp-down rates (PWM percentage points per second, within the firmware's cap).
3. Read the command result and the telemetry. Compare device-reported PWM with the measured Hall RPM.
4. **STOP MOTOR** disables the output and coasts. An operator STOP, a device fault and a loss of telemetry are shown separately.

**3. Reduce speed from a recommendation.** Action Recommendations previews the exact command (`SET_SPEED` with the new rpm), sends it once, and tracks it. It shows requested speed, measured speed, deviation and the target band, and shows "Target reached" only when the speed has stayed inside the band. It blocks the action when it would start a stopped motor or when the recommendation has gone stale, and it never resends a command whose outcome is uncertain.

## API

All routes are under `/api/torqva` and need a bearer token. Roles are **viewer** (read-only, and STOP), **operator** (adds motion commands) and **admin** (adds device, firmware and network administration).

| Method and path | Role | Purpose |
|---|---|---|
| `GET /device/status` | viewer | Connection, transport, handshake, session and telemetry validity |
| `POST /device/commands` | operator (STOP: viewer) | Send START, STOP, SET_SPEED, SET_PWM or SET_RAMP |
| `GET /device/commands` | viewer | The command records and their states |
| `GET /device/history` | viewer | Physical signal history, with gaps where a reading was unavailable |
| `POST /device/connect` · `POST /device/disconnect` | admin | Open or close a named USB serial port |
| `GET /hardware/descriptor` · `GET /hardware/states` | viewer | Hardware inventory and its live state |
| `GET /hardware/pins` | viewer | The pin table parsed from `pinmap.h`, with conflict findings |
| `POST /device/networks/{id}/connect` | admin | Staged Wi-Fi switch with rollback |
| `GET /firmware/status` | viewer | Update methods available now, signing state, device identity |
| `WS /ws` | any signed-in role | Read-only live device state; the token is sent as the first message, because browsers cannot set WebSocket headers |

Example: request a speed of 1,000 rpm (needs an operator or admin token and an authenticated device session). A viewer token may send only `STOP`.

```bash
curl -X POST http://127.0.0.1:8000/api/torqva/device/commands \
  -H "Authorization: Bearer $TORQVA_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"action": "SET_SPEED", "rpm": 1000}'
```

The full list is in [the API reference](docs/architecture/API_REFERENCE.md), and in the OpenAPI page at `/docs` when `TORQVA_API_DOCS=1`. All variables: [configuration](docs/deployment/CONFIGURATION.md).

## Testing and validation

```powershell
python scripts/development/run_all_checks.py fast       # while developing: tests of what you changed; not a regression run
python scripts/development/run_all_checks.py            # complete regression: all backend and frontend tests, build, integrity; about 4 to 6 minutes on 6 physical cores
python scripts/development/run_all_checks.py release    # the complete regression, then browser, stress, crash-recovery and endurance checks
cd frontend ; npx vitest run ; npm run build            # run from frontend/, not the repo root
cd frontend ; node e2e/torqva-app.e2e.mjs               # needs the servers running and Chrome
cd firmware ; python -m platformio test -e native
python scripts/check_repo_integrity.py                  # static checks; the same job runs in CI
```

| Suite | Result |
|---|---|
| Backend (pytest) | 23 Dec 2026: 3,225 passed, 0 failed, 2 skipped (POSIX file permissions) |
| Frontend (Vitest) and production build | 23 Dec 2026: 1,063 passed; the build succeeds |
| Firmware (native) | Historical, 5 Dec 2026: 302 of 302 |
| Browser scenarios | Historical, 5 Dec 2026: 71 of 71 in Simulation; 44 of 44 against a mocked device |
| Visual sweep and accessibility | Historical, 5 Dec 2026: 80 screenshots without overflow or console errors; 16 of 16 page and theme combinations clean |

The browser scenarios run against an isolated backend and, for the Physical pages, against a mocked device. None of these runs opened a serial port, flashed firmware or moved a motor.

The three workflows, and what each one does and does not prove, are described in [the testing workflows](docs/testing/TESTING_WORKFLOWS.md).

Continuous integration runs hardware-free checks; what it covers is in [CI and dependencies](docs/deployment/CI_CD.md). The full backend suite is run locally because the Edge AI tests need a large toolchain.

## Performance and measurements

Only measured figures that exist in the repository are listed here.

| Measurement | Result | Scope |
|---|---|---|
| Wi-Fi link, 15-minute run on RIG-1 (firmware 3.2.6) | 0 drops, 0 reboots, telemetry fresh 99.89 % of the time | Motor power disconnected |
| Cold boots over Wi-Fi | 8 of 8 authenticated on the first link in 9.4 to 11.6 s | Motor power disconnected |
| USB to Wi-Fi handover | 1.09 s | Motor power disconnected |
| STOP wait inside the backend, behind one command waiting for a renewal (historical, 5 Dec 2026) | about 1,394 ms before, 0.11 ms after | In-process software timing only |
| STOP wait, behind three queued motion commands (historical, 5 Dec 2026) | about 4,367 ms before, 0.10 ms after | In-process software timing only |

The STOP figures measured a renewal wait that no longer exists; they time a Python call inside the backend. They do **not** include the transport, the firmware loop, the driver stage or the mechanical stop. Physical STOP latency has not been measured.

## Security, safety and known limitations

**Implemented**

- Bearer-token authentication with role checks, failing closed without configured tokens. The published development token works only when the servers are bound to loopback.
- An authenticated session with the board for configuration, OTA and Wi-Fi requests. Details: [security architecture](docs/security/SECURITY_ARCHITECTURE.md).
- TLS for the Wi-Fi link, signed OTA images, and OTA requests authenticated in every build.
- Backend and firmware validation of every command.
- A security log of refused requests, an audit log (held in memory, lost at restart) and a repository integrity check in CI.

**Not verified, or not present**

- **Physical motor operation is not verified.** Software builds and simulated tests do not prove physical behaviour, and the limits in the image on the board have not been read back. What was verified on the rig (RIG-1) was the board, its USB and Wi-Fi links and its telemetry, with motor power disconnected.
- **Physical STOP latency**, real Hall-speed scatter, a real speed reduction and real communication loss are all unmeasured.
- **The firmware does not currently protect the rig**: no current, voltage, temperature, overspeed, RPM-loss or heartbeat trip, no start interlock, and no authentication of motion commands. A lost host link does not stop the drive ([operating limits](docs/architecture/OPERATING_LIMITS.md)).
- **There is no emergency-stop input** (`ESTOP_INPUT = UNCONFIGURED`) and no physical power relay. The stop paths are listed in [operating limits](docs/architecture/OPERATING_LIMITS.md).
- Vibration RMS is not measured by the current firmware, so physical anomaly detection is limited; the intelligence models were developed and evaluated in simulation only.
- Open hardening items: no API rate limiting, plain HTTP from the backend, tokens expire only if an entry says so, no Secure Boot or flash encryption ([threat model](docs/security/THREAT_MODEL.md)).
- `firmware/` is the only supported firmware. The old `smart_motor_monitor` sketch and its unauthenticated backend were retired and must not be recovered, built or uploaded.

## Deployment

Installation is manual and nothing is published or deployed automatically. It is built for one computer and a trusted local network.

- **Local:** `npm run dev` or `npm run dev:sim`, as above.
- **LAN with a device on Wi-Fi:** `npm run dev:lan` starts a gateway that forwards only the device routes to the loopback backend, and `scripts/development/start_lan.ps1` with `configure_lan_firewall.ps1` prepare the host. The gateway stops with the launcher, however the launcher ends. When this computer has two Wi-Fi adapters on the board's network, choose the one the board dials once with `python -m torqva.device.lan_address set "<adapter name>"` (run from `backend/`); its current address is then used by the gateway and by the backend, with no address written down. Follow [the Wi-Fi setup guide](docs/hardware/WIFI_SETUP_GUIDE.md).
- **Firmware releases:** build with PlatformIO, sign with `scripts/build/sign_firmware.py`, and deliver by guarded USB flash or signed OTA from the Firmware Manager. See [the wireless architecture](docs/architecture/WIRELESS_ARCHITECTURE.md).
- **Container:** `docker compose` runs the backend and web app for Simulation and analysis ([DOCKER.md](docs/deployment/DOCKER.md)). `docker/torqva-pio` is a toolchain image for isolated experiment builds only; the rig's own firmware builds on the host.
- **Operations:** [installation](docs/deployment/INSTALLATION.md), [configuration](docs/deployment/CONFIGURATION.md), [backup and recovery](docs/deployment/BACKUP_AND_RECOVERY.md), [releases and rollback](docs/deployment/RELEASE_PROCESS.md).

Before exposing the API beyond a trusted network, provide your own tokens, list the host names and origins, and put TLS in front of it.

## Roadmap

| Status | Item |
|---|---|
| Implemented | Direct manual control with the prioritised STOP; Live Monitor; Digital Twin V3; the eight diagnostic pages; Hardware Manager and Firmware Manager (software-verified); Wi-Fi link and provisioning (bench-verified on RIG-1 with motor power disconnected); Edge Neural AI (software only) |
| Needs the rig | Measure physical STOP latency on USB and Wi-Fi, including during a session renewal; measure Hall-speed scatter at several speeds; run a real speed reduction; test real communication loss; read back the operating limits from the board |
| Open work | Align the OTA signing key trusted by RIG-1 with the repository; measure vibration so physical anomaly detection can be validated; API rate limiting; firmware protection evaluation and device-side authentication of motion commands (owner decision); a power relay or emergency-stop input if the rig requires one |

Open items are gaps recorded in [the project overview](docs/architecture/PROJECT_OVERVIEW.md#13-known-gaps--open-work), not scheduled commitments.

## Documentation

| Read this | For |
|---|---|
| [Project overview](docs/architecture/PROJECT_OVERVIEW.md) | The whole project in one briefing: hardware, firmware, backend, frontend, API, tests, status |
| [Control architecture](docs/architecture/CONTROL_ARCHITECTURE.md) | The manual command trace and the STOP priority |
| [Operating limits](docs/architecture/OPERATING_LIMITS.md) | Which limit the source applies and what a lost host link does |
| [Wireless architecture](docs/architecture/WIRELESS_ARCHITECTURE.md) | The Wi-Fi link, OTA and the Firmware Manager |
| [API reference](docs/architecture/API_REFERENCE.md) | Device, hardware, firmware and network routes |
| [Hardware bring-up checklist](docs/hardware/TORQVA_HARDWARE_BRINGUP_CHECKLIST.md) | The first powered run, with motor power isolated |
| [Hardware acceptance notes](tests/hardware/README.md) | The checks still to be done on the rig |
| [Documentation index](docs/README.md) | Everything else |

## Contributing

Read [AGENTS.md](AGENTS.md) first. It holds the rules that outlive any task:

- Do not open a serial port, operate the motor, flash firmware or run an OTA deployment without the owner's explicit instruction.
- Do not weaken a protection, an authenticated command or a test to make something pass. Do not invent a measurement; write **NOT VERIFIED**.
- Keep one architecture at a time: when a design is replaced, remove the old one in the same change ([No-Legacy policy](docs/architecture/NO_LEGACY_POLICY.md)).
- Run `python scripts/check_repo_integrity.py` and the relevant test suite before you finish.

## License

This repository does not currently contain a license file, so no license is granted and all rights are reserved by the author. Add a `LICENSE` file to change that.

## Authors

Created and maintained by Prasad ([`PrasadBant`](https://github.com/PrasadBant)), with contributions recorded in the Git history.
