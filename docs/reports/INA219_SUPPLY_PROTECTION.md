# INA219 bus-voltage rating and motor-supply protection

Status: **software limits aligned; independent hardware protection NOT yet established. Do not run the motor from a 24 V supply until the bench checks below pass.**

## What the parts allow
- The INA219 measures bus voltage on its VIN− pin. Its analog inputs are rated **26 V absolute maximum** (TI datasheet; the "32 V" calibration/range setting in the code is only the measurement scale and gives no extra survival margin). The firmware calls `setCalibration_32V_2A()`; that does not raise the pin rating.
- The motor supply envelope documented for the rig is 12–24 V (a 9.0–26.5 V window was configured). A nominal 24 V supply already sits within about 2 V of the rating before any inductive spike or no-load rise.

## What was inconsistent and is now corrected (software)
| Place | Before | Now |
|---|---|---|
| Firmware boot default `volt_max_v` | 26.5 V (above the part's 26 V) | **25.5 V** |
| Reading plausibility (`voltage_valid`) | < 27 V | **< 26 V** (above the rating the reading is refused, which trips the sensor-loss protection, instead of being trusted) |
| Backend commissioned limit / absolute cap | 25.5 V / 26.0 V | unchanged (already consistent) |
| Firmware runtime-config cap | 26.0 V | unchanged |
The 0.5 V trip margin covers the INA219's bus-voltage gain/offset error (about 0.5 %, ≈ 0.13 V at 25 V) and one LSB (4 mV). **This is a software trip evaluated at the control-loop rate. It does not protect the INA219 from spikes shorter than the loop (10 ms), from a supply that is simply above 26 V, or from a wiring fault. It is not hardware protection.**

## Engineering conclusion
1. A TVS across the supply cannot make a 24 V rail safe for a 26 V-rated input: a 24 V-class TVS (for example standoff 24 V, breakdown ≈ 26.7–29.5 V, clamping ≈ 39 V at full pulse current) clamps above 26 V, so the INA219 pin would still see more than its rating during a clamped pulse.
2. Therefore one of these is required before powering from 24 V (in order of preference): (a) replace the monitor with a part whose input rating clears the supply with margin (for example an INA226-class device, 36 V bus range / higher absolute maximum) and keep the code path equivalent; (b) run the motor from a supply of **18 V or less** (and keep the TVS standoff ≥ supply maximum, clamp below the monitor rating); (c) feed the INA219 VIN− through a resistor divider/clamp network that keeps its pin below 26 V and scale the reading in firmware (this changes the measurement path and needs recalibration).
3. Independent of the choice, a hardware overvoltage cut-out for the motor supply (supply-side crowbar/OVP or a PSU with a lower current-limit and OVP set at ≤ 25 V) is the only real protection against a supply fault; the firmware cannot supply that.

## Bench verification required (not done; no powered test was run)
- Measure the actual supply: open-circuit voltage, loaded voltage and its maximum with the motor at rest and at the highest allowed duty (70 %).
- Capture the bus at the INA219 pins with a scope (≥ 100 MHz, single-shot, 1 µs–1 s) during START, STOP, direction-less coast-down and a stall: record the peak. Pass criterion: peak < 24 V at the pin with the chosen protection, or the monitor replaced.
- Verify the OVP/crowbar trips at its set point with a bench supply and no motor.
- Verify the firmware over-voltage trip (25.5 V) by raising a bench supply into the INA219 module with the driver disabled; confirm the reported trip reason and that outputs go off.
- Record the results in this file.

## Not changed
No independent firmware protection was removed or relaxed. Control limits for current (3.2 A), temperature, duty (70 %) and speed (3000 rpm) are unchanged.
