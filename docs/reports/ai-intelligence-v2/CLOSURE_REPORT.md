# Phase 2 final corrections: closure report

**SIMULATION PERFORMANCE - NOT PHYSICAL VALIDATION.** Every model figure here is from the bench_12v simulation engine. All work was software-only: no serial port,
motor command, firmware change, flash, OTA or GPIO change. Nothing is committed or pushed. The scientific results are in `REPORT.md` (§0 separates the active
runtime from the experimental candidates). This report covers the corrections requested after it.

## 1. The six earlier decisions

| Decision | Resolution |
|---|---|
| Rerun the rest of the backend suite | Done in full on the final code: section 7 |
| Gate the start-up fit to Simulation | Replaced by lazy initialisation: nothing is fitted at boot in any mode (section 3) |
| The `MDL-PHY-0001` residue | Quarantined with all 20 bench models; the Physical active model is now none. A second, larger contamination was found and repaired (section 2) |
| Which recovery verdict to show | Simulation: the incident pipeline (C5) is authoritative and Page 6 is shown beside it. Physical: Page 6 is the only engine (section 4) |
| Retire Layer B and `analysis/learning.py` | Both kept on evidence (section 5) |
| Commit | Not done. It waits for your review |

## 2. Physical learning-state contamination

**Backups.** The backups were made before any change, and every one verifies against its SHA256SUMS:
- the full snapshot of `backend/data` (2154 files): `Downloads/Torqva-backups/ai-intelligence-v2/backend-data-20261221-213953`;
- a per-file backup at each repair step: `learning-repair-20261221-221603` and `learning-repair-20261221-221616` in the same folder.

**What was contaminated.** Records were identified by a mechanical rule (timestamps at or above the bench clock, epoch 1.8e9 = 2027-01-15) and by provenance fields.

- **`continuous_intelligence.json` (Physical mode).**
  - All 20 datasets, models and jobs were made by Performance Evaluation bench suites (`created_by` bench, device RIG-BENCH, sessions `abl_*`). They came in four batches on 6, 7 and 11 Dec.
  - `MDL-PHY-0001` was activated by "bench" on 6 Dec and stayed the active Physical model until this repair.
  - The only legitimate history is the operator's: 2 refused datasets and 4 assessments.
- **Four other stores, written on 21 Dec at 18:14 by a probe running on the bench fixture bridge and clock:**
  - recovery verifications: one revision moved the real Physical record `REC6-PHY-0034` to NOT_COMPARABLE;
  - investigations;
  - recommendations;
  - prediction history: 42 forecasts and 1 warning.
  - The exact script file was not identified. The evidence is strong but circumstantial.

**Repair** (`scripts/simulation/p2c_repair_learning_state.py`: idempotent, dry-run by default, every removed record kept in `repair_log.json`).
- **Continuous learning:** the 20 bench models are quarantined and their records kept. A quarantined model is refused by activate and by rollback, and is never served. The active model is none, and the activation stack is cleared.
- **The four other stores:**
  - the fixture-stamped items are removed;
  - the latest Physical recovery verdict is the real `REC6-PHY-0033` again;
  - a `contamination_reverted` audit event records the repair.
- **Check after repair:** 0 future timestamps remain.
- **Unresolved:**
  - the stores are capped, so legitimate items the fakes pushed out cannot be recovered or shown to have existed (16 recommendation history, 14 events, 1 investigation, possibly forecasts);
  - the prediction residual aggregates the fakes may have updated cannot be separated;
  - the previous active investigation and recommendations regenerate from live data.

**Cause and fix.**
- **Cause:** six engines (recovery, investigation, recommendation, prediction, learning hub, benchmark) fell back to the real `backend/data` whenever `PYTEST_CURRENT_TEST` was unset.
- **Fix:** `backend/torqva/storage_paths.py`.
  - An engine built without a path now persists nothing.
  - Only `backend/main.py` registers the real directory.
  - Under pytest the real directory is refused even when registered, because one test executes `main.py` in-process.
  - `TORQVA_DATA_DIR` relocates the whole root, and `p78_review_env.py` now sets it together with `TORQVA_SIM_MODEL_CACHE`.
- **Tests:** `test_torqva_p2c_isolation.py` and `p2c_learning_repair.py` (quarantine), plus a storage_paths test in `test_torqva_p2c_model_routes.py`.
  - The isolation probe, run on an old-tree copy, recorded 14 write violations. The new tree records 0.
- **Browser runs:** both left `backend/data` unchanged (0 of 2154 files changed), checked by hash snapshots before and after.
  - An earlier run did write two model-cache files there, through the review stack before its cache was redirected. They were found by the snapshot diff and removed.

## 3. Start-up computation

- **Before:** `warm_up()` fitted the research set and two live detectors on every boot, including in Physical mode.
- **Now:**
  - nothing is fitted at boot;
  - the models fit lazily on the first Simulation need, or when the Simulation workspace opens;
  - a per-key lock prevents duplicate fits;
  - a versioned disk cache, keyed on feature contract, engine version, fit configuration and a fitting-code hash, avoids refits after restart (`sim_model_store.py`);
  - a failed fit returns 409 "model unavailable" and starts no run. No other model is substituted;
  - the status is `GET /simulation/models/status` (viewer), and the Simulation status strip shows it.

Measured with `scripts/simulation/p2c_startup_measure.py`, recorded in `evidence/startup_measurements.json`. Each run was an idle Physical boot for 90 s, on an isolated port with isolated state. Other agents shared the CPU during the runs.

| Idle Physical boot, 90 s | Before | After |
|---|---|---|
| CPU seconds | 52.5 | 10.6 |
| Peak RSS | 418 MB | 127 MB |
| p95 / max latency, authenticated route | 138.5 / 2338 ms | 26.9 / 79 ms |
| Time to ready | 2.45 s | 2.64 s |

First Simulation start:

| Cache | Total | Breakdown |
|---|---|---|
| Cold | 37.4 s | research set 9.0 s + live fit 28.4 s |
| Warm | 10.9 s | the live detector loads in 0.01 s; the research set is not cached |

- **Not measured:** memory and latency during a fit.
- **Browser check:** status went `not_initialised` → `fitting` → `ready` in about 23 s and never `failed`.

## 4. Recovery Intelligence

- **The two engines answer different questions.**
  - C5 asks whether fresh post-acknowledgement windows sit in the learned anomaly band and are not worsening.
  - Page 6 compares before and after windows with a healthy reference.
  - They differ in settle times, window rules and trend estimators. Only Page 6 has partial recovery and recurrence.
- **Consolidated** into `analysis/recovery_evidence.py`:
  - window statistics;
  - one trend estimator (equal to `np.polyfit`, tested);
  - the missing-data rule.

  Neither engine's decision rule changed, so the Phase 2 results still describe them.
- **Outcome vocabulary.** It is derived when a record is read; stored verdict strings are unchanged (REQUIRED COMPATIBILITY in the register). The five outcomes:
  - recovery supported;
  - partial recovery;
  - no recovery;
  - insufficient evidence;
  - not evaluated.
- **Lifecycle kept separate.** Incident closure is not an input to the assessment, and a test checks this. The `RecoveryAuthority` card shows the authoritative engine, both answers, and the reason when they differ.
- **Not done.** Recovery accuracy is still inadequate (34/64 and 20/64). Neither engine recognises worsening or recurrence. Improving that is research, deferred, and would need a new episode set. Criteria v2 stays non-default.

## 5. Duplicate implementations

- **Layer B (anomaly) is retained.**
  - It is the backend `AnomalyEngine` and the only anomaly detector in Physical mode. The page computes no detections of its own.
  - In Simulation it reuses C1's per-bin statistics where a bin exists.
  - The page now says which detector produced the result.
  - Suppressing Layer B in Simulation where C1 is present would change live behaviour; that is left to you.
- **`analysis/learning.py` is retained, marked UNCERTAIN.**
  - `CaseRecord` and `LabelSource` are live: `pipeline.py` imports them and `/cases` serves them.
  - The registry functions are test-only.
  - Wiring or retiring them is your decision.
- **No new parallel architecture was added.** The domain notice reads the existing status route.

## 6. Copilot

- **Root cause.** The check for whether a passage answers the question was lexical. A table row labelled "Cost" that holds seconds counted as stating a cost. Nothing decided what kind of fact a question needs. And an attached incident skipped the scope check, which the browser run found.
- **Fix (general):**
  - `classify_scope` decides from the question alone whether it needs money, a business attribute or an external fact.
  - A money question is answered only by a passage that states an amount. Otherwise Copilot names the missing information: price or tariff, operating hours, and the measured power when one exists.
  - Research reports are recognised by their banner and weighted down unless the question is about an evaluation, and quoted research is labelled as simulation evaluation.
  - Out-of-scope and evaluation questions keep this handling with an incident attached.
  - No refusal is hard-coded and no document was reworded: the original "Cost" rows are back, and a fixture with a `| Cost |` row proves the fix.
- **New independent benchmark:** `docs/eval/copilot/gold_p2c_v1.json`, sha256 `bf44fb8f…81fc`, frozen before the fix.

  | Subset | Before | After |
  |---|---|---|
  | Dev | 11/20 | 15/20 |
  | Held-out, scored once | — | 15/19 |

  - All out-of-scope items are declined.
  - Answerable document questions remain weak: 4/9 on dev and 4/8 on held-out.
  - Historical gold sets and heldout-v2 are unchanged and were not re-scored.
- **Open defect.** An evaluation question about the experimental detector's false-positive rate retrieves the Phase 1 baseline report instead of `REPORT.md`. The research label is correct, but the content is for the wrong detector. It is the same retrieval weakness as dev item p23 and was not tuned further, because the held-out subset is spent.
- **Not verified:** Copilot with a language model. Every evaluation ran model-free.

## 7. Regression and browser verification (final code)

**Backend.**
- `scripts/testing/p2c_batched_pytest.py` ran 20 non-overlapping batches, reconciled against the collected manifest. Logs are in `Downloads/Torqva-data/phase2/correction/batched_pytest_final/`.

  | Collected | Executed | Passed | Failed | Skipped | Unexecuted | Peak RSS | Time |
  |---|---|---|---|---|---|---|---|
  | 2585 | 2585 | 2582 | 2 | 1 (POSIX-only) | 0 | 927 MB | 1243 s |

- **Failure 1, the integrity test:** fails only because the new files are untracked. Under a temporary git index it passes 53/53, and `check_repo_integrity.py` reports 0 errors.
- **Failure 2, `test_job_done_progress_and_result`:** intermittent, and a real race in `simulation/jobs.py`. A job became DONE in one locked section and got its finish time in a later one, so a reader could see a finished job with no finish time.
  - Fixed by setting both together.
  - A probe on the old code saw 1 such job in 600; the new code saw 0.
  - New invariant test added. The job and dataset files pass 104/104 after the fix.
- **Since the full run:** only `jobs.py` and its test changed, and both were re-run.

**Frontend.** Vitest: 85 files, 1015 tests, all pass. `vite build` passes.

**Browser.** Isolated stack on 8032/5191; scripts in `frontend/e2e/p2c-*.mjs`, screenshots in the session scratchpad.
- **Passed:**
  - model readiness states;
  - the domain notice on all 8 intelligence views and absent elsewhere;
  - a non-zero-load run flagged outside the domain, with speed kept and the gate reporting insufficient evidence with no corrective action;
  - the recovery authority card and the anomaly "which detector" line;
  - Applied results labelled "experimental, not promoted" and "ACTIVE runtime in Simulation";
  - the Copilot money question declined with an incident open;
  - no non-GET device, serial, OTA or provisioning request;
  - `backend/data` unchanged.
- **Open:**
  - the Copilot evaluation-retrieval defect (section 6);
  - one transient Chrome renderer crash, not reproduced;
  - "Failed to fetch" on a run request during a fit was not reproduced: the request returned 200 after 21 s, and concurrent requests stayed responsive.
- **Smoke-checked only:** Live Monitor and the Diagnostic Workflow were checked for rendering and the presence or absence of the notice. Their results were not checked one by one.

## 8. Benchmark independence

The Phase 2 test and out-of-distribution roles were opened once and are historical (`BENCHMARK_INDEPENDENCE.md`).
- **No model was retrained or reselected in this correction phase.**
- **The Copilot fix** was scored on the new gold set, not on heldout-v2.
- **The recovery consolidation** kept both decision rules unchanged, so no re-scoring was needed.
- **Future model work** needs new seeds and frozen manifests, following the 8-step protocol in that document.

## 9. Generalisation and simulation control

- **Limits stated in the application.** The live detector's domain is the nominal motor at zero load, default noise, the run's supply, 600–1800 rpm. Outside it, detectors raised false alarms on 25–61 % of healthy windows. This is stated in:
  - `MODEL_CARDS.md`;
  - `REPORT.md` §7;
  - the Simulation-mode notice on every intelligence page.
- **Behaviour outside the domain** (`incident_pipeline/domain.py`):
  - the gate escalates with "insufficient evidence";
  - the supervisor refuses pipeline-sourced speed actions;
  - the safety stop and human commands are unchanged;
  - it applies to bench_12v simulation only.
- **Tested in `test_torqva_p2c_domain.py`:**
  - healthy runs;
  - startup and acceleration;
  - a load change;
  - an unsupported condition;
  - repeated runs;
  - missing measurements (checked only as "no automatic action");
  - a reset (checked only for the domain flag);
  - the original false-incident defect, which stays fixed.
- **A paired run confirms the gate:** the same fault inside the domain gets a speed cut, and outside it gets only an escalation.
- **Physical mode is untouched:** control, firmware and protections are unchanged.

## 10. Model registry status

| Model | Status |
|---|---|
| Physical active model | none: 20 bench models quarantined |
| Simulation live detector | fitted lazily, cached by version (the ACTIVE runtime in Simulation) |
| Research set (C1 / hypothesis) | unchanged |
| Experimental candidates (`selection/*.json`) | evaluation harness only, **not promoted** |
| Edge AI | ea-0.1.0 and ea-sim-0.1.0, unchanged |

## 11. Remaining scientific limitations (unproven research, not verified improvements)

- **Detection:** event detection is 49.6 %, and the 95 % target was not met. Cooling detection is 4/93. Out-of-distribution false alarms are 25–61 %.
- **Diagnosis:** gains are within noise.
- **Recovery:** accuracy is 34/64 and 20/64.
- **Investigation:** sits at its ceiling.
- **Copilot:** answerable document questions are weak.
- **No physical validation of any model.**
- **Firmware hardware findings** remain open, as in the Simulation Engine V2 CLOSURE_REPORT section 9.

## 12. Files

- **Modified:** 42 tracked files. `git status` lists them; they cover backend analysis, api, incident_pipeline, intelligence, service, simulation and main, plus frontend app, pages and api, two architecture docs, and two scripts.
- **New:** 108 untracked files:
  - backend modules (`storage_paths`, `sim_model_store`, `incident_pipeline/domain`, `analysis/recovery_evidence`, `analysis/candidates/*`, `thermal_v2`, `simulation/feature_contract`);
  - 23 backend test files;
  - frontend components and tests;
  - the Phase 2 docs and evidence;
  - the Copilot gold set and results;
  - scripts in `scripts/simulation` and `scripts/testing`.
- **Never committed:** `backend/data` and `graphify-out/`.

**Repository integrity:** 0 errors under a temporary index that includes the new files; `test_repo_integrity.py` 53/53. The code graph is updated and its manifest saved.

## 13. Checkpoint status (committed on 21 Dec 2026 at the owner's instruction)

This is a checkpoint commit, not final Phase 2 scientific acceptance. Phase 2 is **not** fully validated.

**Full-suite history.**
- The final batched run executed 2585 of 2585 collected tests: 2582 passed, 1 skipped, 2 failed.
- The two failures and their fixes:
  - `test_repo_integrity.py::test_this_repository_passes_every_integrity_check` failed only because the new files were untracked. It passes 53/53 under a temporary index that includes them, and committing the files resolves it.
  - `test_torqva_sim_datasets.py::test_job_done_progress_and_result` was intermittent. It exposed a real race in `simulation/jobs.py`, now fixed, with an invariant test added. The job and dataset files were re-run and passed 104/104.
- A final clean full-suite run on the committed tree is **pending**.

**Open issues carried forward:**
- the Copilot report-selection defect: evaluation questions can retrieve the Phase 1 baseline report;
- insufficient recovery accuracy: 34/64 and 20/64;
- limited detector generalisation: 25–61 % false alarms out of distribution, and the live detector covers the nominal motor at zero load only;
- weak cooling-fault detection: 4/93;
- the pending final anomaly-detector architecture decision: Layer B in Simulation where C1 covers it;
- the remaining `analysis/learning.py` review;
- no physical validation of any model;
- no language-model-backed Copilot verification;
- no experimental model promoted.
