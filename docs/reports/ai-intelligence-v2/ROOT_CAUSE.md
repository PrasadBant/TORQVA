# Root causes of the Baseline 1 to Baseline 2 swing (SIMULATION PERFORMANCE, not physical validation)

Scope: validation splits only. No test or OOD split was opened for this analysis. Every number below comes from a run recorded in
`Torqva-data\phase2\results\root_cause.json`, `gate_analysis.json` and `leakage_audit.json` (outside the repository; sizes and locations in `DATA_PROTOCOL.md`).
Scripts: `scripts/simulation/p2_root_cause.py`, `p2_gate_analysis.py`, `p2_leakage_audit.py`, `p2_reproduce_baseline2.py`.

What is already established is not redone here: the regime mismatch of the as-deployed 24 V models, the thermal tracker with no identified cooling term, the
envelope mismatch above about 1800 rpm and the structural blindness to sensor drift are in `docs/reports/simulation-engine-v2/AI_BASELINE.md` (sections on the
tracker, the operating envelope, the Baseline 2 result and the "tracker was not fitted" paragraph). This document tests what that file left as "coincidence, not a
tested cause".

Context, not a finding: the evaluation scores `research/c1_robust.AdaptiveBaselineDetector` + `HypothesisModel` + `analysis/detection.ThermalTracker`. The
workspaces and the cockpit run `intelligence/anomaly.py AnomalyEngine`. Results here describe the evaluated models, not the cockpit's engine. Scoring
`AnomalyEngine` through the harness is NOT MEASURED.

## 0. Reproduction first

Baseline 2 (`simds_d4fef4421254`, content hash `5ab1109d...028`) was regenerated from its spec on the current tree: the hash matches, the four data files are
byte-identical to the backup, and the evaluation equals `evidence/phase2_baseline_eval_physics-2.1.0.json` with 0 differences (wall-clock keys ignored).
A fast golden test (`backend/tests/test_torqva_p2_golden.py`, 24 experiments x 120 s) pins the dataset hash and the evaluation digests, and the B2 spec still plans the
same id. Baseline 1 (physics-2.0.0) cannot be regenerated; it exists only as the backup.

## 1. The thermal tracker: 2 x 2, every arm on the CURRENT evaluation code, validation split, 40 experiments per dataset

Arms (all through `fit_from_dataset(..., thermal=...)`):

* `fit`: the code as it was. Pooled regression, accepted only if a > 0 and b > 0 ("tracker ON when the fit is accepted").
* `off`: no tracker (`thermal_resid` = 0 for every window).
* `engine`: b = 1/(R_th C_th) = 4.78e-3 per second from the bench SimParams, a fitted by one-parameter least squares on the healthy train windows.
* `engine_const`: a = Ra/C_th = 0.0118 and b = 4.78e-3, both from SimParams, no data.

The first version of the `engine` arm used a = Ra/C_th. The fitted values show that is a mis-specification: with b fixed, the fitted a is 0.083 to 0.099, about 7 to 8
times Ra/C_th (and B1's free fit gave 0.070). The INA219 current is the bus current, and friction (viscous plus Coulomb) heats the housing as well, so I^2 Ra/C_th alone
does not describe the heat input. `engine_const` is kept in the table so this is visible.

B1 and B2 share spec, seeds and splits, so they are paired experiment by experiment. 95 % intervals are cluster bootstrap over experiments (the 300 windows of an
experiment are not independent).

| Dataset | Tracker | Tracker accepted | Window FPR [95 % CI] | Event recall [95 % CI] | Window recall, scored windows |
|---|---|---|---|---|---|
| B1 | fit | yes (a 0.0704, b 3.3e-6) | 0.154 [0.052, 0.275] | 0.343 [0.189, 0.500] | 0.669 |
| B1 | off | no | 0.114 [0.034, 0.220] | 0.286 [0.139, 0.444] | 0.623 |
| B1 | engine | yes | 0.128 [0.037, 0.236] | 0.343 [0.194, 0.514] | 0.649 |
| B1 | engine_const | yes | 0.119 [0.035, 0.223] | 0.314 [0.167, 0.484] | 0.641 |
| B2 | fit | NO (b = -0.00123, rejected) | 0.115 [0.034, 0.221] | 0.286 [0.139, 0.444] | 0.623 |
| B2 | off | no | 0.115 [0.034, 0.221] | 0.286 [0.139, 0.444] | 0.623 |
| B2 | engine | yes | 0.125 [0.036, 0.234] | 0.343 [0.194, 0.514] | 0.642 |
| B2 | engine_const | yes | 0.118 [0.035, 0.223] | 0.314 [0.167, 0.472] | 0.641 |

(Event recall counts every event, including those with zero scored windows; 35 events per dataset.)

Paired differences, B1 minus B2 (same experiments):

| Tracker arm | Delta window FPR [CI] | Delta scored-window recall [CI] | Delta event recall [CI] |
|---|---|---|---|
| fit (as coded) | +0.039 [0.001, 0.091] | +0.046 [0.004, 0.115] | +0.057 [0.000, 0.143] |
| off | -0.001 [-0.003, 0.001] | 0.000 [-0.001, 0.002] | 0.000 [0.000, 0.000] |
| engine | +0.002 [-0.001, 0.006] | +0.007 [0.001, 0.016] | 0.000 [0.000, 0.000] |
| engine_const | +0.001 [-0.001, 0.003] | +0.001 [-0.001, 0.004] | 0.000 [0.000, 0.000] |

Paired effect of switching the tracker on (engine minus off): B2 delta FPR +0.011 [-0.000, 0.033], delta scored recall +0.019 [-0.000, 0.050], delta event recall +0.057
[0.000, 0.143] (2 of 35 events); B1: +0.014 [0.000, 0.041], +0.025 [0.001, 0.060], +0.057 [0.000, 0.143].

**Finding 1 (measured).** With the tracker held fixed (off, or the stable engine tracker), B1 and B2 are indistinguishable on this detector: the paired differences are
within +-0.002 FPR and exactly 0 event recall. The whole B1 versus B2 swing under the code as it was (+0.039 FPR, +0.057 event recall) appears only in the arm
where the tracker is accepted in B1 and rejected in B2. The engine change (physics 2.0.0 to 2.1.0, ramp 30 to 300 %/s) did not change the detector's behaviour;
whether the fit crosses the `b > 0` line did. The effect of the tracker itself is small and its interval touches zero on FPR; event recall moves by two events of 35. The CIs are
wide (35 events, 40 experiments): small effects are not excluded.

### Ramp on the current engine (RC datasets, identical plan and seeds, ramp 30 against 300 %/s; two pairs, 80 experiments)

| Tracker | Delta FPR (30 minus 300) [CI] | Delta scored recall [CI] | Delta event recall [CI] |
|---|---|---|---|
| engine | -0.001 [-0.003, 0.000] | +0.005 [-0.012, 0.031] | +0.014 [0.000, 0.045] |
| off | -0.003 [-0.006, -0.000] | -0.001 [-0.018, 0.020] | +0.014 [0.000, 0.045] |
| fit | +0.008 [-0.005, 0.031] | +0.022 [-0.001, 0.057] | +0.029 [0.000, 0.072] |

The ramp alone does not move the result with a stable tracker. With the regression tracker, the fit is accepted for the 30 %/s twin of the first pair
(a, b > 0) and rejected for the 300 %/s twin; again acceptance, not the ramp's physics, carries the difference.

Decomposition, as asked: RC30 minus RC300 isolates the ramp on the current engine; (B1 minus B2) minus (RC30 minus RC300) is everything else that changed between
the engine versions. Point estimates under the `fit` arm: +0.039 - (+0.008) = +0.031 FPR; under `off`: -0.001 - (-0.003) = +0.002. A confidence interval on the
difference of differences was NOT computed, and the second term assumes the RC twins on physics-2.1.0 reproduce physics-2.0.0's ramp behaviour, which is NOT VERIFIED
(B1 cannot be regenerated).

### Why the regression tracker flips sign: the model form

`ThermalTracker` fits dT/dt = a I^2 - b (T - Ta). On the healthy pre-onset windows of the train experiments (10 s differences, about 14 200 samples per dataset), the
I^2-only form gives:

| Dataset | b, I^2 only | R^2, I^2 only | b, I^2 + rpm | R^2, I^2 + rpm | b, I^2 + rpm + rpm^2 |
|---|---|---|---|---|---|
| B1 | +3.3e-6 | -0.44 | 4.03e-3 | 0.873 | 4.10e-3 |
| B2 | -1.23e-3 | -0.82 | 3.97e-3 | 0.878 | 4.08e-3 |
| RC_30_a | +2.5e-4 | -0.56 | 3.87e-3 | 0.872 | 3.86e-3 |
| RC_300_a | -1.32e-3 | -0.97 | 3.76e-3 | 0.878 | 3.75e-3 |
| RC_30_b | +6.8e-4 | -0.70 | 4.09e-3 | 0.881 | 4.11e-3 |
| RC_300_b | -7.2e-4 | -1.04 | 3.92e-3 | 0.882 | 3.98e-3 |

(engine value 1/(R_th C_th) = 4.78e-3.) The I^2-only model explains less than the mean (negative R^2) in every dataset, and its b ranges from -1.3e-3 to +6.8e-4 with
no sign stability. Adding one speed term (friction heating) makes b positive, stable to within 10 % across all six datasets and about 15 to 20 % below the engine
value, with R^2 0.87 to 0.89. **Finding 2 (measured on the simulation):** the I^2-only regression form is a root-cause candidate for the b sign flip. The sign flip
is a model-mis-specification symptom, not a property of the data amount (15 403 healthy windows). Needed change, not made here (`analysis/detection.py` belongs to another
owner): add a speed (friction) regressor to the tracker, and reject a fit with R^2 below a floor or with b below a minimum, loudly. Whether the same holds on the
physical rig is NOT VERIFIED.

## 2. Per-feature drop ablation (RC_300 validation, both datasets pooled, tracker = engine, 80 experiments)

Dropping a feature zeroes that column in the detector's input for fit and scoring (`feature_dropped`). Paired against the full feature set, cluster bootstrap:

| Dropped | Window FPR | Delta FPR [CI] | Event recall | Delta event recall [CI] |
|---|---|---|---|---|
| none | 0.175 [0.077, 0.291] | | 0.414 [0.300, 0.530] | |
| **vhf** | **0.003** | **-0.172 [-0.288, -0.074]** | **0.529** | **+0.114 [0.044, 0.192]** |
| voltage | 0.175 | -0.001 [-0.002, 0.000] | 0.343 | **-0.071 [-0.137, -0.014]** |
| v2x | 0.177 | +0.001 [0.000, 0.003] | 0.386 | -0.029 [-0.071, 0.000] |
| thermal_resid | 0.177 | +0.001 [-0.001, 0.005] | 0.386 | -0.029 [-0.071, 0.000] |
| v3x | 0.179 | +0.004 [0.000, 0.008] | 0.400 | -0.014 [-0.044, 0.000] |
| vib_rms | 0.179 | +0.003 [-0.010, 0.018] | 0.429 | +0.014 [0.000, 0.045] |
| v1x, i_per_krpm, duty, power | no change | within +-0.003 | no change | 0.000 |

**Finding 3 (measured).** Almost all false alarms of the evaluated detector on this simulation come from one feature, `vhf` (the high-frequency vibration band). Without
it FPR falls from 0.175 to 0.003 and event recall rises, because the flags that vhf raised in healthy experiments were replaced by correct ones. The false alarms are
concentrated in whole experiments: in RC_300_b several healthy experiments are flagged in nearly every window (load is constant per experiment, and five load values show FPR 0.98 to 1.0), and the FPR by noise scale is 0.58 at noise 2.0 against 0.005 at noise 1.0, while
in RC_300_a the same detector has FPR 0.012 at noise 2.0. The pooled FPR (0.006 in `a`, 0.327 in `b`) therefore depends mostly on which few healthy experiments are drawn; this is why the
intervals are wide and why single-seed healthy FPR numbers should not be trusted. `voltage` is the only feature whose removal costs recall significantly (supply_fluctuation). The
thermal feature contributes about 0.03 event recall (one or two events). Mechanism of the vhf excess at noise 2.0 (noise floor scaling against a training set pooled across noise levels): consistent with
the data but not isolated by an experiment, so NOT VERIFIED as a mechanism.

## 3. The steady gate as a cause

The detector scores a window only when speed is within 3 % of the set-point. Measured on the pilot validation split (200 experiments, diverse operating profiles;
`simds_c7c8a7018789`) and on RC_300_a validation:

| | Pilot val | RC_300_a val |
|---|---|---|
| fault windows | 29 301 | 5 652 |
| fault windows never scored (gate) | 8 025 (27.4 %) | 2 279 (40.3 %) |
| window recall, scored windows only | 0.613 [0.606, 0.619] | 0.694 [0.679, 0.710] |
| window recall, unscored counted as misses | 0.445 [0.439, 0.451] | 0.414 [0.402, 0.427] |
| events | 234 | 35 |
| events not assessable (zero scored windows) | 28 (12.0 %) | 11 (31.4 %) |
| event recall, all events | 0.534 [0.470, 0.597] | 0.429 [0.280, 0.591] |
| event recall, assessable events only | 0.607 [0.539, 0.671] | 0.625 [0.427, 0.788] |
| ceiling if every assessable event were found | 0.880 | 0.686 |

(Intervals are Wilson on windows and events; they treat windows as independent and are therefore too narrow for windows. The cluster bootstrap was used for the contrasts in sections 1 and 2.)

A scorer that scores every driven window with the set-point replaced by the measured speed (`TransientAware`, same fitted detector) changes:

| | Baseline gate | Transient-aware (pilot val) | Baseline gate | Transient-aware (RC_300_a val) |
|---|---|---|---|---|
| events detected | 125 / 234 (0.534) | 160 / 234 (0.684 [0.622, 0.740]) | 15 / 35 | 28 / 35 (0.800 [0.641, 0.900]) |
| window FPR | 0.001 | 0.011 | 0.006 | 0.042 |
| healthy-transient FPR (20 s after a stage) | 0.003 (3 761 of 4 985 scored) | 0.066 [0.059, 0.073] (4 914 scored) | 0.018 | 0.098 |
| steady healthy FPR | 0.001 | 0.001 | 0.005 | 0.034 |

**Finding 4 (measured).** The gate caps event recall at 0.88 on the diverse pilot and at 0.69 on the RC data, and hides 27 to 40 % of fault windows. Removing it gains +0.15 to +0.37 event recall and costs a healthy-transient FPR of 0.07 to 0.10, so
the gate is a deliberate trade, not a defect, but it makes the headline recall a statement about steady-state operation. Results must be reported with both recall accountings and the not-assessable count (the
harness does).

Per fault kind (pilot val, baseline gate; events / detected / not assessable / scored-window recall): bearing_degradation 29 / 14 / 5 / 0.59, cooling_degradation 25 / 3 / 1 / 0.09,
excess_friction 41 / 12 / 11 / 0.68, mechanical_looseness 43 / 41 / 2 / 0.93, rotor_imbalance 36 / 32 / 2 / 0.92, sensor_drift 44 / 12 / 8 / 0.35, supply_fluctuation 31 / 22 / 0 / 0.75.
By severity bin (events / detected / not assessable): 0.00-0.35: 67 / 23 / 15; 0.35-0.55: 60 / 43 / 3; 0.55-0.75: 55 / 34 / 5; 0.75-1.00: 52 / 25 / 5. Detection is not monotone in severity: the highest bin is
detected less often (0.48) than the middle bins (0.72, 0.62) because severe faults move speed off the set-point and out of the gate.

## 4. Breakdowns

Pilot validation, baseline gate (window FPR / scored-window recall): noise 0.6: 0.000 / 0.621; noise 1.0: 0.000 / 0.665; noise 2.0: 0.003 / 0.634. Profile steady 0.000 / 0.568, speed_steps 0.002 / 0.604,
load_steps 0.001 / 0.676, stop_restart 0.000 / 0.757. Speed bin 300: 0.001 / 0.597; 600: 0.000 / 0.698; 900: 0.002 / 0.647; 1200: 0.001 / 0.598; 1500: 0.000 / 0.656 (4 288 unscored fault windows in the
1500 bin, 1 678 scored). Healthy-class FPR 0.002, which is low because the pilot's fitted detector covers the diversity of the pilot's own train split (this is not a held-out claim for other regimes). Time in run (minutes) shows
no FPR trend in the pilot (0.001, 0.000, 0.002, 0.001, 0.002). The time-in-run FPR drift seen with the old tracker (AI_BASELINE.md) is therefore not reproduced when the tracker is off or stable.
Per-bin and per-load tables for every arm are in `root_cause.json` (`_res_keep`).

## 5. Leakage audit of the generator (plan level; `leakage_audit.json`)

Legacy plan (the B2 spec, 200 experiments): per-class noise-scale share ranges from 0.36 (sensor_drift) to 0.64 (excess_friction), chi-square p = 0.39, maximum class spread 0.28. That is chance imbalance
from `names[i % n]` after shuffling, not a bug, but noise drives FPR, so a model can pick up a class prior from noise level. The other conditions (recovery, setpoint, load, ambient, onset) show no class dependence
(p between 0.40 and 0.82). `n_faults` differs by class by construction (healthy has none) and is not a leak. **Structural time prior (measured):** the fraction of windows with a fault active is
0.00 in 0-30 s and 30-60 s, 0.06 at 60-90 s, 0.43 at 90-120 s, 0.83 at 120-160 s, 0.79 at 160-200 s, 0.55 at 200-250 s, 0.51 at 250-300 s. Any model that sees elapsed time, or a feature that integrates over the run, can score without
looking at the plant. Mitigation: `onset_range` [0.15, 0.55] in the new suite (0.03 / 0.23 / 0.46 in the three early bins instead of 0 / 0.06 / 0.43 shifted later), absolute `t` and `experiment_id` are not given to candidates
(the harness re-bases t by a seeded offset), and `t` is in the forbidden-model-input list. A residual elapsed-time prior remains (fault-active fraction is still 0 in the first 30 s and 0.62 to 0.77 after
160 s), so a model that could count time since the start of the run would still profit. Frozen-suite plans: with `stratify_conditions` the per-class spread of noise, profile, motor configuration, intermittent flag and disturbance flag is 0.000 (p = 1.0), against 0.17 to 0.23 without it
(the same 600-experiment train spec with stratification off: profile spread 0.227, motor_config 0.187). One residual finding on the unstratified plan: `first_stage_change_frac` differs by class (Kruskal p = 0.027); with stratification p = 0.97. The
recovery flag is not stratified (train p = 0.93, test p = 0.10, spread 0.24 on the 400-experiment test plan: chance-level, noted).

## NOT MEASURED

* `intelligence/anomaly.py AnomalyEngine` on any of these datasets.
* A confidence interval on the difference of differences in section 1, and the physics-2.0.0 ramp behaviour on the RC twins.
* The mechanism behind the vhf excess at noise 2.0.
* Any physical-path result. Everything here is simulation performance, not physical validation.

## 6. Why the existing models' healthy FPR is 0.0006 on suite v1 and 0.08 to 0.21 on Baseline 2 (Stage 2)

Question: is the Baseline 1/2 healthy FPR comparable with the suite's at all? Short answer: **no, not as a number**. The metric is unstable in the training sample's composition, one spec can give 0.001 or 0.205 on two seeds, and the Baseline 2 spec stays high at the suite's scale.

Definition used everywhere in this section: `fpr_all_healthy` (flagged windows over ALL healthy windows of the scored split, unscored counted as no alarm; DATA_PROTOCOL section 3), with a cluster-bootstrap 95 % interval over experiments (fixed seed). The legacy `window_level.fpr` is scored-only and is higher than `fpr_all_healthy` wherever many windows are unscored (suite val, as_deployed: 1.000 against 0.490), so the legacy figures quoted in the question (B2 train 0.079 / val 0.154 / test 0.208, RC_300 val 0.175) are not on this definition either. They are the scored-only rate.
Method: one-factor-at-a-time reverts. Base arm S = the suite's in-distribution spec (`p2_specs.DIVERSE`) on a fresh seed; each arm reverts ONE factor to its Baseline 2 value; B2L = the Baseline 2 spec on the same machinery. Existing engine-fitted models, fitted on the arm's train split, scored on its val split and in-sample on train. Unpaired intervals (each arm has its own plan). Results: `Torqva-data\phase2\results\fpr_decomp.json`, `fpr_decomp_big.json`, `fpr_decomp_large.json`; script `scripts/simulation/p2_fpr_decomp.py`. No test or OOD split was opened.

### Small arms (210 experiments: 140 train, 70 val), fpr_all_healthy [95 % CI], thermal = fit; the thermal-engine arm differs by 0.012 or less everywhere

| Arm | Val | Train (in-sample) |
|---|---|---|
| S (suite spec), seed 51001 | 0.115 [0.057, 0.182] | 0.117 [0.066, 0.173] |
| S, seed 51002 | 0.139 [0.065, 0.226] | 0.065 [0.029, 0.110] |
| revert noise levels to nominal 1.0 / noisy 2.0 | 0.307 [0.200, 0.416] | 0.198 [0.136, 0.262] |
| revert motor configurations (single engine) | 0.097 [0.051, 0.157] | 0.112 [0.061, 0.167] |
| revert stratification | 0.071 [0.021, 0.129] | 0.033 [0.010, 0.063] |
| revert onset_range | 0.094 [0.046, 0.154] | 0.108 [0.058, 0.161] |
| revert operating profiles (steady only) | 0.125 [0.060, 0.201] | 0.122 [0.070, 0.179] |
| revert speed / ambient / severity ranges | 0.059 [0.018, 0.107] | 0.029 [0.008, 0.053] |
| revert fault mix (no intermittent / simultaneous / progressive / disturbance; recovery 0.4) | 0.117 [0.059, 0.191] | 0.119 [0.067, 0.174] |
| B2L (Baseline 2 spec), seed 51001 | 0.001 [0.000, 0.002] | 0.001 [0.000, 0.001] |
| B2L, seed 51002 | 0.205 [0.110, 0.313] | 0.262 [0.190, 0.339] |

### Larger arms (300 experiments: 240 train, 60 val; seed 51005)

| Arm | Val | Train (in-sample) |
|---|---|---|
| S | 0.061 [0.009, 0.132] | 0.059 [0.032, 0.089] |
| revert noise levels | 0.110 [0.034, 0.206] | 0.097 [0.061, 0.137] |
| revert motor configurations | 0.062 [0.009, 0.132] | 0.053 [0.028, 0.082] |
| revert stratification | **0.0005** [0.0001, 0.0010] | **0.0006** [0.0003, 0.0009] |
| revert onset_range | 0.061 [0.009, 0.132] | 0.056 [0.029, 0.086] |
| revert operating profiles | 0.062 [0.008, 0.134] | 0.047 [0.024, 0.074] |
| revert speed / ambient / severity | **0.0004** [0.0001, 0.0008] | **0.0005** [0.0003, 0.0007] |
| revert fault mix | 0.058 [0.008, 0.126] | 0.053 [0.029, 0.081] |
| B2 spec | 0.497 [0.359, 0.637] | 0.282 [0.227, 0.338] |

### The Baseline 2 spec at the suite's scale (600 experiments: 400 train, 200 val, seed 51003)

B2 spec: val 0.125 [0.080, 0.176], train 0.104 [0.076, 0.133]. The suite (S spec, 400 train, 200 val): 0.0006 on both. Same size, different spec, 200-fold different FPR.

### What this does and does not establish

1. **Not comparable (measured).** The same spec gives 0.001 and 0.205 on two seeds (B2L at 140 train experiments), and 0.115 and 0.139 for S. The replicate spread is as large as any single-factor effect at that size. Any Baseline 1/2 or RC FPR figure is one draw from a wide distribution; the suite's 0.0006 (train and val, 600 experiments, and the pilot's 0.001) is a different draw from a different spec. Comparing them as "the engine/data got better" is not supported.
2. **Training size alone does not explain it (measured).** S falls from 0.115 (140 train) to 0.061 (240) to 0.0006 (400, the suite); the pilot learning curve fell from 0.17 (100) to 0.002 (200). But the Baseline 2 spec does not fall with size: 0.001 / 0.205 at 140, 0.497 at 240, 0.125 at 400.
3. **Noise mix is the only factor whose single revert raises FPR at both sizes (measured):** removing the quiet 0.6 level (nominal 1.0 / noisy 2.0 only, as in Baseline 2) raises FPR from 0.115 to 0.307 (140) and from 0.061 to 0.110 (240); the unpaired intervals overlap at 240. In the arms with a bimodal noise mix, the false alarms sit at noise 1.0 and 2.0 alike (L_B2: noise 1.0 0.217, noise 2.0 0.581; B2L seed 51002: 0.407 and 0.219), while in S they sit at noise 2.0 (0.147 at 240 train, 0.206 at 140). That is consistent with the fitted per-bin Gaussian (4-MAD trim around the median of a bimodal noise mix, hypothesis W5) keeping one noise regime and flagging the other, but the trim was not instrumented, so the mechanism is NOT VERIFIED.
4. **Not factors of the 0.0006 (measured, within the intervals):** motor-configuration variation (0.062 against 0.061 at 240), onset_range (0.061), operating profiles (0.062), fault mix (0.058), and the thermal tracker (rejected in every arm, `thermal_tracker_fitted: false`; thermal = engine moves FPR by 0.012 or less in every arm). `extra_features` cannot matter: the detector reads ten telemetry features, and a generation with and without it gave byte-identical telemetry, labels and scenarios (checked on 8 experiments). The count of fit sequences (`healthy_sequences` 354 of 400) is the pre-fault segments that have at least 60 windows: with `onset_range` 0.15 to 0.55 some faulty experiments start faulting before 60 s and drop out (arm S 123 of 140 sequences against 138 with the default onset), which changes the fit set by about 11 % and the FPR by nothing measurable.
5. **Revert stratification and revert speed / ambient / severity each collapse FPR at 240 (0.0005, 0.0004) but not at 140 (0.071 and 0.059, intervals overlapping S).** I cannot say these two are causes: they remove the elevated FPR of S at 240 by changing which experiments the 240-sample contains, and S itself reaches 0.0006 at 400 without reverting either. This is the signature of a threshold in the fitted model's training composition, not of one factor.
6. **Elapsed time** (FPR by 60 s bin of the run, S val at 140): 0.138 / 0.113 / 0.089 / 0.095 / 0.089 across the run, so no growth with time in S; in the noise-reverted arm it grows 0.265 to 0.444. The elapsed-time bin columns are now in every result.

Decision rule for the project: report healthy FPR with `fpr_all_healthy`, its cluster-bootstrap interval, and a seed replicate; treat Baseline 1/2 and RC figures as a different distribution from the suite's; do not claim an FPR improvement between them. The robust, seed-independent statements are the ones in sections 1 to 4 (the b > 0 acceptance flip and `vhf`).

NOT MEASURED here: a paired design (same experiments, one factor changed), more than two seeds per arm, any arm at 400 train other than S (suite) and the B2 spec, instrumentation of the trim.

## 7. The live simulation detector flagged every healthy window (a Phase 1 defect on main, found and fixed in Phase 2)

Found by Agent 3 while building the recovery rig, then reproduced and fixed by the architect. SIMULATION ONLY: this pipeline never runs in PHYSICAL mode.

**Symptom.** On the live path (`SimulationService.load_scenario` then `step`, the path Scenario Studio and Simulation Manual Control use), a fault-free bench_12v
scenario was scored 16 to 30 times over threshold from the first minute: 897/897 windows flagged at 1500 rpm (two seeds), 595/595 at 900 rpm. The ratio was flat
while the housing warmed, so this was not thermal drift. With Simulation's default auto-approval the incident pipeline opened an incident within 60 s and slowed
the healthy motor from 1500 to 1050 to 737 rpm; with approval required it sat in AWAITING_APPROVAL for the whole run. The same probe on a detached worktree of
`ce3be2e` gives identical output, so the defect shipped in Phase 1; Phase 2 edits did not introduce it.

**Cause (diffed, not guessed).** The live service fitted its bench detector with `fit_engine_models(hypotheses=False)`: a bare `new_engine` run at the engine's
own nominal open-circuit supply, `SimParams.nominal_voltage_v = 13.4 V` (rig finding ZX-039), one 720 s run at four anchors. A scenario run applies
`experiments.INITIAL_DEFAULTS["supply_v"] = 12.0 V`. At the same speed (1493 rpm) and the same electrical power (6.54 vs 6.57 W) the two paths measure:

| | voltage V | current A | duty % | i_per_krpm |
|---|---|---|---|---|
| fit path (bare engine, 13.4 V) | 12.08 | 0.542 | 46.1 | 0.363 |
| scenario path (12.0 V) | 10.47 | 0.627 | 53.1 | 0.425 |

The z signature of a live healthy window was exactly that offset: `i_per_krpm` +5.5, `duty` +5.0, `voltage` -4.5. Engine parameters are otherwise identical
(field-by-field diff of `SimParams`: no difference). The benchmark never exercised this detector: its "engine_fitted" arm fits from a dataset's train split
(scenario path), which is why the suite shows FPR about 0.0006 while the live service flagged everything.

**Fix** (`analysis/sim_evaluation.fit_live_bench_models`, `service._models_for`). The live detector is fitted on healthy SCENARIO runs
(`experiments.run_scenario`, the same device, timeline and telemetry path as a live run and as the benchmark datasets) at the run's own supply (a scenario's
`initial.supply_v`; `start()` keeps the bare engine's 13.4 V), cached per supply. It uses three setpoints inside each 300 rpm detector bin (650 to 1750 rpm),
one seed and 480 s per setpoint. The fitting code is shared with `fit_from_dataset` (`_fit_healthy_sequences`; the golden digests are unchanged). No threshold
was changed. Two intermediate attempts were measured and rejected:
- same 4-anchor fit at the right supply: 80/595 healthy windows flagged at 1500 rpm, incidents still opened;
- every 150 rpm on the bare engine, "full" budget: 97 to 100 % flagged, worse.
A setpoint on a bin edge (900 rpm measures about 896 rpm) left the next bin fitted at one speed, so its healthy neighbours flagged (1000 rpm: 194/194). The
in-bin setpoints remove that.

**Measured after the fix** (live path, auto-approval ON, dev seeds 70001 to 70028, `scripts/simulation/p2_live_detector_sweep.py`,
`evidence/live_detector_sweep_after.json`):

| | before (`ce3be2e`) | after |
|---|---|---|
| healthy windows flagged (18 runs, 700 to 1700 rpm, 600 s) | 100 % (every probe) | 15 / 10 719 = 0.14 % |
| healthy runs that opened an incident | all | 0 / 18 |
| pipeline changed a healthy motor's speed | yes | no |

Faults (severity 0.6, onset 200 s, at 1000 and 1500 rpm): rotor imbalance, bearing degradation, excess friction and shaft misalignment are first flagged 1 to 2 s
after onset at both speeds. Cooling degradation is NOT detected (0/300 windows at both speeds), consistent with the suite (2/37 events). At 1800+ rpm nothing is
scored: a 12 V supply cannot hold the setpoint under the 70 % cap, so the run is never steady (not assessable, as in section 3).

Cost: the fit takes about 20 s on this laptop, against 1.6 s before. This note first proposed a boot-time `warm_up()`. **That was replaced:**
`main.py` no longer fits anything at boot; the models are fitted lazily on the first Simulation need, behind a per-key lock and a versioned disk cache
(`backend/torqva/sim_model_store.py`), and `GET /simulation/models/status` reports the state. Measurements: `evidence/startup_measurements.json`, REPORT §3.7.

Regression test: `backend/tests/test_torqva_p2_live_detector.py` (a healthy run at 1000 and 1500 rpm opens no incident and keeps its speed; rotor imbalance is
flagged within 15 s; the fit records its supply). On `ce3be2e` the two healthy tests fail (294/294 windows flagged at 1500 rpm).

**Consequence for the other results.** Everything that ran on the live service before this fix is provisional: the applied investigation benchmark (its
pre-test posterior is z-space evidence from the offset baseline) and the applied recovery benchmark (C5's `in_learned_band` could never pass). They are re-run
on dev after the fix before the final run. The core suite results are unaffected: the harness fits its models on the suite's train split.

NOT MEASURED: the live path at loads above 0 (the live fit uses 0 load, like the old one), supplies other than 12.0 and 13.4 V, and more than one fit seed.
