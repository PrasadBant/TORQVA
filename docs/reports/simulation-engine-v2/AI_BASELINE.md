# Simulation Engine V2: AI evaluation baseline and domain analysis

All results here are **simulation performance, not physical validation**. Nothing in this analysis touched a serial port, the motor, firmware or
the device bridge. Every number comes from a command named next to it; anything not measured says NOT MEASURED. No threshold was changed, no
model was retrained into the repository, no experiment was excluded.

Two baselines are kept apart and never overwritten:

| Label | Engine | Bench ramp | Status |
|---|---|---|---|
| **Baseline 1 (Phase 1)** | `physics-2.0.0` | 30 %/s | frozen, measured 20 Dec 2026. Section 1 to 7 |
| **Baseline 2 (Phase 2 engine)** | `physics-2.1.0` (ramp follows the deployed firmware, 300 %/s) | 300 %/s | measured 21 Dec 2026: section 8 |

## 1. The Phase 1 baseline, verbatim (`physics-2.0.0`, ramp 30 %/s)

Evaluation spec (`analysis/sim_evaluation.py` `run_evaluation`, the script `evidence/phase1_baseline_eval_spec.py`, mode `both`, `fit_budget` small, `fit_source` dataset):
200 experiments, `duration_s` 300, `base_seed` 4242, `recovery_fraction` 0.4, noise profiles `nominal` 1.0 and `noisy` 2.0, all other
`DatasetSpec` fields at their defaults (speed 600 to 2000 rpm, load 0 to 0.03 N m, severity 0.3 to 0.9, supply 12 V, ambient 20 to 25 degC, fault ramp 10 s,
split 0.6 / 0.2 / 0.2 by experiment, stratified by class). Dataset id `simds_ca92698c1aa1`, engine `physics-2.0.0`, parameter hash
`c4d71711ab670a0bb622e6ff0dad82bc3630231db7852692a68cf389c9c1b5c1`, 60 000 telemetry rows, none invalid, none missing. Classes: healthy and seven fault
kinds, 25 experiments each (15 train, 5 validation, 5 test). **Test split: 40 experiments, 12 000 windows, 35 fault events.**

| Metric | As deployed (compat_24v-trained research models) | Engine-fitted (same classes, refit on the train split) |
|---|---|---|
| Window false-positive rate | 1.00 | 0.313 |
| Window F1 / precision / recall | 0.438 / 0.280 / 1.000 | 0.595 / 0.547 / 0.653 |
| Event recall | 0 / 35 | 16 / 35 (0.457) |
| Detection latency | none (no detection) | median 7 s, mean 36.5 s, p90 97 s (n = 16) |
| Classification | 0 of 30 (all missed) | 11 / 11 correct when confident; 11 / 30 of all events (3 abstained, 1 not decided, 15 missed) |
| Recovery | not eligible (nothing detected) | 2 of 7 returned to normal (5 never cleared) |
| Housing forecast MAE vs persistence | 1.54 vs 1.53 degC | 0.68 vs 1.53 degC |
| Housing forecast interval coverage | 0.001 | 0.73 |
| Alarm episodes (test) | 25, all false (19.9 per healthy hour) | 22: 16 true, 6 false (4.1 per healthy hour) |

The housing forecast row is the healthy-origin group (172 origins). Over all 320 origins the engine-fitted figures are MAE 0.737 vs persistence 1.471,
coverage 0.713. Source of the numbers: `evidence/phase1_baseline_eval_physics-2.0.0.json` (the result file produced on 20 Dec by the same spec; the script in `evidence/` is that script made argument-driven); the
counts below were reproduced independently by `scripts/simulation/eval_domain_analysis.py` (1 657 false flags in 5 292 scored held-out negatives for the engine-fitted
detector; 4 530 scored, 4 530 flagged for the deployed one: identical to the result file).

Statistical caveat (computed, Wilson 95 %): event recall 16/35 has an interval of 0.305 to 0.618; classification 11/30, 0.219 to 0.545; recovery 2/7, 0.082 to 0.641.
Each fault kind has 5 test events. Window-level rates use autocorrelated 1 s windows from 32 experiments, so they carry far less information than the window count suggests (section 4).

Reproducibility: the Baseline 1 result, its domain analysis and the spec script are in `docs/reports/simulation-engine-v2/evidence/`
(`phase1_baseline_eval_physics-2.0.0.json`, `phase1_baseline_domain_analysis_physics-2.0.0.json`, `phase1_baseline_eval_spec.py`). Dataset `simds_ca92698c1aa1`, manifest content hash
`e35ca0aa91e45373f80fadf607f6553cf3bb5da59ac24a2b480d13d432eb1305`. **The 15 MB physics-2.0.0 dataset cannot be regenerated** (that engine code was superseded before it was committed), so it is preserved outside the repository in a checksum-verified backup. Location, checksums, seeds, schema and models are in `BASELINE_DATASETS.md`, which records Baseline 2 the same way; Baseline 2 was regenerated from the committed engine with an identical content hash. The domain-analysis numbers of sections 2 to 6 were computed from that dataset while a copy existed.

## 2. Training versus simulation domain

What the as-deployed models were fitted on (`analysis/evaluation.py build_models`, reproduced by the script: refitting a detector on the regenerated data gives bins, means and thresholds identical to
the deployed detector, `training_data_reproduced_exactly: true`):

* detector and thermal tracker: **450 healthy windows**, `MotorSim(0)` in the `compat_24v` mode, 90 s at each of 900, 1200, 1500, 1800, 2100 rpm; 90 windows per bin, bins 3 to 7 (300 rpm wide);
* hypothesis model: 6 hypotheses x 4 severities x 2 seeds x 2 speeds (1200, 1800 rpm), signed z-vectors of flagged windows (320 samples per hypothesis, 294 for supply voltage);
* forecaster: calibrated on 216 intervention cases, then the noise-aware wrapper.

Operating conditions, driven windows (script output, `engine_levels_driven_windows`):

| | compat_24v training | bench_12v healthy (all 25 healthy experiments, 7 500 windows) |
|---|---|---|
| Supply / bus voltage | 23.47 to 23.81 V (median 23.65) | 7.17 to 11.50 V (median 9.95; the supply sags through the 2.44 ohm path) |
| Duty | 19.5 to 47.1 % | 15.2 to 70.0 % (REGULAR cap 70 %) |
| Current | 0.80 to 1.58 A | 0.19 to 1.97 A |
| Power | 20.2 to 35.7 W | 2.1 to 14.3 W |
| Speed | 894 to 2105 rpm | 0 to 1838 rpm (setpoints 770 to 1910) |
| Housing | 22.0 to 28.1 degC, ambient fixed 22.0 | 21.9 to 47.8 degC, ambient 20.0 to 24.9 |
| vib_rms | 0.019 to 0.111 g | 0.017 to 0.058 g |

Per-feature shift, steady windows in the same 300 rpm bin (the script's `domain_mismatch_deployed_tracker_on_bench`; bins 3, 4 and 5 are the only ones present in both; compat_24v has no bin 2 and the bench
never reaches bin 6). Shift = (bench mean minus compat mean) / compat std; KS = two-sample Kolmogorov-Smirnov statistic. Bench `thermal_resid` here uses the deployed thermal tracker, as the as-deployed mode does.

| Feature | Shift in compat std (bins 3 / 4 / 5) | KS (bins 3 / 4 / 5) |
|---|---|---|
| voltage | -465 / -539 / -444 | 1.00 / 1.00 / 1.00 |
| duty | +144 / +118 / +152 | 1.00 / 1.00 / 1.00 |
| thermal_resid | +286 / +300 / +429 | 0.997 / 0.996 / 0.997 |
| power | compat std is 0 (a deterministic function of the setpoint), bench 7.2 to 9.0 W against 20.2 to 28.0 W | 1.00 |
| i_per_krpm | -12.1 / -16.6 / -15.8 | 0.97 / 0.80 / 1.00 |
| vhf | +7.6 / +7.5 / +7.4 | 1.00 / 1.00 / 1.00 |
| v1x | +6.0 / +4.7 / +2.2 | 0.98 / 0.71 / 0.72 |
| vib_rms | +4.5 / +1.1 / -2.7 | 0.84 / 0.46 / 0.83 |
| v2x, v3x | +1.0 to +3.0 | 0.43 to 0.79 |

Effect on the deployed detector (script `as_deployed`): on the 4 530 scored healthy held-out windows the score divided by the threshold has min 507, median 1 015, max 3 051; **every window is flagged**
in every bin (bins 3, 4, 5: 622, 1 836, 2 072 of 100 %). Median absolute z by feature on bench healthy windows: duty 30.0, thermal_resid 29.1, power 21.4, voltage 20.0, i_per_krpm 5.3,
vhf 4.9, vib_rms 4.0; v1x 0.28, v2x 0.46, v3x 0.50. The as-deployed result is therefore a statement about a 24 V model scored on a 12 V plant (duty, voltage, power and thermal_resid sit 100 or more compat standard deviations away), not about the detector's skill. The result file's "event recall 0 / 35" carries no information on diagnosis.

Coverage of the deployed bins: bins 3 to 7 (900 to 2400 rpm) were trained, but the dataset's speed range is 600 to 2000. Windows with setpoint below 900 rpm have no bin (`UNLEARNED_BIN`: 762 healthy held-out
windows); the bench never gets steady above about 1800 rpm (section 5), so bins 6 and 7 never score.

## 3. Calibration of the engine-fitted baseline: why the false-positive rate is 0.313

How the baseline is set (`BaselineDetector._fit_bin`, read from source): per 300 rpm setpoint bin, steady windows only (|rpm - setpoint| < 3 % of the setpoint, minimum 30 per bin); outliers beyond
**4 MAD of the median in any feature are trimmed**; mean and std (floors 3 % of the mean, plus absolute floors for duty, thermal_resid, voltage and i_per_krpm); covariance shrunk 0.1 toward identity;
**threshold = 99.5th percentile of the training Mahalanobis scores x 1.5**. `fit_from_dataset` fits it on the train split's healthy windows (every window of the 15 healthy train experiments and the pre-onset windows
of the faulty ones): 120 sequences, 15 403 windows, bins 2 to 5 with 3 204, 2 759, 2 323 and 1 199 fitted windows.

Measured on the frozen dataset (script `engine_fitted`):

* **False-positive rate by split, same detector**: train 0.079 (14 122 scored negatives), validation 0.154, test 0.313. By phase and noise scale on the test split: healthy experiments with noise 1.0: 0.150; with noise 2.0: **0.995**; faulty experiments before onset
  with noise 1.0: **0.000** (1 466 windows); with noise 2.0: 0.233; windows after a fault was removed: 0.356 (noise 1.0), 0.743 (noise 2.0).
* **Noise regime.** The dataset mixes `nominal` (noise scale 1.0) and `noisy` (2.0) experiments, half and half. Test false-positive rate by noise scale: **0.101 (noise 1.0) against 0.545 (noise 2.0)**.
  The high-frequency vibration feature is a clean function of the noise scale in this engine (held-out healthy `vhf` mean 0.01371 at noise 1.0 and 0.02083 at noise 2.0, std about 0.0004 to 0.0005 within each), so the
  two regimes are two separated clusters. The detector pools them into one Gaussian per bin. In bin 5 (1500 to 1800 rpm) the fit set holds 1 199 nominal and 551 noisy steady windows (69 % / 31 %); the 4 MAD outlier
  trim removed **all 551 noisy windows** (recomputed in the script: `outlier_trim_by_bin`; the removed count reproduces the fitted bin size 1 199 exactly) and left a nominal-only baseline. Noisy test windows in that bin then score a median 6.8 times the
  threshold (nominal 0.23): median absolute z of `vhf` 9.6. Bin 4: the trim removed 563 of 2 886 fit windows (383 nominal, 180 noisy), a mixed baseline; noisy windows score a median 1.16 times the threshold (nominal 0.44).
  Bins 2 and 3 keep both regimes (3 and 1 windows trimmed) and have FPR 0.001 and 0.000. By setpoint, noisy experiments at 1500 and 1600 rpm have FPR 0.996 and 1.000, nominal ones 0.000.
  **Five of the 32 test experiments with scored negatives (all noise 2.0, setpoints 1490 to 1610 rpm) have FPR above 0.9 and carry 1 072 of the 1 657 false flags (64.7 %).**
* **Thermal tracker.** The tracker fitted from the dataset has a = 0.0704 and b = 3.3e-6 per second: no cooling term was identified (the train runs are 300 s heating segments with no coast-down; `fit_engine_models` documents that a coast segment is
  needed). The bench thermal model is `R_th` 3.8 degC/W with `C_th` 55 J/degC (repository defaults: the same values are in `SimParams` at git HEAD, before V2, and in the current tree), a cooling rate 1/(R_th C_th) = 4.8e-3 per second; the deployed tracker (compat_24v) has a = 0.0120, b = 1.49e-3. The residual `thermal_resid` of the held-out negatives
  by time in the run (mean / std): 0 to 30 s 0.05 / 0.54; 30 to 60 s 1.12 / 1.01; 60 to 120 s 2.23 / 1.84; 120 to 200 s 2.62 / 4.65; after 200 s -2.57 / 7.96 degC. **The false-positive rate rises with time in run: 0.15, 0.16, 0.17, 0.37, 0.61.**
  The train fit set is short on late windows: only 9.8 % of the fit windows are at 200 s or later, against 28.9 % of the held-out negatives, because the faulty train experiments contribute only their pre-onset part (25 to 45 % of the run).
  `thermal_resid` has the largest absolute z in 583 of the 1 657 false flags; `vhf` in 1 069; the remaining five in 5.
* **Why even train is 0.079.** In-sample, windows from healthy experiments score 0.000 FPR at both noise levels, pre-onset windows 0.000 (noise 1.0) and 0.155 (noise 2.0, the trimmed bin), and **windows after a fault was removed 0.139 / 0.125**, which are not
  in the fit set by construction. So the in-sample figure measures regime coverage (trimmed noisy windows and post-fault thermal state), not threshold slack. On early-in-run nominal-noise windows the rule holds: pre-onset windows of noise 1.0 experiments, 0 of 3 753 (train),
  0 of 1 327 (validation), 0 of 1 466 (test); train healthy noise 1.0, 0 of 1 779. The 133 flags on the nominal-noise healthy test experiments (0.150) are late in the run (t 151 to 300 s, median 241 s), two experiments only (exp_00119, 112 flags; exp_00163, 21),
  and 130 of the 133 have `thermal_resid` as the largest absolute z.
* Refit size is not the limiting factor: 15 403 healthy windows, 120 sequences. The issues are regime pooling, the outlier trim, a thermal tracker with no cooling identification, and a fit set weighted toward early-in-run windows.

Not done on purpose: no feature ablation, no re-thresholding, no per-noise refit, no retraining. These are diagnoses; a Phase 2 change would be a new model with its own held-out evidence.

## 4. Fault-specific detection (engine-fitted, test split, 5 events per kind)

| Fault kind | Events detected | Window recall (scored fault windows) | Latency (n, median s) | Events with zero scored windows | Notes |
|---|---|---|---|---|---|
| rotor_imbalance | 5 / 5 | 0.984 (560 / 569) | 5, 5 | 0 | detected in every case, classified imbalance 5 / 5 |
| mechanical_looseness | 3 / 5 | 1.000 (608 / 608) | 3, 4 | 1 | the 2 misses: 1 840 rpm (zero scored windows) and 1 610 rpm with noise 2.0 (all 90 event windows scored, but the experiment was already flagged before the onset, FPR 1.00) |
| supply_fluctuation | 3 / 5 | 0.967 (413 / 427) | 3, 7 | 1 | e.g. 213 of 224 event windows unscored in one detected event (speed loss) |
| excess_friction | 3 / 5 | 0.949 (186 / 196) | 3, 95 | 2 | 596 of its 792 event windows (75 %) are unscored: the fault lowers speed beyond the 3 % steady gate |
| bearing_degradation | 1 / 5 | 0.375 (3 / 8) | 1, 96 | 2 | 8 scored windows in 650 event windows: the detector almost never sees it |
| cooling_degradation | 1 / 5 | 0.324 (231 / 713) | 1, 216 | 1 | slow thermal fault; the one detection took 216 s |
| sensor_drift | 0 / 5 | 0.000 (0 / 542) | none | 1 | sensors drifted in this test split: ds18b20 x3, inmp441 x2 (below) |

* **Unscored fault windows are the largest hidden case.** Of the 5 182 fault-active test windows, 3 063 were scored and **2 119 (41 %) were not** (all `TRANSIENT`: speed not within 3 % of the setpoint). The reported window recall 0.653 is over scored windows only;
  counting unscored windows as misses it is 2 001 / 5 182 = 0.386. Of the 19 missed events, **8 had zero scored windows during the fault** (all at setpoints 1 590 rpm and above) and cannot be detected by this detector by construction; 11 missed with some windows scored.
* Fault-free windows: 6 818 in the test split; 5 403 scored (5 292 negatives plus 111 inside the 10 s grace window that the scorer excludes), 1 415 unscored (`TRANSIENT`). The scorer's exclusions are: 160 grace windows (111 scored, 49 not), 0 link-fault windows (this dataset has no link faults). The 1 415 unscored fault-free windows include those 49.
* **sensor_drift 0 / 5 is structural for two of the five**: the INMP441 microphone (2 events) feeds no detector feature (`vib_crest`, `vib_dom_freq`, `sound_dbfs` are never used). The other three drifted the DS18B20 (housing), which reaches the detector only through `thermal_resid`,
  and none was flagged. No sensor-fault run drifted the Hall, INA219 or ADXL345 in this split.
* **Classification (engine-fitted, single-hypothesis events, 30)**: imbalance 5 correct of 5; looseness 3 correct, 2 missed; overload (excess_friction) 0 correct, 3 abstained, 2 missed; cooling_failure 1 correct, 4 missed;
  supply_voltage 2 correct, 1 not decided, 2 missed; sensor_fault 0 of 5 (all missed). "11 / 11 correct when confident" is the accuracy among decisions that passed the confidence gate; 19 of 30 events never reached a decision.
  The hypothesis temperature was calibrated on 14 validation cases (chosen temperature 32.0 from a grid of 1 to 256).
* **Forecast.** For `rpm`, `vib_rms` and `current` the model's mean absolute error equals the persistence baseline to 12 digits at every origin group (MAE 14.80 rpm, 0.0035 g, 0.0324 A): the forecaster adds no skill on those signals in this setup. Its skill is housing temperature only:
  healthy-origin MAE 0.677 vs 1.531 degC, faulty-origin 0.807 vs 1.402; interval coverage 0.728 and 0.695 (the evaluation states no coverage target: `interval_target` is None).

## 5. Sampling and preprocessing consistency

* Both engines produce 1 s windows (`manifest.sampling.window_s` 1.0 for the bench dataset; compat windows are 1 s) and the detector features are the same ten values from one function (`Window.features()`: vib_rms, v1x, v2x, v3x, vhf, i_per_krpm = current / max(rpm, 1) x 1000,
  duty, thermal_resid, voltage, power). Train and test both pass through `row_to_window` (dataset path) and `ThermalTracker` reset at the start of each sequence.
* CSV round trip: values are written with 6 decimals. Worst relative rounding at the 1st percentile of each feature: vib_rms 2.6e-5, v1x 4.3e-5, v2x 1.9e-4, v3x 3.8e-4, vhf 3.8e-5, current 2e-6; voltage and power exact. Negligible against the shifts above.
* The detector does not use `vib_crest`, `vib_dom_freq`, `sound_dbfs`, `sound_valid` (all present in the CSV).
* **Operating envelope mismatch (new finding).** The dataset's speed range goes to 2 000 rpm, but healthy windows pass the detector's steady gate only up to about 1 800 rpm. Healthy experiments by setpoint bin (script `reachability_of_setpoints_healthy`):

  | Bin (rpm) | Healthy experiments | Windows steady | mean rpm / setpoint (t >= 100 s) | max rpm seen |
  |---|---|---|---|---|
  | 600 to 900 | 3 | 98.6 % | 0.997 | 897.5 |
  | 900 to 1 200 | 6 | 98.8 % | 0.996 | 1 191.0 |
  | 1 200 to 1 500 | 6 | 82.4 % | 0.989 | 1 489.5 |
  | 1 500 to 1 800 | 7 | 70.6 % | 0.965 | 1 709.0 |
  | 1 800 to 2 100 | 3 | **0.0 %** | 0.933 | 1 838.4 |

  In the 1 800+ bin only 18 steady training windows exist (below the 30 minimum), so the bin has no baseline, and every such experiment is invisible to the detector (8 of the 35 test events have zero scored windows; all have setpoints of 1 590 rpm or more). The 12 V bench with its 70 % duty cap cannot hold those setpoints; the spec's range exceeds what the engine reaches.

## 6. Leakage and exclusions

Checked by the script (`leakage`), on the frozen dataset:

* Train, validation and test experiment sets are pairwise disjoint (120 / 40 / 40, split unit `experiment`, stratified by class: 15 / 5 / 5 per class); all 200 experiment seeds are distinct; seeds shared between train and test: 0.
* `telemetry.csv` holds no label, class, hypothesis, fault kind or split column (header checked); `row_to_window` reads only telemetry keys (list in the script output).
* `evaluate_dataset(engine_fitted)` was instrumented: the model run (`run_models`) receives exactly the 40 test experiments; the label file is read only **after** `run_models` (call order `read_telemetry, group_rows, run_models, read_labels`);
  `fit_from_dataset` read telemetry of 120 train and 40 validation experiments and **0 test experiments**.
* The validation split is used by the fit, for the hypothesis temperature (14 cases) and the forecaster's interval half-widths. It is never scored.
* Ground truth is used for fitting (to find the healthy pre-onset windows and the hypothesis labels of train events), which the documentation allows; it never enters a model input at scoring time.
* Not verified: whether any constant (`CONFIRM_RUN` 5, `GRACE_S` 10, `CLEAR_RUN` 10, the 30 s forecast horizon) was chosen after seeing test results. They match the pre-existing repository rule (`analysis.evaluation.CFG["confirm_run"]`) and were not touched here.
* **Scored and excluded windows (test split, 12 000 windows)**, engine-fitted: 5 182 fault-active (3 063 scored, 2 119 unscored); 6 818 fault-free (5 292 scored negatives, 111 scored but excluded as grace, 1 415 unscored).
  As deployed: 6 397 scored (1 766 fault, 4 530 healthy negatives, 101 grace), 3 416 unscored fault windows, 762 healthy windows with no learned bin. Nothing was removed to improve a metric: the unscored counts are reported in the result file, but the headline numbers do not show them.

## 7. Limitations and what Phase 2 should address (no retraining here)

Limitations of this baseline: one dataset, one seed set, 35 events (5 per kind), simulation only; the engine's vibration, acoustic and fault signatures are simplified models, so the detector's recall on them says nothing about a real rig. The result is a measurement
of this detector against this synthetic plant.

Phase 2 candidates, each to be judged on a held-out split with the cost to FPR stated:

1. **Regime-aware baselines.** Noise scale and operating point are separate regimes: a baseline fit that pools a 1x and a 2x noise level in one Gaussian per bin, and then trims the minority as outliers, is the single largest source of false alarms here (64.7 % of false flags in 5 experiments).
   Decide whether the noise regime is a fault-free condition the detector should absorb (per-regime baselines, or a regime estimate) or a condition it should report, and evaluate both.
2. **Thermal tracker identifiability.** Fit with coast-down or long runs so the cooling term is identified (b of about 3e-6 against 4.8e-3 for the engine) and include late-run windows; compare the time-in-run profile of the false-positive rate.
3. **Evaluation framing.** Report events with zero scored windows as "not assessable" next to "missed", report window recall with unscored windows counted, and add a scored-fraction per class. Setpoints the engine cannot hold steady (about 1 800 rpm and above at 12 V) stay in the dataset and are reported as not assessable; whether to narrow the default `speed_range` is an owner decision, and no experiment is dropped to improve a metric. The steady gate (3 %) leaves 41 % of fault windows unscored (2 119 of 5 182) because faults lower speed.
4. **Feature coverage per fault kind.** Microphone drift cannot be seen by a vibration/electrical/thermal feature set; either add an audio feature or label that kind detection-impossible. Bearing degradation: 3 of its 8 scored windows were flagged, out of 650 event windows.
5. **Confidence of the metrics.** Repeat with several base seeds and more events per kind, and report intervals (section 1: 16/35 spans 0.305 to 0.618).
6. **Forecaster.** On `rpm`, `vib_rms` and `current` the model equals persistence; only the housing forecast has skill, and its housing interval coverage is 0.70 to 0.73 (no target is defined in the evaluation, so whether that is adequate is not decided here).
7. **As-deployed evaluation.** Keep it as a transfer test, but its numbers (FPR 1.00) are fixed by the 24 V versus 12 V scale mismatch and do not need to be re-measured per engine change except as a regression guard.

Which engine produced which number: sections 1 to 7 come from the frozen `physics-2.0.0` dataset and result; the compat_24v training data is regenerated with the compat_24v mode of the current tree (verified identical to the deployed detector); the script ran with the working tree already reporting `physics-2.1.0` (`meta.engine_version_in_this_tree`), which does not alter the frozen dataset.

Commands (from `backend/`, with `PYTHONUTF8=1 PYTHONPATH=.`): `python ../scripts/simulation/eval_domain_analysis.py --dataset <dataset dir> --out <json>` (about 30 s); the dataset is only read.

## 7a. Source defects and design findings

**Source defects (code that does not do what it says): none found.** The analysis reproduced the result file's counts exactly (1 657 / 5 292, 4 530 / 4 530), the leakage checks passed, and the regenerated compat_24v training data reproduced the deployed detector bit for bit.

**Design findings (behaves as written, but limits the evaluation); evidence in sections 3 to 5:**

1. `BaselineDetector.fit` pools experiments with different noise regimes in one Gaussian per bin and then trims "outliers" at 4 MAD; in bin 5 this removed all 551 windows of the minority regime (n_train 1 199 = the nominal windows).
2. `fit_from_dataset` accepts a thermal tracker with `b` = 3.3e-6 per second (the acceptance rule is only `a > 0 and b > 0`); no cooling term is identified, and `thermal_resid` drifts with time in the run.
3. `DatasetSpec.speed_range` defaults to 600 to 2 000 rpm, while the 12 V bench cannot hold setpoints above about 1 800 rpm steady (healthy steady fraction 0.0 in the 1 800 to 2 100 rpm bin).
4. The evaluation's headline window recall and event recall do not show the 2 119 unscored fault windows or the 8 events with zero scored windows (both are in the result and in this report).

Exact fixes are Phase 2 decisions (they change model behaviour and need held-out evidence); none was applied.

## 8. Baseline 2 (engine `physics-2.1.0`, bench ramp 300 %/s)

Measured 21 Dec 2026 with the same spec and the same script as section 1 (`evidence/phase1_baseline_eval_spec.py`, run once, dataset generated in a temporary directory). Dataset `simds_d4fef4421254`, manifest content hash
`5ab1109d2484353e05cc53a2907ed1ac16548f4831910277ba4f181b1e02f028`, engine parameter hash `3981d5c23fe4d34405ed667f94c31745fdce307f3708daf9487fe4940038768e` (Baseline 1: `c4d71711...`), 60 000 rows, none invalid, none missing, same split sizes (120 / 40 / 40) and the
same class counts. Files: `evidence/phase2_baseline_eval_physics-2.1.0.json`, `evidence/phase2_baseline_domain_analysis_physics-2.1.0.json`. Dataset generation took 164 s, the evaluation 12.5 s (as_deployed 8.0 s, engine_fitted 4.4 s).
The change from Baseline 1 bundles several engine changes (ramp default, firmware-derived protection thresholds, parameter hash); no ablation was run, so **no change below is attributed to a single cause**.

| Metric (test split, 40 experiments, 35 events) | Baseline 1 (2.0.0, 30 %/s) | Baseline 2 (2.1.0, 300 %/s) |
|---|---|---|
| As deployed: window FPR / event recall | 1.00 / 0 of 35 | 1.00 / 0 of 35 |
| As deployed: window F1 | 0.438 | 0.437 |
| Engine-fitted: window FPR | 0.313 (1 657 of 5 292) | **0.208** (1 104 of 5 310) |
| Engine-fitted: window F1 / precision / recall | 0.595 / 0.547 / 0.653 | 0.642 / 0.641 / 0.643 |
| Engine-fitted: event recall | 16 / 35 (0.457) | **12 / 35 (0.343)**, Wilson 95 % 0.208 to 0.508 |
| Detection latency | median 7 s, mean 36.5, p90 97 (n = 16) | median 5.5 s, mean 6.5, p90 9.8 (n = 12) |
| Alarm episodes (true / false), false per healthy hour | 22 (16 / 6), 4.08 | 17 (12 / 5), 3.39 |
| Classification: confident and correct / all events | 11 / 11 correct when confident; 11 / 30 | 11 / 11 correct when confident; 11 / 30 (0 abstained, 1 not decided, 18 missed) |
| Recovery | 2 of 7 returned to normal | 4 of 4 returned to normal (only 4 eligible runs) |
| Housing forecast, healthy origins: model vs persistence MAE | 0.68 vs 1.53 degC | **1.525 vs 1.524 degC** |
| Housing forecast interval coverage (healthy origins) | 0.73 | 0.707 |
| Fault-active windows unscored | 2 119 of 5 182 | 2 118 of 5 182 |
| Events with zero scored windows | 8 | 8 (same setpoints: 1 590 rpm and above) |

Detected events by kind in Baseline 2 (Baseline 1 in brackets): rotor_imbalance 5/5 (5), mechanical_looseness 3/5 (3), supply_fluctuation 3/5 (3), excess_friction 1/5 (3), bearing_degradation 0/5 (1), cooling_degradation 0/5 (1), sensor_drift 0/5 (0).
Window recall per kind: rotor 0.986, looseness 1.000, supply 0.967, friction 0.944, bearing 0.333 (3 of 9), cooling 0.282, sensor_drift 0.000 (0 of 542).

What the Baseline 2 files show (script on `simds_d4fef4421254`, same checks as sections 2 to 6):

* **The thermal tracker was not fitted.** `fit_from_dataset` reports `thermal_tracker_fitted: false`. The pooled regression on the train healthy sequences gives a = 0.0567 and b = **-0.00123** (Baseline 1: a = 0.0704, b = +3.3e-6), which the acceptance rule `a > 0 and b > 0` rejects. `thermal_resid` is therefore
  0 for every window, the `cooling_failure` hypothesis got 0 z-samples (Baseline 1: 24), and the housing forecast has no skill (1.525 vs 1.524 degC, equal to persistence to three decimals).
  The lower FPR and the lower event recall are consistent with the thermal feature being switched off (no time-in-run false alarms, no cooling detections). That is an observation of coincidence, not a tested cause.
* **FPR by noise scale (test):** 0.000 at noise 1.0 (0 of 2 777), 0.436 at noise 2.0 (1 104 of 2 533). Baseline 1: 0.101 and 0.545. By time in run: 0.161, 0.158, 0.170, 0.312, 0.265 (bands 0-30, 30-60, 60-120, 120-200, 200+ s).
* **The noise-pooling finding is unchanged.** In bin 5 the 4 MAD trim again removed all 559 noisy fit windows (fitted bin 1 206 = the nominal count); bin 4 lost 575 of 2 888. Noisy test windows in bin 5 score a median 6.43 times the threshold (nominal 0.19).
  The same five noise-2.0 experiments (1 490 to 1 610 rpm) have FPR above 0.9. `vhf` has the largest absolute z in 1 090 of the 1 104 false flags.
* **As deployed is unchanged in kind:** score over threshold min 505, median 1 014, max 3 043; every window flagged. Median absolute z: duty 29.9, thermal_resid 29.1, power 21.4, voltage 20.0.
* **Operating envelope unchanged:** the healthy steady fraction in the 1 800 to 2 100 rpm bin is 0.0 (max rpm seen 1 838); 1 500 to 1 800 rpm 0.708. The 300 %/s ramp did not change what the bench can hold; bench voltage now 6.36 to 11.54 V in driven healthy windows (Baseline 1: 7.17 to 11.50), current maximum 2.31 A (1.97).
* **Leakage checks pass again:** splits disjoint, 0 shared seeds, `fit_from_dataset` read 0 test experiments, label file read after `run_models`.
* Uncertainty is large: 35 events, 5 per kind. A difference of 4 events (16 to 12) lies inside both Wilson intervals.

The Baseline 2 numbers do not show that the engine change improved or worsened the detector. They show that the dataset-fitted thermal tracker is fragile: a different engine realisation flipped the sign of its cooling coefficient and removed a whole feature. Phase 2 item 2 (identifiable thermal fit, with a check that rejects a missing tracker loudly) becomes more urgent.
