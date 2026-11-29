# TORQVA V2.0 — Page 5: Diagnostic Investigation (`#/tests`) | Final Scientific Hardening & Acceptance Report

## 1. Actual Defects Discovered During Hardening Audit
1. **Unvalidated simulation calibration flag**: Runtime `_sim_bayesian_snapshot()` in [`investigation.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/investigation.py) previously emitted `probability_calibrated: True` even when `HypothesisModel` ran with default uncalibrated `temp=1.0` and zero runtime disjoint validation split.
2. **Closed physical sessions excluded from historical similarity**: `_session_id("PHYSICAL")` previously returned `sess[0]["id"]` from `diag.sessions("PHYSICAL")` when idle, causing historical similarity (`if sid == ref_cur_sess: continue`) to skip the first recorded historical session (`true_match_rank1: False` initially).
3. **Hardware-incompatible case outranking true match**: Historical similarity previously sorted by `similarity_score` before `hardware_compatible` and `non_discriminative_only`, allowing an `OTHER-RIG` record (`0.742`) or nominal baseline to rank above a weaker-matched same-device record; additionally, `non_discriminative_only` lacked nominal baseline residual projection against `HEALTHY_NOMINAL`.
4. **Mutable Page 6 handover reads**: `page6_handover()` previously rebuilt live state dynamically on every call without storing frozen revision-isolated `handover_snapshots` or emitting `hypothesis_version`, `device_id`, `session_id`, `confirmation_provenance`, `missing_evidence`, `recovery_criteria`, or `model_applicability.eligible_learning_evidence`.
5. **Single-label evaluation penalty on multi-concurrent faults & duplicate observation risk**: Coexisting faults lacked a `concurrent_fault_analysis` multi-label structure, and duplicate operator observation notes or derived forecasts inside the same sensor group needed strict `(evidence_group, signal, relation)` + observation-category deduplication caps.
6. **Copilot offline stall & Vitest CPU contention**: Page 5 disconnected physical queries spent ~15.3 s streaming through `llama3.2:3b`, and unconstrained Vitest parallelism hit `5000ms` test timeouts in `torqva_app.test.jsx` during concurrent heavy builds.

## 2. Actual Corrections Implemented
- Checked `getattr(hm, "calibrated_on_disjoint_val", False)` in `_sim_bayesian_snapshot()`: live simulator posteriors now honestly report `probability_calibrated: False`, `calibrated_probability: None`, `probability_scope: "SIMULATION_SYNTHETIC_MODEL_DEPENDENT"`, and `synthetic_posterior` (labeled `Sim est ... (uncalib)` in UI).
- Fixed `_session_id("PHYSICAL")` to inspect `svc.recorder.get_status()` only while an active recording runs (`"physical-live"` otherwise), added `10.0s` `_last_similar_cache`, separated `CONTEXT_CHANNELS` vs `DISCRIMINATIVE_CHANNELS` residual direction around `HEALTHY_NOMINAL`, and prioritized `(not verified_physical, not hardware_compatible, non_discriminative_only, -similarity_score)`.
- Added persisted frozen `handover_snapshots` in `_ModeInvStore` (`HO-{MODE}-{seq}`), `GET /investigation/handover?intervention_id=...&snapshot_id=...` lookup in [`diagnostics_routes.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/api/diagnostics_routes.py), `hypothesis_version`, `recovery_criteria`, `snapshot_digest`, and `recovery_verdict_computed: False`.
- Added strict `(evidence_group, signal, relation)` and per-category `operator_observation` deduplication plus derived/stale/predicted weight caps in `_build_hypotheses()`, and structured `concurrent_fault_analysis` multi-label output.
- Added `page == "tests"` disconnected `deterministic_offline_authoritative` fast-path + compact context slicing in [`copilot.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/copilot.py), synchronized external matrix/card selections onto `FaultKnowledgeGraph` in [`DiagnosticInvestigationPage.jsx`](file:///c:/Users/vishu/Downloads/Torqva/frontend/src/pages/investigation/DiagnosticInvestigationPage.jsx), and added `"test:low"` (`--poolOptions.threads.minThreads=1 --poolOptions.threads.maxThreads=2`) to [`package.json`](file:///c:/Users/vishu/Downloads/Torqva/frontend/package.json).

## 3. Architecture & Duplication Audit
- **Authoritative Owner**: [`InvestigationEngine`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/investigation.py) (`ENGINE_VERSION = "page5-inv-v2"`) owns Page 5 root-cause state per mode (`PHYSICAL` / `SIMULATION`), attached to [`DiagnosticsService.investigation`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/diagnostics.py).
- **Reused Infrastructure**: Zero duplicate detectors, forecasters, or rankers — consumes Page 1 measurements/registry/sessions, Page 2 anomaly/correlation states, Page 3 forecast applicability, Page 4 `page5-investigation-evidence-v1` context, and simulation [`hypotheses.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/analysis/hypotheses.py) / [`workbench.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/analysis/workbench.py) helpers. Existing simulation tracing in [`analysis/investigation.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/analysis/investigation.py) remains intact.

## 4. Multi-Label Root-Cause Evaluation (12 Scenarios)
Measured post-final-edit across 12 synthetic physical scenarios (9 single-class/offline/healthy + 3 concurrent multi-fault combinations: `multi_concurrent`, `drag_plus_thermal`, `rpm_plus_voltage`):

| Metric | Measured Result |
|---|---:|
| Total Scenarios Evaluated (Synthetic Physical Benchmark) | `12` |
| Multi-Label Precision / Recall / F1 | `0.7200` / `1.0000` / `0.8372` |
| Exact-Match Ratio | `0.7500` (`9/12`; extra coexisting suspected causes retained conservatively on 3 multi-fault cases) |
| Top-1 in Ground Truth / Top-3 Inclusion | `12/12` / `12/12` |
| Unsupported Hypothesis Rate (`FP / Pred`) | `0.2800` (conservative coexisting candidates; **no false fault on normal/offline**) |
| Unsupported Auto-Confirmation Rate | `0.0000` (`0/12`) |
| Abstention Accuracy (`offline`, `normal`) | `2/2` (`100%`) |
| Mean / Max Refresh Latency | `84.76 ms` / `188.72 ms` |

*Note*: Synthetic test scenarios evaluate algorithmic behavior cleanly; they do not represent physical motor root-cause accuracy (`0` verified physical failure recordings exist).

## 5. Evidence Dependency Verification
- `SUPPORT_GROUP_WEIGHTS` sum = `1.86` across 10 independent groups (`electrical_bus`, `electrical_demand`, `mechanical_speed`, `thermal_state`, `vibration_motion`, `sensor_health`, `temporal_sequence`, `operator_observation`, `historical_precedent`, `simulation_bayes`).
- Derived power (`V × I`) shares `electrical_demand` with raw `current`; heating rate shares `thermal_state`; Page 4 recommendations contribute `0` weight; `PREDICTED` items are capped (`<= 0.32`–`0.40`); `STALE`/`ESTIMATED` items are capped (`<= 0.60`); duplicate `(evidence_group, signal, relation)` items are skipped.
- Verified on `mech_drag`: initial support `0.7725` -> first `visual_inspection` note `0.7615` -> second duplicate-category note `0.7615` (`dup_inflation: 0.0`).

## 6. Bayesian Calibration Results & Limitations
Evaluated [`HypothesisModel`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/analysis/hypotheses.py) using disjoint splits from [`evaluation.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/analysis/evaluation.py) (training at learned speeds `(900, 1200, 1500, 1800, 2100)` with `294`–`320` windows/class; disjoint validation `N_val = 144`; held-out test `N_test = 108` at unseen `TEST_SPEEDS = (1350, 1650, 1950)` and seeds `(301, 302)`):

| Split / Variant | `temp` | Top-1 Acc | Brier | Log Loss | 10-Bin ECE | Reliability (`[0.9, 1.0]`) |
|---|---:|---:|---:|---:|---:|---|
| Uncalibrated (`N_test=108`) | `1.0` | `0.9907` | `0.0030` | `0.0461` | `0.0092` | `n=108, conf=0.9999, acc=0.9907` |
| Disjoint-Calibrated (`N_test=108`, `T*=1.0`) | `1.0` | `0.9907` | `0.0030` | `0.0461` | `0.0092` | `n=108, conf=0.9999, acc=0.9907` |
| Skewed Prior (`3x` `overload`, `N_test=108`) | `1.0` | `0.9907` | `0.0030` | `0.0461` | `0.0092` | `n=108, conf=0.9999, acc=0.9907` |

- **Critical Limitation**: Live `SimulationService` sessions do NOT run disjoint temperature calibration on `o.hm`, and synthetic simulator separability relies on conditional-independence Gaussian likelihoods that never generalize to real hardware. Accordingly:
  - Runtime uncalibrated simulation emits `probability_calibrated: False`, `probability_scope: "SIMULATION_SYNTHETIC_MODEL_DEPENDENT"`, and `calibrated_probability: None`.
  - Physical mode strictly preserves `probability_calibrated: False`, `calibrated_probability: None`, and `probability_scope: "UNAVAILABLE_USE_QUALITATIVE"`.

## 7. Historical Similarity Evaluation
Evaluated against matching, nominal-healthy, wrong-hardware (`OTHER-RIG`), insufficient-overlap (`<3` features), wrong-mode (`SIMULATION`), and future-timestamp (`now + 900s`) test cases:
- **True Match (`20261129_100001_physical`)**: Rank `#1`, score `0.983` (`true_match_rank1: True`), search latency `27.04 ms`.
- **Healthy Nominal Baseline (`20261129_100002_physical`)**: Score `0.167` (`Low` — no false high similarity against active drag fault).
- **Exclusions**: Incompatible-mode (`SIMULATION`), `<3`-overlap, and future-timestamp sessions excluded `100%`; `OTHER-RIG` hardware mismatch flagged and demoted below compatible matches.

## 8. Hypothesis Revision & Persistence
- Dynamic synthesis tracks `SUSPECTED`, `SUPPORTED`, `STRONGLY_SUPPORTED`, `CONTRADICTED`, `CONFIRMED`, `UNRESOLVED`, `INSUFFICIENT_EVIDENCE`, and superseded deltas across `revisions` (`REV-{MODE}-{seq}`) and `initVsCur`.
- Corrupt JSON stores automatically quarantine to `.corrupt` without blocking startup; idempotency keys deduplicate retried observation requests; backend reloads restore sequences, revisions, and frozen handover snapshots cleanly.

## 9. Confirmation Provenance
- Selecting a hypothesis never confirms it (`SELECT` only updates view focus).
- `POST /investigation/hypotheses/{hid}/confirm` enforces `len(verification_source) >= 3` and `len(evidence_ref) >= 3` (`HTTP 400` / `InvestigationError` otherwise) and records `provenance: "HUMAN_CONFIRMED"`.
- Operator observations preserve `provenance: "OPERATOR_REPORTED"` and explicitly warn when no physical sensor exists (e.g., bench hardware has no microphone). Disconnecting telemetry never clears or confirms a motor fault.

## 10. Page 4 Integration Verification (`page5-investigation-evidence-v1`)
- Consumes Page 4's `investigation_context` (`suspected_only: True`, incident ID, anomaly/warning IDs, selected recommendation supporting/contradicting/missing items) and provides read-only `page5_leading_hypothesis` inside [`recommendation.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/recommendation.py) with zero circular evaluation loops.

## 11. Page 6 Investigation Handover Verification (`page6-investigation-outcome-v1`)
- Frozen immutable handover snapshots (`snapshot_id: HO-{MODE}-{seq}`, `snapshot_digest`) include `contract_version`, `mode`, `investigation_id`, `hypothesis_id`, `hypothesis_version`, `incident_id`, `device_id`, `session_id`, `hypothesis_status`, `confirmation_provenance`, `confirmation_record`, `supporting_evidence`, `contradicting_evidence`, `missing_evidence`, `applicable_reference`, `related_intervention_ids`, `expected_evidence_changes`, `recovery_criteria`, `model_applicability`, `remaining_uncertainty`, `verification_required: True`, `recovery_verdict_computed: False`, and `frozen_at`.
- Verified via automated test (`test_similarity_rejects_nominal_setpoint_illusion_and_handover_freezes`): later confirmation or revision updates active hypotheses without altering earlier frozen handover snapshots across disk reloads; `eligible_learning_evidence` stays `False` for unconfirmed diagnoses and all `PHYSICAL` records.

## 12. Simulation Experiment Verification
- `run_simulation_experiment()` (`T1` / `T3` / `T4` / adaptive patterns) executes strictly on an isolated copy of `SimulationService` / simulator state, preserves `orch.now`, handles `INCONCLUSIVE` outcomes cleanly, and propagates results into hypothesis revisions via `force=True` evaluation.

## 13. Physical Transport Isolation
- Verified via runtime `TestClient` and [`FakeBridge`](file:///c:/Users/vishu/Downloads/Torqva/backend/tests/test_torqva_investigation_engine.py) write-trap tests (`svc.bridge.writes == 0`): all `GET`/`POST` investigation routes, observations, similarity searches, and `PHYSICAL` experiment refusals perform `0` device writes; active experiments remain disabled in `PHYSICAL` mode while manual safety/direct controls remain unaffected.

## 14. Sensor Fallback & Automatic Restoration Tests
- Tested single-channel (`rpm`, `housing`, `current`/`voltage`) and multi-channel dropouts, stale flags, offline disconnect, and channel recovery: missing channels emit `NEUTRAL` / `Missing (neutral)` notes (never contradicting evidence), unaffected checks remain active, and valid channel return clears `missing_signals` and restores methods automatically.

## 15. Copilot (`llama3.2:3b`) Optimization & Grounding Results
Measured post-final-edit across 12 distinct `page="tests"` queries against live local Ollama `llama3.2:3b`:
- **Disconnected Physical Fast-Path (`phys_disconnected`)**: `48.2 ms` (`fast_path: "deterministic_offline_authoritative"`, `fallback: false`, `validation.ok: true`, `ctx_bytes: 2588`) — down from `15,311 ms` pre-hardening (`~317×` faster!).
- **Deterministic Offline Fallback (`use_model=False`)**: `94.89 ms` (under warm run load; `32.08 ms` isolated; `validation.ok: true`).
- **Warm Live `llama3.2:3b` (`SIMULATION`, 11 reasoning/graph/edge/matrix/experiment questions)**:
  - Context size: `2,893–3,069 B`; TTFT `875.2–2,963.5 ms`; full response `4.60–26.69 s`.
  - Number grounding: `12/12` zero unsupported numbers (`unsupported_nums: []` everywhere).
  - Claim guard: `9/11` warm LLM queries passed directly (`contradicting_ev`, `missing_sensor`, `competing_causes`, `bayesian_limits`, `historical_sim`, `graph_node`, `matrix_cell`, `revision_hist`, `sim_experiment`); `2/11` (`leading_hyp`, `graph_edge`) triggered `"simulation described as having no limitations"` in `claims()` and cleanly substituted the grounded deterministic fallback (`0` unvalidated answers exposed).

## 16. Knowledge Graph & Visualization Refinements
- Added `useEffect` selection sync inside `FaultKnowledgeGraph` so Hypothesis Card and Evidence Matrix row clicks clear stale node/edge locks and re-focus connected subgraphs automatically.
- Retained pan, zoom (`+/-`), reset, fullscreen, Accessible Table toggle, SVG/JSON/CSV exports, node/edge inspection, category filters, node search, ColorBrewer PuOr `[-1, +1]` matrix, multi-label coexisting domain summary banner, Light/Dark theme parity, and reduced-motion rules.
- [`page5-visual-review.mjs`](file:///c:/Users/vishu/Downloads/Torqva/frontend/e2e/page5-visual-review.mjs) passed all `16` screenshots across `1280×720`–`2560×1440`, Light/Dark, active-fault, interactive graph/matrix, Engineer mode, Copilot drawer, and `physical-disconnected` (`overflow: 0`, `outside: []`, `hasLayerId: false`, `errors: []`).

## 17. Frontend Resource & Test Sequence Optimization
- Added `"test:low": "vitest run --poolOptions.threads.minThreads=1 --poolOptions.threads.maxThreads=2"` to [`package.json`](file:///c:/Users/vishu/Downloads/Torqva/frontend/package.json).
- Recommended repeatable verification sequence on this development laptop (run sequentially to prevent CPU starvation):
  1. `pytest backend/tests/test_torqva_investigation_engine.py -q`
  2. `npm --prefix frontend run test:low`
  3. `npm --prefix frontend run build`
  4. `node scripts/test/check-layer-ids.mjs`
  5. `pytest backend/tests -q`
  6. `pio test -d firmware -e native`

## 18. Actual Final Verification Test Counts (Post-Final-Edit)
- **Page 5 Backend Suite (`pytest backend/tests/test_torqva_investigation_engine.py -q`)**: `12 passed` in `13.44s`.
- **Full Backend Suite (`pytest backend/tests -q`)**: `979 passed` in `314.90s (0:05:14)` — `0` failed, `0` skipped.
- **Full Frontend Suite (`npm --prefix frontend run test:low`)**: `37` files passed, `368 passed` in `73.94s` — `0` failed, `0` skipped.
- **Layer-ID Check (`node scripts/test/check-layer-ids.mjs`)**: `ok: no layer id left in backend prose`.
- **Native Firmware Suite (`pio test -d firmware -e native`)**: `185 test cases: 185 succeeded` in `12.256s` (`test_core`, `test_device`, `test_line_out`, `test_link_classify`, `test_ota`, `test_wifi`).

## 19. Production Build Status
- `npm --prefix frontend run build` succeeded in `11.36s` (`2766` modules transformed; [`DiagnosticInvestigationPage-D5fOB3Iz.js`](file:///c:/Users/vishu/Downloads/Torqva/frontend/src/pages/investigation/DiagnosticInvestigationPage.jsx) chunk `42.87 kB` / gzip `12.87 kB`).

## 20. Recording Integrity
- Read-only SHA-256 verification against [`recording_manifest.json`](file:///c:/Users/vishu/Downloads/Torqva/backend/data/recording_manifest.json): `verified_sessions: 271`, `mismatches: []`, counts `{VERIFIED_PHYSICAL: 0, PHYSICAL_UNVERIFIED: 59, TEST_GENERATED_PHYSICAL: 105, SIMULATION: 64, DEVELOPMENT_RUN: 13, UNKNOWN: 30}`.

## 21. Remaining Honest Limitations
- Zero verified physical failure recordings exist (`VERIFIED_PHYSICAL: 0`); physical hypotheses remain qualitative evidence-group indices with `calibrated_probability: null`.
- Live `SimulationService` runs uncalibrated Gaussian posteriors (`calibrated_on_disjoint_val: False`), marked `SIMULATION_SYNTHETIC_MODEL_DEPENDENT` and `Sim est ... (uncalib)` until explicit held-out calibration runs.
- Bench rig lacks a physical shaft torque transducer and microphone; mechanical torque drag and sound observations remain `OPERATOR_REPORTED`.
- Local multi-port Playwright tests (`5180` -> `8012`) log WebSocket `403` console messages outside default origin rules while REST + UI pass cleanly.

## 22. Final Acceptance Criteria Matrix

| Requirement | Verified Status | Evidence |
|---|---|---|
| Single authoritative Page 5 engine & mode isolation | PASS | `InvestigationEngine` + `DIAG` wiring (`979` backend tests) |
| Multi-label concurrent fault reasoning | PASS | `concurrent_fault_analysis`, F1 `0.8372`, Recall `1.0` (`12` scenarios) |
| Evidence dependency deduplication & provenance caps | PASS | `dup_inflation: 0.0`, `PREDICTED`/`STALE` capped, `POWER` grouped |
| Honest Bayesian calibration boundaries | PASS | Disjoint split (`N_val=144, N_test=108`), physical `null` preserved |
| Discriminative historical similarity & leakage guards | PASS | True match `#1` (`0.983`), healthy `0.167`, future/wrong-mode excluded |
| Frozen revision-safe Page 6 handover persistence | PASS | `HO-{MODE}-{seq}` JSON snapshots survive reload & later revisions |
| Simulator-copy experiments & 0 physical writes | PASS | `svc.bridge.writes == 0`, live `orch.now` unchanged |
| Copilot fast-path & claim validation | PASS | Offline `48.2 ms`, `0` unsupported numbers across `12/12` queries |
| Visual UI/UX across Light/Dark & 5 viewports | PASS | `16` Playwright PNGs (`overflow: 0`, `errors: []`) |
| Full backend, frontend, firmware & recording checks | PASS | `979` / `368` / `185` / `271` digests intact |

## 23. Page 6 Readiness
Page 5 cleanly exposes frozen [`page6-investigation-outcome-v1`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/investigation.py) handover snapshots (`GET /investigation/handover`) compatible with Page 4's `page6-intervention-contract-v1`, without computing recovery verdicts prematurely or mutating historical evidence.
