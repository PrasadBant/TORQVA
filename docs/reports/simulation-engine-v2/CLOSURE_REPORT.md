# Simulation Engine V2: Phase 1 closure and final acceptance report

Date: 21 December 2026. Scope: software only. The physical hardware was disconnected throughout. Nothing in this work opened a serial port, commanded the
motor, flashed firmware or ran an OTA deployment. No firmware file was changed: `git diff --stat -- firmware` is empty. Every number below was produced by
the test, script or probe named next to it. Anything not measured says NOT MEASURED or NOT VERIFIED. All results are **simulation results, not physical
validation**.

Companion documents:
* `REPORT.md`: Phase 1 implementation report, superseded in part by this report.
* `FIRMWARE_AUDIT.md`: ramp, protections, voltage and sag.
* `AI_BASELINE.md`: Baselines 1 and 2 and the domain analysis.
* `RELIABILITY.md`: the reliability tests and the performance figures.
* `docs/architecture/SIMULATION_ENGINE.md`: the engine contract.

## 1. The five open decisions

| # | Decision | Resolution | Evidence |
|---|---|---|---|
| 1 | Bench ramp rate | The default mirrors the deployed motor build: **300 %/s up and down** (`firmware/src/main.cpp:997`, inside `#if !TORQVA_OTA_LED_BENCH`; the library default of 30 %/s is overridden). The device itself reports `ru 300, rd 300` in the `cfgx` frame of all 50 recorded sessions. The value is one constant, `sim.FIRMWARE_RAMP_PCT_PER_S`, with provenance label `FIRMWARE_DERIVED`, and a test parses `main.cpp` and fails if they differ. The Lab's copies in `engineModel.js` (default 300, range 0.1–1000) are pinned to `main.cpp`, `sim.py` and `experiments.RAMP_RANGE` by a Vitest parity test, seen failing with the value changed. The scenario's `initial.ramp_pct_per_s`, `SET_RAMP` stages and drive commands remain experimental overrides (range 0.1–1000 %/s, as the backend validates). The simulated `SET_OPMODE` resets the ramp to 300/300, as the firmware does. The engine version is now `physics-2.1.0`; the `compat_24v` hashes are unchanged. | `FIRMWARE_AUDIT.md` section 2; `test_torqva_physics_engine.py` (parity, slew at 300, 120/40 and 30 %/s, ramp-down, STOP freewheel, SET_OPMODE reset) |
| 2 | Supply voltage and firmware documentation | **The deployed firmware evaluates no protection threshold.** `SafetyMonitor::update()` ignores its inputs and returns `drive_allowed = true`, `trip()` is a no-op, and `start_interlock_reason()` returns no blocker (`safety.cpp:30-58`, `interlock.cpp:6-9`; verified by reading the source). The voltage, current and temperature limits of the operator-approved config (8.5–25.5 V, 2.5 A, 60 °C) are stored and reported, never compared. `OPERATING_LIMITS.md` described trips the firmware no longer has; its text is corrected (documentation only). The simulated bench device now evaluates no threshold either; `compat_24v` keeps its own. The 6.0 V floor's justification (the compensation minimum `v_comp_min_v`) is withdrawn and the `BENCH_VOLT_MIN_V` constant is removed. | `FIRMWARE_AUDIT.md` sections 3–4; `test_bench_device_evaluates_no_thresholds_because_the_deployed_firmware_evaluates_none` |
| 3 | Manual Control in simulation | The existing Direct Manual Control panel (`control/MotionPanel.jsx`) drives the simulated motor in Simulation mode. The separate Scenario Studio drive panel and its duplicate STOP button were removed (No-Legacy). See section 2. | `torqva_manual_control_sim.test.jsx` |
| 4 | Legacy routes `/simulation/start`, `/simulation/step` | **Kept and documented, no wrapper.** They provide what scenarios plus the clock do not: the `compat_24v` research presets (`fault`, `severity`, `clears_below_rpm`, `inject_after_s`, `params_override`), a synchronous deterministic step for tests, and the attestation warm-up. Consumers: attestation `att_hold_start` and `att_capture` in `api/routes.py`; 17 backend test files (the earlier count of 31 included `__pycache__`); e2e scripts `dv2-lib.mjs`, `page2..6-visual-review.mjs`, `torqva-attestation.e2e.mjs`, `torqva-c2c4.e2e.mjs`. No UI calls them, and a Vitest test asserts that. Defect fixed: `POST /simulation/step` bypassed the backend clock while it ran; it now goes through `SimClock.step`. | `SIMULATION_ENGINE.md` section 8b; `test_legacy_step_route_goes_through_the_backend_clock_while_it_is_running` |
| 5 | Live Monitor event timeline | Not caused by Phase 1: `events.jsx` and the timeline CSS have no diff against HEAD. The 275 px side column left about 50 px for the text. Fixed in `app/torqva.css`: the summary row wraps, and the text takes `flex: 1 1 14ch` with `overflow-wrap: break-word`. No horizontal page overflow at 1440, 1024, 768 or 390 px, in light or dark, on every page checked. | section 4 |

**The supervisor voltage floor (owner decision, 21 Dec 2026: retained provisionally as a simulation-specific parameter).** The simulated incident pipeline has mandatory-stop rules
(`incident_pipeline/supervisor.py`). They are a simulation policy with no firmware counterpart. The bench floor's history:
* git HEAD used 9.0 V.
* Phase 1 lowered it to 6.0 V, citing the voltage-compensation minimum. That is the move §2 rules out, so the justification is withdrawn.
* The closure keeps 6.0 V (`service.BENCH_SUPERVISOR_VOLT_MIN_V`), for a different reason: 9.0 V, or the operator-approved 8.5 V, stops every start of this
  model. Current and temperature keep `DEFAULT_LIMITS`.

What the evidence shows:
* With 8.5 V, the pipeline issued a mandatory STOP on a loaded run. `test_simulation_routes_controls_rfid_and_rbac` failed, with the supervisor context at 8.04 V and 2.19 A under 0.08 N·m.
* All 13 templates dip below 8.5 V for 2 windows at start. The lowest driven window is 6.62 V (probe, `physics-2.1.0`).
* This is the model sag discrepancy of `FIRMWARE_AUDIT.md` section 5, not rig behaviour.

Known limit of 6.0 V, checked in-process through `/simulation/drive`:
* An EXTENDED start from rest (PWM 100 %, or SET_SPEED 3000) dips to a 5.05 V window. With no incident open, nothing happened (0 `mandatory_stop`). If an
  incident is open at that moment, the pipeline stops the run.
* REGULAR at 70 % from rest dips to 6.54 V. Starts made while already running stayed at or above 6.98 V.
* At 12 V the model saturates at 2262 rpm, so a 3000 rpm request is not reached.

## 2. Manual Control in Simulation mode

* **Transport.** The transport is chosen from the explicitly selected mode at send time (`modeRef`), in one function (`dispatch`):
  * Simulation mode: `POST /simulation/drive` only;
  * Physical mode: `api.deviceCommand` only.
  
  In Physical mode the panel renders only on physical pages; in Simulation mode it is mounted in Scenario Studio with `mode="SIMULATION"`. A mode switch
  remounts the view.
* **One seam.** `control/simDriveAdapter.js` maps the panel's `{action}` body to `{command}`. It maps the simulated ack to the states the panel already
  renders (ACCEPTED → ACKNOWLEDGED, COMPLETED → EXECUTED, REJECTED, NO_ACK → TIMED_OUT, anything else → UNKNOWN_OUTCOME, never success). It builds the
  snapshot from `status.drive` and `status.last_window` only, never from `ground_truth`. It is pinned against real `/simulation/drive` and `/status` replies
  captured from the review backend (`frontend/src/tests/fixtures/sim_drive_responses.json`, `sim_status_drive.json`).
* **Supported.** START, STOP, requested speed (SET_SPEED), PWM, speed presets, ramp (SET_RAMP), REGULAR/EXTENDED (SET_OPMODE), actual measured simulated
  rpm, command acknowledgement and execution status, and a SIMULATED badge. A viewer's STOP uses the existing `/commands/stop` route, because
  `/simulation/drive` requires the operator role.
* **Isolation tests** (Vitest, through the real `api` module with a stubbed `fetch`):
  * Simulation mode produces only `POST /simulation/drive`, never a `/device` URL.
  * Physical mode produces only `POST /device/commands`, never `/simulation`.
  * A command pending across a mode switch, in either direction, is not re-sent on the other route, and its ack is not shown against the other mode.
* **No replay path.** `shared/api.js` has no retry, queue or replay for non-GET requests, and there is no service worker or outbox.
* **Physical behaviour.** Unchanged: the existing physical tests pass unmodified.
* **Browser** (Scenario Studio, `tpl_healthy_baseline`):
  * START at 70 % PWM: ACKNOWLEDGED. SET_SPEED 1500: ACKNOWLEDGED.
  * At t = 73 s: drive CLOSED, requested 1500 rpm, applied duty 53.2 %, measured 1498 rpm, no emergency stop, and 0 `mandatory_stop` entries in the
    pipeline log.
  * This run was in REGULAR mode at 70 % / 1500 rpm. In EXTENDED mode, a start from rest can cross the 6.0 V supervisor floor (5.05 V window), and the run
    is stopped if an incident is open at that moment (section 1).
  * A pipeline incident opened on this healthy run without stopping it. This is consistent with the engine-fitted detector's false-positive rate
    (section 7); the cause was not investigated.
  * A START issued while the motor runs shows the previous applied duty at that instant. The duty then slews to the request at the ramp rate within 1 s
    (checked in-process: 53.1 % to 20 % after one window). This is not a defect.

## 3. Eight diagnostic workspaces (real browser, review stack, Simulation Engine V2 as the source)

Each page was checked for:
* a SIMULATED badge;
* simulated time advancing between two snapshots;
* an IDLE state before any scenario (not blank, no crash);
* one API route aborted: an error message is shown, with no crash or blank page;
* clock Reset;
* switching to another scenario;
* a run at the maximum rate;
* console errors and 4xx/5xx responses.

| Workspace (nav label) | Result | Route aborted |
|---|---|---|
| Diagnostic Workflow (Diagnostic Summary) | PASS | `/diagnostics/overview` |
| Anomaly Detection | PASS | `/anomaly/state` (it has no route unique to it; this is the route its main panel reads) |
| Prediction (Failure Prediction) | PASS | `/prediction/state` |
| Recommendations (Action Recommendations) | PASS | `/recommendations/state` |
| Investigation (Root Cause Analysis) | PASS | `/investigation/state` |
| Recovery Verification | PASS | `/recovery/state` |
| Continuous Intelligence | PASS | `/continuous/state` |
| Performance Evaluation | PASS | `/evaluation/state` |

* **Ground truth.** A faulted run (`tpl_rotor_imbalance` plus a POSTed `excess_friction`) produced 1375 captured responses. `ground_truth`,
  `hidden_from_ai` or `active_faults` appeared only in these:
  * `/status`, the experimenter channel;
  * `/evaluation/state`, which is allowed by design;
  * the reply of `POST /simulation/scenarios/<id>/run`, which returns the experimenter status. Stripping it there is optional hardening, not done.

  No analysis-page endpoint carried them.
* **Copilot context.** It carries no ground-truth key or fault label, per `test_the_copilot_context_never_carries_simulation_ground_truth`.
* **Physical learning state.** In the review environment's throwaway data directory, the files that changed during a simulation run were `interventions.json`,
  `investigations.json`, `incidents.json`, `predictions.json`, `recovery.json`, `p7_session_facts.json` and a new `*_simulation` recording directory. These
  files are partitioned by mode: the PHYSICAL incident `seq` stayed 0, and the PHYSICAL predictions and recovery records were empty. No reference,
  calibration, continuous, benchmark, hardware_state, device_config or device_keys file changed. Whether the PHYSICAL partition inside
  `interventions.json` changed is NOT VERIFIED (whole files were hashed).
* **WebSocket.** A backend-only restart closed the socket, a new one opened, and live updates resumed with no page reload. This was checked by hand in the
  first pass. Playwright's `setOffline` does not close an open socket, so the script reports that case as INFO.

## 4. Browser verification

The review stack ran on :8012/:5181 with a throwaway data directory. The owner's stack on :8000/:5173 was not used. Processes were stopped by task id.

* `frontend/e2e/sim-phase1-closure.e2e.mjs`: **165 PASS, 0 FAIL** on a fresh backend. It covers the eight workspaces, the 60 s Manual Control run, the
  ground-truth capture, the state-file hashes and the viewport/theme layout checks.
* `frontend/e2e/sim-engine-v2.e2e.mjs`: **18/18 PASS**, run twice. No console errors, no 4xx/5xx, no device or OTA route.
* **Layout.** No horizontal overflow at 1440, 1024, 768 or 390 px in light and dark (dark asserted applied) on Overview, Live Monitor and the eight
  workspaces. Width of the timeline text:

  | Viewport | Overview | Live Monitor |
  |---|---|---|
  | 1440 px | 332 px | 123 px |
  | 1024 px | 496 px | 496 px |
  | 768 px | 480 px | 480 px |
  | 390 px | 192 px | 192 px |

  Screenshots of the 1440 px timeline in light and dark were viewed. Both wrap in readable lines.
* **A script defect was fixed in this pass.** An init script reset the theme to light on every reload, so "dark" runs before this pass were actually light.
  All dark checks were re-run.

## 5. Tests and integrity

| Check | Result |
|---|---|
| Backend, full suite (`python -m pytest backend/tests -q -rs`, once, on the final source; fitl and edge_host binaries present, newer than the last firmware change) | **2377 passed, 1 skipped, 1 failed** in 16 min 32 s. The skip is POSIX permission bits on Windows (`test_torqva_laptop_follow.py:494`). The failure is below |
| The one failure and its fix | `test_the_gold_sets_are_internally_valid_and_the_heldout_set_stays_frozen`. Copilot gold item `d03` expected the "3600 rpm" overspeed trip in `OPERATING_LIMITS.md`, which the corrected document no longer states, because the firmware evaluates no overspeed trip. Checking every gold item against the current sources found five more whose facts the firmware contradicts: `d20`, plus held-out `h01`, `h03`, `h04`, `h05` (EXTENDED lifting the duty cap, trip clearing, a heartbeat START interlock, a 70 % REGULAR ceiling). Each claim was checked in the firmware source (`safety.cpp:30-58`, `interlock.cpp:6-9`, `device.cpp:35-36, 81`). Each item got a `derive: static` successor in `docs/eval/copilot/gold_successors.json`, citing that evidence. The frozen gold files are unchanged, and the held-out hash still verifies. The test's explicit list of rewritten items was extended, with a comment, and now also asserts that each successor keeps the stored original. The successor patterns are strict: each successor carries answers it must accept and answers it must reject (the superseded claim, an abstention, a vague one-word reply). `test_a_static_successor_is_as_strict_as_the_claim_it_replaces` pins those examples. `test_torqva_copilot_correctness.py`: **57 passed**. Nothing else imports the gold loader |
| Targeted reruns after the last source edits | simulation, clock, service, experiments, physics, simulation_advanced, api, attestation: 215 passed before the supervisor fix. After it: `simulation_advanced` + `sim_service_engine` + `sim_clock` 31 passed. Launcher gateway 12 passed. Reliability 9 passed |
| Frontend: Vitest | **81 files / 996 tests passed** on the final frontend, including the ramp parity test |
| Frontend: production build | `vite build` OK |
| Integrity on the real index (all files staged, nothing committed) | `check_repo_integrity.py`: **0 errors**, 16 review items (unchanged firmware and doc wording candidates), 0 stale allowlist entries. `test_repo_integrity.py`: **53 passed**, including `test_this_repository_passes_every_integrity_check`. No allowlist entry was added |
| Final targeted rerun after the last edits (supervisor comment, gold successors, strictness test) | `copilot_correctness` + `simulation_advanced` + `sim_service_engine` + `sim_clock` + `sim_reliability`: **97 passed** |
| **Final full backend regression** (after Phase 1 approval: benchmark versioning, baseline preservation, all docs; run once on the exact committed tree) | **2380 passed, 1 skipped, 0 failed** in 16 min 44 s. The skip is the POSIX-permission test on Windows. Frontend unchanged since the 996/996 Vitest run and the build, so those results are reused |
| Firmware native tests | Not run: no firmware file or shared interface changed (`pio test -e native` would also delete the fitl binary) |
| Revert checks | Each of these tests was seen failing on the faulty code: the guard's NTSTATUS exit, the legacy step route bypassing the clock, the supervisor floor (the RFID test failed with 8.5 V), plus the Phase 1 ones (StrictMode, the 6 h cap, the scenario-ended note). The reliability test was seen failing with an injected leak and with a leaked thread |

## 6. Performance and memory (`physics-2.1.0`; `RELIABILITY.md`)

Machine: i5-11400H, 6 cores / 12 logical, 15.7 GiB, Windows 11, Python 3.13.12. The power state was recorded only for the reliability probe (plugged
in). These are benchmarks on this machine, not guaranteed minimums.

| Measurement | Phase 1 (`physics-2.0.0`) | Closure (`physics-2.1.0`) |
|---|---|---|
| Headless, healthy | 461x | 423.6x |
| Headless, several faults | 335x | 301.1x |
| Batch of 8, sequential / 2 processes | 382x / 566x | 335.3x / 543.6x (results identical to sequential) |
| Dataset generation | 2.1 experiments/s | 1.93 experiments/s |
| Live clock, maximum rate, healthy / rotor imbalance | 152x / 145x | 152.3x / 136.1x, never lagging |
| Live 6 h run at the cap: traced / RSS | 76.6 MB / 264 MB | 87.2 MB / 302 MB (difference not investigated) |
| After reset: traced | 0.4 MB | 0.11 MB |
| Headless 6 h, rows streamed | n/a | RSS +0.9 MB, tracemalloc peak 1.51 MB |

The reliability tests are `test_torqva_sim_reliability.py`, 9 tests, 9 passed on the final tree. The reliability probe (`scripts/simulation/reliability_probe.py`) measured:
* 50 reset cycles: traced memory +0.026 MB, thread delta 0.
* The 13 templates back to back: no error.
* A reset releases 100 % of a run's traced memory; a run grows 6.07 KB per window.
* The window hash is identical stepped, in a burst, and at 10x, 50x and maximum rate; at 1x it matches over the first 6 windows. Headless values are equal to 6 decimals.
* A dataset job cancels in 0.003 s with 0 files left, and the worker threads and the clock thread end on shutdown.
* Bridge calls: 0.

A run-generation guard now closes a clock race found in this review. A start or load landing inside a clock tick could step the new run with the old run's
debt. The guard is pinned by `test_a_tick_scheduled_for_one_run_never_advances_or_counts_against_a_newly_loaded_run` and
`test_a_step_scheduled_for_an_earlier_run_never_advances_a_newly_loaded_one`.

## 7. AI evaluation: the baseline for Phase 2 (`AI_BASELINE.md`)

Both baselines use the same spec: 200 experiments, a test split of 40, 35 events.

| Metric | Baseline 1 (`physics-2.0.0`, 30 %/s) | Baseline 2 (`physics-2.1.0`, 300 %/s) |
|---|---|---|
| As deployed: window FPR / event recall | 1.00 / 0 of 35 | 1.00 / 0 of 35 |
| Engine-fitted: window FPR | 0.313 | 0.208 |
| Engine-fitted: event recall | 16/35 | 12/35 |
| Latency, median / mean / p90 | 7 / 36.5 / 97 s (n = 16) | 5.5 / 6.5 / 9.8 s (n = 12) |
| Classification | 11/11 confident, 11/30 overall | 11/11 confident, 11/30 overall |
| Recovery | 2 of 7 | 4 of 4 eligible |
| Housing forecast MAE vs persistence | 0.68 vs 1.53 | 1.525 vs 1.524 (no skill) |

Findings, with evidence in `AI_BASELINE.md`:
* **As-deployed FPR 1.00 is a scale mismatch.** The compat_24v models were trained at 23.5–23.8 V. The bench runs at 7–12 V, a shift of hundreds of
  standard deviations in voltage, duty and the thermal residual.
* **The engine-fitted FPR is driven by noise-regime pooling.** In Baseline 2 the FPR is 0.000 at noise 1.0 and 0.436 at noise 2.0. The 4-MAD trim
  removes the whole noisy regime from the 1500–1800 rpm bin.
* **The dataset-fitted thermal tracker is fragile.** Its cooling coefficient was 3.3e-6 /s in Baseline 1 (the engine's own is 4.8e-3 /s) and negative in
  Baseline 2, where the acceptance rule `a>0 and b>0` rejected the fit. `thermal_resid` was then 0 and `cooling_failure` got no evidence. The Baseline 2
  changes coincide with that feature being off; no ablation was run, so they are not attributed to one cause.
* **41 % of fault windows are unscored** (outside the steady gate). Window recall is reported over scored windows, and also counting unscored windows as
  misses. 8 events have zero scored windows, all at setpoints of 1590 rpm or more. The 1800+ rpm bin is never steady on the 12 V bench.
* **Some kinds are hard.** sensor_drift scored 0/5 in both baselines; two of those events drift the microphone, which feeds no detector feature.
* **No leakage found.** The splits are disjoint, labels are read only after the models run, and the refit reads 0 test experiments.
* **Nothing was tuned.** No threshold, label or experiment exclusion was changed, and no model was replaced. Phase 2 retraining is out of scope.
* **Both baseline datasets are preserved** outside the repository, in a checksum-verified backup (`BASELINE_DATASETS.md`).
  * Baseline 1 cannot be regenerated, because the `physics-2.0.0` engine code is gone; the backup is its only copy.
  * Baseline 2 was regenerated from the committed engine on 21 Dec 2026. Its content hash matched, and its re-run evaluation was identical to the recorded
    result.

## 8. Assumptions and limitations

* The model is fitted to a few recorded operating points; it is not a calibration of RIG-1.
* Vibration, acoustic and fault signatures are simplified models.
* Which image RIG-1 runs today is NOT VERIFIED. The recorded `cfgx` frames come from firmware 3.3.0–3.3.6.

### 8a. Supply sag: a model limitation, kept apart from pipeline behaviour (owner-approved: floor retained provisionally, no recalibration yet)

**What the model does.** The 12 V supply is an ideal source behind a linear path resistance. The bus voltage is
`V_bus = V_s − R_path·D·i` and the start-up current is limited by `R_a + D²·R_path` (`simulation/physics.py`).
* `R_path` = 2.44 Ω, FITTED from steady-state points at 0.2–0.5 A (the report range is 2.1–2.7 Ω).
* `R_a` = 0.65 Ω, a repository default the steady-state fit cannot identify.

**What it predicts beyond the data.** At start the model extrapolates that line to 4–5 A.
* At 300 %/s and 70 % duty, the 10 ms bus minimum is 5.47 V at a 4.93 A peak.
* An EXTENDED 100 % start from rest dips to a 5.05 V window mean (measured through `/simulation/drive`).

**What the rig recorded.** Within 2 s of a start, at 10 Hz: median minimum 11.81 V (lowest 4.86 V, p5 7.34 V), and maximum current 1.63 A. Steady state
matches the model: 12.1 V / 0.53 A in the model, about 12.5 V / 0.2–0.5 A recorded. The discrepancy is in the transient only.

**Candidate causes, none verified.**
* A bench PSU is a regulated source with a current limit and bulk capacitance, not a linear resistance, so the linear `R_path` overstates the drop at high
  current.
* `R_a` may be higher than 0.65 Ω, which would lower the inrush.
* The INA219's averaging and the 10 Hz recording hide short dips.

Telling these apart needs physical evidence: a locked-rotor R and L measurement, the PSU's current limit, and a high-rate capture of a start. The model is
not recalibrated until that evidence exists.

**The incident pipeline is a separate question.** Its supervisor floor (6.0 V, `service.BENCH_SUPERVISOR_VOLT_MIN_V`) is a simulation-specific policy
parameter, not a verified firmware protection threshold; the deployed firmware evaluates none.
* It acts only through the pipeline's mandatory-stop rule, which needs an open incident and a non-zero setpoint.
* Whether a start crosses it is decided by the model's sag above. The floor was not moved to make scenarios pass.

### 8b. Operating envelopes: four different things

| | Duty ceiling | Speed | Voltage, current, temperature | Where |
|---|---|---|---|---|
| Simulation envelope (`bench_12v`, kept as approved) | REGULAR 70 %, EXTENDED 100 % | REGULAR 2400 rpm, EXTENDED 3000 rpm (the model saturates at about 2262 rpm on 12 V) | No device trip. The pipeline supervisor floor is 6.0 V; current 4.0 A and temperature 60 °C come from `DEFAULT_LIMITS` | `simulation/physics.py` DriveController, `service.py` |
| Research profile (`compat_24v`, frozen) | its own | its own | Device protections kept (9.0 V window, current, temperature, heartbeat) | `simulation/sim.py`, `simdevice.py`; pinned by hashes |
| Intended physical limits (documentation and operator config) | REGULAR 70 % | 2400 / 3000 rpm tiers | 8.5–25.5 V, 2.5 A sustained (3.125 A instantaneous), 60 °C stop | `OPERATING_LIMITS.md`, `backend/data/device_config.json` |
| Actual firmware behaviour (source, read-only audit) | 100 % in both modes | any SET_SPEED ≥ 0 accepted | none evaluated; values stored and reported only | `FIRMWARE_AUDIT.md` |

The simulation envelope deliberately does **not** match the actual firmware behaviour. The 70 % cap and the 2400 rpm tier were retained as approved, and
no simulated or physical protective behaviour was removed to make the two match.

## 9. Unresolved hardware engineering and verification issues (read-only audit; nothing changed; hardware disconnected)

Each item below is **open**. None was fixed or tested on hardware.

| # | Area | Finding | Evidence |
|---|---|---|---|
| 1 | Protection threshold enforcement | No voltage, current, temperature, heartbeat, RPM-loss, overspeed or power-loss trip is evaluated. `SafetyMonitor::update()` returns `drive_allowed = true` unconditionally; commit d893acc (6 Dec) removed the evaluation | `safety.cpp:30-58`, `interlock.cpp:6-9` |
| 2 | Session validation | Motion commands carry no session or MAC gate on the device; the transport is the only gate. `cfg` frames do require an authenticated session. Consequences not analysed | `device.cpp:323-325`, `device.cpp` `handle_cfg` |
| 3 | Duty-cycle enforcement | `Device::set_limits` forces `max_duty_pct` = 100 in both modes; recorded duty reached 81.5 % and 100 % | `device.cpp:35-36, 81` |
| 4 | RPM limits | The SET_SPEED validator accepts any value ≥ 0; the 2400 rpm REGULAR tier is not applied; `kOverspeedFactor` is declared and unused | `control/commands.cpp:40-42`, `safety.h:16` |
| 5 | Backend trip guidance | `backend/torqva/safety/trip_guidance.py` gives guidance for trips the firmware never raises; `operating_policy.py:14` says EXTENDED "lifts" a cap the device does not apply | source |
| 6 | Operating limits documentation | `OPERATING_LIMITS.md` described trips the source no longer has; its text was corrected on 21 Dec (documentation only). The firmware native tests that pin "nothing trips" keep stale names (read, not run) | `OPERATING_LIMITS.md`, `firmware/test/.../test_main.cpp` |
| 7 | Deployed image | Whether RIG-1 runs this source is NOT VERIFIED | recorded `cfgx` frames, 3.3.0–3.3.6 |

## 10. Exact modified files

Staged with `git add` (not committed): 78 files, about 21 200 insertions, 797 deletions (`git diff --cached --shortstat`).

New (49):
* Backend:
  * `backend/torqva/simulation/{physics,sensors,faults,clock,experiments,datasets,jobs}.py`
  * `backend/torqva/analysis/sim_evaluation.py`
* Backend tests:
  * `backend/tests/sim_fake_engine.py`
  * `backend/tests/test_torqva_{physics_engine,sim_clock,sim_datasets,sim_evaluation,sim_experiments,sim_reliability,sim_service_engine}.py`
* Frontend:
  * `frontend/src/control/simDriveAdapter.js`
  * `frontend/src/pages/simulation/{clock,engineLab,liveSensors,scenarioEditor,simUi}.jsx`
  * `frontend/src/pages/simulation/{engineModel,simErrors}.js`
  * `frontend/src/pages/simulation/simEngine.css`
* Frontend tests:
  * `frontend/src/tests/torqva_{manual_control_sim,sim_engine}.test.jsx`
  * `frontend/src/tests/fixtures/{sim_drive_responses,sim_evaluation_result,sim_status_drive}.json`
* Browser scripts: `frontend/e2e/{sim-engine-v2,sim-phase1-closure}.e2e.mjs`
* Scripts:
  * `scripts/development/fit_physics_params.py`
  * `scripts/simulation/{benchmark_engine,eval_domain_analysis,reliability_probe}.py`
* Docs:
  * `docs/architecture/SIMULATION_ENGINE.md`
  * `docs/reports/simulation-engine-v2/{REPORT,CLOSURE_REPORT,FIRMWARE_AUDIT,AI_BASELINE,RELIABILITY}.md`
  * seven files in `docs/reports/simulation-engine-v2/evidence/`

Changed (29 pre-existing files):
* Backend:
  * `backend/torqva/service.py`
  * `backend/torqva/api/{routes,simulation_routes}.py`
  * `backend/torqva/incident_pipeline/dispatch.py`
  * `backend/torqva/shared/store.py`
  * `backend/torqva/simulation/{sim,simdevice}.py`
* Backend tests: `backend/tests/{test_torqva_simulation_advanced,test_torqva_launcher_gateway,test_torqva_copilot_correctness}.py`
* Frontend:
  * `frontend/src/app/{TorqvaApp.jsx,torqva.css}`
  * `frontend/src/control/MotionPanel.jsx`
  * `frontend/src/shared/api.js`
  * `frontend/src/pages/simulation/{lab,pages,scenario,twin}.jsx`
  * `frontend/src/pages/simulation/pipeline.js`
* Frontend tests: `frontend/src/tests/{torqva,torqva_physical,torqva_shell,torqva_sim_overview}.test.jsx`, each change commented
* Docs: `docs/architecture/{COMPATIBILITY_REGISTER,OPERATING_LIMITS}.md`
* Scripts: `scripts/development/{process_guard,copilot_gold}.py`
* Copilot gold set: `docs/eval/copilot/README.md`; `docs/eval/copilot/gold_successors.json` (six new entries)

Not changed: anything under `firmware/`. Not staged: `graphify-out/`, `backend/data/`, screenshots, `__pycache__`.

## 11. Remaining genuine issues

* **Owner decisions taken on 21 Dec 2026 (Phase 1 approval):**
  * the 6.0 V supervisor floor is retained provisionally, as a simulation-specific parameter (section 8a);
  * the simulated 70 % duty cap and 2400 rpm tier are retained, documented as not matching the firmware (section 8b);
  * the firmware findings are preserved as unresolved hardware issues (section 9);
  * the revised Copilot benchmark has its own evaluation version (`dev-v2`, `heldout-v2`, not comparable with v1), and Phase 2 needs a new independent
    held-out set (`docs/eval/copilot/README.md`);
  * Baselines 1 and 2 are preserved outside the repository with provenance (`docs/reports/simulation-engine-v2/BASELINE_DATASETS.md`).
* The live Copilot may still contradict the revised expectations, because `trip_guidance.py` still says "Neither restarts the motor" (section 9, item 5).
* The model's start-up sag is deeper than the rig's; recalibration is deferred until physical evidence exists (section 8a).
* The live run holds 10.6 MB more traced memory on `physics-2.1.0` than on `physics-2.0.0` at the 6 h cap. Not investigated.
* The dev launcher: `process_guard.py` crashed with `OverflowError` when Vite exited with an NTSTATUS code (0xC000013A), which took the whole dev
  stack down twice. Fixed, with a test that fails on the old code (`test_the_guard_passes_a_windows_ntstatus_exit_on_instead_of_crashing`). Why Vite received a Ctrl+C-type exit is NOT VERIFIED. Agent 2 reports that it stopped its first-pass review stack by the PID owning port 8012 or 5181, and by that backend's parent PID, never by image name. No console control event is sent anywhere in the launcher, the guard or their tests. After the full test suite, the owner's stack answered an authenticated `/api/torqva/status` (200), and `:5173` returned 200. It ended a third time later that day, with no agent and none of my commands running. Vite again exited with 0xC000013A, and this time the fixed guard passed the code on and stopped the backend cleanly ("the Vite dev server exited (code 3221225786)"). The npm parent printed `^C` too, so the Ctrl+C event reached every process on the console. That is consistent with Ctrl+C being delivered to the console this Claude Code session shares with its background tasks, rather than with any TORQVA code; it is NOT VERIFIED.
