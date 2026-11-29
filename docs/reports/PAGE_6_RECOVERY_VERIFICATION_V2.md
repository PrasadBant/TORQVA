# TORQVA V2.0 — Page 6: Recovery Verification (`#/recovery`) | Final Scientific Hardening & Acceptance Report

---

## 1. Executive Summary & Hardening Scope

Page 6 (**Recovery Verification**, `#/recovery`) operates as TORQVA's single authoritative post-intervention verification engine ([`RecoveryVerificationEngine`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/recovery.py), attached at `DiagnosticsService.recovery`). This final scientific hardening pass audited existing vs new recovery logic, fixed cross-mode session leakage and statistical edge cases, tightened comparability and uncertainty calculations, added exploratory window controls in the UI, and verified all backend, frontend, firmware, visual, Copilot (`llama3.2:3b`), and recording integrity checks **without restarting the project or starting Page 7**.

Key acceptance guarantees:
- **0% False Recovery Rate (`0 / 20`) & `28 / 28` Benchmark Accuracy**: Stopped motors, sensor-only missing-RPM windows, shifted demand (`>= 15 pp` and `>= 20%` relative), bus voltage shifts (`>= 2.5 V`), startup/coast-down transients, flatlined dynamic sensors, missing mandatory sensors, unconfirmed/command-sent actions, thermal runaway (`>= +0.8 °C/min`), and Page 2 recurrences never produce a false `RECOVERED` verdict.
- **Zero Physical Writes & Passive Offline Safety**: `FakeBridge` write-trap assertions confirm zero unintended device commands; manual direct motor controls (`START`, `STOP`, `SET_SPEED`) remain unaffected; `GET /api/torqva/recovery/physical` stays passive (`no verdict computed yet`).
- **Strictly Mode-Isolated Physical & Simulation State**: Fixed cross-mode recording session leakage in Page 1/5/6 so `PHYSICAL` mode can never read an active `SIMULATION` recorder `session_id`.

---

## 2. Actual Defects Discovered & Fixed During Hardening

| # | Defect Discovered | Root Cause | Fix Applied |
|---|---|---|---|
| 1 | **Cross-mode recording session contamination** | `_recording_session()` / `_session_id()` in [`diagnostics.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/diagnostics.py#L319-L320), [`investigation.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/investigation.py#L286), and [`recovery.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/recovery.py#L403) returned `recorder.get_status()["session_id"]` without checking `mode == "PHYSICAL"`, leaking `*_simulation` session IDs into physical evaluations and triggering false `NOT_COMPARABLE` mismatches | Required strict `rec.get("mode", "").upper() == "PHYSICAL"` guard across all three modules |
| 2 | **Bartlett `n_eff < 2.0` suppressing monotonic thermal trends** | Smooth cooling or heating thermistors exhibit high lag-1 autocorrelation (`r1 ~ 0.95`), driving Bartlett $n_{\text{eff}} < 2.0$ and forcing `running_check` into `MONITORING` even on active runaway heating (`+7.27 °C/min`) or clear cooling | Evaluated slow `housing` thermal signals using raw sample count `n >= 10`, excluded `housing` from stationary fast-signal `post_neff_fast` gating, and routed sustained `slope_per_min >= 0.8 °C/min` into `DETERIORATED` |
| 3 | **Unbounded negative lag-1 inflation & missing SE/CI95/resolution metadata** | Negative lag-1 autocorrelation could push `n_eff > n`, and irregular timestamps / duplicate timestamps / flatlined sensors (`std <= 1e-9`) were not surfaced or guarded | Clamped Bartlett `n_eff` to `[1.0, n]`, added timestamp deduplication (`duplicate_ts_frac`), `median_dt_s`, `max_gap_s`, `dt_cv`, `effective_hz`, `resolution_step_min`, `se_eff`, `ci95_halfwidth`, and `flatlined` (`n >= 15` over `>= 15s`) |
| 4 | **Record mutation target bug & healthy reference cache staleness** | `evaluate()` updated `st.records[-1]` instead of the exact matched record index, lacked clock-rollback protection (`now_wall < t_int`), and failed to invalidate cached verdicts when `ReferenceRegistry` changed | Tracked exact `rec_idx`, guarded backward wall-clock shifts (`CLOCK_ROLLBACK`), and keyed verdict cache by `ref_ver_key`; preserved prior `record_version + 1` and drift flags in `reevaluate_record()` |
| 5 | **Copilot false intervention on `"healthy reference"` phrase** | Claim regex treated `"healthy reference"` discussions as claiming motor health when Page 2 remained abnormal | Added explicit guard distinguishing `"healthy reference"` terminology from motor-health claims in [`copilot.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/copilot.py#L119-L120) and injected compact `p7_why` & `pva_contradicts` fields |

---

## 3. Architecture, Shared Services & Duplication Audit

- **Authoritative Owner**: [`RecoveryVerificationEngine`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/recovery.py) is the single recovery verification engine across both `PHYSICAL` and `SIMULATION` modes.
- **Preserved Legacy & Simulation Compatibility**:
  - [`backend/torqva/analysis/recovery.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/analysis/recovery.py) and [`C5`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/analysis/recovery.py) simulator outcomes continue to serve simulator internals and are cleanly reused by Page 6 in `SIMULATION` mode.
  - Legacy endpoint `GET /api/torqva/recovery/physical` in [`device_routes.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/api/device_routes.py#L310-L365) (delegating to [`physical_pages.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/physical_pages.py#L75-L80)) intentionally stays passive (`"no verdict computed yet"`).
  - [`backend/torqva/analysis/learning.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/analysis/learning.py) stays untouched; Page 6 feeds downstream Page 7 strictly via `page7-recovery-learning-evidence-v1`.
- **Reused Upstream Infrastructure**: Consumes Page 1 measurements, `ReferenceRegistry`, sessions, Page 2 `AnomalyEngine` (`operating_context`, recurrence, sensor-fault anomalies), Page 3 `PredictionEngine` (`predicted_vs_actual`), Page 4 `RecommendationEngine` (`page6-intervention-contract-v1`), Page 5 `InvestigationEngine` (`page6-investigation-outcome-v1` `HO-*` snapshot), and updates Page 1 & Page 4 summaries cleanly without duplicating detection or forecasting logic.

---

## 4. Observation Windows, Irregular Telemetry & Sensor Integrity (`WINDOW_POLICY`)

Exposed explicitly via `engine_meta["observation_policy"]` (`configurable_provisional_policy`):
- **Category-Aware Transient Settle Cuts**: `0.0s` for comm/sensor faults, `8.0s` for electrical/mechanical/speed faults, `10.0s` for thermal faults once raw post span reaches `>= 22.0s`.
- **Thermal Soak Policy**: Provisional stabilization threshold at `45.0s` vs empirical sustained thermal soak benchmark at `120.0s` (documented cleanly rather than misrepresenting 45s as full thermal equilibrium).
- **Multi-Session Long-Term Persistence**: Requires `long_term_min_sessions = 2` (or `>= 180s` sustained same-condition single session).
- **Timestamp & Sensor Quality Guards**: `_signal_stats` deduplicates identical timestamps (`duplicate_ts_frac`), tracks `median_dt_s`, `max_gap_s`, `dt_cv`, `effective_hz`, and `resolution_step_min`, flags `flatlined` (`std <= 1e-9` across `n >= 15` and `span >= 15s`), and forces `UNAVAILABLE` / `INCONCLUSIVE` on flatlined dynamic channels or active Page 2 sensor-fault anomalies.

---

## 5. Operating-State, Comparability & Statistical Uncertainty Hardening

- **Operating-Context Awareness**: Reuses Page 2 `operating_context` inside `_assess_comparability`:
  - Never treats missing RPM telemetry (`rpm` absent) as confirmed zero speed (`motor_stopped` requires valid telemetry confirmation).
  - Separates valid low-speed spin (`duty <= 5%` with `rpm >= 50`) from blocked-rotor / stall conditions (`duty >= 15%` with `rpm < 20`).
  - Catches startup/coast-down transients (`abs(rpm_slope) >= 350 rpm/min`), unfamiliar regimes, sparse coverage (`< 60%`), bus voltage shifts (`>= 2.5 V`), and both absolute (`>= 15.0 pp`) and relative (`>= 20.0%`) duty demand shifts.
- **Statistical Uncertainty & Engineering Practical Significance**:
  - Three-way and pre/post comparisons (`_compute_before_after_and_threeway`) expose `se_eff_post`, `ci95_post`, `practical_tol`, `practically_significant`, and `equivalent_to_healthy_ref` (both post gap and 95% CI bounded inside practical tolerance).
  - Between-block standard deviation (`between_block_std`) computed across post stability windows.
  - Predicted-vs-actual checks surface `contradicts_prediction`, `forecast_generated_at`, and explicit low thermal physical coverage warning (`9.1%`).

---

## 6. Cross-Page Contracts, Reports & Page 7 Handover Safeguards

- **Page 4 & Page 5 Inputs**: Enforces mode, `device_id`, `incident_id`, and `session_id` alignment; `PLANNED` actions remain `WAITING_FOR_INTERVENTION`; `COMMAND_SENT` / `UNCONFIRMED` execution states drop to `INCONCLUSIVE`; non-mandatory warning criteria or `CONFIRMED_UNRESOLVED` hypotheses cap recovery at `IMPROVED`.
- **Immutable Re-evaluation (`reevaluate_record()`)**: Increments `record_version`, retains prior snapshot linkage, and flags healthy-reference drift if the `ReferenceRegistry` active baseline changed after evaluation.
- **Page 7 Contract (`page7-recovery-learning-evidence-v1`)**:
  - Includes `pre_intervention_evidence`, `post_intervention_evidence`, `comparability`, `statistical_stability`, `eligibility_reasons`, `future_label_leakage_guarded`, and SHA-256 `content_fingerprint` deduplication (`duplicate_of` suppresses duplicate training promotion).
  - Physical model training (`eligible_for_physical_model_training`) and automatic retraining (`auto_retrain_permitted`) stay strictly `False` for simulation runs, unconfirmed hypotheses, recurring/non-comparable outcomes, and unverified `OPERATOR_REPORTED` interventions.
- **Report Export Audit (`export_report()`)**: JSON Sections A–G and metadata-enriched CSV headers verified; `pdf_export_available` explicitly returns `False` because zero PDF generation package (e.g., `reportlab`) is installed in the backend environment.

---

## 7. Independent 28-Scenario Scientific Benchmark (`test_independent_28_scenario_benchmark`)

Executed post-final-edit inside [`test_torqva_recovery_engine.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/tests/test_torqva_recovery_engine.py) across 28 synthetic physical and simulated scenarios (`total_elapsed_s = 257.12 s`, `mean_case_s = 9.18 s`):

- **Overall Classification Accuracy**: **`28 / 28` (`100.0%`)**
- **False Recovery Rate (non-recovered misclassified as `RECOVERED`)**: **`0 / 20` (`0.0%`)**
- **Missed Recovery Rate**: **`0 / 8` (`0.0%`)**

| Verdict Class | Support | TP | FP | FN | Precision | Recall | F1 |
|---|---:|---:|---:|---:|---:|---:|---:|
| `DETERIORATED` | 2 | 2 | 0 | 0 | 1.000 | 1.000 | 1.000 |
| `EARLY_IMPROVEMENT` | 1 | 1 | 0 | 0 | 1.000 | 1.000 | 1.000 |
| `IMPROVED` | 2 | 2 | 0 | 0 | 1.000 | 1.000 | 1.000 |
| `INCONCLUSIVE` | 5 | 5 | 0 | 0 | 1.000 | 1.000 | 1.000 |
| `MONITORING` | 1 | 1 | 0 | 0 | 1.000 | 1.000 | 1.000 |
| `MONITORING_INTERRUPTED` | 1 | 1 | 0 | 0 | 1.000 | 1.000 | 1.000 |
| `NOT_COMPARABLE` | 4 | 4 | 0 | 0 | 1.000 | 1.000 | 1.000 |
| `NOT_RECOVERED` | 2 | 2 | 0 | 0 | 1.000 | 1.000 | 1.000 |
| `PARTIAL_RECOVERY` | 1 | 1 | 0 | 0 | 1.000 | 1.000 | 1.000 |
| `RECOVERED` | 8 | 8 | 0 | 0 | 1.000 | 1.000 | 1.000 |
| `RECURRING` | 1 | 1 | 0 | 0 | 1.000 | 1.000 | 1.000 |

---

## 8. Copilot Grounding & Live `llama3.2:3b` 13-Prompt Benchmark

Evaluated with compact Page 6 context (`mean_ctx_bytes = 2925.2 B`):

- **Live `llama3.2:3b` Runs (`11` prompts)**: **`11 / 11` raw accepted (`100%`)**, **`0` claim/number interceptions**, **`0` fallbacks**.
  - **Cold Run (`01_sustained_recovery_cold_or_warm1`, `3107 B`, `87` words)**: TTFT **`14534.5 ms`**, total **`17212.7 ms`**.
  - **10 Warm Runs** (`02_partial_recovery`, `03_failed_recovery`, `04_recurrence`, `05_missing_healthy_ref`, `06_unsupported_attribution`, `07_predicted_vs_actual`, `08_selected_criterion`, `09_selected_heatmap_cell`, `10_statistical_stability`, `12_page7_suitability`): TTFT range **`209.5–1520.2 ms`** (mean **`735.8 ms`**), total range **`3158.6–6582.3 ms`** (mean **`4821.9 ms`**). Overall across all 11 model runs: mean TTFT **`1990.4 ms`**, mean total **`5948.4 ms`**.
- **Disconnected Fast-Path (`11_disconnected_fast_path`, `1110 B`, `62` words)**: Served `deterministic_offline_authoritative` in **`133.5 ms`** (`validation_ok: true`).
- **Deterministic No-Model (`13_deterministic_no_model`, `3107 B`, `159` words)**: **`392.6 ms`** (`validation_ok: true`).

---

## 9. UI/UX Hardening & 17-Screenshot Playwright Visual Verification

- **UI Refinements in [`RecoveryVerificationPage.jsx`](file:///c:/Users/vishu/Downloads/Torqva/frontend/src/pages/recovery/RecoveryVerificationPage.jsx)**:
  - Added `RECOVERED_MULTI_SESSION` stage badge tone and strict non-green duration tile whenever verdict is not `RECOVERED` or `IMPROVED`.
  - Displayed explicit `Settled post window (transient cut applied)` indicator pill when settle trimming is active.
  - Added exploratory observation-window controls (`rec6-win-start`, `rec6-win-end`, `rec6-win-apply`, `rec6-win-reset`) and fallback lookup for `selectedInt`.
- **Browser Audit ([`page6-visual-review.mjs`](file:///c:/Users/vishu/Downloads/Torqva/frontend/e2e/page6-visual-review.mjs))**:
  - Verified **`17` full-page screenshots** (`frontend/visual-review/page6/`) across 5 viewports (`1280×720`, `1366×768`, `1440×900`, `1920×1080`, `2560×1440`) in Light & Dark themes.
  - `errors: []`, `overflow: 0`, `outside: []`, `hasLayerId: false`, `critSelected: true`, `matrixSelected: true`, `windowTested: true`, `chartZoomTested: true`.

---

## 10. Post-Final-Edit Sequential Verification Results

All final verification commands executed sequentially with zero overlapping CPU-heavy builds:

| Check | Command | Verified Result |
|---|---|---|
| Full Backend Suite (incl. 10 Page 6 tests + 28 scenarios) | `pytest backend/tests -q` | **`989 passed` in `481.37s` (`0 failed`, `0 skipped`)** |
| Full Frontend Vitest Suite (incl. 4 Page 6 tests) | `npm --prefix frontend run test:low` | **`38 test files passed (38)`, `372 passed (372)` in `65.62s`** |
| Frontend Production Bundle | `npm --prefix frontend run build` | **`2768 modules transformed`, built in `9.70s` (`recovery-DfL1nO-L.js`: `31.18 kB`, `0` errors)** |
| Layer ID Prose Exclusion Check | `node scripts/test/check-layer-ids.mjs` | **`ok: no layer id left in backend prose`** |
| Firmware Native Suite | `pio test -d firmware -e native` | **`185 test cases: 185 succeeded` in `12.011s` (`6/6` native targets `PASSED`)** |
| Recorded Telemetry Manifest Integrity | Read-only SHA-256 check vs `backend/data/recording_manifest.json` | **`271 manifest sessions`, `813 files checked`, `0 mismatches`** |

---

## 11. Honest Remaining Limitations & Page 7 Readiness

- **No Live Hardware Bench Telemetry Yet**: All physical-mode scenarios were validated on realistic synthetic streams with `FakeBridge` write-traps; live ESP32-S3 post-intervention hardware telemetry remains untested on a live spinning rig.
- **No Unsolicited Physical Auto-Learning**: Because physical interventions currently carry `OPERATOR_REPORTED` attribution without live verified hardware fault labels, Page 6 keeps `eligible_for_physical_model_training = False` and `auto_retrain_permitted = False` in `page7-recovery-learning-evidence-v1`.
- **PDF Report Export Unavailable**: `export_report()` explicitly reports `pdf_export_available: False` because no Python PDF generation dependency (`reportlab`, etc.) is installed; JSON (Sections A–G) and metadata-rich CSV remain the supported export formats.
- **Page 7 Ready**: Versioned, deduplicated (`content_fingerprint`), leakage-guarded `page7-recovery-learning-evidence-v1` payloads are exposed via `RecoveryVerificationEngine.page7_handover()` and `GET /api/torqva/recovery/handover`.
