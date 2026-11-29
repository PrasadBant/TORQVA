# TORQVA V2.0 — Page 4: Action Recommendations (Final Hardening & Scientific Verification Report)

> **Scope & Ground Truth**: All results, code paths, file paths, benchmarks, visual captures, and test counts in this document were directly executed and verified on branch `main` after final hardening edits to `backend/torqva/intelligence/recommendation.py`, `backend/torqva/intelligence/copilot.py`, and `backend/tests/test_torqva_recommendation_engine.py`. Page 5 (`#/tests`) and Pages 6–8 remain unstarted; physical firmware and hardware operation remain untouched.

---

## 1. Hardening Scope & Objectives

This hardening pass audited and verified Page 4 (`#/interventions` — **Action Recommendations**) across twelve dimensions without rebuilding Pages 1–4 or bypassing existing safety boundaries:

1. Decision-engine consolidation & mode isolation (`PHYSICAL` vs `SIMULATION`).
2. Mathematical correctness & missing-criterion renormalization of ranking weights (`RANK_WEIGHTS`, `TIE_EPS`).
3. Expanded multi-scenario behavioral & regression test suite + offline quality benchmark.
4. `page4-whatif-contract-v1` caching invariants, assumption staleness, and calibration honesty.
5. Atomic store persistence, corrupt `.json` quarantine recovery, idempotency, and versioning.
6. `page6-intervention-contract-v1` field guarantees & execution-state isolation.
7. Page 5 investigative handoff (`page5-investigation-evidence-v1`, `suspected_only: true`).
8. Live local Ollama (`llama3.2:3b`) Copilot optimization, streaming responsiveness, and claim guards.
9. Responsive UI/UX verification across `1280×720` to `2560×1440` in light & dark themes.
10. Passive hardware & recording immutability guarantees.
11. Full multi-stack post-final-edit regression, production build, layer-ID, and host firmware tests.
12. Complete hardening & acceptance record in this report.

---

## 2. Decision Engine Architecture & Consolidation Audit

`backend/torqva/intelligence/recommendation.py` (`RecommendationEngine`, engine version `"page4-rec-v2"`) serves as the **single authoritative recommendation engine** attached to `DiagnosticsService.recommendation`:

- **Upstream reuse without duplication**: Consumes telemetry snapshots (`diag.measurements(mode)`), Page 2 anomaly/sensor-quality/reference outputs (`diag.anomaly.state(mode)`), Page 3 forecasts/warnings/calibration (`diag.prediction.state(mode, horizon_s=60)`), counterfactual projections (`diag.prediction.run_what_if(...)`), and open/historical incidents (`diag.registry`).
- **Coexistence with simulation workbench services**: Legacy simulation-research services (`gate.py`, `supervisor.py`, `dispatch.py`, `workflow.py`, `recovery.py`, `workbench.py`) stay isolated in `backend/torqva/legacy/` and `analysis/` and continue to function for Scenario Studio & simulation experiments (`_sim_workbench_context()` reads read-only simulation gate verdicts when `mode == "SIMULATION"`).
- **Mode isolation**: Separate `PHYSICAL` and `SIMULATION` stores (`_ModeStore`), per-session cache invalidation on simulator session transitions, and strict rejection of `COMMAND_SENT` / `EXECUTED` states in `PHYSICAL` mode (`RecommendationError`).
- **Page 1 consistency**: `DiagnosticsService` summary views pull top recommendation summaries directly from `diag.recommendation`, eliminating divergent recommendation status computations.

---

## 3. Defects Discovered & Fixed During Hardening

| Defect / Gap Found | Impact Before Fix | Verified Fix Applied | File / Location |
|---|---|---|---|
| **What-If initial-condition drift not checked when reusing cached entry** | Cached `run_what_if` result could persist within the same telemetry stamp/tick window if RPM or housing drifted across conditions | `_get_whatif()` checks `abs(rpm_now - ic["rpm"]) >= 150.0` or `abs(t_now - ic["housing"]) >= 2.0` before reusing `st.last_whatif` | `backend/torqva/intelligence/recommendation.py` (`_get_whatif`) |
| **Missing history / non-forecast options mixed neutral defaults with missing weights & over-penalized calibration** | Unverified historical outcomes needed clean `None` exclusion; non-forecast inspections risked `forecast_reliability` influence; `hypothetical_adjustment` had triple calibration penalty and risked non-`None` physical feasibility | Missing prior verified verdicts set `historical_support = None`; non-forecast options set `forecast_reliability = None` (`inspect_cooling_thermal` enables it only when `crossing_h_s` is present); physical `hypothetical_adjustment` sets `practical_feasibility = None` and removes duplicate penalty stacking | `backend/torqva/intelligence/recommendation.py` (`_build_candidates`, `_rank_candidates`) |
| **Corrupt persistence file crashed or stalled recovery silently without quarantine** | Malformed JSON left broken file at `store_path` | `_load()` quarantines unreadable/corrupt JSON to `store_path.with_suffix(".corrupt")` and recovers cleanly with empty store state | `backend/torqva/intelligence/recommendation.py` (`_load`) |
| **Unnecessary JSON disk writes on idle evaluations** | `evaluate()` flushed even when `force=False` and evidence digest matched | `_flush()` now triggers on `evaluate()` only when `force or prev_digest != digest` | `backend/torqva/intelligence/recommendation.py` (`evaluate`) |
| **Heatmap column labels wrapped at `1280×720`** | `"Forecast horizon"` and `"Trend/Warning"` wrapped vertically in narrow split viewports | Shortened `_evidence_support_heatmap()` column labels to `["Data", "Anomaly z", "Horizon", "Warning"]` | `backend/torqva/intelligence/recommendation.py` (`_evidence_support_heatmap`) |
| **Oversized Page 4 Copilot context (`6,118 B`) & buffered Windows streaming hang** | `build_context` dumped verbose `findings`, full `anomaly_detection` + `prediction` dicts, and 9+ measurements (~6.1 KB); `for line in resp:` in `Ollama.stream()` could buffer small streamed chunks on Windows | Compacted `page="interventions"` context to `2,549 B` (`-58.3%`); switched `Ollama.stream()` to unbuffered `resp.readline()` loop; extended `claims()` with Page 4 unverified-recovery & physical-autonomy guards and normalized UI matrix cell selections | `backend/torqva/intelligence/copilot.py` (`Ollama.stream`, `claims`, `build_context`, `deterministic_answer`) |

---

## 4. Scientific Ranking Verification & Weight Sensitivity Analysis

`RANK_WEIGHTS` in `backend/torqva/intelligence/recommendation.py`:

| Criterion Key | Authoritative Weight | Missing / Unavailable Semantics |
|---|---|---|
| `evidence_relevance` | `0.28` | Direct anomaly/warning/incident support |
| `expected_improvement` | `0.20` | `None` (excluded from denominator) when unmodeled counterfactual benefit is unavailable |
| `forecast_reliability` | `0.14` | `None` for non-forecast inspections; gated on crossing forecast when applicable |
| `data_quality` | `0.14` | Signal completeness & staleness penalty |
| `practical_feasibility` | `0.12` | `None` (never assumed proven) for physical What-If parameter adjustments |
| `historical_support` | `0.12` | `None` when zero verified comparable interventions exist |
| **Sum** | **`1.00`** | **Normalized score** `sum(w*s) / sum(w)` over non-`None` criteria + `tier_adjustment` clamped `[0.0, 0.99]`; tie band `TIE_EPS = 0.035` |

- `engine_meta["score_meaning"]` explicitly declares: `"Deterministic decision priority index [0-1] (not a probability of recovery)"`.
- Verified via `test_multi_scenario_sensitivity_and_page6_state_rules`: across **3 distinct operating regimes** (mechanical current-rise/RPM-drop couple, supply undervoltage at `19.2 V`, thermal rise to `52 °C`), `±20%` single-criterion weight perturbations keep the top option inside `{top_key} | set(comparable_with)` (`0` brittle flips across `3 × 6 × 2 = 36` sensitivity probes).

---

## 5. Multi-Scenario & Edge-Case Verification Matrix

All `13` backend scenarios in `backend/tests/test_torqva_recommendation_engine.py` executed post-edit (`13 passed in 9.37s`; included in full `967 passed` run):

1. `test_normal_and_disconnected_scenarios_never_fabricate_faults`: Disconnected device -> `restore_communication`; normal healthy signals -> `continue_monitoring`; zero bridge writes (`svc.bridge.writes == 0`).
2. `test_missing_rpm_calibration_and_exclusion_of_unavailable_benefit`: Missing RPM triggers `inspect_missing_sensors`; unmodeled expected benefits remain `None` rather than `0.0`.
3. `test_combined_mechanical_anomaly_and_qualified_wording`: Simultaneous elevated current (`3.4 A`), dropped RPM (`950 rpm`), and raised vibration (`0.18`) surfaces `inspect_mechanical_resistance` explicitly qualified as `"not a confirmed bearing failure"`.
4. `test_ranking_tie_band_and_weight_sensitivity`: Confirms normalization & tie band clustering (`TIE_EPS = 0.035`).
5. `test_simulation_whatif_acceptance_versioning_and_persistence`: `page4-whatif-contract-v1`, `accept`/`defer`/`reject`, immutable decision receipts, `v2` revisioning on material evidence change, restart persistence across `RecommendationEngine` reloads.
6. `test_passive_safety_cross_mode_isolation_and_copilot_grounding`: Confirms Page 1 ↔ Page 4 shared state, zero device commands, and Copilot grounding/fallback.
7. `test_http_routes_auth_and_simulation_integration`: RBAC (`viewer` `403` on writes, `operator` allowed), simulation run + What-If + Page 6 handover HTTP route (`page6-intervention-contract-v1`).
8. `test_electrical_supply_instability_and_thermal_forecast_gating`: Supply voltage dip (`19.2 V`) surfaces `inspect_electrical_supply` (`forecast_reliability: None`), voltage recovery & thermal ramp surfaces `investigation_context` (`page5-investigation-evidence-v1`, `suspected_only: True`).
9. `test_sensor_dropout_recovery_stale_and_recurring_contradictions`: RPM dropout (`valid_rpm=False`) -> `inspect_missing_sensors`; RPM restoration automatically drops missing-sensor priority; stale telemetry (`fresh=False`) -> `restore_communication`; recurring incidents + contradictory missing housing -> `collect_diagnostic_evidence` with `contradicting_observations` & Page 5 handoff.
10. `test_missing_history_neutral_exclusion_vs_historical_precedent`: Missing history sets `historical_support = None`; adding verified `RECOVERED` outcome shifts `historical_support > 0.5`.
11. `test_whatif_initial_condition_drift_invalidation_and_corrupt_store_recovery`: RPM drift (`1800 -> 1500 rpm`) invalidates cached What-If; physical `practical_feasibility` stays `None`; corrupt `corrupt_rec.json` quarantines cleanly to `corrupt_rec.corrupt`.
12. `test_multi_scenario_sensitivity_and_page6_state_rules`: `±20%` sensitivity stability across 3 regimes + `PHYSICAL` mode raises `RecommendationError` on `execution_state="EXECUTED"`.
13. `test_copilot_interventions_compact_context_and_claims` & `test_synthetic_recommendation_quality_benchmark`: Context byte budget check (`< 3,500 B`), matrix-cell selection propagation, unsupported recovery/physical-autonomy claim rejection, plus **8-scenario synthetic quality benchmark** (`8/8` expected option match, `0` unsupported physical execution flags, `0` duplicate recommendation keys, `0` bridge writes).

---

## 6. Page 3 What-If Contract & Calibration Audit (`page4-whatif-contract-v1`)

- Reuses `diag.prediction.run_what_if(mode, ...)` cleanly; never re-implements forecasting or thermal differential equations inside Page 4.
- `_calibration_assessment()` surfaces empirical forecast verification status honestly (`INSUFFICIENT`, `STATISTICAL_NOISE_BAND`, `MODEL_DISPERSION_ESTIMATE`, etc.).
- Uncalibrated physical What-If comparisons display exploratory delta predictions (`ΔTemp`, `Current Δ`, uncertainty interval) marked `"Not validated physically"` without converting unvalidated estimates into proven feasibility scores.
- Cached counterfactual projections automatically invalidate on `>= 150.0` RPM or `>= 2.0` °C operating-point drift.

---

## 7. Persistence, Versioning, Concurrency & Corrupt-Store Recovery

- Atomic temp-file write + rename in `_flush()`, invoked only on mutations (`decide_recommendation`, `record_intervention`) or material digest changes in `evaluate()`.
- Corrupt JSON on disk is moved to `<stem>.corrupt` on startup (`_load`), allowing clean recovery without throwing away diagnostic UI availability.
- Accepted/decided recommendations are retained immutably in `decisions` & `history_recs`; subsequent telemetry shifts issue `v+1` revisions rather than mutating prior decision snapshots.

---

## 8. Page 6 Handover Contract (`page6-intervention-contract-v1`) & Execution State Integrity

- **Physical mode**: Permits only `PLANNED` (`planned_only=True`) and `OPERATOR_REPORTED`; rejects `COMMAND_SENT` and `EXECUTED` with HTTP `400` (`RecommendationError`).
- **Simulation mode**: Permits simulated intervention states cleanly isolated from `PHYSICAL` telemetry/stores.
- Captures pre-intervention telemetry windows (`_pre_intervention_window`) strictly prior to intervention timestamp (`<= actual_intervention_at`) alongside `suggested_recovery_criteria`, `verification_status`, `learning_eligible: False` until Page 6 verifies outcome, and `handover_contract` inspected via `GET /recommendations/handover/{int_id}`.

---

## 9. Page 5 Evidence Integration Readiness (`page5-investigation-evidence-v1`)

- Every state response includes top-level `investigation_context` (`contract: "page5-investigation-evidence-v1"`, `suspected_only: True`) bundling `incident_id`, `related_anomaly_ids`, `related_warning_ids`, `selected_recommendation_id`, `supporting_observations`, `contradicting_observations`, `missing_evidence`, and `previous_intervention_ids`.
- Candidate items carry matching per-item `investigation_handoff` metadata without pre-computing Page 5 root-cause rankings (`limitations`: Page 4 never claims confirmed fault diagnosis).

---

## 10. Copilot (`llama3.2:3b`) Optimization & Comparable Multi-Page Benchmark

### Context & Streaming Optimizations (`backend/torqva/intelligence/copilot.py`)
- Scoped `page="interventions"` `measurements` to primary channels (`rpm`, `current`, `voltage`, `housing`, `power`, `duty`), capped `readiness` to non-available entries (`[:3]`, truncated detail), suppressed duplicate `findings` / full Page 2–3 JSON dumps, compacted `top_options` (`[:3]`) and `selected`, and added matrix-cell (`decision_matrix_cell`, `evidence_heatmap_cell`) + intervention selection handling.
- **Page 4 context payload shrunk by `58.3%`**: **`6,118 B` (pre-hardening baseline) -> `2,549 B` (post-hardening)** — smaller than Pages 1–3!
- Fixed buffered chunk delay in `Ollama.stream()` by replacing `for line in resp:` with unbuffered `resp.readline()`.
- Added Page 4 claim guards (`UNSUPPORTED_REC`) catching unverified `"proves motor recovery"` / `"confirmed recovered"` claims and `"executed directly on the physical motor"` / `"autonomous physical actuation"` claims.

### Live Comparable Warm `llama3.2:3b` & Deterministic Fallback Benchmark
Measured in-process against live local Ollama (`http://127.0.0.1:11434`, model `llama3.2:3b`, `2.8 GB` loaded `15%/85% CPU/GPU`, `timeout_s=90.0`) after a warm-up pass, with `include=["condition", "measurements", "readiness", "findings"]` in an overload `SIMULATION` scenario:

| Target / Page | Mode / Engine | Context Size | TTFT | Total Latency | Outcome / Validation |
|---|---|---:|---:|---:|---|
| Page 4 (`interventions`) | Deterministic (`use_model: false`) | `2,549 B` | — | **`10.3 ms`** | `fallback: true`, `validation.ok: true`, `933` chars |
| Page 1 (`workflow`) | Warm `llama3.2:3b` | `3,546 B` | `577.1 ms` | `2,473.0 ms` | Claim guard caught simulation `"no limitations"` claim -> deterministic evidence answer (`649` chars) |
| Page 2 (`diagnostics`) | Warm `llama3.2:3b` | `4,384 B` | `718.9 ms` | `6,367.5 ms` | Claim guard caught simulation `"no limitations"` claim -> deterministic evidence answer (`875` chars) |
| Page 3 (`predictions`) | Warm `llama3.2:3b` | `4,485 B` | `899.6 ms` | `6,444.5 ms` | Claim guard caught simulation `"no limitations"` claim -> deterministic evidence answer (`1,031` chars) |
| **Page 4 (`interventions`)** | **Warm `llama3.2:3b`** | **`2,549 B`** | **`636.6 ms`** | **`4,567.9 ms`** | **`fallback: false`**, **`validation.ok: true`**, `1,029` chars grounded stream |

### Page 4 Backend Endpoint Latencies (`TestClient`, live faulted state)
- `GET /api/torqva/recommendations/state?mode=SIMULATION`: **`15.4 ms`** (`HTTP 200`)
- `POST /api/torqva/recommendations/refresh?mode=SIMULATION`: **`16.1 ms`** (`HTTP 200`)
- `POST /api/torqva/recommendations/what-if?mode=SIMULATION`: **`8.0 ms`** (`HTTP 200`)
- `GET /api/torqva/recommendations/interventions/history?mode=SIMULATION`: **`4.1 ms`** (`HTTP 200`)

---

## 11. UI/UX, Responsive Viewport & Visual Review (`1280×720` – `2560×1440`)

Executed `frontend/e2e/page4-visual-review.mjs` against isolated Vite (`127.0.0.1:5180`) + uvicorn (`127.0.0.1:8012`) using clean temporary incident/recommendation stores:

- **`16` screenshots captured** (`light` + `dark` across `1280×720`, `1366×768`, `1440×900`, `1920×1080`, `2560×1440`, plus `active-fault` light & dark, `interactions`, and `physical-disconnected` light).
- **`overflow: 0`**, **`outside: []`**, **`hasLayerId: false`**, **`errors: []`** across all viewports/themes.
- Interactive checks verified: matrix cell click inspection (`matrixSelected: true`), CSV export (`hasCsv: true`), Page 6 handover form & history row rendering (`handoverVisible: true`).
- Direct visual inspection of `light-normal-1280x720.png`, `dark-active-fault-1440x900.png`, and `light-physical-disconnected-1440x900.png` confirmed zero heatmap header wrapping (`Data`, `Anomaly z`, `Horizon`, `Warning` on one crisp line), zero horizontal overflow, clean badge contrast, and clear physical advisory vs simulation disclaimers.

---

## 12. Passive Physical & Recording Immutability Guarantees

- Physical hardware bridge `writes` counter stayed strictly `0` across all diagnostic, refresh, What-If, and Copilot operations.
- Firmware host logic unchanged (`185 passed`).
- Physical telemetry recordings verified untouched via `RecordingAudit`:
  - Total audited sessions across `1` folder: **`271`**
  - Breakdown: `VERIFIED_PHYSICAL: 0`, `PHYSICAL_UNVERIFIED: 59`, `TEST_GENERATED_PHYSICAL: 105`, `SIMULATION: 64`, `DEVELOPMENT_RUN: 13`, `UNKNOWN: 30`
  - **`changed_since_manifest`: `[]`** (zero altered/deleted/created recordings).

---

## 13. Full Verification Suite Results (Post-Final Edit)

| Verification Layer | Command Executed | Exact Observed Result | Status |
|---|---|---|---|
| **Backend full suite** | `pytest backend/tests -q` | `967 passed in 282.22s (0:04:42)` (`0` failed, `0` skipped) | PASS |
| **Page 4 recommendation suite** | `pytest backend/tests/test_torqva_recommendation_engine.py -q` | `13 passed in 9.37s` (subset of `967 passed`) | PASS |
| **Frontend Vitest suite** | `npm --prefix frontend test -- --run` | `36 passed` files, `366 passed` tests in `30.12s` (`0` failed, `0` skipped) | PASS |
| **Frontend Vite production build** | `npm --prefix frontend run build` | `2,764` modules transformed, built in `10.74s` (`ActionRecommendationsPage-QXXvEsdY.js` `35.83 kB` / `gzip 10.36 kB`) | PASS |
| **Layer-ID leak guard** | `node scripts/test/check-layer-ids.mjs` | `ok: no layer id left in backend prose` | PASS |
| **Firmware native test suites** | `pio test -d firmware -e native` | `185 test cases: 185 succeeded in 00:00:12.809` (`test_core`, `test_device`, `test_line_out`, `test_link_classify`, `test_ota`, `test_wifi`) | PASS |
| **Playwright Page 4 E2E visual sweep** | `node e2e/page4-visual-review.mjs` | `16` screenshots, `overflow: 0`, `outside: []`, `hasLayerId: false`, `errors: []` | PASS |
| **Recording manifest integrity audit** | `RecordingAudit.changed_since_manifest()` | `271` sessions, `changed: []` | PASS |

---

## 14. Modified & Verified Files Inventory

- `backend/torqva/intelligence/recommendation.py` — Hardened `_load()` corrupt quarantine, `_get_whatif()` drift invalidation, neutral missing-history/forecast exclusion, physical calibration feasibility gating, Page 5 `investigation_context` / `investigation_handoff`, idle `_flush()` gating, compact heatmap headers.
- `backend/torqva/intelligence/copilot.py` — Page 4 compact context (`2,549 B`), unbuffered `Ollama.stream()` `readline()`, Page 4 claim guards (`UNSUPPORTED_REC`), matrix cell & intervention selection normalization in `build_context` and `deterministic_answer`.
- `backend/tests/test_torqva_recommendation_engine.py` — Expanded to `13` tests covering all edge cases, sensitivity, corrupt recovery, Page 5/6 integration, Copilot compact context/claims, and 8-scenario synthetic quality benchmark.
- `docs/reports/PAGE_4_ACTION_RECOMMENDATIONS_V2.md` — Updated with final post-hardening verification record.

---

## 15. Known Limitations & Remaining Honest Boundaries

1. **`VERIFIED_PHYSICAL = 0`**: Zero run-to-failure physical datasets exist; all physical `expected_benefit` and counterfactual calibration remain conditional/unvalidated empirically.
2. **Physical motor actions remain advisory-only**: Operators inspect/execute physically and log `PLANNED` or `OPERATOR_REPORTED`; Page 4 never commands physical relays, ESCs, or PWM outputs.
3. **Simulation `llama3.2:3b` verbosity / limitation phrasing**: Small 3B local model occasionally outputs `"Limitations: None"` on Pages 1–3 simulation prompts; `claims()` reliably catches and replaces those turns with deterministic evidence-grounded text (`2.47–6.44 s`), while Page 4 streamed cleanly (`4.57 s`, `fallback: false`).
4. **Recovery outcomes belong to Page 6 (`#/recovery`)**: Page 4 reads `referenced_recovery_verdict` from `IncidentRegistry` / simulator outcomes and never computes recovery verdicts itself.

---

## 16. Readiness Sign-Off for Page 5 (`#/tests` — Diagnostic Investigation)

Page 4 (`#/interventions`) is **hardened, verified, and accepted** as the authoritative decision-intelligence layer:

- `page5-investigation-evidence-v1` payloads cleanly separate `supporting_observations`, `contradicting_observations`, `missing_evidence`, `previous_intervention_ids`, and `suspected_only: True` cues ready for Page 5 consumption.
- All Pages 1–4 regression checks, builds, host firmware tests, live Ollama benchmarks, and recording integrity audits pass with zero regressions.
