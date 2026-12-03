# Hardware Commissioning Report — Phase 0/1 baseline

Status: **CONNECTED (port open) — NOT a valid TORQVA device. Physical testing BLOCKED.**

Scope: read-only inspection only. No commands were sent, no motor was started, no firmware was flashed, and the serial port was not opened by any tool (the backend bridge owns COM7).

## Repository baseline
- Branch `main`, HEAD `48e0db6`. 246 entries in `git status` (modified and untracked). All preserved; nothing reset, stashed or committed.
- Graphify graph present; read `GRAPH_REPORT.md` first. Graph covers code only.
- Live backend `127.0.0.1:8000` responding (`/api/health` = ok). Frontend `:5173` not running.
- Physical validation folder did not exist before this session; created here.

## Serial / USB
- Present: CH343 USB-serial on **COM7** (`VID_1A86 & PID_55D3`). Other COM ports are unrelated devices.
- Backend transport: `usb`, port `COM7`, connection `CONNECTING`, handshake `false`, identity `unknown`.
- Backend `autoconnect`: not configured (`TORQVA_DEVICE_PORT` unset). Connection was made from the Device page, not auto-selected.

## Finding 1 — the board is not running supported TORQVA firmware
- Backend state: `HANDSHAKE_INVALID`. "The device sent data, but it is not valid TORQVA wire protocol 1." 381 malformed frames, 0 valid frames.
- The device streams human-readable text, e.g.:
  - `Temp: 28.25 C | Bus: 13.20 V | Current: 0.0 mA`
  - `Vibration: 0.13 m/s2 | RPM: 0 | Sound: 82.3 dB`
  - `Last RFID: 21FDC869 | Warning: no`
  - `LED1 Hall: OK | LED2 Temp: OK | LED3 Accel: OK | LED4 Current: OK | LED5 Sound: OK`
- These strings match **`firmware/reference/torqva_arduino_v12.ino`** (Arduino sketch, "Integrated Firmware v12"). The README states this legacy sketch is retired, is not valid TORQVA telemetry, and must not be built or uploaded.
- The supported firmware is PlatformIO `firmware/` (`tqv1` protocol). Its `esp32s3_uart` env targets the CH343 "UART" connector, which matches COM7.
- Firmware version of the board: **unknown / legacy v12 sketch** (no `tqv1` identity). The supported build declares `TORQVA_FW_VERSION` 1.1.x in `platformio.ini`; the current value must be read from the build, not assumed.

## Finding 2 — the legacy sketch can move the motor from an RFID tap
- The sketch's header states: `RFID card: tap = STOP motor, tap again = RUN motor.` It also notes that the 2 s buzzer only fires on sensor failure.
- Its snapshot showed `RPM: 0` and `Bus: 13.20 V`, so the motor supply appears energised.
- **Do not present a card to the reader** while this sketch runs. A tap would toggle motor drive outside the supported firmware's protections.

## Finding 3 — sensor status is only what the legacy sketch reports
- The LED line reports all five sensors as `OK`. That is the legacy sketch's own self-report, not a verified physical measurement. Under the brief's rules it is **not** a detection result for the supported firmware.
- Hall RPM `0` at standstill is consistent with a stopped motor but is not yet a validated zero-speed measurement.

## Result classification
| Item | Class |
|---|---|
| CH343 port present on COM7 | CONNECTED |
| Backend bridge on COM7 | CONNECTED (port only) |
| Valid TORQVA handshake | FAILED |
| Telemetry as TORQVA measurements | NOT TESTED (invalid protocol) |
| Individual sensor validity | NOT TESTED |
| Motor operation | NOT TESTED — not permitted yet |

## Needed from the operator before any further step
1. Confirm the motor is stopped and the rotor is clear. Do not tap an RFID card.
2. Decide how to get a supported `tqv1` firmware onto the board. Options: flash `firmware/` env `esp32s3_uart` to COM7 (explicit approval required; I will not flash without it), or confirm the board should stay on legacy firmware for a different purpose.
3. Confirm the supply and driver wiring and ratings (BTS7960, RS-775, INA219 range), since the legacy sketch reported 13.20 V on the bus.

---

# Pre-flash audit — `esp32s3_uart` (no flash performed; COM7 untouched)

Status: **SOFTWARE VERIFIED (compile + host tests). NOT flashed. Flash awaiting (a) operator confirmation that motor power is disconnected and (b) an operator decision on Finding A.**

## Evidence
- `pio run -e esp32s3_uart`: SUCCESS. RAM 21.9% (71,672 / 327,680 B), flash 30.6% (1,021,609 / 3,342,336 B). Image built, not uploaded.
- `pio test -e native`: 229/229 passed (core, device, edge_ai, edge_capture, line_out, link_classify, ota, wifi). `pio run -e fitl` rebuilt afterwards (the native test deletes it).
- Board config (platformio.ini): `esp32-s3-devkitc-1`, 16 MB flash, `qio_opi` (octal PSRAM), `-DBOARD_HAS_PSRAM`, `default_8MB.csv` partitions (OTA layout pinned deliberately; upper 8 MB unused). `ARDUINO_USB_CDC_ON_BOOT=0` puts Serial on UART0 = the CH343 path (matches COM7).
- Pin map (`lib/torqva_core/drivers/pinmap.h`): matches `firmware/reference/torqva_hardware_v12_contract.h`; no duplicate GPIO; PSRAM pins unused; GPIO48 used only for mic WS; GPIO15 unused. Strapping pins GPIO3 (RFID MOSI) and GPIO46 (mic DIN) are used — a bench assumption, not verified. `ESTOP_INPUT`, `MOTOR_RELAY` and `LOCAL_RESET_BUTTON` are unconfigured.
- Drivers present in `setup()`: Hall (ISR), INA219 (`setCalibration_32V_2A`), DS18B20, ADXL345, INMP441 I2S task, RC522 RFID with tap start/stop and 2 s cooldown, OLED (default on), LEDs, buzzer. Source-verified only; whether each works on this rig is NOT TESTED.
- Wire protocol: backend `WIRE_PROTOCOL = 1`, firmware advertises `proto=1`. There is no literal "tqv1" string; it is the integer 1 in JSON lines. Field-level diff not done.
- Boot: `outputs_off()` is the first call in `setup()`. Reset window before `setup()`: pins float; hardware must pull the enables low — a bench check, not verifiable from code.

## Capabilities missing from `esp32s3_uart`
- **Wi-Fi link**: absent (needs `esp32s3_uart_wireless`).
- **On-device Edge Neural AI**: absent (needs `-DTORQVA_EDGE_AI=1`; no UART+edge env exists, and the edge builds are labelled compile-verified only).
- **OTA**: code and partitions are present, but usable only with a Wi-Fi link, a real signing key and NVS provisioning; not verified.

## Finding A — SAFETY: the production build runs in `direct_mode` and `relaxed_interlocks`
`src/main.cpp:612-616` sets `estop_input_wired = true` (although no E-stop pin is configured), `relaxed_interlocks = true` and `direct_mode = true` for every non-bench build. In `lib/torqva_core/shared/device.cpp:541-548`, `direct_mode` clears an `EMERGENCY_STOP` trip, forces `safety_state = OK`, `reason = NONE` and `drive_allowed = true`, and treats the link as healthy regardless of heartbeat (`link_ok = direct_mode || ...`, line 549). It also skips session authentication checks (lines 264-267).
Consequence for this build: the firmware's trip logic (overcurrent, overtemperature, overspeed, heartbeat loss, E-stop) does **not** stop the motor. Whether any other independent limit (duty cap, per-driver limits) still applies has **not** been traced. This contradicts the brief's assumption that independent firmware protections are preserved, and the README's statement that device-side protections remain enforced.
Not changed. Altering this is a safety-design decision that belongs to the operator.

## Result classification
| Item | Class |
|---|---|
| esp32s3_uart compiles | SOFTWARE VERIFIED |
| Firmware host tests | SOFTWARE VERIFIED |
| Flashed to the board | NOT TESTED |
| Stop-on-communication-loss on this build | FAILED by design (direct_mode bypass), not bench-tested |

---

# Correction applied (source only; NOT flashed)

Environment chosen: `esp32s3_uart_wireless` (UART0/CH343 + Wi-Fi link compiled in; USB stays the active path; no Wi-Fi provisioning is needed for USB). Build SUCCESS: flash 32.7% (1,092,597 / 3,342,336 B).

## Change (firmware/lib/torqva_core)
`direct_mode` keeps what the operator asked for: direct START/STOP/speed/PWM, no authenticated session needed, no start interlocks, no E-stop input requirement, no diagnostics/AI/learning prerequisite. It no longer masks equipment protection:
- `shared/device.cpp`: removed the block that cleared every trip and forced `drive_allowed = true`; command context, RFID start latch check and status reporting now use the real safety state. `link_ok` no longer assumes a healthy link.
- `telemetry/device_telemetry.cpp`: status frames report the real state, reason and fault mask in direct mode.
- Host dead-man (heartbeat) in direct mode now applies only while an authenticated session exists, because the backend only sends heartbeats inside one and a fresh board has no provisioned key. **Without a session there is no communication-loss stop.** Manual STOP and power isolation are then the only protection against a lost host.
- Trips enforced again in direct mode: instantaneous and sustained overcurrent, low/high bus voltage, housing temperature, sensor-invalid while driving, and Hall RPM-loss. A trip latches. Reset needs an authorised RESET command plus a local button, and no button is wired, so recovery is a board reset. There is no automatic restart.
- E-stop input is still ignored in direct mode (none installed). `estop_input_wired = true` in `main.cpp` is unchanged and still not literally true.

## Regression evidence
- `pio test -e native`: 229/229 passed after the change (including the new `test_direct_mode_still_trips_latches_and_reports_real_faults`: overcurrent latches and stays latched, START refused while latched, RPM-loss trips, STOP always works).
- One existing test (`test_wifi`) failed because its fixture drove a motor with no Hall pulses at 12 V, which the now-enforced RPM-loss and 20 V minimum-voltage trips correctly stop. The fixture was corrected (24 V, Hall pulses). No limit or assertion was relaxed.
- Backend: 102 tests passed (direct operator control, p14, p15a, p18, p19, firmware, conformance), using the rebuilt `fitl`.
- Not mutation-checked against the old code; the new test was only run against the fixed code.

## Open items that need the operator
1. **No measured overspeed trip exists in the firmware.** Only command-range (`max_rpm`) and duty (`max_duty_pct` 70%) caps. The 3,600 RPM "protect" figure appears only on the backend. A firmware overspeed trip needs a new trip reason and a protocol change, so it was not added.
2. **Default on-device limits** (before the backend pushes the approved config): minimum bus voltage 20 V and `max_rpm = 0` (speed requests refused). The legacy sketch measured 13.2 V on the bus. With the default limits, driving at 13.2 V would trip `VOLTAGE_LOW`. Limits were not changed; they must be set from verified supply/driver ratings.
3. Strapping pins GPIO3 (RFID MOSI) and GPIO46 (mic DIN) are used; pull-down behaviour at reset is a bench check.

---

# Remaining firmware corrections (source only; NOT flashed)

Build: `esp32s3_uart_wireless` SUCCESS, RAM 23.7% (77,800 B), flash 32.7% (1,092,737 B). Direct mode is preserved: direct START, STOP, speed and PWM need no session, no diagnostics, no AI approval and no learning prerequisite.

| # | Item | Change | Evidence |
|---|---|---|---|
| 1 | E-stop flag | `main.cpp`: `estop_input_wired = false` (no E-stop input exists). Backend/UI: no change needed. The wire has no `estop_input_wired` field; the `es` status field is informational and nothing in readiness, blockers or the UI requires an E-stop input. | Source review (backend `wire_protocol.py`, `device_status.py`, `readiness.py`). Not bench-verified. |
| 2 | Overspeed | New `TripReason::OVERSPEED` (appended, value 14; earlier fault-mask bits unchanged). Trips on MEASURED rpm above 1.2 x approved `max_rpm` (3000 -> 3600 rpm) sustained 100 ms, independent of requested speed, PWM and drive state; uses 3000 rpm as the base while `max_rpm` is 0. Invalid Hall readings never trip it; a lone spike never trips it. The backend accepts any reason string up to 32 characters, so the protocol stays compatible; the frontend twin mapping gained `OVERSPEED`. | `test_overspeed_...` passes. **The threshold is derived from the operator-approved speed, not a verified RS-775 datasheet rating (not available/verified).** |
| 3 | Communication loss | Dead-man is enforced in every mode. Backend `serial_bridge.py` now sends a plain HEARTBEAT every 0.5 s in direct mode when no session exists (authenticated heartbeat inside a session, unchanged). If every control link is lost the drive stops within 2 s and `HEARTBEAT_LOST` latches. A START by RFID tap with no host connected therefore stops after about 2 s (fail-safe; standalone RFID running is not supported on this build). | Firmware `test_direct_mode_stops_and_latches_when_the_host_goes_quiet`; backend `test_torqva_direct_heartbeat.py`; link/handover/provisioning suites pass (267 backend tests). **USB<->Wi-Fi handover and a physical cable pull were NOT bench-tested.** |
| 4 | 20 V min / `max_rpm = 0` | Cause confirmed: limits arrive only through an authenticated session (`_cfg_tick` requires `session_active()`; firmware `handle_cfg` returns `NO_SECURE_SESSION` without a key). A board without a provisioned device key runs its compiled defaults (min 20 V, max 25.5 V, 4 A sustained / 5 A instant, 60 C, `max_rpm` 0 so SET_SPEED is refused, 70% duty) and never receives the approved record (`backend/data/device_config.json` version 3: 1.0 V min, 25.5 V max, 3.2 A, 60 C, 3000 rpm, 70%). Not changed: the cfg path stays authenticated, and no limit was altered. | Source review only. The backend snapshot hard-codes `config.confirmed = true` and cannot show "unconfirmed"; this is a display defect not yet fixed. |
| 5 | Trip reset | In direct mode an authorised `RESET_ESTOP` alone clears a latched trip (no local button needed). It never restarts the motor: the drive stays idle until a new START, and a persisting fault re-latches. Strict (non-direct) builds still need command plus button. | `test_direct_mode_reset_needs_no_button_and_never_restarts_the_motor`. |
| 6 | Tests vs. previous implementation | Previous behaviour reconstructed in a scratch copy (trip override, masked state, session-gated heartbeat, button-only reset, overspeed disabled). The four new protection tests FAIL there (4 of 92) and PASS on the corrected tree (233 of 233). Reconstruction, not the git history, because the original is mixed with uncommitted Antigravity changes. | See test output in the session. |

## Test summary
- Firmware host tests: 233/233. Backend link/handover/firmware/diagnostics: 267/267. Frontend twin test: 22/22.
- `test_wifi` fixture corrected (24 V, Hall pulses); no assertion or limit relaxed.

## Before any powered motor test (operator action)
- Provision the per-device key over USB (existing `scripts/setup/provision_wireless.py` / USB provisioning). Until then limits stay at the compiled defaults, `max_rpm` is 0, and the bus-voltage minimum is 20 V.
- Verify actual motor, supply and driver ratings before approving limits. None were changed here.

---

# Pre-power verification, software part (COM7 still untouched; not flashed)

## `config.confirmed` corrected
`backend/torqva/device/serial_bridge.py` snapshot: `config.confirmed` is now `limits_confirmed()` (true only when the device's own status frame reports the approved version) and `device_version` is the device's real value (0 when it has accepted nothing) instead of a hardcoded `True` / `or 1`. `frontend/src/pages/physical/physical.jsx` shows "Operating limits are not confirmed on the device" when live and unconfirmed; the existing "Accepted limits" line still appears only when confirmed. Evidence: `test_torqva_p27_auth_session.py` now asserts `confirmed is False` and `device_version == 0` before the push, and `True` after the C++ core accepts it (21 backend tests, 47 frontend tests pass). SOFTWARE VERIFIED, not bench-verified.

## Effective limits: what the ESP32 will actually run
- Fresh board, no device key: compiled defaults (min 20 V, max 25.5 V, sustained 4 A / instant 5 A, 60 C stop, 70% duty, `max_rpm` 0). `cfg` is refused with `NO_SECURE_SESSION`.
- After key provisioning and a session: the approved record `backend/data/device_config.json` v3 (min 1.0 V, max 25.5 V, 3.2 A, 60 C, 3000 rpm, 70% duty). Firmware derives instant current = max_current x `kInstantCurrentFactor`; warn temperature = stop - 10 C; overspeed trip = 1.2 x max_rpm.

## Finding B — the approved current limit equals the INA219 range ceiling (UNVERIFIED on the bench)
`setup()` calibrates the INA219 with `setCalibration_32V_2A` (Adafruit library: 0.1 ohm shunt, current readable up to about 3.2 A, bus up to 32 V). The approved `max_current_a` is **3.2 A**, and the compiled defaults (4 A, 5 A) are above it. If the sensor saturates near 3.2 A, a strict `>` comparison against 3.2 A, and the higher defaults, may never fire, so overcurrent protection could be ineffective for real overloads. This needs confirmation from the actual shunt value and a saturation check on the bench, and a decision on the limit, before powered tests. The firmware does not currently flag a saturated INA219 reading.

## Hardware ratings: NOT verified (need operator data)
No rating was verified; none can be taken from source. Needed: motor supply voltage and its current limit; RS-775 nameplate (rated voltage, no-load and rated rpm, rated and stall current); BTS7960 module continuous/peak current; INA219 shunt value (0.1 ohm assumed); thermal limit and DS18B20 placement. Limits stay unchanged until then.

## Not done (needs the board)
Verify the configuration the ESP32 received, secure USB key provisioning, and USB<->Wi-Fi handover on hardware. Software handover/link suites pass (267 backend tests).

---

# Flash and first live data (2026-12-01, motor power supply confirmed disconnected by the operator)

## Flash
- Backend on :8000 released COM7 via its own disconnect endpoint (process left running). `pio run -e esp32s3_uart_wireless -t upload --upload-port COM7`: image written (1,093,104 B), hash verified, hard reset. Application partition only; NVS (device key, enrolled RFID key) survived. Motor power was disconnected throughout; no motor command was sent.
- A single owner of COM7: an isolated backend (:8012, repository code including the plain-heartbeat and `config.confirmed` changes) holds the port. The operator's :8000 backend is disconnected from it.

## Connection (PHYSICALLY VERIFIED)
| Item | Observed |
|---|---|
| Handshake | valid; wire protocol 1; `origin = physical_device`; mode `HW` |
| Firmware version | `3.3.0` (reported by the device) |
| Device id | `RIG-1`; USB transport on COM7; `identity = unverified` |
| Session | authenticated session active; device key already provisioned (it survived the flash) |
| Configuration | approved v3 accepted by the ESP32: `device_version 3`, ack `OK`, `config.confirmed = true` from the device's own report (not a hardcoded value) |
| Telemetry | fresh; about 22.4 frames/s over 20 s; 0 duplicates, 0 gaps, 0 missing, 0 restarts. 20 malformed frames, constant since boot (boot text, not growing) |
| Motor | drive IDLE, duty 0%, supply 0.03 V: stopped, no power |
| Wi-Fi | not provisioned (`ip 0.0.0.0`); USB only. Handover NOT TESTED |
| Reset reason | power-on; heap about 195 kB free |

## Measured sensor data (motor stopped, supply disconnected, 20 s, n = 75 polls)
| Sensor | Result | Class |
|---|---|---|
| INA219 voltage / current | 0.031 V (sd 0.0025), current -0.0002 A (sd 0.0004). Consistent with an absent supply; zero-current offset about -0.2 mA. No accuracy check against a reference | MEASURED |
| DS18B20 housing | 27.5 C, constant for 20 s (ambient channel unavailable). No reference comparison | MEASURED |
| ADXL345 | 404.8 Hz, 256-sample windows; Z = 0.9985 g, X = 0.046 g, Y = -0.050 g, magnitude 1.0012 g (gravity check passes); noise rms about 0.022 g; 2 buffer overruns reported; one 1.49 g transient (handling) | MEASURED |
| INMP441 | valid, no clipping; -28.4 dBFS (sd 4.3), uncalibrated relative dBFS only; dominant frequency varies 47-550 Hz (ambient room noise; no absolute SPL claim) | MEASURED |
| RFID | health OK; one key enrolled and persisted; no tap performed | CONNECTED |
| Status LEDs | all five report OK (firmware's own report); physical LED/OLED/buzzer state NOT compared | CONNECTED |
| **A3144 Hall** | **23,892 rpm (sd 81) while the shaft is stationary: FAILED** | FAILED |

## Defect D1 — spurious Hall speed trips OVERSPEED at idle
- Observed: `rpm = 23,614-23,988` with the motor unpowered and stationary, valid and fresh. The implied pulse period is about 2,505 us, equal to the firmware debounce limit (`HALL_MIN_PERIOD_US` 2500 us = 24,000 rpm). The input is toggling continuously (noise, floating or miswired signal), not following a shaft.
- Consequence: the new OVERSPEED protection correctly tripped on that reading (`safety_state EMERGENCY_STOP`, `trip_reason OVERSPEED`, `fault_mask 16384`). The latch blocks start and also OTA (`blk SAFETY_TRIP_LATCHED`). No motion was possible (supply disconnected).
- Before flashing the legacy v12 sketch reported `RPM: 0` on this rig (with the supply connected), so the cause is not yet attributed: hardware (A3144 wiring, pull-up, shared ground) versus the firmware's pulse handling. Not yet reproduced or isolated.
- Firmware limitation regardless of cause: a reading pinned at the debounce ceiling is accepted as a valid speed. Proposed smallest correction: treat a period within about 5% of the debounce limit as noise (`rpm_valid = false`) so it can neither trip OVERSPEED nor be reported as speed; an invalid speed still stops a driven motor via `SENSOR_INVALID`. Not implemented; needs a second flash and operator approval.
- The latch was NOT reset: it would re-trip within 100 ms while the noise persists, and the motor is unpowered.

## Not done / next
- Hall isolation experiment (operator, supply still disconnected): see the chat message.
- NOT TESTED: Wi-Fi provisioning and USB<->Wi-Fi handover, RFID tap, OLED/LED/buzzer cross-check, sensor accuracy against reference instruments, Edge Neural AI on device (not in this build), Hall under rotation.
- Hardware ratings and INA219 shunt/saturation (Finding B) still need operator data before any powered test.

---

# Hall defect D1: correction prepared (source only; NOT flashed; board still on 3.3.0 with the OVERSPEED latch)

## Root-cause analysis
- Pin setup is identical in the legacy v12 sketch and the supported firmware: `INPUT_PULLUP`, `FALLING` interrupt on GPIO 9, 1 pulse/rev. The difference is the debounce window: legacy drops any pulse faster than 2,000 rpm (30 ms), supported firmware drops only pulses faster than 24,000 rpm (2.5 ms). With a continuously toggling input the supported firmware therefore accepts one pulse per 2.5 ms and reports about 24,000 rpm; the legacy sketch would have shown a speed of at most 2,000 rpm. The legacy sketch read 0 before flashing (supply connected at that time), so the edge source itself is NOT yet identified. Candidates (hardware): A3144 not connected or floating, missing pull-up, shared-ground or coupling noise. Only a bench isolation test can separate them (see the chat message).
- Firmware limitation independent of that cause: the speed channel accepted a debounce-limited reading as a valid speed.

## Correction
- `lib/torqva_core/sensors/hall_qualifier.h` (new, pure logic): a Hall input is judged NOISE when (1) the instantaneous period implies more than 19,200 rpm (a speed this rig cannot reach, and one a real runaway cannot reach within the 100 ms overspeed trip that sits at 3,600 rpm), or (2) at least 16 debounce-rejected edges arrive in a 100 ms window at 8 or more per accepted pulse. A noise verdict is held 1 s.
- `src/main.cpp`: the ISR counts accepted and rejected edges; on a noise verdict the speed is reported as invalid (`rpm_valid = false`, not 0, not a measurement) and `pulse_recent = false`, so a driven motor with no valid speed is stopped by `SENSOR_INVALID` / `RPM_LOSS`. Genuine overspeed (3,600 to 19,200 rpm) is still measured and still trips `OVERSPEED`.
- Authorised fault reset: firmware already clears a latch on `RESET_ESTOP` in direct mode and never restarts the motor. New: the Physical control panel shows "Protective trip latched: <reason>" and, for operator/admin roles, a "Clear latched fault" button that sends `RESET_ESTOP`. A cause that persists re-trips.
- Backend: stale docstring corrected (direct mode sends without a session; protections are the device's own). No other backend gate on manual control was found: `control_blockers`, interlocks and `start_blocked_reason` are empty; the only remaining prerequisite is a connected device. Command authentication (operator/admin role, HMAC inside a session), duty/rpm caps and parameter validation are unchanged.

## Evidence
- Firmware host tests: 238/238 (5 new `test_hall` tests: the observed 23,955 rpm is noise; speeds from 0 to 19,000 rpm incl. overspeed stay valid; 3 bounce edges per pulse are not noise; a pure edge burst is noise; the verdict is held then released). Build `esp32s3_uart_wireless`: SUCCESS, flash 32.7%, RAM 23.8%.
- Frontend: 49/49 in the touched suites (2 new tests for the latched-trip notice and the Clear action). Backend: 23/23 touched tests.
- Not verified: no bench confirmation that the correction removes the observed 23,900 rpm; thresholds (19,200 rpm, 16 / 8 edges) are engineering choices from the one observation and the 3,000 rpm design range, not measured over real rotation. OTA is not blocked by the missing E-stop input (`estop_state` is 0, so `estop_input_read` is true).

## Remaining, reviewed but unchanged
- Backend operations that refuse while `safety_state == EMERGENCY_STOP` (firmware flash, USB flasher, network switch) will refuse until the fault is cleared; this is firmware/network gating, not motor control.
- Some analysis and recording code treats a missing measured rpm as 0 in summaries (`recording.py`, `prediction.py`, `anomaly.py`): not changed here; to review before Hall data feeds those pages.
- Simulation and legacy code, and docs, still describe an E-stop; not touched.

---

# Hall fix flashed and observed (operator authorised "flash the Hall fix"; supply read 0.03 V, motor power disconnected)

- Procedure: :8012 backend disconnected from COM7 (released), `pio run -e esp32s3_uart_wireless -t upload --upload-port COM7`: all regions hash-verified (image 1,093,424 B), reset, :8012 backend reconnected. No motor command sent.
- Handshake valid, protocol 1, `HW`, session active, config version 3 confirmed by the device. The reported firmware version is still `3.3.0`: the version string was not bumped, so builds cannot be told apart by version (a defect to fix before OTA use).
- **Observed (PHYSICALLY VERIFIED):** speed is now `UNAVAILABLE` (`rpm_valid = false`, `sensor_status.rpm = invalid`; 0 of 40 samples carried a number). The spurious 23,900 rpm is no longer reported as a speed or as zero. Safety state `OK`, no trip, fault mask 0 (the reset on reboot cleared the old latch; the new classification did not re-trip). Drive IDLE.
- **Still open:** the underlying Hall input is still toggling (the qualifier is rejecting it); the edge source is NOT identified. Hall speed cannot be verified until the wiring/pull-up/noise cause is found. OTA is blocked with `SPEED_UNVERIFIED` while the speed is invalid (appropriate). Other channels unchanged: current, voltage, housing, accelerometer, microphone valid; ambient unavailable.
- Classification: Hall speed = FAILED (no valid measurement); false-overspeed classification = PHYSICALLY VERIFIED corrected for this noise condition only (not verified under real rotation).

---

# Overview verdict and armed-target finding (operator-supplied page capture, 21:09)
- Observed: after a website `SET_SPEED 1200` (#26958) the drive sat in `CLOSED_LOOP` with a 1,200 rpm target, duty 0.0% and no valid Hall feedback, while the Overview said "Motor condition: Normal". The supply is disconnected (0.03 V) so nothing could move, but the target stayed armed. A STOP (#27173, safety-positive, no speed change) returned the drive to IDLE with setpoint 0; safety `OK`.
- Defect fixed: `physHealth` (frontend) returned "Normal" whenever the board was live and fresh, ignoring a latched trip and failed sensors. It now returns Critical for a latched protective trip (with the reason) and Investigation Required for a sensor with no valid reading ("unavailable, not zero"). 5 tests in `torqva_clear_fault.test.jsx`; 51 in the touched suites.
- Not removed (deliberately): a driven motor with no valid Hall speed still trips `SENSOR_INVALID`/`RPM_LOSS`. With no speed feedback the overspeed protection is blind, so this is a protection, not an unnecessary interlock. It disappears once the Hall input is fixed. No E-stop or session blocker text remains on the physical path.
