# Simulation Engine V2: preserved baseline datasets

Recorded 21 December 2026. Everything here is **SIMULATED data** from the `bench_12v` physics engine. None of it is a physical measurement or a
calibration of RIG-1. The datasets (15 MB each) are kept **outside the repository**. The repository holds only the small result and analysis JSONs, in
`evidence/`.

## Location and verification

* **Backup location:** `Torqva-backups/simulation-engine-v2-baselines/`, a sibling of the repository directory on the owner's machine. The existing
  `Torqva-backups` directory also holds the 11 Dec bundles.
* **Contents.** There is one directory per baseline. Each holds the dataset directory (`telemetry.csv`, `labels.csv`, `manifest.json`, `scenarios.json`,
  `splits.json`), plus `eval_result.json`, `domain_analysis.json` and `SHA256SUMS`.
* **Verified 21 Dec 2026.** Each copy was checked against its source with `sha256sum -c`: Baseline 1, 5 of 5 dataset files OK; Baseline 2, 5 of 5. The
  `SHA256SUMS` in each directory then passed again. To verify later, run `sha256sum -c SHA256SUMS` inside each directory.
* **It is a local backup on the same disk.** Copying it to separate media or offsite storage is still to do, and is the owner's step.

## The two baselines

| | Baseline 1 | Baseline 2 |
|---|---|---|
| Dataset id | `simds_ca92698c1aa1` | `simds_d4fef4421254` |
| Content hash (manifest `content_hash`) | `e35ca0aa91e45373f80fadf607f6553cf3bb5da59ac24a2b480d13d432eb1305` | `5ab1109d2484353e05cc53a2907ed1ac16548f4831910277ba4f181b1e02f028` |
| Engine version / parameter hash | `physics-2.0.0` / `c4d71711ab670a0bb622e6ff0dad82bc3630231db7852692a68cf389c9c1b5c1` | `physics-2.1.0` / `3981d5c23fe4d34405ed667f94c31745fdce307f3708daf9487fe4940038768e` |
| Bench ramp | 30 %/s (library default, then mirrored) | 300 %/s (deployed firmware, `FIRMWARE_DERIVED`) |
| Reproducibility | **Not regenerable.** The `physics-2.0.0` engine code was superseded in the working tree before it was ever committed. The backup is the only copy | **Regenerable from the committed engine.** It was regenerated on 21 Dec 2026 with `evidence/phase1_baseline_eval_spec.py`; the content hash matched exactly, and the re-run evaluation's results were identical to `evidence/phase2_baseline_eval_physics-2.1.0.json` |
| Evaluation result (in repo) | `evidence/phase1_baseline_eval_physics-2.0.0.json` | `evidence/phase2_baseline_eval_physics-2.1.0.json` |
| Domain analysis (in repo) | `evidence/phase1_baseline_domain_analysis_physics-2.0.0.json` | `evidence/phase2_baseline_domain_analysis_physics-2.1.0.json` |

## Configuration common to both (manifest `spec`, `spec_hash` `7b5d3133e6cb121f…`)

* **Scenario configuration.**
  * 200 experiments of 300 s on the 12 V supply; speed 600–2000 rpm; load 0–0.03 N·m; ambient 20–25 °C.
  * Seven fault classes plus healthy: rotor_imbalance, mechanical_looseness, excess_friction, cooling_degradation, supply_fluctuation, sensor_drift,
    bearing_degradation.
  * Fault severity 0.3–0.9, with a 10 s fault ramp. Recovery fraction 0.4.
  * Noise profiles: nominal 1.0 and noisy 2.0.
  * Split 0.6 / 0.2 / 0.2 **by experiment** (120 / 40 / 40), with 5 test experiments per class. The 40-experiment test split holds 35 fault events.
  * Every experiment's scenario is stored in `scenarios.json`.
* **Random seeds.** `base_seed` 4242. The 200 per-experiment seeds are listed in the manifest `seeds` field (first: 4242012727, 4242020646,
  4242028565), and they are identical in both datasets.
* **Feature schema** (`torqva.sim.dataset/1`, one row per 1 s window): t, rpm, setpoint, driven, duty, voltage, current, power, housing, ambient, vib_rms,
  v1x, v2x, v3x, vhf, valid, vib_crest, vib_dom_freq, sound_dbfs, sound_valid.
  * Labels are in a separate file, never merged with the features: t, step, true_rpm, fault_active, n_active_faults, fault_kinds, hypothesis,
    fault_level_max, active_faults.
  * Raw high-rate sensor streams (for example the ADXL345 at 800 Hz) are summarised into the window features and not stored.
* **Models.** Both are recorded in each result's `models` block (schema `torqva.sim.evaluation/1`):
  * `as_deployed`: the existing models, fitted on the compat_24v engine (`analysis.evaluation.build_models`, detector_version 1, 450 healthy windows);
    unchanged, never replaced.
  * `engine_fitted`: refitted on the dataset's 120 train experiments only (15 403 healthy windows). In Baseline 2 the thermal tracker fit was rejected by
    its acceptance rule (`thermal_tracker_fitted: false`).

## Results (test split; details in `AI_BASELINE.md`)

| Metric | Baseline 1 | Baseline 2 |
|---|---|---|
| As deployed: window FPR / event recall | 1.00 / 0 of 35 | 1.00 / 0 of 35 |
| Engine-fitted: window FPR | 0.313 | 0.208 |
| Engine-fitted: event recall | 16/35 | 12/35 |
| Latency, median (n) | 7 s (16) | 5.5 s (12) |
| Classification | 11/11 confident, 11/30 overall | 11/11 confident, 11/30 overall |
| Recovery | 2 of 7 | 4 of 4 eligible |

## Known limitations

* The data is simulated. The model is fitted to a few recorded operating points, and its start-up sag is deeper than the rig's (`CLOSURE_REPORT.md`
  section 8a).
* The as-deployed models were trained at 24 V, so their FPR of 1.00 is a scale mismatch, not detector skill.
* The engine-fitted FPR is dominated by noise-regime pooling.
* 41 % of fault windows fall outside the steady gate and are unscored. Window recall is reported both over scored windows and counting unscored windows as
  misses.
* The 1800+ rpm bin is never steady on the 12 V bench.
* Two Baseline 1 sensor_drift events drift the microphone, which feeds no detector feature.
* The baselines are not comparable as an engine-only change: the ramp changed, and Baseline 2's thermal tracker was rejected.
