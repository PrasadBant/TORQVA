# Operating limits and link-loss behaviour: what the source defines

This page says which value of each operating limit the firmware source applies, in what order the layers override one another, and what happens when the
host link is lost. It is written from the source and the native tests at the commit that carries it. **Nothing here was read back from the board**: no serial
port was opened, no motor was run and no image was flashed while it was written. Every statement about the image running on RIG-1 is therefore
**NOT VERIFIED**; the section "What is not verified" lists what has to be read from the device.

## 1. The layers, lowest to highest precedence

| # | Layer | Where | What it sets |
|---|---|---|---|
| 1 | Compiled defaults | `firmware/lib/torqva_core/safety/torqva_limits.h`, `default_limits()` | Every limit |
| 2 | Motor-build override | `firmware/src/main.cpp`, `#if !TORQVA_OTA_LED_BENCH` (every profile except the OTA LED bench ones) | Every limit listed in section 2 |
| 3 | Stored runtime limits | NVS key `cfg`, restored at boot by `Device::restore_runtime_limits` | Six values: sustained current (the instant trip is 1.25 x it), minimum and maximum bus voltage, temperature stop (warning is 10 C below), speed ceiling, duty ceiling. The speed ceiling is clamped to 3000 rpm and the duty ceiling can only be lowered |
| 4 | Authenticated `cfg` frame | `Device::handle_cfg`; the backend sends the approved record (`backend/data/device_config.json`, first created from `config/defaults/device_config.json`) when a session starts | The same six values. The device validates them again, refuses a speed above 3000 rpm (`RPM_ABOVE_OPERATING_RANGE`), and refuses a version that is not newer |
| 5 | Operating mode | `SET_OPMODE`, applied by `Device::set_limits` | REGULAR caps the duty ceiling at 70 % and speed requests at 2400 rpm. EXTENDED lifts the duty ceiling to 100 % and allows speed requests up to 3000 rpm |
| 6 | Host check before sending | `backend/torqva/control/commands.py`, `validate_motion_parameters` | Rejects an out-of-range request before it is sent. The firmware validates every command again |

Layers 3 and 4 can change only those six values. **The heartbeat timeout, the RPM-loss duty and time, the ramp and the sensor-invalid time are compile-time values:
no stored record, no `cfg` frame and no backend setting changes them.**

## 2. Per limit

| Limit | Compiled default (layer 1) | Motor build (layer 2) | Runtime override (layers 3-4) | Enforced in |
|---|---|---|---|---|
| Heartbeat timeout | 2000 ms | 2000 ms | none | `safety/safety.cpp`: `HEARTBEAT_LOST` while a host-controlled drive is running |
| Sustained current | 4.0 A for 2000 ms | 4.0 A for 2000 ms | `max_current_a`, at most 3.2 A (INA219 range) | `safety.cpp`: `OVER_CURRENT_SUSTAINED` |
| Instant current | 5.0 A | 6.0 A | 1.25 x the approved sustained value | `safety.cpp`: `OVER_CURRENT_INSTANT` |
| Temperature | warn 50 C, stop 60 C | warn 50 C, stop 60 C | stop up to 125 C (DS18B20 range); warning = stop - 10 C | `safety.cpp`: `TEMP_STOP` |
| Bus voltage | 20.0 V to 25.5 V | 0.0 V to 25.5 V | minimum above 0 V, maximum up to 26 V | `safety.cpp`: `VOLTAGE_LOW`, `VOLTAGE_HIGH` |
| Speed | `max_rpm` 0 (speed requests refused), tiers 2400 / 3000 rpm | `max_rpm` 3000, tiers 2400 / 3000 rpm | `max_rpm` up to 3000 | command validator; the overspeed trip is 1.2 x the ceiling (3600 rpm) held 100 ms, on the measured speed |
| PWM duty | 70 % | 70 % (`EFFECTIVE_PWM_LIMIT_PCT`) | duty ceiling, lowered only | `Device::set_limits`: 70 % in REGULAR, 100 % in EXTENDED |
| RPM loss | duty above 15 % with no Hall pulses for 1000 ms | 15 %, `HALL_FAULT_MS` | none | `safety.cpp`: `RPM_LOSS` |

Two things in this table are easy to misread:

- The compiled lower voltage bound of the motor build is **0.0 V**, so the under-voltage trip becomes effective only once an approved minimum (always above 0 V)
  has been applied through layer 3 or 4. The comment in `main.cpp` that said 9.0 V described no code and was corrected.
- On the website, switching a limit OFF in the Limits panel does not remove it. `OperatingConfigManager.sync_from_limits_manager` (`backend/torqva/safety/device_config.py`) then pushes the corresponding
  hardware measurement ceiling instead (current 3.2 A, minimum voltage 1.0 V, maximum voltage 26 V, temperature 125 C, speed 3000 rpm, duty 100 %). That is an
  operator setting, it is unchanged here, and it should be known when reading a limit off the page.

## 3. What a lost host link does (heartbeat)

From `safety/safety.cpp`, `Device::step` in `shared/device.cpp` and the native tests:

- **A drive started or commanded from the host stops when the firmware receives no heartbeat for 2000 ms.** `HEARTBEAT_LOST` latches and the drive stays stopped.
  Tests: `test_direct_mode_stops_drive_on_heartbeat_loss_and_sensor_invalid`, `test_direct_mode_stops_and_latches_when_the_host_goes_quiet`.
- **A drive started by an RFID tap with no host session is exempt**: its heartbeat input is off (`hardware_control_mode` is false for it), so it keeps running while
  no host is connected; every electrical, thermal, speed and sensor protection still applies. Test:
  `test_rfid_standalone_direct_mode_runs_without_host_session_and_survives_heartbeat_window`.
- The backend sends a heartbeat only while an authenticated session exists. Without a session the firmware refuses every non-STOP command
  (`NO_SECURE_SESSION`), and START is refused without a recent heartbeat (`NO_HEARTBEAT`). An idle device is not tripped by a quiet host.
- After a protective trip the drive is stopped at once. It clears by itself once every latched cause has been gone for 1 s (an `OUTPUT_INIT_FAULT` never does), or
  earlier through an authenticated `RESET_ESTOP` once the causes are gone. Neither restarts the drive; it stays idle until a new START.
- The same rules apply over USB and over Wi-Fi: the firmware does not know which transport carried the heartbeat.

This replaces earlier statements that `heartbeat_timeout_ms` is 0 in direct mode and that losing the link does not stop the drive. No line of the current source sets
that value: the only assignment in a motor build is 2000 ms, and no runtime layer can change it. The 27 Nov record that made the claim is kept as history
(`docs/reports/MOTOR_SAFETY_OPEN_ITEMS.md`, marked superseded).

## 4. What is not verified

| Item | Why it is open |
|---|---|
| Which image RIG-1 runs, and whether its limits equal sections 1-3 | Not read back. `TORQVA_SRC_HASH` hashes `platformio.ini`, `src` and `lib/torqva_core`, so the image on a rig differs from this source whenever any of them changed since it was built (the comment and label corrections made while this page was written changed it too: a firmware comment edit is enough) |
| What the board's NVS holds | Layer 3 is restored from it at boot; its contents were not read |
| `HEARTBEAT_LOST` observed on the real board | The hardware-readiness plan lists it as a step still to run; no recording of it is in the repository |
| Whether the board still starts a RFID drive without a host | Source and native tests only |
| Current limit against the INA219 range | The approved current equals the INA219 ceiling (3.2 A), so a saturated reading may never exceed it. Finding B of `docs/reports/physical_validation/HARDWARE_COMMISSIONING_REPORT.md`; not re-measured |

## 5. Open findings for the owner (nothing was changed for them)

1. **The OTA request gate is skipped in every motor build.** `Device::handle_ota` runs its authentication check (session, MAC, counter) and `ota_block_reason`
   (telemetry fresh, no latched trip, no test, drive idle, speed verified, motor stopped, motor supply disconnected) only `if (!cfg_.relaxed_interlocks)`.
   `main.cpp` sets `relaxed_interlocks = !TORQVA_OTA_LED_BENCH`, which is true in every motor build. The two command gates that matter for motion
   (`direct_mode` rejecting non-STOP commands without a session, and the session binding) test `direct_mode` as well, so commands are not affected; the OTA handler does
   not. From the source, an OTA request line would therefore be accepted by a motor build without a MAC and while the drive runs; it stops the drive and starts the
   download, and the image is still checked against the compiled-in signing key. This was read from the source, not exercised: the native OTA tests build the device with
   `relaxed_interlocks = false`, so no test covers the production configuration. A fix would apply the same `(!relaxed_interlocks || direct_mode)` condition the
   other two gates use. That is a change to an authentication gate, so it is the owner's decision.
2. **The Limits panel can raise the stop thresholds to the hardware ceilings** (section 2). Intended as an operator choice; listed so it is a conscious one.
3. **A saturated INA219 reading** is not flagged by the firmware (the open Finding B above).
