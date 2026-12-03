# Consolidated Physical Experiment & 20 V Commissioning Checklist

> **Standing Safety Rule:** Never start motor, change speed, or flash firmware automatically. One process owns `COM7` at a time. Restart the live backend before collecting physical runs so it loads all new performance, saturation telemetry, and `12 V` / `20 V` profile-awareness changes.

---

## Pre-Flight Hardware & Protection Gate (Before Powering `20 V`)

1. **Firmware Flash Authorization (`esp32s3_uart_wireless` on `COM7`):**
   - Motor supply OFF (`V < 1.0 V`, `drive = IDLE`). Flash updated firmware containing: `lim.rpm_loss_duty_pct = 15.0f` (`RPM_LOSS` re-enabled), `non_latching_direct` stopping on `HEARTBEAT_LOST` / `SENSOR_INVALID` / `VOLTAGE_LOW`, `Wire1.setClock(400000)` + `10 ms` I2C timeout, `g_periods[5]` Hall median ring + `erratic_chatter >= 3`, `0.4%` proportional deadband (`[3, 12]` RPM), voltage-scaled gains (`gain_scale_by_voltage = true`), and additive `cfgx` (`ff20`, `vprof`).
   - Post-flash idle verification (`V < 1.0 V`, `drive = IDLE`): confirm `device_build` (`cfgx`) reports matching build/ELF hash, `max_duty_pct = 70.0`, `max_current_a = 2.5` (`device_config.json` v12 -> instant trip `3.125 A < 3.20 A` INA219 ceiling), `min_voltage_v = 8.5`, `max_voltage_v = 25.5`, valid DS18B20/ADXL345/INMP441/Hall sensor availability, and `vprof = 12` at rest (`20` when `V >= 16.5 V`).
2. **20 V Hardware Compatibility Checklist (Operator Confirmation Required):**
   - [ ] Verify RS-775 motor nameplate (rated voltage, no-load/rated RPM, stall current) and BTS7960 module thermal sinking/current margin.
   - [ ] Verify PSU current limit capacity for startup/load transients and wiring/connector ampacity.
   - [ ] Install/verify bulk DC-link capacitance (`>= 470 uF / 35 V` low-ESR across `B+/GND`) and oscilloscope-check switching/braking bus transients at `20 V` so peak rail stays strictly `< 24.0 V` (protects INA219 `26 V` absolute maximum; note `24 V` TVS clamps `~26.7–39 V` > `26 V`).
   - [ ] Note stock `0.1 Ω` INA219 shunt saturates at **`3.20 A`** (`device_config.json` v12 sets `max_current_a = 2.5 A`, `current_inst_a = 3.125 A`). Do not run loaded accelerations exceeding `2.5 A` without upgrading to a verified `0.05 Ω >= 1 W` shunt (`6.4 A`).
   - [ ] Confirm independent optical/contact handheld tachometer is ready alongside ADXL345 (`vib_dom_freq * 60`).

---

## Pre-Step: Supply Verification and Minimum Dataset (ZX-039)

Recorded bus peaks of about 13.4 V (sagging to about 11.5 V at 0.8 A and 9.4 V at 1.6 A) show the present supply cannot reach 20 V. Do not attempt 20 V until these are settled.

1. **Supply measurements (meter):** open-circuit and loaded output voltage at the supply, and at the module input terminals, at about 0.8 A and 1.6 A.
2. **INA219 position:** confirm whether it measures the module input or the motor side, and record it.
3. **Ratings:** a source of at least 20 V and at least 3 A; confirm motor, module and wiring ratings.
4. **Surge protection:** bulk capacitance and transient protection across the DC link before any 20 V power-up.

**Minimum dataset to collect first (12 V):**
- Setpoints 1000, 1500, 2000 and 2500 rpm.
- At least 4 separate finalized single-setpoint sessions per setpoint.
- Each at least 120 s, at least 80% driven rows, rpm CV at most 5% (reference) or 8% (learning), and at least 95% valid rpm, current, voltage and housing.
- Recording must start after the authenticated session is active.
- Raw acoustic capture through `/edge-ai/capture` once the edge_ai firmware is flashed (not yet flashed).

---

## Consolidated Recording Matrix (Single Pass — Zero Redundant Runs)

**Common Recording Rules (Apply to Every Session Below):**
- Use `PHYSICAL` mode live recording (`VERIFIED_PHYSICAL` provenance).
- Bring motor to steady target speed **before** or within first `<= 10%` of recording (`>= 75–90 s` per steady file at ~1 Hz -> satisfies `min_rows_per_session = 60`, `min_duration_s = 30.0`, `min_driven_fraction = 0.80`, `min_valid_fraction = 0.95`, and `max_rpm_cv_pct <= 8.0`).
- Record tachometer spot-read + steady RPM / V / I / Duty / Temp / `rr` vs `rf` / `ff` / `ki` / `pwm_saturated`.
- Arm Edge AI raw audio capture concurrently (`windows = 120`, `every = 2`, fits in `~60–90 s`, inside `300 s` device cap).

### Block 1 — `12 V` Rollback Check & Scientific `Baseline PI` vs `FF+PI` A/B (`4–5` runs)
| Run | Supply | Controller | Steady Setpoint | Duration | Purpose / Pass Gate |
|---:|---|---|---|---|---|
| 1.1 | `12 V` | `Baseline PI` (`ff=0`) | `1200 RPM` | 90 s | `12 V` low-speed Baseline PI steady comparison + transient step capture |
| 1.2 | `12 V` | `Baseline PI` (`ff=0`) | `1500 RPM` | 90 s | `12 V` mid-speed Baseline PI steady comparison |
| 1.3 | `12 V` | `FF+PI` (`12 V` preserved) | `1200 RPM` | 90 s | Confirm `g_periods[5]` + `erratic_chatter >= 3` + `0.4%` deadband eliminates `1200 RPM` dropouts & holds within `±12 RPM` (`±24 RPM` max); Edge AI Bin 1 |
| 1.4 | `12 V` | `FF+PI` (`12 V` preserved) | `1500 RPM` | 90 s | Paired A/B improvement vs Run 1.2 + Edge AI Bin 2 |
| 1.5 *(opt)* | `12 V` | `FF+PI` | `2400 → 3000 RPM` step | 45 s | Separate ceiling probe (keep out of Page 7 steady `CV<=8%` pool): verify `pwm_saturated` warning at `70%` cap |

### Block 2 — `20 V` Calibration Sweep & Dynamic Pages 1–9 Dataset (`8` Steady Runs + `1` Step Sweep)
| Run | Supply | Setpoint | Duration | Target Accuracy (`±1%` aim / `±2%` init) | Unlocks in Intelligence / Edge AI |
|---:|---:|---:|---:|---|---|
| 2.1 | `20 V` | `600 RPM` | 90 s | `±6` / `±12 RPM` | Edge AI Bin 0 (`150–900`), Page 7 `500–750` RPM bin + 120 raw audio windows |
| 2.2 | `20 V` | `800 RPM` | 90 s | `±8` / `±16 RPM` | Edge AI Bin 0 (`150–900`), Page 7 `750–1000` RPM bin + 120 raw audio windows |
| 2.3 | `20 V` | `1100 RPM` | 90 s | `±11` / `±22 RPM` | Edge AI Bin 1 (`900–1500`), Page 7 `1000–1250` RPM bin + 120 raw audio windows |
| 2.4 | `20 V` | `1350 RPM` | 90 s | `±13.5` / `±27 RPM` | Edge AI Bin 1 (`900–1500`), Page 7 `1250–1500` RPM bin + 120 raw audio windows |
| 2.5 | `20 V` | `1650 RPM` | 90 s | `±16.5` / `±33 RPM` | Edge AI Bin 2 (`1500–2100`), Page 7 `1500–1750` RPM bin + 120 raw audio windows |
| 2.6 | `20 V` | `1950 RPM` | 90 s | `±19.5` / `±39 RPM` | Edge AI Bin 2 (`1500–2100`), Page 7 `1750–2000` RPM bin + 120 raw audio windows |
| 2.7 | `20 V` | `2350 RPM` | 90 s | `±23.5` / `±47 RPM` | Edge AI Bin 3 (`2100–3000`), Page 7 `2250–2500` RPM bin + 120 raw audio windows |
| 2.8 | `20 V` | `2850 RPM` (or `3000`) | 90–120 s | `±30` / `±60 RPM` | Edge AI Bin 3 (`2100–3000`), Page 7 `2750–3000` RPM bin + Page 3 `60 s` live thermal/electrical residual |
| 2.9 *(sweep)* | `20 V` | `500, 1000, 1200, 1500, 2000, 2500, 3000 RPM` (20 s/step) + normal load tap | ~180 s | `500±10`, `1000±20`, `1200±24`, `1500±30`, `2000±40`, `2500±50`, `3000±60` | Validates step overshoot, settling time, smooth ramp, load disturbance rejection, tachometer agreement & `20 V` `ff_20v_table` empirical tuning; excluded automatically from steady Page 7 fit (`CV > 8%`) |

*(Note: Runs `2.1–2.8` fulfill Page 7 `healthy_reference` (`>= 4`), `anomaly_model` (`>= 4`), and `forecast_calibration` (`>= 8` + live Page 3 verification), plus `~960` Edge AI raw audio windows across all `4` speed regimes. Replicating `12–17` more `120`-window steady runs across those 4 bins reaches Edge AI's full production retraining gate of `20+` verified healthy sessions / `3,000` windows including `6` independent test sessions.)*
