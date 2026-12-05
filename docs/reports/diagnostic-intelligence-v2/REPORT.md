# Diagnostic Intelligence V2.0: engineering report

Date: 2026-12-05. Branch `cleanup/no-legacy`. Nothing is staged, committed or pushed. No serial port was opened, no firmware flashed, no OTA run, no physical motor operated. The owner's stack on :8000/:5173 was not stopped.

Status words used below: **VERIFIED** (run in this work, result stated), **NOT VERIFIED** (not run or not checkable here), **KNOWN LIMIT**.

## 1. Implementation summary

The eight pages keep their route keys and their existing page components (they serve both modes). Each now has an upper workspace (title, one conclusion, key measurements, one visualization or matrix, findings, one primary next action) and a lower "Detailed engineering evidence" section that holds the existing matrices, charts, tabs, reports and exports. The shared building blocks are in `frontend/src/shared/v2/` (`frontend/src/shared/v2/blocks.jsx`, `frontend/src/shared/v2/v2.css`, `frontend/src/shared/v2/useSignal.js`). The diagnostic progress tracker is removed from every page.

| # | Page | Route | Primary next action |
|---|---|---|---|
| 1 | Diagnostic Summary | `workflow` | chosen from the backend condition, findings and incidents |
| 2 | Anomaly Detection | `diagnostics` | Predict impact -> Failure Prediction |
| 3 | Failure Prediction | `predictions` | Investigate cause -> Root Cause Analysis |
| 4 | Root Cause Analysis | `tests` | View solutions -> Action Recommendations |
| 5 | Action Recommendations | `interventions` | Apply / record, then Verify recovery |
| 6 | Recovery Verification | `recovery` | depends on the outcome (section 8) |
| 7 | Continuous Intelligence | `learning` | Review performance results |
| 8 | Performance Evaluation | `evaluation` | Return to summary |

## 2. Per-page completion

Honest status: all eight are restructured and render in both themes at 1440x900 with 0 console errors (VERIFIED by screenshot, simulation mode; Pages 5 and 6 also in Physical mode with the device offline). Items from the brief that are **not** done:

- Page 3: the continue / reduce / stop what-if scenarios are still in the existing "What-If Scenarios & History" tab, not in the upper workspace.
- Page 4: causes keep their existing status vocabulary (suspected, supported, strongly supported, confirmed, contradicted, insufficient, unresolved). The evidence matrix is the existing clickable heatmap; its legend and keyboard access were not re-audited.
- Page 1 historical-incident review and Page 2 anomaly-to-prediction context carry identifiers through the existing context store; end-to-end browser flows for scenarios A-N were **not run** (section 14).
- Backend prose still says "Page 4", "Page 6" in places (for example the Recovery assessment text).

## 3. Before / after screenshots

`docs/reports/diagnostic-intelligence-v2/screenshots/`: `before/` (original pages), `p1a` to `p8a` (per-page review shots), `p5phys`, `p5bphys`, `p6phys` (Physical mode, device offline), and two full sweeps, `sweep-sim` and `sweep-phys`: all eight pages x light and dark x six viewports (1366x768, 1440x900, 1536x864, 1920x1080, 1024x768 tablet, 390x844 narrow) = 96 shots each, with `metrics-sweep-sim.json` / `metrics-sweep-phys.json`. VERIFIED from the metrics: 0 rows with horizontal overflow, 0 rows with a progress tracker, 0 console errors, 0 non-GET requests, in both sweeps. Only the narrow Page 5 and Page 3 shots and the 1440x900 shots were looked at by eye; the other sizes are verified by the metrics only.

The first sweep found a real defect: Page 3 overflowed by 120 px at 390 px wide because `.tq-ux-sec-body` (`frontend/src/app/styles/intelligence-ux.css`) is a one-column grid with an `auto` track, so the wide risk heatmap stretched it. Fixed with `grid-template-columns: minmax(0, 1fr)`; the re-run shows 0 overflow.

## 4. Capability-preservation matrix

Preserved by construction: no card, chart, matrix, report or export was deleted. Every existing section is rendered below the "Detailed engineering evidence" heading, using the same components and test ids. Moves worth stating:

| Page | Previously | Now |
|---|---|---|
| 1 | tile strip, journey, tabs | assessment + measures + findings; incident workspace, readiness and specialist cards in engineering/lazy expands |
| 2 | conclusion, tile strip, timeline, anomalies | same content as upper workspace; heatmap, contributors, reference table, advanced diagnostics in engineering tabs |
| 3 | banner, strip, forecast, what-if | forecast/risk heatmap stay up; calibration, backtests, edge evidence in engineering |
| 4 | tabs: ranking, history, experiments | hypotheses + selected cause + observations up; matrix, graph, history, experiments in engineering |
| 5 | decision workspace + tabs | decision workspace + new corrective-action workspace up; tabs (log, evidence, sim gate, history) in engineering |
| 6 | verdict and history tabs | before/after comparison up; advanced diagnostics, handover, exports, history (expand) in engineering |
| 7 | flow strip + 4 tabs | new evidence-class and task-readiness matrices up; flow strip and all tabs in engineering |
| 8 | summary + 4 tabs | basis matrix up; all tabs in engineering |

Deleted on purpose (replaced design): `JourneyBar` and `journey.jsx`, `torqva_journey.test.jsx`, the `.tq-journey` CSS. Five older test files were updated for renamed labels with the spec as evidence.

## 5. Old vs new navigation

Sidebar groups: **Diagnose** (Diagnostic Summary, Anomaly Detection, Failure Prediction, Root Cause Analysis, Action Recommendations), **Intelligence** (Recovery Verification, Continuous Intelligence, Performance Evaluation, Edge Neural AI). Route keys unchanged; "Diagnostic Investigation" is now "Root Cause Analysis". Cross-page buttons: 2 -> 3 -> 4 -> 5 -> 6, then 7 only after a verified recovery, 8 -> 1.

## 6. Shared-context architecture

`useAnalysisContext(mode)` (`frontend/src/shared/IntelligenceWorkspace.jsx`): identifiers only (`incidentId`, `sessionId`, `recommendationId`, `anomalySignature`, `affectedSignals`, `hypothesisId`, `actionId`, `commandId`, ...), one entry per mode under `torqva.ctx.<MODE>` in sessionStorage, so it survives navigation and refresh and a simulation id is never readable in Physical mode. Records are re-read from the backend by id. **NOT VERIFIED:** reconnection and historical-selection persistence in a browser; no dedicated persistence test was added.

## 7. Action-execution architecture (Page 5)

- `frontend/src/pages/interventions/actionPlan.js` (pure): decides what a recommendation can do. `SET_SPEED` reduction is executable only when the device is connected with fresh telemetry, no latched trip, the drive is **not IDLE** (firmware `SET_SPEED` on an idle drive switches to closed loop, which starts the motor), valid speed feedback exists, the target is below both the setpoint and the measured speed, the recommendation is not stale (basis rpm still matches), and the role may control. Otherwise it is a manual action with the reason shown. A simulation never produces a command body.
- `frontend/src/pages/interventions/useActionExecutor.js`: revalidates at click time from refs, one in-flight command per recommendation, no retry/queue/replay, nothing sends on mount. A 4xx is "failed", a network error or 5xx is "execution uncertain" and is not resent. STOP is never locked and never gated by the plan on this page. KNOWN LIMIT: every command, STOP included, goes through the bridge's `request_command`, which holds a manual-command lock; a SET_SPEED in flight during a session renewal can hold that lock for up to about 1.5 s, so a STOP sent in that moment queues behind it. This was not changed and is not measured; it belongs with the STOP-latency item in section 18. The remembered link is `ctx.commandId` plus `ctx.commandRecommendationId`, written together at send time and never touched by option selection. A command with no known recommendation is attributed to none, so after "apply on option A, select B, refresh" option B shows nothing and A still shows its command (found by the advisor review; covered by a new test). State is read back from the bridge command list.
- Command path: the existing `api.deviceCommand` -> `/device/commands` only. No second controller, no LLM execution.
- Statuses (requested, sent, acknowledged, executed, adjusting, target reached, failed, timed out, uncertain, superseded) map onto the bridge's real `CmdState`. "Target reached" is **computed** (setpoint equals target, measured within max(40 rpm, 3 %), the backend's own saturation tolerance) because no firmware or backend at-target flag exists. It is labelled as such and is not firmware-confirmed.
- Receipts: new optional `command_id` on `POST /recommendations/interventions`. The backend reads the command from the bridge and derives `execution_state` and provenance `DEVICE_COMMAND` itself; unknown ids, non-motion commands and simulation records are refused; the caller's own claim is ignored. `_sync_device_commands` follows later acknowledgements and timeouts.
- Manual actions are recorded as `OPERATOR_REPORTED`; nothing claims the device did them.
- The boundary note was reworded: it no longer says Page 5 never sends commands, it says nothing is sent unless the apply or STOP button is pressed.

## 8. Recovery architecture (Page 6)

The verdict comes from the existing recovery engine. `frontend/src/pages/recovery/outcome.js` names it (recovered, improved, partially recovered, monitoring, not recovered, deteriorated, recurring, inconclusive) and routes by it: a failed outcome goes back to Root Cause Analysis and offers another action, never to learning; only `RECOVERED` leads to Continuous Intelligence; inconclusive outcomes verify again. Backend change: a symptom improvement after a `DEVICE_COMMAND` action is capped at `IMPROVED` with attribution `observed_symptom_improvement_after_commanded_change`, because a changed speed can ease a symptom without repairing a fault. The page opens on `ctx.actionId`.

**Scenario D, measured with the real engine (new test `test_scenario_d_commanded_slowdown_with_lower_readings_is_never_recovered`):** drive at about 1,480 rpm with higher current and temperature, `SET_SPEED` 1,000 commanded and recorded with its `command_id`, then lower readings at 1,000 rpm. The engine returns **`NOT_COMPARABLE`** (`DIFFERENT_OPERATING_CONDITION`), not `IMPROVED`. So the brief's "successful symptom improvement" after a speed reduction currently shows "Inconclusive: not comparable" with "Verify again", and stays there until a comparison at the same operating point exists. That is the engine's existing comparability rule, deliberately not loosened, because a lower speed explains lower readings. It is honest, but a user may find it unsatisfying; the `IMPROVED` cap for commanded actions only matters when the operating point is judged comparable.

## 9. Chart and matrix inventory

New clickable, legend-bearing matrices (`Matrix` in `frontend/src/shared/v2/blocks.jsx`; every cell selectable, keyboard focusable, with a readout): Page 1 findings matrix, Page 7 evidence classes and learning-task readiness, Page 8 result basis. Existing charts and heatmaps (timeline, deviation heatmap, forecast, risk heatmap, evidence matrix, before/after, benchmark charts) are unchanged. A full per-chart inventory with zoom, pan, crosshair, series-toggle and export verification was **NOT VERIFIED**.

## 10. Browser interaction verification

VERIFIED: screenshots above (no console errors, no non-GET requests during capture). **NOT VERIFIED:** interactive e2e of clicking the apply/STOP buttons in a browser. Physical command behaviour is covered by jsdom tests against a mocked `api`, not by a real device.

## 11. Responsive verification

VERIFIED by the sweeps in section 3: no horizontal overflow at any of the six viewports on any of the eight pages, both themes, both modes. NOT VERIFIED: contrast ratios and a keyboard-only walkthrough (only component semantics, such as the `aria-describedby` target `rc5-blockers`, were checked), and a visual read of every sweep image.

## 12. Before / after performance and 13. React profiling

NOT VERIFIED. No profiling or timing comparison was run, and no performance claim is made. Page 1 mounts its heavier expands lazily by design.

## 14. Exact regression results

- Frontend `npx vitest run src/tests`: **684 passed (684)** before the final fixes; the executor file then gained 2 tests (command attribution) and was re-run on its own (18 passed with the recommendation-page tests). A final full re-run is recorded in the addendum. New files: `dv2_blocks` (6), `dv2_action_plan` (20), `dv2_action_executor` (16), `dv2_recovery_outcome` (5).
- `npx vite build`: succeeded.
- Backend: `test_torqva_recommendation_engine.py` 16 passed (2 new); `test_torqva_recovery_engine.py` 14 passed (2 new, including scenario D). Full backend suite: see the addendum at the end of this file (started after the report was written).
- `scripts/check_repo_integrity.py` on the real tree: **4 errors**, all `source_doc_paths` naming `docs/eval/copilot/*`, which exists but is untracked (`?? docs/eval/copilot/`). This is the known untracked-file condition and predates this work; nothing was staged to hide it. A temporary-index verification was **not run**.
- Graphify: clean rebuild after deleting `journey.jsx` (8,400 nodes, 29,727 edges), manifest saved.
- Browser e2e of scenarios A-N: **NOT RUN**. Covered in unit tests: C (1480 to 1000), F (stopped motor), G (stale), H (offline), I (STOP during execution), L (physical/simulation isolation), duplicate-click, uncertain send, remount. Not covered: A, B, D, E, J, K, M, N end to end.

## 15. Security and direct-control verification

VERIFIED by tests: the only motor path from Page 5 is `api.deviceCommand`; simulation mode calls it zero times; a viewer cannot send; a forged `command_id` is refused; an operator report cannot claim device execution. The screenshot script aborts every non-GET request. No protection, limit, calibration, pin mapping or authentication was changed. **NOT VERIFIED:** an authenticated end-to-end command against the real bridge (hardware rule).

## 16. Modified-file inventory (this work)

New: `frontend/src/shared/v2/blocks.jsx`, `frontend/src/shared/v2/v2.css`, `frontend/src/shared/v2/useSignal.js`, `frontend/src/pages/workflow/summary.jsx`, `frontend/src/pages/interventions/ActionWorkspace.jsx`, `frontend/src/pages/interventions/actionPlan.js`, `frontend/src/pages/interventions/useActionExecutor.js`, `frontend/src/pages/recovery/outcome.js`, `frontend/src/tests/dv2_blocks.test.jsx`, `frontend/src/tests/dv2_action_plan.test.js`, `frontend/src/tests/dv2_action_executor.test.jsx`, `frontend/src/tests/dv2_recovery_outcome.test.js`, `frontend/e2e/dv2-shots.mjs`. Modified: `frontend/src/app/TorqvaApp.jsx`, `frontend/src/components/components.jsx`, `frontend/src/shared/IntelligenceWorkspace.jsx`, `frontend/src/app/styles/intelligence-ux.css` (one grid rule), the eight page files, `backend/torqva/intelligence/recommendation.py`, `backend/torqva/intelligence/recovery.py`, `backend/torqva/api/diagnostics_routes.py`, `backend/tests/test_torqva_recommendation_engine.py`, `backend/tests/test_torqva_recovery_engine.py`. Deleted: `frontend/src/pages/simulation/journey.jsx`, `frontend/src/tests/torqva_journey.test.jsx`. Many other files in the working tree were already modified by earlier work and are not listed here.

## 17. Independent (advisor) review

Two reviews were taken. The first, before Page 5, shaped the executor (strict click-time gate, firmware idle semantics, `command_id` receipts, no replay, STOP unlocked). The final review found, and this work then addressed:

1. A command could be shown against the wrong recommendation after a refresh (the context's `recommendationId` follows option selection). **Fixed** with a dedicated `commandRecommendationId` and two tests.
2. Scenario D had not been run realistically. **Run**; the real result is `NOT_COMPARABLE` (section 8).
3. The integrity check and this report's own paths. Paths are now written in full; the temporary-index run is in the addendum.
4. A STOP tooltip over-claimed. **Reworded**; the bridge lock behaviour is documented in section 7 and is unchanged.
5. A screenshot sweep. **Run** (section 3); it found and led to a fix of a real narrow-width overflow on Page 3.
6. A missing `id` for an `aria-describedby` target. **Fixed.**
7. Backend run discipline (log must end with a pytest summary; check `-rs` skips). See the addendum.

## 18. Remaining physical-validation requirements (unchanged, not resolved)

Wi-Fi MAC v2 firmware deployment; R-4 and R-5; INA219 failed-read protection; STOP latency; communication-loss handling; firmware version advertisement; wiring; motor acceptance. Additionally for this work: the Page 5 apply path and the "target reached" tolerance have never run against a real device and are **NOT VERIFIED on hardware**.

## Other findings

- `_phys_commands_readonly` (`backend/torqva/intelligence/recommendation.py`) takes `command_list()[-10:]`, but `command_list()` is newest-first, so it returns the oldest ten. Pre-existing, not changed.
- Page 7's funnel chart showed a bar and count of 8 for "Recovery handovers" while the API reports 0; the new matrix row uses the API's count (0). The chart quirk is pre-existing and not investigated.

## Addendum: final regression run (2026-12-05)

- Firmware binaries rebuilt before the backend run: `pio run -e fitl` SUCCESS, `pio run -e edge_host` SUCCESS.
- Backend, `python -m pytest tests -q -rs` from `backend/`: **1898 passed, 1 failed, 1 skipped in 862.96 s.** The log ends with the pytest summary. The single skip is `backend/tests/test_torqva_laptop_follow.py:494` (POSIX permission bits do not apply on Windows); no fitl or edge_host test was skipped. The single failure is `backend/tests/test_repo_integrity.py::test_this_repository_passes_every_integrity_check`, with exactly the four `source_doc_paths` errors naming `docs/eval/copilot/*`, which exists on disk but is untracked. This run started before the scenario D test was added, so that test (and the recovery file, 14 passed) was run separately.
- Integrity on a **temporary index** (a copy of the real index with `git add -A` applied only to the copy): **0 errors**, 15 review items, 0 stale allowlist entries. The real index still has 0 staged files, and nothing was staged to conceal the real-tree failure. `backend/tests/test_repo_integrity.py` other tests: 52 passed.
- Frontend final: `npx vitest run src/tests` **686 passed (686)**, 59 files; `npx vite build` succeeded.
- Not run: the final-code Opus review of the last fixes, browser e2e scenarios A, B, D, E, J, K, M, N, React profiling, before/after timing, contrast and keyboard audits.
