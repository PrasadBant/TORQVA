# Phase 5: performance engineering and test acceleration

**Software only.** The hardware stayed disconnected: no serial port, motor command, firmware change, flash or OTA.

**Status: development-complete, approved by the owner on 23 December 2026, with the performance and verification limitations listed below.** Three targets were missed: the backend suite does not finish in 120 s, the frontend suite gained 14.5 to 52 %
depending on the comparison (target 30 %), and API p95 stays above 100 ms from 16 simultaneous clients. One incident touched production data and was fully reversed (see "Production data").
A cold Simulation start is faster but needs more memory for a few seconds.

Everything here was measured unless marked otherwise. **NOT VERIFIED** was not done.

## Before and after

"Before" is commit `add3690`. The laptop ran about 2.5 times slower during the first baseline than later in the day, so the table uses only pairs in which the old and the new code
ran under the same conditions, close together. Ranges are separate runs. The first baselines are listed under "Measurement notes".

| Metric | Before | After | Improvement |
|---|---|---|---|
| Backend full-suite duration (inside the workflow, 8 workers) | 474.9 s | 335.6 s, with 120 more tests | 29 % |
| Frontend full-suite duration | 81.4 / 83.1 / 66.8 / 47.0 / 47.2 s | 39.0 / 50.1 / 47.6 / 37.6 s | 52, 40, 29 and 20 %; inside the workflow 27 % (135.0 to 98.9 s); 14.5 % in the first comparison |
| Production build duration | 12.8 s | 12.8 s | none |
| Total regression workflow duration (8 workers) | 474.9 s | 335.7 s | 29 % |
| Backend CPU: first Simulation start, cold (all processes) | 46.4 CPU-s | 40.1 CPU-s, of which about 6 in the backend process | 14 %; the work moved to other cores |
| Backend CPU: first Simulation start, cached (all processes) | 28.5 CPU-s | 1.9 CPU-s | 93 % |
| Backend peak memory (API load) | 405 MB | 405 MB | none |
| Peak memory of all processes, cold Simulation start | 479 MB | 710 MB | **231 MB more**, for the seconds of the first start |
| Peak memory of all processes, cached Simulation start | 479 MB | 129 MB | 73 % |
| Backend suite peak memory (8 workers) | not measured (6 workers: 3.3 GB) | 3.5 GB | none claimed |
| API p50 / p95 / p99, browser attached, Simulation at 1x | 15 to 23 / 35 to 64 / 56 to 106 ms | 10 to 12 / 20 to 30 / 29 to 39 ms | p95 42 to 53 % |
| API p95, 8 clients | 107 / 81 ms | 85 / 57 ms | 21 to 30 % |
| API p95, 16 clients | 200 / 187 ms | 172 / 108 ms | 14 to 42 %, above the 100 ms target |
| Simulation cold startup | 26.4 s | 7.6 s | 71 % |
| Simulation warm startup (model cache filled) | 11.5 s | 0.05 s | 99 % |
| Simulation throughput (median of five) | 223x real time | 263x real time | 18 % |
| Initial frontend JavaScript | 901,527 bytes (253,507 gzip) | 494,758 bytes (143,575 gzip) | 45 % (43 % gzip) |
| Page navigation latency, first visit (median) | 35 / 39 ms | 63 / 32 ms | none shown |
| Page navigation latency, repeated visit (median) | 21 / 20 ms | 24 / 18 ms | none |
| Digital Twin frame time p50 / p95 | 4.2 / 4.3 ms | 4.2 / 4.3 ms | none (about 230 frames/s) |
| Pin Mapping frame time p50 / p95 | 4.2 / 8.3 ms | 4.2 / 8.3 ms | none (about 220 frames/s) |
| 3D full rebuild (median) | 87.5 ms | 88.8 ms | none, this code was not changed; below the 100 ms target in this pair, but 104 ms in an earlier run |
| Browser memory after a tour of 12 pages | 10.4 MB | 10.4 MB | none |
| AI inference: detector score of one window | 0.017 ms | 0.017 ms | none, the models and their arithmetic are unchanged |
| AI analysis: one diagnostics tick | 87 / 89 ms | 49 / 54 ms | 40 to 44 % |

The initial CSS (295 KB, 49 KB gzip) is unchanged. On a local connection the smaller JavaScript does not change the time to the first paint (312 to 352 ms before, 328 to 380 ms after);
a slower link should show it, but that is NOT VERIFIED.

## Causes and corrections

| Cause | Correction | Files |
|---|---|---|
| Every `SimulationService` fitted the research model set again (10 to 16 s). The live detector was cached, the research set was not | The research set goes through the same versioned, hash-checked cache. Every service gets its own copy | `sim_model_store.py`, `service.py`, `analysis/sim_evaluation.py` |
| A cold start fitted everything in the backend process, one run after another | Missing models are fitted in child processes that only fill the cache; the backend validates and loads the result. If a child fails, the backend fits as before. `TORQVA_SIM_FIT_PROCESSES=0` turns it off | `sim_model_store.py`, `service.py` |
| The cache key did not cover `simulation/physics.py`: a change there could have loaded detectors fitted on the old engine | Added to the key, with a test that traces every file a fit executes | `sim_model_store.py` |
| The simulation step repeated work whose inputs had not changed (window functions, fault factors, feed-forward table, median of the pulse periods) | Computed once per input | `simulation/physics.py`, `sensors.py`, `sim.py` |
| Each analysis tick deep-copied the active reference with its raw window (up to 6,000 rows) | `active()` leaves the window out, as `get()` and `list()` already did; no caller reads it | `intelligence/references.py` |
| Cached engine results were pickled and unpickled for every reader; forecasts were verified about four times per request; correlations were computed twice; the whole history was rebuilt to read its end | Stored once in serialised form; verified once per observation; each pair once; only the rows that are read | `intelligence/` (seven files), `safety/limits_manager.py` (a cheaper copy of the same table) |
| `React` was bundled into the chart chunk, so the first page loaded the whole chart library | Chunks are split by package | `frontend/vite.config.js` |
| Several display polls kept running in a hidden tab | They pause, and read once when the tab is shown. Device commands, alarms and the telemetry stream are not affected. Proven by a unit test; request rates in a hidden browser tab are NOT VERIFIED | `frontend/src/shared/visiblePoll.js` and nine pages |

Three defects were found on the way and corrected:

* **`SimClock.pause()` could return before the window in progress had finished**, so the reported time was not final. It now waits for that window (at most 2 s). New regression test.
* **Two backend tests left process-wide state behind** (an active recording, and a speed limit of 2,400 rpm). The physical-payload test failed or passed depending on which module ran before
  it on the same worker. A fixture now restores both after every module. No assertion was changed.
* **The storage guard was off between two tests** (see "Production data").

## Proof that results did not change

* **Simulation engine:** 141 cases (scenarios, faults, seeds) are bit-identical between the old and the new code: window hashes, windows, ground truth and raw sample buffers.
* **Models:** a research set that was fitted, stored and loaded equals a fresh build in all of its numbers. A live detector fitted in child processes equals one fitted in the test process. Both
  comparisons run uncached in every complete regression (`backend/tests/test_torqva_p5_model_cache.py`). No model was retrained for use, promoted or given another threshold.
* **Analysis responses, Physical:** 32 of 32 captured responses are identical.
* **Analysis responses, Simulation:** 63 responses were compared in two runs of each version, each with another `PYTHONHASHSEED`, a fixed clock and the real-time effects below removed on both sides.
  57 are identical. The other six are `/status`, and differ only in the identity of the model cache (file name, id, code hash, source) and the recorded fit time.
* **Real-time effects.** Without that removal, responses vary from run to run in the old and in the new code: a background thread (`copilot-prewarm`) also evaluates anomalies, which moves
  `persistence_count` by one; the count of eligible sessions is cached for 5 s; and a background audit of recordings finishes at varying moments. This code was not changed.
* **3D:** all 14 lifecycle checks pass on the old and the new build, including no growth of GPU objects and WebGL contexts and recovery after a lost context. The Phase 3B check was not changed.

## Tests

| Final regression | Collected | Passed | Failed | Skipped |
|---|---|---|---|---|
| Backend (pytest) | 2,945 | 2,944 | 0 | 1 (POSIX permission bits do not exist on Windows) |
| Frontend (Vitest) | 1,051 in 88 files | 1,051 | 0 | 0 |

The production build passed. The integrity check reports 0 errors and 16 review items on the staged tree. The backend suite was run again after the write guard was added (the figures above); the
frontend result is from the previous run, because no frontend file changed afterwards. The complete regression ran three times on the final code or a close predecessor and was green each time:
249 s, 345 s and 336 s. The commit before this phase had 2,821 backend and 1,050 frontend tests; its workflow failed in the paired run with one order-dependent backend test (explained above)
and four frontend tests that timed out while everything ran at once.

* **Workers:** eight pytest workers with `--dist loadgroup` (ten were slower: 222 s against 206 s), one BLAS thread each. The runner lowers the number when memory is short. Vitest keeps its default.
* **Fast workflow:** run once on this whole change (68 changed files, 92 related backend test files): 264 s, green. It is only fast for a small change.
* **Expensive fixtures:** 41 research fits (416 s summed) and 9 live fits (173 s) became one shared, validated cache and two deliberate uncached fits. A copy of the API is still built for every
  test that needs one; its field validators are now shared (0.50 s to 0.33 s for each build), and a test compares both forms.
* **Artifacts reused:** only the fitted models, in `%TEMP%/torqva-test-models`, keyed by engine, feature contract, numpy version and source hash. No test result is ever reused.
* **No test was removed, skipped or weakened.** All 2,821 backend and 1,050 frontend tests of `add3690` still exist by name, and the diff of the test files removes no assertion. The new tests are listed under "Modified files".
* **Slowest remaining tests** (paired run): simulated evaluation (61 s), extended suites (45 s), the integrity check (39 s), 28 recovery scenarios (36 s), reference ablation (35 s), uncached live fit
  (33 s), recorded sessions (30 s), all scenario templates (27 s). Most are real evaluations on engines whose results must not change.
* **Why 120 s was not reached:** the tests of the paired run sum to 1,760 s of worker time on six physical cores. Going further would need smaller evaluations or an API that is assembled differently in tests than in production.

The three workflows (fast, complete, release) are in `scripts/development/run_all_checks.py` and described in `docs/testing/TESTING_WORKFLOWS.md`. The complete workflow compares the collected
tests with the results and fails when one is missing or counted twice. **The release workflow was planned (`--plan`) but not run**: it includes a 60-minute endurance run.

## Production data

**Incident.** On 23 December 2026 between 12:23 and 12:24 a temporary diagnostic plugin of mine wrote synthetic fixture rows into four files of `backend/data`: `action_recommendations.json`,
`diagnostic_investigations.json`, `prediction_history.json` and `recovery_verifications.json`. It ran between two tests, when pytest had cleared the variable the storage guard relied on.

* The four files were restored from the Phase 3 backup, whose copies are byte-identical to the state recorded before this phase. The altered files are kept outside the repository.
* **Nothing legitimate was lost.** Every row that the altered copies held in addition to the backup is synthetic (device `FIXTURE-1` or the fixture clock), the backend was not running, and no
  production file has a modification time after the manifest was taken (11:37 on the same day, before the first change of this phase).
* The default locations are now refused for a whole pytest session, with a test. Another test helper that could have replaced the git index of the checkout, when pytest inherits `GIT_INDEX_FILE`, was fixed too.
* **A barrier was added behind that rule** (`backend/torqva/write_guard.py`). It refuses the write itself: open for writing, rename, delete, copy, new folder and SQLite, below `backend/data`,
  `backend/sessions`, `backend/torqva/data` and `sessions`. It covers the test session, its parallel workers, plugins and hooks between two tests, threads, and child Python processes that import
  `torqva`. A refused write is logged and fails the run even if the code swallowed the error. The isolated backend used by the browser, load and endurance scripts uses the same guard.
  `test_torqva_p5_write_guard.py` replays the incident in a temporary repository.
* **What it does not cover:** programs that are not Python, child processes that never import `torqva`, and a script outside pytest that starts `backend/main.py` itself, because that is the application.
  Engines built by any other script still save nothing unless they are given a path. The maintenance scripts that exist to change real data are unchanged.
* Final comparison with the state before this phase: 0 added, 0 removed, 0 changed of 3,455 files.
* All 20 contaminated Physical models are still quarantined, and no Physical or Simulation model is active.

## Measured graphics environment

ANGLE on an NVIDIA GeForce RTX 3050 Laptop GPU (Direct3D 11), headless Chrome at 1440 x 900 with the discrete GPU requested. Intel graphics: NOT VERIFIED in this phase. Frame times were
measured while orbiting. The WebGL warning "object does not belong to this context" appears equally on the old and the new build after the forced context losses.

## Measurement notes

* Machine: six cores (i5-11400H), 15.7 GB memory of which about 5 GB were free, Windows 11, mains power.
* The laptop's speed varies by itself: the same regression took between 249 and 345 s. Treat every single figure with that in mind.
* The complete workflows ran in the order new (345 s), old (475 s), new (336 s), eight workers each; the table uses the last two. The old copy is an export of `add3690`. The old suite alone took 464 s and the new one alone 206 s, but at different
  times of the day, so no improvement is claimed from those two.
* The old frontend copy lacked the firmware folder, so two of its tests failed on missing files in the timing pairs (and a third once). The number of tests was the same.
* CPU and memory of the Simulation start were measured over all processes, sampled every 50 ms, including the measuring script itself. The start times in the table are from another pair; this pair gave
  32.2 to 10.3 s cold and 13.8 to 0.06 s cached.
* First baselines (slow machine state, not used in the table): backend 424 s with six workers, Vitest 57.1 s, build 26.1 s, cold start 48.9 s, warm start 22.5 s, engine 136x.
* Windows went into standby between 12:57 and 13:23. The runs of that period were repeated with a request to stay awake, except the fourth frontend pair, which is reported as such.
* One measurement chain was stopped by the tool because the system was low on memory. The regression runner therefore runs the frontend checks one after another beside the backend.

## Remaining limitations

* The complete backend regression takes longer than 120 s, and the frontend acceleration varies between comparisons.
* A cold Simulation start peaks at 710 MB instead of 479 MB.
* Page navigation, 3D frame times and the production build time did not change.
* The release workflow was not run.
* API p95 is above 100 ms from 16 simultaneous clients: one Python process saturates one core.
* After this change the first Simulation start on each installation fits the models once (about 8 s), because the cache key changed. Later starts load the cache until the fitting code changes.
* The Simulation cockpit still polls ten endpoints every 1.5 s while the tab is visible. They form one consistent snapshot, so this was left alone.
* One Vitest subset run of 381 tests had a single failure under heavy load that was not identified; every later run passed.
* Telemetry and WebSocket code was exercised by the browser tour only and not changed. **Its behaviour under load is NOT VERIFIED in this phase.**
* While a debug script of mine crashed and closed its browser, the WebSocket library logged one exception (`'WebSocketProtocol' object has no attribute 'transfer_data_task'`). Two complete, unfiltered
  browser tours, one on each version, did not show it. The cause was not established.
* Extended endurance runs, a connected board, Intel graphics and a slow network: NOT VERIFIED.

## Modified files

**Product code (28):** `backend/torqva/analysis/sim_evaluation.py`, `backend/torqva/intelligence/anomaly.py`, `backend/torqva/intelligence/investigation.py`, `backend/torqva/intelligence/measurements.py`, `backend/torqva/intelligence/prediction.py`, `backend/torqva/intelligence/recommendation.py`, `backend/torqva/intelligence/recovery.py`, `backend/torqva/intelligence/references.py`, `backend/torqva/intelligence/snapshots.py`, `backend/torqva/safety/limits_manager.py`, `backend/torqva/service.py`, `backend/torqva/sim_model_store.py`, `backend/torqva/simulation/clock.py`, `backend/torqva/simulation/physics.py`, `backend/torqva/simulation/sensors.py`, `backend/torqva/simulation/sim.py`, `backend/torqva/storage_paths.py`, `backend/torqva/write_guard.py` (new), `frontend/src/device/wifiProvisioning.jsx`, `frontend/src/device/wirelessWorkspace.jsx`, `frontend/src/pages/evaluation/PerformanceEvaluationPage.jsx`, `frontend/src/pages/learning/ContinuousIntelligencePage.jsx`, `frontend/src/pages/physical/honest.jsx`, `frontend/src/pages/physical/physical.jsx`, `frontend/src/pages/workflow/coordinator.jsx`, `frontend/src/shared/SimDomainNotice.jsx`, `frontend/src/shared/v2/useSignal.js`, `frontend/src/shared/visiblePoll.js` (new).

**Tests (33):** `backend/tests/app_build_cache.py` (new), `backend/tests/conftest.py`, `backend/tests/p2c_isolation_probe.py`, `backend/tests/p2d_composition_probe.py`, `backend/tests/sim_model_fixtures.py` (new), `backend/tests/test_repo_integrity.py`, `backend/tests/test_torqva_p2c_isolation.py`, `backend/tests/test_torqva_p2c_model_store.py`, `backend/tests/test_torqva_p3_jobs_clock.py`, `backend/tests/test_torqva_p5_api_performance.py` (new), `backend/tests/test_torqva_p5_app_build_cache.py` (new), `backend/tests/test_torqva_p5_model_cache.py` (new), `backend/tests/test_torqva_p5_write_guard.py` (new), `frontend/src/tests/dv2_action_plan.test.js`, `frontend/src/tests/dv2_cause_status.test.js`, `frontend/src/tests/dv2_recovery_outcome.test.js`, `frontend/src/tests/dv2_target_reached.test.js`, `frontend/src/tests/setup.js`, `frontend/src/tests/torqva_api.test.js`, `frontend/src/tests/torqva_chart_axis.test.js`, `frontend/src/tests/torqva_charts.test.jsx`, `frontend/src/tests/torqva_charts_decimation.test.jsx`, `frontend/src/tests/torqva_pin3d_breadboard.test.js`, `frontend/src/tests/torqva_pin3d_guide.test.js`, `frontend/src/tests/torqva_pin3d_live.test.js`, `frontend/src/tests/torqva_pin3d_parts.test.js`, `frontend/src/tests/torqva_pin3d_quality.test.js`, `frontend/src/tests/torqva_pin3d_scene.test.js`, `frontend/src/tests/torqva_plain.test.js`, `frontend/src/tests/torqva_structure.test.js`, `frontend/src/tests/torqva_twin_evidence_replay.test.js`, `frontend/src/tests/torqva_twin_hardware.test.js`, `frontend/src/tests/torqva_visible_poll.test.js` (new).

**Scripts and configuration (5):** `frontend/vite.config.js`, `scripts/check_repo_integrity.py`, `scripts/development/run_all_checks.py`, `scripts/testing/p2c_snapshot_data.py`, `scripts/testing/reliability/isolated_backend.py`.

**Documentation (5):** `AGENTS.md`, `README.md`, `docs/architecture/TORQVA_ARCHITECTURE.md`, `docs/reports/performance-engineering-v1/REPORT.md` (new), `docs/testing/TESTING_WORKFLOWS.md` (new).
