# Firmware audit for the Simulation Engine: ramp, protections, voltage

Date: 21 December 2026. Scope: software only, read-only on firmware (`git diff --stat -- firmware` is empty). No serial port was opened, no motor was run, nothing was
flashed, `pio test -e native` was not run. Everything about the image on RIG-1 other than what a recorded frame says is **NOT VERIFIED**. Every number below was
produced by a script or a command named next to it. The simulator is not a calibration of the rig.

## 1. Summary

1. **The effective ramp of the deployed motor build is 300 %/s, up and down.** The simulator default was 30 %/s (the library default). It is now parsed-and-pinned to the firmware value
   (provenance `FIRMWARE_DERIVED`, engine `physics-2.1.0`). 50 recorded sessions carry a `cfgx` frame from the device itself reporting `ru` 300, `rd` 300.
2. **The firmware evaluates none of its protection thresholds.** `SafetyMonitor::update()` returns `drive_allowed = true` unconditionally. Current, voltage, temperature, heartbeat,
   RPM-loss and overspeed values are stored and reported (`cfgx` frame), never compared. `docs/architecture/OPERATING_LIMITS.md` said the opposite; it is corrected (see section 7).
   The brief's comparison (firmware 6 A instantaneous and 4 A for 2 s against the simulator's 5 A) therefore has nothing to compare: the firmware has no current trip.
3. **The simulated bench device now evaluates no threshold either** (`SimDevice._check_safety` returns immediately when `sim.bench`). The 6.0 V `BENCH_VOLT_MIN_V` floor was removed.
   `compat_24v` (frozen research mode) keeps its protections.
4. **Model discrepancies, reported not hidden** (section 6): the model's start-up inrush is much larger than anything recorded, and its bus voltage dips deeper than recorded at the new ramp.

## 2. Ramp rate: the effective runtime value

| Question | Answer | Evidence |
|---|---|---|
| Which PlatformIO environment is the motor build? | Every `esp32s3*` environment except the three OTA LED bench ones; `[env:esp32s3]` is the base (`TORQVA_CONTROL_ENABLED=1`, no LED-bench flag). RIG-1 runs a motor build (3.3.6 confirmed by OTA on 10-11 Dec) | `firmware/platformio.ini:26-40, 50-80`; `backend/data/firmware/current_deployment.json` (version 3.3.6 confirmed) |
| Is `TORQVA_OTA_LED_BENCH` set there? | No. `main.cpp` defines it to 0 unless a build flag sets it; only `esp32s3_ota_led_v100 / v110 / v111 / v112` set it to 1 | `firmware/src/main.cpp:49-52`; `firmware/platformio.ini:86-104` |
| Where is the motor-build ramp set? | `lim.ramp_pct_per_s = 300.0f;` inside `#if !TORQVA_OTA_LED_BENCH`, overriding `default_limits()` (30 %/s) | `firmware/src/main.cpp:986, 997`; `firmware/lib/torqva_core/safety/torqva_limits.h:34` |
| Does ramp-down have its own value? | No. `DriveController` is built with `ramp_(l.ramp_pct_per_s)` and `set_limits` calls `ramp_.set_rate(r)`, which sets up and down to the same value. They differ only after a `SET_RAMP` | `firmware/lib/torqva_core/control/control.cpp:41, 46-50`; `control/control.h:11, 14-15` |
| Does a runtime configuration override it? | No. `runtime_limits_to_limits` copies `base` and changes six fields; the ramp is not among them. The NVS record holds the same six | `safety/runtime_config.cpp:21-33`; `safety/runtime_config.h:22-30`; `src/main.cpp:1011-1018` |
| Does the backend send `SET_RAMP` on connect or provisioning? | No. The connect-time frame is the `cfg` frame (current, voltage window, temperature, rpm, duty). `SET_RAMP` is sent only by an operator command (`device_routes.py:147-150`) or a recommendation the operator applies (`recommendation.py:1560, 1663`, suggestions of 120/200) | `backend/torqva/device/serial_bridge.py:752-756, 898-899`; `backend/torqva/api/device_routes.py:52-53, 147-150` |
| What does the device itself report? | `"ru":300.0,"rd":300.0,"vmin":8.5,"vmax":25.5` in the `cfgx` frame stored in `session.json`. Count: 50 recorded sessions, all `(300, 300, 8.5)`; firmware 3.3.0 (4), 3.3.2 (31), 3.3.3 (1), 3.3.4 (2), 3.3.5 (3), 3.3.6 (8), unlabelled (1) | `backend/sessions/*/session.json` `config_snapshot.device_build` (script `recorded2.py`, read-only) |
| What does the `SET_RAMP` validator accept? | Both values in `[0.001, 3.0e38]`; anything else is `RAMP_OUT_OF_RANGE`. The backend host check is `ge 0.001` | `firmware/lib/torqva_core/control/commands.cpp:46-50`; `backend/torqva/api/device_routes.py:52-53`; `backend/torqva/control/commands.py:58` |
| What can reset an operator `SET_RAMP` to 300 / 300? | `SET_OPMODE` (it calls `set_limits`) and every accepted `cfg` frame (the backend sends one when a session starts) | `firmware/lib/torqva_core/shared/device.cpp:99, 519-521`; `control/control.cpp:46-50` |
| Observed duty slew on the rig | Starts from rest (duty from below 1 % to 1 % or more, supply above 10 V, 62 starts with a clean 2 s trajectory, 10 Hz samples): duty median 21.0 % at +0.1 s and 36.0 % at +0.2 s. That is consistent with 300 %/s (30 %/s would give 3 % and 6 %) | `recorded2.py` over `backend/sessions/*/readings.csv` |

Change made: `sim.py` `FIRMWARE_RAMP_PCT_PER_S = 300.0`; `SimParams.ramp_pct_per_s` and `ramp_down_pct_per_s` default to it; `experiments.py` takes the scenario default from it (`INITIAL_DEFAULTS`); the two
parameters carry provenance `FIRMWARE_DERIVED` with the `main.cpp` source in the note. `compat_24v` does not read either parameter and its hashes are unchanged (8 frozen window hashes pass).
A scenario's `initial.ramp_pct_per_s` and a `SET_RAMP` stage or drive command remain **experimental overrides** (the drive state reports the live up/down values). A test
(`test_the_bench_ramp_default_is_parsed_from_the_deployed_firmware_not_duplicated`) parses `main.cpp`, checks the assignment sits in the motor-build block and that it is the only ramp assignment, and asserts the simulator default and label.
Acceleration, deceleration and STOP are pinned by `test_duty_slews_at_the_configured_rate_up_and_down_and_stop_freewheels`: exact slew at 300, 120/40 and 30 %/s, deceleration follows `ramp_down`, `STOP`
disables the driver at once (duty 0, no current, shaft coasts on friction). `SET_OPMODE` in the simulated device now resets the ramp like the firmware (`test_set_opmode_resets_a_set_ramp_like_the_firmware_limits_do`).

## 3. Protections: what the firmware evaluates

`SafetyMonitor::update()` (`firmware/lib/torqva_core/safety/safety.cpp:46-58`) starts with `(void)in;` and sets `state_ = OK`, `reason_ = NONE`, `fault_mask_ = 0`, `drive_allowed = true`. `trip()` is `(void)r;`
(`safety.cpp:31-33`); `latch_external()` is a no-op (`safety.h:79`); `reset_trip()` clears fields that cannot be set (`safety.cpp:35-44`). The only consumer of `drive_allowed` is `Device::step`
(`shared/device.cpp:564, 583, 587-589`). The file was reduced to this in commit `d893acc` (6 December 2026: 13 insertions, 117 deletions in `safety.cpp`); `OPERATING_LIMITS.md` was written
from the earlier source. The native tests keep their old names and assert that nothing trips (`firmware/test/test_device/test_main.cpp:228-240` friction, `:295-310` silent host, `:1586-1612` invalid current and
no heartbeat, `:1708-1727` no Hall pulses, `:1729-1745` a 10 V and a -5 V supply sag). `start_interlock_reason()` returns "no blocker" (`safety/interlock.cpp:6-9`). Not run here (`pio test` is forbidden): the tests are read, not executed.

Where else the drive can stop: `STOP` (always accepted, `control/commands.cpp:28-29`), `SET_SPEED 0`, an RFID tap (`shared/device.cpp:379-381`), an on-device test abort (`:571`), OTA activity (`:582`).

| Threshold | Compiled default | Motor-build value (`main.cpp`) | Stored runtime value (`backend/data/device_config.json`, v12) -> `Limits` | Evaluated by firmware? | Simulator before | Simulator after |
|---|---|---|---|---|---|---|
| `volt_min_v` | 20.0 (`torqva_limits.h:44`) | 0.0 (`main.cpp:998`) | 8.5 V (`runtime_config.cpp:26`) | **No.** Enum `VOLTAGE_LOW` exists (`safety.cpp:13`), nothing raises it. Reported as `vmin` (`telemetry/device_telemetry.cpp:58`) | bench: 6.0 V floor while driven (`BENCH_VOLT_MIN_V`); compat: 9.0 V | bench: none; compat: 9.0 V unchanged |
| `volt_max_v` | 25.5 | 25.5 (`:999`) | 25.5 | **No** (`VOLTAGE_HIGH`, `safety.cpp:14`) | 25.5 V while driven | bench: none; compat unchanged |
| `current_inst_a` | 5.0 (`:38`) | 6.0 (`:1002`) | 3.125 A = 1.25 x 2.5 A (`runtime_config.cpp:25`, `kInstantCurrentFactor`) | **No** | 5.0 A on the window current | bench: none; compat 5.0 A unchanged |
| `current_stop_a` / `current_stop_ms` | 4.0 A / 2000 ms | 4.0 A / 2000 ms (`:1000-1001`) | 2.5 A (`runtime_config.cpp:24`); time stays 2000 ms | **No** | not simulated | not simulated (matches the firmware) |
| `temp_warn_c` | 50 | 50 (`:1003`) | stop - 10 = 50 C (`runtime_config.cpp:29`) | **No** | not simulated | not simulated |
| `temp_stop_c` | 60 | 60 (`:1004`) | 60 C (`runtime_config.cpp:28`) | **No** | 60 C on the housing reading | bench: none; compat 60 C unchanged |
| `rpm_loss_duty_pct` / `rpm_loss_ms` | 15 % / 1000 ms | 15 % / `HALL_FAULT_MS` 3000 ms (`:1005-1006`) | unchanged | **No** (`test_direct_mode_stops_drive_on_rpm_loss` asserts the drive keeps running) | not simulated | not simulated |
| `heartbeat_timeout_ms` | 2000 | 2000 (`:1007`) | unchanged | **No** (`safety.cpp` never reads `last_hb_ms_`; `heartbeat()` only stores it) | `HEARTBEAT_LOST` after 2 s without a heartbeat (live runs arm it) | bench: none; compat unchanged |
| `sensor_invalid_ms`, overspeed (`kOverspeedFactor` 1.2), `kPowerLossMs`, `kHousingLostMs` | declared in `safety.h` / `torqva_limits.h` | - | - | **No** (declared, referenced nowhere else: `grep` over `lib` and `src`) | not simulated | not simulated |
| `max_duty_pct` | 100 | 100 (`:996`) | 70 % (stored) | **Not applied.** `Device::set_limits` and `restore_runtime_limits` force 100 (`shared/device.cpp:35-36, 81`) | REGULAR cap 70 % (`physics.py` `DriveController`) | **unchanged; open owner decision (below)** |
| `regular_max_rpm` 2400 / `extended_max_rpm` 3000 | 2400 / 3000 | `REGULAR_RPM_MAX` / `EXTENDED_RPM_MAX` (`main.cpp:993-994`) | - | **Not applied.** `extended_mode_` feeds a status flag and the validator context only; the validator accepts any `SET_SPEED` >= 0 (`control/commands.cpp:40-42`) | REGULAR target clamp 2400 rpm | **unchanged; open owner decision (below)** |
| `max_rpm` | 0 | 3000 (`main.cpp:995`) | 3000 | Used to scale the no-feed-forward demand only (`control/control.cpp:225, 305`); a request is not compared against it | `SET_SPEED` above `max_rpm` is `RPM_OUT_OF_RANGE` in the compat path | unchanged |

Not changed on purpose, and why. The simulated REGULAR/EXTENDED duty cap (70 %) and speed clamp (2400 rpm) mirror constants the firmware declares but does not apply. Removing them would change the fitted
bench dynamics at 70 %, the frozen windows of existing scenarios and the UI's Manual Control limits in one step, so it is an owner decision, not part of this change. Evidence that the firmware does not
cap: recorded duty values of 79.1 % and 81.5 % in 11 SET_SPEED starts, and 100 % in `20261205_190650_physical` (`recorded3.py`, `recorded2.py`).

`BENCH_VOLT_MIN_V` (6.0 V) was justified only by `ClosedLoopConfig.v_comp_min_v` (the lowest bus voltage at which the feed-forward compensation scales), which is not an undervoltage protection. It was removed from the device. The simulated incident pipeline's supervisor keeps a 6.0 V bench floor (`service.BENCH_SUPERVISOR_VOLT_MIN_V`). Its history: git HEAD 9.0 V; Phase 1 6.0 V, citing the compensation minimum, a justification now withdrawn; the closure keeps 6.0 V because 9.0 V or 8.5 V would stop every start of this model. Known limit: an EXTENDED 100 % start from rest dips to 5.05 V (1 s window mean), which stops the run if an incident is open at that moment. With the operator-approved 8.5 V instead, every simulated start forces a mandatory STOP: all 13 templates dip below 8.5 V for 2 windows at start, lowest 6.62 V (physics-2.1.0, ramp 300 %/s), which is the model sag discrepancy of section 5. An evidence-based floor is an open owner decision.
It survives only because `service.py` (architect-owned) imports it for `SafetySupervisor(volt_min_v=...)`, the host-side supervisory limit, and for `SimDevice(sim, volt_min_v=...)`, which the bench engine now ignores.
It is marked transitional in `simdevice.py`; the architect should replace it (diff in the hand-off) and then delete it.

## 4. Operator-approved configuration path (what replaced `volt_min_v = 0.0`)

`backend/data/device_config.json` (read only): `min_voltage_v` 8.5, `max_voltage_v` 25.5, `max_current_a` 2.5, `max_temp_c` 60, `max_rpm` 3000, `max_duty_pct` 70, version 12. The backend sends it as an authenticated `cfg`
frame (`serial_bridge.py:752-756`); `Device::handle_cfg` validates it (`runtime_config.cpp:11-19`), refuses a speed above 3000 (`device.cpp:96`) and a version that is not newer, then `set_limits(runtime_limits_to_limits(...))`
(`device.cpp:99`). The same record is restored from NVS at boot (`main.cpp:1011-1018`, `device.cpp:76-83`). The recorded `cfgx` frames confirm `vmin` 8.5 and `vmax` 25.5 are held by the device. They are held, not compared.

## 5. Sag: the model against recorded data

Recorded data: `backend/sessions/*/readings.csv` (read only; 137 sessions, 955 676 rows, median sample spacing 0.10 s) and the 50 sessions whose `cfgx` frame reports ramp 300 (firmware 3.3.0-3.3.6).
The INA219 and the 10 Hz recorder are samples, not a transient capture: a dip shorter than about 100 ms can fall between samples, so recorded minima are upper bounds on the true minima.

| Recorded (ramp 300 sessions, supply present, 196 starts from rest with bus above 10 V before the start) | Value |
|---|---|
| Minimum bus voltage within 2 s of a start | 4.86 V lowest; 7.34 V 5th percentile; 11.81 V median |
| Four lowest starts | 4.86 V (duty 36 %, 20261207_170946), 6.22 V (100 % duty), 6.36 V, 6.65 V |
| Maximum INA219 current within 2 s of a start | median 0.48 A; 95th percentile 1.16 A; maximum 1.63 A |
| Clean 2 s trajectories (62 starts): bus voltage | median 12.2 V at +0.2 s, 12.5 V at +1 s; lowest 8.81 V (at +0.3 s) |
| Clean 2 s trajectories: current | median 0.30 A at +0.2 s, 0.19 A at +1 s; 90th percentile 0.52 A |
| Driven rows with the supply present and bus below 8.5 V | 16 228 of 105 124 (includes rows where the supply was switched off while a duty was commanded) |
| Earlier reports | 11.5 V at 0.8 A and 9.4 V at 1.6 A steady; minimum 8.8 V at 0.5-0.7 A in `RPM_LOSS_20261205_ANALYSIS.md:40`; 9.38 V at about 97.8 % duty (`MOTOR_CALIBRATION_AND_20V_PROFILE_REPORT.md:11, 50`) |

Model (throwaway probes `sag_probe.py`, `win_v.py`, `m1200.py`, not committed, `MotorSim(3)`, seeded, run with the test environment so nothing is written to `backend/data`; true 10 ms bus voltage from `MotorSim.samples()`, window values are the 1 s INA219 means the pipeline sees):

| Command | Ramp | True min bus V | Peak armature current | First-window INA mean V / A | Time with true bus below 8.5 V |
|---|---|---|---|---|---|
| SET_PWM 70 % | 30 %/s | 8.67 V | 2.99 A | 12.47 / 0.38 | 0 ms |
| SET_PWM 70 % | 300 %/s | 5.47 V | 4.93 A | 7.31 / 2.49 | 1240 ms |
| SET_PWM 100 % (EXTENDED) | 30 %/s | 7.35 V | 2.99 A | 12.47 / 0.38 | 2700 ms |
| SET_PWM 100 % (EXTENDED) | 300 %/s | 3.76 V | 4.93 A | 5.65 / 3.18 | 4150 ms |
| SET_SPEED 1200 | 300 %/s | 5.82 V | 4.93 A | 7.49 / 2.42 | not measured |
| SET_SPEED 1500 | 300 %/s | 5.77 V | 4.93 A | 7.37 / 2.47 | 1170 ms |

Comparison and finding. The "about 8.3 V while accelerating at 30 %/s" in the engine document was the approximate figure at 30 %/s; re-measured it is 8.67 V (70 % duty) to 7.35 V (100 % duty). At the firmware's own 300 %/s the model dips
to 5.5 V (70 % duty) and 3.8 V (100 %), deeper than any recorded start (lowest 4.86 V) and for far longer; the model's start-up current (peak 4.93 A, first-window mean about 2.4 A) is about three times the largest INA219
reading within 2 s of a recorded start (1.63 A) and several times the recorded median (0.48 A). The real rig's samples show the same qualitative start (fast duty rise, then a plateau) and the same steady values
(the model's window 6 at 1500 rpm: 12.1 V and 0.53 A; recorded steady 12.5 V and 0.2-0.5 A), so the discrepancy is in the start-up transient only. Possible causes, none verified: supply source capacitance or current limiting that the
purely resistive 2.44 ohm path ignores; INA219 averaging; a larger armature resistance or a lower stall current than the repository default 0.65 ohm. **This is a model discrepancy, reported as such.**
It is not hidden by moving a threshold: the firmware evaluates none, and the recorded rig dipped to 4.86 V without any trip. It affects the host `SafetySupervisor` window (6.0 V transitional floor) on EXTENDED 100 % starts
(first-window mean 5.65 V). It was not corrected in the model because the parameters (supply path, armature R, source capacitance) are not identifiable from the data in the repository; the physical calibration items listed in `SIMULATION_ENGINE.md` section 10 would settle it.

Closed-loop start-up overshoot: at 300 %/s the model's SET_SPEED 1200 start overshoots (duty to 70 %, speed to about 1400 rpm at 2.2 s). The 11 recorded SET_SPEED 1200 starts from rest (5 sessions) show the same shape: duty median 47 % and p90 64 % at +0.4 s,
p90 70 % from +0.6 s, rpm p90 1220 and maximum 1530 at +0.6 s. The recorded spin-up is faster (median 1066 rpm at +0.6 s against the model's 693). n = 11, not a calibration.

## 6. Model assumptions and discrepancies (consolidated)

| # | Item | Status |
|---|---|---|
| 1 | Start-up inrush current and bus dip larger than recorded (section 5) | Discrepancy, reported; model unchanged |
| 2 | Simulated 70 % duty cap and 2400 rpm clamp are not applied by the deployed firmware | Discrepancy, owner decision; documented in `SIMULATION_ENGINE.md` |
| 3 | The host `SafetySupervisor` in simulation keeps a 6.0 V floor (`service.py`) | Transitional; architect diff provided |
| 4 | `OPERATING_LIMITS.md` described protections the source does not evaluate | Corrected (documentation only) |
| 5 | Motion commands carry no session/MAC gate in the firmware (`shared/device.cpp:323-325`); `OPERATING_LIMITS.md` §3 said they did | Documentation corrected; the security consequence (the transport is the only gate) was not analysed. Owner review |
| 6 | The native test names (`test_direct_mode_stops_drive_on_heartbeat_loss_and_sensor_invalid`, `test_direct_mode_still_trips_latches_and_reports_real_faults`) say the opposite of their bodies | Reported; firmware is read-only here |
| 7 | Which image RIG-1 runs today | NOT VERIFIED (recorded `cfgx` frames are from earlier sessions, up to firmware 3.3.6) |
| 8 | Whether the simulated model's current and voltage can be compared with the INA219's averaging window | NOT VERIFIED |

## 7. Documentation changed

`docs/architecture/OPERATING_LIMITS.md`: a correction banner, layer 3 and layer 5 rows, section 2 (new "Where it is evaluated" column, a ramp row), section 3 rewritten, two section 4 rows. Documentation only, with the evidence above.
`docs/architecture/SIMULATION_ENGINE.md`: engine 2.1.0, ramp, protections, provenance label, the legacy routes decision.
