# Phase 8A: interface quality and functional corrections

Date: 24 December 2026. Base commit: `7fababa`. State: **development-complete with documented limitations.** Reviewed by the owner; the final
corrections of section 12 are included.

This report covers the web interface and one correction in the reading of device frames. No serial port was opened, no command reached a board, nothing was built for or flashed to a device, and no firmware file changed.
Physical mode was checked with the board disconnected and with a **simulated board** (software only). Those results are mocked device results, not hardware evidence.
This is not a certification of accessibility or of safety. What was not checked says so.

## 1. Result in short

- All 23 page addresses (15 pages, the Hardware Manager with its tabs, the Firmware Manager) and 5 shell surfaces were inspected. Section 9 lists each one and section 10 lists what was not reached.
- 99 defects are recorded: 0 critical, 19 high (section 3), 48 medium and 32 low (section 15). All are corrected. One more misleading text is known and was left (simulated ramp in the Action Recommendations, section 11).
  Section 11 lists the known leftovers, which are not in that number.
- The most serious group was **untrue statements**: texts that claimed protections the firmware does not evaluate, and values shown as current, simulated or stopped when that was not known.
- Commands were not changed. START, STOP, SET_SPEED, SET_PWM and SET_RAMP are sent under the same conditions, with the same ranges and the same routing as before.
- The current firmware source still evaluates **no protective trip**. The interface now says this where limits are shown. The deficiency itself is unchanged, and an independent review of the physical protection is
  still required before powered operation.

## 2. How it was checked

- **Isolated review stack:** two separate backends with their own data folders and ports, one with a seeded simulation (bearing degradation) and one with a simulated board. The running application was not contacted.
- **Crawler** (`frontend/e2e/ui-audit.mjs`, new): opens every address, tab and expandable section in Chrome, takes a screenshot, and measures overflow, clipped text, overlaps, contrast, target size, missing names, duplicate
  ids, console errors and HTTP errors.
- **Interaction script** (`frontend/e2e/ui-interactions.mjs`, new): navigation, persistence, keyboard, manual control, injected failures (offline, 401, 403, 500, slow) and repeated opening of the 3D views.
- **Production-served check:** the final build served by the backend itself with its security headers.
- **By eye:** a selection of the screenshots, named in section 9. A page marked "script" was measured but its picture was not studied.

Severity: *High* = a false or misleading statement about the motor, a protection or the origin of a value, or a function that cannot be used. *Medium* = a function or text that is hard to use, cut or unreadable. *Low* = cosmetic.
A row can group several places with the same cause.

## 3. High-severity defects, all corrected

| # | Where | Defect | Correction |
|---|---|---|---|
| 1 | Speed alarm banner | Said "CRITICAL OVERSPEED PROTECTION"; nothing stops the motor | "WARNING", and "nothing stops the motor automatically. Use STOP." |
| 2 | Speed alarm banner | The threshold could not be typed: each keystroke was forced into range | Applied when the number is complete |
| 3 | Operational limits | Limits read as active protections | Notice "Configured values, not protections"; readable switches |
| 4 | Motor configuration | Showed 70 % maximum duty and 30 %/s ramp as set by the firmware; the motor build sets 100 % and 300 %/s | The backend reads the values the motor build sets |
| 5 | Motor configuration | Said that a lost host link stops the drive and that protections stay in force | Says that the firmware evaluates no protective trip |
| 6 | Peripherals, device status, limits (backend texts) | Buzzer, notes and limit names described trips that are not evaluated | Reworded to what the source does |
| 7 | Digital Twin, Pin Mapping | "Independent safety monitor", "safety trip", "protection limit 100 %" | Reworded to what the device reports |
| 8 | Simulation banner with a device connected | "Physical motor control is disabled" | Says which mode the values and controls belong to |
| 9 | Manual Control | "Stopped (IDLE)" without a link to the board | "Unknown" |
| 10 | Manual Control | Green "ESP32 link unavailable" on a working link | Live, stale or unavailable, each with its own tone |
| 11 | Overview, stale telemetry | "Motor stopped or ready" and a health score of 100 % from old readings | STALE and "not assessed" |
| 12 | Root Cause, Performance Evaluation | Unavailable, stale or unverified evidence carried the badge SIM | Unknown origins are written out and never shown as SIM |
| 13 | Root Cause | "Most likely cause" showed the selected hypothesis, not the leading one | Shows the leading one |
| 14 | Firmware Manager, first load | "none" and "No device" before anything was read | Loading, and "Could not be read" with a retry |
| 15 | Recordings | Excluded, mixed and test recordings were not marked; "null%" | Marked, with the reason |
| 16 | Recordings dialog | No dialog role, no Escape, focus lost behind it | Role, focus trap, Escape, focus return |
| 17 | Calibration and hardware tabs | Operating ranges called "safety limits" | "Operating limits" |
| 18 | Failure Prediction, Diagnostic Summary | A crossing predicted "in 25 s" was still announced when the forecast was 161 s old and that moment had passed | The page says that the forecast is not current and how old it is; the summary says that the time has passed. The prediction itself is unchanged |
| 19 | Manual Control with a board | After a ramp above 1,000 %/s was accepted, speed, current and voltage went stale and stayed so | The backend refused every measurement frame because of the ramp it reported. The frame is now read. See section 12 |

## 4. Functional corrections of medium severity (selection)

- A backend that answers every read with an error showed "Loading" or "No simulation is running". It now says that the state could not be read, with the HTTP status.
- Simulated seconds were drawn as clock times ("05:34") and exported as dates in 1970. They now read "397 s", and the CSV leaves the date column empty.
- The forecast in Failure Prediction was drawn from the wrong starting time. It now starts where the forecast was made, and its age is stated.
- The sample table in Live Monitor showed a dash for readings that existed. Only complete rows are listed.
- A late answer to a speed request could cover a STOP that was sent after it. The card now shows the command that was sent last. What is sent did not change.
- Simulation manual control always said "Backend live stream", although Simulation has none.
- A page that cannot be loaded replaced the whole application and printed the error text. The shell now stays, with a reload button; the detail goes to the console.
- Closing the menu drawer or the Copilot returns the focus to the button that opened it.
- Leaving a limit field unchanged saved it again and logged a change. It no longer does.
- At 1366 x 768 the menu was taller than the screen (817 of 768 px). All entries now fit.
- Edge Neural AI scenarios were clipped by their own scroll box, and off-scale scores were invisible in the chart.

## 5. Shared design corrections

- One set of tokens in `torqva.css`. The recording dialog, alarm banners, limits panel and error screen had their own colours and now use the tokens. No second design system and no new package.
- Dark theme: selected segments are distinguishable, badges have readable text, the button hover colour is readable. Light is still the default, and a saved choice is kept. The dark flash on a first visit is gone.
- Charts: axis text stays readable when a chart is drawn small, scales read from low to high, line styles differ as well as colours.
- Tables: number columns and their headings are aligned the same way. Label and value rows have a maximum width.
- Pages use more width at 2560 and 3840 px while text lines keep a readable length.
- Buttons, sort controls and links have a target of at least 24 px where the crawler found smaller ones.

## 6. Viewports and themes

Each state is one address, tab or opened section in one mode. "Both modes" is Simulation, and Physical without a device.

| Window | Theme | Modes | States | Left after the corrections |
|---|---|---|---|---|
| 1920 x 1080 | Light and dark | Both | 102 each | None |
| 1366 x 768 | Light | Both | 102 | One notice shortened with "..." (full text in its tooltip and under "More"); one cell 4 px too wide |
| 1366 x 768 | Dark | Simulation | 52, measured without pictures | The same two |
| 2560 x 1440 | Light | Simulation | 52 | None |
| 3840 x 2160 | Light | Simulation | 52 | None |
| 800 x 1100 | Light | Both | 102 | The same notice. The Pin Mapping was corrected afterwards and measured again in both themes (section 12) |
| 1920 x 1080 | Light and dark | Physical with the simulated board | 50 each | None |

No state scrolled sideways, and none gave a console or HTTP error. Two kinds of findings were checked by hand and are errors of the crawler: the contrast of the "1.0 threshold" label (it compares the text with the
marker line; the real contrast is 13.3:1 light and 12.0:1 dark), and chart cells reported as overlapping although they scroll inside their card.
Five corrections were made after this round: two styles, the notice for old forecasts, the summary text for them, and the label of a paused simulation. The affected pages were measured again and gave no layout or contrast finding.
One capture was taken while a calculation was still running.

These are browser window sizes, not claims about physical displays. Below 860 px the menu becomes a drawer. The supported use is a desktop; phone sizes were not tested.

### Before and after

Pictures of 1920 x 1080 in the light theme were taken from the old and the new build with the same data. Seven pairs were compared by eye. They are kept outside the repository, with 126 pictures of the old build.

| Page | Before | After |
|---|---|---|
| Live Monitor | Three charts and one alone, a timeline that pushed everything down | Two by two, the timeline scrolls in its card |
| Scenario Studio | Cut selects, half a page empty, results far down | Aligned form, results beside the controls |
| Edge Neural AI | Large empty charts | A short note with the reason |
| Lab | Parameter table over most of the page | Collapsed, with a filter |
| Diagnostic Summary | Time axis "05:30", raw codes, repeated sentences | Time axis in seconds, plain words |
| Overview, Physical | "Stopped (IDLE)" without a device | The refused command is named as refused |
| Motor configuration | 70 %, 30 %/s, "equipment protections stay in force" | 100 %, 300 %/s, "evaluates no protective trip" |

## 7. Accessibility

Target: WCAG 2.2 AA. Checked by script on every audited state: contrast of text, target size, names of controls, duplicate ids. Checked by script on selected flows: keyboard order into dialogs, Escape, focus return.
Status is always written as text, not only by colour. Reduced motion was checked for the page transition only.
Not checked: a screen reader, zoom at 200 and 400 %, forced colours, a complete keyboard walk of every page.

## 8. Test, build and performance results

New in this phase, on the final code:

| Check | Result |
|---|---|
| Complete frontend regression | 1,072 tests in 90 files passed (1,063 before this phase) |
| Production build | Succeeded |
| Backend tests that cover the changed files | 434 tests in 15 files passed, and the 53 tests of the integrity check |
| Production-served smoke test: backend with its security headers, 21 addresses in Simulation and 21 with the simulated board | No console error, no HTTP error; light by default, saved dark theme kept |
| Interaction script: navigation, persistence, keyboard, manual control, failures | 294 of 294 checks passed |
| Interaction script: 3D views opened and closed, on the build before the last three text corrections | 15 of 15 checks passed |
| Button sweep, writes blocked, on the same earlier build | 6 of 6 checks passed, 158 controls clicked. Five had no visible effect (four refresh or reset actions and one tab that was checked by hand and works). Others, among them the chart tools of two pages, moved before the click; those chart tools were checked separately |
| Chart zoom, reset, CSV and SVG (Diagnostic Summary, Anomaly Detection) | Worked, checked on a build shortly before the final one |
| Repository integrity | 0 errors, 17 review items (the same number as during the phase) |
| Secret scan of all changed and new files | No leaks found |

Manual control on the simulated board: START, SET SPEED and STOP each sent exactly one request, STOP stayed available while another command was waiting, and the board was left stopped.

Reused, not run again: the complete backend suite of Phase 7 (3,225 passed). The backend changes up to this point are texts and displayed values in five files; the tests that cover them were run again.
Six frontend test fixtures were updated to match the corrected backend answers.
Three assertions were changed because the wording changed on purpose: "OVERSPEED PROTECTION" to "WARNING", and two raw codes to readable words. No test was removed or skipped.

| Size | Before | After | Change |
|---|---|---|---|
| JavaScript, all files (gzip) | 1,833,960 B | 1,836,526 B | +0.1 % |
| CSS, all files (gzip) | 89,457 B | 91,744 B | +2.5 % |
| Entry JavaScript (gzip) | 86,021 B | 86,291 B | +0.3 % |

| Browser measurement, median of 4 interleaved pairs, 1920 x 1080 | Before | After |
|---|---|---|
| First card visible | 351 ms | 342 ms |
| First contentful paint | 262 ms | 244 ms |
| Eight page changes, total | 539 ms | 534 ms |
| Long tasks during the page changes | 416 ms | 413 ms |
| JavaScript heap after collection | 15.6 MB | 15.7 MB |
| Layout shift on first load | 0.001 | 0.044 |

The measurement was made just before the last five small corrections. Differences in time are within the variation of the runs: no speed gain is claimed.

The layout shift is not new. When the web font arrives after the content, the page moves once: by 0.038 in the old build and 0.044 in the new one. This happened in 3 of 13 loads of the old build and 5 of 13 of the new one, which is too
few to call a difference. With the font servers blocked, none of 12 loads moved. The shift is below the usual limit of 0.1 and is listed in section 11.

## 9. Coverage matrix

"Script" = crawler in the sizes and themes of section 6. "Eye" = screenshot studied after the corrections, in the theme named. "Flow" = operated by the interaction script or by a specific check.

| Workspace (address) | Defects found | Highest severity | Correction | Verified |
|---|---|---|---|---|
| Sign-in | Simulation banner in Physical mode, stray line | Low | Corrected | Eye light and dark |
| Shell: header, menu, alerts, mode and theme switch | Small targets, hidden menu entries, cut context, wrong error state | Medium | Corrected | Script, eye, flow |
| Overview (`overview`) | Stale shown as healthy, link state, error state, tiles | High | Corrected | Script, eye light and dark, flow with the simulated board |
| Manual Control (panel in Overview and Scenario Studio) | Unknown shown as stopped, last command, stream label | High | Corrected, display only | Script, eye, flow |
| Live Monitor (`live`) | Missing values in the table, empty charts, cut labels | Medium | Corrected | Script, eye light and dark, simulated board |
| Digital Twin (`twin`) | Protection claims, cut readouts, overlapping markers | High | Interface only; model, materials and rendering unchanged | Script, eye light and dark, 3D opened 5 times |
| Diagnostic Summary (`workflow`) | Old forecast shown as current, repeated text, simulated time | High | Corrected | Script, eye light, chart tools |
| Anomaly Detection (`diagnostics`) | Contrast, simulated time, raw codes | Medium | Corrected | Script, eye light and dark, chart tools |
| Failure Prediction (`predictions`) | Old forecast shown as current, forecast origin | High | Corrected | Script, eye light |
| Root Cause Analysis (`tests`) | Wrong "most likely cause", SIM badge on unknown | High | Corrected | Script, eye light and dark |
| Action Recommendations (`interventions`) | Repeated text, badge contrast | Medium | Corrected | Script, eye light |
| Recovery Verification (`recovery`) | Cut selector, unnamed inputs, simulated time | Medium | Corrected | Script, eye light |
| Continuous Intelligence (`learning`) | Overflowing status text, stacked icon | Low | Corrected | Script, eye light |
| Performance Evaluation (`evaluation`) | SIM badge on unknown | High | Corrected | Script, eye light |
| Edge Neural AI (`edgeai`) | Clipped scenarios, invisible scores, meter label | Medium | Interface only; no model or threshold change | Script, eye light and dark |
| Scenario Studio (`scenario`) | Cut selects, uneven columns, stream label | Medium | Corrected | Script, eye light and dark, flow |
| Lab (`lab`) | Long table, codes, form alignment | Medium | Corrected | Script, eye light and dark |
| Data Engineering (`data`) | Plurals, wrapped hashes, column alignment | Low | Corrected | Script, eye light; pipeline, SQL and dataset build with synthetic data |
| Recordings (dialog) | Colours, dialog behaviour, exclusion labels | High | Corrected | Eye light and dark; no import of a file |
| Copilot (panel) | Focus, squashed icon, wrapped title | Medium | Corrected | Eye; long answer and error with mocked responses; language model disabled |
| Hardware: Connections | False "none" before the first read, sentence joins | Medium | Corrected | Script, eye, simulated board |
| Hardware: Hardware tab | Overlapping names | Medium | Corrected | Script, eye |
| Hardware: Pin Mapping | Protection claims, captions under controls, small axis control | High | Interface only; geometry unchanged | Script, eye light and dark, 3D opened 5 times |
| Hardware: Calibration | "Safety limits" | High | Corrected | Script |
| Hardware: Motor configuration | Wrong values and protection claims | High | Corrected in backend and interface | Script, eye light and dark, backend test |
| Hardware: Peripherals | Buzzer and stop texts | High | Corrected | Script, eye |
| Hardware: Diagnostics | Wide rows, cut audit text | Medium | Corrected | Script, eye |
| Firmware Manager (`firmware`) | False first state, small controls, cut names | High | Corrected | Script, eye light and dark; no build and no flash |

## 10. Not inspected or not exercised

- Firmware jobs while building, flashing or failed. The import of a recording file. The history, reports and models views of the Copilot. The detail of a created Lab session.
- The twin's replay, exploded and section views, and the loss of the graphics context.
- The interface for a real viewer account: the 403 answer was injected into an administrator's session.
- The overspeed banner in a browser (unit test only).
- Every single button: the sweep clicks at most 10 controls per page plus the chart tools, and blocks writes.
- The interface with real hardware: NOT VERIFIED.

## 11. Remaining limitations

Interface:
- The 3D toolbar needs several rows at 1366 px, and its readout cards cover part of the model.
- There is empty space beside some Live Monitor charts, and seven charts in three columns leave a gap.
- The Physical-mode header wraps into two rows near 1240 px width.
- Some disabled buttons show no reason beside them (for example "Record observation" and "Enrol a key").
- The diagnostic timeline is requested twice when the Diagnostic Summary opens.
- The page can move once when the web font arrives. The font comes from Google Fonts, as before this phase.
- Simulator parameters are shown by their identifiers.

Backend and firmware, reported and not changed because they are outside this phase:
- **For a separate hardware review:** the firmware source accepts SET_RAMP from 0.001 up to 3.0e38 %/s (`control/commands.cpp`). A very high ramp no longer limits anything: the duty then reaches
  its new value in one control cycle. What this means for current, supply and mechanics of the real motor is NOT VERIFIED. No range was changed. Reported ramps also make the board's lines longer; the source gives a line 320 bytes and drops a line
  that does not fit. The compiled core stayed at 250 bytes or less on the computer even at 3.0e38. On a real board this is NOT VERIFIED.
- The Action Recommendations page reports "Configured simulated ramp rates" after a simulated SET_RAMP, but the code only stores the value and does not pass it to the simulator. Manual Control in Simulation does apply it.
- Some assessment sentences from the backend are long and mention an internal page name ("Page 4 handoff").
- `safety/trip_guidance.py` and several firmware comments still describe trips. The comments are visible in the Code Editor.
- The prediction for the power band can send an upper value below the lower one.

## 12. Final corrections after the review

### SET_RAMP and the invalid readings

- **What failed:** not the motor simulation. `parse_frame` (`device/wire_protocol.py`) allowed a reported ramp of 0 to 1,000 %/s and refused the **whole** measurement frame above that. Speed, current and voltage are in the same frame, so
  they went stale. The command contract allows 0.001 to 1,000,000,000 %/s in the backend and up to 3.0e38 in the firmware, so an accepted command could remove the readings. The configuration frame had the same fault above 1,000,000.
- **Evidence:** the compiled firmware core gave correct frames for every ramp from 300 to 3.0e38, and the Python simulator stayed finite. With the old parser, the new tests fail for each value above 1,000.
- **Correction:** the reader accepts a ramp up to the largest 32-bit number. Negative, infinite and non-numeric values are still refused. The simulated device now uses the firmware's range, and the simulator refuses a number that is not
  finite and keeps its state.
- **Not changed:** command ranges, routing, firmware, and every ramp that was valid before. No operating limit was added.
- **This reader is shared:** it also reads frames of a real board. Only the reading of a reported value changed.
- **Checked through the interface of the simulated board:** 100,000,000, 1,000,000,000 and 300 %/s at 40 % duty gave about 1,800 rpm, 1.35 A and 23.59 V, all valid. Infinity and a negative ramp were refused (422) and changed nothing.
- **Tests:** 35 new cases: reading of frames, refusal of impossible values, readings of the simulated board, finite and plausible values, equal results for equal seeds, and an unchanged simulation after a refused command.

### Pin Mapping at 800 px

The stage had a fixed height, and toolbar, parts list and legend took most of it. It now grows with what covers it and keeps at least 300 px of the bench free. In full screen the sheets take a share of the screen, as before.
Measured at 800 x 1100 in light and dark, with the parts list, the details of a part, the closed list and the Engineering table: 333 to 465 px free, canvas as large as the stage, no sideways scrolling, every visible control inside the
stage and not covered, no console error. Also measured at 620 px (316 px or more free) and at 1366 px (stage size unchanged). The 3D engine and the models were not changed.

### A test that proved nothing

The browser check "Escape closes the details" in the Pin Mapping used a control name that does not exist and ignored the failed click, so it passed without testing. It now requires the details to be open first, and passes.

### Results

| Check | Result |
|---|---|
| Backend tests that use the frame reader, the simulated device or the simulator (44 files) | 899 passed |
| Firmware contract tests on the compiled core | 16 passed |
| Frontend tests of the Pin Mapping and of the interface quality (11 files) | 218 passed |
| Browser: 3D views, with the new checks at 800 px | 23 of 23 passed |
| Browser: navigation and manual control on the simulated board | 71 of 71 passed |
| Production build | Succeeded |

The complete frontend and backend suites were not run again on the computer. The results in section 8 are from before these corrections. The CI runs its own suites on the pushed commits.

## 13. Data isolation and repository state

A checksum list of the production data folder was made before the first test and compared at the end.

- 3,458 files. None was added or removed. At 01:10, after most of the tests, none had changed.
- **Four files changed between 01:18:05 and 01:18:53:** `action_recommendations.json`, `diagnostic_investigations.json`, `prediction_history.json` and `recovery_verifications.json`. Nothing was restored, changed or deleted. A second
  investigation gave this:
  - **Origin: most likely the running application.** No test was found that could have written them. This is concluded by exclusion, not read from a request log.
    - The isolated backends write files with other names (`predictions.json`, `recovery.json` and others) into their own folders, and those files were found there.
    - The complete request log of the isolated simulation shows one start (another scenario, 1,200 rpm), two clock commands, six what-if calculations and one device command, which has no device in that stack. Its own files hold only
      that run. The isolated simulated board has no simulated forecast at all. The records in question are from a simulation at 1,500 rpm.
    - Only browser checks against the isolated addresses ran in that minute, and no test suite.
    - Supporting only: the application wrote the same files four seconds after its own start on 23 December at 22:26:43, the numbering continues, and its earlier runs had the same speed.
  - **Not established: who or what started it.** The application keeps its audit log in memory, its output was not saved to a file, and the computer was restarted at 12:02. The change falls inside the time of one browser check
    (01:17:46 to 01:19:14). No connection was found, but the coincidence is stated here.
  - **The earlier contents cannot be restored exactly.** The copies kept were made at 01:25, after the change. Of the state before it only size, time and checksum exist, and no file with those checksums was found. The change also removed
    records: most lists in these files have a fixed length and are full (for example 120 recommendations, 80 investigations, 80 recovery records), so new records push out the oldest.
- All 3,458 files were compared again after the final corrections. Only these four differ from the first list, and they are the same as the copies kept.
- The 20 contaminated Physical models are still quarantined. The 7 recordings of mixed origin are still excluded. No production warehouse exists.
- No test was found to have reached the running application, its data or its credentials.
- One test fault is on record: a probe sent an extreme ramp value to the **simulated** board, which made its readings invalid for 55 minutes. Results of the board from that time were discarded and measured again after a restart.
- Screenshots and measurement files are kept outside the repository.
- After that, the smoke test, the interaction checks and the regressions were run again. No file changed during them.
- No package was added or removed.

## 14. Changed files

105 files, including this report. New: `ui-audit.mjs`, `ui-interactions.mjs`, `torqva_ui_quality.test.jsx` and this report.

| Folder | Files |
|---|---|
| `backend/tests` | test_torqva_hardware_manager.py, test_torqva_p16_serial.py, test_torqva_physics_engine.py, test_torqva_prediction_engine.py |
| `backend/torqva/device` | hardware_config.py, hardware_registry.py, wire_protocol.py |
| `backend/torqva/intelligence` | diagnostics.py |
| `backend/torqva/safety` | limits_manager.py |
| `backend/torqva/simulation` | sim.py, simdevice.py |
| `backend/torqva/telemetry` | device_status.py |
| (root) | CHANGELOG.md |
| `docs` | README.md |
| `docs/reports/ui-ux-quality-v1` | REPORT.md |
| `frontend` | index.html |
| `frontend/e2e` | README.md, ui-audit.mjs, ui-interactions.mjs |
| `frontend/src` | main.jsx |
| `frontend/src/access` | Login.jsx |
| `frontend/src/app` | TorqvaApp.jsx, torqva.css |
| `frontend/src/app/styles` | anomaly.css, assurance.css, diagnostics.css, edge_ai.css, firmware.css, hardware.css, investigation.css, layout.css, learning.css, monitoring.css, recommendations.css, recovery.css, refine.css, system.css, twin-sim.css |
| `frontend/src/components` | components.jsx |
| `frontend/src/control` | MotionPanel.jsx |
| `frontend/src/device` | wifiProvisioning.jsx, wirelessWorkspace.jsx |
| `frontend/src/firmware` | EditorTab.jsx, FirmwareManager.jsx |
| `frontend/src/hardware` | Calibration.jsx, ConnectionsTab.jsx, DiagnosticsTab.jsx, MotorConfig.jsx, Peripherals.jsx |
| `frontend/src/hardware/pin3d` | Pin3D.jsx, engine.js, scene.js |
| `frontend/src/pages/data` | DataPage.jsx, QueryTab.jsx, data.css |
| `frontend/src/pages/diagnostics` | AnomalyDetectionPage.jsx |
| `frontend/src/pages/edge_ai` | AcousticLevels.jsx, EvaluationTab.jsx, charts.jsx |
| `frontend/src/pages/evaluation` | PerformanceEvaluationPage.jsx |
| `frontend/src/pages/interventions` | ActionRecommendationsPage.jsx |
| `frontend/src/pages/investigation` | DiagnosticInvestigationPage.jsx |
| `frontend/src/pages/physical` | physical.jsx |
| `frontend/src/pages/predictions` | FailurePredictionPage.jsx |
| `frontend/src/pages/recovery` | RecoveryVerificationPage.jsx |
| `frontend/src/pages/simulation` | engineLab.jsx, lab.jsx, liveSensors.jsx, overview.jsx, pages.jsx, pipeline.js, scenario.jsx, scenarioEditor.jsx, simEngine.css, twin.jsx |
| `frontend/src/pages/workflow` | coordinator.jsx, summary.jsx |
| `frontend/src/safety` | alarmContext.jsx, limits.jsx |
| `frontend/src/shared` | charts.jsx, recording.css, recording.jsx, twin.jsx, twinParts.js, twinPhysMap.js, windows.jsx |
| `frontend/src/shared/copilot` | Copilot.jsx |
| `frontend/src/shared/twin3d` | viewport.jsx |
| `frontend/src/shared/v2` | blocks.jsx, v2.css |
| `frontend/src/shared/viz` | charts.jsx, scale.js, viz.css |
| `frontend/src/telemetry` | DeviceLive.jsx, devicePresentation.js, useDeviceStream.js |
| `frontend/src/tests` | torqva_features.test.jsx, torqva_physical.test.jsx, torqva_ui_quality.test.jsx |
| `frontend/src/tests/fixtures` | hw_descriptor.json, hw_motor.json, hw_motor_good.json, hw_peripherals.json, hw_peripherals_fault.json, hw_peripherals_good.json |

## 15. List of the medium and low defects

The high ones are in section 3. Each line is one defect after merging duplicates; a line can cover several places with the same cause.

### Medium (48)

Shell and shared parts:

1. Leaving a limit field saved it again; Enter saved twice; a refused value stayed on screen.
2. Recording indicator and dialog frame used undefined colours in the light theme.
3. The environment sentence in the header was cut.
4. Dark theme: the selected segment looked like the others.
5. Menu group buttons, badges and chips: 14 px targets, 10 px text.
6. Links, sort buttons and terminal buttons: targets of 17 to 22 px.
7. The STALE chip had too little contrast (4.36:1).
8. Charts: the last time label was cut.
9. Charts: the hover tooltip covered the pinned popover.
10. A page that could not be loaded replaced the whole application and printed the error.
11. Dark flash on a first visit.
12. HTTP errors were shown as loading or as no simulation.
13. Closing the menu drawer lost the keyboard focus.
14. At 1366 x 768 the menu was taller than the screen.
15. Simulated seconds were drawn as clock times and exported as 1970.
16. Axis text too small in small charts.
17. Too little contrast in heatmaps, the dark button hover, dark rank badges and the "measured" badge.

Overview, Manual Control, Live Monitor:

18. Physical Overview: readiness tiles cut, raw codes.
19. Offline: an enabled speed button beside a disabled START without explanation.
20. The colour rule for speed read like a firmware trip.
21. Live Monitor, Simulation: chart grid of three and one, endless timeline.
22. Live Monitor, Physical: large empty boxes; all health marks looked alike.
23. Simulation control always said "Backend live stream".
24. A late answer to a speed request covered a later STOP.
25. The sample table showed a dash for readings that existed.
26. Overview said "live (simulated)" while the simulation was paused.

Intelligence pages:

27. Repeated sentences, raw codes and run-on text on five pages.
28. Recovery Verification: cut selector, two unnamed inputs.
29. Failure Prediction: forecast drawn from the wrong starting time.
30. Evidence graph, lifecycle dots and legend: contrast from 1.55 to 3.9:1; search without a name.

Engineering, hardware and Copilot:

31. Peripherals: a software STOP was described as the protection in use.
32. Hardware strip: "none" before the first read.
33. Hardware tab: overlapping names.
34. Diagnostics and RFID: rows too wide, cut audit text.
35. Edge Neural AI: scenario list clipped by its own box.
36. Edge Neural AI: styles leaked into the availability card.
37. Edge Neural AI: threshold label cut and faded.
38. Edge Neural AI: empty charts without a reason.
39. Edge Neural AI: off-scale scores invisible, methods told apart by colour only.
40. Scenario Studio: cut selects, very uneven columns.
41. Lab: a 62-row table dominated, unlabelled step marker, raw codes.
42. Copilot: focus not returned on closing.

Digital Twin and Pin Mapping:

43. Component names cut.
44. Readout values cut.
45. Markers on top of each other.
46. Bench and captions drawn under the controls.
47. Side tabs cut at 1366 px.
48. A component label covered another.

### Low (32)

Shell and shared parts:

1. Recordings with mixed clocks showed a duration of 498,611 hours.
2. Sign-in: simulation banner in Physical mode, stray line.
3. Overview tiles split three and two with a hole.
4. Label and value far apart in wide cards.
5. Narrow column at 3840 px, very long lines.
6. A gear icon opened the hardware list.
7. Text said "over USB" for every connection.
8. The heatmap scale put the smallest value beside the largest.
9. Number columns and headings aligned differently.
10. Four tiles split three and one in narrow windows.

Intelligence, engineering and Copilot:

11. Diagnostic Summary: two buttons to connect the device.
12. Anomaly Detection: the threshold line looked like a signal.
13. Continuous Intelligence: status text overflowed, icon stacked above its text.
14. Forecast legend did not state the width of its band.
15. Edge Neural AI: user data requested twice.
16. Edge Neural AI: legend wrapping, centred text, 23 px sort button.
17. Data Engineering: "1 rows", wrapped hashes.
18. Copilot: squashed send icon and status dot, wrapped title.

Hardware and firmware:

19. Connections: duplicate ids, joined sentences.
20. Motor controller step could show "null %".
21. Code Editor: 23 px close button, cut names, repeated suffix.

Digital Twin and Pin Mapping:

22. Alert mark of 10 px with a contrast of 2.33:1.
23. Stray dividers between tool groups.
24. "Open page" with a 20 px target, a full stop wrapped alone.
25. A raw code in the summary.
26. Axis control and legend button too small.
27. Pin Mapping at 800 px: stage mostly covered (completed in section 12).
28. Escape did not close the selection details.
29. Uneven gap under the replay bar.
30. Pin Mapping, Engineering: the search field was as wide as the scrolling table and ran out of view.
31. Pin Mapping: the arrow of the quality selector covered its text.
32. The simulated device accepted a ramp of infinity or above the firmware's range; the simulator turned an invalid number into the slowest ramp instead of refusing it.
