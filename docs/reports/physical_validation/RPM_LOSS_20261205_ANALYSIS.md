# RPM_LOSS on 5 Dec 2026: what the recorded data shows

> **Status: analysis of recorded data. No device was opened, flashed or driven for it.** The motor stayed stopped and the motor supply was not touched. Everything below comes from files the backend had already written (controller frames and session records). Where the data cannot say, this page says NOT VERIFIED.

## Result

The firmware did what it is built to do. The board **ran the same image on 2 Dec and on 5 Dec**, and that image counted about 26 accepted Hall pulses per second while driving on 2 Dec and almost none on 5 Dec. A different result from the same binary means the signal that reaches GPIO 9 changed, not the firmware. A firmware change is not indicated and none was made.

## Evidence

**1. Which image was running.** The board's own configuration frame (`cfgx`), stored in each physical session record, reports the same build in every session from 2 Dec 08:32 UTC to the last recorded session on 5 Dec (14:45 UTC):

| Field | Value |
|---|---|
| firmware version | `3.3.2` |
| build time (board clock) | `Dec  2 2026 13:54:00` |
| image hash (`elf`) | `6d26bbb948c4fe44` |
| source hash (`src`, `tools/src_hash.py`) | `dfe7219220a7` |
| transport | USB |

The source hash was recomputed with the same algorithm for the firmware tree at every commit since 20 Nov and for the 2 Dec baseline snapshot. None equals `dfe7219220a7`: the image was built from an uncommitted working tree. Which of the 3 to 5 Dec source changes (pulse-age wrap guard, INA219 sampler, OTA authentication, a 5-entry period ring) are on the board is **NOT VERIFIED**: the live image already runs the Edge Neural AI model (it reports `ea-0.1.0` and about 16,000 inferences), although that code was committed on 3 Dec, so the 2 Dec working tree contained at least part of it. Reading the application partition back from the board would settle it. The Hall input path itself (GPIO 9, `INPUT_PULLUP`, the 41 µs integrator needing 6 LOW ticks, the 6 ms minimum spacing, the accepted-pulse counter) is the same in the 2 Dec baseline and in the current source; only the period ring after acceptance changed.

**2. The same image on two days** (controller frames, rates per second; `rc` = sub-threshold glitch edges the integrator rejected):

| Period (UTC) | Motor stopped: `rc`/s median | Driving, applied duty above 15 %: accepted pulses/s |
|---|---|---|
| 2 Dec 08:32 to 10:18 (13:54 image) | 0.0 | mean 26.5 (max 151) |
| 5 Dec 09:43 to 14:50 (same image) | 29.8 (90th percentile 782) | mean 0.10 (max 10) |

**3. The 5 Dec drives.** 28 stretches with applied duty above 15 % (maximum 70 %) between 13:57 and 14:48 UTC:

- From 13:57 to 14:22:40 (16 stretches) 15 accepted **no pulse at all**; 14 of those ran their full length and each stopped after 2.8 to 3.0 s, which is the 3000 ms `rpm_loss_ms` of the motor build. One stretch at 14:22:30 accepted 5 pulses in 6.6 s.
- From 14:45 to 14:48 some pulses arrived: 18 in 6.0 s and 21 in 4.2 s (3 to 5 per second, against about 26 per second on 2 Dec at similar duty), together with 100 to 250 rejected glitch edges per second.

**4. What the recorded commands and readings add** (session records for 13:51 to 14:50 UTC; no device access):

- Every drive in the failing stretches was a **closed-loop speed request** (`SET_SPEED`, for example 1200 rpm), not a PWM request. With no Hall pulse the measured speed stays 0, so the speed controller raises the duty to its 70 % cap: that is why the applied duty reached 70 %.
- A new `SET_SPEED` followed each trip 7 to 17 s later and started a new drive, so the latch did not stop those restarts. The session event log records only START, SET_SPEED, SET_PWM and STOP, so it does not show whether the operator cleared the latch with *Clear latched fault* each time or whether the image on the board clears it by itself (the self-clearing latch is in the source from the 3 Dec commit; whether the 2 Dec image has it is **NOT VERIFIED**).
- Motor current in the failing drives was a median of 0.52 to 0.57 A, the same as in the 14:45 stretch where the Hall did report up to 1577 rpm (median 0.54 A). A stalled motor would draw far more, and an open circuit would draw about 0 A, so the shaft was very probably turning while the Hall input produced no pulses. This is an inference from current, not a measurement of the shaft.
- The motor supply read about 13.2 V with the motor stopped and sagged to about 9 to 10 V (minimum 8.8 V) at 0.5 to 0.7 A, close to the 8.5 V low-voltage limit the board reports. That is a weak supply path and a separate finding; it does not explain missing Hall pulses.

**5. What the firmware did with it.** `RPM_LOSS` fires when duty is above 15 % and no pulse has been seen recently (a pulse counts as recent for 2000 ms) for 3000 ms. Six host tests in `firmware/test/test_device` pin this timing, including a slow spin-up that must not trip and a dead Hall input that is stopped again on every restart and never restarts by itself.

## Addendum: live read-only check, 5 Dec 2026 15:45 to 16:00 UTC

Read from the running backend's snapshot and its controller-frame log; no port was opened for it and nothing was sent to the board. The board had been up 1.9 hours (power-on reset, `3.3.2`, source `dfe7219220a7`, image `6d26bbb948c4fe44`, identity verified, USB on COM7).

- **State:** drive idle, motor supply absent (INA219 0.04 V, 0 A). The board reports a latched `SENSOR_INVALID` trip (fault mask 1024) with the Hall as the failed essential sensor.
- **The Hall input is toggling with nothing turning.** Over the last hour of frames, 60 s windows with the duty at 0: **124 accepted pulses/s** (steady, 123 to 125), 95 to 98 rejected edges/s, about 545 sub-threshold glitch edges/s. Accepted pulse periods: median 7.4 ms, minimum 6.03 ms, which is the firmware's 6 ms spacing floor. A motionless healthy A3144 gives none of this (the same image gave 0 glitch edges/s at rest on 2 Dec).
- **Why the speed is withheld.** `firmware/src/main.cpp` (`read_rpm`) marks the speed invalid for 1 s whenever a 100 ms window holds four or more edges that are wide enough to count but arrive too close together. About 10 such edges per window arrive, so the hold never ends. The firmware is doing what it is built to do; it does not turn this into an rpm number.
- **No pin conflict in the firmware.** `pinmap.h` assigns 26 pins with no duplicates and none on a reserved pin; GPIO 9 is used only by the Hall input (`INPUT_PULLUP`, 41 µs integrator).
- **The motor supply path got worse between 2 and 5 Dec.** INA219 voltage against current, recorded sessions: on 1 to 2 Dec the 13.2 V supply fell to 12.2 V at 0.5 A (about 2.2 to 2.5 ohm effective, matching the earlier 2.1 to 2.7 ohm note). On 5 Dec the same no-load voltage fell to 9.6 V at 0.5 A, about 2.6 V lower at the same current, so roughly 5 ohm more series resistance than two days earlier. A supply that is merely weak would not change in two days; a loose or corroded terminal, a damaged or thin conductor or a failing connector would. The Hall noise started in the same window. That is a lead for the wiring check below, not a conclusion: it is **NOT VERIFIED** that the two are connected.
- **Wi-Fi:** the board cannot find its stored network (`OnePlus 12`, "network not found", 446 retries) and the laptop is on a different network, so the Wi-Fi link could not be checked. The `ota_info` frame reports `wm: 0` (legacy Wi-Fi MAC format).

## What this does not tell

NOT VERIFIED, and needing a person at the rig with the motor supply isolated:

- Whether the shaft turned during the 5 Dec drives (the current points to yes; see 4 above).
- What changed in the Hall signal path since 2 Dec. A motionless healthy line gave 0 glitch edges per second on 2 Dec; on 5 Dec the same line gave about 30 per second with the motor stopped, so the input is no longer driven cleanly even at rest.
- Which rail feeds the A3144 on the rig. Its datasheet supply range is 4.5 V to 24 V, so 3.3 V is below the minimum (the earlier wiring documents said 3.3 V).
- Magnet position, gap and polarity (the A3144 switches for a South pole facing its marked face).
- Whether wiring was built from the earlier table that put the A3144 output on GPIO 5 and the I2C buses on GPIO 8 and 9. The firmware reads the Hall on GPIO 9 (`pinmap.h`).

## Checks to make, motor supply off

0. **Discriminating test first.** With the motor supply still off, unplug only the A3144 output lead from GPIO 9 and watch the Hall counters. If the accepted, rejected and glitch counts fall to zero, the noise enters through the sensor, its supply or its wire. If they continue with the pin open, the cause is on the board side (the pin or crosstalk). Plug the lead back afterwards.
1. Measure the voltage between the A3144 supply and ground pins.
2. Confirm that the sensor output goes to GPIO 9 and nowhere else, and that grounds are common.
3. With the motor supply off, turn the shaft by hand and watch the measured speed. If it rises, the signal reaches the board.
4. Check the magnet: one magnet, the South pole to the sensor face, and the gap.
5. If the speed reading does not follow the hand, look at the connector, the cable and the sensor before anything else.

For the motor supply, with the supply off measure the resistance of each supply conductor end to end (supply terminal to the driver terminal, positive and negative) and look at every terminal and connector in the path; each should be a small fraction of an ohm.

The firmware update itself is blocked, correctly, while the Hall is failed: a USB flash requires an idle drive, no latched trip and a measured shaft speed, and the update path (Firmware Manager) shows those reasons. Fixing the Hall wiring clears them. The board currently runs the 2 Dec image; the current source compiles (`esp32s3_uart_wireless_edge_ai`, 1,123,904 bytes, 33.6 % of the slot).
