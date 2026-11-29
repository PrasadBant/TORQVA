# TORQVA V2.0 — Page 3: Failure Prediction Final Scientific Hardening, Optimization & Acceptance Verification Report

## 1. Executive Summary

This report documents the completed **TORQVA V2.0 — Page 3 (`#/predictions`) Final Scientific Hardening, Optimization & Acceptance Verification** pass conducted on top of the Page 1, Page 2, and Page 3 V2.0 implementations without restarting the project or initiating Page 4.

Across backend forecasting (`backend/torqva/intelligence/prediction.py`), threshold reconciliation (`backend/torqva/safety/limits_manager.py`, `backend/torqva/intelligence/anomaly.py`, `firmware/lib/torqva_core/safety/torqva_limits.h`), Copilot context delivery (`backend/torqva/intelligence/copilot.py`), and the Page 3 operator/engineer UI (`frontend/src/pages/predictions/FailurePredictionPage.jsx`), all post-edit checks passed cleanly:

- **Backend test suite (`pytest backend/tests -q`)**: `954 passed in 256.88s (0:04:16)` (`0` failed), including `11 passed in 5.83s` in `backend/tests/test_torqva_prediction_engine.py`.
- **Frontend test suite (`npm --prefix frontend test -- --run`)**: `Test Files 35 passed (35)`, `Tests 364 passed (364)` in `23.46s` (`0` failed), including `2 passed in 345ms` in `frontend/src/tests/torqva_prediction_page.test.jsx`.
- **Firmware native tests (`pio test -d firmware -e native`)**: `185 test cases: 185 succeeded in 00:00:12.396`.
- **Production build (`npm --prefix frontend run build`)**: `2762 modules transformed`, built in `10.65s` (`dist/assets/FailurePredictionPage-TXaT7mPO.js 31.02 kB | gzip: 9.46 kB`).
- **Prose hygiene (`node scripts/test/check-layer-ids.mjs`)**: `ok: no layer id left in backend prose`.
- **Recording provenance audit (`RecordingAudit`)**: `changed: []` across `271` folders (`VERIFIED_PHYSICAL: 0`, `PHYSICAL_UNVERIFIED: 59`, `TEST_GENERATED_PHYSICAL: 105`, `SIMULATION: 64`, `DEVELOPMENT_RUN: 13`, `UNKNOWN: 30`).
- **Playwright visual review (`frontend/e2e/page3-visual-review.mjs`)**: `17` screenshots captured in `frontend/visual-review/page3/`, `errors: []`, `overflow: 0`, `outside: []`.

> **Engineering Boundary**: Quantitative forecasting accuracy metrics below come from **synthetic held-out simulation scenarios** and one **`DEVELOPMENT_RUN` recorded session backtest** (`backend/sessions/20261128_172624_simulation`). Because `VERIFIED_PHYSICAL` recordings remain `0`, **physical forecasting remains uncalibrated against verified motor failure hardware data** and physical thermal or advanced predictions remain strictly gated when required physical telemetry or validated parameters are absent.

---

## 2. Prediction Architecture & Duplication Audit

Audited `backend/torqva/intelligence/prediction.py` alongside `backend/torqva/analysis/prediction.py`, `backend/torqva/research/c2_robust.py`, `backend/torqva/intelligence/incidents.py`, and `backend/torqva/intelligence/references.py`.

Verified architectural properties:
- **Single authoritative Page 3 prediction engine** per operating context (Physical vs. Simulation kept isolated, no cross-mode contamination).
- **Separate attribution of operating reference** via `ReferenceRegistry` (`operating_reference`) rather than conflating regime baselines with protection limits.
- **No conflicting duplicate forecasting pipelines**: legacy simulation forecasting analysis components remain intact without competing for Page 3, Copilot, or incident payload authority.
- **Unified downstream consumption** across Page 1, Page 2, Page 3 (`FailurePredictionPage.jsx`), Copilot (`copilot.py`), and prepared Page 4 intervention What-If consumers.

---

## 3. Canonical Hardware Limits & Firmware Alignment

Reconciled protection and diagnostic warning thresholds across `backend/torqva/safety/limits_manager.py` (`DEFAULT_LIMITS_CONFIG`), `firmware/lib/torqva_core/safety/torqva_limits.h`, `backend/torqva/intelligence/prediction.py`, and `backend/torqva/intelligence/anomaly.py`:

| Signal | Firmware (`torqva_limits.h`) | Backend `LimitsManager` (`DEFAULT_LIMITS_CONFIG`) | Hardened Prediction Engine (`_threshold_specs`) | Notes |
| --- | --- | --- | --- | --- |
| Housing temperature | `temp_warn_c = 50.0f`, `temp_stop_c = 60.0f` | `temp: 60.0` | `50.0 °C` diagnostic pre-trip warning / `60.0 °C` stop (`temp`) | Resolved via `_limit_val(limits, key, default, aliases=...)` |
| Phase / motor current | `current_stop_a = 4.0f` | `current: 4.0` | `3.5 A` warn / `4.0 A` stop (`current`) | Canonical `current` key preferred before aliases |
| DC bus voltage band | `volt_min_v = 20.0f`, `volt_max_v = 25.5f` | `voltage_min: 20.0`, `voltage_max: 25.5` | `[20.0, 25.5] V` (`band_midpoint = 22.75 V`, `band_half_span = 2.75 V`) | Replaced earlier `[10.0, 30.0] V` (`20 V` midpoint) fallback |
| Duty cycle / RPM caps | Hardware / runtime configured | `duty: 70.0`, `rpm: 3000.0` | Preserved in `LimitsManager` | Firmware protection settings unchanged |

Key fixes implemented:
1. Added `_limit_val(limits, key, default, aliases=...)` and `_threshold_specs()` in `backend/torqva/intelligence/prediction.py` to read canonical `LimitsManager` keys first.
2. Added **independent upper (`voltage_max`) and lower (`voltage_min`) DC bus voltage band crossing checks** rather than single-sided threshold checks.
3. Updated `backend/torqva/intelligence/anomaly.py` (line 875) so voltage limit lookup likewise prefers canonical `limits_mgr` keys `"voltage_min"` and `"voltage_max"` (`20.0` / `25.5` defaults) before legacy aliases.

---

## 4. Physical & Simulation Isolation & Provenance

- **Mode isolation**: Physical and Simulation forecast histories, residual buckets, warning ledgers, and What-If evaluations are never mixed as equivalent evidence.
- **No fabricated sensor values**: Ambient temperature is never invented when unavailable; thermal forecasting checks required measurements and parameter plausibility before emitting trajectories.
- **Zero mutation of stored recordings**: `RecordingAudit` verified `changed: []` after all edits and test suites (`271` total folders).

---

## 5. Scientific Forecasting Verification & Numerical Stability

Audited and hardened the mathematical formulations inside `backend/torqva/intelligence/prediction.py`:

1. **Exact Thermal RC Solution (`_fit_thermal_rc`)**:
   - Added steady-state thermal rise plausibility bound `(alpha / beta) <= 40.0` to reject unphysical RC fits.
   - Replaced the discrete Euler step integration loop with the exact, unconditionally stable analytical exponential solution:
     `t_ss + (obs_now - t_ss) * math.exp(-b_rc * h)`.
2. **Damped Holt Statistical Forecaster (`_damped_holt_forecast`)**:
   - Separated empirical MAD step diffusion noise `sigma_emp` from the constant `NOISE_FLOOR`:
     `max(noise_floor, 1.645 * sigma_emp * sqrt(h / 5))`.
   - Set damping decay factor `phi_per_10s = 0.78`.
   - Enforced `snr >= 2.2` trend gate and multi-step `k_eval` rolling lookahead gate requiring `rmse_t <= rmse_p * 0.92` before outperforming persistence.
   - This eliminated severe overshoot on stationary/noisy current signals observed prior to hardening.
3. **Persistence, Ridge AR & Adaptive Selection**:
   - Persistence serves as the strict non-regressive baseline when damped trend, physics RC, or stationary Ridge AR conditions are not met.
   - Ridge AR refuses non-stationary or insufficiently populated windows rather than extrapolating unstable weights.

---

## 6. Independent Comparative Evaluation (Held-Out Simulation & Recorded Session Backtest)

### 6.1 Held-Out Simulation Benchmark

Evaluated on 4 held-out simulation scenarios (`sim_normal_1800`, `sim_imbalance`, `sim_looseness`, `sim_overload`) with `60 s` warmup and `20 s` evaluation origin stride:

| Signal | Horizon | Method | Count (`n` / skipped) | MAE | RMSE | Bias | Interval Coverage | Mean Width | Skill vs. Persistence | Mean Latency |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `housing` (°C) | +10 s | Persistence | `20` | `0.1270` | `0.1612` | `+0.1060` | `0.750` | `0.400` | `0.0%` | — |
| `housing` (°C) | +10 s | Physics RC | `14` | `0.0284` | `0.0368` | `-0.0003` | `1.000` | `1.561` | **`+77.6%`** | `0.227 ms` |
| `housing` (°C) | +10 s | Ridge AR | `10` | `0.0344` | — | — | — | — | `+72.9%` | — |
| `housing` (°C) | +10 s | Statistical Holt | `20` | `0.0404` | — | — | — | — | `+68.2%` | — |
| `housing` (°C) | +10 s | Adaptive Selected | `20` | `0.0383` | — | — | `1.000` | `1.212` | **`+69.8%`** | `0.220 ms` |
| `housing` (°C) | +30 s | Persistence | `16` | `0.3490` | — | — | — | — | `0.0%` | — |
| `housing` (°C) | +30 s | Physics RC | `10` | `0.0430` | `0.0558` | — | `1.000` | `2.703` | **`+87.7%`** | — |
| `housing` (°C) | +30 s | Ridge AR | `8` (subset) | `0.0609` | — | — | — | — | `+82.6%` | — |
| `housing` (°C) | +30 s | Statistical Holt | `16` | `0.1152` | — | — | — | — | `+67.0%` | — |
| `housing` (°C) | +30 s | Adaptive Selected | `16` | `0.0634` | `0.0916` | — | `0.938` | `1.839` | **`+81.8%`** | `0.208 ms` |
| `housing` (°C) | +60 s | Persistence | `12` | `0.6890` | — | — | — | — | `0.0%` | — |
| `housing` (°C) | +60 s | Physics RC | `6` | `0.1196` | — | — | — | — | **`+82.6%`** | — |
| `housing` (°C) | +60 s | Ridge AR | — | `0.1198` | — | — | — | — | `+82.6%` | — |
| `housing` (°C) | +60 s | Statistical Holt | `12` | `0.3408` | — | — | — | — | `+50.5%` | — |
| `housing` (°C) | +60 s | Adaptive Selected | `12` | `0.1890` | `0.2674` | — | `0.833` | `2.114` | **`+72.6%`** | `0.186 ms` |
| `current` (A) | +10 s | Adaptive / Holt | `20` | `0.0140` | — | — | `0.950` | `0.120` | `0.0%` (matched Pers) | — |
| `current` (A) | +30 s | Adaptive / Holt | `16` | `0.0111` | — | — | `1.000` | `0.127` | `0.0%` (matched Pers) | — |
| `current` (A) | +60 s | Adaptive / Holt | `12` | `0.0127` | — | — | `1.000` | `0.154` | `0.0%` (matched Pers) | — |
| `current` (A) | +10 / +30 / +60 s | Ridge AR | `0` (skipped `20/16/12`) | Withheld | — | — | — | — | Withheld safely | — |
| `rpm` (rpm) | +10 s | Adaptive Selected | `20` | `1.9004` | — | — | — | `24.0` | — | — |
| `rpm` (rpm) | +30 s | Adaptive Selected | `16` | `2.0225` | — | — | — | `24.658` | — | — |
| `rpm` (rpm) | +60 s | Adaptive Selected | `12` | `2.0571` | — | — | — | `24.7` | — | — |
| `rpm` (rpm) | +10 / +30 / +60 s | Ridge AR (stationary subset `10/8/6`) | `10 / 8 / 6` | `1.4503 / 1.4236 / 1.2022` | — | — | — | — | `+23.7% / +29.6% / +38.9%` | — |
| `vib_rms` (g) | +10 s | Adaptive Selected | `20` | `0.0062` | — | — | `1.000` | `0.076` | — | — |
| `vib_rms` (g) | +30 s | Adaptive Selected | `16` | `0.0112` | — | — | `1.000` | `0.076` | — | — |
| `vib_rms` (g) | +60 s | Adaptive Selected | `12` | `0.0117` | — | — | `1.000` | `0.101` | — | — |

Key hardening gains confirmed by the benchmark:
- **Current overshoot eliminated**: Hardening moved `current` Holt/Adaptive skill from pre-hardening `-160.6% / -641.6% / -1176.8%` to `0.0%` (cleanly matching Persistence with `0.950–1.000` interval coverage and `0.120–0.154 A` mean interval width).
- **RPM interval tightness improved**: Mean interval width tightened from `138.1 rpm` to `24.0–24.7 rpm`.

### 6.2 Recorded Session Backtest

Backtest run against recorded session `backend/sessions/20261128_172624_simulation` (`DEVELOPMENT_RUN`, `+30 s` horizon, `11` origins, `33` total evaluations):
- `housing`: MAE `0.435 °C` vs. Persistence `1.213 °C` (skill **`+64.1%`**, coverage `0.091`)
- `current`: MAE `0.117 A` (`0.0%` skill vs. Persistence, coverage `0.818`)
- `rpm`: MAE `73.327 rpm` (`0.0%` skill vs. Persistence, coverage `0.818`)

---

## 7. Uncertainty Quantification & Horizon-Bucketed Calibration

Added explicit horizon bucketing and uncertainty provenance labeling in `backend/torqva/intelligence/prediction.py`:
- **Horizon buckets (`_h_bucket`)**: `short <= 30s`, `mid <= 120s`, `long > 120s` stored inside `residuals_by_bucket`.
- **Explicit uncertainty metadata**: Every forecast includes `uncertainty_type`, `uncertainty_status`, and `uncertainty_note` distinguishing among:
  - `SIMULATION_SPLIT_CONFORMAL`
  - `EMPIRICAL_RESIDUAL_BAND`
  - `MODEL_DISPERSION_ESTIMATE`
  - `STATISTICAL_NOISE_BAND`
  - `UNAVAILABLE`
- Prevents heuristic dispersion bands or static noise floors from being presented as empirical split-conformal coverage guarantees.

---

## 8. Forecast Verification, Causality & Assumption-Change Retirement

Hardened `_verify_pending_forecasts` in `backend/torqva/intelligence/prediction.py`:
- **Horizon-adaptive matching tolerance**: `tol_s = min(10.0, max(1.5, 0.05 * h_s, 1.2 * dt_est_s))`.
- **Causality & session isolation guards**: Enforces session/device boundaries and rejects stale or non-causal matches.
- **Multi-factor `assumption_changed` retirement** when operating assumptions change mid-horizon:
  - `motor_stopped_or_coasting`
  - `duty_shift_pp >= 15.0`
  - `voltage_shift_v >= 2.0`
  - `setpoint_shift`
  - `regime_changed` (excluding `startup` and `unknown`)
  - `intervention_executed`
  - `load_current_shift`
- **Warning status priority**: Motor stop or coasting during an active warning resolves as `stopped -> inconclusive` rather than claiming false alarm or successful mitigation.
- Rendered `assumption_change_reasons` explicitly in `FailurePredictionPage.jsx` for retired forecasts.

---

## 9. Restart Persistence & Atomic History Storage

Added durable, thread-safe JSON history storage in `backend/torqva/intelligence/prediction.py`:
- **Configurable path**: `store_path` argument / `TORQVA_PREDICTIONS_FILE` environment variable / default `backend/data/prediction_history.json` (disabled automatically when `PYTEST_CURRENT_TEST` is set unless explicitly provided).
- **Concurrency & atomicity**: Protected with `threading.RLock`, deduplication on load/append, and atomic write-replace semantics.
- **Bounded retention**: Caps stored records at `160` forecasts, `120` warnings, and `120` residuals per horizon bucket.
- Verified in `backend/tests/test_torqva_prediction_engine.py` (`11 passed in 5.83s`).

---

## 10. Page 4 What-If Contract (`page4-whatif-contract-v1`) & UI Trajectory Bounds

Upgraded `run_what_if()` in `backend/torqva/intelligence/prediction.py` to emit the full `page4-whatif-contract-v1` schema:
- `scenario_id`, `forecast_id`
- `initial_operating_conditions`
- `hypothetical_operating_change`
- `predicted_outcomes`
- `predicted_differences`
- `uncertainty` bounds (`lo_housing`, `hi_housing`)
- `model_applicability`, `evidence_references`, `model_version`, `limitations`
- Zero-mutation test confirmed (`writes == 0`).

Upgraded `frontend/src/pages/predictions/FailurePredictionPage.jsx` What-If Studio:
- Shaded thermal uncertainty bounds rendered alongside baseline and counterfactual curves.
- Added `ΔTemp vs base` comparison column in the horizon breakdown table (verified `-11.00 °C` delta in `frontend/src/tests/torqva_prediction_page.test.jsx`).

---

## 11. Multi-Signal Risk Heatmap & Missing-Sensor Semantics

Upgraded `_risk_heatmap()` in `backend/torqva/intelligence/prediction.py` and detail inspection in `frontend/src/pages/predictions/FailurePredictionPage.jsx`:
- Voltage risk intensity now normalizes around `band_midpoint` (`22.75 V`) and `band_half_span` (`2.75 V`) aligned with the `[20.0, 25.5] V` protection window.
- Missing thresholded signals emit neutral `[None, ...]` rows rather than zero-risk cells, and the frontend cell detail inspector explicitly explains unavailable-cell semantics.

---

## 12. Physical-Data Readiness & Verified Limitations

- **Verified physical recordings**: `0` out of `271` audited folders (`PHYSICAL_UNVERIFIED: 59`, `TEST_GENERATED_PHYSICAL: 105`).
- Physical pipeline updates cleanly from real incoming telemetry, marks missing sensors as unavailable rather than interpolating fabricated signals, and refuses calibrated physical RUL/thermal extrapolations until verified physical baseline and run-to-threshold data exist.

---

## 13. Copilot Context Optimization & Latency Verification

Optimized `backend/torqva/intelligence/copilot.py`:
- Compacted `ctx["prediction"]` payload down to **`1,944 B`** total context on `predictions` (compared to `995 B` on `workflow` and `2,256 B` on `diagnostics`).
- Updated `deterministic_answer` to consume compact keys and handle unavailable prediction targets accurately.
- Trimmed `doc_text` RAG chunks to **`420` chars** and added `< 150` word prediction response guidance in `SYSTEM`.

Measured latencies (`llama3.2:3b`, Simulation mode, `/api/torqva/copilot/chat`):

| Route / Scenario | Mode | Latency | Fallback? | Guard (`ok`) / Output |
| --- | --- | --- | --- | --- |
| Page 1 (`workflow`) | Warm | `3,023.6 ms` (`3.02 s`) | `fallback: true` | `ok: false` (claim guard caught unsupported claim) |
| Page 2 (`diagnostics`) | Warm | `3,342.7 ms` (`3.34 s`) | `fallback: true` | — |
| Page 3 general (`predictions`) | Warm | **`4,010.5 ms` (`4.01 s`)** | `fallback: true` | **`-32.8%`** vs. pre-optimization `5.97 s` |
| Page 3 `risk_heatmap_cell` | Warm | **`2,710.1 ms` (`2.71 s`)** | `fallback: false` | `ok: true` (`701 chars`) |
| Page 3 `what_if` | Warm | **`2,777.0 ms` (`2.78 s`)** | `fallback: false` | `ok: true` (`821 chars`) |
| Page 1 deterministic | Fallback | `7.1 ms` | `fallback: true` | `ok: true` |
| Page 2 deterministic | Fallback | `7.4 ms` | `fallback: true` | `ok: true` |
| Page 3 deterministic | Fallback | `10.4 ms` | `fallback: true` | `ok: true` |

---

## 14. Unified Cross-Page Integration

Verified consistent prediction state consumption across:
- Page 1 (`Diagnostic Workflow`) and Page 2 (`Anomaly Detection`) summaries and incident evidence linkages.
- Page 3 (`FailurePredictionPage.jsx`) active forecasts, threshold attribution, heatmap, verification ledger, backtest panel, and What-If Studio.
- Global Copilot (`copilot.py`) context routing for `predictions`, `risk_heatmap_cell`, and `what_if`.

---

## 15. Frontend Page 3 (`#/predictions`) UI Hardening

Enhancements in `frontend/src/pages/predictions/FailurePredictionPage.jsx`:
- Shaded thermal confidence/uncertainty bands and `ΔTemp vs base` table column in What-If Studio.
- Explicit display of `uncertainty_type` and `uncertainty_note`.
- Display of `assumption_change_reasons` for retired forecasts in verification history.
- Explicit unavailable-cell explanation in the Risk Heatmap inspector.

---

## 16. Playwright Visual & Interactive Browser Verification

Executed `frontend/e2e/page3-visual-review.mjs` and inspected rendered screenshots (`light-whatif-comparison-1440x900.png`, `light-engineer-detail-1440x900.png`, `dark-active-forecast-1440x900.png`) in `frontend/visual-review/page3/`:
- **`17` PNG captures** completed across light/dark themes and desktop/viewport checks.
- Console/page errors: `errors: []`.
- Layout overflow: `overflow: 0`, `outside: []`.
- Interactive verification flags: `tipVisible: true`, `heatSelected: true`, `hasCsv: true`, `hasSvg: true`, `backtestRan: true`, `waitingVisible: true`.
- Temporary verification daemons and scratch temp files (`$env:TEMP\torqva-e2e-*.json`) were stopped and removed after capture.

---

## 17. Post-Final-Edit Test, Build & Static Check Results

All verification commands below ran **after the final code edit** and exited with status `0`:

| Check | Command | Observed Result |
| --- | --- | --- |
| Backend full suite | `pytest backend/tests -q` | **`954 passed in 256.88s (0:04:16)`** (`0` failed) |
| Prediction engine tests | `backend/tests/test_torqva_prediction_engine.py` | **`11 passed in 5.83s`** |
| Frontend full suite | `npm --prefix frontend test -- --run` | **`Test Files 35 passed (35)`, `Tests 364 passed (364)` in `23.46s`** (`0` failed) |
| Page 3 UI tests | `frontend/src/tests/torqva_prediction_page.test.jsx` | **`2 passed in 345ms`** |
| Firmware native suite | `pio test -d firmware -e native` | **`185 test cases: 185 succeeded in 00:00:12.396`** |
| Production build | `npm --prefix frontend run build` | **`2762 modules transformed`, built in `10.65s`** (`dist/assets/FailurePredictionPage-TXaT7mPO.js 31.02 kB \| gzip: 9.46 kB`) |
| Prose layer-ID check | `node scripts/test/check-layer-ids.mjs` | **`ok: no layer id left in backend prose`** |

---

## 18. Recording Provenance & Data Integrity Audit

Executed `RecordingAudit` after all code and test runs:
- `changed: []` (no existing recordings altered or deleted).
- Classification counts across `271` audited folders:
  - `VERIFIED_PHYSICAL`: `0`
  - `PHYSICAL_UNVERIFIED`: `59`
  - `TEST_GENERATED_PHYSICAL`: `105`
  - `SIMULATION`: `64`
  - `DEVELOPMENT_RUN`: `13`
  - `UNKNOWN`: `30`

---

## 19. Known Boundaries & Open Future Prerequisites

1. **Physical verification calibration**: While simulation scenarios achieve strong thermal forecasting skill (`+69.8%` to `+87.7%`) and honest physical gating is active, empirically validated physical accuracy requires capturing `VERIFIED_PHYSICAL` motor telemetry recordings under real controlled fault/thermal progressions.
2. **Copilot warm general latency**: General Page 3 Copilot warm latency improved by `-32.8%` (`5.97 s` → `4.01 s`, fallback `true` under `llama3.2:3b` timing), whereas focused sub-contexts (`risk_heatmap_cell` `2.71 s`, `what_if` `2.78 s`) complete live LLM generation with `fallback: false` and `ok: true`.

---

## 20. Final Acceptance Sign-Off & Handover State

- **Page 1 (`Diagnostic Workflow`)**: Preserved and verified in full regression (`954` backend / `364` frontend).
- **Page 2 (`Anomaly Detection`)**: Preserved with canonical `voltage_min`/`voltage_max` alignment (`anomaly.py` L875).
- **Page 3 (`Failure Prediction`)**: Hardened, scientifically audited, benchmarked, visually verified in Playwright (`17` PNGs), and ready for Phase 4 (`Intervention / What-If` execution) handover via `page4-whatif-contract-v1`.
- **Workspace hygiene**: No git commit, push, deployment, firmware flash, motor operation, or Page 4 implementation performed.
