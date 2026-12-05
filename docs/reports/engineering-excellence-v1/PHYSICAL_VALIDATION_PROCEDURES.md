# Physical diagnostic and acceptance procedures (prepared, not executed)

Date: 5 December 2026. Branch `cleanup/no-legacy`. **Nothing here was run on the rig.** No serial port was opened, no motor was operated, no firmware was flashed. What was done without the rig is a source reading, the existing native tests, and one host model of the Hall ring (section 2). None of the eight items is resolved by this document. Each section says what is known from source, what is not known, the measurement to take, and the pass criterion.

Ground rules for every procedure: motor supply **off** unless the step says "supervised run"; a supervised run needs the owner at the rig with a hand on the supply switch and the mechanical load as in normal use. START, STOP, speed and PWM stay direct and authorised: **none of these procedures adds an interlock, approval or blocker.** Where a procedure checks a protection, it checks one that already exists. Status words: **IN SOURCE** (read), **HOST** (a native test or model ran), **NOT VERIFIED** (needs the board).

Base facts used below, all read from source on 5 Dec 2026: firmware version `3.3.2` (`src/drivers/config_pins.h:7`); control task priority `configMAX_PRIORITIES - 2`, 6 KB stack, 10 ms period, task watchdog fed only after a complete read-decide-apply pass (`main.cpp:692-718`); heartbeat timeout 2000 ms (`torqva_limits.h:46`); `loop()` (communications) runs at normal priority on core 1 and writes at most 8 device lines per pass (`main.cpp:1104-1112`).

---

## 1. Summary table

| # | Item | What the source shows | Known on hardware | Procedure |
|---|---|---|---|---|
| 1 | R-4 Hall ring buffer | Ring and last-pulse stamp survive a stop; the first pulse after a gap pushes the **gap** as a period. Model: stale speed shown for 2 pulses, flagged unconfirmed for 3 | nothing | section 2 |
| 2 | R-5 UART blocking | UART builds write each line with a blocking `Serial.println`; 8 lines per `loop()` pass. Estimated 15 to 26 ms per line | nothing measured | section 3 |
| 3 | INA219 failed-read and stale current | `InaSampler` holds the last value for at most 2 cycles (20 ms), never calls it fresh; 3rd failure is invalid; 500 ms of invalid stops a running drive | I2C failure rate **not measured** | section 4 |
| 4 | Hall timing wraparound | `PulseAge` is host-tested across the 71.58 min wrap; the ring still aliases a gap of `2^32 us + t` into a period of `t` | nothing | section 5 |
| 5 | Firmware version advertisement | Version in `TORQVA_FW_ID` and the hello/`ota_info` frames; `wm` capability for the Wi-Fi MAC | nothing | section 6 |
| 6 | Wi-Fi protocol migration | v2 MAC, backend refuses v1 devices | nothing | `DEPLOYMENT_RUNBOOK.md` 6.4 to 6.5, repeated in section 7 as acceptance |
| 7 | Communication-loss recovery | firmware stops the drive 2 s after the last heartbeat and latches `HEARTBEAT_LOST`; START needs a live heartbeat | nothing | section 8 |
| 8 | Reliable STOP and direct manual control | STOP, HEARTBEAT and ABORT_TEST are never blocked in the firmware command gate | nothing | section 9 |

---

## 2. R-4: Hall speed ring buffer after a stop and restart

**Source (main.cpp:212-266, 282-380).** The ISR keeps `g_last_pulse_us` and a five-entry ring `g_periods[]`. Nothing clears either when the rotor stops. The first accepted pulse after a stop computes `dt0 = now - g_last_pulse_us`, which is the whole stop duration, and, because `g_last_pulse_us` is non-zero, stores it as a period. `read_rpm` takes the median of what the ring holds.

**Host model** (`evidence-targeted/r4_ring_model.cpp`, output `r4_ring_model_output.txt`): the ring logic is copied line for line from `main.cpp`; the firmware itself cannot be linked on a host. Steady 1500 RPM, stop 3 s, 30 s or 600 s, restart at 300 RPM:

| Pulse after restart | Period pushed | Median RPM shown (true 300) |
|---|---|---|
| 1 | the stop gap (3 s to 600 s) | **1500** |
| 2 | 200 ms | **1500** |
| 3 to 6 | 200 ms | 300 |

So the model shows the pre-stop speed presented as the current median for two pulses (at 300 RPM about 0.4 s; at 60 RPM about 2 s). With a clear-on-gap rule (not in the firmware) the first pulse holds no period and the second already reads 300. A gap of exactly `2^32 us + 0.5 s` is stored as 0.5 s (section 5).

**Mitigating code that exists** (`main.cpp:306-314`): an OVERSPEED trip rests only on three consistent consecutive periods (max/min at most 1.6). After the first three post-restart pulses the last three entries include the gap, so `hall_unconfirmed` is true. **What I cannot say from source:** how the filter, the RPM-loss check and the PI controller use `rpm` in the first two pulses (the zone after `pulse_recent` becomes true again). That path was not traced in this pass; it is the open question the measurement answers.

**Procedure (supervised run, owner at the rig, low target speed):**
1. Start the device with `npm run dev`; open the diagnostics/Hall view that shows `hall_per_us[3]`, `hall_acc`, `hall_rej`, `hall_age_ms`, `rpm`, `rpm_raw`, `rpm_win`, `hall_unconfirmed`. If a field is not shown in the UI, read it from the raw `status` line over the existing authenticated link; do not add a UI for this.
2. Run to about 1500 RPM, hold 10 s, STOP, wait 30 s, START to a **lower** target (about 300 RPM), record at 100 ms resolution for 10 s.
3. Repeat with waits of 3 s, 30 s and 5 min, three times each.
4. Record, per repeat: pulses until `rpm` is within 15 % of `rpm_win`; peak `rpm - rpm_win` in the first 2 s; whether any trip other than a commanded stop occurred (OVERSPEED, RPM_LOSS); the `hall_unconfirmed` sequence.

**Pass criterion:** no trip and no uncommanded drive output change attributable to the stale value; `rpm` converges to `rpm_win` within 3 pulses. **If instead** a stale value reaches the controller or a trip, the fix to evaluate (a separate engineering change, with its own native test and owner review) is to clear the ring and not push a period when the gap exceeds `HALL_TIMEOUT_MS`. That is a change to control inputs and is **not made here**.

---

## 3. R-5: UART builds can block `loop()` in the telemetry write

**Source.** For the UART builds (`esp32s3_uart*`, `ARDUINO_USB_CDC_ON_BOOT=0`) `usb_out_line` is `Serial.println(line)` (`usb_out.cpp`, the `#else` branch), `Serial` is UART0 at 115200 baud, and `usb_out_begin` does **not** set a TX buffer size. In the installed arduino-esp32 2.0.17 (`HardwareSerial.cpp:73,549`), `_txBufferSize` is 0, "it will use just UART FIFO with 128 bytes", so `uart_write_bytes` returns only after the last byte has entered the 128-byte hardware FIFO. The native-USB build is not affected: it uses the non-blocking `line_out.h` path, which is host-tested (`test_line_out`).

**Estimate (arithmetic, not a measurement).** At 115200 baud 8N1 a byte takes 86.8 us. A 300-byte line takes 26 ms to shift out. With 128 bytes taken by the FIFO at once, the caller waits about 15 ms. `loop()` writes up to 8 lines a pass (`main.cpp:1104`), so one pass can block roughly 120 ms to 210 ms. The control task runs at a higher priority on its own period and holds no lock while `usb_out_line` writes, so I expect it to keep its 10 ms period. What is delayed is everything on `loop()`: parsing a STOP that arrives on the serial line (`Serial.available()` is read at the top of the pass), the Wi-Fi poll and the staged-network timer. The Wi-Fi link has its own send queue. **All of that is inference from source: NOT VERIFIED.**

**Procedure (UART build, motor supply off for the timing part):**
1. Instrument without changing behaviour: use the **existing** loop-time or `counters` fields in the device snapshot if present. If there is none, measure externally: send STOP over the serial line while the board streams at full telemetry rate and time the acknowledgement at the host with a monotonic clock. Do not add firmware code for this without a separate decision.
2. Idle streaming, 5 min, 100 samples of "STOP sent to acknowledgement" over USB-UART. Record median, p95, maximum.
3. Repeat with the Wi-Fi link up, sending STOP over Wi-Fi (this path does not wait on the UART write at all, so it is the comparison).
4. During a supervised run at low speed, confirm that the control task still holds its period: the existing task-watchdog trip counter must stay zero.

**Pass criterion:** serial STOP acknowledgement p95 and maximum are recorded and the owner accepts them against the 2000 ms heartbeat window; the task watchdog does not fire. **If the maximum is above what the owner accepts**, the options are to give the UART a TX buffer (`Serial.setTxBufferSize` before `begin`, as the USB build does), or to write fewer lines per pass. Both are firmware changes needing their own review. **Not made here.**

---

## 4. INA219 failed read and stale current

**Source and host tests.** `sensors/ina_sampler.h` and `test_sensor_hold` (HOST, passing in the 302-test native run): a good read is fresh; one or two failed reads keep the previous post-median value for at most 20 ms and never report it fresh; the third consecutive failure makes the signal invalid with value 0; a sensor that never read is never valid; one good read restores fresh at once; out-of-range values (current outside -10 to 20 A, bus voltage outside 0 to 26 V) are invalid. While a signal is invalid, the SafetyMonitor skips its over-current comparisons for that signal and stops a running drive only after 500 ms of continuous invalidity. **This is why the 2-cycle hold is not weaker than invalidating at once**: a held recent in-range value is still compared against the limits.

**Not known:** how often a real I2C read fails on this rig; the rig's bus capacitance, pull-ups and cable are the unknowns. The 2-cycle tolerance follows the housing-probe guard and is not derived from a measurement.

**Procedure:**
1. Idle (motor supply off, shunt current zero): record 1 h of `current_valid`, `voltage_valid`, `fresh`, `held_cycles` at the status rate. Count failed reads, the longest run of consecutive failures, and the number of invalid episodes. Report the failure rate as measured: failures per 10^6 cycles with the 95 % upper bound.
2. Repeat during a supervised run at low speed with the PWM at 20 kHz, because motor switching noise is the likely cause of real failures. Compare.
3. Deliberate fault: with the supply off and no motor, disconnect SDA (then SCL) briefly while the board is running and the drive is idle. Expected: held for 2 cycles, then invalid, `SENSOR_INVALID` handling as designed; reconnect: one good read returns fresh; no stale value is ever displayed as fresh. **Do not do this with the motor energised.**
4. Stale-current check on the dashboard: during the deliberate fault the application must show the sensor as invalid, not a plausible last value.

**Pass criterion:** measured failure rate and longest burst recorded; if the longest burst in a supervised run is above 2 cycles, the owner decides whether the tolerance needs a measured basis. Resolved only when step 1 and step 2 exist as numbers.

---

## 5. Hall timing wraparound (`micros()` wraps every 71.58 minutes)

**Source and host tests.** `PulseAge::since_ms` is host-tested across the wrap (`test_sensor_hold`: age right when the counter wraps between the pulse and now; a pulse from over an hour ago does not look recent again). The window RPM and `dt0` use unsigned modular subtraction, which is exact for an interval below one wrap.

**Residual issue found (HOST model, section 2):** a stop whose length is `2^32 us + t` is stored by the ring as a period of `t`. The model shows the 0.5 s alias producing a plausible median. The chance that a stop is within a few percent of an exact multiple is small, but it is not zero, and it passes the `dt0 >= 6000` debounce test. The clear-on-gap rule in section 2 would remove both this and the R-4 case.

**Procedure:** a 75-minute idle soak is the only way to cross the wrap on the real rig without a debugger. (1) After boot, start the logging at the status rate, with the motor supply **off**. (2) Leave it for 75 minutes, passing the wrap at about 71.6 min. (3) Record `hall_age_ms` through the wrap: it must stay at or above the 2000 ms timeout and `pulse_recent` must stay false. (4) If you can, tap the magnet past the sensor by hand once after the wrap: one accepted pulse, `hall_acc` plus one, no spurious `rpm`. **Pass criterion:** `pulse_recent` false for the whole soak; the first hand pulse produces no RPM above 0 beyond the first period.

---

## 6. Firmware version advertisement

**Source.** The build identity is in the image (`TORQVA_FW_ID`, kept by `main.cpp:729`), the version string comes from `config_pins.h` (`3.3.2`), the running image's ELF SHA-256 prefix and a source fingerprint are stamped by `tools/src_hash.py` (`main.cpp:780`), and the device reports `ota_info` with a `wm` capability for the Wi-Fi MAC version.

**Procedure (after the owner flashes the new image):**
1. Compute the SHA-256 of `firmware.bin` before upload and keep it.
2. Read the version from the device hello/`ota_info` over USB: it must equal the version string inside the file (`strings firmware.bin | grep TORQVA_FW_ID`) and the version in the signed release record.
3. Compare the running image's reported hash prefix with the file's hash.
4. Confirm `wm: 2`. Confirm the Firmware Manager and the Hardware Manager show the same version, and that the page never displays the **source** version as the **live** device version (the Copilot now labels these separately; check the same in the pages).
5. Power-cycle; the same values must come back. After an OTA, the same values must come back **after** the post-boot self-test confirms the image, not before.

**Pass criterion:** all four sources agree; a mismatch is a failure whatever the reason.

---

## 7. Wi-Fi protocol migration (acceptance)

The full procedure and the acceptance table are in `DEPLOYMENT_RUNBOOK.md` sections 6.1 to 6.6 and 7. In short: reflash; confirm `wm: 2`; stage a second network with the v2 MAC; commit; wrong-passphrase trial returns to the previous network; `MOTOR_NOT_STOPPED` while running; a version-1 frame is refused with `WIFI_MAC_V2_REQUIRED`. Not verified on a board. Network switching is unavailable for a device that does not advertise `wm >= 2`, by design, until it is reflashed.

---

## 8. Communication-loss recovery

**Source.** In `Device`, a running drive requires a heartbeat newer than `heartbeat_timeout_ms` (2000 ms); without one the safety core stops the drive and latches `HEARTBEAT_LOST` (`device.cpp:493, 535, 713-723`). START is refused without a recent heartbeat (`NO_HEARTBEAT`): that is the host-liveness protection, not an operator approval. Every electrical, thermal, sensor, RPM-loss and overspeed trip stays enforced in every mode. A heartbeat is seen only on an authenticated session; `hb_seen_` is cleared when a session ends.

**Procedure (supervised run, low speed):**
1. Baseline: run, heartbeat flowing, note the time of the last heartbeat on the device log.
2. Link loss, USB: unplug USB (or close the port) while the drive runs. Expected: the drive stops within 2 s plus one control cycle (about 2.01 s) of the last heartbeat; `HEARTBEAT_LOST` latched; the application shows the link lost and the telemetry stale. Measure the time from last heartbeat to the drive output reaching zero, using the device's own timestamps, not the PC's.
3. Link loss, Wi-Fi: stop the gateway or disable the PC's Wi-Fi. Same expectation and measurement.
4. Recovery: reconnect. Expected: a **new authenticated session**; the latch is cleared by the operator's explicit reset action, as designed; the motor does **not** restart by itself; START works after one heartbeat.
5. Stale queued commands (R-1): before the loss, queue a speed change with the link throttled; after reconnection check that no stale speed command is applied. Record what happens; R-1 is a known open risk, not tested here.
6. Repeat each of 2 and 3 five times; record min, median and maximum stop latency.

**Pass criterion:** stop latency maximum below 2.1 s in every repeat; no automatic restart; no stale command applied. Anything else is reported as a failure of this procedure.

---

## 9. Reliable STOP and direct manual control

**Source.** The firmware command gate lets STOP, HEARTBEAT and ABORT_TEST through at all times (`device.cpp:567-573`); motor-energising commands (START, SET_SPEED, SET_PWM, SET_RAMP) need the interlocks the firmware lists (authenticated session, live heartbeat, no latched trip). There is no approval step and no diagnostic-readiness requirement in that path. The backend validates and forwards the same commands; the host tests in `backend/tests` cover the STOP retry and the acknowledgement path.

**Procedure:**
1. Motor off, link up: send START, SET_SPEED, SET_PWM, SET_RAMP and STOP from the application; each must be accepted or refused with a **named** reason, and the acknowledgement must come back. Record command-to-acknowledgement latency (n = 50 each).
2. Supervised run: STOP from the application at 3 speeds (low, mid, regular maximum). Record time from click to drive output zero, on the device's clock if possible.
3. STOP under degraded conditions: with the Wi-Fi link throttled (for example the PC at the edge of the range), with the UART build streaming at full rate (links to section 3), with a latched trip. Expected: STOP is never refused and is always acknowledged or the loss is reported.
4. STOP during a Wi-Fi configuration frame (section 7): not delayed.
5. Authenticated direct control with a **viewer** token: must be refused with 403; with an **operator** token: accepted. This is the authorisation boundary, not an interlock.
6. Record anything the operator must do that is not START, STOP, a limit or a reset: **there should be nothing**. Any extra click, approval or readiness step that appears is a defect against the "direct manual control" rule and is reported, not worked around.

**Pass criterion:** STOP accepted and acknowledged in every case; latency distribution recorded; no extra operator step.

---

## 10. Order and recording

Run in this order, because the early items shape the later ones: 8 (comm-loss, supervised, first, because it proves the safety net), 3 (UART latency), 9 (STOP), 2 (R-4), 4 (INA219), 6 (version), 5 (wrap soak, last, 75 minutes unattended and motor off), then 7. Record every run in a new dated file under `docs/reports/` (not in this document), with the firmware hash, the backend git revision, the date, who was at the rig, and the raw logs. A procedure with no recorded numbers is **not done**.
