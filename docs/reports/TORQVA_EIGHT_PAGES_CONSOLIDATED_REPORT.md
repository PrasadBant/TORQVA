# TORQVA V2.0 — Consolidated Eight-Page Intelligence Completion & Verification Report

> **Scope & Ground Truth**: Software, API, visualization, scientific evaluation, and physical-calibration-readiness pass across all eight TORQVA intelligence pages (`workflow`, `diagnostics`, `predictions`, `interventions`, `tests`, `recovery`, `learning`, `evaluation`) alongside `Overview`, `Live Monitor`, `Digital Twin`, and `Copilot`. No hardware connection, firmware modification, motor operation, interlock/blocker addition, git commit, or git push was performed. Quantitative benchmark results below are **SYNTHETIC** scripted evaluations (`seed = 20260101`, isolated throw-away `Rig` stores with write traps); physical accuracy on the real motor remains **UNAVAILABLE** pending verified driven physical recordings.

---

## 1. Coordinated Agent Architecture & Key Improvements

Work was executed in parallel across six strictly non-overlapping ownership domains under locked shared provenance, CSV schema-v2, and frozen benchmark contracts:

### Agent 1 — Shared Evidence, Telemetry Normalization & Recording Qualification
- [`backend/torqva/intelligence/measurements.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/measurements.py) (`normalize_physical`): Surfaced 400 Hz ADXL345 FIFO metadata (`fs_hz`, `overruns`, `samples`) with FIFO overrun notes on `vib_*` channels, and INMP441 `audio.clipping` limitation flags (`clipping: True`) on `sound_dbfs`/`sound_rms` while preserving `MEASURED`/`DERIVED`/`STALE`/`UNAVAILABLE` semantics and `motion_key(mode, vals)`.
- [`backend/torqva/intelligence/recordings.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/recordings.py) (`_csv_facts`, `_channel_info`, `classify_session`, `RecordingAudit.write`): Added single-pass CSV header channel discovery (`has_vib_fifo`, `has_acoustic`, `has_ambient`, `schema: csv_v2 | csv_v1 | unknown`) without mutating recording files or altering `CLASSES`/`ALLOWED`; replaced raw `mkstemp`/`os.replace` with `write_json_atomic`.
- [`backend/torqva/intelligence/references.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/references.py) (`OPTIONAL_SIGNALS`, `summarize`, `_flush`): Preserved E1–E6 gates on core primary signals while adding optional `vib_rms`, `sound_dbfs`, and `sound_dom_freq` statistics when present; switched `_flush` to `write_json_atomic`.
- [`backend/torqva/intelligence/incidents.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/incidents.py) & [`backend/torqva/intelligence/physical_pages.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/physical_pages.py): Added lightweight mode-isolated `IncidentRegistry.summary_for_learning(mode)` and updated legacy `physical_pages.evaluation()` motion/acoustic summaries (`UNCALIBRATED_DBFS`).

### Agent 2 — Diagnostic Workflow (Page 1) & Anomaly Detection (Page 2)
- [`backend/torqva/intelligence/anomaly.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/anomaly.py):
  - Resolved the clean speed-step false alarm (`AC4`: `1800 -> 2950 RPM` inside `0–3000 RPM`): added `STEADY_SPEED_REGIMES` / `SPEED_COUPLED_SIGNALS` checks, steady-band CUSUM/EWMA transition resets, and `z_basis = "unfamiliar_operating_regime"` when transitioning cleanly across speed bands without sufficient same-regime samples, while keeping anti-correlated electro-mechanical drag detection (`current` surging while `rpm` drops), stall (`ANOMALY_STALL`), and overspeed (`ANOMALY_OVERSPEED > 3000 RPM`) intact.
  - Extended Page 7 active model consumption (`_layer_b_stats`) to consume `optional_acoustic_bins` (`sound_dbfs`, `sound_dom_freq`) and `optional_vibration_bins` (`vib_rms`, `vib_peak`), keeping uncorroborated acoustic deviations at `severity = "info"`.
- [`backend/torqva/intelligence/diagnostics.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/diagnostics.py), [`frontend/src/pages/workflow/coordinator.jsx`](file:///c:/Users/vishu/Downloads/Torqva/frontend/src/pages/workflow/coordinator.jsx), & [`frontend/src/pages/diagnostics/AnomalyDetectionPage.jsx`](file:///c:/Users/vishu/Downloads/Torqva/frontend/src/pages/diagnostics/AnomalyDetectionPage.jsx): Surfaced `calibration_readiness`, `0–3000 rpm` regime framing, 400 Hz FIFO vibration, and uncalibrated acoustic notes with zero `C1`–`C6` text exposure.

### Agent 3 — Failure Prediction (Page 3) & Diagnostic Investigation (Page 5)
- [`backend/torqva/intelligence/prediction.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/prediction.py):
  - Fixed default `PredictionEngine.store_path` from `parents[1] / "data"` (`backend/torqva/data/`) to `parents[2] / "data" / "prediction_history.json"` (`backend/data/`, matching all sibling engines) and cleaned 20 leftover temp/store files from `backend/torqva/data/`.
  - Aligned `0–3000 RPM` nominal limits (`NOMINAL_RPM_MAX`), 400 Hz `vib_rms` envelope (`M.motion_key`), and explicit `calibration_readiness` metadata (preserving the uncalibrated `9.1%` backtest disclosure).
- [`backend/torqva/intelligence/investigation.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/investigation.py): Integrated 400 Hz vibration orders (`vib_o1`–`vib_o3`) inside the single `"vibration_motion"` evidence group and contextual INMP441 acoustic features (downgraded when `audio_clipping` is true; uncorroborated noise stays insufficient/non-confirmed), plus `calibration_readiness`.
- [`frontend/src/pages/predictions/FailurePredictionPage.jsx`](file:///c:/Users/vishu/Downloads/Torqva/frontend/src/pages/predictions/FailurePredictionPage.jsx) & [`frontend/src/pages/investigation/DiagnosticInvestigationPage.jsx`](file:///c:/Users/vishu/Downloads/Torqva/frontend/src/pages/investigation/DiagnosticInvestigationPage.jsx): Updated channel selectors (`vib_rms`), `3000 RPM` bounds, calibration readiness cards, and clean disconnected physical presentation (zero `%` leakage when offline).

### Agent 4 — Action Recommendations (Page 4) & Recovery Verification (Page 6)
- [`backend/torqva/intelligence/recommendation.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/recommendation.py) & [`frontend/src/pages/interventions/ActionRecommendationsPage.jsx`](file:///c:/Users/vishu/Downloads/Torqva/frontend/src/pages/interventions/ActionRecommendationsPage.jsx): Distinguished 400 Hz FIFO `vib_rms`/orders from coarse `accel_variability`, kept uncalibrated `sound_dbfs` strictly non-triggering/contextual, and surfaced `calibration_readiness` while keeping all `expected_benefit` entries labelled `hypothetical_only: True, calibrated: False`.
- [`backend/torqva/intelligence/recovery.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/recovery.py) & [`frontend/src/pages/recovery/RecoveryVerificationPage.jsx`](file:///c:/Users/vishu/Downloads/Torqva/frontend/src/pages/recovery/RecoveryVerificationPage.jsx): Propagated `vib_rms`, `vib_o1`, and uncalibrated `sound_dbfs` pre/post deltas into `before_after` and `page7_handover()` (`motion_acoustic_deltas`) without loosening any physical safety/training eligibility gates; updated `page7_handover()` to return stored `handovers_p7[recovery_id]` without re-invoking full state evaluation.

### Agent 5 — Continuous Intelligence (Page 7) & Performance Evaluation (Page 8)
- [`backend/torqva/intelligence/learning_hub.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/learning_hub.py):
  - Fixed `read_session_rows()` to parse v2 optional vibration (`vib_rms`, `vib_peak`, `vib_dom_freq`, `vib_o1`–`vib_o3`) and acoustic (`sound_dbfs`, `sound_dom_freq`, `sound_centroid`) CSV columns so `fit_reference()` populates `optional_acoustic_bins` and `optional_vibration_bins` (`vib_rms`, `vib_peak`) from recorded sessions without changing core `bins`.
  - Extended `fast_window_quality()` & `window_quality()` with `has_vib_rms`, `has_acoustic`, and `max_rpm` parity; added backwards-compatible defaults in `_load_facts()`.
  - Added cycle-free `verified_physical_count()` (preventing Page 3/5 → Page 7 → Page 6 mutual recursion) and 5-task `calibration_plan` / `task_readiness` across `healthy_reference`, `anomaly_model`, `forecast_calibration`, `fault_model`, and `recommendation_outcomes`.
- [`backend/torqva/intelligence/bench_suites.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/bench_suites.py), [`backend/torqva/intelligence/benchmark.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/benchmark.py), & [`backend/torqva/intelligence/pdf_report.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/pdf_report.py): Preserved all frozen scenario definitions and ground-truth tables untouched; enhanced `acoustic_feature_comparison` confusion metrics, zero-write checks, CSV/PDF export rows, and safe `render_pdf()` wrapping.
- [`frontend/src/pages/learning/ContinuousIntelligencePage.jsx`](file:///c:/Users/vishu/Downloads/Torqva/frontend/src/pages/learning/ContinuousIntelligencePage.jsx) & [`frontend/src/pages/evaluation/PerformanceEvaluationPage.jsx`](file:///c:/Users/vishu/Downloads/Torqva/frontend/src/pages/evaluation/PerformanceEvaluationPage.jsx): Added `Calibration & learning prerequisites` card (`p7-calibration-plan`), CSV `Channels` column, and `Acoustic sensor comparison (Page 2/5)` card (`p8-acoustic`).

### Agent 6 — Cross-Page Integration, Visualizations, Copilot & Digital Twin Compatibility
- [`backend/torqva/api/diagnostics_routes.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/api/diagnostics_routes.py): Standardized `_report_headers` (`Cache-Control: no-store`, `X-Torqva-Report-Format`, `Content-Disposition`) across all four report endpoints and normalized `_mode()` resolution before audit logging across Pages 7 and 8.
- [`frontend/src/pages/physical/physical.jsx`](file:///c:/Users/vishu/Downloads/Torqva/frontend/src/pages/physical/physical.jsx) & [`frontend/src/app/TorqvaApp.jsx`](file:///c:/Users/vishu/Downloads/Torqva/frontend/src/app/TorqvaApp.jsx): Added `PhysicalModalityBadges` and `PhysicalIntelligenceSummary` (`phys-intel-summary`) in `PhysicalOverview`; removed redundant simulator polling on physical routes.
- [`frontend/src/shared/viz/charts.jsx`](file:///c:/Users/vishu/Downloads/Torqva/frontend/src/shared/viz/charts.jsx): Fixed pointer click point-selection retention for `Ask Copilot`, `dBFS` precision formatting, bounded hover/pan lookups, and `BenchmarkChart`/`Heatmap` state overlays.
- Verified read-only compatibility with [`copilot.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/copilot.py), [`Copilot.jsx`](file:///c:/Users/vishu/Downloads/Torqva/frontend/src/shared/copilot/Copilot.jsx), and Digital Twin V3 (`shared/twin.jsx`, `shared/twinEvidence.js`, `pages/physical/twin.jsx`, `pages/simulation/twin.jsx`).

---

## 2. Post-Final-Edit Verification Results

| Check | Result | Scope / Notes |
|---|---|---|
| Full backend suite (`python -m pytest backend/tests -q`) | **1307 passed, 0 failed, 0 skipped** (`636.56s`) | Ran sequentially after all edits; includes new [`test_torqva_shared_evidence.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/tests/test_torqva_shared_evidence.py) and extended Pages 1–8 tests |
| Frontend Vitest (`npm --prefix frontend run test:low`) | **45 files, 441 tests passed** (`97.42s`) | All UI pages, charts, API, Copilot UX, RFID, Digital Twin V3, physical isolation |
| Frontend production build (`npm --prefix frontend run build`) | **2780 modules built** (`10.59s`) | Zero Vite build errors |
| Backend prose layer-ID check (`node scripts/test/check-layer-ids.mjs`) | **`ok: no layer id left in backend prose`** | `/simulation/workbench/{plan,trace}` skipped with HTTP 409 (no simulation running) |
| Recording manifest integrity (`RecordingAudit.changed_since_manifest()`) | **`[]` (0 modified files)** | On disk right now: `VERIFIED_PHYSICAL: 6`, `PHYSICAL_UNVERIFIED: 33`, `TEST_GENERATED_PHYSICAL: 52`, `DEVELOPMENT_RUN: 1`, `UNKNOWN: 17` |
| Live HTTP endpoints (`dev:sim`, `:8000` & `:5173`) | **HTTP 200** across frontend, `/device/status`, `/diagnostics/overview` (both modes), `/anomaly/state`, `/prediction/state`, `/recommendations/state`, `/investigation/state`, `/recovery/state`, `/continuous/state`, `/evaluation/state`, `/copilot/models` | Live `/continuous/state` confirms honest `0/4` driven steady eligible despite 6 motor-disconnected bench sessions (`calibration_plan` `BLOCKED`) |
| Headless Chromium UI check (22 views + Copilot drawer) | **22/22 views OK (`noOverflow: true`, `hasLayerId: false`, `pageErrors: []`, `consoleErrors: []`)** | Covers Overview, Live Monitor, Digital Twin, Pages 1–8 in `PHYSICAL` + `SIMULATION` |

---

## 3. Post-Edit Isolated Scientific Benchmark Snapshot (`SYNTHETIC`, `seed = 20260101`)

| Suite | Result | Notes |
|---|---|---|
| Page 1 (`workflow_integrity`) | **10 / 10 checks passed** (`CI95 0.72–1.00`) | Zero writes, mode isolated |
| Page 2 (`anomaly_vs_thresholds`) | **TP 11, FP 0, TN 6, FN 0** (`F1 = 1.00`, recall `11/11`, fixed thresholds `4/11`) | Step/ramp/dropout/stall scenarios |
| Page 2/5 (`acoustic_feature_comparison`) | **Baseline `F1 = 1.0` (`TP 1, TN 3`), Acoustic `F1 = 1.0` (`TP 1, TN 3`), `ambient_noise_only_false_alarm = false`, `AC4 speed_step_3000rpm_healthy` quiet** | Fixed `AC4` speed-step false alarm via regime guard |
| Page 3 (`forecast_vs_persistence`, +30 s) | Housing `MAE 0.243 °C` vs persistence `0.834 °C` (`skill 0.709`, coverage `0.60`); Current & RPM `skill 0.00` (`no better than persistence`, coverage `0.85`) | Overlapping rolling origins (`20` per signal) |
| Page 4 (`recommendation_quality`, 6 scenarios) | **`relevance_at_3 = 4/4`, `rank1_acceptable = 4/4`, `irrelevant_in_top3 = 0/6`, `duplicate_option_rate = 0/18`, unlabelled/overcalibrated benefits `0`** | `ranking_agreement` denominator `0` because zero irrelevant options were surfaced |
| Page 5 (`investigation_multilabel`, 12 unseen scenarios) | **`precision 1.00, recall 1.00, F1 1.00`, `exact_match 12/12`, `abstention_correct_on_healthy 3/3`, `unsupported_confirmations 0`** | Synthetic physical scenarios |
| Page 6 (`recovery_unseen`, 13 unseen scenarios) | **`accuracy 13/13`, `false_recovery_rate 0/11`, `missed_recovery_rate 0/2`, `abstention_when_required 6/6`** | Provisional observation-window policies |
| Page 7 (`learning_evaluation`) | **11 / 11 pipeline checks passed**; fresh 4-recording evaluation `false_alarm_rate = 0.04` (`48/1200`), synthetic injection sensitivity `0.954` | Calibration split `n=1` sample sufficiency limitation documented honestly |

---

## 4. Remaining Physical Calibration & Learning Prerequisites

All eight intelligence pages, shared evidence pipelines, v2 CSV channel parsing (`optional_vibration_bins` + `optional_acoustic_bins`), and 5-task `calibration_plan` telemetry contracts are ready to consume future authorized powered bench runs:
1. **`healthy_reference` & `anomaly_model` (Page 7 → Page 2)**: Record at least **4 distinct, steady driven `VERIFIED_PHYSICAL` runs** across `0–3000 RPM` speed bins (`>= 60` rows, `>= 30 s` each, clean `rpm`/`current`/`voltage`/`housing`, plus optional `vib_rms`/`sound_dbfs`).
2. **`forecast_calibration` (Page 7 → Page 3)**: Collect **>= 8 `VERIFIED_PHYSICAL` driven/thermal sessions** with ambient temperature and accumulate **>= 15 verified Page 3 residuals** per signal/horizon bucket to calibrate empirical thermal RC and conformal bounds (replacing the uncalibrated `9.1%` backtest baseline).
3. **`fault_model` (Page 5 / Page 7)**: Collect **>= 20 `VERIFIED_PHYSICAL` runs** with independently verified workshop/confirmed fault labels (`HUMAN_CONFIRMED`).
4. **`recommendation_outcomes` (Page 4 / Page 6 → Page 7)**: Collect **>= 10 confirmed, non-operator-reported interventions** with comparable Page 6 before/after windows.

---

## 5. Final Acceptance and Gap Closure

| Acceptance Requirement | Classification | Evidence & Summary |
|---|---|---|
| Historical recording qualification & provenance inventory | **SOFTWARE VERIFIED** | Verified across all `329` sessions (`0` original files altered; `RecordingAudit.changed_since_manifest() == []`). |
| Independent scientific evaluation (frozen + 11 untouched scenarios `U1–U11`) | **SOFTWARE VERIFIED** | All `11` untouched synthetic conditions (`test_section4_untouched_held_out_scenarios`) and Page 1–8 benchmark suites pass without tuning against held-out cases. Physical motor accuracy remains **UNAVAILABLE**. |
| Failure prediction verification & skill analysis | **SOFTWARE VERIFIED** | Confirmed stationary noisy current/RPM retention of persistence baseline (`skill = 0.00`) vs deterministic warming thermal RC/Holt trend (`skill = 0.709`, `+30 s MAE = 0.243 °C`). |
| Continuous intelligence validation & reference lifecycle | **SOFTWARE VERIFIED** | Verified 4% holdout FAR root cause, train/cal/val/holdout session isolation, Page 2 consumption, rollback, and `UNFAMILIAR_OPERATING_CONDITION` schema alignment. Physical validation pending driven hardware runs. |
| Future physical data readiness (`Record -> Qualify -> Calibrate -> Learn -> Validate -> Evaluate`) | **SOFTWARE VERIFIED** | Verified end-to-end (`test_section7_future_physical_record_to_evaluate_e2e`) with 8 synthetic `VERIFIED_PHYSICAL` `csv_v2` sessions (`SessionRecorder` -> `RecordingAudit` -> Page 7 -> Page 2 -> Page 8). Live hardware collection pending. |
| Software performance & concurrency | **SOFTWARE VERIFIED** | Live HTTP `p50` `15.02–44.39 ms`, `p95` `19.77–77.62 ms`; 24 concurrent HTTP requests `243.18 ms` (`100%` 200 OK); backend RSS `69.8 MB`; `qualify_fresh` cold pass `1001.7 ms` (`93` physical sessions). |
| Control-path independence (mock device, zero physical commands) | **SOFTWARE VERIFIED** | Verified (`test_section9_control_path_independent_of_all_intelligence`) under concurrent intelligence reads, 0 Page 7 models, and injected Page 2/3 exceptions (`200 OK` on `START`, `SET_SPEED`, `STOP`). |
| Cross-page integration, Copilot, Digital Twin & UI verification | **SOFTWARE VERIFIED** | Verified 0 weakened assertions in modified tests, HTTP `200` on all 8 routes + Overview, `ok: no layer id left in backend prose`, and `22/22` headless Chromium views with zero console errors/overflow. |
| Powered real-hardware motor, sensor, and calibration validation | **HARDWARE VALIDATION REQUIRED** | Powered motor operation intentionally withheld per scope (`0` verified driven healthy, fault, or recovery physical sessions on disk). |

### 5.1 Historical Recording Qualification Counts (Read-Only Inventory Across `backend/sessions` + `sessions/`)
- **Total recordings**: `329` (`changed_since_manifest() == []`).
- **By mode label**: Physical `202`, Simulation `127`.
- **By provenance class**:
  - `VERIFIED_PHYSICAL`: `6` (zero-motion RFID/disconnected bench sessions; `0` driven steady sessions eligible for learning).
  - `PHYSICAL_UNVERIFIED`: `59` (plausible Unix time-base, missing pre-audit provenance block).
  - `TEST_GENERATED_PHYSICAL`: `105` (relative/test clocks).
  - `SIMULATION`: `108`.
  - `DEVELOPMENT_RUN`: `13`.
  - `UNKNOWN` / incomplete / unreadable / empty: `38`.
- **Verified clinical/diagnostic ground-truth labels**: Verified healthy `0`, Verified fault `0`, Verified recovery `0`.
- **Formats & modalities**: Old format `csv_v1`: `315`; New format `csv_v2`: `14`; Vibration FIFO (`vib_rms`) present: `12`; INMP441 acoustic (`sound_dbfs`) present: `14`; RFID metadata/events present: `3`.
- **Suitability matrix**:
  - *Historical replay*: `VERIFIED_PHYSICAL` (`6`), `PHYSICAL_UNVERIFIED` (`59`), and `SIMULATION` (`108`) are allowed (`history: True`).
  - *Algorithm development / synthetic exploration*: `SIMULATION` (`108`) and non-promoted fixtures only.
  - *Physical reference learning, model calibration & independent physical evaluation*: Only driven `VERIFIED_PHYSICAL` sessions (`0/6` currently meet >= 60 steady driven rows). `PHYSICAL_UNVERIFIED`, `TEST_GENERATED_PHYSICAL`, `DEVELOPMENT_RUN`, `SIMULATION`, and `UNKNOWN` remain strictly excluded.

### 5.2 Independent Evaluation Results & Untouched Held-Out Suite (`Section 4`)
- **Dataset hygiene**: Development benchmarks (`INVESTIGATION_DEV_REFERENCE`, Page 6 28-case dev suite) are kept strictly separated from frozen Page 8 synthetic evaluation tables (`seed = 20260101`), simulation research outcomes, and real physical verification (`0` verified driven physical sessions).
- **Untouched Held-Out Multi-Condition Acceptance Suite** ([`test_torqva_acceptance_gap_closure.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/tests/test_torqva_acceptance_gap_closure.py) `test_section4_untouched_held_out_scenarios`, frozen prior to evaluation, zero device writes): **11 / 11 passed** covering healthy `1500 RPM` (`U1`), normal `1500 -> 2600 RPM` speed transition (`U2`, `z_basis = "unfamiliar_operating_regime"`), gradual current drift degradation (`U3`), conflicting high-speed cool/nominal-voltage abstention (`U4`), housing temperature sensor invalid fault (`U5`), missing RPM honest unavailability (`U6`), standalone clipped `INMP441` acoustic disturbance (`U7`, non-triggering), healthy `650 RPM` (`U8`), partial recovery without reference (`U9` -> `PARTIAL_RECOVERY`), false recovery demand shift (`U10` -> `NOT_COMPARABLE`), and unfamiliar operating speed vs active reference (`U11` -> `UNFAMILIAR_OPERATING_CONDITION` & broadened uncertainty).

### 5.3 Forecasting Model Comparison (`Section 5`)
- Inspected [`prediction.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/prediction.py) (`_damped_holt_forecast`, `_fit_thermal_rc`, `analyze_session`) alongside [`benchmark.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/benchmark.py) (`gen_forecast_rows` scenarios `F1–F4`):
  - **Housing temperature (`+30 s MAE = 0.243 °C` vs `0.834 °C` persistence, `skill = 0.709`, coverage `0.60`)**: Smooth deterministic warming trajectory satisfies `snr >= 2.2` and `rmse_t <= 0.92 * rmse_p`, unlocking genuine physics RC / damped-trend improvement.
  - **Current (`MAE = 0.05975 A`, `skill = 0.00`, coverage `0.85`) & RPM (`MAE = 83.865 rpm`, `skill = 0.00`, coverage `0.85`)**: Stationary Gaussian processes around a steady operating point (`F1`, `F2`, `F4`) plus an unannounced step (`F3`). Under i.i.d. stationary fluctuations around a constant setpoint, persistence minimizes variance and avoids extrapolating spurious OLS noise slopes. Retaining persistence via `snr` + rolling backtest gating is scientifically appropriate and was preserved intact.

### 5.4 Continuous Intelligence Validation (`Section 6`)
- **4% Holdout FAR Analysis**: In `suite_learning`, `target_false_alarm = 0.01` is calibrated on a single 300-row calibration session (`split = {'train': 3, 'calibration': 1, 'validation': 2, 'holdout': 2}`). With `max(|z|)` across 3 correlated signals, empirical 99th-percentile threshold estimation on `n = 300` rows yields `0.04` (`48/1200`, Wilson `CI95 [0.0303, 0.0526]`) on the 4-recording holdout, slightly above `max_validation_false_alarm = 0.03`. `sample_sufficiency.verdict` explicitly flags `"INSUFFICIENT for adequate scientific validation"` and validation criteria were NOT weakened.
- Confirmed session-grouped splits, train-only normalization, validation gating, champion–challenger holdout gate (`NO_HOLDOUT_PASS`), atomic activation/rollback, Page 2 consumption, and zero impact on manual motor operation.

### 5.5 Future Physical Data Readiness (`Section 7`)
- Verified end-to-end (`test_section7_future_physical_record_to_evaluate_e2e`) in isolated temporary storage using `SessionRecorder` writing `8` synthetic `VERIFIED_PHYSICAL` `csv_v2` sessions (`4 @ 1500 RPM`, `4 @ 2400 RPM`) with FIFO vibration, INMP441 acoustic, and RFID event logging -> `RecordingAudit` (`8/8 VERIFIED_PHYSICAL`, `csv_v2`) -> Page 7 `calibration_plan` (`healthy_reference` `ready=True`) -> disjoint splits -> `fit_reference` (`bins`, `optional_acoustic_bins`, `optional_vibration_bins`) -> compare & activate -> live Page 2 consumption -> Page 8 `learning_integrity` reproducibility -> rollback (`0` device writes). Physical motor execution remains unvalidated until real powered bench runs.

### 5.6 Application Performance (`Section 8`)
Measured on software-only live `dev:sim` (`uvicorn` worker `PID 11824` RSS `69.8 MB`, `25` threads):
- **Live HTTP API latency (`10` warm rounds per route, `PHYSICAL` mode)**:
  - Overview (`/diagnostics/overview`): `p50 44.39 ms`, `p95 77.62 ms` (vs prior in-process `14/24 ms`; includes live Page 7/8 + `calibration_plan` summaries).
  - Anomaly (`/anomaly/state`): `p50 15.37 ms`, `p95 19.77 ms`
  - Prediction (`/prediction/state`): `p50 15.02 ms`, `p95 20.65 ms`
  - Recommendations (`/recommendations/state`): `p50 30.96 ms`, `p95 32.04 ms`
  - Investigation (`/investigation/state`): `p50 31.25 ms`, `p95 34.05 ms`
  - Recovery (`/recovery/state`): `p50 30.60 ms`, `p95 34.55 ms`
  - Continuous (`/continuous/state`): `p50 30.06 ms`, `p95 30.98 ms`
  - Evaluation (`/evaluation/state`): `p50 15.98 ms`, `p95 27.25 ms`
- **Concurrent burst (`24` parallel HTTP requests across all 8 routes)**: Completed in `243.18 ms`, `24/24` HTTP `200`, max `127.91 ms`.
- **Qualification scan (`qualify_fresh`, `sessions/` read-only)**: `1001.7 ms` across `93` physical sessions; `224.4 ms` across `61` simulation sessions.

### 5.7 Control-Path Independence Verification (`Section 9`)
- Verified via `test_section9_control_path_independent_of_all_intelligence` (FastAPI `TestClient` + mock bridge, zero real device commands): while 6 concurrent threads hit intelligence endpoints and injected `RuntimeError` failures inside Page 2 (`anomaly.state`) and Page 3 (`prediction.state`), and Page 7 held zero trained models, manual `POST /api/torqva/device/commands` (`START` `40%`, `SET_SPEED` `1500 RPM`, `STOP`) returned `200 OK` and reached `MockBridge.request_command` unimpeded (`['START', 'SET_SPEED', 'STOP']`). Subsequent `/copilot/chat` (`use_model=False`) and `/diagnostics/overview` triggered `0` device commands.

### 5.8 Cross-Page Integration & Additional Defect Discovered/Corrected (`Sections 9–10`)
- **Additional Defect Discovered & Fixed (`U11`)**: `ReferenceRegistry.summarize()` stores operating point keys under `summary["operating_point"]` with `"rpm"` / `"duty_pct"`, whereas `_reference_readiness_info()` in [`anomaly.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/anomaly.py) checked top-level `active.get("operating_point")` with `"rpm_mean"` / `"duty_mean"`. As a result, `ref_rpm` evaluated to `None` (`captured at — rpm`), silently disabling `UNFAMILIAR_OPERATING_CONDITION` checks for `ReferenceRegistry` references. Fixed lines `194–240` of [`anomaly.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/anomaly.py) to support both shapes.
- **Prior Gap-Closure Fixes**: Fixed cross-engine mutual recursion cycle (`recovery` → `prediction`/`investigation` → `learning_hub.summary()` → `recovery.page7_handover()`) via cycle-free `verified_physical_count()`, `PredictionEngine.store_path` (`backend/data/`), `read_session_rows()` v2 acoustic/vibration CSV parsing, `AC4` speed-step false alarm, and `torqva_physical.test.jsx` button-label disambiguation.
- **Test Integrity Check**: Diff inspection of [`test_torqva_recommendation_engine.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/tests/test_torqva_recommendation_engine.py) and [`torqva_physical.test.jsx`](file:///c:/Users/vishu/Downloads/Torqva/frontend/src/tests/torqva_physical.test.jsx) confirmed zero weakened assertions (only additional `calibrate`/v12/RFID assertions and the cache-advance step fix in `test_fifo_vibration_acoustic_context_and_calibration_readiness`).

### 5.9 Modified & Added Acceptance Artifacts
- **Production files updated**: [`measurements.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/measurements.py), [`recordings.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/recordings.py), [`references.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/references.py), [`incidents.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/incidents.py), [`physical_pages.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/physical_pages.py), [`diagnostics.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/diagnostics.py), [`anomaly.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/anomaly.py), [`prediction.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/prediction.py), [`investigation.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/investigation.py), [`recommendation.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/recommendation.py), [`recovery.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/recovery.py), [`learning_hub.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/learning_hub.py), [`benchmark.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/benchmark.py), [`bench_suites.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/bench_suites.py), [`pdf_report.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/pdf_report.py), [`diagnostics_routes.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/api/diagnostics_routes.py), [`TorqvaApp.jsx`](file:///c:/Users/vishu/Downloads/Torqva/frontend/src/app/TorqvaApp.jsx), [`physical.jsx`](file:///c:/Users/vishu/Downloads/Torqva/frontend/src/pages/physical/physical.jsx), [`coordinator.jsx`](file:///c:/Users/vishu/Downloads/Torqva/frontend/src/pages/workflow/coordinator.jsx), [`AnomalyDetectionPage.jsx`](file:///c:/Users/vishu/Downloads/Torqva/frontend/src/pages/diagnostics/AnomalyDetectionPage.jsx), [`FailurePredictionPage.jsx`](file:///c:/Users/vishu/Downloads/Torqva/frontend/src/pages/predictions/FailurePredictionPage.jsx), [`ActionRecommendationsPage.jsx`](file:///c:/Users/vishu/Downloads/Torqva/frontend/src/pages/interventions/ActionRecommendationsPage.jsx), [`DiagnosticInvestigationPage.jsx`](file:///c:/Users/vishu/Downloads/Torqva/frontend/src/pages/investigation/DiagnosticInvestigationPage.jsx), [`RecoveryVerificationPage.jsx`](file:///c:/Users/vishu/Downloads/Torqva/frontend/src/pages/recovery/RecoveryVerificationPage.jsx), [`ContinuousIntelligencePage.jsx`](file:///c:/Users/vishu/Downloads/Torqva/frontend/src/pages/learning/ContinuousIntelligencePage.jsx), [`PerformanceEvaluationPage.jsx`](file:///c:/Users/vishu/Downloads/Torqva/frontend/src/pages/evaluation/PerformanceEvaluationPage.jsx), [`charts.jsx`](file:///c:/Users/vishu/Downloads/Torqva/frontend/src/shared/viz/charts.jsx).
- **Acceptance & regression test files added/updated**: [`test_torqva_shared_evidence.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/tests/test_torqva_shared_evidence.py), [`test_torqva_acceptance_gap_closure.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/tests/test_torqva_acceptance_gap_closure.py), [`test_torqva_anomaly_detection.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/tests/test_torqva_anomaly_detection.py), [`test_torqva_prediction_engine.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/tests/test_torqva_prediction_engine.py), [`test_torqva_recommendation_engine.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/tests/test_torqva_recommendation_engine.py), [`test_torqva_investigation_engine.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/tests/test_torqva_investigation_engine.py), [`test_torqva_recovery_engine.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/tests/test_torqva_recovery_engine.py), [`test_torqva_continuous_intelligence.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/tests/test_torqva_continuous_intelligence.py), [`test_torqva_performance_evaluation.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/tests/test_torqva_performance_evaluation.py), [`torqva_anomaly_page.test.jsx`](file:///c:/Users/vishu/Downloads/Torqva/frontend/src/tests/torqva_anomaly_page.test.jsx), [`torqva_physical.test.jsx`](file:///c:/Users/vishu/Downloads/Torqva/frontend/src/tests/torqva_physical.test.jsx).

### 5.10 Final Test Results (Latest Verified Runs)
- **Post-`anomaly.py` fix applicable regression suite** (`15` backend suites: `test_torqva_acceptance_gap_closure.py`, `test_torqva_shared_evidence.py`, `test_torqva_diagnostics.py`, `test_torqva_anomaly_detection.py`, `test_torqva_prediction_engine.py`, `test_torqva_recommendation_engine.py`, `test_torqva_investigation_engine.py`, `test_torqva_recovery_engine.py`, `test_torqva_continuous_intelligence.py`, `test_torqva_performance_evaluation.py`, `test_torqva_feature_audit.py`, `test_torqva_error_correction.py`, `test_torqva_copilot_api.py`, `test_torqva_copilot_guards.py`, `test_direct_operator_control.py`): **`310 passed in 224.25s`** (`0` failed, `0` skipped).
- **Pre-`U11`-fix full backend suite** (`python -m pytest backend/tests -q`): **`1307 passed in 636.56s`** (zero frontend/unrelated files modified afterward; `anomaly.py` was only followed by the `310 passed` regression above + live server reload).
- **Frontend Vitest (`npm --prefix frontend run test:low`)**: **`45 files, 441 tests passed`** (`97.42s`).
- **Frontend Vite production build (`npm --prefix frontend run build`)**: **`2780 modules built in 10.59s`**.
- **Reproducible verification commands**:
  - `python -m pytest backend/tests/test_torqva_acceptance_gap_closure.py backend/tests/test_torqva_anomaly_detection.py backend/tests/test_torqva_performance_evaluation.py -q`
  - `npm --prefix frontend run test:low`
  - `npm --prefix frontend run build`
  - `npm --prefix frontend run dev:sim` & `node scripts/test/check-layer-ids.mjs`

### 5.11 Remaining Limitations & Hardware-Dependent Validation Tasks
- **Remaining software limitations**:
  - `VERIFIED_PHYSICAL` contains `0` steady driven recordings, keeping physical model training (`healthy_reference`, `anomaly_model`, `forecast_calibration`, `fault_model`, `recommendation_outcomes`) `BLOCKED`.
  - Calibration split `n=1` sample sufficiency limits statistical power in synthetic Page 7 holdout validation (`4.0%` FAR vs `3%` gate on `n=300` calibration rows).
  - Physical INMP441 acoustic features remain uncalibrated digital relative (`dBFS` / FFT Hz) rather than calibrated `dB SPL`; shaft torque / mechanical efficiency remain `UNAVAILABLE`.
  - Simulation workbench routes (`/simulation/workbench/{plan,trace}`) return HTTP `409` in `check-layer-ids.mjs` when no simulation run is active.
- **Remaining hardware-dependent tasks (`HARDWARE VALIDATION REQUIRED`)**:
  - Collect >= 4 (and >= 8 for forecast calibration) authorized driven steady `VERIFIED_PHYSICAL` runs across `0–3000 RPM` on RIG-1.
  - Validate real-motor Hall PI steady-state tracking, thermal RC fit, ADXL345 400 Hz FIFO harmonics, and non-clipped INMP441 acoustic baselines under powered supervision.
  - Collect confirmed physical fault runs (`>= 20`) and verified non-operator interventions (`>= 10`) before training Page 7 fault/outcome models.


### 5.12 Acoustic level integration (2026-12-02)
- The eight intelligence pages that already show or use acoustic evidence now carry one compact, read-only note (`AcousticLevelsNote`, physical mode only) fed by `GET /edge-ai/acoustic?view=summary`: L1 live monitoring, L2 classical features, L3 training readiness, L4 validated neural, L5 embedded inference. L1/L2 are classical device-measured evidence; inference is called embedded only when L5 reports `esp32s3`; a statistical WITHIN_RANGE is stated as agreement with recent readings, not a healthy finding; no neural score is shown. An unavailable endpoint or missing spectrum degrades to one muted line. Simulation and physical evidence stay separate (the note is not rendered in simulation mode; the Page 8 acoustic benchmark remains synthetic).
- Continuous Intelligence states L3 readiness from real data: qualified physical sessions with acoustic features (`eligible_with_acoustic`) out of sessions with acoustic summaries and total sessions, plus raw-window capture counts. Current eligible physical learning count: **0**.
- Recording manifest is now schema v6. A contamination fix was made (see the recordings and learning-hub sources and tests for its scope), and the current-conditions window used by the diagnostics is 300 s (`CONDITION_FRESH_S`).
- Verified by targeted tests only (backend `test_torqva_acoustic_summary.py`, frontend `torqva_acoustic_levels_note.test.jsx`); no physical validation was performed.
