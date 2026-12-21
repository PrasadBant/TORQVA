# Core AI models: Phase 2 candidates (Agent 2)

Every number below comes from a run on the **val** split of suite torqva-ai-bench-v1 (200 experiments, 60,000 windows), calibrated on **cal** where a candidate has a threshold. At the time of this development work the guarded roles (test, ood*) had not been opened (they were opened once afterwards, in the final run; see `REPORT.md` and `BENCHMARK_INDEPENDENCE.md`); the `--dry-run` preflight scored them with val as a stand-in. Raw results are in `Torqva-data/phase2/dev_p2core/` (outside the repository). CIs are cluster bootstraps over experiments. Nothing here is a physical-rig result.

## Anomaly detection (val)

| Candidate | Event recall [CI] | fpr_all_healthy [CI] | Healthy-transient FPR | False-alarm eps/h | Median latency (s) |
|---|---|---|---|---|---|
| (a) existing | 0.369 [0.281, 0.470] | 0.00053 [0.00027, 0.00083] | 0.0032 | 0 | 7.5 |
| (b) existing + cal quantile 0.999 | 0.369 | 0.00040 [0.00020, 0.00064] | 0.0029 | 0 | 7.5 |
| (b) cal quantile 0.995 | 0.386 [0.300, 0.479] | 0.0027 [0.0020, 0.0036] | 0.0070 | 0 | 7.0 |
| (c) robust regimes, steady, no noise term | 0.361 [0.273, 0.463] | 0.00047 [0.00024, 0.00072] | 0.0032 | 0 | 7.0 |
| (c) + estimated noise regimes | 0.325 [0.237, 0.422] | 0.00060 [0.00028, 0.00098] | 0.0 | 0 | 8.0 |
| (d) transient-aware, no noise term | 0.438 [0.341, 0.539] | 0.00090 [0.00059, 0.00124] | 0.0047 | 0 | 7.0 |
| (d) the same **without vhf** (**selected**) | 0.442 [0.346, 0.545] | 0.00103 [0.00069, 0.00140] | 0.0051 | 0 | 7.0 |
| (a) existing without vhf | 0.369 [0.281, 0.470] | 0.00057 [0.00030, 0.00088] | 0.0032 | 0 | 7.5 |
| (d) transient-aware + noise regimes | 0.474 [0.368, 0.573] | 0.0017 [0.0002, 0.0040] | 0.0074 | 0.28 | 8.0 |
| (e) Page 2 SIM Layer B | 0.141 [0.097, 0.193] | 0.80 [0.78, 0.82] | 0.185 | 24.5 | 68 |

Findings:
- **Threshold stability.** The existing detector trained on two disjoint halves of train gave fpr_all_healthy 0.0996 and 0.0008 (the instability in ROOT_CAUSE.md reproduced). Candidate (d) without noise gave 0.00073 and 0.00090 (recall 0.41 and 0.52). A 500-resample bootstrap of the cal split gave k 95% [1.30, 1.87] and val FPR 95% [0.0006, 0.0022]. The b995 candidate: FPR 95% [0.0015, 0.0075]; unstable across halves (calibrated k 35.0 vs 0.75).
- **vhf ablation.** (d) without vhf is within CI of (d) with it on recall and FPR (0.442 vs 0.438; 0.00103 vs 0.00090), so it is selected: simpler and without a simulation-only column. Two-half stability: FPR 0.0011 and 0.0008 (recall 0.42, 0.52); cal bootstrap k 95% [1.28, 1.93], val FPR 95% [0.0006, 0.0022]. The existing detector without vhf is **not** stabilised by dropping vhf: half-train FPR 0.071 vs 0.0008 (with vhf: 0.0996 vs 0.0008). On this suite dropping vhf did not raise the existing detector's recall either (0.369 both). The ROOT_CAUSE Finding 3 effect was not reproduced for the existing model on these halves. Whether v1x/v2x/v3x exist on the physical device is NOT VERIFIED.
- **Noise conditioning did not pay off.** The noise estimate (causal median of |delta current|, separates the three noise levels at about 0.94 Spearman) lowered recall for (c) and added false-alarm episodes for (d). It is registered off.
- **CIs overlap everywhere**: no candidate is shown to beat the existing detector on recall. (d) is chosen for the stability result and its transient recall, not for a significant gain.
- **Unscored windows**: (d) leaves 2 events not assessable against 37 for the existing detector, because transient windows are scored.
- **Weak spots**: cooling_degradation is detected in 2 of 37 events by every candidate; sensor_drift 4-5 of 41. Per kind and severity tables are in the dev JSONs.
- **(e) Duplication (§16).** Layer B alone, fed the 7 columns of the benchmark session format, flags 80% of healthy windows. Evidence supports **not using it as an anomaly detector on the SIM path**. This is a simplified wrapper (Layers A and D disabled, per-timestamp capture of the Layer B counting rule), so the architect should confirm before retiring the code. Layer B's physical use is untouched.
- (f) Isolation Forest not run: (c) and (d) left no gap that a different model class is shown to close.
- **Physical mode**: the registered (d) reads no sim-only column (vhf dropped), but it has no physical evaluation; the with-vhf variants must not be recommended for physical mode.

## Fault diagnosis (val; 204 scored events)

| Candidate | Confident | Abstained | Not decided | Acc. when confident | Acc. all events | Macro-F1 | ECE |
|---|---|---|---|---|---|---|---|
| existing | 59 | 1 | 13 | 1.00 | 0.289 | 0.426 [0.357, 0.522] | 0.010 |
| diag-covariance Gaussians | 45 | 20 | 13 | 1.00 | 0.221 | 0.330 | 0.150 |
| full covariance + unknown, with vhf | 66 | 5 | 13 | 1.00 | 0.324 | 0.458 | 0.036 |
| the same without vhf (**selected**) | 66 | 8 | 11 | 1.00 | 0.324 | 0.458 | 0.052 |

- The abstention coverage is 0.324 [0.263, 0.390]; accuracy among confident decisions is 1.0 on 66 events.
- Outcomes: confident, ambiguous, **unknown** (best class likelihood under a floor taken from the 5% quantile of cal known-class events), **insufficient** (fewer than 8 flagged windows, `decided: False`).
- The difference from the existing model is within CI. The real bottleneck is detection: 120 of 204 events are missed upstream, and cooling_failure (3 train samples) is never classified.
- Not verified: behaviour on unseen faults or multi-fault events (val has none, `multi_hypothesis` is null); the unknown floor was exercised only on known classes. The ECE is near zero because probabilities saturate in the top bin.

## Prediction (val)

- For rpm, vib_rms and current the existing forecaster's mean equals persistence (identical MAE and RMSE at every horizon bin). For housing it is slightly worse than persistence on MAE (0.490 vs 0.486 at 1-5 s; 1.89 vs 1.86 at 21-30 s) and slightly better on RMSE at long horizons (2.10 vs 2.14). Both are biased low for housing (-0.49 to -1.9 C).
- Cluster bootstrap over experiments (seed 20250101, 1000 resamples), existing minus persistence: for rpm, vib_rms and current the difference is exactly 0 in every band. For housing, MAE difference +0.0042 [0.0013, 0.0071] (1-5 s), +0.0115 [0.0043, 0.0190] (6-10 s), +0.0224 [0.0078, 0.0357] (11-20 s), +0.0370 [0.0119, 0.0604] (21-30 s): existing is significantly worse on MAE. RMSE difference -0.0054 [-0.0092, -0.0018], -0.0127 [-0.0217, -0.0031], -0.0232 [-0.0404, -0.0060], -0.0357 [-0.0655, -0.0061]: significantly better on RMSE. The effects are small (under 0.04 C).
- Conformal intervals calibrated on cal in per-experiment blocks (alpha 0.1), coverage with bootstrap CI (persistence base): rpm 0.893 [0.868, 0.915] to 0.896 [0.870, 0.919]; vib_rms 0.885-0.897 (lowest CI [0.856, 0.909]); current 0.893-0.900; housing 0.936-0.941, CI lower bounds 0.917-0.923, so housing over-covers. Full table per signal and band: `Torqva-data/phase2/dev_p2core/fc_ci.json`.
- Selected: persistence + conformal (simplest). No RUL or failure-date claim is made.

## Edge AI: existing models retained, not re-evaluated on the suite

- **Can the suite feed ea-sim-0.1.0? No, not as it stands.** The model input is 23 values (22 `edge_feat_v1` features plus a speed context), computed from a 1024-sample audio window (dbfs, crest, zcr, kurtosis, 4 spectral features, 14 band powers; `edge_ai/schema.py`). `ea-sim` is fed windows that `synth.window_from_sim` builds from the simulator's acoustic SUMMARIES. The suite rows carry only `sound_dbfs`, `sound_valid`, `vib_crest` and `vib_dom_freq`. What would be needed: either the generation-time extras (`sound_rms`, `sound_crest`, `sound_dom_freq`, `sound_centroid`, three band percentages in `feature_contract.EXTRA_COLUMNS`) plus a decision to rebuild windows through `window_from_sim`, or a regeneration with the raw sound stream. I did not check whether the stored feature caches hold those extras: NOT VERIFIED. No training and no sim-only candidate; no `selection/edge.json`.
- **Size and host latency** (`scripts/simulation/p2_core_edge_timing.py`; HOST numpy int8 reference on this laptop, NOT ESP32-S3; 3,000 calls, batch 1, after warm-up):

| Model | Layers | Parameters | INT8 bytes | Median ms | p95 ms |
|---|---|---|---|---|---|
| ea-0.1.0 | 23-8-3-8-22 | 449 | 736 | 0.042 | 0.065 |
| ea-sim-0.1.0 | 23-96-24-96-22 | 9,166 | 10,832 | 0.056 | 0.065 |

  The loop includes input quantisation and the reconstruction score. Feature extraction is separate (recorded in the metadata as 0.062 and 0.071 ms, same host caveat).
- **Existing evidence** (`docs/reports/TORQVA_EDGE_NEURAL_AI_IMPLEMENTATION_REPORT.md`; synthetic data only, none physical): ea-0.1.0 trained on synthetic acoustic sessions, `firmware_integrated` true, never physically calibrated or validated. On `test_main` the neural model does not beat the strong statistical baseline (0.912 vs 0.923). Under domain shift F1 is similar (0.898 vs 0.900) with far fewer false alarms (1.5% vs 11.2%). ea-sim on `sim_test`: neural INT8 AUROC 0.971 (FP32 0.986) against 0.981 for a speed-aware level/crest baseline.
- **Quantisation finding:** it hurts the larger ea-sim more (rank correlation 0.918, recall 0.815 to 0.780). INT32 accumulators are bit-identical between Python and firmware C on 3,000 vectors for ea-0.1.0.
- **Domain-mismatch finding:** the physical-style model scored a healthy simulated motor 5-9 times over its threshold, which is why ea-sim exists. Cooling failure and supply-voltage faults are acoustically silent in the simulator (alarm 0.8% and 1.8% of windows).
- ea-0.1.0, the physical schema and the firmware were not touched.

## Reproduction and files

Code: `backend/torqva/analysis/candidates/` (anomaly, diagnosis, forecast, selection), `analysis/thermal_v2.py`. Drivers: `scripts/simulation/p2_core_{anomaly_dev,diag_dev,forecast_dev,forecast_ci,threshold_stability,edge_timing}.py`. Pre-registrations: `docs/reports/ai-intelligence-v2/selection/{anomaly,diagnosis,prediction}.json` with `SHA256SUMS`. `python scripts/simulation/p2_final_run.py --dry-run` passes the preflight on all three. Selector interface for the architect: `factory = "torqva.analysis.candidates.selection:<name>_factory"`, parameters from `factory_kwargs`; the shipped default stays the existing model in both modes.
