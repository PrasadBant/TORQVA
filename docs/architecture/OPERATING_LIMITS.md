# Operating limits and link-loss behaviour: what the source defines

This page says which value of each operating limit the firmware source applies, in what order the layers override one another, and what happens when the
host link is lost. It is written from the source and the native tests at the commit that carries it. **Nothing here was read back from the board**: no serial
port was opened, no motor was run and no image was flashed while it was written. Every statement about the image running on RIG-1 is therefore
**NOT VERIFIED**; the section "What is not verified" lists what has to be read from the device.

> **Correction, 21 December 2026 (documentation only; no firmware file was changed).** The first version of this page described protections that the source no longer
> evaluates. Since commit `d893acc` (6 December 2026, "firmware/direct-control hardening") `SafetyMonitor::update()` compares no threshold: it always returns
> `drive_allowed = true`, and `trip()` and `latch_external()` do nothing (`firmware/lib/torqva_core/safety/safety.cpp:31-33, 46-58`, `safety.h:79`). The start interlock returns
> "no blocker" (`safety/interlock.cpp:6-9`), motion commands carry no session or MAC gate (`shared/device.cpp:323-325`) and the duty ceiling is forced to 100 % in `Device::set_limits`
> (`shared/device.cpp:33-36`). The native tests pin this (`firmware/test/test_device/test_main.cpp`, `test_direct_mode_*`: friction, a silent host, invalid current, missing Hall pulses and a
> 10 V / -5 V supply sag trip nothing). The numbers below are therefore **stored and reported, not evaluated**; the motor stops on `STOP`, `SET_SPEED 0` or an OTA/explicit
> software path only. The evidence line by line is in `docs/reports/simulation-engine-v2/FIRMWARE_AUDIT.md`. Which image RIG-1 runs is still NOT VERIFIED.

## 1. The layers, lowest to highest precedence

| # | Layer | Where | What it sets |
|---|---|---|---|
| 1 | Compiled defaults | `firmware/lib/torqva_core/safety/torqva_limits.h`, `default_limits()` | Every limit |
| 2 | Motor-build override | `firmware/src/main.cpp`, `#if !TORQVA_OTA_LED_BENCH` (every profile except the OTA LED bench ones) | Every limit listed in section 2 |
| 3 | Stored runtime limits | NVS key `cfg`, restored at boot by `Device::restore_runtime_limits` | Six values: sustained current (the instant trip is 1.25 x it), minimum and maximum bus voltage, temperature stop (warning is 10 C below), speed ceiling, duty ceiling. The speed ceiling is clamped to 3000 rpm. The duty ceiling is stored and reported but **not applied**: `Device::set_limits` and `Device::restore_runtime_limits` force `max_duty_pct = 100` (`shared/device.cpp:35-36, 81`) |
| 4 | Authenticated `cfg` frame | `Device::handle_cfg`; the backend sends the approved record (`backend/data/device_config.json`, first created from `config/defaults/device_config.json`) when a session starts | The same six values. The device validates them again, refuses a speed above 3000 rpm (`RPM_ABOVE_OPERATING_RANGE`), and refuses a version that is not newer |
| 5 | Operating mode | `SET_OPMODE`, `Device::execute` (`shared/device.cpp:519-521`) | Sets `extended_mode_` (a flag in the status frame and the validator context) and calls `set_limits` with the duty ceiling at 100 %. **Neither the 70 % duty cap nor the 2400 rpm tier is applied by the firmware in either mode** (`kRegularDutyCapPct` and `regular_max_rpm` are read nowhere except the compiled defaults). A side effect: `set_limits` resets the ramp to the limits' value, so a `SET_RAMP` is overwritten by `SET_OPMODE` and by every accepted `cfg` frame |
| 6 | Host check before sending | `backend/torqva/control/commands.py`, `validate_motion_parameters` | Rejects an out-of-range request before it is sent. The firmware validates every command again |

Layers 3 and 4 can change only those six values. **The heartbeat timeout, the RPM-loss duty and time, the ramp and the sensor-invalid time are compile-time values:
no stored record, no `cfg` frame and no backend setting changes them** (only `SET_RAMP` changes the ramp at run time, until the next `SET_OPMODE` or `cfg` frame). The motor build's ramp is 300 %/s up and down (`main.cpp:997`; a recorded `cfgx` frame of RIG-1, firmware 3.3.6, reports `ru` 300 `rd` 300).

## 2. Per limit

"Compiled default" and "Motor build" are what the source assigns. **None of the rows below is compared against a measurement by the current source**: the last column says what, if anything, uses the value.

| Limit | Compiled default (layer 1) | Motor build (layer 2) | Runtime override (layers 3-4) | Where it is evaluated |
|---|---|---|---|---|
| Heartbeat timeout | 2000 ms | 2000 ms | none | Nowhere. `SafetyMonitor::update()` (`safety/safety.cpp:46-58`) never reads `last_hb_ms_`; the native test `test_direct_mode_stops_drive_on_heartbeat_loss_and_sensor_invalid` (name stale) asserts the drive keeps running with no heartbeat |
| Sustained current | 4.0 A for 2000 ms | 4.0 A for 2000 ms | `max_current_a`, at most 3.2 A (INA219 range); stored v12: 2.5 A | Nowhere. Reported in the `cfgx` frame only |
| Instant current | 5.0 A | 6.0 A | 1.25 x the approved sustained value (stored v12: 3.125 A) | Nowhere |
| Temperature | warn 50 C, stop 60 C | warn 50 C, stop 60 C | stop up to 125 C (DS18B20 range); warning = stop - 10 C | Nowhere |
| Bus voltage | 20.0 V to 25.5 V | 0.0 V to 25.5 V | minimum above 0 V, maximum up to 26 V; stored v12: 8.5 V to 25.5 V | Nowhere: `TripReason::VOLTAGE_LOW` / `VOLTAGE_HIGH` exist as enum names (`safety.cpp:13-14`) and are emitted by nothing. Reported as `vmin` / `vmax` in the `cfgx` frame (`telemetry/device_telemetry.cpp:58`) |
| Speed | `max_rpm` 0 (speed requests refused), tiers 2400 / 3000 rpm | `max_rpm` 3000, tiers 2400 / 3000 rpm | `max_rpm` up to 3000 (`handle_cfg` refuses a higher value) | The command validator accepts any `SET_SPEED` >= 0 (`control/commands.cpp:40-42`). `max_rpm` is used only to scale the no-feed-forward demand (`control/control.cpp:225, 305`). There is no measured-speed trip (`kOverspeedFactor` is declared in `safety.h` and used nowhere) |
| PWM duty | 70 % | 100 % in the source (`main.cpp:996`); `EFFECTIVE_PWM_LIMIT_PCT` 70 % is a comment only | duty ceiling stored, not applied | The drive controller clamps to `lim_.max_duty_pct`, which `Device::set_limits` forces to 100 (`shared/device.cpp:35-36`). The command validator allows 0-100 (`control/commands.cpp:51-55`). The backend host check is the only place a 70 % limit can apply |
| RPM loss | duty above 15 % with no recent Hall pulse (a pulse is recent for 2000 ms, `HALL_TIMEOUT_MS`) for 3000 ms on the motor build (`HALL_FAULT_MS`; compiled default 1000 ms) | 15 %, `HALL_FAULT_MS` (3000 ms) | none | Nowhere (`test_direct_mode_stops_drive_on_rpm_loss` asserts the drive keeps running) |
| Ramp | 30 %/s up and down | **300 %/s up and down** (`main.cpp:997`) | none; `SET_RAMP` changes it at run time (each of up and down in `0.001` ... any finite value, `control/commands.cpp:46-50`) | `RampLimiter::step` (`control/control.cpp:8-15`), every control cycle |

Two things in this table are easy to misread:

- The compiled lower voltage bound of the motor build is **0.0 V**, and an approved minimum (always above 0 V) arriving through layer 3 or 4 is stored and reported, but no
  code compares the bus voltage with it (see the correction at the top). The comment in `main.cpp` that said 9.0 V described no code and was corrected.
- On the website, switching a limit OFF in the Limits panel does not remove it. `OperatingConfigManager.sync_from_limits_manager` (`backend/torqva/safety/device_config.py`) then pushes the corresponding
  hardware measurement ceiling instead (current 3.2 A, minimum voltage 1.0 V, maximum voltage 26 V, temperature 125 C, speed 3000 rpm, duty 100 %). That is an
  operator setting, it is unchanged here, and it should be known when reading a limit off the page.

## 3. What a lost host link does (heartbeat)

**Corrected 21 December 2026.** The earlier text of this section (a drive stops 2000 ms after the last heartbeat, `HEARTBEAT_LOST` latches, START needs a recent heartbeat, every
non-STOP command needs a session) described the source before commit `d893acc`. In the current source:

- **A lost host link does not stop the drive.** `SafetyMonitor::update()` ignores its inputs and `drive_allowed` is always true (`safety/safety.cpp:46-58`). The native tests
  `test_direct_mode_stops_drive_on_heartbeat_loss_and_sensor_invalid` and `test_direct_mode_stops_and_latches_when_the_host_goes_quiet` keep their old names and assert the opposite:
  withholding the heartbeat for longer than `heartbeat_timeout_ms` leaves the drive running with `SafetyState::OK`.
- **START has no interlock** (`start_interlock_reason()` returns nullptr, `safety/interlock.cpp:6-9`), and **motion commands carry no session, MAC or key gate**: "every parsed command is
  authorized" (`shared/device.cpp:323-325`). `NO_SECURE_SESSION` survives for `cfg`, OTA and Wi-Fi requests (`shared/device.cpp:94, 178, 209, 233, 272, 631`) and for the session handshake. Whether the
  transport (USB, or the Wi-Fi link's TLS) is the only gate for motion commands was not examined here.
- `RESET_ESTOP` calls `reset_trip`, which clears nothing that can be set. There is no latched trip to clear.
- The same applies over USB and over Wi-Fi: the firmware does not know which transport carried the heartbeat.

The drive stops on `STOP` (always honoured, `control/commands.cpp:28-29`), `SET_SPEED 0`, an RFID tap that stops it (`shared/device.cpp:379-381`), an on-device test abort, and while an OTA update runs
(`shared/device.cpp:582`). The 27 Nov record that said "`heartbeat_timeout_ms` is 0 in direct mode and losing the link does not stop the drive"
(`docs/reports/MOTOR_SAFETY_OPEN_ITEMS.md`, marked superseded) describes today's behaviour again, although for a different reason: the value is 2000 ms, nothing reads it.

**Before powered operation.** Because no protection is evaluated, the physical equipment protection (supply current limit or fuse, a way to cut motor power, thermal and mechanical
protection) needs an independent review by a qualified person. No software test in this repository replaces it.

**Firmware comments that still describe the removed protections** (found 23 December 2026; no firmware file was changed, because a comment edit already changes the source hash of the image).
To correct at the next firmware review, together with the decision whether protections return:

| File | Comment says |
|---|---|
| `firmware/lib/torqva_core/safety/safety.h:2, 20-25, 35-39` | trips latch; sensor, power-loss and thermal stops act |
| `firmware/lib/torqva_core/safety/interlock.h:2-3` | a start needs a session, a watchdog, no trip and valid sensors |
| `firmware/lib/torqva_core/shared/device.h:33, 45, 50, 164` | non-STOP commands need a session; boot faults latch |
| `firmware/lib/torqva_core/sensors/rfid_auth.h:2`, `sensors/sample_guard.h:4` | a tap never bypasses a latch; invalid samples latch a fault |
| `firmware/src/main.cpp:172, 940` | latched-trip alarm; motion needs a session, fresh feedback and heartbeat |

## 4. What is not verified

| Item | Why it is open |
|---|---|
| Which image RIG-1 runs, and whether its limits equal sections 1-3 | Not read back. `TORQVA_SRC_HASH` hashes `platformio.ini`, `src` and `lib/torqva_core`, so the image on a rig differs from this source whenever any of them changed since it was built (the comment and label corrections made while this page was written changed it too: a firmware comment edit is enough) |
| What the board's NVS holds | Layer 3 is restored from it at boot; its contents were not read |
| `HEARTBEAT_LOST` observed on the real board | Cannot be observed: the source never raises it. Whether the image on RIG-1 equals this source is NOT VERIFIED |
| Whether the board still starts a RFID drive without a host | Source and native tests only |
| Current limit against the INA219 range | Moot while no current threshold is evaluated. The INA219 still saturates near 3.2 A. Finding B of `docs/reports/physical_validation/HARDWARE_COMMISSIONING_REPORT.md`; not re-measured |

## 5. Findings for the owner (item 1 corrected in source; items 2 and 3 are not changed)

1. **The OTA request gate was skipped in every motor build. Corrected in source; not yet on the rig.** `Device::handle_ota` used to run its authentication check
   (session, MAC, counter) and `ota_block_reason` only `if (!cfg_.relaxed_interlocks)`, and every motor build sets `relaxed_interlocks`, so a motor build would have
   accepted an OTA request line without a MAC and while the drive ran (the image was still checked against the compiled-in signing key). The handler now authenticates
   and applies the machine-state gate in every build, reading neither `relaxed_interlocks` nor `direct_mode`; a slot rollback needs the same machine state; the build
   policy is one function (`apply_build_policy`, `device.h`) that `main.cpp` and the native tests share, and `test_ota` now covers the production configuration
   (unauthenticated request refused, replay refused, independence from the flags, machine-state gate, authenticated rollback). Evidence: `pio test -e native` 283/283 and
   a compile of all 11 ESP32 environments. **NOT VERIFIED on the board:** the correction reaches the rig only when firmware is next flashed. Commit `60e8f50`.
2. **The Limits panel can raise the stop thresholds to the hardware ceilings** (section 2). Intended as an operator choice; listed so it is a conscious one.
3. **A saturated INA219 reading** is not flagged by the firmware (the open Finding B above).
