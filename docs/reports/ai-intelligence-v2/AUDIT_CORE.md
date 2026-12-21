# Phase 2 Stage 1: core AI intelligence audit (Agent 2)

Read-only audit, 21 Dec 2026. No source file was edited, no server started, no serial port touched. Every number cites a file, a test, an evidence JSON or a
command run during this audit (listed in section 11). Anything else says NOT MEASURED or NOT VERIFIED. All model accuracy figures are **simulation or
synthetic-data results, not physical validation**.

## 0. Summary of findings that change the Phase 2 plan

1. **The benchmark and the live simulation pipeline run the same detector class.** `analysis/pipeline.py` (live), `analysis/evaluation.py build_models` and
   `analysis/sim_evaluation.py` (benchmark) all use `research/c1_robust.AdaptiveBaselineDetector`, which subclasses `analysis/detection.BaselineDetector` and is
   "bit-identical to the control" while `det.reference` is None (`adaptive_warmup_s` defaults to 0 = off, `pipeline.py` `PipelineConfig`). There is one
   simulation detector, not two. The real duplication is elsewhere (section 3).
2. **The C1 / hypothesis / diagnostics / intervention-predictor stack does not run in PHYSICAL mode at all.** `analysis/workflow.py` states it stops at
   MORE_EVIDENCE_REQUIRED because "no diagnosis or prediction model is validated on physical data"; `physical_adapter.c1_window()` returns None for the supported
   firmware (no vibration RMS, no harmonics). Physical mode is served by `intelligence/anomaly.py`, `intelligence/prediction.py`, `intelligence/learning_hub.py`,
   `intelligence/references.py` and `edge_ai/` (ea-0.1.0). The simulation stack can therefore be versioned freely; the physical blast radius is small and
   enumerated in section 4.
3. **Two reproducible defects in the live detector**, both reproduced by short commands in this audit (section 5, W1 and W2): a non-finite feature gives a
   silent `status "OK"`, `value NaN`, `anomalous False` in `AdaptiveBaselineDetector.score`, and a single non-finite steady window in the fit set makes the bin
   mean, covariance and threshold NaN, after which every window in that bin is scored "OK, not anomalous".
4. **A third defect silently disables the simulation C2 predictor in the Failure Prediction workspace** whenever no incident posterior exists yet (W3): the
   fallback `Posterior(...)` call has the wrong signature and the `TypeError` is swallowed by `except Exception: return None`.
5. The documented Baseline 1/2 weaknesses (`docs/reports/simulation-engine-v2/AI_BASELINE.md`) are the dominant, evidenced accuracy problems: pooling of two noise
   regimes in one Gaussian followed by a 4-MAD trim (64.7 % of false flags in 5 experiments, Baseline 1), a thermal tracker that was not fitted at all in Baseline 2
   (`b = -0.00123`, rejected, `thermal_resid` = 0 for every window), 41 % of fault windows unscored by the 3 % steady gate, and a hypothesis model that never
   receives samples for cooling_failure when the tracker is off.

## 1. Module-by-module table (one line each)

| # | Module | Algorithm | Mode that runs it | Evidence |
|---|---|---|---|---|
| 1 | `analysis/detection.py BaselineDetector` | per 300 rpm setpoint bin: trimmed mean/std, 0.1-shrunk correlation matrix, Mahalanobis score, threshold = 1.5 x P99.5 of the training scores; interpolation between bins | SIM (control class) | AI_BASELINE.md sec. 3 |
| 2 | `analysis/detection.py ThermalTracker` | first-order housing model dT/dt = a I^2 - b (T - Ta), lag-10 least squares; residual = thermal feature | SIM | AI_BASELINE.md sec. 3, 8 (b = 3.3e-6, then -0.00123) |
| 3 | `analysis/detection.py DriftGuard`, `continual_update_allowed` | Page-Hinkley on per-bin score; guardrail for continual learning | SIM, not on the live path (NOT VERIFIED beyond import grep) | none found |
| 4 | `research/c1_robust.py AdaptiveBaselineDetector` | control-identical fit/score; optional immutable `SessionReference` (vibration common-mode gain + per-feature noise inflation) | SIM, **live and in the benchmark**; reference path off by default | `docs/eval/c1_phase8_final.json` |
| 5 | `research/c1_robust.py RobustBaselineDetector`, `assess_session` | median/MAD + winsorised covariance (candidate A); HEALTHY / FAULT / UNFAMILIAR verdict (candidate C); `assess_session` is used by `pipeline.py _defer_or_release` | SIM; RobustBaselineDetector is not imported by runtime code (grep) | `docs/eval/c1_phase8_*.json` |
| 6 | `analysis/hypotheses.py HypothesisModel` | class-conditional diagonal Gaussians over the signed z-vector of flagged windows, mean log-likelihood x n_eff (cap 8) / temperature, prior-weighted softmax, OOD / conflict / uncorroborated flags | SIM | AI_BASELINE.md sec. 4 (11/11 correct when confident, 11/30 of events) |
| 7 | `analysis/diagnostics.py DiagnosticsModel` | outcome signatures for tests T1 (speed-step exponents), T3 (thermal-residual slope), T4 (coast-down tau); Bayesian update; expected information gain test selection | SIM (physical workflow only sends commands, no model) | `docs/eval/c2c4_phase10_*`, `c4cal_phase11_final.json` (nothing adopted) |
| 8 | `analysis/prediction.py InterventionPredictor` | grey-box rollout per hypothesis (vibration speed exponent, coast tau, cooling multiplier, linear current), posterior-weighted mixture, split-conformal half-widths per signal x action x horizon | SIM | `c2cov_phase11_v2_final.json`, AI_BASELINE.md sec. 4, 8 |
| 9 | `research/c2_robust.py` noise-aware wrapper, `research/c2_conditional.py`, `c2cov_study.py` | noise-aware / class-conditional intervals; `noise_aware` is the **live default** (`service.py:75`, `build_models(c2_variant)`) | SIM | `c2c4_phase10_final.json`, `c2cov_phase11*_final.json`, `generalization_phase12_final.json` |
| 10 | `research/c4_robust.py`, `c4cal_study.py` | style-aware diagnostics signatures, calibrated variants; **not imported by runtime** (grep) | none (research) | `c4cal_phase11_final.json`: `chosen: null`, `adopted_on_validation: false` |
| 11 | `analysis/sim_evaluation.py` | evaluation harness (leakage-checked) plus `fit_engine_models` / `fit_from_dataset` that refit the same classes on bench_12v | SIM benchmark and bench_12v live fit (`service._models_for`) | AI_BASELINE.md |
| 12 | `intelligence/anomaly.py AnomalyEngine` | Layer A rules; Layer B rolling-history robust z (MAD) + EWMA + CUSUM; Layer C coupled rules + multivariate score; Layer D drift | **BOTH** | Page 8 benchmark `intelligence/benchmark.py` (synthetic rows) |
| 13 | `intelligence/prediction.py PredictionEngine` | Layer A persistence / damped Holt; B thermal RC; C ridge AR gated on validation; D adaptive selector + empirical conformal; SIM additionally calls `InterventionPredictor` | **BOTH** | `PAGE_3_FAILURE_PREDICTION_V2.md` (not re-read here) |
| 14 | `intelligence/diagnostics.py DiagnosticsService` | deterministic rules R1-R4 (firmware state, stop reason, sensor dropout, no shaft response); aggregates the sim orchestrator and workflow runs | BOTH (rules in PHYSICAL) | tests named in module header |
| 15 | `intelligence/learning_hub.py fit_reference/score_rows` | per-speed-bin median/MAD reference of electrical signals, session-grouped splits, champion/challenger | PHYSICAL consumer via anomaly Layer B (`_p7_model_info`) | docstring only; no accuracy figure read |
| 16 | `intelligence/references.py ReferenceRegistry` | physical healthy-reference capture with gates E1-E6, held-out mean check, named-operator activation | PHYSICAL | tests (not re-run) |
| 17 | `edge_ai/features.py` + `schema.py` | edge_feat_v1: 22 acoustic features (4 time, 4 spectral, 14 band dB) from 1024 INMP441 words; fingerprinted schema | PHYSICAL (device and host twin), SIM (ea-sim) | parity tests, `verification.json` |
| 18 | `edge_ai/model.py` ea-0.1.0 | speed-conditioned dense autoencoder 23-8-3-8-22, 449 parameters, INT8 Gemm+Relu, per-regime threshold P99.5, persistence 4 in / 6 out | PHYSICAL (compiled into firmware header), host twin | report sec. 14 and 42.4 |
| 19 | `edge_ai/model.py` ea-sim-0.1.0 | same architecture widened 23-96-24-96-22, 9,166 parameters, host-only | SIM | report line 154 |
| 20 | `edge_ai/scoring.py EdgeScorer` | normalised score = mse / threshold, hysteresis states, python twin of firmware | both | parity tests |
| 21 | `edge_ai/pipeline.py RegimeMahalanobis` | Ledoit-Wolf per-regime Mahalanobis on the 22 features | benchmark baseline only (sklearn) | report sec. 14 |
| 22 | `intelligence/measurements.py` | provenance-labelled normaliser, no zero-filling, derived heating rate / speed stability / energy | BOTH | module docstring |
| 23 | model registries: `edge_ai/registry.py`; `detector.version` / `hm.version` / `pred.version` counters; `analysis/attestation.py`; `ReferenceRegistry` (c1_robust); `learning_hub` model registry; `references.py` | see section 8 | mixed | n/a |

## 2. Per-implementation detail

For every entry: algorithm, inputs, output, training method and data, assumptions, cost, accuracy evidence, limitations, consumers.

### 2.1 Baseline detector (C1) and thermal tracker: `analysis/detection.py`, `research/c1_robust.py`

* **Algorithm.** Per 300 rpm bin of the commanded setpoint (`bin_of`), steady windows only (`|rpm - setpoint| < 3 %` of setpoint, driven, valid, setpoint > 0).
  `_fit_bin`: median/MAD outlier trim at 4 MAD (any feature), mean and std of the kept rows, std floored by `ABS_SCALE_FLOOR` and 3 % of the mean, z-scored,
  `cov = 0.9 cov + 0.1 I`, precision = `inv(cov)`, threshold = `percentile(scores, 99.5) * 1.5`. Score = `z' P z` (squared Mahalanobis, no sqrt, not divided by
  dimension). Between two anchored bins the mean, scale and threshold are linearly interpolated by setpoint; the **precision matrix is copied from the nearer
  anchor, not interpolated** (`score`, `resolve_model`). Minimum 30 windows per bin (`MIN_TRAIN`).
* **Input features** (`Window.features()`, `simulation/sim.py:36, 289`): `vib_rms, v1x, v2x, v3x, vhf, i_per_krpm (= current / max(rpm,1) * 1000), duty, thermal_resid,
  voltage, power`. Ten features. `vib_crest`, `vib_dom_freq`, `sound_dbfs`, `sound_valid` exist in the window and CSV but are unused (AI_BASELINE.md sec. 5).
* **Output.** `Score(value, threshold, anomalous, bin, status, contributions, z)`; status in OK, INTERPOLATED, FROZEN, UNLEARNED_BIN, TRANSIENT, INVALID_INPUT. The
  signed `z` vector feeds the hypothesis model. `thermal_resid` comes from `ThermalTracker.update` (fixed 1 s step: `T += a I^2 - b (T - Ta)`).
* **Training.** Fit on healthy windows only. Live default: `build_models()` fits on 450 windows from `MotorSim(0)` in `compat_24v` (90 s each at 900, 1200, 1500, 1800,
  2100 rpm; AI_BASELINE.md sec. 2). `bench_12v` runs fit a separate detector and tracker with `fit_engine_models(hypotheses=False)`, the hypothesis model being the
  compat_24v one applied in z-space (`service._models_for`). Dataset evaluation refits on the train split (`fit_from_dataset`: 15,403 windows in Baseline 1).
* **Assumptions.** (a) healthy features are unimodal Gaussian within a setpoint bin; (b) steady state (3 % gate); (c) one noise regime per bin; (d) the threshold set on
  the training scores generalises (the 1.5 factor is the only margin); (e) the thermal tracker is identifiable from the healthy data.
* **Cost.** Measured here (`BaselineDetector` on 450 `compat_24v` windows, one process, laptop CPU under load from another agent, so an upper-ish bound):
  fit 0.0101 s, score 0.0133 ms per window. Negligible.
* **Accuracy evidence.** AI_BASELINE.md Baseline 1 (physics-2.0.0), engine-fitted: window FPR 0.313, window F1 0.595, event recall 16/35 (Wilson 0.305 to 0.618),
  median latency 7 s. Baseline 2 (physics-2.1.0): FPR 0.208, F1 0.642, event recall 12/35 (0.208 to 0.508). As deployed (compat_24v models on 12 V data) FPR 1.00,
  recall 0/35: a domain-mismatch result, not detector skill (sec. 2 of that report). By fault kind (Baseline 2 events): imbalance 5/5, looseness 3/5, supply 3/5,
  friction 1/5, bearing 0/5, cooling 0/5, sensor_drift 0/5.
* **Known limitations (evidenced).** See section 5; headline items are noise-regime pooling, no cooling identification, 41 % of fault windows unscored, 8 of 35
  events with zero scored windows (setpoints 1,590 rpm and above, unreachable on the 12 V bench), and the in-sample threshold (train FPR 0.079, validation 0.154,
  test 0.313 with the same detector, AI_BASELINE.md sec. 3).
* **Consumers (callers found by grep).** `analysis/pipeline.py` (`Orchestrator.det`, `_ingest`, `_defer_or_release`, reference proposal); `analysis/workbench.py`,
  `analysis/lab.py`, `analysis/recovery.py`, `analysis/attestation.py` (score and probe); `analysis/learning.py`; `analysis/evaluation.py`; `analysis/sim_evaluation.py`;
  `simulation/scenarios.py`; `service.py` (`build_models`, `_models_for`); `intelligence/anomaly.py _latest_sim_c1` (reads `orch.scores[-1]` and the bin precision
  matrix, never calls the detector itself); `research/*_study.py`. Mode: SIMULATION only.

### 2.2 Mahalanobis anomaly detection: three implementations, only one at runtime

1. `analysis/detection.py _fit_bin` / `_score_in_bin`: full-covariance (shrunk) squared Mahalanobis on the 10 simulation features. **Runtime, SIM.** (section 2.1)
2. `edge_ai/pipeline.py RegimeMahalanobis`: Ledoit-Wolf shrunk Mahalanobis per speed regime on the 22 acoustic features, divided by feature count. **Benchmark only**
   (uses scikit-learn, which is not a core requirement; `backend/requirements.txt` lists numpy only). Report sec. 14: AUROC 0.923 vs the neural INT8 0.912 on `test_main`.
3. `intelligence/anomaly.py _layer_c_multisensor`: in SIMULATION it displays method 1's score and a per-feature decomposition (`z' P z` terms from the bin precision
   matrix, `_latest_sim_c1`). In **PHYSICAL it is not Mahalanobis**: it is a diagonal `d^2 = sum z_i^2` over 2 to 5 of rpm, current, voltage, housing, power, and only when an
   ACTIVE validated physical reference is comparable; threshold `p + 2 sqrt(2p) + 3`. The module docstring still says "Mahalanobis subspace distance" for Layer C; the
   payload method string is honest. Monte Carlo run in this audit (independent standard normal signals, 400,000 draws): that threshold is exceeded with probability
   0.0113 (p=2), 0.0122 (p=3), 0.0132 (p=4), 0.0138 (p=5), i.e. about 1.1 % to 1.4 % per sample even in the ideal case. With rpm, current and power strongly correlated and
   heavy-tailed robust z-scores the real rate is **NOT MEASURED**.

### 2.3 Bayesian fault diagnosis: `analysis/hypotheses.py`, `analysis/diagnostics.py`, `intelligence/diagnostics.py`

* **HypothesisModel.** Fit: for each of the six `Hypothesis` classes (imbalance, looseness, overload, cooling_failure, supply_voltage, sensor_fault) the signed z-vectors of
  flagged windows are clipped to +-30, class mean and variance (+1.0 floor) stored; OOD threshold = P1 of per-window log-likelihood minus 3 nats. A class with fewer than 5
  samples is skipped and **gets probability 0 forever** (`posterior` builds `hs` from fitted classes only). Posterior: `log p_h = log prior_h + n_eff * mean_loglik_h / T`,
  `n_eff = min(n, 8)`, uniform prior by default; `label()` gives insufficient (< 3 windows), unfamiliar (OOD), conflicted, uncorroborated, confident (p >= 0.7 and margin >= 0.3) or
  ambiguous. Temperature is chosen by `calibrate_temperature` over `(1, 2, ..., 256)` on a validation set.
* **Training data.** Live default: 6 hypotheses x 4 severities (0.2 to 0.8) x 2 seeds x 2 speeds (1200, 1800), last 20 flagged z-vectors each (320 per class, 294 for supply voltage;
  AI_BASELINE.md sec. 2). Dataset path: single-hypothesis train events only (`fit_from_dataset`).
* **DiagnosticsModel (C4).** Observations: T1 `[v1x speed exponent, (v2x+v3x) exponent, delta ln(i/rpm)]`; T3 `[thermal-residual slope per 100 s]`; T4 `[ln tau coast-down]`. Signatures are
  Gaussians fitted from 3 severities x 3 seeds per class on `MotorSim` runs (`learn`); update is Bayesian; test choice is expected information gain by Monte Carlo (200 draws per class
  and test) minus a cost; OOD threshold 6 nats below the worst training outcome. Only `T1, T3, T4` exist (`TESTS`), and the code notes that the looseness T1 exponent is
  "a modelling assumption: it must be re-fitted on real fault data".
* **Assumptions.** z-space class signatures transfer across operating points and engines (the bench_12v path applies the compat_24v hypothesis model unchanged: `service._models_for`);
  windows within an incident are weakly dependent (capped at 8 effective windows); diagonal covariance; uniform prior.
* **Cost.** `posterior` is one vectorised numpy pass per class on at most 15 stored windows: well below a millisecond (NOT TIMED separately; the vectorisation is visible in the
  code). `DiagnosticsModel.expected_info_gain` is the expensive part (about 6 x 200 posterior updates per test candidate); NOT MEASURED. `build_models()` takes minutes (comment
  in `sim_evaluation.deployed_models`; not re-timed here).
* **Accuracy evidence.** Baseline 1 engine-fitted: 11/11 correct when confident, 11/30 of all single-hypothesis events (3 abstained, 1 not decided, 15 missed), temperature calibrated
  on 14 validation cases (T = 32). Baseline 2: 11/11, 11/30 (0 abstained, 1 not decided, 18 missed); `cooling_failure` got 0 training z-samples because the tracker was off.
  Per class (Baseline 1): imbalance 5/5, looseness 3/5, overload 0/5 (3 abstained), cooling 1/5, supply 2/5, sensor_fault 0/5.
* **Physical diagnosis.** `intelligence/diagnostics.py` is a coordinator with deterministic rule checks R1 to R4 for physical incidents and it "owns no specialist engine". It reads
  the simulation orchestrator and workflow runs (`_sim_findings`, `_workflow_runs`). No Bayesian model runs on physical data.
* **Consumers.** `analysis/pipeline.py` (`hm.posterior`, `dm.update`, `dm.best_test`), `analysis/workbench.py`, `analysis/lab.py`, `analysis/learning.py` (refit from cases),
  `incident_pipeline/gate.py` (reads `Posterior` fields), `simulation/scenarios.py`, `intelligence/investigation.py` (reads `hm`, labels it `sim-gaussian-v<N>`),
  `analysis/workflow.py` (T1/T3/T4 patterns). Mode: SIMULATION only.

### 2.4 Grey-box prediction and conformal intervals

* **`analysis/prediction.py InterventionPredictor`.** Per hypothesis `HypothesisParams` (vibration speed exponent, coast-down tau, cooling multiplier, `current = c0 + c1 rpm`) fitted from
  `MotorSim` runs at severity 0.7 and setpoints 900, 1500, 2100 (`fit`); a rollout of rpm, vib_rms, current and housing (thermal tracker `a`, `b * cool_mult`) for CONTINUE_MONITORING,
  REDUCE_SPEED, STOP; posterior-weighted mean; split-conformal half-width per (signal, action, horizon in 30, 60, 120 s) at 90 % target, interpolated over time; the
  half-width added in quadrature with the between-hypothesis spread; risk by Gaussian tail with `sd = (hi - mean) / 1.645`; `trust()` gates (calibrated, mean coverage >= 0.8, cell >= 0.5,
  op-point familiar, `top_p >= 0.4`). Persistence is the declared baseline (`persistence_prediction`). Provenance label "PREDICTED, unvalidated".
* **Calibration data.** 216 intervention cases (`build_models`, AI_BASELINE.md sec. 2), then the noise-aware wrapper (`research/c2_robust.build_noise_aware`, live default).
* **Evidence.** Shipped predictor, 540 baseline-regime cases: row coverage 0.880 vs target 0.90, 95 % bootstrap 0.873 to 0.886 (`docs/eval/c2cov_phase11_v2_final.json`;
  design after v1 test, so regimes are not untouched). Phase 10: noise-aware worst per-regime validation coverage 0.917 vs 0.840 for the recalibrated control
  (`c2c4_phase10_final.json`). Dataset evaluation: housing MAE 0.68 vs persistence 1.53 degC (Baseline 1) but 1.525 vs 1.524 (Baseline 2, tracker off); for rpm, vib_rms, current
  the MAE equals persistence to 12 digits. Housing interval coverage 0.73 (B1), 0.707 (B2).
* **Limitations.** The predictor is exchangeable only within matched simulated conditions; the conformal residual is computed from the posterior-weighted mean, but the interval
  adds the between-hypothesis spread on top, so it is not a pure conformal interval (no study checked this on its own; NOT MEASURED). No skill over persistence on three of four signals
  in the dataset benchmark.
* **`intelligence/prediction.py PredictionEngine` (both modes).** Layer A damped Holt with irregular timestamps (`phi 0.78` per 10 s); Layer B ridge-identified thermal RC fitted from the history of
  that mode (accept only inside physical bounds and after a 70/30 chronological holdout vs zero-model, `_fit_thermal_rc`); Layer C ridge AR(3) activated only when it beats persistence by 8 % on a
  chronological holdout; Layer D selector with empirical conformal residual quantiles (P90 of absolute residuals) once enough verified forecasts exist. Physical forecasts are labelled
  not validated; simulation intervals are labelled "split-conformal calibrated on synthetic rollouts". Consumers: `api/diagnostics_routes.py -> intelligence/prediction`, Page 4/8 consumers
  (NOT traced here beyond grep). Cost: NOT MEASURED.
* **Consumers of `analysis/prediction.py`.** `analysis/pipeline.py`, `analysis/workbench.py`, `analysis/workflow.py`, `analysis/lab.py`, `analysis/evaluation.py`, `analysis/sim_evaluation.py`
  (forecast scoring), `simulation/scenarios.py`, `intelligence/prediction.py _sim_c2_bundle`. SIMULATION only.

### 2.5 Edge Neural AI and acoustic autoencoder: `backend/torqva/edge_ai/*`

* **Algorithm.** edge_feat_v1 (`features.py`, `schema.py`): 1024 INMP441 words at 16 kHz (64 ms), DC removal, symmetric Hann, 22 features (dbfs, crest, zcr, kurtosis, centroid, flatness, entropy, rolloff,
  14 band powers in dB from bin edges (2, 4, 6, 8, 12, 16, 24, 32, 48, 64, 96, 128, 192, 288, 512), bin width 15.625 Hz); silent windows give NaN and Q_NO_SIGNAL, clipped windows Q_CLIPPED. Model:
  standardise with the artifact normalizer, clip to +-6, concatenate normalised rpm (23 inputs), dense autoencoder, MSE reconstruction; per-regime threshold for four speed bins
  (150, 900, 1500, 2100, 3001 rpm); score = mse / threshold; states UNAVAILABLE, NOT_RUNNING, NORMAL, SUSPECT, ANOMALY with 4 windows to enter and 6 below 0.85 to exit
  (`scoring.py`; the python twin of `edge_ai.cpp`). The score is an unfamiliarity measure, not a fault probability.
* **Artifacts.** `edge_ai/artifacts/ea-0.1.0` (stage `synthetic_prototype`, dims [23, 8, 3, 8, 22], 449 parameters, INT8 736 bytes, firmware header generated, `firmware_integrated: true`) and
  `ea-sim-0.1.0` (stage `simulation_reference`, [23, 96, 24, 96, 22], 9,166 parameters, INT8 10,832 bytes, `firmware_integrated: false`, never exported). Both carry
  `schema_fingerprint 5ca24b1f...`; `registry.load` refuses a mismatched schema fingerprint.
* **Training.** ea-0.1.0: healthy synthetic sessions only (15,000 train and 3,000 val windows; 300 train, 60 val, 40 calib sessions, `seed 7`, 70 epochs, denoise sigma 0.05, wall 5.8 s, torch 2.7.1).
  Thresholds = P99.5 of per-regime healthy **validation** scores (60 sessions). ea-sim-0.1.0: simulated acoustic windows derived from `MotorSim` summaries (9,600 train, 2,400 val windows, 255 epochs).
  Faults never enter training; they appear only in dev and test splits (metadata `integrity_notes`).
* **Fact, stated precisely.** ea-0.1.0 was **observed running on RIG-1 on 5 Dec** (image 3.3.2, reporting model `ea-0.1.0` and about 16,000 inferences; source
  `docs/reports/physical_validation/RPM_LOSS_20261205_ANALYSIS.md:21`). It has **never been timed on the chip**, it was **trained on synthetic data only**, and no physical accuracy figure exists
  (Edge report sec. 42.3: "measured feature and inference time on the ESP32-S3 ... physical detection accuracy" all remain unchecked). `registry` lifecycle marks `physically_deployed` only when a device
  reports the version. Which 3 to 5 Dec source changes are on the board is NOT VERIFIED (same document).
* **Cost.** Host Python only, from the artifact metadata, labelled "NOT ESP32-S3 timing": ea-0.1.0 feature extraction 0.0622 ms, INT8 inference 0.0012 ms per window; ea-sim 0.0711 ms and 0.0105 ms.
  Firmware build size from the report: RAM 90,152 / 327,680 B, flash 1,017,649 / 3,342,336 B (compile result, not a runtime measurement).
* **Accuracy evidence (synthetic).** Frozen `test_main` (410 sessions / 22,000 windows): neural INT8 AUROC 0.912, FPR 0.0184, recall 0.711, onset 44/50; per-regime Mahalanobis (same 22 features)
  AUROC 0.923; multisensor fusion 0.990. `test_shift` (microphone gain and noise shift): statistical FPR 0.1117 vs neural 0.0153. `test_fresh` (525 sessions, protocol frozen before scoring):
  neural INT8 0.930, statistical 0.928, healthy sessions falsely alarmed neural 0/190, statistical 5/190. Simulation reference `sim_test` (196 sessions): neural INT8 0.971 vs a speed-aware
  level/crest baseline **0.981**. (`TORQVA_EDGE_NEURAL_AI_IMPLEMENTATION_REPORT.md` sec. 14, 42.4, line 154; stored JSON `evaluation.json`, `fresh_evaluation.json`.)
* **Limitations.** Healthy-window FPR 1.8 % against the 0.5 % calibration target (report); looseness AUROC 0.756 and recall 0.544 at severity 0.35; ambient-noise bursts raise alarms; the INT8 regime-0
  threshold is 0.864 vs 0.422 for FP32 in the artifact (`metadata.thresholds`), i.e. quantisation roughly doubles the low-speed noise floor; absolute-level features (dbfs, band dB) make it sensitive to
  microphone gain (only `test_shift` probes this, on synthetic shifts); `features.py` docstring says "(B, 20)" while `N_FEATURES` is 22 (stale text, harmless).
* **Consumers.** `api/edge_ai_routes.py`, `edge_ai/service.py` (`DEVICE_VERSION`, `SIM_VERSION`), `edge_ai/evidence.py`, `edge_ai/acoustic.py` (display), `intelligence/anomaly.py _edge_digest`,
  `intelligence/diagnostics.py`, `intelligence/prediction.py`, `intelligence/investigation.py`, `intelligence/recovery.py`, `intelligence/copilot_edge.py` (all read the evidence summary). Modes: PHYSICAL
  (ea-0.1.0 from the board, or host twin on captures) and SIMULATION (ea-sim-0.1.0). Inference at runtime is numpy-only (`Int8Model`); torch and onnx are imported lazily for training/export,
  scikit-learn only in `pipeline.py` and `workflow.py`.

### 2.6 Feature extraction and preprocessing

* **Simulation windows.** `MotorSim` emits one 1 s `Window` (rpm, setpoint, duty, voltage, current, power, housing, ambient, vib_rms, v1x, v2x, v3x, vhf, ...). `features()` is the single feature function
  for the detector (AI_BASELINE.md sec. 5). Dataset rows pass through `sim_evaluation.row_to_window` (missing -> NaN, with a docstring claiming the detector treats NaN as invalid; true for `BaselineDetector`, **false
  for the Adaptive subclass**, W1).
* **Normalisation.** Per-bin z-scoring inside the detector (data-derived scale with absolute and relative floors); no cross-bin scaling, so a mean shift of the operating point is handled only by the
  bin structure. Edge AI: global mean/std from healthy training, clipped to +-6.
* **`intelligence/measurements.py`.** Source-classified readings (MEASURED, DERIVED, SIMULATED, COMMANDED, STALE, UNAVAILABLE), freshness limits 2 s (fast) and 5 s (slow), no zero fill, `power` reclassified
  as DERIVED, firmware `vibration` labelled std-dev of total acceleration (not vib RMS); heating rate and speed stability derived with minimum point/span rules. It is a good fit for the "missing value" policy:
  it never substitutes values, but the downstream **simulation** detector does not share that policy (W1).
* **Physical vs simulation feature gap.** The physical device measures no `vib_rms`, `v1x`, `v2x`, `v3x`, `vhf` (physical_adapter.C1_REQUIRED, `measured_c1_window` lists a 5-signal subset that no
  runtime consumer calls: grep shows only the definition). A model trained on the 10 simulation features cannot be moved to physical mode without a different feature contract.

## 3. Duplication map: which algorithm serves which responsibility, per mode

| Responsibility | SIMULATION live pipeline | SIMULATION benchmark | SIMULATION workspace | PHYSICAL |
|---|---|---|---|---|
| Multivariate deviation from healthy | `AdaptiveBaselineDetector` (trained, per-bin) | the same class via `sim_evaluation` | **Page 2 shows that score** (`_latest_sim_c1`) and also computes its **own** Layer B rolling-history robust z / CUSUM / EWMA on `SIM_TRACKED` | none from C1; Page 2 Layers A to D with diagonal `sum z^2` (needs ACTIVE physical reference); page7 `robust_reference` |
| Acoustic deviation | `ea-sim-0.1.0` (host) shown as corroboration | `edge_ai` own evaluation | digest | `ea-0.1.0` on the board (and host twin) |
| Which implementation drives incidents | `analysis/pipeline.py` | n/a | **none** (Page 2 is passive: "never sends motor commands ... never creates blockers") | Page 2 (passive) + firmware protections |
| Fault diagnosis | `HypothesisModel` + `DiagnosticsModel` | scored in `sim_evaluation` | Page 5 reads `hm` | deterministic rules R1-R4 only |
| Intervention outcome | `InterventionPredictor` (noise-aware default) | scored (`score_forecast`) | Page 3 | none |
| Signal forecast | n/a | n/a | Page 3 `PredictionEngine` own layers; **plus** `InterventionPredictor` via `_sim_c2_bundle` (broken fallback, W3) | Page 3 own layers only |

Where two implementations serve one responsibility:

1. **Deviation detection in simulation: pipeline detector vs Page 2 Layer B.** Page 2 consumes the pipeline's multivariate score for Layer C but runs its own regime-bucketed rolling median/MAD
   statistic for Layer B. They are different models with different baselines (trained bin Gaussian vs the last 60 to 90 samples of the same session) and different floors (`ABS_SCALE_FLOOR` is
   defined twice with different values: `detection.py` has 4 features, `anomaly.py` 19, `REL_SCALE_FLOOR = 0.03` in both). The Page 8 benchmark (`intelligence/benchmark.py`, `AnomalyEngine.analyze_session` on
   synthetic rows from `gen_anomaly_rows`, scope SYNTHETIC) and the Engineering-Lab benchmark (`sim_evaluation`, `AdaptiveBaselineDetector` on engine datasets) therefore **score different
   algorithms on different data with different metrics**; nobody compares them.
2. **Signal forecasting in simulation: Page 3 layers vs `InterventionPredictor`.** `PredictionEngine` prefers `_sim_c2_bundle` when it returns data and otherwise uses Holt, thermal RC and ridge AR.
3. **Reference baselines in physical mode:** three different notions of "healthy reference": `references.py ReferenceRegistry` (mean/sigma and a held-out mean check), `learning_hub fit_reference`
   (per-bin median/MAD plus an applicability test), and `analysis/attestation.py` (simulation-only session references). Page 2 Layer B uses the first two.
4. **Mahalanobis**: three implementations (section 2.2), only one at runtime; the physical "multivariate" path is not Mahalanobis.
5. **Not duplicated** (the architect's premise to correct): `research/c1_robust.AdaptiveBaselineDetector` and `analysis/detection.BaselineDetector` are one lineage; `sim_evaluation`, `evaluation`
   and `pipeline` call the same fit and score code. The research candidates (`RobustBaselineDetector`, `StyleAwareDiagnosticsModel`, `build_conditional_variant`) are not wired into the live path except
   `noise_aware` (default) and `conditional`/`trend_conditional` via `TORQVA_C2_VARIANT`.

## 4. Physical blast radius (modules a Phase 2 change must not alter in place)

Serve PHYSICAL mode (so a V2 must be a **versioned, mode-selected alternative whose physical default is the current model**):

* `intelligence/anomaly.py` (all four layers, thresholds, `_robust_stats`, `ABS_SCALE_FLOOR`, the physical `d^2` rule, `model_version "torqva-anomaly-v2.0"`).
* `intelligence/prediction.py` (Holt, thermal RC, ridge AR, empirical conformal).
* `intelligence/measurements.py` (shared normaliser, both modes).
* `intelligence/references.py`, `intelligence/learning_hub.py`, `intelligence/recordings.py` (reference and learning governance).
* `intelligence/diagnostics.py` rules R1 to R4 and the shared coordinator, `intelligence/incidents.py`, `intelligence/recovery.py`, `intelligence/investigation.py` (partial).
* `edge_ai/` (features, schema, scoring, model, registry, artifacts `ea-0.1.0`), the compiled firmware header and `firmware/lib/torqva_core/edge_ai/*` parity twins. Changing `features.py` or `schema.py`
  changes the schema fingerprint and breaks the firmware parity tests and `registry.load`.
* `analysis/physical_adapter.py` (capability reporting; feeds `serial_bridge` and `device_routes`).
* `telemetry/device_state.py` and `safety/operating_policy.py` constants imported by Page 2 and 3.

Do NOT serve physical mode (simulation-only, free to version with a mode selector): `analysis/detection.py`, `research/c1_robust.py`, `analysis/hypotheses.py`, `analysis/diagnostics.py`,
`analysis/prediction.py`, `research/c2*`, `c4*`, `analysis/pipeline.py`, `analysis/evaluation.py`, `analysis/sim_evaluation.py`, `incident_pipeline/*`, `edge_ai ea-sim-0.1.0`.

Shared-by-both and therefore sensitive: `intelligence/anomaly.py` and `prediction.py` branch on `mode`. A simulation-only change inside them (for example Layer B in SIMULATION or `_sim_c2_bundle`) is
safe only behind `mode == "SIMULATION"` guards, with a test that the PHYSICAL payload is byte-identical (the existing pattern in the tests is NOT VERIFIED here).

## 5. Genuine weaknesses vs "a fancier algorithm exists"

### Genuine defects and miscalibrations (ranked)

| Rank | ID | Finding | Evidence |
|---|---|---|---|
| 1 | W1 | **Non-finite input handling differs between the control and the live subclass.** `BaselineDetector.score` returns `INVALID_INPUT` for a NaN feature; `AdaptiveBaselineDetector.score` (the class actually used) does not check and returns `status "OK", value nan, anomalous False`. In `pipeline._ingest` that window counts as "not anomalous" (it increments `clear_run`), i.e. missing data is read as evidence of health. `row_to_window`'s docstring claims the opposite. | reproduced in this audit: `BaselineDetector INVALID_INPUT None False` vs `AdaptiveBaselineDetector OK nan False` |
| 2 | W2 | **One non-finite steady fit window poisons a bin.** `fit` / `steady()` do not check feature finiteness; a single NaN `vib_rms` makes the bin mean non-finite and the threshold NaN; the bin then scores every window "OK, not anomalous". `fit_from_dataset` filters only the thermal regression inputs, not the detector fit. The frozen baselines contain no missing values (AI_BASELINE.md sec. 1), so no published number is affected, but any dataset with dropouts is. | reproduced: `bins [5] mean_finite False thr nan`, scoring a good window gives `OK nan False` |
| 3 | W3 | **Page 3 simulation C2 bundle is silently dead before the first hypothesis posterior.** `_sim_c2_bundle` builds `Posterior(uni, "uncertain", HYPS[0], uni[HYPS[0]], 0.0, len(o.buf))` (6 positional values) against a 5-field dataclass; `Posterior.__init__() takes from 3 to 6 positional arguments but 7 were given` (reproduced); the bare `except Exception: return None` hides it; `o.post` is None until the first ranking (`pipeline.py:70`). Effect: in the normal healthy simulation the Page 3 uses its statistical layers, not the calibrated C2 predictor, and nothing reports why. | reproduced via the constructor call |
| 4 | W4 | **Training-set threshold, no held-out calibration.** Threshold is the 99.5th percentile of in-sample scores times 1.5; same detector: FPR 0.079 train, 0.154 validation, 0.313 test (Baseline 1). The validation split is used for the hypothesis temperature and the forecaster, never for the detector threshold. | AI_BASELINE.md sec. 3 |
| 5 | W5 | **Noise regimes pooled and then trimmed as outliers.** Mixed 1x and 2x noise in one Gaussian per bin, then a 4-MAD trim that removed all 551 (B1) and 559 (B2) noisy windows in bin 5. Five noise-2.0 experiments carry 64.7 % of false flags (B1); `vhf` is the largest |z| in 1,090 of 1,104 false flags (B2). | AI_BASELINE.md sec. 3, 8 |
| 6 | W6 | **Thermal tracker accepted or rejected on sign only (`a > 0 and b > 0`).** B1 accepted `b = 3.3e-6` (no cooling identified; `thermal_resid` drifts, FPR rises from 0.15 to 0.61 with time in run); B2 rejected `b = -0.00123` and left `thermal_resid = 0` for every window, cooling_failure got 0 z-samples. The failure is reported in info but nothing stops the run. | AI_BASELINE.md sec. 3, 7a, 8 |
| 7 | W7 | **The steady gate hides most fault evidence.** 2,119 of 5,182 fault-active test windows (41 %) are TRANSIENT and unscored; 8 events have zero scored windows; the headline window recall 0.653 is over scored windows only (0.386 if unscored count as misses). | AI_BASELINE.md sec. 4 |
| 8 | W8 | **Physical multivariate rule is called a Mahalanobis distance but is diagonal `sum z^2` with a chi-square-like threshold that ignores correlation** (rpm, current, power, voltage are strongly coupled). Under independence the threshold already gives about 1.1 to 1.4 % per-sample exceedance (Monte Carlo); under correlation NOT MEASURED. | `intelligence/anomaly.py _layer_c_multisensor` (physical branch); Monte Carlo in this audit |
| 9 | W9 | **Hypothesis model: classes with fewer than 5 samples get probability 0 permanently; `posterior` ignores them and cannot say "unknown fault".** Temperature calibrated on 14 validation cases (Baseline 1), diagonal covariance, uniform prior, evidence capped at 8 windows. Overload 0/5 and sensor_fault 0/5 correct. | `hypotheses.py` fit/posterior; AI_BASELINE.md sec. 4 |
| 10 | W10 | **Interpolated bins reuse the nearer anchor's precision matrix** while mean, scale and threshold are interpolated, so scores between anchors mix two inconsistent models. Effect size NOT MEASURED. | `detection.py score`, `c1_robust.resolve_model` |
| 11 | W11 | **Fixed feature contract mismatch for two fault families.** Sensor drift 0/5 is structural for microphone drift (no audio feature in the detector) and DS18B20 drift only reaches `thermal_resid`. Bearing degradation: 0/5 detected in B2, 3 of its 9 scored windows flagged. | AI_BASELINE.md sec. 4, 8 |
| 12 | W12 | **Edge AI**: threshold set on 60 healthy validation sessions gives a measured healthy-window FPR of 1.8 % against a 0.5 % target; INT8 regime-0 threshold is 2x the FP32 one; looseness recall is the weak class; no physical data. | report sec. 14, `metadata.thresholds` |
| 13 | W13 | **Forecaster has no skill over persistence on rpm, vib_rms, current**, and its housing skill depended on a fitted thermal tracker (B1 0.68 vs 1.53, B2 1.525 vs 1.524). | AI_BASELINE.md sec. 4, 8 |
| 14 | W14 | **`rollback()` on an empty history raises** (`HypothesisModel.rollback`, `_hist.pop()` on an empty list, and `BaselineDetector.rollback` guards it). Minor. | code reading |

### Not weaknesses (improvement options, not defects)

* Gaussian, per-bin Mahalanobis is a standard, defensible model for 10 low-dimensional features; replacing it with a deep or boosted model is not justified by any evidence found.
* A diagonal Gaussian in z-space for hypothesis ranking is a reasonable, honest low-data model; a richer classifier would need more labelled events than the 5 per kind that exist.
* The edge model not beating the per-regime Mahalanobis baseline on `test_main` is a reported, honest result, not a bug.
* A fixed noise floor and conformal interval over three horizons is a design choice; better intervals are an upgrade, not a repair.

## 6. What a Phase 2 candidate plugs into

| Responsibility | Interface to implement | Where it is injected |
|---|---|---|
| Baseline detector | `fit(windows) -> int`, `score(w: Window) -> Score` (fields `value, threshold, anomalous, bin, status, contributions, z`), `steady(w)`, `bins` dict of `BinModel` (read by `_latest_sim_c1` for `prec`), `coverage()`, `rollback()`, `version`; the `isinstance(det, AdaptiveBaselineDetector)` checks in `pipeline.py` (`_defer_or_release`, reference proposal, `assess`) mean a non-subclass loses the Phase 8 reference and deferral logic | `Orchestrator(device, det, tt, hm, dm, pred, ...)` ctor args, built in `service._models_for` / `build_models` / `fit_engine_models` / `fit_from_dataset`; `sim_evaluation.run_models(rows, det, tt, hm, ...)` takes the same object |
| Thermal tracker | `fit(windows) -> bool`, `reset`, `update(w)` that writes `w.thermal_resid`, `fitted`, `.a`, `.b` (`prediction.py` and `diagnostics.py` read `.a`, `.b`) | same places |
| Hypothesis model | `fit(samples, priors)`, `posterior(zs, prior) -> Posterior`, `rollback`, `version`, `temp`, `ood_thr`, `mu`, `var`, `use_ood`; `calibrate_temperature(model, cases)`; the `Posterior` fields are read by `incident_pipeline/gate.py` | `Orchestrator.hm`; `sim_evaluation.fit_*` |
| Intervention predictor | `predict(post, st, action, target, H) -> Prediction`, `compare`, `trust`, `calibrate`, `q`, `coverage`, `version`, `calibrated` | `Orchestrator.pred`; `service` `c2_variant` switch (`TORQVA_C2_VARIANT`) |
| Edge model | an artifact directory `artifacts/<version>/` with `metadata.json` (needs `feature_version`, `schema_fingerprint`, `thresholds.int8`, `normalizer`, `status`, `architecture`, `host_timing_ms_per_window`, `dataset.provenance.origin`), `int8_model.npz` (layers `w{i}, b{i}, m{i}, scales`), `evaluation.json`; load by `registry.load(version)`; `service.SIM_VERSION` constant selects the simulation model | `HostEdgeEngine(R.load(SIM_VERSION))` in `edge_ai/service.py:387` |
| Mode selection | none exists for the simulation stack: `service._models_for(mode)` selects by **engine** (`compat_24v` vs `bench_12v`), not by "V1/V2". A model-version selector would be new code | `service._ensure_models`, `_models_for`, `warm_up` |

Interfaces that need no change for simulation-only work: `Window.features()` (add features only by extending `FEATURES`, which changes the z-vector dimension read by `HypothesisModel`, `_latest_sim_c1` and
the Page 2 decomposition, so a feature change is a coordinated change), `Score`, `BinModel`.

### Safe in simulation mode only

Everything in `analysis/*`, `research/*`, `edge_ai ea-sim` and the `mode == "SIMULATION"` branches of `intelligence/anomaly.py` and `intelligence/prediction.py`, provided the physical payloads are
unchanged and tests for the physical path still pass. Do not change `edge_feat_v1` / `schema.py`, the ea-0.1.0 artifact, the firmware header or the Page 2 and 3 physical branches.

## 7. Recommended Phase 2 candidates per responsibility (simplest first)

No candidate below has been implemented or measured; each is a proposal to be judged on the architect's frozen held-out split with the FPR cost stated.

**Anomaly detection (simulation).**
1. **Fix W1 and W2 first** (finiteness guard in `fit`, `steady`/`resolve_model`/`score`; fit-time rejection of non-finite rows with a counted reason). Not a model change; makes every later comparison honest.
2. **Held-out threshold calibration** (W4): keep the same Mahalanobis model, set the threshold on a disjoint validation split of healthy windows (and report `n` per bin), compare FPR train/val/test.
3. **Regime-conditioned baseline** (W5, AI_BASELINE.md Phase 2 item 1): per-bin, per-noise-regime (or noise-scale-estimated) baselines; drop the "trim as outlier" step for a known regime; or **speed-conditioned robust covariance** (median/MAD location, a robust or Ledoit-Wolf-style shrinkage written in numpy, speed as a smooth regressor on the mean instead of hard 300 rpm bins, which also addresses W10 and the empty bins at 600 to 900 rpm). Numpy only.
4. **Identifiable thermal tracker with a hard failure mode** (W6): coast-down segments plus acceptance bounds on `b` relative to the engine, and an error rather than silent `thermal_resid = 0`.
5. **Isolation Forest only if justified:** it needs scikit-learn (only in `backend/requirements-edge-ai.txt`), has no covariance structure or natural per-feature contribution for the Page 2 decomposition, and nothing here shows the unimodal Gaussian assumption failing within a bin once regimes are separated. A fair comparison is permissible offline; do not add it to the runtime path unless it beats (3) by a margin larger than the 35-event Wilson intervals. Any numpy-only reimplementation would have to be written and reviewed separately.

**Diagnosis.** Smallest step: add an explicit "unknown / not enough class evidence" outcome for unfitted classes (W9) and report per-class abstention; then a class prior from incident history only when real data exists; a full-covariance or low-rank class Gaussian is the next candidate; a gate-compatible `Posterior` object must be kept.

**Prediction.** Fix W3 (so the existing C2 bundle is reachable), then compare against persistence per signal with `trust()` abstention on rpm, vib_rms and current (W13: no skill today); `class_conditional` intervals (`c2cov_phase11_v2_final.json` chosen variant) are the evidenced option for coverage.

**Edge AI.** Simulation-only: a larger ea-sim is not needed (`sim_test`: the speed-aware level/crest baseline already beats the neural model, 0.981 vs 0.971); evaluate per-regime Mahalanobis (numpy ridge version) and a gain-invariant feature variant against ea-sim on a shifted test split. Physical: no change; measure on-chip timing and gather real captures before any new artifact.

## 8. Model registries and versioning

* **`edge_ai/registry.py`:** artifact directories under `edge_ai/artifacts/<version>/` with `metadata.json`, SHA-256 hashes of ONNX, INT8, header, a `compiled_model_hash`, a schema fingerprint check at load,
  a six-stage lifecycle (development_prototype to physically_deployed) that never marks `physically_deployed` without a real device reporting the version. The only true model registry in the repo.
* **Counters, not a registry:** `BaselineDetector.version`, `HypothesisModel.version`, `DiagnosticsModel.version`, `InterventionPredictor.version`; a `fit` increments the number and pushes the previous state to an in-memory
  `_history` for `rollback` (not persisted). They are logged into evaluation outputs (`sim_evaluation` `detector_version`, `evaluation.py` `model_versions`) and attestation records (`attestation.py` `detector_class`, `detector_version`).
* **Strings:** `intelligence/anomaly.py` `"torqva-anomaly-v2.0"` (+ `+ref-v<N>` and `+p7-<id>`), `PredictionEngine` `c2-sim-v<version>`, investigation `sim-gaussian-v<version>`, `ENGINE_VERSION` constants in
  `benchmark.py` and `investigation.py`.
* **Reference governance:** `research/c1_robust.ReferenceRegistry` (proposals, validated activation, rollback, append-only log; simulation); `intelligence/references.py` (physical, named operator);
  `intelligence/learning_hub.py` (candidate to validated to active, rollback, champion/challenger, session-grouped splits).
* **Gap for Phase 2:** the simulation stack has no persistent model registry, no content hash, no feature-contract fingerprint and no mode or version selector; a V2 detector would need a name, a hash of its
  parameters and training dataset id (the AI_BASELINE.md baselines already record dataset id and parameter hash), and a selector next to `service._models_for`.

## 9. Existing accuracy evidence index

* `docs/reports/simulation-engine-v2/AI_BASELINE.md` (Baselines 1 and 2, domain analysis, limitations) and `evidence/phase1_*`, `phase2_*` JSON.
* `docs/eval/c1_phase8_final.json`, `c1_phase8_selection.json` (adaptive baseline, simulated, seeds 9201 to 9212); `c2c4_phase10_*`, `c2cov_phase11*`, `c4cal_phase11_*`, `generalization_phase12_final.json`
  (all `data_provenance: SIMULATED`, warning "simulator uncalibrated"). Note `c4cal_phase11_final.json`: `chosen: null`, `adopted_on_validation: false`.
* `docs/reports/TORQVA_EDGE_NEURAL_AI_IMPLEMENTATION_REPORT.md` and `edge_ai/artifacts/*/evaluation.json`, `fresh_evaluation.json`, `verification.json` (synthetic).
* Physical accuracy evidence for any model: **none exists** (Edge report sec. 42.3; `learning_hub` docstring: no VERIFIED_PHYSICAL recordings).

## 10. Not verified

* Whether `DriftGuard` and `continual_update_allowed` have any runtime caller (only an import grep was done).
* The exact per-sample false-alarm rate of the physical `sum z^2` rule on real or recorded data; behaviour of the physical `robust_z` under correlated signals.
* Effect size of W10 (precision reuse across interpolated bins) and of the conformal-plus-spread interval (2.4).
* Cost of `DiagnosticsModel.expected_info_gain`, `build_models()` (minutes, not re-timed), and `PredictionEngine`; posterior cost is argued from code, not timed.
* On-chip Edge AI timing, memory and accuracy; which firmware source changes are on the board.
* That `StyleAwareDiagnosticsModel`, `RobustBaselineDetector`, `PersistenceConformalPredictor` have no runtime caller beyond the grep of `backend/torqva` (tests, scripts and the frontend were not searched).
* The tests that pin the physical payloads of `intelligence/anomaly.py` and `prediction.py` (not opened).
* Page 8 benchmark results (`anomaly_vs_thresholds`, `anomaly_ablation`) were not read; no number from them is quoted.

## 11. Files read and commands run

Read: `AGENTS.md`, `CLAUDE.md`, `backend/torqva/analysis/{detection,hypotheses,diagnostics,prediction,physical_adapter}.py` (full or major parts), `analysis/pipeline.py` (36-300, 420-440),
`analysis/sim_evaluation.py` (1-60, 134-160, 260-330), `analysis/evaluation.py` (43-92), `analysis/workflow.py` (header), `research/c1_robust.py` (1-80, 205-363), headers of `research/c2_robust.py`, `c2_conditional.py`, `c4_robust.py`, `c2c4_study.py`,
`intelligence/anomaly.py` (1-120, 820-870, 1284-1420, 1559-1800), `intelligence/prediction.py` (1-50, 191-378, 640-668, 1501-1537), `intelligence/diagnostics.py` (1-40, outline), `intelligence/measurements.py` (1-40, outline),
`intelligence/references.py` and `learning_hub.py` (headers and `fit_reference`), `intelligence/benchmark.py` (grep), `service.py` (74-75, 190-260), `edge_ai/{registry,features,scoring,schema}.py`, `edge_ai/model.py` (1-60 and outline),
`edge_ai/pipeline.py` (40-86), `edge_ai/sim_source.py` header, `edge_ai/artifacts/ea-0.1.0` and `ea-sim-0.1.0` `metadata.json`, `docs/reports/simulation-engine-v2/AI_BASELINE.md` (all), `CLOSURE_REPORT.md` (header),
`docs/reports/TORQVA_EDGE_NEURAL_AI_IMPLEMENTATION_REPORT.md` (sec. 14, 42.3, 42.4, line 154), `docs/reports/physical_validation/RPM_LOSS_20261205_ANALYSIS.md` (via grep), `docs/eval/*.json` (headline keys only).
Not opened in full: `docs/architecture/EDGE_AI_API.md` (listed, not read), `edge_ai/service.py`, `acoustic.py`, `workflow.py`, `parity.py`, `dataset.py`.

Commands run (all from `backend/` or the repo root, `PYTHONUTF8=1`, a few seconds each, no data written under `backend/data`):
1. `BaselineDetector` fit on 450 `compat_24v` windows: fit 0.0101 s, score 0.0133 ms per window, bins 3 to 7 with 90 windows each.
2. NaN scoring check, `BaselineDetector` vs `AdaptiveBaselineDetector` (W1).
3. NaN-in-fit check (W2).
4. `Posterior(...)` with the `_sim_c2_bundle` arguments: `TypeError` (W3).
5. Monte Carlo of the physical `p + 2 sqrt(2p) + 3` threshold under independent standard normals (400,000 draws per p).
6. `HYPS` list: imbalance, looseness, overload, cooling_failure, supply_voltage, sensor_fault.

STOPPED here: awaiting the architect's frozen dataset and feature contract before any model development.
