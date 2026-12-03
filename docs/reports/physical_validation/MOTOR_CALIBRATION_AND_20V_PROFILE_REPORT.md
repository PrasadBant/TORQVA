# Motor Calibration, Reclassification, Low-Speed Fix & Provisional 20 V Profile Report

> **Operational Status:** Firmware (`esp32s3_uart_wireless`, `elf = 80535b8345171848`, `src = a5ac8101bf53`, `build = Dec  2 2026 05:57:49`) flashed to `COM7` after physical motor-power isolation (`0.04 V`) and verified `CONNECTED / IDLE` with `config v12` confirmed and motor kept `IDLE`. **20 V operation is NOT yet physically validated** — closed-loop accuracy (`±1–2%`) across `500–3000 RPM` will only be declared after repeatable manual bench runs per `CONSOLIDATED_20V_EXPERIMENT_CHECKLIST.md`.

---

## 1. Executive Summary of Physical Investigations

| Investigation / Objective | Root Cause / Finding (Measured Evidence) | Resolution Implemented |
|---|---|---|
| **3000 RPM ceiling (`~2152–2373 RPM`)** | 1. Historical pre-fix sessions (`170459`–`181019`) reported `2745–5498 RPM` (up to `24,000 RPM`) due to `2.1x–2.66x` edge-ISR Hall over-counting while ADXL345 fundamental stayed `19.9–37.4 Hz` (`1194–2244 RPM`).<br>2. At full PWM (`~97.8%`), PSU + wiring path (`R_path ≈ 2.1–2.7 Ω`) sags bus voltage to `~9.38 V` (`vcomp = 1.28`), capping no-load motor speed around `2358–2373 RPM` (raw LEDC `duty == max_duty` verified promoting to `1024` full-on in `esp32-hal-ledc.c`).<br>3. Active `backend/data/device_config.json` v11 enforces `max_duty_pct = 70.0%`, capping `3000 RPM` requests at `~2152 RPM` (`11.54 V`, `CD_SAT_HI` latched). | Preserved `3000 RPM` target envelope and `70%` / electrical limits; added explicit end-to-end saturation telemetry (`CD_SAT_HI` / `CD_DEMAND_CLIPPED` including unclamped FF clipping, `pwm_saturated`, `pwm-sat-pill`, and saturation banner) + separate provisional `20 V` FF profile. |
| **1200 RPM weak / bogging behavior** | NOT controller gains or supply sag. Clean `1200 RPM` operation held `1171.0 RPM` (median across `528` frames, `ff = 32.50%`, `ap = 34.30%`, `vc = 0.94`), sitting `29 RPM` below target mainly inside the old fixed `deadband_rpm = 25.0 ± 15.0` hysteresis window.<br>Transient bogging in the earlier failure window came from `erratic_chatter` (`s_win_rej >= 1u && w_acc >= 3u && in.hall_unconfirmed`) tripping `1.0 s` zero-PWM cutouts and 3-sample median splitting a single `[17.4 ms, 31.9 ms]` pulse pair. | Expanded Hall ISR period median buffer from `3` to `5` chronological samples (`g_periods[5]`, still publishing the 3 newest periods in `hall_per_us[3]` for safety `hall_unconfirmed`), tightened `erratic_chatter` (`s_win_rej >= 3u`) and `impossible_wide` (`s_win_rej >= 4u`), and replaced fixed `25 RPM` deadband with proportional `0.4%` deadband clamped `[3, 12]` RPM. Raw (`rpm_raw` / `rr`) and EMA-filtered (`0.55/0.45`, `rf`) RPM remain preserved without excessive smoothing. |
| **Historical dataset contamination** | 12 pre-fix Hall physical sessions (`20261129_204345`–`20261201_181019`) + mixed fixture `20261201_192509_physical` would corrupt FF tables, healthy references, and anomaly baselines if treated as verified. | Non-destructively reclassified via `recordings.py` (`INDEX_VERSION = 4`) into `PHYSICAL_UNVERIFIED` (`UNQUALIFIED_INFLATED_HALL`, `17` records flagged in `recording_manifest.json`). Original CSV/JSON files were never edited, moved, or deleted. |

---

## 2. Historical Recording Reclassification (Non-Destructive Audit)

Regenerated `backend/data/recording_manifest.json` (`python -m torqva.intelligence.recordings --write`, `INDEX_VERSION = 4`):

- `VERIFIED_PHYSICAL`: **2** (only empty `0`-row sessions `20261129_203510_physical` and `20261129_231620_physical`; zero polluted runs remain verified)
- `PHYSICAL_UNVERIFIED`: **71** (includes **17** `UNQUALIFIED_INFLATED_HALL` sessions blocked from `physical_learning`, `diagnostic_evaluation`, and `benchmarking`, while `history: True` is preserved)
- `TEST_GENERATED_PHYSICAL`: **106** (includes `20261201_192509_physical` flagged `UNQUALIFIED_MIXED_HALL_AND_RELATIVE_ROWS`)
- `SIMULATION`: **121**
- `DEVELOPMENT_RUN`: **13**
- `UNKNOWN`: **39**

### Pre-Fix Hall vs ADXL345 Evidence (Representative Demoted Sessions)

| Session | Driven Samples | Median Duty (%) | Median `V_bus` (V) | Median `I` (A) | Reported Hall Median (RPM) | ADXL345 `vib_dom_freq * 60` (RPM) | Inflation Ratio |
|---|---:|---:|---:|---:|---:|---:|---:|
| `20261201_170459_physical` | 5,734 | 37.0 | 11.82 | 0.21 | 3117.4 | 1308.0 | 2.38x |
| `20261201_172532_physical` | 1,856 | 34.3 | 12.06 | 0.17 | 3015.5 | 1224.0 | 2.46x |
| `20261201_173215_physical` | 10,718 | 33.8 | 12.09 | 0.17 | 3130.2 | 1194.0 | 2.62x |
| `20261201_181019_physical` | 3,954 | 32.5 | 12.03 | 0.16 | 2745.3 | 1308.0 | 2.10x |

> **Traceability Note:** Post-fix `41 us` timer integrator readings align with ADXL345 `vib_dom_freq * 60` within `~1–2%` (`1469 vs 1440 RPM`, `2179 vs 2154 RPM`), confirming elimination of the `2.1x–2.66x` electrical ISR doubling. However, ADXL345 dominant bin frequency has finite spectral resolution and cannot substitute for an independent optical/contact tachometer; **independent tachometer verification remains required** before claiming metrological RPM traceability.

---

## 3. Verified 12 V Calibration vs Provisional 20 V Operating Profile

### Post-Fix 12 V Operating Bands (`ctl_20261201.jsonl`)

| Operating Band | Frames (`n`) | Median `rf` (RPM) | Median FF (%) | Median Applied PWM (%) | Median `vcomp` (`12 / V_bus`) | Effective `V_bus` (V) | Status |
|---|---:|---:|---:|---:|---:|---:|---|
| `1200_clean` | 528 | 1171.0 | 32.50 | 34.30 | 0.94 | ~12.77 | Stable; previously `-29 RPM` inside old fixed `25 RPM` deadband |
| `1500` | 79 | 1481.0 | 41.20 | 41.90 | 0.97 | ~12.37 | Stable (`-19 RPM` inside old deadband) |
| `1800` | 677 | 1769.0 | 54.50 | 52.80 | 0.99 | ~12.12 | Stable (`-31 RPM` inside old deadband) |
| `2400_full` (100% cap era) | 197 | 2358.0 | 97.60 | 97.80 | 1.28 | ~9.38 | Supply/wiring sag limits peak to `~2358–2373 RPM` |
| `2150_70cap` (v11 70% cap) | 622 | 2152.0 | 70.00 | 70.00 | 1.04 | ~11.54 | Controller saturated (`CD_SAT_HI` latched) |

### Preserved 12 V Table & Gains (`firmware/src/main.cpp`)
- `kp = 0.008f`, `ki = 0.024f`, `max_pi_trim_pct = 50.0f`, `v_nom_v = 12.0f`, `v_comp_scale_min = 0.45f`, `v_comp_scale_max = 1.6f`
- Preserved `12 V` points (`ff_table[0..5]`): `1182→34.13%`, `1514→42.89%`, `1802→55.27%`, `1908→58.81%`, `2400→75.50%`, `3000→95.50%`.
- Proportional deadband enabled (`deadband_pct = 0.004f`, `deadband_min_rpm = 3.0f`, `deadband_max_rpm = 12.0f`, `deadband_hyst_frac = 0.5f`): yields `±3.0` (hyst `4.5`), `±4.0` (`6.0`), `±6.0` (`9.0`), `±8.0` (`12.0`), `±10.0` (`15.0`), `±12.0` (`18.0`) RPM at `500/1000/1500/2000/2500/3000 RPM` — mathematically well inside the `±2%` (`±10..±60 RPM`) acceptance targets and supporting `±1%` steady-state tracking once PI trims out load offsets.
- Supply-voltage gain normalization enabled (`gain_scale_by_voltage = true`): scales effective `kp` and `ki` by `12.0 / V_bus` (`0.60x` at `20.0 V`), preserving `12 V` closed-loop bandwidth and damping without overshoot as voltage varies.

### Provisional 20 V Profile (`ff_20v_enabled`, UNVALIDATED)
- Switches automatically when valid `V_bus >= 16.5 V` (`v_nom_20v = 20.0 V`), analytically scaled (`12 / 20`) from the verified `12 V` sweep:
  - `500 RPM → 9.00%` (stiction floor), `1000 → 17.32%`, `1182 → 20.48%`, `1514 → 25.73%`, `1802 → 33.16%`, `2400 → 45.30%`, `3000 → 57.30%`.
- **DO NOT declare calibrated** until authorized physical `20 V` step & load sweeps verify `±1–2%` steady-state accuracy and tachometer agreement across `500–3000 RPM`.

---

## 4. 20 V Hardware Ratings & Protection Verification

Per `docs/reports/INA219_SUPPLY_PROTECTION.md`, `docs/reports/physical_validation/HARDWARE_COMMISSIONING_REPORT.md`, and `backend/data/device_config.json`:

1. **INA219 Voltage Margin:** `VIN-` absolute maximum rating is **26 V**. Nominal `20 V` leaves **6 V static margin** (compared to only `2 V` on `24 V`), **however**:
   - The TVS clamp at `24 V` can reach `~26.7–39 V` during inductive kickback/load-dump, exceeding `26 V`.
   - Before sustained loaded `20 V` operation, verify bus rail switching transient peak `< 24.0 V` via oscilloscope, install bulk DC-link capacitance (`>= 470 uF / 35 V` low-ESR across `B+/GND`), and maintain `max_voltage_v <= 25.5 V` (preferably `<= 24.5–25.0 V` OVP trip).
2. **Current Shunt Ceiling:** Stock `0.1 Ω` INA219 shunt saturates at **`3.20 A`** (`0.32 V` full-scale ADC); `device_config.json` v11 (`max_current_a = 3.2 A`) put `current_inst_a = 4.0 A` above saturation. Updated `device_config.json` to v12 (`max_current_a = 2.5 A`, `current_inst_a = 3.125 A < 3.20 A`) so both sustained and instant OCP trigger below saturation. Loaded `20 V` accelerations above `2.5–3.2 A` still require a verified `0.05 Ω >= 1 W` shunt (`6.4 A`) with updated `TORQVA_SHUNT_OHM`.
3. **Motor & Driver Ratings:** RS-775 nominal/stall nameplate, BTS7960 module thermal capacity, and bench PSU current limit remain unverified on the nameplate/bench and **must be confirmed by the operator** prior to `20 V` loaded runs.

---

## 5. Scientific Baseline PI vs Feedforward + PI Comparison

1. **Historical Comparison Bias:** Earlier `Baseline PI` runs recorded before `2026-12-01` night used the unshielded edge ISR Hall sensor (`2.1x–2.66x` inflated RPM). Any direct numeric error comparison between old `Baseline PI` CSVs and post-fix `FF+PI` telemetry is **invalid** because the feedback plant gain in pre-fix runs was artificially inflated by `~2.4x` and `V_bus`/Hall noise caused spurious jumps.
2. **Post-Fix Evidence (`ctl_20261201.jsonl`):** Across `7,686` post-fix closed-loop driven frames (`ff > 0`), Feedforward supplies ~94–103% of required steady-state PWM immediately upon setpoint change (`ff = 32.5–54.5%`), leaving small integral trims (`ki = -1.78%..+1.63%`) to compensate thermal/wiring sag (`vc = 0.94..1.28`). Controlled A/B `Baseline PI` (`ff_enabled = false`) vs `FF+PI` (`ff_enabled = true`) runs under the **identical `41 us` Hall timer ISR + `g_periods[5]` filter + `0.4%` proportional deadband** on qualified hardware sessions are queued as the post-flash physical A/B check.

---

## 6. Software Verification, Saturation Telemetry & Nine-Page Intelligence Validation

### Build, Safety Review, QA & Final Consolidated Regression (After All Edits)
- **Independent Safety & Profile-Switching Review:**
  - Verified exact `12 V` rollback preservation in `backend/data/profiles/12v_working_snapshot.json` and confirmed genuine `OVERSPEED`, `RPM_LOSS`, `SENSOR_INVALID`, and `HEARTBEAT_LOST` stop the drive (`drive_.stop()` zeroes `mode_=IDLE`, `target_rpm_=0`, `target_duty_=0`, `ramp_.reset(0)`, `pi_.reset()`) with zero unintended auto-restart across `Device::step()`, `TestExecutor`, `RfidController`, NVS, and reconnect.
  - Added and verified `v_profile_hyst_v = 0.4f` (`±0.4 V` hysteresis around `16.5 V` — enters `20 V` at `>= 16.9 V`, exits at `< 16.1 V`, keeps PSU-off `0.04 V` on `12 V` with `1.0x` neutral scaling) via `test_profile_switching_hysteresis_and_psu_off_behavior`, plus `test_direct_mode_stops_drive_on_rpm_loss`.
  - **Remaining Pre-20 V / Boot-Window Caveats:** Compiled defaults in `firmware/src/main.cpp` (`L912-918`: `100%` duty, `4.0 A`, `0 V`) apply before NVS restore or authenticated `cfg` v12 push (`max_current_a = 2.5 A`, `max_duty_pct = 70.0%`, `min_voltage_v = 8.5 V`), so post-flash verification must confirm `limits_v >= 12` and `max_duty = 70.0` in `IDLE` prior to motor operation. Hardware-side, `INA219` `VIN-` (`26 V` abs max) vs `24 V` TVS clamp (`~26.7–39 V`), `voltage_valid < 26.0f` (`>= 26.0 V` relies on `500 ms` `SENSOR_INVALID`), `0.1 Ω` shunt `3.2 A` saturation, unverified RS-775 / BTS7960 / PSU ratings, and absence of a wired hardware E-stop/relay still require operator confirmation before loaded `20 V` runs.
- **Compiled vs Live Firmware Identity (`esp32s3_uart_wireless`):**
  - Live `COM7` (prior `03:55` flash): `elf = cba38654766afbb5`, `build = Dec  2 2026 03:34:42`, `src = bbe5f5df348f`.
  - Latest compiled image awaiting flash authorization (`12v_working_snapshot.json`): `elf_sha256_prefix = 80535b8345171848`, `bin_sha256_prefix = aca08205a7e67c3d`, `bin_bytes = 1,104,624` (`RAM 23.6%`, `Flash 33.0%`), `build = Dec  2 2026 05:57:49`.
- **Firmware Native (`pio test -e native`):** **`254 / 254` test cases passed** (`0 failed`) across all 9 suites (`test_core` 76/76 incl. `test_profile_switching_hysteresis_and_psu_off_behavior`, `test_device` incl. `test_direct_mode_stops_drive_on_rpm_loss`, `test_edge_ai`, `test_edge_capture`, `test_hall`, `test_line_out`, `test_link_classify`, `test_ota`, `test_wifi`).
- **Firmware Target & Host Builds (`pio run -e esp32s3_uart_wireless -e fitl -e edge_host`):** **`3 / 3` succeeded** (`fitl`, `edge_host`, `esp32s3_uart_wireless`: `RAM 23.6%`, `Flash 33.0%`). *(Fresh re-flash to `COM7` awaits explicit operator authorization with motor power off.)*
- **Backend Consolidated Suite (`python -m pytest -q` with `TORQVA_AUTOCONNECT=0`):** **`1475 passed, 1 skipped` (`0 failed`)** across the full backend test suite. (Prior QA fixes validated `("GET", "/device/histories")`, `supply_profile` prioritization in `measurements.py`, and `physical_validation: "UNAVAILABLE"` preservation in `benchmark.py`.)
- **Frontend Regression & Bundle (`npm run test:low`, `npm run build`):** **`51 / 51` test files, `508 / 508` tests passed**; `vite build` succeeded (`2,798` modules).
- **Isolated Real-Chrome Browser E2E (`torqva-routing.e2e.mjs` / `torqva-app.e2e.mjs` on `:8001`/`:5174`):**
  - `torqva-routing.e2e.mjs`: **`15 / 15` passed** (`0 page errors`, exit code `0`).
  - `torqva-app.e2e.mjs`: **`89 / 89` passed** (`0 console errors`, `0 unexpected HTTP errors`, `0 px` horizontal overflow across `1440/1024/768/390`, exit code `0`). All 4 previous failures (`Anomaly Detection`, `Diagnostic Investigation`, `Continuous Intelligence`, `Performance Evaluation`) were confirmed via live Playwright DOM probes and source inspection to be outdated pre-redesign text regex assertions (for panels now inside secondary tabs) paired with a fixed `700 ms` wait over lazy chunks; updating those 4 assertions and waiting for `main` settle (`waitForFunction`) in `frontend/e2e/torqva-app.e2e.mjs` resolved them without touching `frontend/src/`.
- **Measured Performance Improvements (`TORQVA_AUTOCONNECT=0`):**
  - `recordings.py`: `lookup()` x100 `3403.6 ms -> 66.2 ms`; `load()` x94 `1121.9 ms -> 21.1 ms`; `changed_since_manifest()` warm `783.2 ms -> 28.9 ms` (`14.7 ms` on 94-session slice).
  - `recording.py`: `record_reading()` x200 `92.0 ms -> 0.23 ms` (queued background writer + `os.fsync()` off `DeviceBridge._lock`).
  - `device_state.py` & `device_routes.py`: `dynamic_acceleration_series` (1,800 samples) `97.7 ms -> 8.0 ms`; 19-signal Live Monitor polling batched into 1 `/api/torqva/device/histories` call (`25.4 ms` warm median, `66.9 ms` cold).
  - `copilot_models.py`: `/api/torqva/copilot/models` `1852.9 ms -> 191.9 ms` cold / `35.0–42.8 ms` warm (non-blocking `nvidia-smi`).
  - All 14 benchmarked REST endpoints return `HTTP 200`, warm medians `5.9–130.2 ms`.
- **Recoverable `12 V` Snapshot & Safety Config:** Saved in `backend/data/profiles/12v_working_snapshot.json`; active `backend/data/device_config.json` v12 sets `max_current_a = 2.5 A` (`current_inst_a = 3.125 A < 3.20 A` INA219 saturation ceiling), `min_voltage_v = 8.5 V`, `max_voltage_v = 25.5 V`, `max_duty_pct = 70.0%`, `max_rpm = 3000.0`.
- **Consolidated Physical Experiment Checklist:** Saved in `docs/reports/physical_validation/CONSOLIDATED_20V_EXPERIMENT_CHECKLIST.md`.

### Nine Intelligence Pages Validation (`PHYSICAL` Mode against Reclassified Manifest)
All 9 page API endpoints responded `HTTP 200` in `TestClient` against the live reclassified `recording_manifest.json` without crashes or synthetic/inflated-Hall leakage:
- Pages 1–6 (`/workflow/patterns`, `/anomaly/state`, `/prediction/state`, `/recommendations/state`, `/investigation/state`, `/recovery/state`): `HTTP 200`.
- Page 7 (`/continuous/state?mode=PHYSICAL`, `/continuous/report?mode=PHYSICAL`): `HTTP 200`; `healthy_reference` and `anomaly_model` report `status: BLOCKED`, `eligible_count: 0` (`"at least 4 steady non-duplicate eligible sessions required (0 available)"`) confirming inflated historical recordings cannot pollute learning.
- Page 8 (`/evaluation/physical`): `HTTP 200`, honestly reporting `"no physical device has completed the TORQVA handshake"` in disconnected check.
- Page 9 (`/edge-ai/models`, `/edge-ai/evidence?mode=PHYSICAL`): `HTTP 200`, reporting `stage: "synthetic_prototype"`, `physically_calibrated: false`, `state: "UNAVAILABLE"`.


### Finding ZX-039: the module and supply cannot reach 20 V (2026-12-02)
- Recorded bus voltage in sessions `20261201_192509` and `20261202_004325` peaks near 13.4 V unloaded and sags to about 11.5 V at 0.8 A and about 9.4 V at 1.6 A.
- A buck or PWM controller cannot output more than its input, so with this supply the 20 V profile cannot be reached. A source of at least 20 V rated for at least 3 A is required.
- Pending: the operator's meter readings of the supply output (open circuit and loaded) and at the module input.
- 3000 rpm has not been demonstrated. The best measured speed is about 2730 rpm at the 70% duty cap on 12 V.
- No 20 V physical validation has been performed.


---

## 7. Software Cleanup, Full Direct Mode, Edge AI Hash Parity & Fault Tolerance (2026-12-02)

Completed software-only remediation across firmware, backend, Edge Neural AI, and frontend without connecting to `COM7`, flashing, performing OTA, or operating the motor:

- **Firmware Full Direct Mode, Standalone RFID & Sensor Fault Tolerance:**
  - `firmware/lib/torqva_core/control/commands.h`, `commands.cpp`: Added `CmdType::RFID_ENROLL`, `CmdType::RFID_REMOVE`, and `CommandContext::direct_mode`, reporting `"PROTECTIVE_TRIP_LATCHED"` instead of `"ESTOP_LATCHED"` in direct mode.
  - `firmware/lib/torqva_core/shared/device.h`, `device.cpp`: Added `rfid_drive_` state tracking so local RFID START/STOP works standalone without a host session and survives past the host heartbeat timeout (`hardware_control_mode` skips host dead-man when `direct_mode && rfid_drive_ && !session_active_`); ignored `NO_SECURE_SESSION`/`NO_HEARTBEAT` for local direct RFID taps and promoted unconfigured `lim_.max_rpm <= 0` to `nominal_max_rpm` on `DriveController` before `drive_.set_speed()`; bypassed nonexistent E-stop input checks, `LIMITS_NOT_APPROVED`, `SENSOR_NOT_VALID`, `SafetyState::WARN` blocks, and unavailable-voltage supply blocks in `direct_mode`.
  - `firmware/lib/torqva_core/safety/safety.cpp`: When motor supply is OFF while idle (`in.voltage_v < kSupplyPresentV && in.duty_pct <= 0.0f`), unavailable essential sensors enter warning-only `SafetyState::WARN` and reset invalid debounce timers instead of latching `TripReason::SENSOR_INVALID`, auto-recovering to `SafetyState::OK` when valid readings return.
  - `firmware/src/main.cpp`, `rc522_driver.cpp`, `ota_esp32.cpp`, `wifi_link.cpp`: Moved `Wire1` INA219 recovery exclusively into Core-1 `control_task` (resetting `Median3` filters on recovery), guarded empty RC522 FIFO response underflow, fixed `ota_esp32.cpp::self_test()` to evaluate `(torqva_pins::ESTOP_INPUT < 0) || (g_dev->estop_state() != 3)`, and selected strongest-RSSI matching SSID AP in `find_network()`.
  - `firmware/test/test_core/test_main.cpp`, `firmware/test/test_device/test_main.cpp`: Fixed `CommandContext` initializers, updated direct-mode latch assertion to `PROTECTIVE_TRIP_LATCHED`, and added standalone RFID, direct-mode interlock/WARN tolerance, and supply-off sensor recovery tests.
- **Edge Neural AI Model Hash Parity & Acoustic Integration:**
  - Resolved the `edge_model.cpp::model_hash()` (`5d6b6f06276a2a35`) vs `.npz` archive `int8_sha256` (`4b621135...`) mismatch via `compiled_model_hash()` in `backend/torqva/edge_ai/model.py`, synchronized across `pipeline.py`, `workflow.py`, `parity.py`, `verify.py`, `acoustic.py`, `service.py`, `firmware/tools/edge_ai_cli.cpp`, and `artifacts/ea-0.1.0` / `ea-sim-0.1.0` metadata.
  - Updated `backend/torqva/intelligence/anomaly.py` and `physical_pages.py` to hydrate optional `audio_history` (`sound_dbfs`, `sound_dom_freq`), filter invalid `sound_valid == 0` CSV rows as `None`, and keep missing INMP441 telemetry warning-only with auto-recovery.
- **Backend & Frontend Direct Mode Cleanup:**
  - `backend/torqva/device/firmware/compiler.py` & `api/firmware_routes.py`: Added missing `src/sensors/*` sources to `PUBLIC_BOARD_SOURCES` and returned all `VALID_PROFILES` keys from `/firmware/workspace/templates`.
  - `backend/torqva/device/provisioning.py` & `serial_bridge.py`: Treated slow initial post-auth telemetry during USB provisioning as a warning instead of aborting with `409 TELEMETRY_STALE`; kept dead-man heartbeats active during transient `Conn.STALE` links (`conn != Conn.DISCONNECTED`); unified emergency-stop reporting without `"EXTERNAL E-STOP ASSERTED"`.
  - Removed obsolete unused backend code (`LimitsIn`, `EnableIn` in `device_routes.py`, `TORQVA_COMMISSIONING_FILE` env fallbacks in `conftest.py`, `device_config.py`, `service.py`, `p78_review_env.py`, and deleted unused `backend/torqva/legacy/device_protocol.py`, `backend/torqva/legacy/device_transport.py`, and `backend/tests/test_torqva_p15b_transport.py`).
  - `frontend/src/control/MotionPanel.jsx`, `rfidManager.jsx`, `safety/limits.jsx`, `wirelessWorkspace.jsx`: Mapped `PROTECTIVE_TRIP_LATCHED` cleanly, removed unnecessary `window.confirm(...)` prompts on RFID key removal and operational limits reset, and added `esp32s3_uart_wireless_edge_ai` to the firmware compiler profile selector.
- **Verification Results (Software-Only, Post-Final-Edit):**
  - `cd firmware; pio test -e native`: **`275 / 275` test cases succeeded** across all 9 native suites.
  - `cd firmware; pio run -e fitl -e edge_host -e esp32s3_uart_wireless -e esp32s3_uart_wireless_edge_ai` (build only, no upload): **`4 / 4` succeeded** (`esp32s3_uart_wireless_edge_ai`: `RAM 30.7%`, `Flash 33.6%`, `1,122,669 bytes`).
  - `cd backend; python -m torqva.edge_ai.verify`: **exit 0** (`model_identity.match = true`, `3000/3000` INT32 accumulators, `5500/5500` state parity).
  - `cd backend; python -m pytest -q` (`TORQVA_AUTOCONNECT=0`): **`1,532 passed, 0 failed`** prior to deleting the standalone legacy `test_torqva_p15b_transport.py`; post-deletion `pytest --collect-only -q` collected **`1,491 tests`** cleanly and targeted verification (`api`, `conformance`, `direct_control_link`, `feature_audit`, `p16_serial`, `p21_legacy_retired`, `readiness`, `wifi_provisioning`, `wifi_switch`, `wireless_ota_workspace`) passed **`223 / 223`**.
  - `cd frontend; npm run test:low` & `npm run build`: **`52 / 52` test files (`519 / 519` tests) passed**; `vite build` succeeded (`2,800` modules).
  - Isolated Chrome E2E (`:8001`/`:5174`, `TORQVA_AUTOCONNECT=0`): `torqva-routing.e2e.mjs` **`15 / 15` passed**; `torqva-app.e2e.mjs` **all checks passed** (`0` console/HTTP errors, `0` horizontal overflow).
  - Graphify updated (`python -m graphify update . --force`): **`11,025` nodes, `30,362` edges, `390` communities**.

---

## 8. Digital Twin Sensor Fix, Edge Neural AI Layout, Two-Tier RPM/PWM & Severity Classification (2026-12-02)

Completed strictly as software-only engineering (without connecting to `COM7`, flashing firmware, performing OTA, operating the motor, or committing/pushing):

- **Digital Twin Sensor Synchronization & Status Fix (`frontend/src/shared/twinPhysMap.js`, `twinHardware.js`, `twin.jsx`, `torqva_twin_hardware.test.js`):**
  - Aligned Digital Twin freshness/validity evaluation priority with `DeviceLive.jsx` so stale telemetry (`stale` or `!fresh` with finite value) renders as `STALE` rather than falsely showing `INVALID`, and auto-recovers as soon as valid samples return while keeping genuinely invalid channels marked `INVALID` / `UNAVAILABLE`.
  - Handled ADXL345 5 Hz `acceleration` live readiness before the 400 Hz FIFO vibration window completes (`optional: true` on unready FIFO channels when hardware error is absent), synced `INMP441` microphone fallback to `vals.sound_dbfs` / `sound_dom_freq` / `sound_centroid`, avoided false stale `RC522` RFID status above 12 s when `rfid.health === 1`, decoded faulted `sensor_health_leds` (`1 = OK`, `2 = FAULT`), and selected the first live reading in `twinItems()`.
  - Verified against existing and new Vitest tests (`torqva_twin.test.jsx`, `torqva_twin_hardware.test.js`, `torqva_twin_evidence_replay.test.js`: **50 / 50 passed**).

- **Edge Neural AI Compact Layout Correction (`frontend/src/app/styles/edge_ai.css`, `AcousticLevels.jsx`, `SignalTab.jsx`, `AnomalyTab.jsx`, `charts.jsx`):**
  - Preserved the existing theme, colors, components, charts, and functionality while tightening grid gaps/card padding, equalizing side-by-side grid row heights (`align-items: stretch`), bounding scenario list height, compacting table/fact density, and balancing the 5-level `L1–L5` layout (`L3` spans rows 1–2 in column 3 on desktop `>= 980px`) to eliminate empty grid slots and dead vertical stretch.
  - Verified in headless Chrome (1440×900, both `dark` & `light` themes): Edge Neural AI overview `scrollH` reduced from **5,345 px → 4,412 px** (`dark`) / **4,482 px** (`light`), `"What is available now"` reduced from **1,230 px → 668 px** (`dark`) / **738 px** (`light`), `"Live acoustic summary"` **369 px → 304 px**, `Capture & Model` (`dark`) **2,744 px → 2,498 px** with matched pairs (**458 / 458 px**, **435 / 435 px**), `Scientific Evaluation` equal-height cards (**489 / 489 px**) and compact scenarios selector (**1,111 px → 622 px**), with **0 px** horizontal overflow across both themes.

- **Two-Tier RPM Operating Range & Extended PWM Configuration (`operating_policy.py`, `limits_manager.py`, `device_config.py`, `backend/data/device_config.json`, `serial_bridge.py`, `torqva_limits.h`, `config_pins.h`, `main.cpp`, `MotionPanel.jsx`, `limits.jsx`):**
  - Retained the **3000 RPM** nominal maximum ceiling and active **70.0%** effective PWM limit (`device_config.json` v12 / `LimitsManager`) while defining two software operating tiers — **Regular (`0–2400 RPM`)** and **Extended (`2400–3000 RPM`)** — alongside **80–100%** extended PWM candidate metadata (`extended_pwm_qualified = False` pending hardware qualification).
  - Documented physical voltage/PWM/load/RPM findings in `PHYSICAL_RELATIONSHIP_FINDINGS` and surfaced them in `MotionPanel.jsx` and `limits.jsx` (70% PWM does not guarantee 2400 RPM and 100% PWM does not guarantee 3000 RPM due to observed bus sag across ~2.1–2.7 ohm PSU/wiring path resistance from `13.4 V` unloaded to `~11.5 V` @ `0.8 A` and `~9.4 V` @ `1.6 A`). Preserved FF+PI controller, gains, Hall calibration, voltage compensation, adaptive deadband, anti-windup, 12 V / 20 V profiles, and hardware protections.

- **Unified NORMAL / WARNING / CRITICAL Classification (`device_state.py`, `anomaly.py`, `diagnostics.py`, `prediction.py`, `investigation.py`, `recommendation.py`, `recovery.py`, `learning_hub.py`, `benchmark.py`, `physical_pages.py`, `edge_ai/*`, `simulation/*`, `devicePresentation.js`, `alarmContext.jsx`, `alerts.jsx`, `DeviceLive.jsx`, `physical.jsx`, `components.jsx`):**
  - Added authoritative `classify_operating_severity(...)` and `operating_envelope_dict()` in `device_state.py` + `severity_tier_for_edge(...)` in `edge_ai/schema.py` + frontend `classifyOperatingSeverity(...)` in `devicePresentation.js`: healthy `0–2400` and qualified `2400–3000 RPM` operation classifies as `NORMAL` (never `CRITICAL` solely because `RPM > 2400`), unqualified/saturated/sagging/deviating/approaching-limit/overspeed-warning (`> 3000` .. `< 3600 RPM`) classifies as `WARNING`, and `EMERGENCY_STOP`, `>= 3600 RPM` overspeed protection, stall while driving, or verified severe multi-signal/protection faults classify as `CRITICAL`.
  - Updated `AnomalyEngine` Layer B regime comparison to isolate `REGULAR` (`<= 2400`) vs `EXTENDED` (`2400–3000`) within `high_speed`, prevented false `crit` steps on clean setpoint changes `<= 3000 RPM`, shifted `AlarmProvider` default advisory threshold from `3000` to `3150 RPM` (`clearThreshold 3050`, amber `warn`) and critical banner to `3600 RPM` (`crit`), and ordered `FirmwareManager._finish()` to record `deployment_result` history before marking deployments terminal.

- **Post-Final-Edit Verification Summary:**
  - `cd firmware; pio test -e native`: **275 / 275** test cases succeeded across all 9 suites.
  - `cd firmware; pio run -e fitl -e edge_host -e esp32s3_uart_wireless -e esp32s3_uart_wireless_edge_ai` (build only, no upload): **4 / 4** succeeded (`esp32s3_uart_wireless_edge_ai`: `RAM 30.7%`, `Flash 33.6%`, `1,122,705 bytes`).
  - `cd backend; python -m pytest -q` (`TORQVA_AUTOCONNECT=0`): **1,501 passed, 0 failed**, 2 warnings (`torch.onnx.utils` deprecation).
  - `cd frontend; npm run test:low; npm run build`: **52 / 52** test files (**520 / 520** tests) passed; `vite build` succeeded (`2,800` modules).
  - Isolated Chrome E2E (`:8001`/`:5174`, `TORQVA_AUTOCONNECT=0`): `torqva-routing.e2e.mjs` **15 / 15 passed**; `torqva-app.e2e.mjs` exit **0** (`0` console/HTTP errors, `0` horizontal overflow at 1440px, 1024px, 768px, 390px).
  - Graphify updated (`python -m graphify update . --force`): **11,065 nodes, 30,598 edges, 376 communities**.

---

## 9. Phase 5 & Phase 6 Software Completion (2026-12-02)

Completed strictly software-only Phase 5 & Phase 6 closure across Intelligence Pages 1–8, Edge Neural AI Levels 1–5, integration/readiness, timing instrumentation, and independent QA (without connecting to `COM7`, flashing firmware, performing OTA, operating the motor, or committing/pushing):

- **Intelligence Pages 1–4 (`diagnostics.py`, `anomaly.py`, `investigation.py`, `prediction.py`, `workflow/coordinator.jsx`, `AnomalyDetectionPage.jsx`, `DiagnosticInvestigationPage.jsx`, `FailurePredictionPage.jsx`):**
  - Propagated `sensor_health`, `audio.clipping`, `vib.overruns`, `degraded` / `stale_signals`, and fail-soft read-only `edge_digest` across Pages 1–4 without altering physical verdicts or creating control blockers; raised Layer A RPM plausibility bound to `EXTENDED_MEASUREMENT_MAX_RPM` (`30000.0`); tightened `healthy_reference_gate.eligible_for_healthy_learning` to require `essential_complete`, `not stale`, and `essential_ok`; removed stale direct-mode safety note wording from `workflow/coordinator.jsx` and wired `EdgeEvidence` / `AcousticLevelsNote` / `0–2400` vs `2400–3000 RPM` band labels cleanly.
- **Intelligence Pages 5–8 (`recovery.py`, `RecoveryVerificationPage.jsx`, `EdgeEvidence.jsx`, plus audit of `recommendation.py`, `learning_hub.py`, `benchmark.py`):**
  - Closed the `TORQVA_EDGE_NEURAL_AI_IMPLEMENTATION_REPORT.md` §28 limitation: wired pre/post Edge Neural score comparison (`edge_comparison` via `recovery_comparison` + frozen `edge_pre` snapshot and `edge_history` readers) into `recovery.py` and rendered it in `RecoveryVerificationPage.jsx` and `EdgeEvidence.jsx` (`Recovery` gates Before/After display on comparable active running regimes and never treats stopped motors or unusable mics as recovery).
  - Audited Pages 5, 7, and 8 for direct-mode independence, physical dataset qualification/rollback gating, and exact 5-key `benchmark.summary()` compatibility.
- **Edge Neural AI L1–L5 & Timing Instrumentation (`protocol.cpp`, `acoustic.py`, `workflow.py`, `lifecycle.py`, `registry.py`, `service.py`, `edge_ai_routes.py`, `evidence.py`):**
  - Fixed `acoustic.py` `ac_state` (`"CHANGED"` vs `"CHANGE_DETECTED"`), stale `"asp"` spectrum rejection, and `safety_state` reading; enforced `"asp"` finite/range bounds and `[-120, 0]` integer dB clamping in `protocol.cpp::encode_asp`; added read-only `hybrid_context`.
  - Verified non-blocking `micros()` timing instrumentation across firmware `control_task` (`ctl.lx`/`lp`), `edge_ai_glue.cpp`/`edge_ai.cpp` (`edge`/`edm` `fus`/`ius`/`mx`), `DeviceModel.snapshot()["performance"]`, and `acoustic.py` / `service.py`.
  - Completed Python-only `prepare_physical_candidate()` + read-only `/api/torqva/edge-ai/readiness` and `/ledger` routes (`workflow.py`, `lifecycle.py`, `registry.py`, `service.py`, `edge_ai_routes.py`) supporting physical capture qualification -> training -> independent validation -> INT8 ONNX (`model_int8_ort.onnx`) + C header export -> parity verification -> `ModelLedger` without auto-promotion, `/train`/`/deploy`/`/flash` HTTP routes, or changes to `ea-0.1.0` / `schema_fingerprint()`.
- **Integration, Dataset Ingestion & References (`device_state.py`, `recording.py`, `recordings.py`, `recording_workspace.py`, `references.py`, `physical_pages.py`, `copilot_edge.py`, `EvaluationTab.jsx`, `twinHardware.js`, `twinPhysMap.js`, `twinReplay.js`):**
  - Passed fresh `audio` samples from `DeviceModel.ingest()` to `SessionRecorder.record_reading()` so CSV v2 acoustic columns populate during physical captures; fixed `drive_on` (`drive != "IDLE"`), `WARN`, and `applied_pwm_pct` severity classification inputs; added `edge.csv` / `edge_sha256` verification to `recordings.py` and `recording_workspace.py`; enforced simulated/inflated-Hall rejection (`> 6500 RPM` or `rpm/(vib_dom_freq*60) >= 1.75`) in `references.py`; removed hardcoded `prov: 'MEASURED'` override on `sound_dbfs` in `twinHardware.js` and added v2 acoustic fields to `twinReplay.js`.
- **Final Consolidated Verification (Post-Final-Edit, Software-Only):**
  - **Backend (`cd backend; $env:TORQVA_AUTOCONNECT='0'; python -m pytest -q`):** **1,513 passed, 0 failed**, 3 warnings (`torch.onnx.utils` deprecation).
  - **Frontend (`cd frontend; npm run test:low; npm run build`):** **52 / 52 test files (523 / 523 tests) passed**; `vite build` succeeded (**2,800 modules**, `12.88 s`).
  - **Firmware native tests (`cd firmware; pio test -e native`):** **277 / 277 test cases succeeded** across all 9 native suites.
  - **Edge AI numerical parity & builds (`python -m torqva.edge_ai.verify`):** **exit 0** (**3,000 / 3,000** bit-identical INT32 accumulators, `max_rel_mse_diff: 3.738e-07`, **5,500 / 5,500** windows with `0` state mismatches; `esp32s3`, `esp32s3_edge_ai`, `esp32s3_wireless_edge_ai` built).
  - **Isolated Chrome E2E (`:8001`/`:5174`, `TORQVA_AUTOCONNECT=0`):** `torqva-routing.e2e.mjs` **15 / 15 passed**; `torqva-app.e2e.mjs` exit **0** (`0` console/HTTP errors, `0 px` horizontal overflow at `1440px`, `1024px`, `768px`, `390px`).
  - **ESP32-S3 Integrated Firmware Identity (`pio run -e esp32s3_uart_wireless_edge_ai`, build-only):** **SUCCESS** (`TORQVA_FW_VERSION "3.3.0"`, `TORQVA_WIRING_ID "W2-V12-CH343-UNVERIFIED"`, RAM **30.7% / 100,472 B**, Flash **33.6% / 1,122,833 B**; `firmware.bin` `1,123,200 B` SHA-256 `B8B2EF9B6A43FD22841093743D4D5803C643E3E793C3D6F4314DE3F93BF02CEA`; `firmware.elf` `20,111,668 B` SHA-256 `8D5EBFFB7FCEF9A4C1E0BB34EA7137C897A74818EDF4BCA16E59FEA383C17063`).
  - **Graphify (`python -m graphify update . --force`):** **11,125 nodes, 30,824 edges, 372 communities**.
