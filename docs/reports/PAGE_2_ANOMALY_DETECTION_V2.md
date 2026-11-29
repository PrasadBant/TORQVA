# TORQVA V2.0 — Page 2: Anomaly Detection Final Hardening & Acceptance Report

**Workspace**: `Anomaly Detection` (`#/diagnostics`)  
**Scope**: Final hardening, duplication & scientific accuracy audit, physical-readiness & incident-lifecycle verification, Copilot latency optimization, UI/UX interaction verification, complete regression testing, and acceptance sign-off for Page 2 (`PHYSICAL` & `SIMULATION`).  
**Hardware status**: Physical motor was NOT powered or operated; all physical verification used offline fixtures and read-only session files (`0` `VERIFIED_PHYSICAL` recordings on disk).

---

## 1. Architecture & Duplication Audit Findings

- **Single Authoritative Engine**: Audited `backend/torqva/intelligence/anomaly.py` (`AnomalyEngine`) alongside `analysis/detection.py` (`BaselineDetector`), `research/c1_robust.py` (`AdaptiveBaselineDetector`, `SessionReference`, `ReferenceRegistry`), `intelligence/diagnostics.py` (`DiagnosticsService`), `intelligence/measurements.py`, `intelligence/incidents.py`, and `intelligence/references.py`.
- **Zero Duplicate Scoring Engines**:
  - In `SIMULATION` mode, `AnomalyEngine` consumes `orch.scores` / `orch.det` (`BaselineDetector` Mahalanobis score, threshold, bin status, signed `z` array, and regularized precision matrix `BinModel.prec`) directly rather than fitting a second model.
  - Derived quantities (`power`, `energy`, `heating_rate`, `speed_stability`, `accel_variability`, `linear_slope`) and provenance tags are consumed directly from `intelligence/measurements.py`.
  - Incident deduplication and open/close persistence delegate directly to `IncidentRegistry` (`incidents.py`).
  - Page 1 (`DiagnosticsService.readiness()` & `_findings()`), Page 2 (`/anomaly/*`), incidents, and global Copilot read from the same cached `AnomalyEngine` state per tick.

---

## 2. Issues Discovered & Fixes Applied During Hardening

1. **Squared Standardized Deviation ($\Sigma z^2$) vs Correlated Mahalanobis ($z^\top P z$) Attribution Conflation**:
   - *Discovery*: Simulation contributions previously reported diagonal $z_i^2 / \Sigma z^2$ percentages under a generic *"Mahalanobis $z^2$ deviation"* note even though `BinModel.prec` is regularized covariance-inverse $P$ ($d^2 = z^\top P z$).
   - *Fix*: Added exact precision decomposition $c_i = z_i (P z)_i$ (`mahalanobis_share_pct = 100 · c_i / d²`) in `_latest_sim_c1()` and `_layer_c_multisensor()`, explicitly distinguishing **squared standardized deviation rank** (`% Σz²`) from **correlated Mahalanobis precision share** (`% zᵀPz`). Relabelled Physical subspace scoring transparently as `"Subspace standardized distance d² = Σz² (diagonal scale)"`.
2. **Motor Stop Falsely Clearing Active Driven Anomalies**:
   - *Discovery*: When a motor tripped/stopped cleanly (`duty = 0%`, `IDLE_STOPPED`) while connected after a driven fault (e.g. overcurrent), absent driven findings incremented `clear_streak` toward `returned_to_expected_behavior` and triggered `IncidentRegistry.cleared(...)`.
   - *Fix*: Updated `_update_lifecycle(operating_state=...)` in `anomaly.py` so driven anomalies freeze their clear streak and transition to `inconclusive` while `IDLE_STOPPED` or `COASTING_DOWN` (`returned_to_expected_behavior` requires sustained driven healthy observations), and transition to `monitoring_interrupted` on disconnect (`!online`), keeping incidents `open = True`.
3. **Mixed Clock Base in Rate-of-Change (`dt`) & Cross-Run Simulation History Spill**:
   - *Discovery*: `_layer_b_stats` fell back to wall clock `now` if `measured_at` was absent while `prev_r["t"]` used `frame_stamp`, and restarting a shorter simulation left tail timestamps from the prior longer run in `st.history`.
   - *Fix*: Standardized `rate_of_change` and `dt_median_s` strictly on `ts_point` (`frame_stamp`), added `speed_stability` to `PHYS_TRACKED`, and auto-cleared `st.history`, CUSUM, EWMA, and `sig_state` on simulation `session_id` change or backward clock jump.
4. **Copilot Context Size & Prompt Bloat (`8.19s` -> `4.41s` Warm)**:
   - *Discovery*: Adding `ctx["anomaly_detection"]` unconditionally on `"findings" in include` bloated both `workflow` and `diagnostics` contexts to `~6.4 KB`, with repetitive array metadata and `k=3` × `900` char markdown doc snippets.
   - *Fix*: Scoped `ctx["anomaly_detection"]` to `page == "diagnostics"` or active anomalies only, pruned redundant nested keys (`-23%` context bytes), cached `DocIndex.search` (up to 64 normalized queries) with focused `k=2` × `650` char citations, and set Ollama `keep_alive: "5m"`, `num_ctx: 3072`, `num_predict: 320`.
5. **Frontend Matrix Overflow, Empty Overlays & Correlation Test Alignment**:
   - Fixed matrix card clipping with `.tq-viz-matrix-scroll`, 10-column deviation windows, compact correlation headers, opaque `.tq-viz-state` overlay, association-only correlation disclaimer, and updated `torqva_anomaly_page.test.jsx` (`Current, Speed`).

---

## 3. Scientific Correctness Verification

- **Robust Statistics**: Median + scaled MAD ($1.4826 \cdot \text{MAD}$) with domain noise floors (`ABS_SCALE_FLOOR`, `REL_SCALE_FLOOR = 3%`) verified against zero/near-zero variance quantization noise.
- **Sequential & Rate Monitoring**: Two-sided tabular CUSUM ($k = 0.5$, $h = 5.0$), EWMA ($\alpha = 0.25$), and same-clock `rate_of_change` ($0.05 \le \Delta t \le 10.0\,\text{s}$) with `dt_median_s` & `irregular_dt` flags.
- **Operating Regime & Startup Grace**: `STARTUP_GRACE_S = 5.0` suppresses false statistical/command-response trips during acceleration; `UNFAMILIAR_OPERATING_CONDITION` blocks out-of-band baseline scoring when speed (`±25%`, min `±250 rpm`) or duty (`±15%`) diverges from active reference.
- **Gradual Drift & Correlation**: Sustained drift triggers only for $n \ge 20$ steady same-regime samples spanning $\ge 30\,\text{s}$ with slope $> 2.5\,\text{SE}$, marked `gradual_indicator = True` (trend only, never confirmed degradation). Correlation displays aligned sample counts $n \ge 6$ with explicit *"association only, not causation"* caption. No anomaly score is presented as fault probability.

---

## 4. Copilot Latency Measurements (Comparable Workloads — `llama3.2:3b`, Active Fault Simulation)

| Metric | Before Hardening | After Hardening | Change |
|---|---:|---:|---:|
| Context payload (`page="diagnostics"`) | 6,384 bytes | 4,918 bytes | **−23.0%** |
| Context payload (`page="workflow"`) | 6,386 bytes | 4,920 bytes | **−23.0%** |
| Cold request (`workflow-cold`, Ollama) | 14.66 s | 11.33 s | **−22.7%** |
| Warm request (`diagnostics-warm`, Ollama) | 8.19 s | 4.41 s | **−46.2%** (aligned with Page 1's 4.21 s) |
| Warm request (`workflow-warm`, Ollama) | 8.03 s | 6.00 s | **−25.3%** |
| Deterministic fallback (cold BM25 build) | 53.7 ms | 66.4 ms | Comparable cold disk scan |
| Deterministic fallback (warm cached) | 3.3 ms | 1.5 ms | **−54.5%** |

Grounding & claim-guard validation preserved (`100%` of numbers checked; unsupported LLM normality claims automatically fall back to deterministic evidence answer).

---

## 5. UI/UX & Interactive Browser Verification

Verified across 5 viewports (`1280×720`, `1366×768`, `1440×900`, `1920×1080`, `2560×1440`), light & dark themes, normal/active-anomaly/engineer-detail/heatmap-selected/historical/Copilot/physical-disconnected states (`frontend/e2e/page2-visual-review.mjs` → `frontend/visual-review/page2/`):
- `0` page/console errors, `0` document horizontal overflow, `0` outside-viewport controls/grid cells (`outside: []`), `0` exposed `C1`–`C6` identifiers (`check-layer-ids.mjs` passed).
- Interactive heatmap cell click (`heatSelected: true`), Pearson correlation cell click (`corrSelected: true`), signal trajectory toggle, chart zoom/reset, Beginner/Operator/Engineer disclosure switch, historical session analyzer, and `Ask Copilot` context chip propagation (`Incident`, `Selected: evidence`) verified end-to-end.

---

## 6. Final Test Counts, Build & Integrity Status (Post-Final Edit)

| Verification Check | Result | Notes |
|---|---|---|
| Backend Full Suite (`pytest backend/tests -q`) | **943 passed** (`246.70s`) | Includes 15 tests in `test_torqva_anomaly_detection.py` and 13 route/auth checks in `test_torqva_feature_audit.py` |
| Frontend Full Suite (`npm --prefix frontend test -- --run`) | **34 files, 362 tests passed** (`24.59s`) | Includes `torqva_anomaly_page.test.jsx`, `torqva_physical.test.jsx` (31 tests), `torqva_diagnostic_workflow.test.jsx` (21 tests), `torqva_viz.test.jsx` (7 tests) |
| Firmware Host Native Suite (`pio test -d firmware -e native`) | **185 test cases passed** (`12.80s`) | All 6 native environments (`test_core`, `test_device`, `test_line_out`, `test_link_classify`, `test_ota`, `test_wifi`) |
| Production Frontend Build (`npm --prefix frontend run build`) | **2,760 modules built** (`10.63s`) | `AnomalyDetectionPage` bundle clean (`29.27 kB` raw / `9.26 kB` gzip) |
| Backend Prose Audit (`node scripts/test/check-layer-ids.mjs`) | **Passed** | `ok: no layer id left in backend prose` |
| Recording Manifest Integrity (`RecordingAudit`) | **Passed (`changed: []`)** | `VERIFIED_PHYSICAL: 0`, `PHYSICAL_UNVERIFIED: 59`, `TEST_GENERATED_PHYSICAL: 105`, `SIMULATION: 64`, `DEVELOPMENT_RUN: 13`, `UNKNOWN: 30` |

---

## 7. Remaining Limitations & Acceptance Sign-Off

### Remaining Limitations
1. **No Powered Physical Validation Yet**: `VERIFIED_PHYSICAL = 0`; multivariate reference scoring in `PHYSICAL` mode remains gated (`Unavailable`) until real motor commissioning captures and activates a healthy reference in Continuous Intelligence (Page 7).
2. **Hardware Sensing Scope**: Physical firmware reports Hall RPM, INA219 current/voltage, DS18B20 housing temp, and ADXL345 total acceleration magnitude std-dev (`accel_variability`). Torque, mechanical efficiency, and FFT bearing harmonics are unavailable and never fabricated.
3. **Physical Covariance Subspace**: Physical subspace distance uses validated diagonal feature scales ($\Sigma z^2$) until multi-sample reference windows are validated; full shrunk covariance precision can drop in seamlessly once physical references carry covariance matrices.

### Final Acceptance Table

| Acceptance Area | Status | Evidence |
|---|---|---|
| Single authoritative anomaly engine (A–D) | **PASS** | `backend/torqva/intelligence/anomaly.py` |
| Scientific math ($z$, MAD, EWMA, CUSUM, $\Sigma z^2$ vs $z^\top P z$) | **PASS** | `test_torqva_anomaly_detection.py` (`15/15` pass) |
| Physical telemetry, missing/stale fallback & auto-recovery | **PASS** | `test_automatic_sensor_recovery_and_rate_of_change_same_clock` |
| Stopping/disconnect preserves open incidents & honest lifecycle | **PASS** | `test_stopping_or_disconnecting_never_closes_or_clears_incident_as_recovered` |
| Copilot optimization & exact visual-selection grounding | **PASS** | Warm `8.19s → 4.41s`, `−23%` context size, selection tests |
| Dual-theme visual & responsive polish across 5 viewports | **PASS** | 18 screenshots in `frontend/visual-review/page2/`, `0` overflow/errors |
| Direct operator control preserved & zero unintended locks | **PASS** | `test_torqva_feature_audit.py` + `test_direct_operator_control.py` pass |
| **Ready for Page 3 (Failure Prediction)** | **READY** | Clean incident/evidence/reference contracts exported via `DiagnosticsService` |
