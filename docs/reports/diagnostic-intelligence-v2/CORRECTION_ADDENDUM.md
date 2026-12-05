# Diagnostic Intelligence V2.0: correction addendum

Date 5 December 2026. Follows `FINAL_ACCEPTANCE.md`, which is unchanged. Scope: the four outstanding software corrections only (STOP responsiveness, target-reached accuracy, contrast, final regression). Nothing was staged, committed or pushed. No serial port was opened, no motor was operated, no firmware was flashed, and the owner's :8000 stack was not touched.

Labels: **IMPLEMENTED** (in the code), **SOFTWARE-VERIFIED** (measured or tested in this environment), **NOT VERIFIED** (needs the physical rig).

## 1. STOP responsiveness

### Root cause (SOFTWARE-VERIFIED)
`DeviceBridge.request_command` held `_manual_lock` for the whole of `submit_manual_command`, including `_await_session_renewal`, which sleeps up to `SESSION_RENEWAL_WAIT_S` = 1.5 s while an idle session renewal is in flight. STOP took the same lock, so it queued behind every command already waiting there. Measured before the change: **1,394 ms** behind one waiting SET_SPEED and **4,367 ms** behind three. The wait bought nothing: the firmware honours STOP with no session at all (`firmware/lib/torqva_core/control/commands.cpp:29`, `shared/device.cpp:340-345`), and a renewal only runs while the drive is idle or itself stops the drive.

### Correction (IMPLEMENTED)
`backend/torqva/device/serial_bridge.py`, `backend/torqva/control/manual.py`:
- A STOP no longer takes `_manual_lock` and never waits for a renewal. It raises a **stop epoch** (a counter behind a small lock held for one integer update, never across I/O) and goes straight to `_command_wire_lock`.
- Every START, SET_SPEED and SET_PWM records the epoch **on arrival**. It is rejected with `SUPERSEDED_BY_STOP` if the epoch has moved: when it gets the manual lock, after the renewal wait (which it now abandons at once), and, decisively, **inside the wire lock immediately before the write**. Because STOP raises the epoch before it queues for the wire, a motion command reaches the wire only if no STOP arrived after it. Wire order is therefore either "motion, then STOP" or "STOP only", never motion after a STOP.
- A command submitted after the STOP carries the newer epoch and is an ordinary, deliberate command (a restart works).
- An unauthorised or unsent STOP (viewer denial rules, device not connected) supersedes nothing.
- An operator STOP still cancels future diagnostic steps (the revision bump, as before); a diagnostic step's own STOP does not cancel the diagnostic that issued it.
- Unchanged: authentication and MACs, the single writer (`_command_wire_lock` then `_wlock`: no concurrent transport writes), per-session sequence order (seq is allocated inside the wire lock, so wire order equals seq order), the heartbeat and communication-loss protection, the firmware protections. No new interlock, approval or gate.
- What a STOP still waits for: a transport write already in progress. That is the single-writer rule and is not removed.

### Software STOP latency, in-process MemoryTransport (SOFTWARE-VERIFIED)
`scripts/development/measure_stop_contention.py`, 7 repeats each, median / maximum in ms. Evidence: `e2e/stop-contention-before.json`, `e2e/stop-contention-after.json`.

| Condition | Before | After |
|---|---|---|
| STOP alone | 0.035 / 0.133 | 0.033 / 0.129 |
| Behind one command waiting for a session renewal | **1,393.6 / 1,406.4** | **0.110 / 0.146** |
| Behind three queued motion commands waiting for a renewal | **4,367.3 / 4,371.9** | **0.104 / 0.110** |
| While a slow (300 ms) transport write is in progress | 604.8 / 605.7 | 604.0 / 611.0 |
| Transport refuses the write | 3.9 / 8.7 (FAILED reported) | 2.1 / 2.3 (FAILED reported) |
| Device not connected | 0.014 / 0.038 (REJECTED) | 0.014 / 0.034 (REJECTED) |

In the renewal cases after the change, all queued motion commands end `REJECTED / SUPERSEDED_BY_STOP`, and **0 motion lines** reach the wire after the STOP in all 7 repeats (before the change the order was motion, then STOP, only because the STOP waited). The slow-write row is unchanged by design: the writer is single, so the STOP waits for the write in progress and then performs its own (300 + 300 ms with the injected delay). These are Python call times on this machine; they are not a physical STOP latency.

### Regression tests (SOFTWARE-VERIFIED)
`backend/tests/test_torqva_direct_control_link.py` (27 pass). The test that pinned the old queueing (`test_stop_queues_behind_a_command_waiting_for_session_renewal_for_a_bounded_time`, written earlier to record the measured behaviour, not a safety claim) was replaced because that design was removed on purpose. New tests:
- STOP is not delayed by three queued commands (< 0.25 s) and supersedes them; only STOP reaches the wire.
- A superseded command stops waiting at once, and a deliberate START after the STOP is sent.
- A motion command already queued at the wire lock when the STOP arrives never follows it (the race).
- Motion already on the wire before the STOP is followed by it, with strictly increasing seq.
- An unsent STOP supersedes nothing.
- STOP during a renewal with a failing transport reports FAILED to the caller, and still supersedes.
- Diagnostic guard behaviour (operator STOP cancels; a diagnostic's own STOP does not).
- STOP still waits for the single writer and never writes past it.
- A command superseded while it waits is not reported to the drive recorder (see the note below).
The first test (supersede) and the wire-lock race test were confirmed to fail with the supersede check disabled. The existing STOP-related tests (p16, p17, p23, p27 authenticated STOP with sid and MAC, device-link, firmware-in-the-loop STOP with no session) pass in the full run.

### Not verified
Physical STOP timing (transport, firmware loop, driver stage, mechanical stop), STOP over a real Wi-Fi link during a real renewal, and real communication loss. These need a controlled bench test.

## 2. Target-reached accuracy

### Findings
- The tolerance in use was `max(40 rpm, 3 % of target)`. It is copied from the backend's **saturation** test (`device_state.py:959`: "error large enough to suspect a controller pinned at its duty limit"). It says a speed is certainly not being reached; it is not a statement that it is. At a 1,000 rpm target it accepted any reading from 960 to 1,040 rpm, so 1,036 rpm (36 rpm, 3.6 %) counted as reached: about nine times the controller's own regulation band.
- The firmware regulates with a proportional deadband of 0.4 % of the target clamped to 3-12 rpm, left only after a further 50 % hysteresis (`firmware/src/main.cpp:822-829`, `control.cpp:113-122`), and states a design steady-state error of ±1..2 % over 500-3,000 rpm.
- Hall resolution, from the firmware source (calculated from the code, **not measured on the rig**): the Hall input is sampled by a 41 µs timer interrupt with a 6-sample debounce (`firmware/src/main.cpp:229-245,763-767`); pulse periods are timestamped with `micros()` and the speed comes from the median of the recent periods (`main.cpp:313`), reported as an exponentially filtered value (`main.cpp:385-401`; 0.55/0.45 per new pulse). The sensor-qualifier comment states one pulse per revolution (`sensors/hall_qualifier.h:7`). The speed therefore updates once per revolution (60 ms at 1,000 rpm) and each edge carries up to about ±41 µs of sampling uncertainty: roughly ±0.07 % of one period at 1,000 rpm (about ±0.7 rpm), roughly ±0.2 % at 3,000 rpm (about ±6 rpm), before the filter. That is small against the ±20 rpm (1,000) and ±60 rpm (3,000) bands, but it is arithmetic on the source. The real scatter (magnet placement, shaft and load fluctuation, electrical noise) is **NOT VERIFIED** and needs a bench run.
- Freshness: only fresh readings were used already; the single reading was the problem. Nothing judged whether the speed *stayed*.
- In the simulated scenario the request itself was 1,036 rpm (the simulator's 70 % rule), so there it measured 1,036 against 1,036. The 1,036-against-1,000 case is the illustration of what the old window accepted; `FINAL_ACCEPTANCE.md` never reported it as a measurement.
- The simulator is a first-order lag (1 s time constant), so a reading 36 rpm off is a speed still falling toward the target.

### Correction (IMPLEMENTED)
`frontend/src/shared/targetReached.js` (new, one definition for pages 5 and 6):
- **Band** = the larger of 2 % of the target (the upper end of the firmware's stated accuracy) and the controller's exit band (deadband + 50 % hysteresis, 4.5-18 rpm). 100 rpm: ±4.5; 500: ±10; 1,000: **±20**; 1,480: ±29.6; 3,000: ±60. Always tighter than the old figure at every speed this rig runs (unit-tested). It is the design accuracy, not a measurement of this rig; if the real rig scatters more, the page says "Adjusting" with the real deviation, never a false "reached".
- **Sustained**: every fresh sample of the last 3 s inside the band, at least 3 samples spanning at least 2 s. When the page has fallen back to 3 s REST polling the window widens to the last three polls, so a steady speed can still be confirmed and a falling one cannot; the band never loosens.
- Page 5 (`actionPlan.js`, `useActionExecutor.js`, `ActionWorkspace.jsx`): "Target reached" needs the above plus a setpoint equal to the target; otherwise "Adjusting". The page always shows **requested, measured, signed deviation (rpm and %) and the band**: "Requested 1000 rpm, measured 1036 rpm, deviation +36 rpm (+3.6 %); reached means within ±20 rpm and staying there."
- Page 6 card A (`assessments.js`): the same band applied to the window's median, and the window must itself be steady (its IQR no larger than the band); the line shows requested, measured, deviation and band.
- The 40 rpm / 3 % figure remains in one place only, as a **drift** test for "this recommendation was made at a different speed" (`rpmTolerance`), which is what it was designed for. The saturation test in `device_state.py` and `MotionPanel.jsx` is untouched.

### Verification (SOFTWARE-VERIFIED)
New `dv2_target_reached.test.js` (10 tests) and updated `dv2_action_plan.test.js` / `dv2_recovery_assessments.test.jsx`, covering 1,036 vs 1,000, a speed falling through the band, a stale reading, polling cadence, and a window still moving. Two pinned assertions were changed on purpose: one reading 10 rpm off used to be "target reached"; `reachedTolerance(1000)` was 40 and is now 20. Browser (mocked device): a steady 1,012 rpm becomes "Target reached" only after about three polls and shows "+12 rpm (+1.2 %)"; a steady 1,036 rpm stays "Adjusting" after more than three polls and shows "+36 rpm (+3.6 %)".

## 3. Accessibility contrast

### Corrected measurement
The audit's colour parser did not understand `color(srgb ...)`, which is what `color-mix()` returns for a chip's tint, so tinted chips were measured against the page behind them. Corrected, the true light-theme failures were larger than the 4.26:1 reported: success text 4.03-4.09:1, warning text 4.38:1, critical text 4.42:1, plus the sidebar group labels, brand sub-line and collapse button 4.41:1 (light) and 4.50 (dark, just under). Before-fix evidence: `e2e/a11y-audit-before-contrast-fix.json`.

### Change (IMPLEMENTED)
Same hue and saturation, one lightness step, chosen as the smallest value that reaches 4.5:1 on a 6-12 % tint of the token:

| Token | Theme | Before | After | Worst measured ratio after |
|---|---|---|---|---|
| `--tq-ok` | light | #08875D | #077A54 | 4.53 on a 12 % tint (5.4 on white) |
| `--tq-warn` | light | #B45309 | #AC4F09 | 4.57 |
| `--tq-crit` | light | #D92D20 | #C7291D | 4.61 |
| `--tq-nav-heading` | light | #6F7F99 | #73829C | 4.61 on the sidebar |
| `--tq-nav-heading` | dark | #787F8C | #7A818E | 4.62 on the sidebar |

| `--tq-off` | light | #667085 | #626B7F | 4.57 on its 8 % pill (found on the Overview and Scenario Studio pages, 4.28-4.39 before) |
| `.pin3d-seg button.is-on` (Hardware Manager, Configuration, selected segment) | dark | white on #82A8FF, 2.33 | white on `--tq-accent-solid` #3A6BF0 | above 4.5 (light theme unchanged) |

`--tq-stop` (a solid fill with white text, 4.8:1) is unchanged, and so are the other dark-theme status colours (already above 4.5:1). `frontend/src/shared/twin3d/viewport.jsx` holds the old hex only as the fallback of `v('--tq-ok', '#08875D')`, which reads the live token first, so it follows the new colour and needed no change. The tokens are in `frontend/src/app/styles/system.css` and `torqva.css`.

### Verification (SOFTWARE-VERIFIED)
Across the application: the same colour probe (`frontend/e2e/dv2-probe.mjs` was a scratch file and has been deleted; the rule is the one in `dv2-a11y.mjs`) over all 19 routes (the eight diagnostic pages, Overview, Live Monitor, Digital Twin, Edge Neural AI, Scenario Studio, Lab, the four Hardware Manager tabs, Firmware Manager), in Simulation and Physical mode, in both themes, with the sidebar included: **0 text-contrast failures** after the changes above. States that need a connected rig or a long run are not reachable in this environment and were not probed.

`e2e/dv2-a11y.mjs` on all eight pages in both themes with the corrected parser: **0 text-contrast failures, 0 in the sidebar**, 0 controls without a name, **0 pages with a missing keyboard focus ring** (focus indicators from the earlier correction are intact), and 0 unreachable scroll regions. A fix I found on the way: four Failure Prediction tables that scroll sideways were not keyboard-reachable (`tabIndex`, `role="region"`, label added). Matrix keyboard checks 6/6. Contrast is an estimate from computed colours, not a certification; hover and disabled states are not measured (the dark primary-button hover at about 3.6:1 from the earlier audit is untouched, outside the two reported items).

## Note on recording (IMPLEMENTED, with a stated residual)
A motion command that is superseded while it waits for the manual lock or for a session renewal is rejected before the drive recorder is told about it, so no recording is auto-started for motion that did not happen (tested). The drive recorder is still notified just before the wire lock, as it always was (the drive's own acknowledgement can arrive before the call returns, and a test pins that timing). A STOP that lands in the few milliseconds between that call and the wire lock leaves a recorded drive command that was then rejected as superseded. The recording is advisory and the STOP is recorded right after it.

## 4. Final regression (against the final code)

Run in this order after the last code edit: frontend suite and build, browser scenarios on a restarted review backend, screenshot sweep, accessibility audit, then the full backend suite.

| Check | Result |
|---|---|
| Backend, full suite (`python -m pytest backend/tests`) | **1,910 passed, 1 skipped, 1 failed** (800 s) |
| - skipped | POSIX permission bits (`test_torqva_laptop_follow.py:494`), not applicable on Windows |
| - failed | `test_this_repository_passes_every_integrity_check`: **4** `source_doc_paths` errors for the untracked `docs/eval/copilot/*` (the same four as before). A fifth error (`docs_links`) appeared when `CONTROL_ARCHITECTURE.md` pointed at this untracked addendum; the pointer was removed, nothing was staged, and no rule was changed. The re-check after that doc edit: 4 errors, 52 of 53 integrity tests pass |
| Integrity on a temporary copy of the index with `git add -A` | **0 errors**, 15 review items; `test_repo_integrity.py` 53 passed |
| Real index | 0 files staged |
| Command-path and security files (direct control link, recording, p16 / p17 / p23 / p27 serial and auth session, device link, workflow, operating modes, firmware) | 264 passed after the last `manual.py` edit; also inside the full run |
| Frontend | 63 files, **731 passed**; `vite build` succeeded |
| Browser, Simulation scenarios | **71 passed, 0 failed** |
| Browser, mocked device scenarios | **44 passed, 0 failed** (40 before, plus the 1,012 and 1,036 rpm checks) |
| Screenshot sweep, 8 pages, both themes | 48 Simulation shots (1440, 1024, 390 px) and 32 Physical shots (1440, 390 px): **0 horizontal overflow, 0 progress trackers, 0 console errors**, including Page 5 with the new deviation line at 390 px. In `screenshots/correction-sim` and `correction-phys` |
| Accessibility audit, 8 pages x 2 themes | 16 of 16 rows with 0 unnamed controls, 0 text-contrast failures (sidebar included), 0 missing focus indicators, 0 unreachable scroll regions; matrix keyboard checks 6/6 |
| Firmware native tests | 302 / 302 (run earlier in this round, firmware untouched since); `fitl` and `edge_host` rebuilt afterwards and present for the backend run |
| 0x08 bytes in changed files | none |
| Graphify | rebuilt cleanly after deleting a scratch script; manifest saved |

The backend run includes the `recovery.py` changes from the previous round. The eight page layouts and the engineering matrices were not modified; the only page-level changes are the added deviation line on Page 5, the wording of the two target-reached lines on Page 6, and the keyboard attributes on four tables.

## 5. Remaining physical validation (NOT VERIFIED)
1. STOP latency on the bench over USB and over Wi-Fi, including a STOP issued during a session renewal and during a heavy write.
2. The real steady-state scatter of the Hall speed at 500, 1,000, 1,480 and 3,000 rpm, to confirm the ±2 % / controller-band figure is neither too tight nor too loose for this rig.
3. A real speed reduction with the rig, and real communication loss with the heartbeat protection.
4. A validated healthy reference at the lower speed for Recovery Verification.

## Files
Changed: `backend/torqva/device/serial_bridge.py`, `backend/torqva/control/manual.py`, `backend/tests/test_torqva_direct_control_link.py`, `scripts/development/measure_stop_contention.py`, `frontend/src/shared/targetReached.js` (new), `frontend/src/pages/interventions/{actionPlan.js,useActionExecutor.js,ActionWorkspace.jsx}`, `frontend/src/pages/recovery/assessments.js`, `frontend/src/pages/predictions/FailurePredictionPage.jsx`, `frontend/src/app/styles/system.css`, `frontend/src/app/styles/hardware.css`, `frontend/src/app/torqva.css`, tests `dv2_target_reached.test.js`, `dv2_action_plan.test.js`, `dv2_recovery_assessments.test.jsx`, e2e `dv2-a11y.mjs`, `dv2-physical.mjs`, `docs/architecture/CONTROL_ARCHITECTURE.md`. Evidence in `docs/reports/diagnostic-intelligence-v2/e2e/`.
