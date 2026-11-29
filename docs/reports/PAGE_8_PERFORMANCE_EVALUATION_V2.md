# TORQVA V2.0 — Page 8: Performance Evaluation (`#/evaluation`)

Status: **software implemented and verified; all results SYNTHETIC; physical accuracy UNAVAILABLE.**

## Architecture (`backend/torqva/intelligence/benchmark.py`, `DiagnosticsService.benchmark`)
- Runs the **real** Page 2 (`AnomalyEngine.analyze_session`) and Page 3 (`PredictionEngine.analyze_session`) engines on labelled scenarios from an independent generator, in an isolated throw-away folder with engines that persist nothing. Ground truth is the generator's label/onset, never TORQVA output. A conventional fixed-threshold baseline sees the same rows.
- Suites are frozen and hashed (`definition_digest`); every run stores digests, seed, environment and reproduction line; same seed ⇒ identical metrics (tested). Runs are append-only; unfavourable results are kept. Bounded single worker, cancellable, restart-safe. A mode only sees its own runs.
- Metrics carry sample counts and Wilson 95 % intervals; undefined metrics are `None` with a reason, never 100 %. No composite accuracy percentage exists anywhere.

## Results (seed 20260101, run on this machine; synthetic scenarios — not physical)
| Suite | Result |
|---|---|
| Anomaly, Page 2 vs fixed thresholds (17 scenarios: 11 faulty, 6 healthy) | Page 2: TP 11, FP 0, TN 6, FN 0 (recall 11/11, 95 % CI 0.74–1.00). Fixed thresholds: TP 4, FP 0, TN 6, FN 7 (recall 4/11 = 0.36, CI 0.15–0.65). Thresholds missed all sub-limit faults (small overcurrent, mild sag, thermal ramps, drift, current dropout). |
| Ablation (same scenarios) | engineering layer only 2/11, statistical layer only 10/11, hybrid 11/11; all specificity 6/6 |
| Forecast +30 s vs persistence (20 origins/signal) | housing MAE 0.243 °C vs 0.834 (skill 0.71, interval coverage 0.60); current and rpm: **no better than persistence** (skill 0.00), coverage 0.85 |
| Learning integrity (Page 7) | 0 models existed in the review state, so only the physical gate was checked (only verified recordings eligible: true) |
| Backend latency / Copilot | in-process p50/p95/p99 per call recorded; 4 deterministic Copilot questions passed; **raw language model NOT run** |

**Read these carefully.** Page 2's 17/17 is on easy step-change scenarios, with a small sample; zero errors in 17 cases does not establish perfect performance, and Page 2's offline mode derives its baseline from the same recording. The author chose the scenario magnitudes (spanning below-to-above the baseline's limits). Forecast intervals treat overlapping origins as independent and are optimistic. The previously reported physical thermal coverage (9.1 %) is not improved by anything here.

## Completion pass (second session): extended evaluations
Engine `performance-evaluation-v2`, 14 frozen suites. New modules `bench_harness.py` (isolated rig: deterministic clock, fake bridge with write trap, every store in a throw-away folder) and `bench_suites.py`. Full results with sample counts are in `TORQVA_V2_FINAL_SOFTWARE_ACCEPTANCE.md`; headline: Page 1 10/10 checks; Page 4 irrelevant-in-top-3 2/6, duplicates 7/29; **Page 5 precision 0.55 / recall 1.00 / F1 0.71, healthy abstention 0/3** (12 scenarios, none from the development benchmark; 72 %/100 % kept as historical); **Page 6 accuracy 12/13, false recovery 1/11** (13 scenarios written after the 28-case development benchmark); Page 7 11/11 checks and a 4.0 % false-alarm rate on 4 unseen recordings; reference ablation shows no detection advantage; real `llama3.2:3b` evaluation: raw grounded 6/8, 2 raw unsupported claims replaced by fallback (2/8), final 8/8; 40 s smoke soak with rising tick latency.
Metric definitions changed after first sight, recorded here: the Page 4 "benefit claim" metric originally counted any non-null benefit and was corrected to count only unlabelled or calibrated-claiming benefits; Page 1 W6 was redefined (see acceptance report); the scripted telemetry gained realistic voltage jitter. Page 5/6 scenario tables and expectations were not changed after results.
PDF export is now available (shared `pdf_report.py`); the UI shows every new card with sample counts, scope and limitations; the Copilot LLM card separates raw from final answers and shows fallback frequency.

## Not evaluated (listed in the UI with reasons)
Page 5 multi-label investigation (development benchmark reused nowhere), Page 6 on unseen scenarios, Page 4 relevance, physical detection/forecast/recovery accuracy, raw LLM responses and fallback frequency, frontend render/bundle/soak tests, long-run communication soak, remaining-useful-life. Motor operating performance and device-link counters are shown only when live physical telemetry exists (mechanical efficiency is UNAVAILABLE: no shaft torque/power).

## UI (`pages/evaluation/PerformanceEvaluationPage.jsx`)
Summary, Module performance (confusion matrices, per-fault recall, forecast table), Scientific detail (ablation, filterable scenario table), Motor & link, System & Copilot, Benchmark laboratory (suite/seed selection, real progress, cancel, history), Failure analysis, Reports (JSON/CSV; **PDF unavailable**, no generator installed). Physical measured-statistics and simulation benchmark views remain as tabs.

## Defects fixed in hardening
Runs leaked across modes (fixed + test); unrounded floats and "100 %" wording in disclosures; scenario IDs `C1–C3` collided with reserved layer-ID text (renamed `OC1–OC3`); confusion counts printed as "11.00".

## Verification
`test_torqva_performance_evaluation.py` 22 tests (hand-computed metrics, Wilson, undefined handling, generator truth, frozen digests, reproducibility, isolation, cancel/failure/persistence, API/RBAC, zero writes); `test_torqva_p78_copilot.py` 4; frontend `torqva_evaluation_page.test.jsx` 9. Browser (`e2e/page8-visual-review.mjs`): 25 screenshots, 0 errors/overflow/clipped controls, running-progress state captured.
