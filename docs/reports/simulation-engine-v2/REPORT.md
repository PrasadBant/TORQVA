# Simulation Engine V2 (Phase 1): implementation and verification report

Date: 20–21 December 2026. Scope: software only. Nothing in this work opened a serial port, commanded the motor, flashed firmware or ran an OTA
deployment, and no firmware file was changed (`git diff --stat -- firmware` is empty). Every number below was measured on this laptop by the
script or test named next to it. Numbers that were not measured say NOT MEASURED or NOT VERIFIED. All results are **simulation performance,
not physical validation**.

The design is in `docs/architecture/SIMULATION_ENGINE.md`: equations, parameter provenance, sensor models, the fault and scenario schemas, the clock, the
REST contract, isolation, memory and limits.

**Superseded in part by the Phase 1 closure** (`CLOSURE_REPORT.md`, 21 December): the bench ramp now mirrors the deployed firmware (300 %/s,
`physics-2.1.0`), the bench device evaluates no threshold (`FIRMWARE_AUDIT.md`), and the AI results below are Baseline 1 (`physics-2.0.0`, ramp 30 %/s;
`AI_BASELINE.md`). Where this report and the closure report differ, the closure report holds.

## 1. Audit: before and after

| Capability | Before | After |
|---|---|---|
| Motor model | `MotorSim`: a quasi-static 12 V bench path and the 24 V research mode | Research mode unchanged (bit-identical, pinned by hashes). Bench mode is a dynamic RS-775 model: electrical, mechanical and thermal ODEs; exact zero-order-hold integration every 10 ms; energy accounting |
| Controller | Setpoint applied to the plant | Firmware-mirrored OPEN mode (duty + ramp limiter) and CLOSED mode (feed-forward table + PI), REGULAR / EXTENDED caps. Requested speed, requested PWM, applied PWM and actual rpm are reported separately |
| Sensors | Window-level synthetic values | Virtual A3144 (pulse times from the shaft angle), INA219, DS18B20 (lag + 0.0625 °C steps), ADXL345 (800 Hz, served at `/simulation/samples`), INMP441 (audio summary), RC522. Each has its own seeded stream |
| Faults | One injected hypothesis per run | 16 fault kinds: severity, start, duration, ramp, intermittency, several at once, removal. Ground truth has its own channel, absent from every measurement view |
| Scenarios | Preset start form | 13 templates; schema `torqva.sim.scenario/1`; save, duplicate, delete, import, export, run (Scenario Studio) |
| Time | The browser called `step` in a loop | Backend clock (`simulation/clock.py`): pause, resume, reset, single step, 1/2/5/10/20/50× and maximum. The achieved rate is measured; the data are identical at every rate (tested) |
| Batch, datasets, evaluation | Not available for the bench engine | Background jobs with progress and cancel: parameter sweeps; synthetic datasets with metadata, provenance and experiment-level splits; evaluation with measured metrics (Lab) |

Removed in the same change (No-Legacy policy): the quasi-static bench path in `sim.py`; the browser stepping loop and `api.start` / `api.step`
in the frontend; the Scenario page's preset start form. Kept on purpose:
* The `compat_24v` research-baseline mode, registered in `COMPATIBILITY_REGISTER.md`.
* The backend routes `POST /simulation/start` and `POST /simulation/step`. Their callers are the attestation warm-up (`api/routes.py`), 17 backend test
  files (corrected at closure: the earlier count of 31 included `__pycache__`) and the older e2e review scripts (`frontend/e2e/dv2-lib.mjs`, `page2/3/4-visual-review.mjs`). Retiring them in favour of scenarios is an
  owner decision; it is not part of this change.

## 2. Model, parameters, sensors, faults

The fit (`scripts/development/fit_physics_params.py`, re-run on 20 Dec): K_e = 3.1996 V/krpm (3.2 kept), B = 1.34e-4 N m s/rad, supply path
2.44 Ω. RMS scaled residual 2.11. Speed is 2.6–7.0 % low at four of five recorded bands and +8 % at full PWM. This is a fit to five operating
points, **not a calibration**. Every parameter carries a provenance label (FITTED, ASSUMED, CONFIGURABLE, REPO_DEFAULT) at
`GET /simulation/engine`, and the Lab shows the table.

Independent checks made during integration:
* The ZOH matrices agree with `scipy.linalg.expm` to about 4e-16.
* At 50 % duty for 30 s: true speed 1608.9 rpm, Hall measurement 1608.4 rpm, at 1.229 A and 11.90 V.
* The steady torque balance closes to −2.5e-5 N·m.

## 3. Measured performance

| Measurement (script) | Result |
|---|---|
| One run, healthy, 600 virtual s (`scripts/simulation/benchmark_engine.py`) | 1.30 s wall: **461×** real time |
| One run, several faults | **335×** |
| Batch of 8 scenarios: sequential / 2 processes | 382× / 566×; the process results are identical to the sequential ones |
| Determinism, 3 repeats | identical |
| Dataset generation | 2.1 experiments/s (386 windows/s) |
| Headless, 6 virtual hours, rows streamed | RSS 64.7 → 64.4 MB; tracemalloc peak 1.7 MB |
| Live service, one 6 h run without a scenario (`step()` loop, tracemalloc on) | 21 600 windows in 216.7 s (about 100×). The run stops at the 6 h cap. At the cap: 76.6 MB traced, 264 MB RSS. After a reset in the same run: 0.4 MB traced |
| Live clock at maximum (`SimulationService` + `SimClock`, rate 0, 30 s wall each, no tracemalloc, nothing else running) | healthy: 4 554 virtual s in 30 s = **152×**; rotor imbalance: 145×. The clock's own windowed achieved-rate reading: 156× and 133×. Never `lagging` |
| Browser, clock at 10× (`frontend/e2e/sim-engine-v2.e2e.mjs`) | achieved 10.09×, 10.10× and 10.17× (three runs) |
| The Lab form's default evaluation (24 experiments × 120 s, both modes) | 16.7 s wall, measured while the full test suite was also running |

Before/after speed: the old browser loop's rate was NOT MEASURED, so there is no measured "before" figure.

## 4. Measured evaluation (`analysis/sim_evaluation.py`, 200 experiments, test split of 40)

| Metric | As deployed (research models) | Engine-fitted |
|---|---|---|
| Window false-positive rate | 1.00: every healthy scored window was flagged, so the research models do not transfer to the bench engine | 0.313 |
| Event recall | — | 16 / 35 |
| Detection latency | — | median 7 s, mean 36.5 s, p90 97 s (n = 16) |
| Classification | — | 11 / 11 correct when confident; 11 / 30 of all events |
| Recovery | — | 2 of 7 runs returned to normal |
| Housing forecast (after recalibration) | — | MAE 0.68 °C against 1.53 °C for persistence; interval coverage 0.73 |

These results are weak, and they are reported as measured. Because of the FPR of 1.00, live bench runs use a detector and a thermal tracker fitted on
the engine's own healthy runs; the status block says so (`model_set`). A dataset or an evaluation never replaces a trained model.

## 5. Verification

| Check | Result |
|---|---|
| Backend, full suite on the final tree (16 min 46 s) | 2359 passed, 1 skipped (POSIX permission bits, Windows), 1 failed: `test_this_repository_passes_every_integrity_check`, only because the new files are untracked. It passes with the files in a temporary git index (next row) |
| Integrity, with the new files in a temporary git index | `check_repo_integrity.py` 0 errors; `test_repo_integrity.py` 53/53 |
| Frontend | Vitest 987/987 (80 files); `vite build` OK |
| Real browser, isolated review stack (:8012 / :5181), `frontend/e2e/sim-engine-v2.e2e.mjs` | 19/19. Covers: templates; clock run, pause, step, reset and rate; the SET SPEED ack; an out-of-range duty is blocked; sensor tiles; the ADXL345 waveform; the ground-truth panel; no load torque in the measured window; the provenance table; a sweep job end to end; both themes; no console errors; no 4xx/5xx; no device, firmware or OTA request |
| Bridge isolation | The service tests replace `bridge.request_command` with a recorder: 0 calls. Live memory probe: 0 calls |
| Copilot | Its context comes from an allow-list of overview keys, not from `/status`. A test steps a faulted bench run and checks the context of eight pages for ground-truth keys and the fault label: none present. The claim validator against "simulated … is physical" is unchanged |

Faults found during integration and fixed. Each is pinned by a test that was seen failing on the faulty code: either before the fix, or with the fix reverted for one run (StrictMode, the 6.0 V floor, the 6 h cap, the scenario-ended note):
1. The 12 V supply sags to about 8.3 V while accelerating, which tripped the simulated device's 9 V VOLTAGE limit. The bench floor was set to
   6.0 V, from the firmware's minimum supply for voltage compensation. Withdrawn at closure: that constant is not an undervoltage protection, and the
   deployed firmware evaluates no voltage threshold, so the bench device now evaluates none (`FIRMWARE_AUDIT.md`).
2. The Lab's job forms sent field names the backend never accepted, and its result view looked for keys the evaluation does not produce. The forms
   now send the backend's spec shapes, and a backend test posts the exact form bodies. The result views read the real sweep and evaluation
   schemas; a Vitest test renders a real evaluation result (`frontend/src/tests/fixtures/sim_evaluation_result.json`).
3. Under React StrictMode (the dev build), the Lab and the scenario editor dropped every response, so the browser showed no scenarios and no jobs while all
   unit tests passed.
4. The Live Monitor's accelerometer reader did not understand the `/simulation/samples` response, so the 800 Hz waveform was never drawn.
5. A sweep with a shorter `duration_s` failed on templates with a later stage. A sweep of a saved scenario, or of a listed template id (`tpl_…`), was not
   found. A run started without a scenario never ended, so its memory had no bound.
6. A finished scenario left the clock paused with no explanation. The clock card now says the scenario reached its duration and that Reset runs it again.

## 6. Acceptance criteria (brief §21)

| # | Criterion | Status | Evidence / gap |
|---|---|---|---|
| 1 | Operate entirely without connected hardware | MET | Every test, probe and browser run here used no device; `TORQVA_AUTOCONNECT=0`; firmware diff empty |
| 2 | A mathematically consistent DC motor | MET (software); not calibrated | §2; analytic step responses, convergence and energy-balance tests in `test_torqva_physics_engine.py` |
| 3 | Realistic, internally consistent virtual sensor data | MET for consistency; realism of vibration and acoustics is a simplified model | All sensors derive from the shared plant state; the Hall measurement matches true speed within 0.5 rpm at steady state |
| 4 | Configurable virtual fault experiments | MET | 16 kinds; Scenario Studio fault editor; `/simulation/faults`; scheduled onset, ramp, intermittency, removal |
| 5 | Simulated telemetry in the existing AI and visualisation workspaces | MET, with one PARTIAL | Live Monitor, Digital Twin, Lab and the diagnostic pipeline run on the engine, as the browser check and screenshots show. **PARTIAL: Manual Control.** The simulated drive (START, SET_PWM, SET_SPEED, SET_RAMP, STOP, validated like the firmware) lives in Scenario Studio. The physical Manual Control panel was left unchanged, as §13 requires, and does not drive the simulator. The diagnostic pages were not separately re-reviewed in the browser |
| 6 | Reproducible synthetic datasets | MET | Same spec and seeds give identical datasets (dataset tests); experiment-level splits; provenance SIMULATED; CSV/JSON/ZIP export |
| 7 | Evaluate the existing diagnostic intelligence independently | MET; the results are weak | §4: ground truth is used only by the scorer |
| 8 | Automated parameter sweeps and batch experiments | MET | Background jobs with progress and cancel; sweep run end to end in the browser |
| 9 | Strict physical/simulation isolation | MET in software | Bridge recorder: 0 calls in the tests and probes. The browser made no device, firmware or OTA request. A test checks that the Copilot context of eight pages never holds ground truth (`test_the_copilot_context_never_carries_simulation_ground_truth`). `use_ground_truth_labels` stays at its default False (`analysis/pipeline.py:45`); no code sets it. `sim_evaluation.py` and `fit_engine_models` keep fitted models in memory and write no model file (no registry or artifact write in the module). Datasets refuse the recordings folder |
| 10 | Preserve existing legitimate functionality | MET | The full backend suite and Vitest pass; the research mode is bit-identical (hash tests). Tests changed for removed designs carry a comment giving the reason |
| 11 | Pass the regression and numerical-correctness checks | MET, except the expected integrity failure on untracked files | §5 |

§17: one architect (this session, Opus 5.5) and three agents spawned with `model: sonnet` (physics and sensors; data and evaluation;
integration and UI), each owning separate files. The architect's effort setting is not visible to the session: NOT VERIFIED.

§20 before/after: §1 compares capabilities before and after. No speed figure exists for the old browser-stepped loop (NOT MEASURED).

## 7. Files

New: `backend/torqva/simulation/{physics,sensors,faults,clock,experiments,datasets,jobs}.py`, `backend/torqva/analysis/sim_evaluation.py`;
`backend/tests/test_torqva_{physics_engine,sim_clock,sim_experiments,sim_datasets,sim_evaluation,sim_service_engine}.py`, `backend/tests/sim_fake_engine.py`;
`frontend/src/pages/simulation/{clock,engineLab,liveSensors,scenarioEditor,simUi}.jsx`, `{engineModel,simErrors}.js`, `simEngine.css`;
`frontend/src/tests/torqva_sim_engine.test.jsx`, `frontend/src/tests/fixtures/sim_evaluation_result.json`, `frontend/e2e/sim-engine-v2.e2e.mjs`;
`scripts/development/fit_physics_params.py`, `scripts/simulation/benchmark_engine.py`; `docs/architecture/SIMULATION_ENGINE.md`, this report.

Changed: `backend/torqva/simulation/{sim,simdevice}.py`, `backend/torqva/service.py`, `backend/torqva/api/simulation_routes.py`,
`backend/torqva/incident_pipeline/dispatch.py` (`reserve_seq`), `backend/torqva/shared/store.py` (`sim_scenario` kind),
`backend/tests/test_torqva_simulation_advanced.py`; `frontend/src/app/TorqvaApp.jsx`, `frontend/src/shared/api.js`,
`frontend/src/pages/simulation/{lab,pages,scenario,twin}.jsx`, `pipeline.js`; four existing frontend test files, each with a comment explaining the change;
`docs/architecture/COMPATIBILITY_REGISTER.md`.

## 8. Limits and open owner decisions

* The model is fitted to a few operating points. Vibration, acoustic and fault signatures are simplified models, not validated signatures.
* Resolved at closure: the bench mirrors the deployed `main.cpp` ramp of 300 %/s (the library default is 30 %/s).
* Resolved at closure (`FIRMWARE_AUDIT.md`): the deployed firmware evaluates no protection threshold; `OPERATING_LIMITS.md` was corrected.
* Live memory grows about 3.6 KB per simulated second, up to the 6 h cap, because the incident pipeline indexes a run's whole window history.
* Resolved at closure: the Live Monitor's Event timeline wrapping (not caused by this change: no diff in its files) was fixed in `torqva.css`.
* Physical calibration would need: nameplate data, locked-rotor R and L, a coast-down, a thermal step test with the DS18B20 position recorded, a healthy ADXL345
  spectrum per speed, and recorded fault runs with known masses.

Nothing is committed or pushed. The working tree holds the change for review.
