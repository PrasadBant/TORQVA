# Model cards: Phase 2 AI/ML models

**SIMULATION PERFORMANCE - NOT PHYSICAL VALIDATION.** Every figure is from the `bench_12v` simulation (physics-2.1.0), scored on the frozen test set of `torqva-ai-bench-v1` unless stated; sources `FINAL_core_v1.json`, `FINAL_applied_v1.json`, `evidence/`. Figures are quoted from `REPORT.md` section 3, which `scripts/testing/p2c_verify_report_numbers.py` checks. No model here has a physical accuracy figure.

Status words:
- **ACTIVE runtime**: what the product runs in Simulation mode today.
- **EXPERIMENTAL**: exists only as a class the evaluation harness builds from `selection/*.json`. **Status: not promoted.** It does not run in the product.
- A "benchmark baseline" is the existing code fitted on the suite in order to compare; it is not what the product runs.

Generalisation limits common to all cards: `REPORT.md` section 7, "Generalisation limits". A condition outside a model's training domain must not be shown as a confident result.

## 1. Live service detector (ACTIVE runtime, fixed in Phase 2)

| | |
|---|---|
| Status | **ACTIVE runtime** in Simulation mode (`sim_evaluation.fit_live_bench_models`, fitted lazily on the first Simulation need and cached on disk; no boot-time fit) |
| Task | Flag anomalous windows of a running simulation scenario; feeds the incident pipeline |
| Domain | Nominal motor, zero load, the run's supply voltage |
| Training data | 12 healthy scenario runs of 480 s at 650 to 1750 rpm, seed 0: 5 760 windows. No thermal tracker fitted, no hypotheses fitted. Fit about 14.2 s on this laptop |
| Evaluation | Frozen test: healthy FPR 0.755 [0.714, 0.796]; event detection 0.028 [0.015, 0.044]; 74 of 458 events not assessable. The pre-fix version scored FPR 0.550 and event detection 0.017 on the same suite |
| In its own domain | After the fix: 15 of 10 719 healthy windows flagged (0.14 %), 0 of 18 healthy runs open an incident; imbalance, bearing, friction and misalignment flagged 1 to 2 s after onset; cooling degradation not flagged in 2 of 2 runs (`evidence/live_detector_sweep_after.json`) |
| Limitations | Outside the nominal motor at zero load it flags most healthy windows. A scenario with a changed load, noise level or motor parameters is outside the domain. Cooling and sensor faults effectively undetected |
| Not verified | Behaviour on any physical rig |

## 2. Existing detector, hypothesis model, thermal tracker (ACTIVE runtime code; benchmark baselines)

| | |
|---|---|
| Status | **ACTIVE runtime** code in the product; the suite rows are a **benchmark baseline** (the same code fitted on the suite train split) |
| Domain | Per-speed-bin Gaussian detector; six-hypothesis diagnosis model; thermal tracker |
| Training data (baseline) | Detector on 48 261 healthy windows of 354 train sequences; hypotheses on 258 train events (cooling failure: 3 samples). The product's own hypothesis signatures are fitted on the 24 V research engine and transferred to the 12 V engine |
| Evaluation (baseline, frozen test) | Detection: FPR 0.0019 [0.0005, 0.0040], event detection 0.426 [0.359, 0.495], 41 of 458 not assessable. Diagnosis: 136 confident, accuracy 0.978 when confident, coverage 0.383, macro F1 0.512, ECE 0.029 (n=142) |
| Limitations | Healthy FPR out of distribution 0.246 to 0.478 (all shifts 0.478). Cooling failure never diagnosed (0 of 87). The thermal tracker fit is rejected on this engine; the in-sample threshold is unstable on development data |
| Status | not promoted (nothing replaced it) |

## 3. Transient-aware regime detector, no `vhf` (EXPERIMENTAL)

| | |
|---|---|
| Status | **EXPERIMENTAL, not promoted.** `backend/torqva/analysis/candidates/anomaly.py`, selection `selection/anomaly.json` |
| Task | Window anomaly detection, scoring transient windows the existing detector skips |
| Domain | The suite's motors, speeds 500 to 1750 rpm, load 0 to 0.03 N·m, ambient 18 to 28 C. Drops `vhf`, which is not verified on the device |
| Training data | Suite train split (400 experiments), 50 397 fit windows; threshold calibrated on the cal split |
| Evaluation | Healthy FPR 0.0016 [0.0008, 0.0027]; event detection 0.496 [0.425, 0.575] (227 of 458); 0 not assessable; latency median 8 s, p90 59 s; paired gain over the existing detector +0.070 [+0.040, +0.102]; healthy-transient FPR 0.0049 against 0.0041 |
| Limitations | **The 95 % event-detection target is NOT met.** Cooling degradation 4 of 93, sensor drift 14 of 65. Healthy FPR out of distribution: 0.265 (motor), 0.492 (operating), 0.609 (all shifts). Window recall over scored windows is lower than the existing detector's (0.533 against 0.605) |
| Not verified | Physical rig; the live pipeline |

## 4. Full-covariance diagnosis with an unknown outcome, no `vhf` (EXPERIMENTAL)

| | |
|---|---|
| Status | **EXPERIMENTAL, not promoted.** `analysis/candidates/diagnosis.py`, `selection/diagnosis.json` |
| Task | Name the fault class of a detected event, or abstain, or answer unknown |
| Domain | Six classes: imbalance, looseness, overload, cooling failure, supply voltage, sensor fault; events the detector flags |
| Training data | Suite train split; cooling failure had 3 training samples |
| Evaluation | 355 single-hypothesis test events: 137 confident, 0.993 accurate when confident, coverage 0.386 [0.337, 0.438], 25 abstained, 183 never reached because detection missed them; macro F1 0.523, balanced accuracy 0.428, ECE 0.031 (n=162). The gain over the existing model is within noise |
| Limitations | Recall by class: imbalance 0.956, looseness 0.677, overload 0.400, supply voltage 0.441 (existing model 0.475), sensor fault 0.093, cooling failure 0.000 (predicted once, wrongly). Unseen fault mixes: macro F1 0.533 against 0.463; unknown returned on 2 of 11 simultaneous-fault events (existing model: none); sensor faults 41 of 41 missed. Unknown does not reliably catch a new fault resembling a known class. Probabilities concentrate above 0.9 |
| Not verified | Physical rig; v1x/v2x/v3x availability from the device |

## 5. Persistence plus split-conformal forecaster (EXPERIMENTAL) and the existing forecaster (ACTIVE)

| | |
|---|---|
| Status | Persistence plus conformal: **EXPERIMENTAL, not promoted** (`analysis/candidates/forecast.py`). The existing forecaster stays in the product |
| Task | Forecast rpm, vibration, current and housing temperature, 1 to 30 s ahead, with 90 % intervals |
| Training data | Calibrated on the cal split with per-experiment blocks |
| Evaluation | Test coverage: rpm 0.900 to 0.907, vibration 0.896 to 0.903, current 0.888 to 0.899, housing 0.916 to 0.917 (over-covers); housing bias -0.49 to -1.87 C |
| Limitations | Out of distribution: rpm coverage 0.82 to 0.86 on unseen motors; housing coverage 0.54 to 0.55 with bias down to -3.5 C. No remaining-useful-life claim. The existing forecaster produced no forecasts in the final run, so there is no test comparison against persistence |

## 6. Recovery verification: incident pipeline (C5), Recovery page (Page 6), criteria v2

| | |
|---|---|
| Status | C5 and Page 6 shipped criteria: **ACTIVE runtime**, both retained. Page 6 criteria v2: **EXPERIMENTAL, not promoted, not an improvement** |
| Evaluation | 64 frozen-test episodes, 8 per class. Final verdict correct: C5 34 / 64 (0.53 [0.41, 0.65]); Page 6 shipped 20 / 64 (0.31 [0.21, 0.43]); v2 22 / 64 (0.34). False recovery 0 / 56 for all three |
| Limitations | Neither engine recognises a worsening (0 of 8) or a recurrence (0 of 8). Page 6 never declares a full recovery (8 of 8 missed); C5 missed 2 of 8. v2 flips verdicts more (0.63 per episode against 0.39) |
| Open decision | Which verdict the workspace shows (owner) |

## 7. Investigation (C4, information-gain test selection) (ACTIVE runtime)

| | |
|---|---|
| Status | **ACTIVE runtime**, retained unchanged; a bench-fitted outcome model was rejected |
| Evaluation | 190 frozen-test episodes; the detector flagged 90; 90 of 90 were identified correctly before any test, so the engine ran no tests (0 tests) |
| Limitations | A ceiling effect: it does not show that test selection helps. Cooling and sensor faults never reach investigation because detection misses them |

## 8. Edge Neural AI (ea-0.1.0, ea-sim-0.1.0) (ACTIVE where deployed; retained)

| | |
|---|---|
| Status | Retained unchanged; **not re-evaluated** on the suite (the suite carries `sound_dbfs` only, the models need 22 `edge_feat_v1` audio features) |
| Training data | Synthetic only (existing evidence); ea-0.1.0 ran on RIG-1 on 5 Dec, its on-chip latency never measured |
| Evaluation | Host timing only, not ESP32-S3: ea-0.1.0 449 parameters, 736 bytes, median 0.041 ms, p95 0.048 ms; ea-sim-0.1.0 9 166 parameters, 10 832 bytes, median 0.054 ms, p95 0.076 ms. Host p95 varies by about 30 % between runs. ea-sim INT8 AUROC 0.971 against 0.981 for a level/crest baseline |

## 9. Thermal tracker v2 (EXPERIMENTAL, unused)

`analysis/thermal_v2.py` adds an rpm term and loud rejection. **Not used by any selection; the existing tracker is unchanged.** Smoke check only: bench b 4.53e-3, R² 0.95. No evaluation on the suite.

## Not benchmarked in Phase 2

Recommendations and Continuous Intelligence (continuous learning) were retained and **not benchmarked**; designs are in `AUDIT_APPLIED.md`. The Copilot was out of scope.
