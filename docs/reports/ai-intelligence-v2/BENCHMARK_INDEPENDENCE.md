# Benchmark independence: what evidence is spent, and how to get new evidence

**SIMULATION PERFORMANCE - NOT PHYSICAL VALIDATION.** This note is about the simulated suite `torqva-ai-bench-v1` and the applied episode sets. It says nothing about the physical rig.

## 1. What has been opened

Each guarded role was opened once, in the final run of Phase 2, and is now **historical**. The access logs record it:

| Log | Roles opened (one line each, `repeat: false`) | Local time on 21 Dec 2026 |
|---|---|---|
| `C:\Users\vishu\Downloads\Torqva-data\phase2\suite\ACCESS_LOG.jsonl` | `test` (400 experiments), `ood_motor`, `ood_operating`, `ood_faults`, `ood` (150 each) | 20:23 to 20:25 |
| `C:\Users\vishu\Downloads\Torqva-data\phase2\applied\ACCESS_LOG.jsonl` | investigation `test` (190 episodes), recovery `test` (64 episodes) | 20:26 |

Five core lines and two applied lines: the counts in `REPORT.md` section 2. The results are in `FINAL_core_v1.json` and `FINAL_applied_v1.json`; the raw per-experiment outputs, which let any statistic be recomputed without reopening the data, are in `FINAL_core_v1.raw.json.gz`.

## 2. Consequences

- **A model change made after seeing those results cannot claim independent evaluation on those roles.** This covers any change to a candidate, a threshold, a feature set, a selection rule, a pre-registered setting or a baseline arm, whether or not the change was motivated by the result. Re-scoring a changed model on `test` or `ood*` gives a number that is no longer a held-out estimate. If it is reported at all, it must be labelled "re-use of a spent test set, not independent".
- The access guard (`sim_evaluation.load_split(..., final=True)`) refuses a second access to a role unless `allow_repeat=True`. A repeat is logged as `repeat: true` and is a protocol violation to be reported with the number it produced. Do not pass `allow_repeat` to improve a figure.
- The development roles (`train`, `val`, `cal`) remain usable for development. Their numbers are development numbers (`CORE_MODELS.md`, `APPLIED_MODELS.md`), not final evidence.
- The Baseline 2 test split (seed 4242) was spent in Phase 1 and is not part of this suite.
- Any Phase 2 corrections that touch code or documents leave the frozen result files unchanged; the correction pass re-measures nothing on the guarded roles.

## 3. Protocol for any new evaluation

Independent evidence needs a new dataset. Follow these steps in order, and do not reorder them.

1. **New seeds.** Choose base and configuration seeds disjoint from every earlier dataset: the suite (41001 to 41008), the applied sets (51000 and 58000 for development; 52000 and 59000 for the frozen test), Baseline 1, Baseline 2 and the root-cause datasets. Check disjointness in code, as `p2_specs.py` does.
2. **Freeze before training.** Generate all roles, then write the manifests and `SHA256SUMS`, mark guarded roles with `ROLE_GUARDED.json`, and verify with `sha256sum -c`. Record the content hash of each manifest. Only then fit anything. Keep a backup copy outside the repository and verify it.
3. **Separate by experiment and by motor configuration.** One experiment never appears in two roles. A held-out role must use motor configurations the training role never saw; an out-of-distribution role must differ on one axis at a time (motor parameters, operating conditions, fault kinds), so a failure can be attributed.
4. **No overlapping-window leakage.** Windows of one experiment are autocorrelated. Never split windows of one experiment across roles, never calibrate and evaluate on windows of the same experiment, and compute confidence intervals by bootstrap over experiments, not over windows.
5. **Hidden labels.** A candidate sees one experiment's rows in time order under an opaque id with a seeded time offset: no experiment id, scenario, noise setting, fault kind or onset time. Measure and correct generator imbalances (noise or profile by class, the onset prior) before the freeze.
6. **Selection and calibration on separate splits.** Select on `val`, calibrate thresholds on `cal`, never both on one split. Pre-register the selection (`selection/*.json`) with its checksums before the final run. Baseline arms added later must be added before any guarded access.
7. **Evaluate after selection, once.** Open each guarded role once, in one run, through the logged guard, and only after the selection is hashed. Report successes and failures together, with the same metric definitions (one false-positive-rate definition, unscored windows counted as no alarm, events with no scored window reported as not assessable).
8. **Say what the evidence is.** A new simulation result is SIMULATION PERFORMANCE. Only recorded rig sessions with known healthy and induced-fault states give physical evidence (`REPORT.md` section 7).

## 4. Status of this note

Written in the Phase 2 correction pass from the access logs and `DATA_PROTOCOL.md`. It adds no measurement.
