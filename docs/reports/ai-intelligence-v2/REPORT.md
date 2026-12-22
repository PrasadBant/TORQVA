# Phase 2: AI/ML intelligence engineering, before-and-after evaluation report

**SIMULATION PERFORMANCE - NOT PHYSICAL VALIDATION.** Every number here comes from the bench_12v simulation engine (physics-2.1.0) and was measured in this
phase. No physical-rig result exists for any model in this report. The hardware stayed disconnected: no serial port, motor command, firmware change, flash or
OTA. Phase 2 is a software and research milestone, not proof of industrial diagnostic reliability; the closure status is in `CLOSURE_REPORT.md` section 13.

Supporting documents in this directory:
- `AUDIT_CORE.md`, `AUDIT_APPLIED.md`: the module-by-module audit.
- `ROOT_CAUSE.md`: root causes and ablations, including the live defect in section 7.
- `DATA_PROTOCOL.md`: the frozen suite, the split guard and the feature contract.
- `CORE_MODELS.md`, `APPLIED_MODELS.md`: development (validation) results.
- `MODEL_CARDS.md`: one card per model, active runtime or experimental, with domain and limits.
- `BENCHMARK_INDEPENDENCE.md`: which evidence is spent, and the protocol for any new evaluation.
- `selection/`: the pre-registered selections and their checksums.
- `evidence/`: compact result files committed with the code.

## 0. Outcome at a glance, including what did not work

**Two different things are reported here and must not be confused.**
- **ACTIVE runtime.** What the product runs today in Simulation mode: the existing models, plus the live service detector, which Phase 2 fixed. It is fitted on the nominal motor at zero load. On the frozen suite it gives healthy FPR 0.755 and event detection 0.028 (section 3.1).
- **EXPERIMENTAL candidates.** The selected candidates exist only as classes the evaluation harness builds from `selection/*.json`. **None is promoted; none runs in the product.** Every "Selected" figure below is a harness figure on simulated data.

Results, in the order they were measured, successes and failures together:

| Topic | Outcome (frozen test set unless stated) |
|---|---|
| Event detection, experimental candidate | 0.496 [0.425, 0.575] (227 of 458 events). The 95 % research target is **NOT met** |
| Paired gain over the existing detector | +0.070 [+0.040, +0.102]: 38 events the existing detector missed, 6 the other way |
| Healthy false-positive rate, in distribution | 0.0016 for the candidate, 0.0019 for the existing detector (target 5 % met) |
| Healthy false-positive rate, out of distribution | 25 to 61 % for both detectors; **poor**, unusable without refitting |
| Active live detector on the suite | FPR 0.755, event detection 0.028; outside its fitted domain |
| Cooling degradation detection | 4 of 93 events; effectively undetected |
| Diagnosis | Confident on 137 of 355 events, 0.993 accurate when confident; abstains on 25; 183 events never reached because detection missed them |
| Prediction | Persistence plus conformal intervals; coverage 0.89 to 0.92 in distribution; breaks down out of distribution for housing temperature |
| Recovery verification | Incident pipeline 34 / 64 correct against 20 / 64 for the Recovery page; neither recognises a worsening or a recurrence |
| Investigation | 90 of 90 flagged episodes were already identified before any test: a ceiling effect, so the benefit of test selection is **not shown** |
| Physical validation | **None.** Every figure is simulation performance |

## 1. What was found

1. **A live defect shipped in Phase 1 (`ROOT_CAUSE.md` §7), now fixed.**
   - In Simulation mode the incident pipeline's detector flagged every window of a healthy bench run. It was fitted on a bare engine at 13.4 V; scenarios run at 12.0 V.
   - With Simulation's default auto-approval, the pipeline opened incidents and slowed a healthy motor from 1500 to 737 rpm.
   - The same probe on a worktree of `ce3be2e` gives identical output, so this was already on `main`.
   - After the fix, on the live path: 15 / 10 719 healthy windows flagged (0.14 %), 0 / 18 healthy runs open an incident.
   - Imbalance, bearing, friction and misalignment are flagged 1 to 2 s after onset. Cooling degradation was not flagged in either of its two runs.
2. **The benchmark never measured the product's detector.** The Phase 1 evaluation fitted its own detector from a dataset's train split, while the live service fitted a different one (Phase 2 now scores both).
3. **The workspaces run different code from the benchmark.**
   - The Anomaly Detection page also runs its own rolling-statistics layer (Layer B). Scored on the same validation data it flags about 80 % of healthy windows; it was fed only part of its inputs (`AUDIT_CORE.md`, `CORE_MODELS.md`).
   - Recovery has two verdict engines that disagree: the incident pipeline's (C5) and the Recovery page's (Page 6).
4. **The thermal-feature change between Baseline 1 and Baseline 2 is the acceptance rule, not the engine.**
   - The B1/B2 swing comes entirely from whether the thermal tracker's b > 0 check passed.
   - With the tracker held fixed, the two baselines are indistinguishable.
   - The fit fails because it omits friction heating; adding an rpm term gives a stable b (`ROOT_CAUSE.md` §1).
5. **`vhf` caused most noisy-condition false alarms** in the Phase 1 datasets. It is also not verified on the device, so every selected model drops it.
6. **The in-sample threshold is unstable** (development data, `CORE_MODELS.md`). The existing detector's healthy FPR changed from 0.0996 to 0.0008 between two halves of the same training set. The selected detector gave 0.0007 and 0.0009 on the same halves.
7. **B1/B2 false-positive rates are not comparable with the new suite** (`ROOT_CAUSE.md` §6). On the B2 spec, replicate datasets gave 0.001 and 0.205. Phase 2 claims no FPR improvement over the Phase 1 baselines.
8. **Confirmed code bugs, fixed in place, each with a test that fails on the old code:**
   - a NaN input was scored as healthy (W1);
   - one NaN window disabled a whole speed bin (W2);
   - the Failure Prediction page's call into the calibrated forecaster raised a swallowed `TypeError` (W3);
   - rollback with no history crashed (W14).

   A byte-for-byte test shows the PHYSICAL `/prediction/state` payload unchanged.
9. **Benchmark code wrote into real Physical stores. Repaired and isolated since; some records are irrecoverable (`CLOSURE_REPORT.md` sections 2 and 13).**
   - First finding: a Performance Evaluation ablation arm built its learning engine with no store path, which falls back to `backend/data` outside pytest. That path was fixed, with a test.
   - Second finding, after that fix: on 21 Dec at 18:14 a bench-harness clock (epoch about 1.8e9) wrote four real stores (recovery, investigations, prediction, recommendations), including a revision of a real PHYSICAL recovery record. The stores were repaired and the fallback removed, with subprocess tests.
   - The residue in your `backend/data/continuous_intelligence.json` (active model `MDL-PHY-0001`, seed 5, 20 bench datasets) is quarantined: the 20 bench models can never be activated, and Physical mode has no active model.

## 2. Evaluation design

- **Suite `torqva-ai-bench-v1`:**
  - Splits by experiment: train 400, val 200, cal 200, frozen test 400 (119 911 windows, 458 fault events), and four 150-experiment out-of-distribution roles (`ood_motor`, `ood_operating`, `ood_faults`, `ood`).
  - Seeds are disjoint from each other and from every earlier dataset.
  - Size was chosen from a measured learning curve: 400, the point where window F1 and event recall stop rising.
  - About 252 MB, stored outside the repository in `Downloads/Torqva-data/phase2/suite`, backed up with verified SHA256SUMS in `Downloads/Torqva-backups/ai-intelligence-v2/`.
- **Leakage controls:**
  - Candidates see one experiment's rows in time order under an opaque id with a seeded time offset; no experiment id, scenario or noise setting.
  - Generator imbalances (noise and profile by class, the onset prior) were measured and corrected.
  - A weaker elapsed-time prior remains and is reported per 60 s bin.
- **Guard:**
  - The code refuses `test` and `ood*` without a final flag, and refuses a repeat access.
  - Every final access is logged. Each guarded role was opened exactly once, in one run (`ACCESS_LOG.jsonl`: 5 core lines, 2 applied lines).
- **Pre-registration:** selections were made on val, thresholds calibrated on cal (never both on one split), and hashed in `selection/SHA256SUMS` before the final run. The product baseline arms (`live_shipped`, `live_fixed`) were added after selection and before any guarded access.
- **Metrics:**
  - One FPR definition for every comparison: all healthy windows, unscored counted as no alarm.
  - Cluster-bootstrap 95 % intervals over experiments.
  - Paired comparisons on the same events.
  - Events with no scored window are reported as not assessable, never silently dropped.

## 3. Results on the frozen test set (single access)

### 3.1 Anomaly detection

| Detector | Healthy FPR [95 % CI] | Event detection [95 % CI] | Not assessable | Latency median / p90 | False alarms per healthy hour |
|---|---|---|---|---|---|
| Existing detector, suite-fitted (existing code, fitted on the suite train split) | 0.0019 [0.0005, 0.0040] | 0.426 [0.359, 0.495] | 41 / 458 | 9 s / 62 s | 0.07 |
| Live service detector as shipped (`ce3be2e`) | 0.550 [0.501, 0.598] | 0.017 [0.006, 0.031] | 220 / 458 | 65 s / 136 s | 24.2 |
| Live service detector after the fix (ACTIVE runtime) | 0.755 [0.714, 0.796] | 0.028 [0.015, 0.044] | 74 / 458 | 60 s / 128 s | 24.5 |
| **Selected (EXPERIMENTAL, not promoted): transient-aware regime detector, no `vhf`** | **0.0016 [0.0008, 0.0027]** | **0.496 [0.425, 0.575]** | **0 / 458** | **8 s / 59 s** | **0.0** |

- **Paired over the same 458 events,** the selected detector's gain over the existing detector is **+0.070 [+0.040, +0.102]**. It found 38 events the existing one missed and missed 6 that it found.
- **The gain holds on every OOD role:**

  | Role | Gain [95 % CI] |
  |---|---|
  | ood_motor | +0.236 [+0.157, +0.331] |
  | ood_operating | +0.125 [+0.053, +0.201] |
  | ood_faults | +0.053 [+0.023, +0.087] |
  | ood | +0.120 [+0.057, +0.195] |

- **Healthy-transient FPR** is 0.0041 for the existing detector and 0.0049 for the selected one.
- **Window recall over scored windows** is lower for the selected detector (0.533 vs 0.605), because it scores transient windows the existing detector skips.

**Per fault kind, events detected:**

| Fault kind | Existing | Selected |
|---|---|---|
| bearing degradation | 24 / 74 | 31 / 74 |
| cooling degradation | 3 / 93 | 4 / 93 |
| excess friction | 25 / 57 | 30 / 57 |
| mechanical looseness | 69 / 82 | 80 / 82 |
| rotor imbalance | 50 / 56 | 53 / 56 |
| sensor drift | 13 / 65 | 14 / 65 |
| supply fluctuation | 36 / 66 | 43 / 66 |

**By severity, events detected:**

| Severity | Existing | Selected |
|---|---|---|
| 0–0.35 | 44 / 116 | 44 / 116 |
| 0.35–0.55 | 65 / 121 | 72 / 121 |
| 0.55–0.75 | 51 / 137 | 69 / 137 |
| 0.75–1.0 | 35 / 84 | 42 / 84 |

**Out of distribution, every detector is unusable without refitting.** Healthy FPR [95 % CI]:

| Role | Existing | Selected |
|---|---|---|
| ood_motor | 0.246 [0.180, 0.311] | 0.265 [0.200, 0.335] |
| ood_operating | 0.429 [0.366, 0.499] | 0.492 [0.429, 0.557] |
| ood (all shifts) | 0.478 [0.411, 0.538] | 0.609 [0.543, 0.672] |
| ood_faults | 0.0008 | 0.0012 |

`ood_faults` uses the training motors and ranges, so only its fault mix is new; that is why its FPR stays low.

**The research targets (event recall ≥ 95 %, window FPR ≤ 5 %) were not both reached. The 95 % event-recall target is NOT met by any detector:**
- The FPR target is met on in-distribution data by the existing and the experimental detector. It is not met out of distribution (0.25 to 0.61) and not met by the active live detector (0.755).
- Event recall is 0.496 for the best detector, which is experimental and not promoted; 0.426 for the existing detector; 0.028 for the active live detector.
- Cooling degradation (4/93) and sensor drift (14/65) dominate the misses. Thermal faults are slow, and the thermal tracker fit is rejected on this engine.

**The live-service rows score the product's own detector.**
- The fix makes default scenarios correct: 12.0 V, nominal motor, zero load (section 1).
- On the suite the fixed live detector does worse than the suite-fitted one: FPR 0.755. It is fitted on the nominal motor at zero load, and the suite varies motor parameters, load (0–0.04 N·m) and noise (0.6–2.0).
- A user who changes load, noise or motor parameters in a scenario moves the run outside the live detector's fitted domain. This is the largest remaining weakness on the product path.

### 3.2 Fault diagnosis

Scope: 355 test events with exactly one mapped hypothesis.

| Model | Confident | Accuracy when confident | Coverage: confident / scored [95 % CI] | Abstained | Not reached (missed detection) | Macro F1 | Balanced accuracy | ECE |
|---|---|---|---|---|---|---|---|---|
| Existing hypothesis model | 136 | 0.978 | 0.383 [0.334, 0.435] | 6 | 205 | 0.512 | 0.417 | 0.029 (n=142) |
| **Selected (EXPERIMENTAL, not promoted): full-covariance with an unknown outcome, no `vhf`** | **137** | **0.993** | **0.386 [0.337, 0.438]** | **25** | **183** | **0.523** | **0.428** | **0.031 (n=162)** |

Confusion matrix of the selected model. Rows are the truth; the columns are the decision.

| truth \ decided | imbalance | looseness | overload | cooling | supply | sensor | abstain | not decided | missed |
|---|---|---|---|---|---|---|---|---|---|
| imbalance | 43 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 2 |
| looseness | 0 | 44 | 0 | 0 | 0 | 0 | 10 | 9 | 2 |
| overload | 0 | 0 | 18 | 0 | 0 | 0 | 4 | 0 | 23 |
| cooling failure | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 87 |
| supply voltage | 0 | 0 | 0 | 1 | 26 | 0 | 8 | 1 | 23 |
| sensor fault | 0 | 0 | 0 | 0 | 0 | 5 | 3 | 0 | 46 |

Per-class recall of the selected model:

| Class | Recall | Existing model |
|---|---|---|
| imbalance | 0.956 | 0.911 |
| looseness | 0.677 | 0.646 |
| overload | 0.400 | 0.378 |
| cooling failure | 0.000 | 0.000 |
| supply voltage | 0.441 | 0.475 |
| sensor fault | 0.093 | 0.093 |

- **Precision is 1.0 for every class except cooling failure**, which was predicted once, wrongly.
- **The gains over the existing model are within noise.** The real changes are more explicit abstention (25 vs 6) and fewer confident errors: 1 of 137 against 3 of 136.
- **Most errors happen upstream.** The event was never detected in 183 of 355 cases.
- **Unseen fault mixes (`ood_faults`).** Macro F1 is 0.533 for the selected model against 0.463.
  - Overload-mapped events decided correctly: 13 / 22 against 8 / 22.
  - Of 11 simultaneous-fault events, the selected model returned unknown on 2; the existing model returned unknown on none.
  - Sensor faults are never detected (41 / 41 missed, both models).
  - The unknown outcome does not reliably catch a new fault whose signature resembles a known class.
- **Calibration.** Probabilities concentrate above 0.9.
  - Existing model: 140 of 142 decisions in the top bin.
  - Selected model: 136 of 162 in the top bin (confidence 0.994, accuracy 0.993). The other 26 spread over 0.4–0.9 and are under-confident there (confidence 0.46–0.86, accuracy 0.5–1.0, 1–8 decisions per bin).
  - The ECE says little with this concentration.

### 3.3 Prediction

- **Selected: persistence plus split-conformal intervals,** 90 % target, calibrated on cal with per-experiment blocks. On validation, the existing forecaster equalled persistence for rpm, vibration and current, and was marginally worse for housing temperature: MAE difference +0.004 to +0.037 °C with CIs excluding 0 (`CORE_MODELS.md`). So the simpler model was selected.
- **Test coverage, horizons 1–30 s:**

  | Signal | Coverage |
  |---|---|
  | rpm | 0.900–0.907 |
  | vibration | 0.896–0.903 |
  | current | 0.888–0.899 |
  | housing | 0.916–0.917 (over-covers) |

- **Housing bias** is −0.49 to −1.87 °C; persistence lags a warming motor.
- **Out of distribution,** coverage holds for vibration and current (0.88–1.00). It falls for rpm on unseen motor parameters (0.82–0.86 on `ood_motor`) and collapses for housing (0.54–0.55 on `ood_motor` and `ood`, bias down to −3.5 °C).
- **Not measured.** The existing forecaster produced no forecasts in the final run, so it has no test comparison against persistence. No remaining-useful-life claim is made: the suite has no independent degradation trajectories for that.

### 3.4 Recovery verification

64 frozen-test episodes, 8 per scenario class.

| Engine | Final verdict correct [95 % CI] | False recovery | Missed recovery | Confident verdict where abstaining is correct | Verdict flips per episode |
|---|---|---|---|---|---|
| Incident pipeline (C5), unchanged | 34 / 64, 0.53 [0.41, 0.65] | 0 / 56 | 2 / 8 | 0 / 24 | 0.31 |
| Recovery page (Page 6), shipped criteria | 20 / 64, 0.31 [0.21, 0.43] | 0 / 56 | 8 / 8 | 8 / 24 | 0.39 |
| Page 6, criteria v2 (candidate) | 22 / 64, 0.34 | 0 / 56 | 8 / 8 | 8 / 24 | 0.63 |

- **Neither engine declares a false recovery.** Neither recognises a worsening (0/8) or a recurrence (0/8).
- **Criteria v2 is not an improvement.** It gains the unchanged-fault class (0 → 6 of 8) but loses the partial class (4 → 0 of 8), and its verdicts flip more. The shipped criteria stay the default.
- **On this evidence C5 is the more reliable verdict in Simulation mode.** Which one the workspace should show is your decision.

### 3.5 Investigation

- **Frozen test, 190 episodes.** The detector flagged 90; cooling and sensor faults never reached investigation.
- **Every flagged episode was already identified correctly before any test** (90/90 [0.96, 1.00]), so the engine ran no tests.
- **This is a ceiling effect.** It does not show that information-gain test selection helps, because nothing was left to resolve on these faults.
- **The earlier dev conclusions came from the broken live detector.** A bench-fitted outcome model looked necessary, and 17 of 145 posteriors looked confident and wrong. Both disappeared once the detector was fixed (`APPLIED_MODELS.md`).

### 3.6 Edge Neural AI

- **Retained unchanged; not re-evaluated on the suite.** The suite rows carry `sound_dbfs` only, while the Edge models need the 22 `edge_feat_v1` audio features.
- **Host timing** (numpy INT8 reference, this laptop, NOT ESP32-S3):

  | Model | Parameters | Bytes | Median | p95 |
  |---|---|---|---|---|
  | ea-0.1.0 | 449 | 736 | 0.041 ms | 0.048 ms |
  | ea-sim-0.1.0 | 9 166 | 10 832 | 0.054 ms | 0.076 ms |

  These are from a re-run on 21 Dec, 3 000 calls each (`scripts/simulation/p2_core_edge_timing.py`). The development run in `CORE_MODELS.md` gave 0.042 / 0.065 and 0.056 / 0.065. Host p95 varies by about 30 % between runs.

- **Existing evidence is synthetic only.** ea-sim INT8 AUROC is 0.971 against 0.981 for a level/crest baseline; quantisation costs ea-sim more than ea-0.1.0. ea-0.1.0 ran on RIG-1 on 5 Dec, but its on-chip latency was never measured.
- **No physical artifact, schema or firmware was touched.**

### 3.7 Cost

Host, idle laptop (`evidence/inference_latency.json`):

| Model | Detect per window, median / p90 | Classify per episode | Fit | Pickled size |
|---|---|---|---|---|
| Existing | 0.020 / 0.023 ms | 0.22 ms | 15.7 s | 11.7 KB |
| Selected detector | 0.012 / 0.012 ms | — | 5.3 s | 16.0 KB |
| Selected diagnosis | 0.011 / 0.012 ms | 0.89 ms | 8.0 s | 27.3 KB |
| Live service detector fit | — | — | 14.2 s (about 20 s under load) | — |

- **The live fit is lazy, not a boot step.**
  - `warm_up()` is gone: `main.py` no longer fits anything at start. The simulation models are fitted on the first Simulation need, under a per-key lock, and cached on disk in a versioned store (`backend/torqva/sim_model_store.py`). `GET /simulation/models/status` reports `not_initialised`, `fitting`, `ready` or `failed` without starting a fit.
  - Measured on this laptop while other agents shared the CPU (`evidence/startup_measurements.json`, `scripts/simulation/p2c_startup_measure.py`):

    | Case | Before (boot-time `warm_up()`) | After |
    |---|---|---|
    | Idle Physical boot, 90 s: CPU seconds | 52.53 | 10.58 |
    | Peak RSS | 418.4 MB | 126.6 MB |
    | `GET /me` p95 / max latency | 138.5 / 2 337.8 ms | 26.9 / 79.3 ms |
    | Time to ready | 2.45 s | 2.64 s |
    | First Simulation start, cold cache | | 37.41 s, 40.61 CPU s |
    | First Simulation start, warm cache | | 10.93 s, 14.86 CPU s |

  - Physical mode fits no simulation model after the change (recorded in the file).
  - NOT MEASURED (the file says so): peak memory and route latency during the cold fit, an idle machine, the cost of the research set under the cache, power-plan effects.
- **No new dependency.** Runtime code uses numpy only; scikit-learn stayed optional. Isolation Forest was not needed: candidates (c) and (d) left no gap.

## 4. Algorithms: retained, improved, evaluated, rejected

| Responsibility | Decision | Evidence |
|---|---|---|
| Anomaly detection (simulation evaluation) | **Selected, EXPERIMENTAL, not promoted**: transient-aware regime detector, threshold calibrated on cal, no `vhf` (`backend/torqva/analysis/candidates/anomaly.py`) | +0.070 paired event recall, the same FPR, a stable threshold, every event assessable |
| Anomaly detection (live service) | **Fixed**: fitted on healthy scenario runs at the run's supply | §1 item 1; the live-path test |
| | Rejected: same 4-anchor fit at the right supply (80/595 flagged); every 150 rpm on the bare engine (97–100 % flagged) | `ROOT_CAUSE.md` §7 |
| Anomaly candidates | Rejected: (b) cal quantile 0.995 (unstable k: 35.0 vs 0.75); (c) and (d) with estimated noise regimes (lower recall or more false alarms); Page 2 Layer B as a detector (80 % healthy flagged); Isolation Forest (not needed) | `CORE_MODELS.md` |
| Thermal tracker | **Improved as a new version** (`analysis/thermal_v2.py`: rpm term, loud rejection); not used by any selection; the existing tracker is unchanged | smoke check: bench b 4.53e-3, R² 0.95 |
| Fault diagnosis | **Selected, EXPERIMENTAL, not promoted**: full-covariance class Gaussians with an explicit unknown outcome, no `vhf` | mixed, all within noise: higher confident accuracy (0.993 against 0.978) and macro F1 (0.523 against 0.512), more abstention (25 against 6); lower supply-voltage recall (0.441 against 0.475), marginally higher ECE (0.031 against 0.029) and unknown on 2 of 11 simultaneous-fault events on unseen mixes, where the existing model returned unknown on none |
| | Rejected: diagonal covariance (macro F1 0.330) | `CORE_MODELS.md` |
| Prediction | **Selected, EXPERIMENTAL, not promoted**: persistence plus conformal; the existing forecaster is retained in the product | equal or better MAE, honest intervals |
| Recovery | **Both retained unchanged**; criteria v2 rejected | §3.4 |
| Investigation | **Retained unchanged**; bench-fitted outcome model rejected (needed only by the broken detector) | §3.5 |
| Edge AI | Retained, not re-evaluated | §3.6 |
| Recommendation, continuous learning | Retained, **not benchmarked in this phase** | §6 |

**No model was promoted, in either mode.** The product still runs the existing models, except for the fixed live-detector fit. The selected candidates exist as
versioned classes the final-run harness constructs from `selection/*.json`. Wiring a candidate into the live pipeline is a separate change and needs your
approval. Physical mode is unchanged throughout.

## 5. Reproducibility evidence

- **Baseline 2 reproduces exactly on the final tree:** content hash `5ab1109d…f028`, byte-identical files, zero result differences. A golden test pins a small dataset and two evaluation digests.
- **The suite, the applied episode sets and the final results are backed up** with SHA256SUMS that verify, in `Torqva-backups/ai-intelligence-v2/{torqva-ai-bench-v1, applied, final_runs}`.
- **The final results** record the code hashes of the harness, feature contract and final-run script, plus the access-log lines.
- **The raw per-experiment outputs** (`FINAL_core_v1.raw.json.gz`, 21 MB, SHA256 recorded in the results) allow any statistic to be recomputed without reopening the test set.
- **Determinism:** fixed seeds throughout; bootstrap seeds are 20250101 to 20250103.

## 6. Not done in this phase

- **Recommendation benchmark** (paired forked plant) and **continuous-learning benchmark** (drift, contamination, rollback, forgetting).
  - Designed in `AUDIT_APPLIED.md` §7, not run.
  - The only evidence for these modules is the existing Performance Evaluation suites: scripted telemetry against the PHYSICAL engines on a fake bridge.
- **A runtime model selector.**
  - Selections are recorded and constructible; nothing selects them at runtime.
  - The simulation stack still has no persistent model registry (only Edge AI has one).
- **Copilot.**
  - It cannot see the new results through its evaluation context, which reads only `diag.benchmark.state`; it can answer from these documents through retrieval.
  - Adding the documents exposed a retrieval defect: an out-of-scope question could be answered from a loosely matching table row. It is now fixed generally in the Copilot code, not by rewording documents: scope classification (`copilot_support.classify_scope`), weighting of research reports by their banner, and a monetary-evidence requirement. The original table labels are back.
  - A new benchmark, `docs/eval/copilot/gold_p2c_v1.json`, has results under `docs/eval/copilot/results/p2c_v1_*` (no language model used). Dev subset before the fix: 11 / 20 correct, 9 of 11 unanswerable items abstained, 4 wrong answers. After: 15 / 20 correct, 11 of 11 abstained, 3 wrong answers; answerable items correct 4 / 9 (44.4 %) after, 3 / 9 before, so answering is still weak. Held-out subset, scored once after the last change: 15 / 19 correct, 11 of 11 abstained, 1 wrong answer, answerable correct 4 / 8. These are small sets; the held-out aggregate is spent. Benchmark question text is not quoted in these documents.
  - A retrieved chunk can still lose this report's simulation-only banner, which is a §18 boundary risk; the banner weighting reduces it and was not measured in the application.
  - `heldout-v2` stays as it was.
- **Fault classes nothing detects.** The thermal tracker fit is rejected on this engine, so cooling failure is effectively undetectable. Sensor faults are mostly undetected.
- **Page 6 recovery** still never declares a full recovery: its thermal criterion and demand-shift rule were not changed.

## 7. Remaining weaknesses and physical-validation requirements

- **The live detector covers only the nominal motor at zero load.** Scenarios with a changed load, noise level or motor parameters fall outside it (§3.1).
- **Out-of-distribution robustness is poor for every detector.** Healthy false-positive rate is 25–61 %: 25–27 % on unseen motor parameters, 43–49 % on unseen operating conditions, 48–61 % with all shifts together (existing and experimental detector, section 3.1). See "Generalisation limits" below.
- **Diagnosis hypothesis signatures are fitted on the 24 V research engine and transferred to the 12 V engine.** This holds for the live service; the selected candidate is fitted on bench data instead.
- **Physical validation needs** recorded rig sessions with known healthy and induced-fault states, at several speeds and loads, with the sensors the models read: vibration harmonics v1x/v2x/v3x, current, voltage and housing temperature.
  - Whether v1x/v2x/v3x are available from the device is NOT VERIFIED.
  - Until then, no model here has any physical accuracy figure.
- **Decided at final approval** (`CLOSURE_REPORT.md` section 13):
  - the `MDL-PHY-0001` residue is quarantined;
  - in Simulation the incident pipeline is the recovery authority;
  - Page 2 Layer B stays the Physical detector and is supporting evidence in Simulation;
  - no candidate is promoted;
  - `analysis/learning.py` stays.

### Generalisation limits

These limits apply to every model in this report, active or experimental. They are measured on simulation only.

- **Active runtime detector.** It is fitted on the nominal motor at zero load, at the run's supply voltage. Outside that domain it flags most healthy windows (suite healthy FPR 0.755). A run with a changed load, noise level or motor parameters is outside it.
- **Experimental detector and diagnosis.** They were fitted on one family of motors, speeds (500 to 1750 rpm), loads (0 to 0.03 N·m) and fault types. On unseen motor parameters or operating conditions the experimental detector flags 25 to 61 % of healthy windows, no better than the existing one.
- **Diagnosis.** Calibrated abstention exists, but it does not reliably catch a new fault whose signature resembles a known class, and simultaneous faults on unseen mixes were returned as unknown in 2 of 11 cases. **A condition the model was not trained on must not be shown as a confident diagnosis.** The application should show "outside the validated domain" or "unknown", not the nearest known fault.
- **Prediction.** Coverage holds near 0.9 only inside the training domain; housing-temperature coverage falls to 0.54 on unseen motors.
- **Cooling and sensor faults** are effectively undetected (4 of 93 and 14 of 65 events).
- **Nothing here is physical.** No figure transfers to the rig without recorded rig sessions (below).

**Implemented since: `SimDomainNotice`** (`frontend/src/shared/SimDomainNotice.jsx`, testid `sim-domain-notice`, mounted in `TorqvaApp` for the Simulation-mode views workflow, diagnostics, predictions, tests, interventions, recovery, learning and evaluation). It states that results are simulation-only, shows the validated domain of the live detector, flags a run outside that domain (the incident pipeline then reports insufficient evidence and takes no corrective action by itself), and shows the model state from `GET /simulation/models/status`. Browser verification: see the closure report.

Places in the application where these limits belong (the list made before the notice existed; the notice covers the eight intelligence views, the rest remain open): the Anomaly Detection page (domain of the active detector, per-run "inside / outside validated domain" badge); the Diagnostic Workflow and Investigation pages (unknown / outside-domain state, never the nearest class); the Prediction page (interval validity note, housing-temperature caveat); the Recovery Verification page (which engine is shown, and that worsening and recurrence are not recognised); the Recommendations page (simulation-only, derived from unvalidated diagnoses); the Continuous Intelligence page (model status "not promoted"); the Performance Evaluation page and its "Applied results" tab (active versus experimental labels, the out-of-distribution table); Simulation Mode scenario setup (a warning when load, noise or motor parameters leave the live detector's fitted domain); and the AI Copilot (answers that quote these figures must keep the simulation-only label). Model cards: `MODEL_CARDS.md`.

## 8. Verification run for this report

Every number in §3 is re-read from `FINAL_core_v1.json`, `FINAL_applied_v1.json` and `evidence/inference_latency.json` by `scripts/testing/p2c_verify_report_numbers.py` (186 figures compared with the report text; run it again after any edit to §3). Its first run found five transcription errors, now corrected: the as-shipped live detector's healthy FPR lower bound (0.501, was 0.502) and event recall (0.017, was 0.018); the `ood_operating` existing FPR (0.429, was 0.430); the `ood` existing FPR lower bound (0.411, was 0.412); and the live detector fit time (14.2 s, was 14.4 s). Exceptions, not checked by the script:
- the Edge timing, re-measured as stated;
- the development-data results cited to `CORE_MODELS.md`.

Two claims written from memory were wrong and are corrected above:
- the diagnosis coverage label;
- the out-of-distribution diagnosis bullet.

### Final verification (after the correction pass, 21 Dec 2026)

Backend suite, run in 20 non-overlapping file-level batches by `scripts/testing/p2c_batched_pytest.py`, each in its own pytest process, no xdist; outputs in `Torqva-data\phase2\correction\batched_pytest_final\` (manifest, JUnit XML per batch, `summary.json`):

| Check | Result |
|---|---|
| Collected / executed / unexecuted | 2585 / 2585 / 0 (no duplicates, none outside the manifest) |
| Passed / failed / skipped / errors | 2582 / 2 / 1 / 0 |
| Peak RSS of a pytest process tree / total time | 927 MB / 1243 s |
| Skipped | 1: a POSIX permission-bit test that does not apply on Windows |
| Failed 1: `test_repo_integrity.py::test_this_repository_passes_every_integrity_check` | Fails only because the new files are untracked; with them added to a temporary git index, `check_repo_integrity.py` reports 0 errors and `test_repo_integrity.py` passes 53 of 53 |
| Failed 2: `test_torqva_sim_datasets.py::test_job_done_progress_and_result` | Intermittent: `j["created"] <= j["started"] <= j["finished"]` raised `TypeError` because `started` was None after `wait()` returned DONE (batch 18, under load). Re-run alone: passed. It also passed in the earlier full run. NOT root-caused; the job manager sets `started` only when the worker begins, so a race between `wait()` and the worker is the suspect |
| Vitest | 85 files, 1015 tests passed |
| `vite build` | passed |
| Browser, isolated stack (ports 8032/5191), Simulation mode | Model-status lifecycle, notice, out-of-domain run with no automatic speed change, RecoveryAuthority card, Anomaly "which detector" line, Applied results labels ("experimental, not promoted", "ACTIVE runtime in Simulation"), Copilot money question declined with an incident open: PASS. `backend/data` hashes unchanged (0 added, 0 removed, 0 changed of 2 154 files). No non-GET device, serial, OTA or provisioning request |
| Browser, Copilot research question | Labelled as a research report, but the retrieved passage was a Phase 1 baseline figure (a different detector), not the selected detector's 0.0016: label right, content wrong. Open |
| Not verified | The Copilot with a language model (the review stack ran without one); the cause of two earlier browser "Failed to fetch" errors on a run started during a model fit (not reproduced through the Vite proxy: the call returned 200 after 21.0 s while other requests stayed under 0.2 s) |

### History: results recorded before the correction pass (superseded)

Earlier table (backend: 2468 collected at that time; kept as history only):

| Check | Result |
|---|---|
| Full backend suite | **Stopped at 1296 of 2468 by Claude Code for low system memory**, not by a test. Of the 1296, 2 failed; both were fixed and their files re-run (below) |
| `test_repo_integrity.py` | 53 passed (with untracked Phase 2 files staged in a temporary index; the failure in the full run was the untracked-file check) |
| `check_repo_integrity.py` | 0 errors |
| Copilot and retrieval files (`copilot*`, `p1_p7_rag_integration`, `p78_copilot`) | 305 passed at that time; the retrieval defect noted in §6 is being fixed separately |
| Unrun files touched by Phase 2 (every `p2_*`, `sim_*`, prediction, recovery, recommendation, incident, investigation, performance evaluation, Physical intelligence, workflow, workbench, physics, studio, twin replay) | 600 passed |
| Not run since the stop | About 560 tests: serial, Wi-Fi, OTA, LAN, provisioning, RFID, recording, firmware-contract, telemetry. Phase 2 changed none of their code |
| Vitest | 1004 passed (82 files), including a test that renders the committed evidence file |
| `vite build` | passed |
| Browser end-to-end on the isolated review stack | **NOT RUN** (memory pressure) |
| Code graph | `graphify update .` and the manifest save done |
