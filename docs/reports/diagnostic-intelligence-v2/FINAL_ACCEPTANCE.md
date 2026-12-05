# Diagnostic Intelligence V2.0: final acceptance report

Date: 2026-12-05. Branch `cleanup/no-legacy`. Nothing is staged, committed or pushed (real index: 0 staged files). `REPORT.md` in this folder is the earlier report and was not edited.

**This report does not declare physical deployment readiness.** No serial port was opened, no firmware flashed, no OTA run, no physical motor operated. Every browser run used the isolated review stack (backend :8012 with temporary state, Vite :5181) in Simulation mode, or a mocked device at the network layer for the physical contracts. Port 8000 (the owner's backend) was not running during this work and was never touched. The firmware hardware acceptance, sensor, Wi-Fi migration and motor acceptance requirements remain separate and open.

Labels used: **IMPLEMENTED** (code exists), **SOFTWARE-VERIFIED** (run in this work; result stated), **PARTIALLY VERIFIED** (some of it run; the gap is stated), **NOT VERIFIED** (not run, or not checkable without hardware).

## 1. Requirement status

| # | Requirement | Status | Evidence |
|---|---|---|---|
| 1 | Failure Prediction: Continue / Reduce speed / Stop what-ifs in the upper workspace, interactive, with consequences, assumptions and uncertainty; no physical command from a preview | IMPLEMENTED, SOFTWARE-VERIFIED | `ScenarioExplorer.jsx`, 7 jsdom tests; browser scenarios A and B (selecting a scenario changes the reading, each shows assumptions and uncertainty; no device write). Reuses the existing `POST /prediction/what-if` (read-only). Detailed matrices stay below under Detailed engineering evidence. |
| 2 | Root Cause Analysis: status labels, matrix legend, cell meanings, tooltips | IMPLEMENTED, SOFTWARE-VERIFIED | `causeStatus.js` (4 tests), 3 page tests, keyboard walk in `dv2-a11y.mjs` (Enter opens the cell explanation). "Confirmed" appears only for the backend's `CONFIRMED`. The fault knowledge graph and every investigation control are unchanged. |
| 3 | Recovery Verification: three independent assessments; `NOT_COMPARABLE` kept | IMPLEMENTED, SOFTWARE-VERIFIED in simulation; device-command path covered by unit test only | Section 5. The recovery algorithm is not weakened. |
| 4 | Browser end-to-end A to N | SOFTWARE-VERIFIED for A, B, D, E, J, K, L, M, N (Simulation) and C, F, G, H, I (mocked device). C, F, G, H, I are NOT VERIFIED against a real device. | Section 2. |
| 5 | Corrective-action execution review | SOFTWARE-VERIFIED. Physical STOP latency: NOT VERIFIED. One open owner decision (STOP can queue). | Section 4. |
| 6 | Visual and interaction verification | PARTIALLY VERIFIED | Section 3. Two contrast classes found and not fixed. |
| 7 | Performance profiling | SOFTWARE-VERIFIED for the numbers stated; no baseline, so no before/after | Section 6. |
| 8 | Development launcher failure | Diagnosed; owner's stack not restarted | Section 9. |
| 9 | Final regression | SOFTWARE-VERIFIED. Real-tree integrity fails for a known reason. | Section 7. |
| 10 | Final independent review | Done; findings addressed | Section 8. |
| 11 | This report | Done | |

## 2. Browser end-to-end, exact results

Scripts: `frontend/e2e/dv2-scenarios.mjs` (Simulation, 71 checks), `frontend/e2e/dv2-physical.mjs` (mocked device, 40 checks), helpers in `dv2-lib.mjs`, `dv2-prep.mjs` (prepares an abnormal simulated state for the screenshot sweep). Results are in `e2e/scenarios-sim.json` and `e2e/scenarios-physical.json`.

**Simulation: 71 passed, 0 failed.** Fresh review backend each run.

| Scenario | What it covers | Result |
|---|---|---|
| A normal operation | Page 1 shows the backend condition, no invented issue; Page 2 says no abnormality; Page 3 previews three futures and sends nothing | 6 / 6 |
| B abnormal behaviour | Pages 1 to 5 chain by their primary actions; the shared context holds IDs only and the incident id is the registry's unique id across four page changes; nothing reached the device command path | all passed |
| D action approved, slower operating point | Real approval; Page 6 shows A, B, C; the page classification equals the backend's; headline block has no incident mismatch and its next step agrees with card C; card A says the requested speed was reached, labelled simulated | all passed |
| E action that does not fix the fault | A manual action is recorded through the real Page 5 control; the outcome is not called recovered; the next step goes back to Root Cause Analysis, not to learning | all passed |
| J sensor dropout | Pages 1 and 2 do not report normal when sensors are missing | 3 / 3 |
| K historical incident | Selecting a past incident keeps it by id, across a refresh, on Root Cause Analysis, and sends nothing to the device | 6 / 6 |
| L physical/simulation isolation | Physical pages request **no** simulator endpoint (`/status`, `/telemetry`, `/incidents`, `/decisions`, `/predictions`, `/commands`, `/outcomes`, `/cases`, `/log`, `/prediction-checks`, `/simulation/*`, `/evaluation/latest|c2c4`); a positive control shows the same pattern matches 20 requests in Simulation mode, so the result is not vacuous | passed |
| M learning evidence | Matrix separates verified physical from simulation; no model activated automatically; physical accuracy shows "Unavailable", no invented figure | all passed |
| N navigation | Incident survives a refresh; Back and Forward restore pages and keep the incident; Edge Neural AI opens independently from the sidebar; a direct link in a new tab finds the open incident; no command from a direct link | all passed |
| whole run | No page error or console error; **no write to the device command path** in the whole run | passed |

**Mocked device: 40 passed, 0 failed.** The browser is the real page on the review stack; `/device/*`, the recommendation state and the WebSocket are answered by the script, so nothing can reach a port or a motor.

| Scenario | Result |
|---|---|
| C reduction 1,480 to 1,000 rpm | Exact preview (`SET_SPEED`, 1,000 rpm); a double click sends exactly one `SET_SPEED 1000`; the action record carries `command_id` 41 and claims no execution state of its own; after the mocked log reports EXECUTED and the measured speed settles at 1,012 rpm the page reports "Target reached"; a reload does not replay the command |
| F motor already stopped | Apply disabled with the reason ("would START it"); a forced click sends nothing |
| G stale recommendation | A replaced recommendation cannot be sent and says why; a motor stopped after the page drew closes the button and nothing is sent. The click-time revalidation itself is proven by the jsdom test (a disabled button never fires a click, so the browser check shows the closed button, not the revalidation) |
| H communication loss | A request that left without an answer is "execution uncertain", no second send is offered, exactly one request was made, no record claims execution, a reload does not resend |
| I STOP during execution | While the reduction is in flight the apply button is closed and STOP stays enabled; STOP was sent without waiting for the pending reduction; no motion command followed. The 855 ms recorded includes a fixed 800 ms wait and is **not** a STOP latency |

Limits of this evidence:
- The simulation scenario D reduces to **1,036 rpm** (the simulator's own 70% rule), not 1,000 rpm. The 1,000 rpm case is covered by the backend unit test (`test_torqva_recovery_engine.py`, command 9, `SET_SPEED` 1,000, executed, after-median within 40 rpm of 1,000) and by mocked scenario C.
- Scenario E is a manual action at the same speed. A speed reduction cannot tell D from E in the engine, because both come out `NOT_COMPARABLE`; E tests a different thing (an action that did not change the operating point, classified Deteriorated by the engine in this run).
- The brief's example figures (vibration 0.86 to 0.28 g RMS) were not reproduced. The measured simulation values are below.

## 3. Visual, interaction and accessibility

**Sweep (final, after every fix):** 8 pages x 2 themes x 3 sizes (1440x900, 1024x768, 390x844) in Simulation = 48 shots; 8 pages x 2 themes x 2 sizes in Physical (offline states) = 32 shots. 0 horizontal overflow, 0 progress trackers, 0 console or page errors, no non-GET request other than the read-only what-if. Screenshots: `screenshots/final-sim/`, `screenshots/final-phys/`; scenario shots in `e2e/`.

**Audit (`e2e/dv2-a11y.mjs`, both themes, all eight pages; results in `e2e/a11y-audit.json`):**

| Check | Result |
|---|---|
| Controls without an accessible name | 0 on every page, both themes |
| Large charts without a name | 0 |
| Keyboard focus indicator (40 Tab stops per page, after the ring animation) | 0 missing |
| `<details>` expanders toggle by mouse and by Enter | all tested toggled by both (up to 8 per page) |
| Scroll regions not reachable by keyboard | 0 (the four Page 6 tables were fixed) |
| Evidence matrix by keyboard | cells focusable, Enter opens the explanation, each cell has a text label, the legend names all four meanings in text |
| Loading / empty / error / offline / stale states | covered by existing component tests, the Physical offline sweep and scenarios F, G, H, J; no separate new state audit was run: PARTIALLY VERIFIED |

**Defects found and fixed (each demonstrated, not guessed):**
1. **No keyboard focus ring on any text, number or password input app-wide.** `refine.css` reset `box-shadow` with the same specificity as the shell's focus rule and came later. A focus rule was added after it.
2. Page 6 checklist stage tiles were squeezed to about 110 px in the narrow card, clipping "Sustained Stabilit" and "NOT_COMPARAB". The grid now wraps by available width.
3. Horizontal overflow of 188 px at 390 px on Action Recommendations: a grid item in the shared engineering block defaulted to `min-width: auto`. One rule in `v2.css`.
4. Four Page 6 horizontally scrolling tables could not be scrolled by keyboard; they are now focusable named regions.
5. Dark-theme primary button text was 4.44:1 on its fill; `--tq-accent-solid` moved from `#3B6EF5` to `#3A6BF0` (4.62:1, computed).

**Found and NOT fixed (global tokens, changing them alters the approved palette everywhere):**
- Light theme: 13 px chip and status text at 4.26:1 (AA needs 4.5:1), 16 text runs on Root Cause Analysis, Continuous Intelligence, Performance Evaluation and Action Recommendations.
- Sidebar group labels (10 px) at 4.41:1 in the light theme and exactly 4.50:1 in the dark theme.
- The dark primary button hover colour (`#5280F8`, white text) computes to 3.62:1. The audit does not hover, so this is a computation, not a measurement.
- Contrast is an estimate from computed colours against the nearest opaque ancestor background, not a certification.

**An honest tension, not changed:** on Page 6 the engine's criterion "Shaft speed restoration and stability" shows FAILED when the speed was deliberately reduced. Card C says the speed is not raised just to obtain a comparable reading, but the criterion text reads as if it should be. The criterion belongs to the recovery engine and was not altered.

## 4. Corrective-action execution

Reviewed with no new motor-control architecture, interlock, approval or readiness blocker.

| Property | Evidence |
|---|---|
| Recommendation-to-command association (the A/B regression) | `dv2_action_plan.test.js` (20) and `dv2_action_executor.test.jsx` (16) keep it covered; the executor remembers `commandRecommendationId` separately from the selection |
| Duplicate prevention | jsdom (double click) and browser scenario C (`dblclick`, one POST) |
| Stale handling | planner blocks replaced recommendations; revalidation at click time (jsdom); scenario G |
| Acknowledgement and execution status | read from the bridge's command log, never from the page |
| Target reached | computed (no firmware at-target flag exists): setpoint equals target and the measured speed is within `max(40 rpm, 3%)`; fresh measured speed required |
| Failed and uncertain states | scenario H; an unanswered request is never resent |
| Concurrent manual control and STOP handling | a newer STOP supersedes the reduction in the status (jsdom); STOP is never held behind a pending reduction **in the page** (scenario I) |
| No unintended restart | with the drive IDLE the reduction is not offered, because firmware `SET_SPEED` on an idle drive would start it (scenario F) |
| No replay of an unresolved command | reload after executed (C) and after uncertain (H): request count unchanged |

**Software-level STOP contention (measured, not a safety claim).** `scripts/development/measure_stop_contention.py` runs `DeviceBridge.request_command` with an in-memory transport (no port) and times a STOP in-process, 7 repeats each (`e2e/stop-contention.json`):

| Case | Median | Max |
|---|---|---|
| STOP alone | 0.033 ms | 0.656 ms |
| STOP while a `SET_SPEED` waits for an idle session renewal | 1,364 ms | 1,381 ms (bound `SESSION_RENEWAL_WAIT_S` = 1.5 s) |
| STOP while a transport write takes 300 ms | 604 ms | 605 ms (includes STOP's own injected 300 ms write, so the queueing share is about 300 ms) |

**Finding, open owner decision:** `request_command` holds `_manual_lock`, so a STOP issued while another command is inside the lock **waits for it**. The STOP is therefore not unqueued: after an idle session renewal began, it can wait up to about 1.4 s in software before reaching the wire. The code path is unchanged (changing a motor-control lock is not in scope and would need bench validation). A comment in `control/manual.py` that said nothing could delay STOP was corrected to say this, and `test_stop_queues_behind_a_command_waiting_for_session_renewal_for_a_bounded_time` pins the measured bound. Physical STOP latency (USB or Wi-Fi transport, firmware loop, driver stage, mechanical stop) is **NOT VERIFIED**. A grep of code and docs found no claim that physical STOP is never queued or has zero latency; the "STOP never queued" statements in the older progress and audit documents refer to the simulation service lock.

## 5. Recovery interpretation

Measured simulated run (scenario D, simulated `REDUCE_SPEED` to 1,036 rpm after an imbalance fault): speed 1,480 to 1,036 rpm (-30.0%), vibration 0.27 to 0.14 g RMS (-49.5%), current 1.17 to 0.93 A, 141 s and 142 post samples. Engine verdict: **`NOT_COMPARABLE`** (different operating condition), 2 of 3 criteria satisfied, never "recovered", not offered as learning evidence.

- **A, corrective action:** "Carried out in the simulation, target reached. Requested 1036 rpm. Measured after the action: 1036 rpm. Within 40 rpm of the request." Labelled as saying nothing about the physical motor. For a device command the same card says Executed / target reached or not, and never claims a target when the drive did not report running the command.
- **B, observed sensor response:** descriptive only ("Vibration decreased from 0.27 to 0.14 g (-49.5%)") with the caveat that it is not proof of recovery or causation.
- **C, engineering classification:** the engine's own word, then "Vibration has decreased at the lower operating speed. The underlying fault has not been confirmed resolved. Recovery cannot yet be confirmed ... Keep monitoring. Compare again when a validated healthy reference exists for the new operating condition. The speed is not raised just to get a comparable reading." It never promotes a result: `engineeringAssessment` can only restate or soften, never raise, the backend verdict.

Defects found by the browser run and fixed (all in software, none loosen the engine):
- A simulated command carried no intervention time, so Recovery Verification stayed at "waiting for post-intervention readings" forever. The command record now persists `sent_at` and `acked_at`, and the list entry carries the simulation-clock time. After the fix the engine reaches its real verdict.
- The same entries carried the pipeline's ambiguous `INC-001`, which made the headline print a false "Incident mismatch" twice. They now carry the registry's unique incident id (the signature `<session>:<pipeline id>` is looked up; an unmapped id is passed through unchanged, never invented).
- The headline "Next" read "Candidate evidence recorded for Continuous Intelligence review" for `NOT_COMPARABLE`, contradicting card C. It now says to keep monitoring and compare against a validated healthy reference; the candidate-evidence wording remains for the verdicts that earn it. Old "Page 4/5/7" wording in the text the user sees was replaced by page names.
- Page 6 overwrote the shared incident with the incident of whichever action it opened on (an earlier incident's action). It now adopts that incident only when none is selected.

## 6. React and performance profile

Script `e2e/dv2-perf.mjs`; numbers in `e2e/perf-profile.json`. **Vite development build of React** (absolute render times are inflated versus production); **no earlier baseline exists, so no before/after, no percentages.** Render time comes from React's own commit timing through the DevTools commit hook.

| Page | Click to heading | Click to populated main | Commits / render ms in the first 3 s | Requests in 3 s (duplicate GETs within 1 s) | Idle, 10 s: commits / render ms / requests |
|---|---|---|---|---|---|
| Diagnostic Summary | 63 ms | 65 ms | 5 / 15 | 22 (0) | 14 / 51 / 77 |
| Anomaly Detection | 40 | 97 | 8 / 68 | 25 (0) | 14 / 67 / 68 |
| Failure Prediction | 42 | 91 | 16 / 102 | 32 (0) | 21 / 121 / 90 |
| Root Cause Analysis | 46 | 79 | 10 / 70 | 27 (0) | 16 / 77 / 82 |
| Action Recommendations | 40 | 100 | 8 / 43 | 24 (0) | 14 / 74 / 72 |
| Recovery Verification | 54 | 113 | 10 / 42 | 25 (0) | 17 / 96 / 84 |
| Continuous Intelligence | 42 | 66 | 8 / 36 | 25 (0) | 15 / 64 / 81 |
| Performance Evaluation | 38 | 64 | 9 / 31 | 26 (0) | 16 / 41 / 83 |

- No long task (over 50 ms) in any navigation or idle window. Sidebar navigation stays within about 115 ms to a populated page.
- Idle request volume is the shell-level Simulation-mode poll (`/status`, `/telemetry`, `/incidents`, `/decisions`, `/predictions`, `/commands`, `/outcomes`, `/cases`, `/log`, `/prediction-checks`, about 0.7 Hz each) on every page, plus the page's own state route. Physical mode requests none of these. It is existing behaviour, not something this work added, and was not changed.
- Failure Prediction has the most commits (16 in 3 s, 21 idle per 10 s). It was not optimised: nothing here shows user-visible cost, so no change was made.
- Large-matrix rendering: the evidence matrix (27 cells) and the risk heatmap render inside the navigation windows above without a long task.
- WebSockets: 2 opened, 0 closed across the run: the app's `/api/torqva/ws` and the Vite hot-reload socket (development server only; its query token is not recorded). No socket was opened per page visit.
- Heap after a forced collection, four full cycles of the eight pages: 26.1, 26.1, 28.3, 26.5 MB. No growth trend; this is evidence for the absence of a large leak, not proof.

## 7. Regression, exact counts

| Suite | Result |
|---|---|
| Frontend `npx vitest run` | **62 files, 715 tests passed**, 0 failed (712 at the start of this work) |
| Frontend `npx vite build` | built successfully |
| Firmware `pio test -e native` | **302 test cases, 302 passed** (no firmware source changed in this work) |
| Firmware harnesses | `pio run -e fitl` and `-e edge_host` rebuilt after the native run; both `program.exe` present, so the p14 and p18 tests did not skip |
| Backend full `pytest tests -q -rs` (run before the last `recovery.py` edits) | **1,901 passed, 1 skipped, 1 failed** in 865.59 s |
| Backend after the last `recovery.py` edits | `test_torqva_recovery_engine.py` 15 passed; the other 28 test files that mention recovery: **613 passed, 1 skipped** |
| Browser | simulation 71 / 0, mocked device 40 / 0, accessibility 6 / 0 checks (section 3 for the audit table), sweeps 80 shots with 0 overflow |

- The one skip is `test_torqva_laptop_follow.py:494` (POSIX permission bits do not apply on Windows).
- The one failure is `test_repo_integrity.py::test_this_repository_passes_every_integrity_check`, on the **real tree**: 4 errors, all `source_doc_paths`, because tracked files (`test_torqva_copilot_correctness.py`, `scripts/development/copilot_eval.py`, `make_copilot_gold.py`) name `docs/eval/copilot/*`, which is untracked. With a **temporary index** (`git add -A` into a copy of the index, real index untouched) the same check reports **0 errors**, 15 review items, 0 stale allowlist entries. No integrity rule or allowlist was changed to hide this. It resolves when `docs/eval/copilot/` is tracked.
- Hazards checked: no 0x08 byte in any modified or new file. (One earlier test of mine had a `\b` turned into 0x08, which made its assertion vacuous; it was found by this scan, repaired, and the test passes with a real `\b`.) Every backend file edited was compile-checked before saving.
- Graphify: `graphify update .` and manifest saved after the last code change.

## 8. Final independent review (advisor)

Findings and what was done:
1. Page 6's headline contradicted cards A, B, C (false incident mismatch, wrong next step, old page numbers) while the checks read only the verdict and the cards. **Fixed at the source** (section 5); e2e now asserts on the headline block; backend test added for the id mapping and the simulated command fields.
2. The physical/simulation isolation check looked for a URL prefix the simulator does not use. **Fixed**: the check now uses the simulator's real endpoint list and has a positive control (section 2, L).
3. Two performance numbers were artefacts (`networkidle` returns at once on a hash navigation; "0 duplicate requests" was vacuous). **Fixed**: a fixed 3 s window after the click and a populated-content time; WebSocket URLs identified.
4. Card A in Simulation never showed "target reached". **Fixed** (section 5), with 1 new jsdom test.
5. Contrast: misses had been moved to a separate count rather than fixed. **Partly fixed** (the dark primary button), the rest listed above as found and not fixed; the audit was re-run after the keyboard fix.
6. Report wording: STOP queueing recorded as an owner decision (section 4); the 604 ms figure explained; scenario E and the 1,036 versus 1,000 rpm limits stated; the click-time revalidation claim for G corrected.

Not accepted: the advisor suggested resolving the false mismatch only through the registry mapping, which was done; no suppression of the check was made. No finding was declined.

## 9. Development launcher failure

Diagnosed from the full exit output and logs: the launcher's last log line is at 06:25:12 and the machine's last boot was 06:29:10, with no traceback, no port conflict, no dependency or token problem. The cause is the machine restart, which ended the processes. Nothing was listening on :8000 or :5173 during this work. The owner's stack was **not** restarted (that needs separate authorisation), no token was printed, and no binding or authentication was weakened.

## 10. Remaining physical-validation requirements (all NOT VERIFIED)

- Physical STOP latency end to end (transport, firmware loop, driver stage, mechanical stop), and the contention above measured with the real bridge and a real session renewal.
- A real `SET_SPEED` reduction on the rig: acknowledgement timing, measured speed settling, the 3%/40 rpm target tolerance against real rpm feedback.
- Behaviour with real communication loss (cable pulled, Wi-Fi drop) during a command, not an aborted request.
- A validated healthy reference at the reduced operating condition, so that the recovery engine can leave `NOT_COMPARABLE` on the physical motor.
- Sensor, firmware, Wi-Fi migration and motor acceptance as already listed in the hardware verification checklists. Edge Neural AI remains software-only and synthetic-trained.

## 11. Files

New: `frontend/src/pages/predictions/ScenarioExplorer.jsx`; `frontend/src/pages/investigation/causeStatus.js`; `frontend/src/pages/recovery/assessments.js`, `RecoveryAssessments.jsx`; tests `dv2_scenario_explorer.test.jsx`, `dv2_cause_status.test.js`, `dv2_recovery_assessments.test.jsx`; `frontend/e2e/dv2-lib.mjs`, `dv2-scenarios.mjs`, `dv2-physical.mjs`, `dv2-a11y.mjs`, `dv2-perf.mjs`, `dv2-prep.mjs`; `scripts/development/measure_stop_contention.py`; this report and its `e2e/` and `screenshots/` evidence.

Changed: `FailurePredictionPage.jsx`, `DiagnosticInvestigationPage.jsx`, `RecoveryVerificationPage.jsx`, `components.jsx` (Pill `title`), `TorqvaApp.jsx` and `simulation/diagnose.jsx` (no longer write the ambiguous pipeline incident id), `v2.css`, `recovery.css`, `refine.css`, `torqva.css` (focus ring, stage grid, overflow rule, dark primary token); backend `intelligence/recovery.py`, `intelligence/recommendation.py` (open incidents are part of the state cache key), `analysis/pipeline.py` (command `sent_at`/`acked_at` persisted), `control/manual.py` (comment only); tests in `test_torqva_recovery_engine.py`, `test_torqva_recommendation_engine.py`, `test_torqva_direct_control_link.py`, `torqva_recovery_page.test.jsx`, `torqva_investigation_page.test.jsx`.

To rerun the browser scripts: start `scripts/development/p78_review_env.py` (backend :8012) and Vite on :5181 as in the earlier report, then from `frontend/`: `node e2e/dv2-scenarios.mjs`, `node e2e/dv2-physical.mjs`, `node e2e/dv2-a11y.mjs`, `node e2e/dv2-perf.mjs`. The scripts refuse any API that is not an isolated review backend.
