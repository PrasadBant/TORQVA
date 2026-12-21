# Phase 2, Agent 3: audit of the applied intelligence modules (Stage 1, read-only)

Date of reading: 2026-12-21. Scope: investigation, recommendation, recovery, continuous intelligence, performance evaluation and the Copilot evidence path.
No source file was edited, no server was started, no port was opened, nothing was committed. Every number below cites a file; a number with no source says NOT MEASURED.

Method note: the code graph was consulted for orientation (`GRAPH_REPORT.md` community names), and every claim below was confirmed by opening the cited file.

## 0. Corrections to the brief (read first)

1. **"None of investigation, recommendation, recovery or continuous intelligence has a quantitative benchmark yet" is not accurate.** Page 8 already has frozen, seeded, scripted-telemetry suites for each of them
   (`backend/torqva/intelligence/bench_suites.py`: `suite_recommendation`, `suite_investigation`, `suite_recovery`, `suite_learning`, `suite_reference_ablation`) with recorded results in
   `docs/reports/TORQVA_V2_FINAL_SOFTWARE_ACCEPTANCE.md` (run BM-0001, seed 20260101). What is true is narrower and matters more: **none of them is exercised through the simulation engine**
   (`simulation/experiments.py`), none has matched virtual experiments with simulator ground truth, and **all of the Page 4/5/6 suites run the engines in PHYSICAL mode on a fake bridge** (section 6, item 1).
   The designs in section 7 are therefore additions, not replacements. The existing numbers are the baseline to beat.
2. The Engineering Lab already scores part of the simulation pipeline (`analysis/sim_evaluation.py`), but only the *pipeline* models C1/C2/hypothesis, not the `intelligence/*` workspace engines (section 2.5).
3. `docs/reports/ai-intelligence-v2/` existed but was empty when this file was written.

## 1. Existing quantitative evidence (all synthetic, none physical)

| Module | Evidence | Source |
|---|---|---|
| Page 5 investigation, 12 unseen scripted scenarios | precision 0.55, recall 1.00, F1 0.71, exact match 6/12, abstains correctly on healthy 0 of 3, unsupported confirmations 0. Earlier development set: precision 0.72, recall 1.00, F1 0.8372, exact 0.75 (historical, "not comparable") | `TORQVA_V2_FINAL_SOFTWARE_ACCEPTANCE.md` line 40; `bench_suites.py:40` |
| Page 4 recommendation, 6 scripted scenarios | expected option in top 3: 4/4; irrelevant option in top 3: 2/6 scenarios; duplicate options 7/29 (24 %); 0 unlabelled benefit claims | same report, line 39 |
| Page 6 recovery, 13 unseen scripted scenarios | accuracy 12/13; false recovery 1/11; missed recovery 0/2; abstention when required 6/6; V3 (current 3.0 to 2.1 A, no healthy reference) called RECOVERED | same report, line 41 |
| Page 7 learning | 11/11 integrity checks on fixtures; final independent evaluation on 4 unseen recordings false-alarm 48/1200 = 4.0 % (above the 3 % policy), synthetic sensitivity 0.95, sample sufficiency "insufficient"; promotion holdout is not an untouched final set | same report, line 42 |
| Reference ablation, 5 scenarios x 3 arms | all arms detected 3/3 faults; registry reference raised 1 false alarm at an unfamiliar speed; "no detection advantage demonstrated" | same report, line 43 |
| Sim pipeline models on the 200-experiment dataset | engine-fitted window F1 0.595, precision 0.547, recall 0.653; event recall 16/35 (Wilson 0.305 to 0.618); classification 11/30; recovery 2 of 7 returned to normal; detection latency median 7 s, p90 97 s (n = 16) | `docs/reports/simulation-engine-v2/AI_BASELINE.md` lines 26 to 40 |
| Simulator speed (plant only) | 600 virtual s in 1.4 to 2.0 s (acceleration 301x to 424x), batch of 8 scenarios 335x sequential, 544x with 2 processes | `docs/reports/simulation-engine-v2/evidence/phase2_benchmark_engine_physics-2.1.0.json` |
| Backend call latency | in-process p50/p95 (ms): recovery 4.1/6.0, continuous state 7.2/9.6, overview 14/24; Page 8 suite runtimes: recovery 45 s, ablation 80 s, soak 40 s | acceptance report "Performance" section |

The weakest links in that table are what a V2 must be judged against: Page 5 precision 0.55 (false hypotheses on healthy operating changes), Page 4 duplicates 24 % and irrelevant top-3 in 2 of 6, Page 6 one false recovery, Page 7 false-alarm 4.0 %.

## 2. Module-by-module audit

Legend for the modes column: P = PHYSICAL, S = SIMULATION. "Partition" is where state is kept apart.

### 2.1 Investigation and information gain

There are **two investigation implementations and the information-gain algorithm lives in neither of the two files the brief names for it**:

* `analysis/diagnostics.py` (`DiagnosticModel`, C4) owns expected information gain. `analysis/workbench.py` (`plan`, `_test_options`, `sufficiency`, `run_adaptive`, `run_sequence`) and `incident_pipeline/gate.py` consume it.
* `intelligence/investigation.py` (`InvestigationEngine`, Page 5, 2817 lines) owns the workspace: hypothesis synthesis, evidence matrix, history, observations, Page 4 and Page 6 handovers. **It computes no information gain.**
  In SIMULATION it asks `workbench.plan` (line 1889) and copies the number into its discrimination plan; in PHYSICAL `expected_info_gain_nats` is hard-coded `None` (lines 1877, 1885, 1911).
* `analysis/investigation.py` is **not an investigation algorithm**: it is the evidence-to-action trace and Decision Receipts (SHA-256 digest of a snapshot, lifecycle states) for the simulation incident loop. The name collides with the workspace engine; the two share no code.

| Item | Detail |
|---|---|
| Algorithm: information gain (C4) | `DiagnosticModel.expected_info_gain(post, test, n_mc=200, seed=0)`: for each hypothesis h with p(h) >= 1e-4, 200 Monte Carlo outcomes drawn from the learned Gaussian signature N(mu_h, var_h) of the test; gain = p(h) * (H(prior) - H(posterior after Bayes update)), averaged. `best_test` subtracts a hard-coded cost {T1 0.02, T3 0.10, T4 0.08} nats. Gate runs a test only if gain >= `min_info_gain_nats` = 0.15 (`incident_pipeline/gate.py:19`), subject to prerequisites (signature learned, not already run, motor driven, signals present, >= 80 % valid windows). |
| Algorithm: posterior (C3) | `analysis/hypotheses.py`: class-conditional Gaussians over the signed z-vector from C1, temperature scaling, effective-sample cap, flags `ood`, `conflict`, `uncorroborated`; label `confident` needs p >= 0.7 and margin >= 0.3. |
| Algorithm: workspace (Page 5) | Layers A to F: rule synthesis across 16 categories, evidence grouping (voltage/current/power never triple counted), SIMULATION-only Bayes snapshot read from `orch.post`, temporal precedence cues, similar-case search (min feature overlap 3), status machine SUSPECTED..CONFIRMED. Support score = weighted group average with hand-set `SUPPORT_GROUP_WEIGHTS` (`investigation.py:77`: electrical 0.22, speed 0.24, thermal 0.22, vibration 0.16, sensor health 0.24, temporal 0.10, operator 0.18, history 0.08, sim_bayes 0.20), then `_qualitative_band` cut-offs 0.72 / 0.50 / 0.28 / 0.45 / 0.55. |
| Inputs | PHYSICAL: Page 1 measurements, Page 2 anomalies, Page 3 forecast applicability, Page 4 handover `page5-investigation-evidence-v1`, operator observations. SIMULATION adds the live orchestrator `o.post`, `o.hm`, `o.dm`. |
| Outputs | Ranked hypotheses with status and qualitative band (PHYSICAL has `probability_calibrated: False` and no probabilities), discrimination plan (up to 4 items), `page6-investigation-outcome-v1` handover. C4: posterior, entropy, recommended test, gain in nats. |
| Parameters and origin | Support weights, band cut-offs and the 16-category rules are hand-set; no document derives them. C4 signatures are learned: severities (0.4, 0.7, 0.9) x seeds (1, 2, 3) x 3 tests x 6 hypotheses = 162 `MotorSim` runs at setpoint 1800 (`analysis/diagnostics.py:100`), OOD threshold = worst training log-likelihood minus 6 nats. |
| Learns from | C4/C3: simulation only, fitted on the `compat_24v` research engine; for the live `bench_12v` engine the hypotheses are "transferred in z-space" (`service.py:202`, `service.py:210`). PHYSICAL: nothing learned ("Zero verified physical failure cases exist on disk"). |
| Assumptions | Test outcome noise is Gaussian with the learned variance; hypotheses are mutually exclusive and exhaustive over six faults (a concurrent fault is not representable in C3); expected gain is computed under the model's own signatures, so it is a model-consistent expectation, not an outcome-validated one. |
| Cost | `_test_options` calls `expected_info_gain` once per eligible test: at most 3 tests x 6 hypotheses x 200 draws x one 6-way Bayes update. Wall time NOT MEASURED. Fitting `DiagnosticModel.learn` is 162 plant runs of 60 to 200 virtual s: NOT MEASURED, and the live set is built "once per process, slow: minutes" (`sim_evaluation.py:357`). |
| Existing quality evidence | Page 5 numbers in section 1. A "Generalization check (fresh seeds)" with `n_c4_sessions` exists in the c2c4 study file shown by `simulation/evaluation.jsx`; its values were not read here (NOT VERIFIED). No test of "does the chosen test reduce entropy more than a fixed order" was found. |
| Limitations | Precision 0.55 (false hypotheses on healthy operating changes, symptom-level hypotheses counted as false positives); 24 V-fitted signatures used on a 12 V engine; gain model never checked against realised gain; only SIMULATION has any probability; the PHYSICAL discrimination plan has no quantitative gain. |
| Runtime consumers | P: `/investigation/*` routes (`diagnostics_routes.py:611` to `:694`), frontend `pages/investigation/DiagnosticInvestigationPage.jsx`, handover to Page 6, Copilot page "tests", `DiagnosticsService` overview. S: the same plus `workbench.plan/run_adaptive/run_sequence`, `analysis/workflow.py`, simulation pages `simulation/tests.jsx`, `adaptive.jsx`, the incident gate (`incident_pipeline/gate.py` picks tests by gain during the live simulated incident loop). |
| Partition | One engine instance, two `_ModeInvStore` objects keyed PHYSICAL / SIMULATION in `backend/data/diagnostic_investigations.json` (single file, `modes` map; env `TORQVA_INVESTIGATIONS_FILE`). Ids carry the mode (`HYP-PHY-`, `HYP-SIM-`). |

### 2.2 Recommendation ranking

| Item | Detail |
|---|---|
| Algorithm | `RecommendationEngine._build_candidates` synthesises up to 7 categories of option from current evidence; `_rank_candidates` is a two-stage rule: applicability check, then normalised weighted score `sum(w*s)/sum(w)` over the non-`None` dimensions plus a tier adjustment clamped to [0, 0.99]; ties within `TIE_EPS` = 0.035 are reported as comparable; de-duplicated by option key. |
| Weights | `RANK_WEIGHTS` (`recommendation.py:109`): evidence_relevance 0.28, expected_improvement 0.20, forecast_reliability 0.14, data_quality 0.14, practical_feasibility 0.12, historical_support 0.12. Tier bonuses: +0.04 supported inspection, +0.03 evidence collection or maintenance, +0.01 sim-only action, -0.04 conditional hypothetical when calibration is insufficient, -0.10 physical execution not validated, -0.12 insufficient supporting evidence. |
| Where the weights came from | Nowhere derived. `docs/reports/PAGE_4_ACTION_RECOMMENDATIONS_V2.md` section 4 states them as "authoritative" and shows a robustness check only: +/-20 % single-weight perturbations kept the top option inside `{top} | comparable` over 36 probes in 3 regimes. That tests stability, not correctness. |
| The dimension scores themselves | The per-option dimension values are **literal constants chosen by the author**, e.g. `evidence_relevance: 0.92`, `0.72`, `0.90 if ... else 0.78`, `practical_feasibility 0.95 / 0.86 / 0.72` (`recommendation.py:833` to `:1700`). Only `forecast_reliability`, `data_quality` and `historical_support` are computed from data. The ranking is therefore a hand-written priority table expressed as arithmetic. |
| Inputs | Page 1 measurements, Page 2 anomalies and open incidents, Page 3 what-if (`run_what_if(scenario_type="reduce_demand")`, cached with a drift check of 150 rpm / 2 C), Page 5 hypotheses (`suspected_only`), previous interventions. SIMULATION also reads orchestrator records (`_sim_workbench_context`: gate verdict, pending approval, `post.top`, commands, outcomes). |
| Outputs | Ranked options with `ranking_score` (a "decision priority index", explicitly not a probability of recovery), breakdown, `expected_benefit` (hypothetical, labelled calibrated or not), applicability tier, command preview; intervention records with execution states; `page6-intervention-contract-v1` handover. |
| Learns from | Nothing. `historical_support` counts verified comparable interventions (0 in PHYSICAL, so excluded rather than zero). |
| Assumptions | Evidence relevance and feasibility are known a priori; the what-if forecast is a fair proxy for effect; reduce-speed is the modelled corrective action. |
| Cost | Pure Python, one pass over about 15 candidates plus the cached what-if. Per-call time NOT MEASURED. |
| Quality evidence | Section 1; plus `test_multi_scenario_sensitivity_and_page6_state_rules` (36 probes, 0 brittle flips). |
| Limitations | Duplicates 24 %, irrelevant option in top 3 in 2 of 6; the **expected effect of the top option is never compared with an alternative or with no action** in any run; the what-if is model-predicted, not observed; inspection and maintenance options have no plant counterpart, so their benefit can only ever be "unverified hypothesis"; the simulation can only act through `apply_simulation_action`. |
| Second command path | `RecommendationEngine.apply_simulation_action` (`recommendation.py:2782`) writes simulator controls directly (`svc.apply_controls`, `sim.set_setpoint`, `dev._mode = ...`) and does **not** go through the incident pipeline's dispatcher and Safety Supervisor (`incident_pipeline/dispatch.py`, `supervisor.py`). SIMULATION only; it is a parallel actuation path. |
| Runtime consumers | P and S: `/recommendations/*` routes (`diagnostics_routes.py:482` to `:605`), `pages/interventions/ActionRecommendationsPage.jsx`, Page 6 handover, Page 7 evidence, Copilot "interventions". The simulation counterpart on the analysis side is the C2 ranking (`c2_ranking` log entries) and `simulation/intervene.jsx`, `counterfactual.jsx`. |
| Partition | `backend/data/action_recommendations.json`, `modes` map, ids `REC-PHY-` / `REC-SIM-`. |

### 2.3 Recovery verification

Two implementations again:

* `analysis/recovery.py` (C5, 101 lines): `assess(cmd, post_ack, det, tt, now, ...)`. Declares RECOVERED only when (a) the command was COMPLETED or ACCEPTED and acked, (b) at least `min_fresh_samples` = 60 valid windows spanning >= 30 s after ack + settle (10 s electrical/vibration, 120 s thermal), no gap > 3 s, (c) >= 90 % of fresh windows have score/threshold <= 1, and (d) the trend slope is <= 0.5 threshold-fractions per minute. After STOP it never declares recovery (motor off means "not verifiable"; a motor still turning at > 50 rpm means human inspection). Second unresolved verdict escalates to HUMAN_INSPECTION_REQUIRED.
* `intelligence/recovery.py` (`RecoveryVerificationEngine`, 2907 lines): before/after windows, operating-condition comparability classes, three-way healthy-reference gap, fault-specific criteria, autocorrelation-aware stability, immediate/sustained/long-term progress, recurrence, 14 verdicts. Provisional policy constants in `WINDOW_POLICY` (settle 0/8/10 s, sustained minima 15 to 45 s, 120 s empirical target, demand shift 15 pp or 20 %, voltage shift 2.5 V) and `PRACTICAL_TOLERANCES` (rpm 45, current 0.25 A, voltage 0.6 V, housing 1.5 C). It reads the C5 outcome as one input (`c5_outcome`, `SIMULATION_C5_PREDICTION_CHECK`) in SIMULATION; it does not import `analysis.recovery`.
* `edge_ai/evidence.py::recovery_comparison(before, after, after_state, same_regime)`: advisory comparison of the neural acoustic score; `lower` if after < 0.8 x before, `higher` if > 1.2 x, else `similar`; `not_assessable` for stopped motor or unusable input, `not_comparable` if regimes differ. Never promoted to a verdict. Called from `recovery.py:303` and `:833`.

| Item | Detail |
|---|---|
| Inputs | Intervention record (from Page 4 or manual), pre and post windows, healthy reference (three-way), Page 2 anomaly lifecycle incl. `recurring`, Page 5 outcome snapshot, Page 3 prediction for predicted-vs-actual, edge score. |
| Outputs | One of 14 verdicts, criteria with PASSED/FAILED/MONITORING/UNAVAILABLE/INCONCLUSIVE, comparability class, attribution scope, `page7-recovery-learning-evidence-v1` handover with a learning-suitability label. C5: RecoveryAssessment with `observed` kept separate from any prediction. |
| Learns from | Nothing. |
| Assumptions | Anomaly score is a valid proxy for fault presence (C5); the reference band is representative of the current operating bin; settle times (thermal 120 s) are long enough. Thermal settle in the workspace is "provisional" at 10 s with a stated empirical target of 120 s (`WINDOW_POLICY`), which is **not the same number C5 uses (120 s)**: two settle policies for one concept. |
| Cost | Single pass over the recent windows; backend p50/p95 4.1/6.0 ms (acceptance report). |
| Quality evidence | Section 1 (12/13, false recovery 1/11). |
| Limitations | One false recovery on a partial improvement without a reference (V3); `HEALTHY_NOMINAL` at `recovery.py:97` is defined and **never used** (the one in `investigation.py:648` is a separate local; both hard-code 1800 rpm / 1.0 A / 24 V, which is not the 12 V bench engine). Verdict stability (flip count over time) and time-to-verdict are not measured anywhere. |
| Runtime consumers | P and S: `/recovery/*` routes (`diagnostics_routes.py:711` to `:800`), `pages/recovery/RecoveryVerificationPage.jsx`, Page 7 handover, Copilot "recovery". C5 `assess` is called by the simulation orchestrator (`analysis/pipeline.py` `_record_outcome`) and feeds `outcome` records, the sim trace/receipts and the sim `Engineering Lab` "recovery" fraction. |
| Partition | `backend/data/recovery_verifications.json`, `modes` map, ids `REC6-PHY-` / `REC6-SIM-`. Simulation C5 outcomes live in the simulation session store (`shared/store.py` kind `outcome`). |

### 2.4 Continuous intelligence, adaptive learning, drift

Two implementations with **different targets**, one of which has no runtime caller:

* `intelligence/learning_hub.py` (`ContinuousIntelligenceEngine`, Page 7, 2048 lines): evidence qualification, session-grouped dataset registry, PSI drift monitor, bounded training jobs, model registry, champion/challenger, shadow evaluation, knowledge publication. Trainable family: `robust_reference` = per-speed-bin (250 rpm) median/MAD of `current`, `voltage`, `power` from healthy, driven, steady windows. Splits by session (deterministic from session id and seed): fit on train, alarm threshold (target 1 % false alarm per row) on calibration, validation gates activation (false-alarm <= 3 %, synthetic 4-sigma injection sensitivity), holdout used once for the champion/challenger comparison. Policy constants fixed before evaluation (`POLICY`: min 4 sessions, 60 rows, 30 s, 95 % valid, 80 % driven, rpm CV <= 8 %). Drift = PSI of motor current against 8 reference quantile bins of the active model, thresholds 0.10 / 0.25, min 30 rows, conditioned on speed bins seen in training; it "never modifies the model" and never retrains by itself. Activation is manual; rollback restores the previous activation. Page 2 reads the active model through `active_reference(mode)` (`anomaly.py:448`) subject to `reference_applicability` (mode, scope, schema, device, supply regime, speed bin).
* `analysis/learning.py` (C6, 190 lines): `CaseRecord`, `LabelSource` (HUMAN_CONFIRMED 1.0, LAB_GROUND_TRUTH 1.0, SYSTEM 0.3, LLM 0), `LearningRegistry` (train candidate hypothesis signatures from cases of one provenance with shrinkage toward the champion, gate on holdout top-1 / NLL / false-confident rate, promote, rollback). **At runtime only `CaseRecord` and `LabelSource` are imported** (`analysis/pipeline.py:22`); `pipeline._record_outcome` appends a case per RECOVERED/UNRESOLVED outcome and nothing ever calls `LearningRegistry` (callers found: `backend/tests/test_torqva_c6.py` only). The learnable C3 hypothesis model therefore never changes in a running simulation. This is a registry with test coverage and no consumer.
  - Label source in the case record: the system's own diagnosis (`post.top`, weight 0.3) unless `PipelineConfig.use_ground_truth_labels` is True (default False, `pipeline.py:45`), in which case the simulator's true fault is stored as `LAB_GROUND_TRUTH`. That flag is the only place a simulation ground-truth value enters a learning record; it is off by default and labelled.

| Item | Page 7 (`learning_hub.py`) | C6 (`analysis/learning.py`) |
|---|---|---|
| Learns from | recorded session CSVs of the matching mode, qualified by the recording audit manifest; physical learning requires VERIFIED_PHYSICAL (manifest `allowed.physical_learning`) | in-memory CaseRecords of one provenance |
| Output | active reference model consumed by Page 2 | candidate HypothesisModel (never consumed) |
| Cost | qualification 4.5 s first pass, 0.06 s after restart, 49 to 54 ms warm (acceptance report); training time NOT MEASURED | negligible |
| Quality evidence | section 1 (FAR 4.0 %, insufficient sample) | `test_torqva_c6.py` only |
| Limitations | trains on **unconfirmed-healthy** windows ("CANDIDATE_HEALTHY_UNCONFIRMED"); only current, voltage, power; no recency weighting, forgetting control, or contamination test with real abnormal data beyond qualification rules; drift is current-only; the promotion holdout is not an untouched final set | no consumer; self-labelled cases are circular |
| Runtime consumers | P and S: `/continuous/*` routes (`diagnostics_routes.py:810` to `:938`), `pages/learning/ContinuousIntelligencePage.jsx`, Page 2 reference, Page 8 `learning_integrity`, Copilot "learning" | none (sim `/cases` listing route `api/routes.py:326` only reads the stored records) |
| Partition | `backend/data/continuous_intelligence.json` (`modes` map) plus `p7_session_facts.json`; sessions are filtered by `session.json` `mode` (`learning_hub.py:700` to `:760`); model scope `PHYSICAL` vs `SIMULATION_RESEARCH` | simulation session store |

**Live-store anomaly, mechanism found by reading (not by running):** `backend/data/continuous_intelligence.json` PHYSICAL partition holds 20 datasets and 20 models, active model `MDL-PHY-0001`, created by `bench` on 2026-12-06 20:46:47, device `RIG-BENCH`, trained on sessions `abl_0` to `abl_7`, i.e. the Page 8 `reference_ablation` fixture. `benchmark_runs.json` shows run BM-0002 created 20:44:54 the same evening (BM-0003 21:37 on 6 Dec, BM-0004 7 Dec, BM-0005 11 Dec), consistent with the ablation suite (about 80 s) finishing at 20:46.
The cause is `bench_suites.py:510`: `e2 = LH.ContinuousIntelligenceEngine(r.diag, store_path=None, sessions_dir=root)`. The engine's constructor resolves `store_path=None` to `$TORQVA_CONTINUOUS_FILE`, else (when `PYTEST_CURRENT_TEST` is unset) `backend/data/continuous_intelligence.json` (`learning_hub.py:560` to `:585`). The `Rig`'s `_isolated_env` (`bench_harness.py:81`) redirects the store environment variables only while the `Rig` constructs its own `DiagnosticsService`; it has been restored by the time line 510 runs. Under pytest the guard `PYTEST_CURRENT_TEST` hides the problem, so tests pass. **On a live server every Page 8 run that includes `reference_ablation` (it is in the default suite list) writes datasets, models and an activation into the real PHYSICAL partition.** This is an active defect, not a one-off. Not run to confirm (would write `backend/data`).
Consequence for the real rig: Page 2 calls `reference_applicability` on the active reference before using it (`anomaly.py:1285` to `:1292`), and that function returns `DEVICE_MISMATCH` unless the live device id is in the model's `device_ids` (here `RIG-BENCH`), so RIG-1 is not affected today. The other readers of `active_model` / `active_reference` are `benchmark.py:571` (a read-only integrity check) and `bench_suites.py`; no other runtime consumer was found. The leaked entries still make the Page 7 PHYSICAL partition an unreliable record (and the Page 8 `learning_integrity` suite reports on them). `backend/data` is git-ignored.

### 2.5 Performance evaluation

| Item | Detail |
|---|---|
| Engine | `intelligence/benchmark.py` `PerformanceEvaluationEngine` (engine `performance-evaluation-v2`, 14 frozen suites, digest of each suite definition, seeded, append-only runs in `backend/data/benchmark_runs.json`, max 200). Isolated rig `bench_harness.py`: deterministic clock, fake bridge with a write trap, all stores in a temp folder. |
| Metrics | confusion, precision, recall, specificity, F1, FPR, FNR, per-fault recall, detection delay (anomaly vs fixed-threshold baseline); MAE, persistence MAE, skill, interval coverage (forecast); Wilson 95 % interval on every proportion; undefined ratio returns `None` with a reason. |
| Ground truth | the generator's label and onset time (`gen_anomaly_rows` returns `truth`); never the engine's own output. |
| Route | `GET /evaluation/state?mode=` (`diagnostics_routes.py:911`), `POST /evaluation/runs`, `GET /evaluation/runs/{rid}`, cancel, report (json/csv/pdf). One worker at a time (`BUSY` 409). |
| Data it uses | Synthetic rows from its own generator; scripted telemetry through `Rig` for Pages 1/4/5/6; fixture sessions for Page 7; live process latency. |
| Frontend | `pages/evaluation/PerformanceEvaluationPage.jsx` (990 lines; tabs Performance Summary, Method Comparison, Detailed Evaluation, Benchmark History). Mounted for both modes by `pages/physical/evaluation.jsx`; in SIMULATION it also embeds `pages/simulation/evaluation.jsx` (the "Simulation benchmark" tab, fed by `/evaluation/latest` and `/evaluation/c2c4`, committed run files) and `pages/simulation/engineLab.jsx` shows the `sim_evaluation.py` job result. |
| `analysis/sim_evaluation.py` | Two modes, `as_deployed` (live compat_24v-fitted models, unchanged) and `engine_fitted` (same classes re-fitted on the dataset's TRAIN split). Two-phase leakage rule: phase 1 sees telemetry only, `labels.csv` is opened in phase 2; tests assert it. Outputs window P/R/F1/FPR/FNR, event recall, false-alarm episodes per healthy hour, detection latency distribution per fault kind, classification confusion with accuracy-when-confident and abstention, forecast MAE/RMSE/coverage vs persistence, and a "recovery" block that is **the fraction of runs that returned to normal** (a ground-truth statement about the run, not a score of any recovery verifier). Label string "SIMULATION PERFORMANCE - not physical validation". |
| Cost | Page 8 suites: recovery 45 s, ablation 80 s, soak 40 s, local model 43 s, the rest < 15 s. Engineering Lab evaluation: NOT MEASURED here (the AI_BASELINE report records it per job; not read). |
| Limitations | Anomaly and forecast suites run Pages 2/3 only; Pages 4 to 7 run on scripted rows, not on simulator output; mode selector is a label (section 6, item 1); no calibration metric for hypothesis probabilities (only the temperature fit in `sim_evaluation.py:341`); no model-inference latency (the `system_latency` suite times whole page-state calls); the "Simulation benchmark" tab shows committed files, which can be older than the code. |
| Runtime consumers | P and S: Page 8 UI, Page 1 overview summary (`DiagnosticsService.benchmark.summary`), Copilot "evaluation" page context (`copilot_context.headline`), Copilot suites inside Page 8. |
| Partition | Runs carry `mode`; `state(mode)` returns only that mode's runs (a test covers the earlier leak). |

### 2.6 Copilot evidence integration and gold benchmark

* How intelligence results reach the Copilot (`intelligence/copilot.py`, 1520 lines): `build_context(diag, mode, page, include, incident_id, evidence_id, selection)` (line 579). It calls the live engines' `state(mode)` for the current page (`diag.anomaly.state`, `diag.prediction.state`, `diag.recommendation.state`, `diag.investigation.state`, `diag.recovery.state`, learning and evaluation summaries) and **copies only named keys** into the context. The allow-lists are literal tuples, e.g. recommendation `("intervention_id", "recommendation_id", "category", "execution_state", "verification_status", "referenced_recovery_verdict")`; a user selection is filtered through a `keep` tuple; pages `interventions`, `tests`, `recovery`, `learning`, `evaluation` use a compact context (`compact_page`). Mode is checked: an incident of the other mode raises. A recording selection is looked up only in the current mode's recordings.
* Ground-truth check (point 5 of the brief): `grep -n truth copilot*.py` returns nothing, and no allow-list contains `scenario_truth` or `injected_fault`. So the Copilot context cannot carry simulation ground truth, **unless** a future allow-list key is added or a frontend selection sends a `keep`-listed key whose value holds it. NOT VERIFIED at runtime (no server, no live probe).
* `copilot_edge.py` and `edge_ai/evidence.py` add the advisory Edge Neural score; `copilot_facts.py`, `copilot_calc.py`, `copilot_judge.py`, `copilot_router.py` are deterministic facts, arithmetic, a claim validator and routing.
* Gold benchmark state (`docs/eval/copilot/README.md`): `gold_dev.json` 78 questions (tuned against), `gold_heldout.json` 43 questions frozen 2026-12-04 with `items_sha256`, `gold_successors.json` with `dev-v2` (changes d03, d20) and `heldout-v2` (changes h01, h03, h04, h05) from 2026-12-21, neither comparable with the previous version. **The held-out set is no longer independent**: it was read to correct four expectations. The README requires a new held-out set with its own `items_sha256` before any Copilot change is evaluated. Authorship caveat in the README: gold sets were written by the same people and assistant that wrote the Copilot's rules.
* Page 8's `copilot_llm` suite (8 questions, `llama3.2:3b`): raw grounded 6/8, 2 raw answers made an unsupported "normal" claim and were replaced by the deterministic fallback (acceptance report, line 44).

## 2.7 Module-by-module summary

| Module | Algorithm | Learns from | Parameter origin | Quality evidence | P / S consumers | Partition |
|---|---|---|---|---|---|---|
| `intelligence/investigation.py` (Page 5) | rule synthesis over 16 categories, evidence grouping, weighted support score, qualitative bands; S: reads C3 posterior and C4 gain | nothing (P); sim signatures via `orch` (S) | hand-set weights and cut-offs | precision 0.55, recall 1.00 on 12 scripted scenarios | P and S: Page 5 UI, handovers, Copilot | `diagnostic_investigations.json` `modes` map |
| `analysis/diagnostics.py` + `workbench.py` + `gate.py` (C4) | Monte Carlo expected information gain, Bayes update, gate threshold 0.15 nats | sim signatures, 162 `MotorSim` runs on `compat_24v` | fitted; cost table and OOD margin hand-set | none found for gain vs realised gain | S only (live incident loop, adaptive tests) | simulation session store |
| `analysis/investigation.py` | evidence trace and receipts, SHA-256 digest | nothing | none | tests only | S only | simulation session store |
| `intelligence/recommendation.py` (Page 4) | candidate synthesis, normalised weighted ranking, tier bonus, tie band | nothing | hand-set weights and hand-set per-option dimension literals | 4/4 top-3, irrelevant 2/6, duplicates 24 %, 36 sensitivity probes | P and S: Page 4 UI, handover | `action_recommendations.json` `modes` map |
| `intelligence/recovery.py` (Page 6) | before/after windows, comparability, reference gap, criteria, 14 verdicts | nothing | provisional policy constants | 12/13, false recovery 1/11 | P and S: Page 6 UI, Page 7 handover | `recovery_verifications.json` `modes` map |
| `analysis/recovery.py` (C5) | fresh post-ack windows, anomaly band, trend | nothing | `SETTLE_S`, `RecoveryConfig` constants | sim "recovery" fraction only (not a verdict score) | S only (orchestrator) | simulation session store |
| `edge_ai/evidence.py` | before/after neural score ratio | nothing | 0.8 and 1.2 factors | none found | P and S, advisory | none (stateless) |
| `intelligence/learning_hub.py` (Page 7) | per-speed-bin median/MAD reference, session splits, PSI drift, champion/challenger | recorded sessions of the matching mode | `POLICY` constants fixed before evaluation | FAR 4.0 % on 4 unseen recordings, insufficient sample | P and S: Page 7 UI, Page 2 reference | `continuous_intelligence.json` `modes` map + `p7_session_facts.json` |
| `analysis/learning.py` (C6) | hypothesis signature refit with shrinkage, gate, rollback | CaseRecords (self-labelled) | constants | `test_torqva_c6.py` | none at runtime | in-memory |
| `intelligence/benchmark.py` + `bench_suites.py` | frozen seeded suites, Wilson intervals | n/a | frozen digests | 22 + 4 + 9 tests (PAGE_8 report) | P and S: Page 8 UI | `benchmark_runs.json`, runs carry `mode` |
| `analysis/sim_evaluation.py` | two-phase scoring of pipeline models on a dataset | train split of the dataset (engine_fitted) | fit budget | AI_BASELINE report | S only: Engineering Lab | job results |
| `intelligence/copilot*.py` | allow-listed context, deterministic facts, claim validator | nothing | prompts and regexes | gold dev-v2 / heldout-v2 (not independent) | P and S: all pages | `copilot_selection.json` |

## 3. Duplication map: `analysis/*` (simulation incident loop) versus `intelligence/*` (workspaces)

| Responsibility | `analysis/*` or `incident_pipeline/*` | `intelligence/*` | Relationship | Judgement |
|---|---|---|---|---|
| Hypothesis posterior and test choice by information gain | `hypotheses.py`, `diagnostics.py`, `workbench.py`, `gate.py` | `investigation.py` consumes it (SIMULATION), re-ranks with its own rule synthesis | Layered: workspace wraps the engine. Two rankings of "most likely cause" exist in SIMULATION (C3 posterior and Page 5 support score) | Real overlap in SIMULATION only; PHYSICAL has no posterior |
| Evidence-to-action trace, receipts | `analysis/investigation.py` | none | Name collision only | Not a duplicate; rename candidate |
| Recovery decision | `analysis/recovery.py` (C5, anomaly-band rule, settle 120 s thermal) | `intelligence/recovery.py` (14 verdicts, reference gap, settle policy of its own) | Parallel implementations; the workspace reads C5's outcome as one input in SIMULATION | **True duplication of the verdict**: two answers to "has it recovered" for the same incident, with different settle times and different evidence. Neither has been scored against the other |
| Model learning | `analysis/learning.py` (C6, hypothesis signatures, no runtime caller) | `learning_hub.py` (reference model for Page 2, live) | Different targets, one dead | C6 is unused at runtime; **decision needed under the No-Legacy policy** (keep as research registry, wire it, or retire it with its test). Not deleted here |
| Corrective action | C2 ranking + gate + Safety Supervisor + dispatcher | `recommendation.py` ranking + `apply_simulation_action` writing sim controls directly | Two rankers and two actuation paths in SIMULATION | Real duplication; the direct path bypasses the supervisor |
| Evaluation | `analysis/evaluation.py` (committed run files), `sim_evaluation.py` (Engineering Lab jobs) | `benchmark.py` (Page 8, scripted data) | Three evaluators, three UIs | Overlapping but complementary; none scores the workspace engines on simulator output |
| Settle / policy constants | `SETTLE_S`, `RecoveryConfig` | `WINDOW_POLICY`, `PRACTICAL_TOLERANCES`, `HEALTHY_NOMINAL` x2 | Same quantities, different numbers | Divergence risk |

## 4. Physical blast radius

Everything in `intelligence/*` below serves PHYSICAL and SIMULATION from one engine instance. A V2 must be **mode-selected, physical defaulting to current behaviour**; an in-place change of any of these changes PHYSICAL output.

| Module | PHYSICAL consumers (live) | Change risk |
|---|---|---|
| `intelligence/investigation.py` | `/investigation/*`, Page 5 UI, Page 1 overview, Page 4 and 6 handovers, Copilot, incident registry | High: qualitative support weights drive what the operator sees |
| `intelligence/recommendation.py` | `/recommendations/*`, Page 4 UI, device command receipts (`_sync_device_commands`, `DEVICE_COMMAND_ACTIONS` SET_SPEED, STOP, START, SET_PWM), Page 6 | High: rank order shown beside real manual-control commands (it never writes to the bridge) |
| `intelligence/recovery.py` | `/recovery/*`, Page 6 UI, edge recovery comparison, Page 7 handover | High: verdicts are operator-facing claims about a real motor |
| `intelligence/learning_hub.py` | `/continuous/*`, Page 7 UI, **Page 2 anomaly detection** through `active_reference("PHYSICAL")` | High: an activated model changes detection. The device guard (`DEVICE_MISMATCH`) is the only thing that currently keeps the leaked `MDL-PHY-0001` away from RIG-1 |
| `intelligence/benchmark.py`, `bench_suites.py`, `bench_harness.py` | Page 8 in PHYSICAL (runs isolated, scripted) | Low for runtime; medium for meaning of stored runs |
| `intelligence/copilot*.py` | Copilot on all pages | Medium: allow-lists define what can be said |
| `edge_ai/evidence.py` | edge-sourced advisory evidence on 8 pages | Medium |

SIMULATION-only (safe for in-place V2 work, subject to the integrity checks): `analysis/investigation.py`, `analysis/recovery.py`, `analysis/learning.py`, `analysis/diagnostics.py`, `analysis/workbench.py`, `analysis/hypotheses.py`, `analysis/sim_evaluation.py`, `incident_pipeline/*`. Caveats: `analysis/workflow.py` has a physical side (AGENTS.md), and `intelligence/investigation.py` imports `analysis.workbench` at three sites, so a signature change in `workbench.plan/run_adaptive/run_sequence` reaches the workspace (and so PHYSICAL's code path, although its SIMULATION branch is guarded by `mode != "SIMULATION"`).

Where PHYSICAL and SIMULATION state could mix:
1. Single JSON files with a `modes` map (investigation, recommendations, recovery, continuous): one corrupted or schema-changed file affects both partitions; the quarantine logic is per file.
2. Recording directory shared by both modes (`recorder.all_dirs()`), separated only by `session.json` `mode`. A mislabeled or missing `mode` puts a simulated session into physical training. The only guard is the recording audit manifest and the VERIFIED_PHYSICAL requirement.
3. Page 8 `mode` selector: suites ignore it (section 6, item 1), so a PHYSICAL run contains SIMULATION-labelled results and vice versa.
4. The live data store already contains a benchmark fixture model in the PHYSICAL partition (2.4).
5. Page 5 `_sim_bayesian_snapshot` correctly returns `available: False` for PHYSICAL; Page 4 reads orchestrator records only in SIMULATION. No mixing found there.
6. Copilot `build_context` raises for an incident of the other mode; no mixing found.

## 5. Ground-truth access (central question 5)

Searched `.truth`, `ground_truth`, `injected`, `true_rpm`, `active_faults`, `scenario_truth` across `backend/torqva` outside `simulation/` and the benchmark generator.

* `intelligence/investigation.py`, `recommendation.py`, `recovery.py`, `learning_hub.py`: **no read of simulator ground truth.** The only hit is `investigation.py:2652`, which copies `raw.get("scenario_truth")` from a workbench result into the stored experiment record. It is stored and displayed, not read by any hypothesis, ranking or verdict code (`_build_hypotheses` has no reference to experiment records' truth). Their SIMULATION inputs are the orchestrator's observation-derived objects (`o.post`, `o.hm`, `o.dm`, records of command/outcome/decision).
* `analysis/workbench.py:424, 438, 800, 921` read `orch.dev.sim.truth.fault` to return `scenario_truth` and a scenario note. They are display fields, shown in the UI as "Scenario ground truth (simulation only, never used by TORQVA)" (`pages/workflow/workflow.jsx:521`, `adaptive.jsx:89`). Not fed back.
* `analysis/pipeline.py:653`: opt-in lab label (`use_ground_truth_labels`, default False) for C6 cases. Not used at runtime (C6 has no consumer).
* `service.py:757`: reads `sim.truth` when applying a control change, to preserve the scenario's current fault; control, not inference.
* C4 tests and counterfactual branches run on `copy.deepcopy(orch.dev.sim)` (`workbench.py:717`). The copy carries the true fault and true plant parameters. That is a legitimate stand-in for "perform the test on the real plant", but it means branch outcomes are **the simulator's physics, not a model's prediction**, and any metric that calls them "observed" must say so.
* `sim_evaluation.py`: the two-phase rule keeps labels out of model input.

* Direct reads of simulator internals (not only truth-named fields), `grep -n "dev\.sim\|\.sim\.p\.\|sim\.state\|sim\.faults\|\.sim\b" intelligence/*.py` excluding benchmark files: two hits. `recommendation.py:2844` (`sim = dev.sim` in `apply_simulation_action`, which reads `sim.p.rpm_per_pct` to convert a duty request into a setpoint: actuation arithmetic, not inference) and `anomaly.py:830` (imports the `FEATURES` name list). `v_nom_sim` in `investigation.py:606` comes from `M.resolve_voltage_bounds(meas=meas)`, i.e. from measurements, not from the plant. Both `HEALTHY_NOMINAL` tables are literals.
* `analysis/workflow.py:935` propagates `run.get("scenario_truth")` into the workflow diagnostics payload (with the note "ground truth is shown for the simulation only and never used by TORQVA"); display only. The Diagnostic Workflow has a physical side (AGENTS.md), but this field is read from a simulation workbench run.
* Propagation checks: stored experiment records carry `scenario_truth` (`investigation.py:2652`) and the workspace `state()` returns the last 12 of them to the frontend (`investigation.py:2308`). The Page 6 handover builder (`_build_handover_payload`, `:2668` to `:2726`) contains no reference to experiments or truth, and `copilot*.py` never reads `experiments` (grep).

Verdict: no reading of ground truth as an input was found in investigation, recommendation, recovery or learning. That is a code-reading result, not a runtime proof (NOT VERIFIED at runtime).

## 6. Ranked genuine weaknesses

Ranked by consequence for correctness of what an operator reads, not by sophistication. "A fancier algorithm exists" items are listed last and are not defects.

1. **Page 8's `mode` is cosmetic and the Page 4/5/6 suites measure PHYSICAL-mode engines on a fake bridge** (`bench_suites.py:134` to `:287` call `refresh("PHYSICAL")`; `_anomaly_runs` writes SIMULATION sessions). The SIMULATION branches of Pages 4 and 5 (Bayes snapshot, workbench gain, simulation actions) have no benchmark at all, and a "SIMULATION" benchmark run is not a measurement of the simulation path. Evidence: `benchmark.py:327` to `:364`, `bench_suites.py` mode strings.
2. **Recommendation ranking is hand-written constants with no outcome evidence.** Per-option dimension scores are literals (`recommendation.py:833` to `:1700`); weights are asserted; robustness (36 probes) is not correctness; no run compares the top option with an alternative or with doing nothing. 24 % duplicates and 2 of 6 irrelevant top-3 are measured defects (acceptance report line 39).
3. **Two recovery verdict implementations that disagree by construction** (C5 vs Page 6) with different settle policies, never scored against each other; Page 6 has one measured false recovery (V3) and no time-to-verdict or verdict-stability measurement.
4. **Investigation precision 0.55 on unseen scenarios** with false hypotheses on healthy operating changes (acceptance report line 40); the SIMULATION posterior uses signatures fitted on `compat_24v` and "transferred in z-space" to the 12 V engine (`service.py:210`), an unvalidated transfer that the gain computation inherits; expected information gain has never been compared with realised gain.
5. **Page 8's `reference_ablation` suite writes into the real PHYSICAL learning store on a live server** (`bench_suites.py:510`, `store_path=None`; mechanism in section 2.4). `MDL-PHY-0001` (creator `bench`, device `RIG-BENCH`, 20 datasets, 20 models) is the residue. Inert for RIG-1 today because of the `DEVICE_MISMATCH` guard in `reference_applicability`, but it violates AGENTS.md rule 7, repeats with each run, and contaminates the Page 7 PHYSICAL record. Fix is one argument (an explicit temp `store_path`), but it is a change to existing source and the already-written runtime data needs an owner decision; neither was touched.
6. **Page 7 acceptance is thin**: final independent false-alarm 4.0 % exceeds the 3 % policy; "insufficient" sample; holdout reused for promotion; training family sees unconfirmed-healthy windows; drift is a single-signal PSI with no benign-vs-degradation discrimination test.
7. **Dead component**: `analysis/learning.py::LearningRegistry` has no runtime caller, and `HEALTHY_NOMINAL` in `recovery.py:97` is unused (the latter only a definition; callers searched in `*.py` and `*.md`). Both need the No-Legacy procedure (real callers first, ask when inconclusive) before anything is removed.
8. **Parallel actuation path in SIMULATION.** `apply_simulation_action` (`recommendation.py:2782`) acts through `SimulationService.apply_controls` (STOP, SET_SPEED, SET_RAMP; `service.py:701`, which sets `sim.set_setpoint` / `sim.stop` / `dev._mode` directly) and, for SET_PWM and START, writes `dev._mode`, `sim.set_setpoint` and `svc.scenario` itself. In the part of `apply_controls` read (lines 701 to 741) there is no call into `incident_pipeline/supervisor.py` or `dispatch.py`; the rest of the function was not read, so "bypasses the Safety Supervisor" is NOT VERIFIED for the whole path, only "does not go through the pipeline's dispatcher in the code read". A recommendation measured through this path does not exercise the same checks as a pipeline action.
9. **Heldout-v2 is not independent** for the Copilot; Phase 2 must write a new held-out set first (README requirement).
10. Not weaknesses: Monte Carlo information gain could be done analytically or with a mutual-information bound; ranking could use learned weights; drift could use more tests than PSI. These are possible improvements, not defects, and should wait for the measurements below.

## 7. Measurement designs

Common rules for all four:
* Source of trajectories: `simulation/experiments.py` `validate_scenario` + `run_scenario` (headless, deterministic, feature rows and ground-truth rows returned in separate lists, `scenario_hash`, seed). Fault kinds from `FAULT_KIND_INFO` (at least 16 kinds in the table at lines 44 to 67, among them `rotor_imbalance`, `mechanical_looseness`, `excess_friction`, `mechanical_overload`, `cooling_degradation`, `supply_fluctuation`, `sensor_drift`, `sensor_frozen`, `sensor_dropout`, `telemetry_corruption`); schedule fields `start_s`, `duration_s`, `ramp_s`, `intermittent_period_s`, `intermittent_duty`, `clears_below_rpm`, `comms.loss_rate`, `comms.latency_s`.
* Ground truth (fault kind and mapped hypothesis, onset, clear time, severity, branch outcome labels) is read **only in the scoring phase**, from the ground-truth rows or the scenario spec, never passed to an engine. Same two-phase pattern and the same leakage test as `sim_evaluation.py`.
* Engines under test are driven through an isolated rig that gets windows from the headless runner. **A harness for this does not exist**: `bench_harness.Rig` pushes scripted PHYSICAL rows through a fake bridge. A SIMULATION-mode replay rig is new code (Stage 2, needs approval; it must not touch `backend/data`: temp folder plus the `TORQVA_*_FILE` environment variables the rig already sets).
* Splits: dev seeds 0 to 2 (free to tune), test seeds 100 to 104 (frozen, hash recorded, read once per code state). Scenario table frozen and hashed before any run, as Page 8 does. Every proportion reported with a Wilson 95 % interval, every continuous metric with a bootstrap interval over episodes (not windows).
* Reporting: simulation-based labelling on every number; no composite score; undefined metrics `None` with a reason.
* Runtime figures below are **estimates**: plant at about 300x real time from the Phase 2 benchmark file (plant only, no models), engine replay at about 3.5 s per episode from "Page 8 recovery suite 13 scenarios in 45 s" (acceptance report). Not measured for these designs.

### 7.1 Investigation (information-gain)

Unit: one episode = one scenario, flagged by C1 at some time, then an investigation of budget up to 3 tests (`MAX_ADAPTIVE_BUDGET`).
Scenarios: 6 mapped hypotheses (overload via `mechanical_overload`/`excess_friction`, imbalance, looseness, cooling via `cooling_degradation`, supply via `supply_fluctuation`, sensor via `sensor_drift`/`sensor_frozen`) x severities {0.3, 0.5, 0.8} x speeds {1200, 1800, 2400} x seeds {5 test seeds} = 270; healthy with operating change (speed or load step, no fault) 45; two concurrent faults 60 (truth set of 2); measurement-loss variants (each of rpm/current/voltage/housing/vibration dropped via `sensor_dropout` or `comms.loss_rate` 0.2 and 0.5) 120. About 500 episodes.
Labels (scoring only): true hypothesis (or set), onset time, severity, which sensor was removed.
Policies compared on the same episodes: information-gain selection (current), fixed order T1, T3, T4, random eligible test, no test; plus a post-hoc best order computed with labels as an upper bound, labelled "oracle, not a policy".
Metrics: per step k posterior entropy H_k and mean realised gain H_(k-1) minus H_k; true-hypothesis log score -log p_true at k = 0 and at stop; top-1 accuracy and false-confident rate (label `confident`, wrong) at each k; calibration of expected versus realised gain (ratio and rank correlation per decision); unnecessary-investigation rate (tests run when the posterior was already confident and correct, or when no fault exists) and missed-need rate (stopped while confident and wrong, or ambiguous with a worth-running test left); test cost in virtual seconds and nats gained per second; under missing measurements: fraction giving `INVALID_INPUT`, `TEST_NOT_SUPPORTED` or abstention versus wrong-confident (wrong-confident is the failure); healthy operating-change false-hypothesis rate (the 0.55 precision problem) for the workspace's PHYSICAL-style qualitative path replayed on simulator rows, reported per hypothesis category. Conditioning: report detection first (event recall in the baseline is 16/35), then investigation metrics conditional on C1 having flagged, otherwise failures of C1 get charged to Page 5.
Size and precision: n = 270 fault episodes gives a worst-case Wilson half-width of about 0.06 on a proportion near 0.5 (arithmetic, not measured). Runtime estimate: plant about 500 x 300 virtual s / 300 = 8 min, plus engine and test copies at about 3.5 s per episode = 30 min, plus gain evaluation (NOT MEASURED, one `expected_info_gain` per eligible test per step).

### 7.2 Recommendation (matched virtual experiments)

Unit: one episode forked at the time the recommendation engine first ranks options for a confirmed fault (or a fixed offset after onset).
Branches from a `copy.deepcopy` of the plant at the fork (the mechanism `workbench` counterfactual already uses), same seed and noise stream (common random numbers; the determinism result in `simulation-engine-v2/RELIABILITY.md` supports identical replays, to be confirmed for forked copies): A recommended top-1 with a plant counterpart (`SET_SPEED` reduce, `SET_PWM`, `SET_RAMP`, `STOP`); B each lower-ranked option that has a plant counterpart; C no action; D random feasible action. Horizon 60 and 120 s.
Evidence class per option, kept in four separate columns, never merged: **observed effect** (branch measured), **model-predicted effect** (Page 3 what-if delta and its interval, scored against the observed branch), **unverified hypothesis** (inspection, maintenance, evidence-collection options with no plant action: counted and reported as "not testable in simulation", never as success or failure), **unsupported** (applicability `INSUFFICIENT_SUPPORTING_EVIDENCE` or `PHYSICAL_EXECUTION_NOT_VALIDATED`).
Outcome measures (physical observables, ground truth only to define "fault level" for scoring): change in housing temperature, current, vibration RMS, time above warning limit, `fault_level_max` from ground-truth rows, any protection limit crossing.
Metrics: paired effect of top-1 versus no action (median difference with bootstrap interval); harmful-top-1 rate (observed worse than no action); regret versus the best tested branch; Kendall tau between engine rank and observed benefit order over testable options; share of episodes whose top-1 is testable at all; predicted-effect error and interval coverage; ranking stability under +/-20 % weight perturbation and under dropped evidence; ablations: uniform weights, random order, "always reduce speed". Existing measured defects re-measured on simulator episodes: duplicates and irrelevant top-3.
Size: 6 faults x 3 severities x 3 speeds x 3 seeds = 162 episodes x about 5 branches x 120 s = about 97 000 virtual s, about 6 min plant-only at 300x; the replay of the engine at each fork adds about 3.5 s per episode (about 10 min). Caveat to state in the result: branch outcomes are the simulator's own physics, so the study measures consistency with the simulator, not real-world effect.

### 7.3 Recovery verification

Unit: episode with a scripted fault timeline, an intervention at time T_a recorded through the engine, then post-intervention windows.
Truth classes by construction (from the scenario spec): full recovery (fault `duration_s` ends or `clears_below_rpm` reached after the action), partial recovery (two faults, one cleared; or severity halved by a second weaker fault replacing the first), unsuccessful (fault persists), worsened (severity or a second fault starts after T_a), recurrence (cleared then `intermittent_period_s` or a second onset), and not-assessable traps (motor stopped, sensor dropout or frozen after action, link loss `comms.loss_rate`, demand change, supply regime change, intervention planned but never executed or rejected ack from `commands`).
Fault kinds 5 (one per mapped family) x classes 6 x seeds 5 = 150, plus traps 4 x 5 x 5 = 100, about 250 episodes; the 13 existing scripted scenarios V1 to V13 are kept as a smoke subset.
Both recovery implementations scored on the same episodes: C5 `assess` (via the orchestrator path) and Page 6 `evaluate`, using the existing class map `RECOVERY_CLASS` (SUCCESS, PARTIAL, FAILED, WORSE, ABSTAIN).
Metrics: 5-class confusion; false recovery rate (SUCCESS declared when truth is partial, failed, worse, recurrence or not-assessable) with Wilson interval; missed recovery rate; partial-called-full count; premature declaration (verdict time before the true clear time plus settle); time-to-recovery verdict = verdict time minus true clear time, distribution per fault family (thermal expected slow); recurrence detection rate and time to flag; verdict flip count per episode (stability); abstention appropriateness on traps (abstain is correct, wrong-confident is the failure); sensitivity to the settle policy (C5 120 s vs Page 6 provisional 10 s thermal). Runtime estimate: about 250 x 3.5 s = 15 min engine replay plus about 3 min plant.

### 7.4 Continuous intelligence

Drift scenarios (each 8 to 12 sessions of 300 s so the 4-session minimum per split is met; sessions written as `mode: SIMULATION` to a temp directory, scope `SIMULATION_RESEARCH`): none (control), benign operating-context change (`initial.ambient_c`, `initial.load_torque_nm`, `initial.supply_v` shifts), slow true degradation (`excess_friction` or `bearing_degradation` ramp via `ramp_s`), sensor drift (`sensor_drift`), noise increase (`initial.noise_scale`).
Labels (scoring only): drift type and onset session index.
Metrics, drift: PSI detection rate and latency in sessions per drift type, false-drift rate on controls, and **benign-vs-degradation discrimination** (the page claims to keep them apart; test it directly) at thresholds 0.10 and 0.25 as shipped.
Contamination: build the training pool with 0, 5, 10, 20, 40 % of sessions containing a labelled fault (the label stays in the manifest used for scoring, never in what `qualify` sees); measure how many contaminated sessions qualification rejects, shift in the calibrated threshold, false-alarm on a clean holdout, sensitivity to injected faults (`injection_sensitivity` plus real simulated faults), and whether the validation and champion/challenger gates block promotion. Baseline to compare: the shipped 4.0 % final false-alarm.
Rollback: activate a contaminated candidate, roll back, and require identical scores to the previous champion (digest equal, score rows equal) and report time to restore.
Forgetting: train on regime A, then on A+B or on B only (speed bins or supply regime), report false-alarm and sensitivity on A held-out sessions before and after, and the fraction of regime-A speed bins retained in the refit model (the model is refit from scratch from the chosen sessions, so forgetting depends on the session selection policy, which the experiment must state).
Size: 5 drift types x 5 seeds = 25 drift runs; contamination 5 levels x 5 seeds = 25 trainings; forgetting 3 sequences x 5 seeds = 15. Runtime estimate: qualification first pass 4.5 s per recording set (acceptance report) and training time NOT MEASURED, so about 10 to 20 min is a guess to be replaced by a pilot of one condition. C6 (`LearningRegistry`) is out of scope unless the architect decides to wire it.

## 8. Performance Evaluation workspace: what it shows versus what the brief asks

Today (read from `PerformanceEvaluationPage.jsx` and `simulation/evaluation.jsx` and `engineLab.jsx`):
* Workspace (both modes): Anomaly (Page 2 vs fixed thresholds) confusion matrices, recall, FPR, per-fault recall table, detection delay; forecast MAE vs persistence with interval coverage and CI; ablation; Page 1/4/5/6/7 suite cards on scripted data; system latency; Copilot grounding; frozen suite digest, seed, environment, scope statement, limitations, no composite score (stated at lines 353 and 924); history; JSON/CSV/PDF export.
* Simulation extra tabs: committed run headline (false-alarm rate, hypothesis top-1, false-confident, interval coverage, false recovery declarations) and a c2c4 study; Engineering Lab job result with window precision, recall, F1, FPR, FNR, event recall, false-alarm episodes per healthy hour, median latency, accuracy-when-confident, abstention, recovery fraction, confusion, n per class, forecast MAE/RMSE/coverage, "SIMULATION PERFORMANCE" banner.

Gap against the brief:

| Brief item | Status | Gap |
|---|---|---|
| Baseline vs candidate | Partial | Workspace compares Page 2 to fixed thresholds only. `as_deployed` vs `engine_fitted` exists in the Engineering Lab job but not in the workspace; no candidate-model-vs-baseline view on identical data for Pages 4 to 7, no paired difference with interval |
| Detection rate | Partial | Event recall is in the Engineering Lab only; workspace shows scenario recall on its own generator |
| False positive rate | Present | Both; per-regime and per-hour rate only in Engineering Lab |
| Precision / recall / F1 | Present in Engineering Lab, partial in workspace | Workspace per-suite P/R/F1 only for detection and investigation |
| Confusion matrix | Present | Hypothesis confusion in Engineering Lab and in the committed run tab; none for recommendation or recovery classes on simulator output |
| Forecast error | Present | MAE/RMSE/coverage; no per-horizon curve and no interval calibration plot |
| Calibration | **Missing** | No reliability diagram, ECE or Brier for hypothesis probabilities or for `top_p`; only interval coverage |
| Per-fault results | Partial | Per-fault recall (workspace), latency per fault kind (lab); no per-fault P/R/F1 and no per-fault classification row set in one place |
| Detection latency | Partial | Median with n; the baseline report quotes mean and p90 which the UI does not show |
| Inference latency | **Missing** | `system_latency` times whole page-state calls, not per-model inference |
| Model and dataset version | Partial | Dataset id shown; detector and hypothesis versions (`detector_version`, `hypothesis_version`, `fitted_on`) exist in `deployed_models().info` but are not rendered; suite digest present |
| Provenance | Partial | `ProvBadge SIMULATED` and scope statements present; scenario hash, engine version and parameter hash (`param_hash`) of the dataset not shown with the metrics |
| Limitations | Present | Suites list limitations; the Engineering Lab has a note |
| All labelled simulation-based | Present | Banners on every sim view; but the PHYSICAL-mode run still shows SIMULATION-labelled suites without saying the mode did not change what ran |
| No composite score | Present | Stated and enforced |
| Pages 4 to 7 on simulator output | **Missing** | The new measurements in section 7 have no home in the workspace |

## 9. Files read (all read-only)

Code: `backend/torqva/analysis/{investigation,recovery,learning,sim_evaluation,diagnostics(sections),hypotheses(head),workbench(sections),pipeline(sections)}.py`; `backend/torqva/intelligence/{investigation,recommendation,recovery,learning_hub,benchmark,bench_suites,bench_harness(head),copilot(build_context)}.py` (large files read by outline plus targeted ranges, not line by line); `backend/torqva/edge_ai/evidence.py`; `backend/torqva/simulation/experiments.py` (head, validation, runner); `backend/torqva/api/diagnostics_routes.py` (route lists, evaluation block); `backend/torqva/service.py` (model selection, truth reads); `backend/torqva/intelligence/anomaly.py` (reference consumption).
Frontend: `frontend/src/pages/evaluation/PerformanceEvaluationPage.jsx` (outline), `pages/physical/evaluation.jsx`, `pages/simulation/evaluation.jsx`, `pages/simulation/engineLab.jsx` (evaluation views).
Docs and data: `AGENTS.md`, `CLAUDE.md`, `graphify-out/GRAPH_REPORT.md` (grep), `docs/eval/copilot/README.md`, `docs/reports/TORQVA_V2_FINAL_SOFTWARE_ACCEPTANCE.md`, `docs/reports/PAGE_4_ACTION_RECOMMENDATIONS_V2.md`, `docs/reports/PAGE_8_PERFORMANCE_EVALUATION_V2.md`, `docs/reports/simulation-engine-v2/AI_BASELINE.md` (grep), `docs/reports/simulation-engine-v2/evidence/phase2_benchmark_engine_physics-2.1.0.json`; structure of `backend/data/{continuous_intelligence,diagnostic_investigations,action_recommendations,recovery_verifications,benchmark_runs}.json` (counts and the active model record only; read, not modified).

## 10. NOT VERIFIED

* No test was run and no engine was executed; every behaviour claim is from reading code, reports and stored data.
* Wall-clock cost of `expected_info_gain`, `DiagnosticModel.learn`, Page 7 training, and the full replay of an episode through the intelligence engines: NOT MEASURED. All runtime figures in section 7 are estimates from other documents.
* That forked plant copies give common random numbers (needed for matched branches): supported by the determinism claims in `RELIABILITY.md` (read by grep only), not tested for `deepcopy` forks.
* That the Copilot can never receive ground truth at runtime: only the allow-list code was inspected.
* The contents of the committed `/evaluation/latest` and c2c4 run files, and the "Generalization check (fresh seeds)" values, were not read.
* Whether the leaked `MDL-PHY-0001` came from a Page 8 run or a script was not established; only its fields (creator `bench`, device `RIG-BENCH`, sessions `abl_0..7`, 2026-12-06) were read.
* PHYSICAL behaviour of every module was inspected in code only; no hardware, serial port or server was touched.
* `HEALTHY_NOMINAL` in `recovery.py` and `analysis/learning.py::LearningRegistry` appear unused by text and import search; the No-Legacy policy says a missing search hit is not proof, so neither may be removed on this evidence.

## 11. Status

Stage 1 complete. Waiting for the architect's go-ahead with the frozen dataset and feature contract before any implementation. Decisions the architect should make first: (a) whether PHYSICAL and SIMULATION get a mode-selected V2 of each engine (recommended) or a shared one; (b) retire, wire or keep C6; (c) which of the two recovery implementations is authoritative in SIMULATION; (d) permission to add a SIMULATION replay rig; (e) what to do about the leaked PHYSICAL learning-store entries.
