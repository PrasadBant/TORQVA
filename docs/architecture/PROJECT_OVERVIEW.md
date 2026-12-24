# TORQVA — Complete Project Overview

> **Last updated:** 11 Dec 2026 (state checked against the repository on this date) · Working branch `cleanup/no-legacy`, head `9b3fcad`, in sync with `origin/cleanup/no-legacy` and 36 commits ahead of `main` · GitHub `PrasadBant/TORQVA` · Uncommitted: the Pin Mapping live 3D wiring workspace (22 files; see "Pin Mapping wiring workspace" below) and the Diagnostic Intelligence V2 screenshot folders
>
> This single file captures everything about the project: what it is, how it works, the full tech stack, hardware, firmware, backend, frontend, AI pipeline, test suite, API surface, and development status. Use it as the canonical briefing document.

---

## Status at a glance (11 Dec 2026)

| Area | State | Evidence |
|---|---|---|
| **Wi-Fi device link** | **Bench-verified on RIG-1** with firmware **3.2.6**, with motor power disconnected and no motor commands sent | [WIFI_LINK_RELIABILITY_RESULTS_20261127.md](../reports/WIFI_LINK_RELIABILITY_RESULTS_20261127.md) |
| **Wi-Fi provisioning & network switching** | Implemented: USB provisioning, staged switch with verified rollback, scan, history, recovery. Exercised on RIG-1 on 27 Nov. The formal acceptance procedure has no recorded pass. | [WIFI_PROVISIONING_ACCEPTANCE.md](../hardware/WIFI_PROVISIONING_ACCEPTANCE.md) |
| **Diagnostic Intelligence V2** (eight diagnostic pages) | Implemented and **software-verified** in Simulation and against a mocked device. No serial port, flashing, OTA or motor was involved. Physical behaviour is **NOT VERIFIED**. | the Diagnostic Intelligence V2 acceptance report and correction addendum (in the `diagnostic-intelligence-v2` report folder; code committed in `ac53c5e`, screenshots still untracked) |
| **STOP priority (software)** | A STOP does not queue behind motion commands. Historical in-process figures, for a renewal wait that no longer exists: 1,394 ms → 0.11 ms (one waiting command) and 4,367 ms → 0.10 ms (three queued); no motion line reaches the wire after the STOP. A write already in progress is still waited for (single writer). **Physical STOP latency is NOT VERIFIED.** | [CONTROL_ARCHITECTURE.md](CONTROL_ARCHITECTURE.md) (STOP priority), the addendum above |
| **Target reached** | One shared definition: within max(2 % of target, 1.5 × the firmware deadband) and sustained over fresh readings (±20 rpm at 1,000 rpm). It is the firmware's design accuracy, not a bench measurement; the Hall scatter on the rig is **NOT VERIFIED**. Pages 5 and 6 show requested, measured and deviation. | the shared `targetReached.js` module |
| **Accessibility contrast** | Text and status colours meet 4.5:1 in both themes on all 19 routes (computed against the composited background); focus rings preserved. | the `dv2-a11y.mjs` audit script |
| **Digital Twin V3** | Committed (`b35b911`). It covers geometry, inspection, status layer, snapshots and faster startup. | §7 below |
| **Physical speed-control investigation** | In progress, **not solved**. Controller and Hall instrumentation (`ctl`, `cfgx` frames), a 3000 RPM speed ceiling at every layer and a latched overspeed trip in direct mode are implemented and compiled (image `ee80f834…`, source fingerprint `4a0896e26258`). Flashing and physical re-measurement are pending; absolute RPM accuracy is unverified (no independent tachometer yet). | [MOTOR_CALIBRATION_AND_20V_PROFILE_REPORT.md](../reports/physical_validation/MOTOR_CALIBRATION_AND_20V_PROFILE_REPORT.md) |
| **Powered motor testing** | Limits and link-loss behaviour are defined by the source; the image on RIG-1 has not been read back (**NOT VERIFIED**). The earlier claim that a disabled link-loss stop blocks powered testing is superseded | [OPERATING_LIMITS.md](OPERATING_LIMITS.md) |
| **Image on RIG-1** | The board's own configuration frame recorded in every physical session through 5 Dec 2026 14:45 UTC reports firmware `3.3.2`, build `Dec  2 2026 13:54:00`, source hash `dfe7219220a7`, over USB. That hash matches no commit in Git (the image was built from an uncommitted working tree on 2 Dec), and the firmware commits of 3 to 5 Dec change the source, so those changes have **not** been flashed. A live read-back was not made (**NOT VERIFIED** now). Evidence: the RPM_LOSS 5 Dec analysis in the physical-validation reports | |
| **Firmware version** | Source is **3.3.5** (`TORQVA_FW_VERSION` in `firmware/src/drivers/config_pins.h`, committed in `1a5194a`, 10 Dec). RIG-1 last reported **3.3.4** after its Wi-Fi OTA update. Whether 3.3.5 is on the board is **NOT VERIFIED**. | [WIFI_OUTAGE_ANALYSIS_2026-12-10.md](../reports/WIFI_OUTAGE_ANALYSIS_2026-12-10.md) |
| **Wi-Fi drops (10 Dec)** | Three hotspot losses were the phone switching its hotspot off, not the board. An earlier gap (21:11–21:17) ended in a power-on reset with no panic or watchdog report; its cause is **NOT VERIFIED** (the coredump was not read). A 20:58 drop is unexplained. A 3.3.5 change counts an absent network scan only as an absent scan. | [WIFI_OUTAGE_ANALYSIS_2026-12-10.md](../reports/WIFI_OUTAGE_ANALYSIS_2026-12-10.md) |
| **Pin Mapping wiring workspace** (uncommitted, 11 Dec) | The 3D view of Hardware Manager → Configuration → Pin Mapping is now a live breadboard wiring workspace. It has Overview, Beginner, Realistic 3D, Inspect and Engineering modes (13 Dec: wiring studio V2, with a guided wiring checklist, a connection table and quality presets), and every part, GPIO pad, jumper, hole, passive and cable can be selected. Its sources are kept apart: **signal jumpers** come only from `pinmap.h`; **power, ground, passives and 24 V cables** come from the documented intent (`hardware_registry.documented_wiring()`, with quotes checked against the docs). Breadboard positions are illustrative. Live values are the components' own readings. The last pin table is cached, so the workspace no longer shows a full-page error when the backend is unreachable. **Software-verified only**; behaviour with the motor running is NOT VERIFIED. | [HARDWARE_MANAGER.md](HARDWARE_MANAGER.md) (Configuration) |
| **Hardware E-stop** | Not part of the architecture. No E-stop input is configured (`ESTOP_INPUT = UNCONFIGURED`). The current firmware source evaluates no protective trip ([OPERATING_LIMITS.md](OPERATING_LIMITS.md)); the operator STOP is the stop path | §2 below |

### Wi-Fi link (firmware 3.2.6, measured 27 Nov)

The production profiles `esp32s3_wireless` and `esp32s3_uart_wireless` enable the authenticated outbound Wi-Fi WebSocket and the HTTPS OTA receiver. The backend's `TORQVA_DEVICE_LINK=1` setting accepts that link. The same device bridge and command protocol serve both USB and Wi-Fi.

While USB holds the session, Wi-Fi connects as a **key-proven standby link** that has no effect on the session. It is promoted when USB ends: the USB→Wi-Fi handover took 1.09 s.

Results on RIG-1:

- A 15-minute Wi-Fi-only run had 0 drops and 0 reboots, with telemetry fresh 99.89 % of the time.
- All 8 of 8 EN-reset cold boots authenticated over Wi-Fi on the first link, in 9.4–11.6 s.
- With the saved network absent, the board made 27 failed joins with 0 reboots, then rejoined automatically.
- The backend and the gateway restarts both recovered automatically.

The fixes in 3.2.6:

- **Scan before connect.** The board connects only to a network it has seen, locked to channel and BSSID. This avoids a panic in Espressif's IDF 4.4.7 driver; the root cause is still inside the closed-source binary.
- **Stall-tolerant sends.** The write budget is now 4 s, and the dead-link limit is unchanged at 8 s.
- **Faster sends.** Messages are batched, with `TCP_NODELAY` set and modem sleep off.
- **A `link_diag` diagnostics frame.** The board reports link diagnostics, which `scripts/development/link_report.py` turns into a report.

**Not run on hardware:** cold boots that cut the power rail, and a physical hotspot power-off on 3.2.6.

### Firmware Manager and OTA

The Firmware Manager has three tabs: **Update Firmware** (select a signed compiled application `.bin` and flash it over Wi-Fi OTA or USB), **Code Editor** (the repository's real PlatformIO firmware tree in Monaco, with Save, Build and Build & Flash; the build runs on the backend host with PlatformIO and is signed there) and **History** (every build and upload, and what happened when it was sent to a board; restore by the bootloader's slot rollback or by reinstalling). Experiment projects are built only in an isolated container and are never flashed to the rig. See [TORQVA_OTA_FIRMWARE_MANAGER.md](../hardware/TORQVA_OTA_FIRMWARE_MANAGER.md) section 0. None of this has run on a board yet (NOT VERIFIED on hardware).

The OTA slot is 3,342,336 bytes under the pinned `default_8MB.csv` partition table, even though the N16R8 has 16 MB of flash.

The repository's `firmware/src/ota_pubkey.h` and the shell's `TORQVA_OTA_PUBLIC_KEY` point at keys that RIG-1 does not trust. The 3.2.x releases were built from an isolated copy with the dev-local key.

See [WIRELESS_ARCHITECTURE.md](WIRELESS_ARCHITECTURE.md) and [WIFI_LINK_RELIABILITY.md](../reports/WIFI_LINK_RELIABILITY.md).

> [!NOTE]
> **Limits and link-loss behaviour: source-defined, deployed image NOT VERIFIED.** In every motor build (every profile except the OTA LED bench ones) `firmware/src/main.cpp`
> sets `heartbeat_timeout_ms = 2000`, `current_stop_a = 4`, `current_inst_a = 6`, `temp_stop_c = 60`, a 70 % duty cap and `rpm_loss_ms = HALL_FAULT_MS`; a host-commanded drive
> that loses its heartbeat for 2 s stops and latches `HEARTBEAT_LOST`. An earlier description (27 Nov: `heartbeat_timeout_ms = 0`, current trips 100 A, temperature 150 °C, duty 100 %)
> matches no line of the current source and is withdrawn. Which image RIG-1 runs, and what its NVS holds, was not read back. The layers, the per-limit table, the RFID exemption and the open
> findings are in [OPERATING_LIMITS.md](OPERATING_LIMITS.md); the superseded record is kept in [MOTOR_SAFETY_OPEN_ITEMS.md](../reports/MOTOR_SAFETY_OPEN_ITEMS.md).

## 1. What TORQVA Is

TORQVA is a motor monitoring, diagnostics, and protected control application for an ESP32-S3 and BTS7960/IBT-2 test rig. A React/Vite frontend communicates with an authenticated FastAPI service. The service connects to the board over USB serial or an authenticated outbound Wi-Fi WebSocket. Device telemetry flows back to the application over WebSocket with REST reconciliation.

The product has two explicit modes. **Physical** is the default and presents the real device connection, live telemetry, diagnostics, and authorized operator controls. **Simulation** is selected in the header and provides software-only research workflows. Keep mode, device connection, and telemetry freshness as distinct visible states.

### Core design principles

| Principle | What it means in practice |
|---|---|
| Physical-device first | Open in Physical mode. Make Simulation an explicit, clearly labelled mode. |
| Never invent data | Missing or invalid readings display `UNAVAILABLE`, never zero. Show whether values are measured, derived, simulated, commanded, or predicted. |
| Honest command feedback | Distinguish SENT, ACKNOWLEDGED, and EXECUTED. A requested speed is not evidence that measured RPM reached the target. |
| Protected operation | Keep backend and firmware validation, authorization, limits, and device protections intact. The UI does not imply that a software STOP replaces the independent physical emergency stop. |
| Separate physical and simulation views | Physical and simulation page modules remain isolated. Shared components and API utilities live in their shared modules. |

### Current product experience

The application shell groups the pages into Monitor, Diagnose, Intelligence, Engineering, and Hardware & Device. Current navigation includes:

- **Monitor**: Overview, Live Monitor, Digital Twin.
- **Diagnose**: Diagnostic Summary, Anomaly Detection, Failure Prediction, Root Cause Analysis, Action Recommendations.
- **Intelligence**: Recovery Verification, Continuous Intelligence, Performance Evaluation, Edge Neural AI.
- **Engineering**: Scenario Studio and Lab, primarily simulation research tools, and Data Engineering (both modes; see `DATA_PLATFORM.md`).
- **Hardware & Device**: Hardware Manager and Firmware Manager.

The Physical Overview combines essential readings, active condition and recent activity with direct manual controls. Live Monitor provides time-series charts, event marks, current readings, provenance, and stale or invalid data warnings. The read-only Digital Twin provides a 3D view with a 2D fallback, component inspection, findings, sensor details, section and exploded views, and image export. Diagnostic pages support evidence review, hypotheses, predictions, recommendations, investigation, and recovery verification. Simulation pages provide scenario experiments, workflows, and evaluation tools.

### Device readings and control semantics

The physical interface can present Hall RPM, device-reported PWM, current, DC bus voltage, power, and temperature when available. Vibration RMS is not fitted on the physical adapter and must not be presented as a live physical measurement. Distinguish requested values from measured values and label simulated readings and model predictions explicitly.

The manual control workflow includes a requested duty or speed, ramp settings, command feedback, live device telemetry, and Stop Motor. SENT means the transport accepted a write. ACKNOWLEDGED means the ESP32 accepted the request. EXECUTED means the device reported completion. Device-reported PWM and measured Hall RPM provide evidence of what the board observed. The independent emergency-stop circuit remains a separate physical control.

### Current implementation and readiness

The supported firmware is in `firmware/` and implements the current TORQVA device protocol. The backend uses FastAPI, authenticated APIs, a device bridge, USB serial or Wi-Fi transport, WebSocket telemetry, and safety and access layers. The frontend uses React and Vite, with separate Physical and Simulation page modules and lazy-loaded analysis and Digital Twin pages.

Physical motor readiness is **unverified**. Software builds and simulated tests do not establish safe physical operation.

- **Proven on RIG-1, with motor power disconnected:** the board, its USB and Wi-Fi links, and its telemetry.
- **Still need hardware confirmation:** wiring, driver reset behavior and the firmware's motor protections.
- **Not installed or verified:** the physical emergency-stop circuit.

Keep this status clear in project-facing material and do not imply that physical motor operation has been proven.

The current Firmware Manager (Update Firmware, Code Editor, History) is verified in software only; its build, USB and restore paths have not run on a board. The Wi-Fi link has been verified on hardware, as the status section above describes. OTA through Firmware Manager has been performed and confirmed only on the LED-only bench profile, for the 1.0.0 → 1.1.0 → 1.1.1 updates: see [TORQVA_OTA_LED_BENCH_TEST.md](../testing/TORQVA_OTA_LED_BENCH_TEST.md). The 3.2.x production releases were installed with the guarded USB flasher. See [WIRELESS_ARCHITECTURE.md](WIRELESS_ARCHITECTURE.md), [TORQVA_HARDWARE_READINESS.md](../hardware/TORQVA_HARDWARE_READINESS.md), and [TORQVA_UI_CONTENT_AUDIT.md](../reports/TORQVA_UI_CONTENT_AUDIT.md).

---
## 2. Hardware

### The Rig at a Glance

| Part | Spec / Model | Role |
|---|---|---|
| **Microcontroller** | ESP32-S3 N16R8 (16 MB flash, 8 MB octal PSRAM) | Controller, runs `firmware`; USB-serial bridge to backend |
| **Motor** | RS-775 DC motor, 24 V | Test subject |
| **Motor driver** | BTS7960 / IBT-2 (43 A peak) | High-current H-bridge; forward only — firmware never drives LPWM |
| **Speed sensor** | A3144 Hall-effect sensor (TO-92) | 1 pulse/rev tachometer; tachometer only, never throttles motor |
| **Power monitor** | INA219 (high-side, 0.1 Ω shunt) | DC bus voltage + current; power = V × I (labelled DERIVED) |
| **Temperature** | DS18B20 OneWire (×1, motor housing) | Motor case temperature. No separate ambient sensor is installed |
| **Accelerometer** | ADXL345 3-axis | Raw total acceleration incl. gravity — **not** vibration RMS |
| **Display** | SH1106 OLED 128×64 | Local status annunciation only |
| **Status LEDs ×5** | GPIO 10–13 and 42 (Hall, temp, accel, INA, mic) | Sensor health indicators — not safety functions |
| **Buzzer** | GPIO 14 | Audible fault alert — not a safety function |
| **E-stop input** | GPIO 15 reserved, **unused** | No E-stop input is configured on v12 hardware (`ESTOP_INPUT = UNCONFIGURED`) |
| **Power supply** | 24 V DC bench PSU, current-limited | Motor supply; must share GND with ESP32 logic |

### Authoritative GPIO Map (`pinmap.h`)

> [!IMPORTANT]
> The source of truth is `firmware/lib/torqva_core/drivers/pinmap.h`. Nothing below is a verified wiring contract — wiring ID in every status frame stays `...-UNVERIFIED` until a human confirms the physical wires.

| Signal | GPIO | Interface | Notes |
|---|---|---|---|
| `OLED_SDA` | **4** | Software I²C | SH1106 OLED — annunciation only |
| `OLED_SCL` | **5** | Software I²C | |
| `TEMP_DATA` | **6** | OneWire | DS18B20; needs **4.7 kΩ pull-up to 3.3 V** |
| `INA_SDA` | **7** | I²C bus 1 (TwoWire 1) | INA219 — dedicated bus |
| `INA_SCL` | **8** | I²C bus 1 | |
| `HALL_INPUT` | **9** | Digital interrupt (`INPUT_PULLUP`, `FALLING` edge) | A3144; **1 pulse per revolution** assumed |
| `LED_MOTOR` | **10** | Digital output | Motor status LED |
| `LED_TEMP` | **11** | Digital output | Temperature status LED |
| `LED_ACCEL` | **12** | Digital output | Accelerometer status LED |
| `LED_INA` | **13** | Digital output | INA219 status LED |
| `LED_MIC` | **42** | Digital output | Microphone status LED |
| `BUZZER` | **14** | Digital output | Audible fault beep |
| `ESTOP_INPUT` | **unused** | — | GPIO 15 is intentionally unused on v12 hardware; no input is configured |
| `ADXL_SDA` | **16** | I²C bus 0 (Wire) | ADXL345 |
| `ADXL_SCL` | **17** | I²C bus 0 | |
| `R_EN` | **18** | Digital output | BTS7960 forward enable |
| `L_EN` | **21** | Digital output | BTS7960 reverse enable (held LOW — reverse never driven) |
| `RPWM` | **38** | PWM output (20 kHz) | BTS7960 forward PWM — ⚠ may conflict with on-board RGB LED on some DevKitC-1 v1.1 boards |
| `LPWM` | **39** | Digital output | BTS7960 reverse PWM (always 0) |
| `MOTOR_RELAY` | **−1** | UNCONFIGURED | No relay documented; firmware drives no relay |
| `LOCAL_RESET_BUTTON` | **−1** | UNCONFIGURED | No local reset button; in direct mode a latched trip clears by itself once its causes are gone, or by an authenticated `RESET_ESTOP` |
| `RFID_SS` | **1** | SPI | RC522 RFID reader |
| `RFID_SCK` | **2** | SPI | |
| `RFID_MOSI` | **3** | SPI | Conditional strapping pin, safe with this passive peripheral |
| `RFID_MISO` | **40** | SPI | |
| `RFID_RST` | **41** | Digital output | |
| `MIC_BCLK` | **47** | I²S | INMP441 microphone |
| `MIC_WS` | **48** | I²S | |
| `MIC_DIN` | **46** | I²S | Strapping pin, safe: SD tri-states while the clocks are idle |

**Reserved / unavailable GPIO on ESP32-S3 N16R8:**

| Range | Reason |
|---|---|
| 0, 3, 45, 46 | Boot strapping pins |
| 19, 20 | Native USB D−/D+ (`esp32s3` transport) |
| 26–32 | SPI flash |
| 33–37 | Octal PSRAM (N16R8) |
| 43, 44 | UART0 TX/RX (`esp32s3_uart` transport via CH343) |
| 39 | Also JTAG TCK — irrelevant unless JTAG is used |

### Sensor Wiring Details

#### INA219 — Power Monitor
| Signal | Connection |
|---|---|
| `VCC` | 3.3 V logic supply |
| `GND` | Common ground |
| `SDA` / `SCL` | GPIO 7 / 8 (dedicated I²C bus 1) |
| `VIN+` | 24 V power supply **positive** terminal |
| `VIN-` | Motor positive terminal (high-side, in-line) |
| I²C address | `0x40` (A0, A1 grounded) |
| Shunt | 0.1 Ω on-board (default; 0.05 Ω recommended for ±6.4 A range) |
| Bus limit | 26 V max — never regenerate or active-brake |

#### ADXL345 — Accelerometer
| Signal | Connection |
|---|---|
| `VCC` | 3.3 V |
| `GND` | Common ground |
| `SDA` / `SCL` | GPIO 16 / 17 (I²C bus 0, `Wire`) |
| `CS` | Tied HIGH (selects I²C mode) |
| `SDO / ALT` | Tied to GND → address `0x53` |
| I²C address | `0x53` (SDO low) or `0x1D` (SDO high) |
| Mount | Rigidly fixed to motor casing near front bearing; Z-axis perpendicular to housing surface; thermal tape or non-conductive epoxy |

#### DS18B20 — Temperature
| Signal | Connection |
|---|---|
| `VCC` | 3.3 V |
| `GND` | Common ground |
| `DATA` | GPIO 6, **4.7 kΩ pull-up to 3.3 V** mandatory |
| Index 0 | Motor housing (casing contact; thermal paste + insulation tape) |

#### A3144 Hall Sensor — Speed
| Signal | Connection |
|---|---|
| `VCC` Pin 1 | **4.5 V to 24 V** (A3144 datasheet); 3.3 V is below the minimum. The rail the rig uses is NOT VERIFIED. If it is 5 V, pull the open-collector output up to 3.3 V only (GPIO 9 is not 5 V tolerant) |
| `GND` Pin 2 | Common ground |
| `OUT` Pin 3 | GPIO 9, `INPUT_PULLUP`, `FALLING` edge interrupt |
| Air gap | 1.5 mm ± 0.5 mm to neodymium disc magnet |
| Magnet polarity | **South pole facing sensor face** |
| Pulses/rev | 1 (firmware constant `HALL_PULSES_PER_REV = 1.0f`) |
| RC filter (W1) | 1 kΩ + 1 nF on output line to suppress EMI |

> [!NOTE]
> The Hall sensor is a **pure tachometer**. It measures and displays shaft speed but never throttles or stops the motor. The `rpm_loss` safety trip watches for **zero Hall pulses while duty > 15%** for 3 s on the motor build (after the 2 s recent-pulse window) — that trips `RPM_LOSS`, but that is a motor protection trip (stall/sensor-disconnect), not speed control feedback.

#### BTS7960 Motor Driver
| Signal | GPIO | Notes |
|---|---|---|
| `R_EN` (forward enable) | 18 | HIGH = driver enabled; pull-down 10 kΩ to GND for safe default-off |
| `L_EN` (reverse enable) | 21 | Firmware always LOW; never drives reverse |
| `RPWM` (forward PWM) | 38 | 20 kHz; slew-rate limited to 30%/s; 70% duty cap |
| `LPWM` (reverse PWM) | 39 | Always 0 |
| Motor supply | 24 V bus | Star-grounded to PSU negative; common with ESP32 GND |
| Bulk capacitor | ≥ 470 µF / 35 V | At BTS7960 power input to absorb current spikes |

### I²C Bus Architecture

| Bus | Instance | GPIO | Devices |
|---|---|---|---|
| Bus 0 (`Wire`) | ADXL345 | SDA 16, SCL 17 | ADXL345 (0x53) |
| Bus 0 (`Wire`) | OLED | SDA 4, SCL 5 | SH1106 OLED (software I²C, separate) |
| Bus 1 (`Wire1`) | INA219 | SDA 7, SCL 8 | INA219 (0x40) |

Clock: 100 kHz standard / 400 kHz fast mode. Each sensor has 100 nF decoupling cap.

### Power Architecture

```
24 V DC bench PSU ─────────────────────────────────────┐
   │                                                    │
   ├── INA219 VIN+ (high-side measurement)              │
   │   └── INA219 VIN- → Motor + terminal              │
   │       └── Motor − terminal → PSU GND (common)     │
   │                                                    │
   ├── BTS7960 motor supply (through bulk cap ≥470µF)   │
   │                                                    │
   └── PSU GND ─────────────────── ESP32 GND (star)    │
                                       │                │
                              ESP32-S3 USB 3.3V reg     │
                              Sensor 3.3V rail (all)    │

NEVER: motor supply → ESP32 GPIO
NEVER: active braking / regeneration (INA219 bus limit 26 V)
```

### Emergency stop

There is no E-stop input or E-stop state in the current architecture. GPIO 15 is intentionally unused (`ESTOP_INPUT = UNCONFIGURED` in `pinmap.h`), the `EXTERNAL_ESTOP` trip reason and the `TORQVA_ESTOP_INPUT_WIRED` build flag were removed, and the `es` field of the `status` frame is still emitted by firmware. The stop paths are the operator STOP command (it does not wait for a session renewal and supersedes motion commands that arrived before it; see STOP priority in [CONTROL_ARCHITECTURE.md](CONTROL_ARCHITECTURE.md)), `SET_SPEED 0`, and a controller restart by the task watchdog. **The current firmware source evaluates no electrical or thermal protection and does not stop when the session or the host link is lost** ([OPERATING_LIMITS.md](OPERATING_LIMITS.md)); the values listed below are stored and reported. A physical cut-off (power switch or relay) is a rig decision outside TORQVA software.

> [!IMPORTANT]
> GPIO 15 is also `XTAL_32K_P` on the ESP32-S3. Confirm on your board's schematic that no 32 kHz crystal or other circuit uses it before wiring.

### Mechanical Setup

| Item | Requirement |
|---|---|
| Motor mounting | Screwed/clamped to rigid baseplate; guard around rotating disc; safety glasses |
| Magnet | Neodymium disc epoxied to shaft hub/disc; South pole facing Hall sensor face; gap 1.5 mm ± 0.5 mm |
| Masses (imbalance tests) | Screwed through the disc — never taped or glued |
| ADXL345 | Rigidly fixed to motor casing, non-conductive epoxy or thermal tape; Z-axis ⊥ housing surface |
| DS18B20 | Probe tip against motor stator casing; thermal paste + insulation tape |
| Wiring | Short sensor leads, twisted with ground, routed away from motor power leads |

### Pre-Power Checklist

- [ ] Motor securely bolted to bench; disc guard in place
- [ ] 24 V DC bench PSU set to current limit ≤ 3.5 A (unloaded; adjust after measurement)
- [ ] INA219 `VIN+` → PSU +; `VIN-` → Motor +; bus < 26 V
- [ ] Common GND between ESP32, PSU negative, and all sensor GNDs (star point)
- [ ] 4.7 kΩ pull-up verified on DS18B20 `DATA` line (GPIO 6)
- [ ] Shaft magnet secure; Hall air gap 1.5 mm; South pole facing sensor
- [ ] GPIO 38 / RPWM: confirm not shared with on-board RGB LED on your DevKitC-1 revision
- [ ] ESP32-S3 connected via USB to host PC; COM port visible in Device Manager
- [ ] Backend running (`TORQVA_TOKENS` set, correct port)
- [ ] Device page shows `PHYSICAL DEVICE CONNECTED` and valid sensor readings

### Connection

USB serial (CH340/CH343, CP210x, FTDI, or native USB-CDC). The backend owns the serial port; the browser never touches it. Auto-connect activates when exactly one supported USB-serial device is present.

**USB environments:**
| Connector | PlatformIO env | Serial routing |
|---|---|---|
| CH343 "UART" connector | `esp32s3_uart` | UART0 (GPIO 43/44) |
| Native "USB" connector | `esp32s3` | USB-CDC (GPIO 19/20) |

---

## 3. System Architecture

```
sensors → ESP32-S3 firmware (firmware)
        → USB serial (TORQVA protocol v1, JSON lines)
        → Python backend (FastAPI, serial_bridge.py)
        → REST + WebSocket (/api/torqva/*)
        → React website (Vite, http://localhost:5173)

website → authenticated API → role check → command validation (control/manual.py)
        → DeviceBridge → USB or Wi-Fi → firmware validation
        → ACK → observed state
(the Safety Supervisor and command dispatcher belong to the simulation incident loop only)
```

### Two Completely Separate Data Paths

| Path | Source | Key module | Served at |
|---|---|---|---|
| **Physical** | Real ESP32-S3 board | `serial_bridge.py` | `/api/torqva/device/*`, WebSocket `/api/torqva/ws` |
| **Simulation** | Deterministic motor simulator | `service.py`, `sim.py`, `pipeline.py` | `/api/torqva/status`, `/telemetry`, `/incidents`, … |

A third path handles **firmware updates** (OTA): `firmware.py` stores signed images; the ESP32 downloads over HTTPS, verifies ECDSA + SHA-256, restarts, confirms after self-tests or rolls back automatically.

### AI Layers (C1–C6)

| Layer | Module | What it does |
|---|---|---|
| **C1** Anomaly detection | `detection.py` | Per-speed-bin self-learning baseline; Mahalanobis anomaly score ÷ learned threshold |
| **C1 Robust** (opt-in) | `c1_robust.py` | Adaptive baseline with trusted warm-up attestation; `UNFAMILIAR` verdict; default off |
| **Hypotheses** | `hypotheses.py` | Bayesian ranking of 6 fault types: imbalance, looseness, overload, cooling failure, supply voltage, sensor fault |
| **C2** Outcome prediction | `prediction.py` | Grey-box action-conditioned predictors; split-conformal 90% intervals; risk score |
| **C2 Noise-aware** (opt-in) | `c2_robust.py` | Same point predictions; noise-aware intervals; explicit supported/unsupported/insufficiently-validated |
| **C3** Decision gate | `gate.py` | Deterministic confidence-aware rules: ACT / REQUEST_MORE_DATA / RUN_DIAGNOSTIC_TEST / SAFE_STOP / ESCALATE_HUMAN / SENSOR_UNRELIABLE |
| **C4** Diagnostic tests | `diagnostics.py` | T1 (speed step to 70%), T3 (thermal observation), T4 (coast-down); selected by information gain |
| **C5** Recovery verification | `recovery.py` | Declares recovery only from fresh telemetry after device acknowledged an action |
| **C6** Learning / attestation | `learning.py`, `attestation.py` | Gated versioned learning; operator-attested healthy references for adaptive C1 |
| **Safety Supervisor** | `supervisor.py` | Deterministic, no ML; mints the only actions the dispatcher accepts |
| **Unified workflow** | `workflow.py` | Chains C4→C1→C2→C3→C5 in one request (simulation). Physical mode runs the pattern as SET_SPEED / STOP direct-control commands, checks each against the device's answer and records measurements; it makes no diagnosis (no validated physical model) |

> [!NOTE]
> C1–C6 are developed and evaluated **in simulation only**. Physical AI analysis shows "WAITING FOR VALID PHYSICAL TELEMETRY" because C1 was trained on simulated data with vibration RMS, which the firmware doesn't yet measure.

### Persistence

`store.py` — in-memory SQLite, created fresh at every backend start (no migration history). Tables: `docs` (primary key `(kind, id)`, every row tagged SIMULATED/MEASURED/PREDICTED), `audit` (append-only, enforced by DB triggers), `ref_versions` (immutable C6 reference versions). Simulation records keyed by session `S1/…`, physical records by `PHYSICAL/…` — the two namespaces never collide.

### Speed Classification & Alarm System

```
IDLE    : drive is off / rpm < 50 rpm                  → silent
NORMAL  : 1100–1500 rpm (nominal 1300 rpm)             → silent
WARNING : 700–1099 rpm or 1501–1900 rpm               → 1 beep / 3 s (660 Hz)
CRITICAL: < 700 rpm (stall) or > 1900 rpm (overspeed)  → 3 rapid beeps / 1.5 s (1200 Hz)
UNKNOWN : drive active, Hall reading invalid/missing    → "SPEED UNAVAILABLE" banner (not "0 rpm CRITICAL")
```

The Hall sensor is a **pure tachometer** — it measures and displays speed but never throttles or stops the motor. The duty cycle slider and RPM setpoint are independent open-loop and closed-loop controls.

---

## 4. Firmware (`firmware`)

Built with PlatformIO (C++, Arduino framework). Host-tested core library at `lib/torqva_core/`.

### Key Firmware Modules

| Module | File | Role |
|---|---|---|
| Limits (versioned) | `torqva_limits.h` | Default safety limits; `max_rpm=0` = not commissioned |
| Safety monitor | `safety.*` | Latching EMERGENCY_STOP trips |
| Ramp / PI / drive | `control.*` | 30%/s slew, 70% duty cap, anti-windup, coast-only stop |
| Command validator | `commands.*` | Type / range / TTL / sequence / auth; STOP never refused |
| Test executor | `testexec.*` | T1/T3/T4 on-device; aborts on trip/link loss |
| Protocol | `protocol.*` | JSON lines, allocation-free |
| Device | `device.*` | Composes the above; hardware-agnostic `HalIn`/`HalOut` |
| Simulated plant | `simplant.*` | Deterministic sim plant for firmware-in-the-loop tests |
| Hardware HAL | `src/main.cpp`, `src/drivers/config_pins.h` | Compile-only; control disabled without `-DTORQVA_CONTROL_ENABLED=1` |

### Safety Trips

All trips latch `EMERGENCY_STOP` and stop the drive. In direct mode the latch clears in two ways, both only once **every** cause has been gone (`protective_fault_clear`): by itself 1 s later, or at once by an authenticated `RESET_ESTOP` (the *Clear latched fault* button), which the firmware refuses with `FAULT_ACTIVE` while a cause persists. No local reset button is needed in direct mode. Neither ever restarts the motor: it stays IDLE until a new START. `OUTPUT_INIT_FAULT` does not auto-clear.

> [!NOTE]
> A measured **OVERSPEED**, **RPM_LOSS** or any other trip latches, stops the drive that cycle (the controller goes IDLE and its target is cleared), and blocks START with `PROTECTIVE_TRIP_LATCHED` until it clears as above. The earlier `non_latching_direct` variant (a trip cleared on the next cycle) no longer exists in the source; it survives only in the 2 Dec baseline snapshot under the physical-validation reports.

| Trip Reason | Condition |
|---|---|
| `OVER_CURRENT_SUSTAINED` | Current > 4.0 A for > 2000 ms |
| `OVER_CURRENT_INSTANT` | Current > 5.0 A (instantaneous) |
| `TEMP_STOP` | Housing temp > 60 °C |
| `VIBRATION` | Vibration RMS > `vib_rms_stop_g` (disabled — not commissioned) |
| `RPM_LOSS` | No *recent* Hall pulse (a pulse counts as recent for 2000 ms, `HALL_TIMEOUT_MS`) while duty > 15 % for `rpm_loss_ms` = 3000 ms on the motor build (`HALL_FAULT_MS`; the compiled default is 1000 ms) |
| `VOLTAGE_LOW` | Bus voltage < 20.0 V |
| `VOLTAGE_HIGH` | Bus voltage > 25.5 V |
| `HEARTBEAT_LOST` | No backend heartbeat for > 2000 ms |
| `SENSOR_INVALID` | Critical sensor invalid for > 500 ms |
| `RESET_FAULT` | Watchdog, brown-out or panic restart latched until intentional reset |
| `OUTPUT_INIT_FAULT` | PWM initialisation failed; driver stays disabled |

**Safety architecture (independent layers):**
```
Device firmware SafetyMonitor  (latching, deterministic, no ML)
        ↓
Backend command validation     (control/manual.py: role, parameter and PWM-cap checks; the Safety Supervisor guards the simulation only)
        ↓
UI                             (display only, never source of safety decision)
```

### Default Safety Limits (`torqva_limits.h`)

> [!NOTE]
> These are the compiled-in defaults of `torqva_limits.h`. Motor builds override several of them in `setup()` (`firmware/src/main.cpp`), and a stored or authenticated configuration overrides six
> more at runtime. The effective order and the value of each limit are in [OPERATING_LIMITS.md](OPERATING_LIMITS.md); the table below is layer 1 only.

| Parameter | Default | Notes |
|---|---|---|
| `ramp_pct_per_s` | **30 %/s** | Max duty slew rate |
| `max_duty_pct` | **70 %** | Absolute duty cap |
| `current_stop_a` | **4.0 A** (sustained) | Over-current trip threshold |
| `current_stop_ms` | **2000 ms** | Sustained duration before trip |
| `current_inst_a` | **5.0 A** | Instantaneous trip (assumption — PSU limit unknown) |
| `temp_warn_c` | **50 °C** | Warning threshold |
| `temp_stop_c` | **60 °C** | Emergency stop |
| `vib_rms_stop_g` | **0** (not commissioned) | ≤ 0 disables imbalance tests |
| `rpm_loss_duty_pct` | **15 %** | Duty above this with no Hall pulses → stall/sensor-loss trip |
| `rpm_loss_ms` | **1000 ms** compiled default; **3000 ms** on the motor build (`lim.rpm_loss_ms = HALL_FAULT_MS`, `firmware/src/main.cpp`) | Duration of "no recent pulse" above `rpm_loss_duty_pct` before `RPM_LOSS` trips |
| `volt_min_v` | **20.0 V** | Low-voltage trip |
| `volt_max_v` | **25.5 V** | High-voltage trip |
| `heartbeat_timeout_ms` | **2000 ms** | Backend heartbeat dead-man timer |
| `sensor_invalid_ms` | **500 ms** | Critical signal invalid for this long → `SENSOR_INVALID` trip |
| `max_rpm` | **3,000 rpm** (`OPERATING_RPM_MAX`) | Operating ceiling. A stored or requested value above it is clamped on restore and a `cfg` above it is refused (`RPM_ABOVE_OPERATING_RANGE`). The overspeed trip is 1.2 × this value. Until 2 Dec 2026 the backend pushed 20,000, which moved the trip to ≈ 24,000 rpm. |

> [!NOTE]
> Direct operator control is active by default. Physical RPM setpoint and duty cycle commands are executed immediately without human attestation gates or commissioning blockers. That is also why powered testing is blocked: see the caution in the status section.

### PlatformIO Environments

| Env | Use |
|---|---|
| `native` | Host unit tests (no hardware, no Arduino dependency) |
| `fitl` | Firmware-in-the-loop CLI — real `torqva_core::Device` + SimPlant running on host; used by backend tests |
| `esp32s3` | Native USB-CDC connector (`ARDUINO_USB_CDC_ON_BOOT=1`); Serial = chip's USB-CDC |
| `esp32s3_uart` | CH343 "UART" connector (UART0); Serial = GPIO 43/44 |
| `esp32s3_wireless` | Production firmware + authenticated Wi-Fi device link (`TORQVA_WIFI_LINK=1`), native USB |
| `esp32s3_uart_wireless` | Same, serial on UART0 (CH343) |
| `esp32s3_ota_led_v100` | OTA bench profile v1.0.0 — LED on GPIO 5, blink 500 ms, no motor hardware |
| `esp32s3_ota_led_v110` | OTA bench profile v1.1.0 — LED blink 100 ms |
| `esp32s3_ota_led_v111` | OTA bench profile v1.1.1 — adds Wi-Fi link (WebSocket/TLS to backend) |
| `esp32s3_ota_led_v112` | OTA bench profile v1.1.2 — adds USB output non-blocking fix (`usb_out.cpp`) |

> [!NOTE]
> OTA bench profiles (`esp32s3_ota_led_*`) use a single LED on GPIO 5 and have **no motor hardware**. They are used to validate the OTA update path without a motor rig. `TORQVA_CONTROL_ENABLED` is intentionally absent — the firmware will not compile it if set in a bench profile.

**Build flags of note:**
- `-DTORQVA_CONTROL_ENABLED=1` — required to allow START / SET_SPEED commands; absent = motor commands rejected
- `-DTORQVA_KEY=\"dev-key-change-me\"` — shared HMAC key; **must be changed** before any deployment
- `-DTORQVA_DEVICE_ID=\"RIG-1\"` — device identifier reported in every status frame

### Wire Protocol (v1)

**Host → Device** (one JSON object per line):
```json
{"id":7,"type":"SET_SPEED","p":1500,"p2":0,"p3":0,"ttl":5000,"age":0,"seq":12,"k":"<hmac-key>"}
```

**Device → Host**: `ack` (ACCEPTED|REJECTED|COMPLETED|ABORTED + reason), `fast` (10 Hz telemetry), `slow` (1 Hz), `status` (1 Hz + on change).

Diagnostic frames (additive, observation only, nothing in control or safety reads them):

- `ctl` (5 Hz, ≤ 319 characters): last three raw Hall periods (µs), accepted / rejected / recheck-rejected edge counts, Hall age, raw 1/median RPM `rr`, counts-over-window RPM `rw`, smoothed RPM consumed by the controller `rf`, feedforward / P / I contributions, requested and applied duty, voltage-compensation scale, flag bits `fl` (new pulse, PI stepped, deadband, slew-blocked, saturation hi/lo, integrated, standstill wait, demand clipped), PI step and pulse-flag counters, worst loop execution time and period, min/max RPM in the window.
- `cfgx` (every 5 s): ELF SHA-256 prefix of the running image, build time, source fingerprint (`firmware/tools/src_hash.py`), Kp, Ki, effective `max_rpm` / duty / voltage limits, ramp, deadband, feedforward and pulse-gating state, whether NVS limits were restored. Identifies the flashed image independently of the version string.

The backend parses both (`wire_protocol.py`), shows `cfgx` as `device_build` in the device status, and appends raw `ctl` frames to a daily diagnostics log under `backend/data/diagnostics/`; the recording CSV schema is unchanged.

Quality bitmask `q` per `fast` frame: bit 0 current, 1 voltage, 2 housing, 3 retired (formerly the ambient probe; always clear), 4 rpm, 5 vibration. Clear bit = INVALID — the value is never displayed as a number.

---

## 5. Backend

### Tech Stack

- **Python 3.13**, FastAPI + Uvicorn, Pydantic v2, NumPy, PySerial
- **In-memory SQLite** (no migrations, no deployed database)
- **pytest** (1573 tests in 94 files), `cryptography`, esptool 4.x and `esp-idf-nvs-partition-gen` (USB provisioning)

### Package layout (`backend/torqva/`: sub-packages plus the top-level `service.py`)

| Sub-package | Modules |
|---|---|
| `api/` | `routes`, `device_routes`, `hardware_routes`, `diagnostics_routes`, `edge_ai_routes`, `recording_routes`, `simulation_routes`, `firmware_routes`, `provisioning_routes`, `request_guard` |
| `device/` | `serial_bridge`, `transport`, `wire_protocol`, `device_link`, `autoconnect`, `discovery`, `readiness`, `provisioning`, `network_switch`, `nvs`, `operation_lock`, `pki`; `firmware/` (`firmware`, `compiler`, `assistant`, `usb_flasher`) |
| `access/` | `auth`, `device_keys` |
| `safety/` | `device_config`, `limits_manager`, `operating_policy` |
| `control/` | `commands`, `manual` |
| `telemetry/` | `recording`, `decimation`, `device_state`, `events` |
| `analysis/` | `detection`, `hypotheses`, `prediction`, `diagnostics`, `recovery`, `learning`, `attestation`, `investigation`, `workbench`, `pipeline`, `workflow`, `evaluation`, `incident`, `lab`, `physical_adapter`, `report` |
| `simulation/` | `sim`, `simdevice`, `scenarios` |
| `research/` | `c1_robust`, `c2_robust`, `c4_robust`, `c2_conditional`, the `*_study` harnesses, `generalization_study` |
| `incident_pipeline/` | `supervisor`, `gate`, `dispatch` (the simulation incident loop; the Diagnostic Workflow itself is `analysis/workflow.py`) |
| `intelligence/` | the nine intelligence pages' services (`anomaly`, `prediction`, `diagnostics`, `investigation`, `recommendation`, `recovery`, `learning_hub`, `incidents`) and the Copilot (`copilot*`, retrieval, claim validation) |
| `edge_ai/` | Edge Neural AI: dataset, features, model, registry, parity and verification (software-only, synthetic-trained) |
| `models/`, `shared/` | `schemas`; `store` |

The table below lists the modules by responsibility. File names are as above, and some names in it predate the sub-package split.

| Module | Responsibility |
|---|---|
| `api.py` | Main router; simulation pipeline endpoints; physical synthesis when bridge is connected |
| `serial_bridge.py` | USB serial bridge; device snapshot; command lifecycle (`request_command` → `control/manual.py`); authenticated sessions |
| `device_routes.py` | Physical device REST endpoints: status, history, commands, configuration, OTA; physical C5/C6 endpoints |
| `auth.py` | Bearer token auth (SHA-256 hashes); roles: viewer / operator / admin |
| `schemas.py` | Pydantic models: Telemetry, Command, Ack, Hypothesis, Prediction, SafetyDecision, RecoveryAssessment, etc. |
| `supervisor.py` | Deterministic Safety Supervisor |
| `workflow.py` | Unified Diagnostic Workflow: C4→C1→C2→C3→C5 in one request |
| `workbench.py` | Analyst workbench: multi-step test sequences on a simulator copy; trace, receipts, counterfactual |
| `investigation.py` | Investigation trace, evidence sufficiency, adaptive testing, Decision Receipts |
| `detection.py` | C1 anomaly detection (shipped baseline) |
| `c1_robust.py` | C1 adaptive baseline with attestation (opt-in) |
| `hypotheses.py` | Fault hypothesis Bayesian ranking |
| `prediction.py` | C2 outcome prediction + conformal intervals |
| `c2_robust.py` | C2 noise-aware variant (opt-in) |
| `gate.py` | C3 decision gate |
| `diagnostics.py` | C4 diagnostic test library |
| `recovery.py` | C5 recovery verification |
| `learning.py` | C6 learning case selection |
| `attestation.py` | C6 operator-attested healthy reference versions |
| `service.py` | Simulation orchestrator |
| `sim.py` | Deterministic motor simulator |
| `simdevice.py` | Simulated device state |
| `store.py` | In-memory SQLite document store |
| `pipeline.py` | Simulation pipeline coordinator |
| `dispatch.py` | Command dispatcher (TTL, retries, ack tracking, idempotency) |
| `evaluation.py` | Simulation evaluation run reader |
| `firmware.py` | OTA firmware validation, signing, deployment |
| `firmware_routes.py` | Firmware Manager REST endpoints |
| `device_link.py` | Device connection state machine |
| `device_transport.py` | Serial transport layer |
| `device_protocol.py` | TORQVA protocol parser |
| `device_keys.py` | Per-device session key management |
| `autoconnect.py` | Auto-connect USB port scanner |
| `physical_adapter.py` | Physical telemetry adapter for AI layers |
| `incident.py` | Incident tracking |
| `prediction.py` | C2 predictor |
| `lab.py` | Research lab sessions |
| `scenarios.py` | Simulation scenario definitions |
| `c1_study.py`, `c2c4_study.py`, `c2cov_study.py`, `c4cal_study.py` | Research study harnesses (eval artifacts) |
| `c1_robust.py`, `c2_robust.py`, `c4_robust.py` | Opt-in improved variants |
| `generalization_study.py`, `c2_conditional.py` | Research modules |
| `gate.py` | C3 decision gate |
| `recording.py` | Crash-safe session telemetry recorder (`readings.csv`, `events.csv`, `session.json`, `checksums.sha256`) |
| `decimation.py` | Min/max downsampling preserving extreme peaks, valleys, and true telemetry gaps |
| `limits_manager.py` | Centralized operational/safety limits manager & audit change log (`torqva_limits.h` defaults) |
| `report.py` | Standalone HTML session report generator reconstructed from session disk directories |
| `provisioning.py` | USB Wi-Fi provisioning job with staged networks. It reads the board's NVS and writes only the Wi-Fi entries, keeping the device key, OTA last-known-good and limits. |
| `network_switch.py` | Remote staged network switch over the authenticated link, with verified rollback |
| `nvs.py` | Shared NVS planner, parser and encoder. The newest copy of an entry wins, and each namespace is opened once. |
| `operation_lock.py` | One lock shared by provisioning, USB flashing and OTA deploy. It quarantines the board after an unverified flash write. |
| `readiness.py` | Wireless readiness states, each with its real reason |
| `pki.py` | Bench CA and gateway certificate (host check and reissue) |

### Direct Hardware Operation & Operating Limits

TORQVA operates in direct mode with zero blockers and automated verification:
- **No human check barriers**: written attestation forms and manual confirmation phrase requirements are eliminated.
- **Defaults** (`config/defaults/device_config.json`; the live file is `backend/data/device_config.json`): `max_current_a`: 3.0 A, `min_voltage_v`: see the voltage note below, `max_voltage_v`: 26.0 V, `max_temp_c`: 60.0 °C, `max_rpm`: **3,000 rpm**, `max_duty_pct`: 100%. A stored `max_rpm` above 3,000 is clamped when the file is loaded (`clamped_on_load`).
- **No blockers**: command dispatch is limited only by request validation, the operating-mode limits and the connection state.

**Active Operating Limits:**

| Limit | Value |
|---|---|
| Max current | 3.0 A |
| Min voltage | **Unresolved.** Compiled default 0.0 V, a stale 9.0 V comment, 1.0 V stored and enforced. Firmware rejects ≤ 0. Proposed 9.0 V, pending verified motor and supply ratings (the BTS7960 operates at 5.5–27.5 V per its datasheet). |
| Max voltage | 26.0 V |
| Max temperature | 60 °C |
| **Max RPM** | **3,000 rpm** |
| Max duty | 100 % |

> [!NOTE]
> Physical motor operation is **enabled**. Direct operator commands (START, SET_SPEED, STOP) are executed immediately without blocking interlocks.

### Users & Roles

| Role | Permissions |
|---|---|
| **viewer** | Read-only; can request STOP |
| **operator** | Start simulations; physical START, speed, PWM and ramp commands |
| **admin** | Everything an operator can do, plus the audit log and the device connection and administration routes |

STOP is available to **every signed-in role** while the device is connected.

### Authentication

Token-based (`TORQVA_TOKENS` env var, SHA-256 hashes). The API **fails closed** without tokens — returns 401 to all requests. The published development token (`local-dev / admin`) is accepted only when the backend and the Vite server are bound to loopback and the launcher sets `TORQVA_ALLOW_PUBLIC_DEV_TOKEN=1` (`npm run dev` does); on any other bind the launcher refuses it and requires a token of your own, and the backend drops its digest otherwise. See `docs/reports/SECURITY_AUDIT.md` (4 Dec 2026, final closure pass).

---

## 6. Frontend

### Tech Stack

- **React 18**, Vite 5, Recharts 2 (lazy-loaded charts), Three.js 0.186 (3D Digital Twin, lazy-loaded)
- **Lucide-react** icons, Vitest + Testing Library
- Light/dark theme design system in CSS tokens (`torqva.css` → `styles/` split)

### App Structure

See the [current frontend and repository layout](REPOSITORY_STRUCTURE.md).

### Navigation Structure

```
Monitor
  ├── Overview
  ├── Live Monitor
  └── Digital Twin

Diagnose  (route keys: workflow, diagnostics, predictions, tests, interventions)
  ├── Diagnostic Summary     ← (both modes, one click)
  ├── Anomaly Detection
  ├── Failure Prediction     (Continue / Reduce speed / Stop what-ifs)
  ├── Root Cause Analysis    (cause is understood before a solution is chosen)
  └── Action Recommendations (preview, send, track one corrective action)

Intelligence
  ├── Recovery Verification  (C5)
  ├── Continuous Intelligence (C6)
  ├── Performance Evaluation
  └── Edge Neural AI

Engineering
  ├── Scenario Studio
  ├── Lab
  └── Data Engineering

Hardware & Device
  ├── Hardware Manager  (#/device/<tab>[/<section>])
  │     ├── Connections      (default: USB, Wi-Fi, saved networks, staged switch)
  │     ├── Hardware         (inventory from the capability registry)
  │     ├── Configuration    (Pin Mapping: live 3D breadboard wiring workspace, wiring diagram, pin table · Sensor Calibration · Motor Configuration · Peripherals · backup/restore)
  │     └── Diagnostics      (Run Hardware Check, communication health, recovery, logs)
  └── Firmware Manager  (#/firmware)  (build, sign, flash and OTA only)
```

The old page ids `control` and `connection` open Connections, `devices` opens Hardware, and the old tab ids `#/device/system` and `#/device/connection` open Connections.
The full design is in [HARDWARE_MANAGER.md](HARDWARE_MANAGER.md).

---

## 7. Key Features In Detail

### Physical Mode (Default)

- **Status strip**: 4 tiles — device connection, safety/blockers, measured speed (Hall), system health
- **Speed alarm**: zone-based with Web Audio API beeps (WARNING: 660 Hz / 3s; CRITICAL: 1200 Hz × 3 / 1.5s); mutable
- **Motor Control panel**:
  - Duty cycle (open loop) — direct PWM control, 0–100% with presets
  - RPM setpoint (closed loop via Hall feedback) — nominal 0–3,000 rpm scale, an extended-range toggle that appears only when the device limit exceeds 3,000 rpm (currently never)
  - Auto-stop timer (5s / 10s / 30s / continuous)
  - STOP always prominent, available to all signed-in roles
  - Continuous Run Mode — dynamic speed changes without stopping
- **Hall sensor** — tachometer only: measures and displays speed, never throttles or stops motor
- **Live telemetry tiles**: RPM, current, housing temp, voltage, power, acceleration
- **Hardware & Device**: Hardware Manager (connections, inventory, configuration, diagnostics, operational limits) and Firmware Manager (firmware build, signing, flashing and OTA)

### Simulation Mode (Demo)

- Scenario Studio: 5 presets (healthy baseline, recoverable imbalance, analyst review, persistent overload) + custom
- Full C1→C6 pipeline visible: anomaly scores, hypothesis bars, gate decisions, predictions with 90% intervals, test sequences, approval flow, C5 recovery verdict
- Event timeline with numbered markers on live charts
- Decision Receipts (SHA-256 digest, JSON export)
- Counterfactual lab: run Continue/Reduce/STOP on separate simulator snapshots and compare with C2 predictions

### Diagnostic Workflow (Both Modes)

One-click workflow:
1. Pick test pattern (T1 speed step / T3 thermal / T4 coast-down / speed-response sweep / adaptive)
2. Choose policy: *ask me to authorize* (default) or *auto-execute when gate permits*
3. Press **Run Diagnostic Workflow**
4. Backend runs: test sequence → evidence → C1 diagnosis → C2 predictions → C3 routing → C5 verification
5. UI shows 10 stages with real status/timestamps, evidence cards, recommended action, authorization, and verification

Idempotency key prevents double-submit. Latest workflow restored after browser refresh.

**Physical mode** (a device is connected and a speed setpoint is known; otherwise the run is BLOCKED and nothing is sent): the pattern is sent from the host as ordinary
SET_SPEED / STOP commands (there is no on-device test command), each step with the same dwell time as before. Every command is read back from the bridge's command record and,
for a speed, from the setpoint the device itself reports, never assumed from the fact that it was sent. A rejected, failed, unanswered (bounded wait, then reported), unconfirmed
or interrupted step ends the run as FAILED with outcome `COMMAND_NOT_EXECUTED`, `COMMAND_UNCONFIRMED` or `DIAGNOSTIC_INTERRUPTED`; its measurements are marked INVALID or INCOMPLETE and are
not diagnostic evidence; no later step is sent, nothing is retried and the workflow sends no extra STOP (the operator keeps manual control; a manual command ends the sequence).
A measured speed that differs from the setpoint is evidence, not a failed command. A completed run ends at MORE_EVIDENCE_REQUIRED: no diagnosis, prediction or recommendation exists for
physical data, so a physical workflow never awaits authorization (`POST /workflow/runs/{id}/authorize` answers 409 for it).

### Diagnostic Intelligence V2 (the eight diagnostic pages, both modes)

Each page opens with a short, plain upper workspace (what is happening, how sure, what to do next) and keeps the detailed engineering evidence in expanders below it. One unified component set serves Physical and Simulation; the analysis context carries identifiers only (incident, hypothesis, action, command), so a page change, refresh or direct link keeps the same incident.

| # | Page | What the upper workspace answers |
|---|---|---|
| 1 | Diagnostic Summary | The current condition from the backend, with no invented issue; the primary next action |
| 2 | Anomaly Detection | Whether behaviour is abnormal, and which signals say so; missing sensors never read as normal |
| 3 | Failure Prediction | Continue / Reduce speed / Stop what-ifs (read-only preview) with assumptions and uncertainty |
| 4 | Root Cause Analysis | Hypotheses with status labels (`Confirmed` only for the backend's `CONFIRMED`), an evidence matrix with a text legend |
| 5 | Action Recommendations | Preview the exact command, send it once, track it; blocked when it would START a stopped motor, when the recommendation is stale, or when execution is uncertain |
| 6 | Recovery Verification | Three independent assessments (outcome, speed, symptom); a commanded slowdown can improve symptoms without repairing a fault, so `NOT_COMPARABLE` is kept |
| 7 | Continuous Intelligence | Evidence class and task matrices; verified physical evidence kept apart from simulation |
| 8 | Performance Evaluation | The basis matrix; physical accuracy shows "Unavailable" rather than an invented figure |

**Target reached** (Pages 5 and 6; the shared `targetReached.js` module). The band is the larger of 2 % of the target and 1.5 × the firmware's proportional deadband (0.4 % of target, clamped to 3..12 rpm): ±20 rpm at 1,000 rpm, ±10 rpm at 500 rpm. The speed must also stay inside the band on fresh readings (3 s, at least 3 samples spanning 2 s; widened to 2.5 × the median gap when the page is polling). The earlier 40 rpm / 3 % figure is the backend's *saturation* test and now only serves that purpose. The pages show requested speed, measured speed, deviation (rpm and %) and the band. This is the controller's design accuracy; the rig's real Hall scatter is NOT VERIFIED.

**STOP.** A STOP raises the bridge's stop epoch and goes straight to the single writer. Motion commands that arrived earlier are rejected with `SUPERSEDED_BY_STOP` at two points (after the manual lock, and inside the wire lock just before the write), so the wire order is never "STOP, then motion". Authentication, sequence numbering and the single-writer rule are unchanged. A diagnostic step's own STOP does not supersede anything; an unauthorised or not-connected STOP supersedes nothing. Measurements: the `stop-contention-before` and `stop-contention-after` JSON files in the report folder's `e2e` directory (regenerate with the `measure_stop_contention.py` script).

**Physical command path.** Page 5 sends only `SET_SPEED` or `STOP` through the existing authenticated bridge. The recorded command id is read back from the bridge's command list; a request that left without an answer is "execution uncertain" and is never resent.

**Verification in this work** (all in software): browser scenarios 71/0 in Simulation and 44/0 against a mocked device; 80 screenshots across both themes and three sizes with 0 overflow and 0 console errors; accessibility audit 16/16 clean. See the two reports linked in the status table.

### Digital Twin

The Digital Twin is read-only: **no rendering control issues a motor command.** Design, measurements and limits:
`docs/reports/digital-twin-photorealistic-v1/REPORT.md`; sources of the motor drawing: `REFERENCES.md` in the same folder.

- **Model:** an interactive 3D model (Three.js 0.186, WebGL 2), with a 2D SVG fallback. All geometry and textures are generated in code; no model or texture files are loaded.
- **Subject:** the whole rig, or the motor on its own.
- **Exploring:** 39 components, each selectable, with a searchable tree, numbers on the model, isolate, hide and restore. Explanations and their basis are in
  `frontend/src/shared/twinGuide.js`; the rules of the view state are in `twinExplore.js`.
- **Tours:** *Inspection* (15 components, outside to inside) and *How it works* (8 animated steps). Their arrows are an illustration, marked as such, and independent of telemetry.
- **Motor accuracy:** the outer shape follows a 775-size data sheet. The inside (magnets, slots, windings, commutator, brushes, bearings) is **representative**: the motor of the
  rig was not measured or opened. Every part states this basis.
- **Views:** assembled, exploded (with distance), cutaway (through the motor axis, or X/Y/Z planes with position and flip) and transparent (see-through casing). Hatched section faces
  are a drawing convention.
- **Camera:** orbit, pan, zoom, keyboard steps, front, rear, side, top, isometric and internal views, focus, isolate, restore, orthographic projection, fullscreen.
- **Part inspection:** each component shows where it is, what it does, how and why, possible symptoms, what is measured, and what the drawing is based on. No part temperature or fault
  probability is invented.
- **Overlays:** *Electrical flow* follows the measured current only; *Thermal* colours the casing with the one housing reading (there is no temperature field); *Vibration* shakes the drawing by an illustrative amount that follows the
  RMS value (not a displacement). A missing or stale value is said to be so.
- **Status colours:** parts are tinted only from the real status of each reading; parts without a sensor are dimmed.
- **Shaft animation:** time based, at 1/40 of a valid non-zero reported speed (so it cannot appear to stand still or run backwards on the screen). Unknown motion freezes it.
- **Alerts:** a part is highlighted only when a source names it: an invalid reading, a firmware trip or a simulated fault.
- **Presentation:** full-window view with few controls, optional slow rotation and PNG export (long edge at most 4096 px). Images are labelled as renders.
- **Quality presets:** Eco, Balanced, High, Ultra, Cinematic (`frontend/src/shared/twin3d/presets.js`). They change resolution, sampling and shading only, never geometry or data.
- **Rendering:** rasterisation on demand. Once nothing moves, the picture is finished by averaging a fixed number of slightly shifted images (smooth edges, soft shadows, depth of
  field in Cinematic) with screen-space ambient occlusion, and drawing stops. No ray or path tracing. Lost graphics contexts are recovered; shaders compile ahead of the first frame.

### Firmware Manager

- Upload signed firmware images (admin only)
- View release history and deployment status
- Deploy over OTA: ESP32 downloads over HTTPS, verifies ECDSA + SHA-256, restarts, confirms after self-tests
- OTA image URL carries a one-time token (`?t=`), answers 403 to all else
- **Configure Wi-Fi**, in the Hardware Manager's Connections tab (the Firmware Manager no longer has a Device Management tab):
  - a scan dropdown of real nearby networks;
  - the current network;
  - USB provisioning, or a staged switch over Wi-Fi, with verified rollback;
  - job history, which is reconciled after a restart;
  - recovery.
- Provisioning responses are shown verbatim.
- Refused while the motor is not idle or another flash operation holds the shared lock.

### Operational & Telemetry Features (Physical & Simulation)

1. **CSV Telemetry Recording (Feature 4)**:
   - Automated or manual session recording into `sessions/<YYYYMMDD_HHMMSS_mode>/`.
   - `readings.csv`: Header row defines explicit physical units: `t_s`, `rpm`, `rpm_valid`, `current_a`, `current_valid`, `voltage_v`, `voltage_valid`, `duty_pct`, `duty_valid`, `temp_c`, `temp_valid`. Invalid or missing values are written empty (never 0 or interpolated) with matching `_valid=0` flags.
   - `events.csv`: Append-only chronological system and motion events with wall time, event name, and metadata details.
   - `session.json`: Complete snapshot of system configuration, operator identity, duration, reading count, and SHA-256 cryptographic hashes of all files in the session.
   - Crash-safe atomic writes using `os.fsync`. Auto-starts on first motor drive command.
   - Frontend `RecordingIndicator` in the top header with a pulsing red dot `● REC [MM:SS]`, duration timer, and modal dialog to inspect past sessions, stop recording, or download archives.

2. **Copy Summary (Feature 7)**:
   - Dedicated `CopySummaryButton` on Live Monitor (both physical and simulation) and inside the recording session modal.
   - Computes and formats session metrics: `Duration (s)`, `Peak Speed (rpm)`, `Peak Current (A)`, `Max Temp (°C)`, and `Data Quality (% valid, invalid count)`.
   - Copies clean multi-line summary to system clipboard with fallback and displays a 2-second "Copied!" confirmation.

3. **Click-to-Inspect (Feature 6)**:
   - Interactive data point inspection on Recharts telemetry lines (`TrendLines` and `HistoryChart`).
   - Clicking any point displays a non-blocking popover badge containing exact timestamp, sensor signal name, numeric value with physical units, and data quality provenance badge (`VALID`, `STALE`, `UNAVAILABLE`). Dismissable via close button.

4. **Telemetry Windows & Min/Max Decimation (Feature 3)**:
   - Shared `TelemetryWindowControl` supporting `1s | 10s | 30s | 60s | 3min | 5min` durations (default `60s`).
   - Server-side downsampling algorithm (`backend/torqva/telemetry/decimation.py`) retaining critical signal peaks, valleys, and sensor disconnection gaps without artificial smoothing.
   - Telemetry frames older than 2 seconds are strictly marked `STALE`.
   - Audited operator/admin **Reset History** button that clears view buffers and session history via `POST /api/torqva/history/reset` without stopping physical or simulated drives.

5. **3000 RPM Advisory Speed Alarm (Feature 2)**:
   - Advisory-only speed alarm backed by `AlarmProvider` in `frontend/src/safety/alarmContext.jsx`.
   - Triggers strictly on valid measured Hall pulses $\ge 3000$ RPM; clears with 100 RPM hysteresis at $< 2900$ RPM.
   - If motor drive is running but Hall pulses are missing or invalid, immediately flags `SPEED UNAVAILABLE` with warning tone.
   - Includes a 10-second auto-expiring mute with visual countdown timer.
   - Shared state across Digital Twin, Status Strip, and Live Monitor. Strictly never authorises or commands motor shutdown.

6. **Limits Panel (Feature 1)**:
   - Centralized limits configuration sourced from `torqva_limits.h` defaults: duty cycle (70%), speed (3000 rpm), sustained current (4.0 A), temperature (60 °C), min DC voltage (20.0 V), max DC voltage (25.5 V), stall timeout (1000 ms), heartbeat (2000 ms).
   - Frontend `LimitsPanel` mounted in **Hardware Manager → Configuration → Motor Configuration** with individual ON/OFF toggle switches, numeric inputs with range constraints, and a "Reset to Defaults" button.
   - Immutable audit change log records timestamp, user, parameter, old/new value, and old/new enabled state.

7. **HTML Report & ZIP Export (Feature 5)**:
   - Standalone HTML run report generator (`backend/torqva/analysis/report.py`) rebuilding an executive report directly from session disk folders, complete with summary KPI tiles, events table, configuration snapshot, and cryptographic SHA-256 integrity verification.
   - Full ZIP export bundle (`GET /api/torqva/recording/sessions/{sid}/export`) packaging `readings.csv`, `events.csv`, `session.json`, `checksums.sha256`, and `report.html`.

---

## 8. API Reference (`/api/torqva`, bearer token required)

### Identity & Audit
- `GET /me` — current token identity and role
- `GET /audit` — append-only audit log (admin)

### Physical Device
- `GET /device/status` — full device snapshot
- `GET /device/history` — telemetry history (last 2 min)
- `GET /device/ports` — available USB ports
- `GET /device/commands` — command log (this session)
- `POST /device/connect` / `/disconnect`
- `POST /device/commands` — STOP / START (duty%) / SET_SPEED (rpm) / RESET_ESTOP
- `GET /limits` / `PUT /limits` / `POST /limits/reset` — operating limits
- `WebSocket /ws` — live device stream (snap, commands, events)

### Physical Intelligence (C5/C6)
- `GET /recovery/physical` — live recovery status, 5 verification criteria, before/after telemetry
- `POST /recovery/verify-physical` — operator trigger for re-verification
- `GET /attestation/physical/candidates` — list physical C6 candidates
- `GET /attestation/physical/candidates/{cid}` — full detail with 10 deterministic checks
- `POST /attestation/physical/capture` — capture live telemetry snapshot as new candidate
- `POST /attestation/physical/candidates/{cid}/attest|reject|revoke`
- `GET /attestation/physical/references` — reference version registry
- `POST /attestation/physical/references/{v}/activate|rollback`
- `GET /attestation/physical/warmup` / `POST /warmup/start` / `POST /warmup/end`

### Simulation Pipeline
- `GET /status /telemetry /incidents /decisions /predictions /prediction-checks /commands /outcomes /cases /log`
- `POST /simulation/start` / `/simulation/step`
- `POST /approvals/approve` / `/approvals/reject`
- `POST /commands/stop`

### Diagnostic Workflow
- `GET /workflow/patterns?mode=` — available test patterns
- `GET /workflow/runs?mode=` — workflow run list
- `GET /workflow/runs/{id}` — single run detail
- `POST /workflow/runs` — start workflow (idempotency key)
- `POST /workflow/runs/{id}/authorize` / `/cancel`

### Analyst Workbench (simulation only)
- `GET /simulation/workbench/plan` / `/predict?targets=` / `/trace` / `/receipts` / `/receipts/{id}` / `/counterfactual/{id}`
- `POST /simulation/workbench/sequence` / `/adaptive` / `/counterfactual` / `/counterfactual/{id}/rerun` / `/request` / `/check`

### Evaluation & Lab
- `GET /evaluation/latest` / `/evaluation/c2c4`
- `GET /lab/regimes` / `/lab/checklist` / `/lab/sessions*` / `/lab/experiments`

### Attestation (C6, simulation)
- `GET|POST /attestation/candidates*` / `/references*` / `/warmup*`

### Firmware Manager
- `GET /firmware/status /releases /releases/{rid} /deployments /deployments/{id}` (viewer)
- `POST /firmware/releases` (upload, admin) / `POST /firmware/deployments` (deploy, admin)
- `GET /firmware/ota/{rid}/manifest` / `/image` (device-facing, one-time token auth)

### Wi-Fi Provisioning & Network Switching
- `GET /provisioning/status` / `/provisioning/history` (viewer)
- `POST /provisioning/scan` (admin): a Wi-Fi scan run by the board
- `POST /provisioning/jobs` (admin) / `GET /provisioning/jobs/{job_id}` (viewer): a USB provisioning job. The audit record names the SSID, never the password, the key or the CA.
- `POST /provisioning/network-switch` (admin): a staged switch over the authenticated link, with verified rollback
- `POST /provisioning/recovery/clear` (admin, requires `confirm`): an operator override of the recovery block after checking the board by hand. A verified USB provisioning run clears the block by itself.
- `POST /provisioning/gateway-cert` (admin): reissues the HTTPS gateway certificate for this laptop's address, under the same bench CA. Restart the gateway afterwards.

### Telemetry Session Recording (Feature 4 & 5)
- `GET /recording/status` — active recording status, session ID, duration, reading count
- `POST /recording/start?mode=` — start recording session (operator/admin)
- `POST /recording/stop` — stop recording session (operator/admin)
- `GET /recording/sessions` — list all recorded sessions on disk
- `GET /recording/sessions/{sid}` — metadata and SHA-256 manifest of a specific session
- `GET /recording/sessions/{sid}/summary` — calculated metrics (duration, peak speed, peak current, max temp, quality %)
- `GET /recording/summary` — metrics for active or latest recording session
- `GET /recording/sessions/{sid}/export` — download ZIP archive (`readings.csv`, `events.csv`, `session.json`, `checksums.sha256`, `report.html`)
- `GET /recording/sessions/{sid}/report` — rendered standalone HTML run report

### Telemetry Decimation & History (Feature 3)
- `POST /history/reset` — audited operator/admin action to reset telemetry view buffers and session history

### Limits Management (Feature 1)
- `GET /limits` — operational limits configuration and audit change log
- `PUT /limits` — update limit value or enabled toggle (operator/admin, audited)
- `POST /limits/reset` — reset all limits to `torqva_limits.h` defaults (operator/admin, audited)

---

## 9. Test Suite

| Suite | Result | Run command |
|---|---|---|
| **Backend pytest** | **2,176 passed, 1 skipped (POSIX file permissions), 1 failed in 304 s** with 10 xdist workers. Run 11 Dec at `9b3fcad`, before the Pin Mapping workspace change. The failure is `test_torqva_firmware.py::test_a_bench_release_deploys_to_a_bench_device_through_the_normal_checks`, which is flaky: it failed 1 of 3 runs of its file alone. A full run that includes the uncommitted Pin Mapping change was stopped when the machine ran out of memory, so it is **NOT COMPLETED**. The targeted registry, route and wiring-doc tests pass. The test time sums to about 1,740 s, so the 120 s goal is not reachable on 12 cores without cutting tests. | `python scripts/development/run_all_checks.py` (xdist) or `python -m pytest backend/tests -q` |
| **Frontend Vitest** | **888 / 888 passed** in 71 files, in 40 s; the production build is OK (Pin3D chunk 160 kB, 53 kB gzip). Run 11 Dec with the Pin Mapping change. 3D workspace browser verify script: 55 / 55 against the review backend. | `cd frontend; npx vitest run` |
| **Firmware host tests** | **302 / 302** passed. Run 5 Dec. | `cd firmware; python -m platformio test -e native` |

> [!IMPORTANT]
> `pio test -e native` deletes the `fitl` build. Run `python -m platformio run -e fitl` again before the backend suite, or the FITL-dependent tests (p14, p18 and others) silently skip.

> [!IMPORTANT]
> Run Vitest from the **`frontend/`** directory, not the repo root. Running `npx --prefix frontend vitest run` from the root skips `vite.config.js` and loses the `environment: 'jsdom'` setting, causing all React tests to fail with `window is not defined`. This is a known path trap.

### Flaky Test Resolution

The previously intermittent test in `torqva_app.test.jsx` (*every page in both modes renders its own heading*) was **permanently resolved** by scoping navigation button queries within `within(screen.getByRole('navigation', { name: /TORQVA sections/i }))`. This completely eliminated DOM collisions with action buttons inside rendered views without relying on retries or timeouts.

### Backend test files (118)

See `backend/tests/` (one file per area: API, device link and serial, direct control, wire protocol, firmware build, Wi-Fi provisioning and switching, recording, the intelligence pages, Edge AI, Copilot, repository integrity). The direct-control and STOP-priority tests are in `test_torqva_direct_control_link.py` (27 tests).

### Frontend test files (71)

See `frontend/src/tests/`. The Diagnostic Intelligence V2 tests are the `dv2_*` files (action plan, target reached, recovery assessments, and the page and block tests).

### Key Test Invariants

- `torqva_structure.test.js` — `physical/` ↔ `simulation/` isolation (no cross-imports ever)
- `torqva_feature_audit` (backend) — no C1–C6 labels visible in any page or backend prose
- `test_direct_operator_control.py` — Hall sensor never throttles motor; duty and RPM controls are independent
- `test_torqva_p19_pins.py` — every required GPIO is assigned; none uses a reserved ESP32-S3 N16R8 pin
- `test_torqva_hardware_wiring_docs.py`: every documented power, ground, passive and cable entry quotes its doc verbatim, and none comes from the historical `HARDWARE_WIRING.md` table. No entry carries a GPIO, and the A3144 supply stays unconnected. `torqva_pin3d_breadboard.test.js`: one jumper per firmware wire, motor power never on a breadboard, and an empty strip means no connection
- `test_torqva_direct_control_link.py`: a STOP is never queued behind a motion command; a superseded motion command never reaches the wire after the STOP; the single writer and sequence monotonicity hold
- `dv2_target_reached.test.js`: 1,036 rpm is not "reached" at a 1,000 rpm target; one reading in the band is not enough
- `test_torqva_p21_legacy_retired.py` — legacy sketch text (`MOTOR_ON`, `MOTOR_OFF`, old TCP endpoints) is rejected; cannot enter physical mode via old protocol

---

## 10. How to Run

### Quick Start (Windows, PowerShell)

```powershell
# Install
cd frontend
npm install
cd ../backend
pip install -r requirements.txt

# Start (software only — safe, no hardware needed)
cd frontend
npm run dev:sim
# → Backend: http://127.0.0.1:8000  (API docs: /docs, on for a loopback launcher only)
# → Frontend: http://localhost:5173  (auto-signed-in as admin in dev)

# Start (with hardware — connects to one plugged-in ESP32-S3)
npm run dev
```

### Environment Variables (backend)

| Variable | Default | Description |
|---|---|---|
| `TORQVA_TOKENS` | (required) | Comma-separated SHA-256 hashes of bearer tokens |
| `TORQVA_DEVICE_PORT` | auto | Pin a specific COM port |
| `TORQVA_AUTOCONNECT` | `1` | Set `0` to disable auto-connect |
| `TORQVA_C2_VARIANT` | `default` | Set `noise_aware` for opt-in C2 |

> [!CAUTION]
> `TORQVA_FORCE_UNLOCK` has been **removed**. Setting it changes nothing. Never set it.

### Run Tests

```powershell
# Backend
cd backend
python -m pytest -q

# Frontend
cd frontend
npx vitest run
npm run build

# Firmware
cd firmware
python -m platformio test -e native

# Browser E2E (needs Chrome + servers running)
cd frontend
node e2e/torqva-app.e2e.mjs
node e2e/torqva-workflow.e2e.mjs
node e2e/torqva-twin.e2e.mjs
node e2e/torqva-workbench.e2e.mjs
```

### Firmware Upload (manual, deliberate)

```powershell
# Stop backend first (it holds the serial port)
cd firmware
python -m platformio run -e esp32s3_uart -t upload --upload-port COM10
```

---

## 11. Git History (Recent Commits)

| Commit | Date | Description |
|---|---|---|
| (uncommitted) | 11 Dec | Pin Mapping live 3D breadboard wiring workspace: documented wiring in the hardware registry, breadboard model, renderer, live values, offline pin-table cache |
| `9b3fcad` | 11 Dec | Firmware Code Editor: source integrity, revisions, build/flash correctness, UI and test acceleration |
| `1a5194a` | 10 Dec | Wi-Fi reliability: gateway beacon and rediscovery, OTA address resolution, launcher gateway; firmware 3.3.5 source |
| `d893acc` | 6 Dec | Guided diagnostic workflow, compact UI polish, passive recovery monitoring, and firmware/direct-control hardening |
| `7ed8a7c` | 5 Dec | Docs: rewrite the README and bring PROJECT_OVERVIEW up to date |
| `ac53c5e` | 5 Dec | Diagnostic Intelligence V2: eight redesigned diagnostic pages, shared target-reached rule, contrast fixes |
| `36da9c5` | 5 Dec | STOP priority: a STOP no longer waits behind motion commands waiting for a session renewal (in process: 1,394 ms to 0.11 ms) |
| `dca5125` | 5 Dec | Backend, firmware and docs: access hardening, request guard, Copilot correctness, sensor hold, evaluation reports |
| `96b2748` | 4 Dec | Evidence: Firmware Manager V2 screenshots |
| `1cf45cf` | 4 Dec | Evidence: Hardware Manager V3 and simplified 3D screenshots and measurements |
| `5f9e4bb` | 4 Dec | Hardware Manager V2/V3: connections, inventory, pin mapping, calibration, diagnostics; simplified 3D pin twin |
| `e34303d` | 4 Dec | Coordinated Wi-Fi switching: follow the board to the new network, roll back on failure |
| `ce47c6d` | 4 Dec | Firmware Manager V2: PlatformIO build, signed OTA and USB flash, firmware studio, history |
| `60e8f50` | 4 Dec | Firmware: authenticate every OTA request in every build; one build-policy function |
| `199eb8e` | 3 Dec | Move the Diagnostic Workflow out of incident_pipeline into analysis (pure move) |
| `872bf35` | 3 Dec | The No-Legacy policy, compatibility register, AGENTS.md, repository integrity check and CI workflow |
| `b35b911` | 28 Nov | Digital Twin V3 and UI/UX refinement: geometry, inspection (explode, X/Y/Z section, isolate/restore), status layer from real data only, transparent snapshots, faster startup |
| `53f52f3` | 27 Nov | Wi-Fi link reliability (firmware 3.2.6): no driver connect for an absent network, authenticated USB standby, stall-tolerant sends; bench-verified on RIG-1 |
| `7ab44cf` | 27 Nov | NVS encode: never inject the generator's hardcoded Wi-Fi entries; open each namespace once |
| `4e935bf` | 27 Nov | Wi-Fi link: retry a slow send instead of closing a healthy link; backend replaces a silent link when the same address redials |
| `ab08904` | 27 Nov | Wireless readiness states with real reasons; board reports why its link ended and why it booted |
| `975c2c0` | 27 Nov | NVS parser: newest copy wins after an interrupted blob rewrite |
| `c8a04bd` | 27 Nov | Provisioning: load the esptool stub before reading/writing flash |
| `5a662e7` | 27 Nov | Wi-Fi: explain why Connect is disabled; suggest the exact SSID on a case mismatch |
| `80070ee` | 27 Nov | Wi-Fi: one Connect button; device and port moved to Advanced |
| `0156aa2` | 27 Nov | Firmware: OLED refresh moved out of `loop()` (stopped ~50 % telemetry frame loss) |
| `ea46179` | 27 Nov | Remove duplicated Hardware/Firmware Manager cards; split build chunks |
| `3c5b991` | 26 Nov | Staged Wi-Fi provisioning, network switching, scanning and recovery |
| `5de5d44` | 25 Nov | Reorganize TORQVA around direct motor control |

Earlier commits (before 25 Nov):

| Commit | Description |
|---|---|
| `5cf5a53` | feat(ui): 7 features UI integration (csv recording, copy summary, click-to-inspect, telemetry windows, 3000 rpm alarm, limits panel, report export) |
| `21dbb9d` | feat(api): report html endpoint, limits CRUD endpoints, and api client bindings |
| `10c720b` | feat(backend): session recording, min/max decimation, limits manager, and report generation |
| `4601941` | fix(test): scope navigation buttons within nav element to eliminate flakiness |
| `c609dc0` | docs: update PROJECT_OVERVIEW with live ESP32-S3 rig connection status and physical control features |
| `65098eb` | docs: update PROJECT_OVERVIEW with live commissioning status, OTA bench profiles, and accurate test suite counts |
| `471a6e6` | docs: expand PROJECT_OVERVIEW with full hardware details |
| `84f2a54` | docs: rewrite PROJECT_OVERVIEW.md with complete Nov 2026 state |
| `8b4ac16` | feat(intelligence): add live physical Recovery Verification and Continuous Intelligence workspaces |
| `2508603` | feat(evaluation): add physical hardware performance evaluation with live streaming telemetry |
| `2a0aa40` | feat(intelligence): enable continuous intelligence attestation and recovery verification for physical workflows |
| `ad5955f` | fix(workflow): execute physical motor tests and enable live hardware workflow updates |
| `2888673` | fix(control): prioritize direct duty control, restore 3k nominal UI with 20k ceiling, and debounce Hall sensor against noise |
| `3e7682e` | fix(control): switch to pure feedforward drive so Hall sensor measures speed without slowing motor |
| `d384090` | feat(limits): increase speed limit from 3000 to 20000 rpm across firmware, backend, and UI |
| `2190daa` | fix(hall): debounce pulse drop, update minimum duty floor, and tone down zero-pulse alarm |
| `8c62741` | fix(control): prevent motor stall on Hall sensor reading and auto-clear transient trips |
| `3a6451a` | fix(safety): debounce sensor invalid trips against EMI and auto-reset cleared trips on motion command |

**Branch:** work since 3 Dec is on `cleanup/no-legacy` (branched from `main`); on 11 Dec it matched `origin/cleanup/no-legacy` at `9b3fcad`. Run `git log --oneline` for the exact head; the table lists the milestones, not every commit.
**Remote branches:** `origin/main` and `origin/torqva/phase-0-audit`. GitHub still lists `torqva/phase-0-audit` as the default branch, so the repository's front page doesn't show `main` until the default is switched.

---

## 12. Project Phase Status

| Phase | Status |
|---|---|
| 1 — Firmware foundation | ✅ Done (host-tested; upload is a manual step) |
| 2 — Software architecture | ✅ Done |
| 3 — C1–C6 AI pipeline (simulation) | ✅ Done and evaluated |
| 4 — Backend + data layer | ✅ Done for simulation; physical endpoint set added |
| 5 — UI/UX | ✅ Done (physical + simulation, all 15 pages) |
| 6 — Simulation research validation | ✅ Done (`docs/testing/TORQVA_EVAL_SIM.md`) |
| 7 — End-to-end software acceptance | ✅ Done in simulation |
| 8 — C1 robustness (opt-in) | ✅ Done in simulation; not claimed for hardware |
| 9 — C6 attestation | ✅ Done in simulation |
| 10 — C2/C4 quality (opt-in) | ✅ Done in simulation |
| Physical C5 Recovery Verification | ✅ Live physical endpoints and UI |
| Physical C6 Continuous Intelligence | ✅ Live physical endpoints and UI |
| Physical Performance Evaluation | ✅ Live streaming telemetry and UI |
| Firmware OTA Manager | ✅ Done (upload, verify, deploy, rollback) |
| **7 Operational Features (Fullstack)** | ✅ Done (CSV recording, copy summary, click-to-inspect, telemetry windows, 3000 rpm alarm, limits panel, report export) |
| Wi-Fi device link | ✅ Bench-verified on RIG-1 with firmware 3.2.6, motor power disconnected. Power-rail cold boots and a hotspot power-off on 3.2.6 not run. |
| Wi-Fi provisioning & network switching | ✅ Implemented and exercised on RIG-1. No recorded pass of the formal acceptance procedure. |
| Digital Twin V3 | ✅ Committed `b35b911` |
| Hardware Manager V2/V3 and Firmware Manager V2 | ✅ Implemented and verified in software (committed 4 Dec); not run on a board |
| Diagnostic Intelligence V2 (eight pages) | ✅ Implemented and committed (`ac53c5e`); software-verified (Simulation and mocked device). Physical behaviour NOT VERIFIED |
| Final diagnostic corrections (STOP priority, target band, contrast) | ✅ Implemented; software-verified; physical STOP timing NOT VERIFIED |
| **Hardware integration (physical motor operation)** | Powered runs are recorded in `docs/reports/physical_validation/`. The limits of the deployed image are NOT VERIFIED (not read back); see [OPERATING_LIMITS.md](OPERATING_LIMITS.md). |

---

## 13. Known Gaps & Open Work

| Item | Status |
|---|---|
| Direct Motor Operation | Enabled in software. Commands are dispatched instantly, with no human attestation gates. The current firmware source evaluates no protective trip (current, voltage, temperature, overspeed, RPM loss, heartbeat); the stored values and the link-loss behaviour are in [OPERATING_LIMITS.md](OPERATING_LIMITS.md) (source-defined; NOT VERIFIED for the image on RIG-1). |
| OTA signing keys | `firmware/src/ota_pubkey.h` and `TORQVA_OTA_PUBLIC_KEY` don't match the key RIG-1 trusts. The 3.2.x releases were built from an isolated copy. |
| Wi-Fi hardware coverage | Not run: power-rail cold boots, and a physical hotspot power-off on 3.2.6. One scan in six failed for an uncaptured reason. The IDF 4.4.7 driver fault is avoided, not fixed. The 10 Dec drops are open (see the status table); 3.3.5 on the board is NOT VERIFIED. |
| Firmware 3.3.5 deployment | Source at 3.3.5; the board last reported 3.3.4. Not flashed or read back, so NOT VERIFIED. |
| ESP32-S3 compile of `src/main.cpp` | The hardware layer was last recorded as not confirmed to compile (the full toolchain download was still running in an earlier session). Not re-verified on 11 Dec. |
| Pin Mapping wiring workspace | Uncommitted. Open items:<br>• The full backend run with the change is not completed (the machine ran out of memory).<br>• The first 3D scene build takes 206–286 ms, over the 150 ms target (rebuild median 135 ms).<br>• The after-fix screenshots of the motor-zone order are not taken.<br>• The legend partly covers the scene in some views.<br>• Selecting a hole or net does not zoom the camera.<br>• Behaviour while the motor runs is NOT VERIFIED.<br>• Gaps in the docs are drawn as unconnected: the A3144 supply, the BTS7960 → motor cables, the order of the shunt and the driver, and the peripheral supplies. |
| Repository: untracked evidence | 264 screenshot files under `docs/reports/diagnostic-intelligence-v2/screenshots/` are not committed. The stash on `torqva/phase-0-audit` is local only. |
| Digital Twin performance | Axis-section orbit runs at 53–57 fps against 72–75 fps in V2 (Intel UHD). Startup is still about 375 ms slower than the original twin. |
| Physical C1 anomaly detection | Blocked: needs vibration RMS + harmonics from firmware (not currently measured) |
| Wiring verification | `pinmap.h` lists GPIO map; a human must verify physical connections match |
| HTTPS / CORS tightening | Dev uses `*` CORS; production deployment needs proper origin config |
| Token rotation / expiry | Static SHA-256 hashes; no expiry mechanism |
| Rate limiting | No rate limiting on the API |
| Physical motor power relay | Not installed (manual disconnect only) |
| Physical STOP latency | Not measured. Software figures are in-process only (USB and Wi-Fi transport, firmware loop, driver stage and mechanical stop are not included). Needs a controlled bench measurement, including during a real session renewal and with a heavy write. |
| Target-reached band | Derived from the firmware's design accuracy; the Hall speed's real steady-state scatter at several speeds, a real speed reduction and real communication loss are NOT VERIFIED. |
| Drive recorder residual | The recorder is notified just before the wire lock, so a STOP landing in those few milliseconds can leave one recorded command that was then superseded (advisory; moving it after the write breaks the firmware-in-the-loop ACK ordering). |
| Repository integrity (real tree) | Four `source_doc_paths` errors until `docs/eval/copilot/` is tracked (owner decision). On a temporary index the check reports 0 errors. |
| Dark-theme primary-button hover | About 3.6:1 contrast; outside the corrected scope. |
| E2E test selector maintenance | Some E2E selectors go stale when UI text changes |

---

## 14. Repository Layout

For the file-level layout, see [REPOSITORY_STRUCTURE.md](REPOSITORY_STRUCTURE.md).

```
TORQVA/
├── README.md                        Quick start and layout overview
├── backend/
│   ├── main.py                      FastAPI entry point
│   ├── requirements.txt             includes esptool 4.x and esp-idf-nvs-partition-gen (provisioning)
│   ├── torqva/                      sub-packages (see §5)
│   │   ├── api/ device/ access/ safety/ control/ telemetry/ analysis/
│   │   └── intelligence/ edge_ai/ incident_pipeline/ simulation/ research/ models/ shared/
│   ├── tests/                       118 test files
│   └── data/firmware/               OTA images and release registry
├── frontend/
│   ├── package.json                 dev, dev:lan, dev:sim, dev:ui, build, test
│   ├── e2e/                         browser end-to-end scripts
│   └── src/
│       ├── app/                     TorqvaApp.jsx shell, torqva.css, styles/
│       ├── pages/physical/          physical pages (overview, diagnostics, evaluation, learning, recovery, twin)
│       ├── pages/simulation/        simulation research pages
│       ├── pages/workflow/          Diagnostic Workflow (both modes)
│       ├── device/                  Wi-Fi provisioning, RFID manager, wireless workspace
│       ├── firmware/                Firmware Manager (Update Firmware, Code Editor, History)
│       ├── hardware/                Hardware Manager tabs; pin3d/ = live 3D breadboard wiring workspace (scene, breadboard, parts, engine, live, Pin3D)
│       ├── telemetry/ safety/ control/ access/ components/
│       ├── shared/                  api.js, charts, recording, windows, twin (2D)
│       │   └── twin3d/              engine, assembly, look, viewport, overlay, quality, support (Three.js)
│       └── tests/                   71 test files
├── firmware/
│   ├── platformio.ini               native, fitl, esp32s3, esp32s3_uart, *_wireless, OTA LED bench profiles
│   ├── src/                         main.cpp, communication/ (Wi-Fi link, OTA), drivers/, ota_pubkey.h
│   ├── lib/torqva_core/             portable core: communication, control, drivers, safety, telemetry, testing
│   └── test/                        host tests: core, device, line_out, link_classify, ota, wifi
├── scripts/
│   ├── development/                 dev.mjs, ota_https_gateway.py, link_report.py, start_lan.ps1, LAN firewall
│   ├── setup/                       provision_device_key.py, provision_ota.py, provision_wireless.py
│   ├── build/sign_firmware.py       firmware ECDSA signing
│   └── test/check-layer-ids.mjs
├── config/  docker/  tests/hardware/  sessions/
└── docs/
    ├── README.md                    docs index
    ├── architecture/                PROJECT_OVERVIEW (this file), TORQVA_ARCHITECTURE, WIRELESS_ARCHITECTURE,
    │                                CONTROL_ARCHITECTURE, API_REFERENCE, REPOSITORY_STRUCTURE, software
    ├── hardware/                    wiring, bring-up, readiness, OTA, firmware upload/recovery, Wi-Fi setup + acceptance
    ├── reports/                     MOTOR_SAFETY_OPEN_ITEMS, WIFI_LINK_RELIABILITY*, FIVE_INTERLOCK_TEST_FAILURES (historical),
    │                                security audits, UI content audit, performance, defects, release notes, progress
    ├── testing/                     TEST_REPORT, TORQVA_EVAL_SIM, TORQVA_OTA_LED_BENCH_TEST
    ├── history/                     earlier phase reports
    └── eval/                        committed evaluation artifacts (read by the backend at runtime)
```
