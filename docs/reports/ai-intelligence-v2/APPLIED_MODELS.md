# Applied intelligence (Agent 3): measured baselines and pre-registered selections

Every number here comes from a run of the scripts named below, on **simulated** bench_12v episodes scored against the simulator's own ground truth.
It is SIMULATION PERFORMANCE and says nothing about the physical rig. There is no composite score.
Episode sets: `C:\Users\vishu\Downloads\Torqva-data\phase2\applied` (backup `...\Torqva-backups\ai-intelligence-v2\applied`, checked with `sha256sum -c`).
Seeds: dev from 51000 (investigation), 58000 (recovery v2); frozen test from 52000 / 59000, disjoint from the suite (41001-41008). Manifests and their SHA256 were written before any engine was scored.
The frozen-test manifests carry `ROLE_GUARDED.json`. At the time of this development work they were **never opened or scored**; the final applied run opened them once (`applied/ACCESS_LOG.jsonl`, 21 Dec 2026, 20:26 local), and they are now historical (`BENCHMARK_INDEPENDENCE.md`).

## 1. Status

| Responsibility | Episode set | Baseline measured | Variant built | Pre-registered | Workspace |
|---|---|---|---|---|---|
| Investigation (C4 / Page 5) | yes: 190 dev (180 fault, 10 healthy), 190 test | yes (fixed detector) | none selected (shipped C4 unchanged) | yes | yes |
| Recovery (C5 vs Page 6) | yes: v2, 64 dev, 64 test (v1 superseded) | yes, both engines | Page 6 criteria v2 (SIMULATION variant); C5 unchanged | yes | yes |
| Recommendation (Page 4) | **not done** | no | no | no | no |
| Continuous (Page 7) | **not done** | no | no | no | no |

Copilot: no `copilot*.py` was edited (scoped out).

## 2. Investigation (scripts/simulation/p2_applied_investigation.py)

**Everything in the first version of this section was measured on a broken live detector and is superseded.** The live bench detector had been fitted on a bare engine at 13.4 V while scenarios run at 12.0 V (ROOT_CAUSE.md section 7, fixed by the architect). Results on the broken detector are kept as `results/*_brokendet.json` for the before/after record only. My bare-engine rig had the same mismatch, so it now applies the scenario defaults (`p2_applied_common.scenario_engine`: 12.0 V, 22 C, firmware ramp) and fits its models with `fit_live_bench_models`.

Rig: the real C1 detector flags the fault; the C3 posterior is formed from the flagged window; each policy then chooses tests from the C4 outcome model; every test runs on a copy of the plant taken at flag time (an assumption of the rig). Labels are read only in `score`. Unit: fault episodes the detector flagged.

| | broken detector (before) | fixed detector (after) |
|---|---|---|
| fault episodes flagged | 145/180 | **90/180** (imbalance 30/30, looseness 30/30, overload 15/30, supply_voltage 15/30, **cooling_failure 0/30, sensor_fault 0/30**) |
| healthy episodes flagged | 6/10 | 0/10 [0, 0.28] |
| top-1 before any test | 128/145 | **90/90** |
| shipped gate (info_gain) top-1 after, tests | 128/145, 7 tests | 90/90, 0 tests |
| shipped model, fixed order | 65/145 (80 confident and wrong) | 82/90 (8 confident and wrong), 103 tests |
| random order | 96/145 | 88/90, 76 tests |
| bench-fitted model, two forced tests | 145/145, 290 tests | 90/90, 180 tests, 69/90 unnecessary |
| bench-fitted model, fixed order | 139/145 | 90/90, 51 tests |

What this shows: the earlier "defect" (17 of 145 wrong posteriors, sensor_fault 0/15, gain from a bench-fitted outcome model) was produced by the broken detector's flagged windows. On the fixed detector the posterior is already right on every flagged fault, so tests have nothing to improve, the shipped gate correctly runs none, and forcing tests with the shipped model only hurts. **No investigation variant is selected; the shipped C4 is pre-registered unchanged** (`inv_shipped_unchanged`). The `ood_sticky`, `fitted_on` and `sim_factory` additions to `analysis/diagnostics.py` stay as inert switches (defaults reproduce the shipped behaviour; tested).
The weakness that remains is detection, not investigation: 90 of 180 fault episodes are never flagged, none of them cooling_failure or sensor_fault, so they never reach investigation (the architect already lists cooling as missed). The investigation benchmark cannot score faults that are not flagged.
Calibration (top-label confidence, 90 episodes, harness `ece`): ECE 0.0 before and after for the shipped policy (confidence and accuracy both 1.0); on the broken detector it was 0.113 (confidence 0.999, accuracy 0.883). With accuracy 1.0 on n = 90 the table cannot show over-confidence; this is a ceiling effect of an easy flagged set, not evidence of good calibration on harder cases.

## 3. Recovery (scripts/simulation/p2_applied_recovery.py)

Rig: the real `SimulationService` runs the scenario with `hardware_like_approval=True`; at the intervention time a scripted intervention is recorded in Page 6's recommendation store and a command record is given to C5; both engines are evaluated every 10 s on telemetry only. The truth class is fixed when the scenario is built (`full` = fault removed at the intervention, `none` = fault persists, `partial`, `worse` = a second fault begins, `recurrence`, and three not-assessable traps: motor stopped, sensor dropout, intervention not executed). Truth is read in `score` only (`backend/tests/test_torqva_p2_applied_rig_isolation.py`).

**First measurement was invalid (episode set v1, `results/recovery_dev.json`, superseded).** Page 6 said WORSE on `full` and `none`; C5 said UNRESOLVED. Two rig confounds, both measured:
1. Start-up thermal transient. A fault-free bench_12v run at 1500 rpm has a housing temperature of 31.0 C at 100 s, 33.8 at 200 s, a peak of 34.9 at 300 s and settles at about 31.2 C after 1000 s. v1 intervened at 150 s, while the housing rose about 3-4 C/min. Page 6's deterioration rule reads a housing delta of 3 C with a positive slope as DETERIORATED, so it flagged the warm-up, not the fault.
2. The service's own pipeline reduced the speed by itself (setpoint 1500 to 1050 to 735 rpm). Page 6 then called the runs NOT_COMPARABLE (demand shift) and C5 returned `operating_point_not_learned` (the detector has no bin at 735 rpm). `load_scenario(..., hardware_like_approval=True)` stops that (setpoint stays 1500, checked).
Episode set v2 (`recovery2/`, seeds 58000+ dev, 59000+ test): fault at 320 s, intervention at 520 s, 800 s episodes. The v1 selection file was replaced by one for v2 before any frozen-test episode was opened. v1 verdicts are not used anywhere.

**Third measurement: fixed detector (this is the current baseline).** The v2 episode set was re-run on the fixed live detector (one service instance for all episodes; the earlier v2 numbers on the broken detector are in `recovery2_dev_brokendet.json`).

| Measure (dev, 64 episodes, 8 per class) | C5 before | C5 after (fixed detector) | Page 6 shipped | Page 6 criteria v2 |
|---|---|---|---|---|
| final verdict equals truth | 28/64 | **34/64** | 20/64 | 22/64 |
| false recovery | 0/56 | 0/56 | 0/56 | 0/56 |
| missed recovery after a full recovery | 8/8 | **2/8** | 8/8 | 8/8 |
| decisive verdict where abstaining is correct | 0/24 | 0/24 | 8/24 | 8/24 |
| verdict flips per episode | 0.31 | 0.31 | 0.44 | 0.67 |

- **C5 now declares recovery.** 6 of 8 fully recovered episodes are RECOVERED, the 2 others abstain; `none` gives FAILED on 4 and abstains on 4; no false recovery in 56 not-recovered episodes. The earlier "C5 can never say RECOVERED" was the detector defect, as suspected. C5 is unchanged.
- **Page 6 PARTIAL_RECOVERY on an unchanged fault: persists, and traced.** On a `none` rotor_imbalance episode the verdict is "1/4 mandatory criteria improved (Abnormal current demand reduction)". The criteria are: current PASSED ("Current remained normal", the current was never abnormal for an imbalance fault), speed FAILED ("Shaft speed remained depressed 1492 to 1492 rpm", because the code treats any speed under a hard-coded 1500 rpm as depressed while the motor regulates to a 1500 rpm setpoint), housing FAILED (thermal stabilisation pending), vibration FAILED (0.181 g before and after), no persistent anomaly PASSED. A rule `failed and passed -> PARTIAL_RECOVERY` then turns a no-op pass into a claimed improvement. Both are defects in `intelligence/recovery.py` (`eval_cur`, `eval_rpm`, and the partial rule).
- **Fix (SIMULATION-mode variant, PHYSICAL unchanged).** `RecoveryVerificationEngine.criteria_variant` (default `"shipped"`; only the rig sets `"v2"`; `backend/tests/test_torqva_p2_recovery_variant.py` pins the default, that no product code selects v2, and that both branches are guarded; the existing 16 recovery-engine tests pass). In v2 a no-op pass is not counted toward PARTIAL_RECOVERY and a speed within 3 % of nominal and unchanged is a (no-op) pass. Effect on dev: `none` PARTIAL 6/8 becomes FAILED 6/8 (the correct class), `partial`, `worse`, `recurrence` PARTIAL becomes FAILED; the full-recovery episodes are unchanged (PARTIAL 4, abstain 4); verdict flips rose from 0.44 to 0.67.
- **Page 6 still does not declare recovery on any full recovery.** Of the criteria, the thermal one ("stabilisation pending", slope +0.33 C/min) and the demand-shift rule (NOT_COMPARABLE on excess_friction and supply episodes, where removing the fault changes duty) block it. I did not change either: the second is conservative design and I have no evidence the first is wrong rather than slow.

Selection (pre-registered): C5 unchanged plus Page 6 `criteria_variant = v2` (`rec_c5_unchanged_p6_criteria_v2`); the final run scores Page 6 shipped and v2 side by side.

## 4. Performance Evaluation workspace

`frontend/src/pages/evaluation/AppliedResultsPanel.jsx`, shown as the tab "Applied results" of `PerformanceEvaluationPage.jsx` in SIMULATION mode only, fed by `api.evaluationApplied()` = `GET /evaluation/applied`. Shows: baseline and candidate side by side with k/n and the interval, per-fault (or per-class) table, confusion matrix, latency median and p90, model and dataset version with episode-manifest hashes, calibration (ECE and reliability table), an inference-latency slot ("not yet measured" until filled), the label "SIMULATION - not physical validation", a missing value shown as "not computed" with the reason, and no composite score. Vitest: `frontend/src/tests/torqva_applied_results.test.jsx` (6 tests, the fixture is labelled as a fixture).
The results file is built by `scripts/simulation/p2_applied_build_results.py` (schema `torqva.p2.applied.results/1`): `results/applied_results_dev.json`.
**Route needed from the coordinator:** `GET /api/torqva/evaluation/applied` returning that JSON (404 or `{}` when the file is absent), any authenticated role, read only. The detection block (P/R/F1, per-fault detection rate, detection latency, calibration) is the architect's harness output; the panel renders the same block shape for any benchmark in `benchmarks[]` (fields `arms`, `per_fault`, `confusion`, `latency`, `calibration`). Calibration (investigation only; the recovery engines output verdicts, not probabilities, so it is not applicable there): see section 2; the table is in `applied_results_dev.json` (`benchmarks[0].calibration`).

## 5. Pre-registration and the final run

`docs/reports/ai-intelligence-v2/selection/applied/{investigation,recovery}.json` and `SHA256SUMS` (schema `torqva.p2.selection/1`, with a `responsibility` field). They are in a subdirectory because `p2_final_run.py` loads every `selection/*.json` as a harness candidate and would refuse them.
`scripts/simulation/p2_applied_final_run.py`: preflight (selection hashes, artifact hashes, manifest sidecars, output must not exist, access log must not already show the guarded role), opens each frozen-test manifest once with a line in `ACCESS_LOG.jsonl` (the harness record format), scores baseline and candidate. `--dry-run` uses dev episodes and writes no access-log line. The dry run result is in section 7.

## 6. What was not done

- Recommendation (paired forked plant, evidence classes, harmful-top-1, regret) and Continuous (drift, contamination, rollback, forgetting): no episode set, no baseline, no variant.
- Calibration (ECE / reliability) blocks in the results file; inference latency (left for the architect; both were added later by `scripts/simulation/p2_build_workspace_evidence.py`).
- The Copilot gap: `copilot.py` builds `performance_evaluation` context from `diag.benchmark.state(mode)` (the latest benchmark run: anomaly vs thresholds, forecast) only. The applied results file is **not** in that context, so Copilot cannot quote it (and therefore cannot mislabel it). To expose it later, the context builder would need to read the file and label it SIMULATION; not changed here (scope).
- The mode selection of the V2 engines in `service.py` / routes (the coordinator's).
- The full frontend suite and `check_repo_integrity.py` were not re-run after the last edits (only the two evaluation test files and the new Python tests). The architect re-ran both later; see `REPORT.md` §8.

## 7. Dry run of the final script

`python p2_applied_final_run.py --dry-run --dry-stride 16 --out .../results/applied_dryrun.json` completed in 77 s on 12 investigation and 4 recovery DEV episodes; re-run after the v2 recovery selection (`applied_dryrun2.json`, 70 s, same checks passed, 4 recovery v2 episodes) (every 16th): preflight passed (selection hashes, artifact hashes, manifest sidecars), `dry_run: true`, `role_scored: dev`, `access_log_lines: null`, and no `ACCESS_LOG.jsonl` was created. A second run with the same `--out` is refused (output exists). The dry-run numbers (n = 12 and 4) are wiring evidence only and are not results.
Final re-run on the fixed detector and the new selections: `applied_dryrun3.json` (70 s; Page 6 shipped and v2 both scored; the investigation candidate is the baseline, measured once). The real run was performed afterwards, once, on 21 Dec 2026 (`FINAL_applied_v1.json`; results in `REPORT.md` §3.4 and §3.5). Preflight finding fixed on the way: the manifest sidecars record the digest of the text written, and Windows wrote the files with CRLF, so the check hashes with CRLF read as LF (`write_manifest` now writes LF).
