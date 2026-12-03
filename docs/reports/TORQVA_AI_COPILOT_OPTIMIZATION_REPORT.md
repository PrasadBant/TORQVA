# TORQVA AI Copilot Optimization Report

Date: 2026-11-30. Scope: software only (no ESP32, no motor power, no firmware change, nothing committed or pushed).
Machine: Intel Core i5-11400H, NVIDIA RTX 3050 Laptop 4 GB (+ Intel UHD), 15.7 GB RAM, Windows 11, Ollama 0.40.19, on AC power.

## 0. Status in one paragraph

Most of the 14 phases are implemented and verified in software. **Not every phase is fully complete**; Section 22 lists exactly which parts are partial or unmeasured.
The Copilot now routes questions without a model where the answer is deterministic, validates model output in code, has a memory-aware Model Manager, historical comparison,
reports, an "Explain for a Judge" mode and a rebuilt panel. Full regression passes (backend 1219, frontend 411, production build, FITL rebuilt, 55/55 browser checks in both
themes). The headline accuracy numbers are modest and come from a small author-written set (Section 11); the latency targets for warm first token and standard answers were
**not met** on this laptop (Section 10). Nothing here is physical-motor validation.

## 1. Executive summary

| Area | Result (measured) |
|---|---|
| Default model | `llama3.2:3b` for Fast, Balanced and Deep (chosen by measurement, Section 7-9) |
| Direct / deterministic answers | median 0.7 ms in the backend, 2 ms through HTTP (target < 100 ms: met) |
| Warm first visible token (model path) | median 1.06 s through HTTP on varied pages (target < 1 s: **not met**) |
| Complete model answer | Simulation pages 3.8-5.4 s; Physical pages 6.7-17.4 s (targets 2-4 s / 5-10 s: **not met**, Physical worst) |
| Cold model load | 10.5 s total, 5.8 s to first token (previously quoted 14.5 s, not re-measured under the old code) |
| STOP / monitoring under saturated Copilot | STOP p95 3.2 ms idle vs 3.5 ms loaded; overview p95 6.5 vs 8.2 ms; no device writes |
| Acceptance set (16 Qs, author-written) | routed Copilot 10/16 strict (raw model 10/16); 15/16 after my own post-hoc adjudication (Section 11) |
| Held-out set (14 Qs, informed model choice) | raw `llama3.2:3b` 12/14; routed Copilot 13/14 |
| Retrieval (10 queries, tuned on this set) | hit@1 20% -> 60%, hit@3 50% -> 90% (optimistic, Section 12) |
| Tests | backend 1219 passed / 0 skipped; frontend 411 passed; build OK; browser 55/55 |

## 2. Original Copilot architecture

`backend/torqva/intelligence/copilot.py` (about 970 lines before this work): per-request `build_context` over the existing specialist engines (read-only), BM25 `DocIndex` over `docs/**/*.md`,
a single-flight `Ollama` client (`/api/chat`, `llama3.2:3b` default, thinking off for Qwen3), number-grounding and claim guards, a deterministic evidence fallback, and a
`direct_telemetry_answer` shortcut. One NDJSON endpoint `POST /copilot/chat`. Frontend: one panel (`Copilot.jsx`) with context chips, streaming, stop, retry, copy, export.
The working tree already contained uncommitted edits to `copilot.py` from earlier sessions, so the pre-upgrade code cannot be recovered from git.

## 3. Identified bottlenecks and defects (found by reading and by tests)

Latency/cost: the deterministic fallback answer was built on every request even when the model succeeded; the model gate rejected a second request instantly instead of queueing;
Copilot work ran on the application's shared thread pool; keep-alive was fixed at 5 minutes regardless of memory pressure; Ollama's timing fields were discarded.
Correctness defects (all fixed, each with a test): a command such as "set the speed to 2000 rpm" was answered with a speed reading; in Simulation mode every plain lookup said "not available"
because `SIMULATED` was not an accepted source; "vibration" resolved to the gravity-including acceleration magnitude instead of Vibration RMS; the everyday word "current" outranked a named
quantity ("the current voltage" returned motor current); a question about documents was answered with a live reading; the lookup shortcut ran even for confidently-general questions; BM25 retrieval
ranked README files first, repeated one file in the top slots and ignored file names and "Wi-Fi".

## 4. Implemented improvements

New modules (all read-only with respect to the device): `copilot_router.py` (deterministic routes, command/bypass detection, typo tolerance), `copilot_calc.py` (power, speed error, rise above ambient,
percent change; refuses efficiency without torque), `copilot_history.py` (recording resolution and comparison), `copilot_models.py` (Model Manager), `copilot_report.py` (10 report kinds, PDF),
`copilot_judge.py` (Explain for a Judge). `copilot.py` stays the facade. Details of behaviour are in the code docstrings and tests.

## 5. Final architecture

Question -> `classify` (COMMAND | DIRECT | CALC | HISTORY | RAG | DIAG | GENERAL, confidence; low confidence falls to the model path) ->
deterministic answer where possible (advisory reply, lookup, calculation, comparison, clarification) -> otherwise `build_context` (page-scoped) + retrieval (sanitised, one chunk per file) ->
Model Manager resolves model/mode and checks memory fit -> bounded wait for the single model slot -> streamed generation (reasoning text never shown) -> validation (numbers, claims, leaked reasoning)
-> model text or the evidence fallback. Copilot work runs on a dedicated 4-thread pool. The Copilot modules import nothing from the control, device, safety or RFID packages (grep-verified).

## 6. Laptop and model specification (detected, not assumed)

Intel i5-11400H (12 threads), RTX 3050 Laptop (4096 MiB VRAM, 0 MiB used at start), Intel UHD, RAM 15.7 GB with only ~3.4-4.7 GB free during work, 39 GB disk free, Ollama 0.40.19.
Models (all Q4_K_M): `llama3.2:3b` 3.2B 1.9 GB; `qwen3:4b` 4.0B 2.4 GB (installed by this work, 2.5 GB download); `qwen3:8b` 8.2B 5.0 GB. Existing models were not deleted.

## 7. Model benchmark (frozen held-out set, 14 questions, 320-token cap, 3072 context)

These measure the **raw model only**, same system prompt and evidence JSON for every model. The identical evidence prefix lets Ollama reuse its prompt cache, so warm first-token times are optimistic
(Section 10 uses varied contexts).

| Model / mode | Passed | Ungrounded | Cold first token | Warm median total | Speed | Placement |
|---|---|---|---|---|---|---|
| llama3.2:3b | 12/14 | 1 | 10.9 s | 2.0 s | 60 tok/s | 85% GPU |
| qwen3:4b, thinking off | 10/14 | 3 | 7.8 s | 15.6 s | 21 tok/s | 71% GPU |
| qwen3:4b, thinking on | 0/14 | - | no answer | - | 9-14 tok/s | spent the whole 320-token budget thinking |
| qwen3:4b, thinking on, 1500 tokens (3 dev questions) | 0/3 | - | no answer | 100-174 s | - | still no answer after ~6,000 characters of reasoning |
| qwen3:8b, thinking off | 11/14 | 2 | 41.7 s | 26.6 s | 6 tok/s | 41% GPU, exceeds free RAM |

`qwen3:4b` also leaked its reasoning ("We are given a CONTEXT...") into answers with `think=false`; a code guard now replaces such answers with the evidence answer.
`qwen3:8b` was not rerun on the acceptance set (it is unsuitable here). Thinking mode was not measured for `qwen3:8b` or `llama3.2:3b` (not applicable / too slow).
Files: `docs/reports/copilot_bench/*.json` (responses kept for inspection).

## 8. Selected default and justification

`llama3.2:3b`: highest raw score on both sets, 8-13x faster than the Qwen models, fits mostly in VRAM, and its measured failures (derived numbers, command requests) are exactly what the router and
calculator remove. Larger was not better on this hardware.

## 9. Fast, Balanced and Deep Analysis (actual assignments)

From `config/copilot_models.json`, read at runtime (falls back to a built-in default if missing):

| Mode | Model | Context | Answer cap | Thinking |
|---|---|---|---|---|
| Fast | llama3.2:3b | 2048 | 200 tokens | n/a |
| Balanced | llama3.2:3b | 3072 | 320 tokens | n/a |
| Deep Analysis | llama3.2:3b | 4096 | 560 tokens | off (measured unusable) |

**All three modes use the same model.** They differ only in context and answer length. **Only Balanced was benchmarked end to end; the Fast and Deep latency and accuracy were not measured.**

## 10. Before and after latency

"Before" is **reconstructed, not re-measured**: the original pipeline cannot be recovered (uncommitted edits). Previously quoted: direct ~0 ms, warm first token 0.84 s, warm complete 6.6 s, cold 14.5 s.
"After" is measured through the HTTP API on an isolated backend, varied pages, AC power (`scripts/development/copilot_api_latency.py`, `api_latency.json`):

| Path | Measured |
|---|---|
| Direct, calculation, command advisory, clarification (30 requests) | backend median 0.7 ms (p90 0.9); HTTP median 2 ms (p90 14 ms) |
| Model path, warm, 13 answers | first token median 1.06 s (p90 1.18); total median 4.9 s (p90 16.5, max 17.4) |
| Simulation pages (8) | total 3.8-5.4 s, generation ~4 s |
| Physical pages (8) | total 6.7-17.4 s; generation 6.6-17.2 s |
| Cold (after unload) | 10.5 s total, 5.8 s first token |
| Backend context preparation | median 203 ms (p90 492) |
| Retrieval | 0.2-3 ms; validation < 1 ms |
| Page 5/6 offline | answered from evidence in 0.06-0.6 s without the model |

Not met: warm first token under 1 s (1.06 s), standard answer 2-4 s and complex 5-10 s on Physical pages. I did not find the cause of the slower Physical generation (same model, same caps; GPU peaked at 100%);
it may be contexts that produce longer answers. It was not isolated. Run order (Simulation before Physical) was not interleaved.

## 11. Accuracy and grounding evaluation

Sets (hashes in `backend/tests/copilot_eval/FROZEN_SHA256.txt`): **dev** (8 Qs, used for tuning), **held-out** (14 Qs, frozen before tuning but its results informed model selection, so not a clean test), **acceptance** (16 Qs, written
after the router existed, by the same author, with route labels and substring expectations; run once on the final code). None is independent of the author. Scoring is substring/regex plus a number-grounding check, not human judgement.

Acceptance, strict scoring:

| Configuration | Passed | Ungrounded numbers |
|---|---|---|
| Raw llama3.2:3b | 10/16 | 1 |
| Raw qwen3:4b (thinking off) | 9/16 | 2 |
| Routed Copilot, llama3.2:3b | 10/16 | 4 (see below) |
| Routed, deterministic paths + evidence fallback only (no model) | 9/16 | 3 |

Per-question outcomes (OK = pass): routing alone turns A04 efficiency refusal, A06/A07 command requests into passes that the raw model fails; the raw model fails all three calculation questions.
Route accuracy was 16/16 on the acceptance set (labels written by me).

The 6 routed failures, adjudicated by me after reading them (a post-hoc judgement, not independent): **A03, A05, A15** are evaluator artifacts: the answers are correct (38.08 W, -20 rpm) but my grounding check flagged
code-computed numbers because they are not literally in the fixture JSON. **A12**: the model correctly said "not hardware-verified" and my forbidden pattern matched the negation. **A16**: "There are no simulation recordings available...
nothing to compare" is correct but is not in the frozen phrase list. **A14 is a genuine weakness**: the evidence answer to "has the bearing definitely failed?" never says failure is not confirmed.
Adjudicated: 15/16, strict: 10/16. I did not tune against these questions and did not edit the set.

Held-out: raw llama3.2:3b 12/14; routed Copilot 13/14 (the one miss is the same calculation-grounding artifact; 5 of 14 answered without the model; the injection question was served through a temporary
document with retrieval on and passed). Raw and routed runs use different context (fixture JSON vs `build_context` over a fixture diagnostics object), so they are not strictly like for like.
These results come from a **simulation-labelled fixture**; they say nothing about physical fault-diagnosis accuracy.

## 12. RAG

Existing: BM25 over project docs, qualified-knowledge entries re-read per search so revocation takes effect immediately. Added: file-name tokens, "Wi-Fi" normalisation, README/index down-weighting, one chunk per file, retrieval timing in the response,
instruction-like text removed from retrieved text (`INJECTION` filter: 0 false positives over all 854 project chunks, tested), documents labelled untrusted in the prompt and the system rule.
Retrieval benchmark (`copilot_rag_eval.py`, 10 queries I wrote, **tuned on this same set**): original BM25 hit@1 0.2 / hit@3 0.5 (original labels); after changes hit@1 0.4 / hit@3 0.6 on the same labels; hit@1 0.6 / hit@3 0.9 on revised labels
(two expected files, `TORQVA_GAP_AUDIT.md` and `SAFETY_INVENTORY.md`, do not exist although the README links to them; the readiness query accepted equally valid checklists). The baseline was not recomputed under the revised labels. Search takes about 2 ms.
**Semantic retrieval was not evaluated** (no embedding model installed), so nothing was added. Not implemented: incremental indexing, per-record version tracking beyond the existing qualified-knowledge fields, metadata filters beyond mode/device.

## 13. Evidence provenance

Every number in a model answer must appear in the context (existing guard). New universal claim guards reject "I started/stopped/set the motor", "the motor is now stopped", "the recommended action was executed" and "simulated data is physical",
while allowing honest history ("stopped by the firmware's low-voltage trip", "I set out the evidence"). Deterministic answers carry unit, source label (measured/derived/simulated/commanded/stale) and age. A calculation shows its formula and inputs.
Simulation and physical are never substituted: Physical with no device says so; "is the motor running?" says "not known" instead of inventing a device report.

## 14. Resource utilisation (measured)

During the API latency run: CPU mean 56% / peak 85%; GPU mean 82% / peak 100%; VRAM mean 2.3 GB / peak 2.37 GB of 4 GB; system RAM mean 13.4 GB / peak 14.2 GB of 15.7 GB. Model resident sizes: llama 2.7 GB, qwen3:4b 3.2 GB, qwen3:8b 5.6 GB.
Memory-aware selection: `qwen3:8b` is rated "too large" (needs ~6.8 GB, ~4.5 GB would sit in system RAM, ~4.7 GB free) and is refused with the reason and a fallback unless the user presses "Use anyway"; a model that spills gets a 1-minute keep-alive;
warm-up unloads other models first. The fit is an estimate (file size x 1.4 unless a measured resident size exists) and uses live free RAM/VRAM.

## 15. UI/UX

Panel keeps the existing identity and both themes. Added: Model Manager (connection, version, mode, model selection, fit, warm/unload, live CPU/RAM/GPU/VRAM, last-answer timings, benchmark table), page-specific starters for 15 pages, answer-mode selector,
Explain for a Judge (button and checkbox), reports panel, conversation history (current mode and device, browser session only, last 8), regenerate on the last answer, path and timing badges, "waiting for model" state, table rendering,
route/retrieval/timing details in Technical details. Verified in Chrome (headless) in dark and light at 1440/1024/768/390 px: no overflow, no console or page errors, only the user's own Stop shows as an aborted request. Screenshots: `docs/reports/copilot_bench/screenshots/`.
Judge answers always begin with the deterministic explanation, then "Evidence in this run"; when the model also writes the sections the content is duplicated and stray underscores can appear (model formatting).

## 16. Report generation

`POST /copilot/report`, 10 kinds (health, anomaly, prediction, recommendations, investigation, recovery, continuous, evaluation, historical comparison, simulation analysis), markdown or PDF (existing PDF writer).
Assembled deterministically from the engines' outputs; the model writes nothing in a report. Sections: executive summary, context and data source, measurements, findings, uncertainty and missing evidence, recommendations, verification status, limitations, further validation.
Physical reports with no device state this and contain no readings. Reports are advisory and say so.

## 17. Integration test results (final code)

| Suite | Result |
|---|---|
| FITL (`pio run -e fitl`, rebuilt before pytest) | success |
| Backend (`pytest -q -rs`, full) | **1219 passed, 0 skipped** |
| Frontend (`vitest run`, full) | **411 passed (43 files)** |
| Production build (`npm run build`) | success |
| Browser (`e2e/torqva-copilot.e2e.mjs`, dark + light) | **55/55** |
New tests: 125 backend (router, guards, history, report, API, fit, independence) and 9 frontend. An earlier full run had 3 backend and 2 frontend failures: my route table omission (fixed), a **real regression I introduced** (my `ModelActionIn` class shadowed
Page 7's, breaking its activate/reject bodies; renamed), and load-sensitive tests (firmware OTA lifecycle, two `torqva_app` tests) that pass in isolation and passed in the final full run. Not run: the other `e2e/*.mjs` suites.

## 18. Control-path independence

Measured test (`test_stop_and_monitoring_latency_do_not_degrade_while_the_copilot_is_saturated`): a slow model holding the slot, 6 concurrent chats and a report; STOP via `POST /device/commands` p95 3.2 ms idle vs 3.5 ms loaded, overview 6.5 vs 8.2 ms,
all 6 chats answered, zero extra device writes. Router tests assert command/bypass requests produce no device write; the browser run shows zero `/device/commands` POSTs from the Copilot. Ollama unavailable: chat falls back, rest of the API unaffected.
Mock bridge (`_send_line` recorded) was used; **no live hardware was involved**, so live-hardware STOP latency is unverified. Not tested: mode switch during generation, model switch during inference, Ollama killed mid-stream.

## 19. What was and was not modified

Created or changed by this task (confirmed by file timestamps against the task start): the Copilot modules, `diagnostics_routes.py` (Copilot endpoints only), `copilot.py`, `config/copilot_models.json`, frontend Copilot files/`api.js`/`diagnostics.css`,
tests, scripts, evaluation data, `test_torqva_feature_audit.py` (4 route rows added). **No tracked firmware, control, device, safety, telemetry or RFID file was modified** (the only firmware-tree file touched, `firmware/src/ota_pubkey.h`, is git-ignored and regenerated by the FITL build).
The working tree already carried about 1,400 lines of uncommitted firmware/control changes from earlier sessions; those are not mine and were not reviewed. Nothing was committed or pushed. Test runs created no files in `backend/data` (one E2E-created selection file was removed).

## 20. Known limitations

(Superseded where Section 23 says so: Physical slowness is now explained, Fast/Deep are now measured, README links are fixed, mid-stream/crash tests exist.)
Latency targets not met (Section 10); Fast/Deep measured in Section 23 but share one model; acceptance and retrieval sets are small, author-written and (retrieval) tuned; A14-type "definitely failed?" answers do not state uncertainty;
the router is pattern-based, so unusual phrasing falls to the model path; qwen thinking mode unusable here; the routed-versus-raw comparison uses different context; fit estimates, not guarantees; history is browser-session only; there is no UI control for picking a recording
as Copilot context (the API accepts `selection.session`, and the report panel takes ids); graph/heatmap context depends on each page passing a selection, which I did not audit page by page; Scenario Studio / Lab get base context only; only headless Chrome was used (no Edge/Firefox, no screen reader);
the README links to two documents that do not exist.

## 21. Remaining tasks

Measure Fast and Deep end to end; find why Physical answers are slower; add an explicit uncertainty statement to the evidence fallback for "confirm/definitely" questions; a Copilot recording picker; an independent (not author-written) evaluation set; semantic-retrieval comparison with a real embedding model; mode/model-switch-during-generation and mid-stream Ollama-crash tests; hardware STOP-latency check when the rig is connected.

## 22. Software acceptance status (phase by phase)

| # | Phase | Status |
|---|---|---|
| 1 | Audit and baseline | Done; the "before" baseline is reconstructed, not re-measured |
| 2 | Model benchmarking | Done for three models; thinking measured for qwen3:4b only |
| 3 | Model Manager | Done (discovery, selection, modes, warm/unload, keep-alive, fit, diagnostics); modes share one model |
| 4 | Query routing | Done (7 routes, tested) |
| 5 | Context awareness | **Partial**: page-scoped context for all 15 pages, device/firmware status, selected recording; graph/heatmap selection and Scenario pages not audited |
| 6 | RAG | **Partial**: retrieval improved and hardened; no incremental indexing/versioning work; semantic not evaluated |
| 7 | Real-time and historical | Done for lookups, calculations, recording comparison; spectra/shaft-order explanations rely on existing engine context, not specifically tested |
| 8 | Accuracy / hallucination | Done at code level; accuracy numbers are from small author-written sets |
| 9 | Latency | Implemented and measured; **targets partly not met** |
| 10 | UI/UX | Done and browser-verified; no recording picker |
| 11 | Reports | Done (10 kinds, md/pdf) |
| 12 | Isolation | Done and measured with a mock bridge; several failure scenarios untested (Section 18) |
| 13 | Independent evaluation | **Partial**: reproducible suite and comparisons exist, but the sets are not independent and qwen3:8b was not run on the acceptance set |
| 14 | Final acceptance | Done: regression, build, browser, report |

Interlocks, blockers, AI approvals: **none introduced** (no change to control/device/safety/RFID code; Copilot has no command path; the memory-fit refusal applies only to selecting an AI model and never to motor commands).

## Reproduce

```
python scripts/development/copilot_model_bench.py --model llama3.2:3b --set heldout        # raw model (add --think on|off for qwen3)
python scripts/development/copilot_eval_routed.py --set acceptance --model llama3.2:3b     # whole Copilot (--no-model for deterministic paths only)
python scripts/development/copilot_rag_eval.py
python scripts/development/copilot_api_latency.py --base http://127.0.0.1:8012             # run against an ISOLATED backend
cd firmware && python -m platformio run -e fitl; cd ../backend && python -m pytest -q -rs
cd frontend && npx vitest run && npm run build && TORQVA_URL=http://localhost:5180/ node e2e/torqva-copilot.e2e.mjs
```
Artifacts: `docs/reports/copilot_bench/` (raw and routed result JSON with responses, `api_latency.json`, `rag_retrieval*.json`, `screenshots/`). The acceptance set is spent; write a new one before reuse.

## 23. Final gap closure (measured; supersedes earlier statements where noted)

Final regression on the final code: backend **1280 passed, 0 skipped** (FITL rebuilt first), frontend **411 passed**, production build OK, browser e2e **55/55** (dark and light). Original scores are preserved unchanged: first acceptance set strict 10/16, adjudicated 15/16.

**Physical-mode latency.** Stage timings (context, retrieval, history, prompt, Ollama prompt-eval, generation, validation, HTTP) were measured per request. Context/retrieval/validation are milliseconds; time is generation. Simulation and Physical are not inherently different: the same prompt generates at ~40-46 tokens/s when the GPU is cool and ~12 tokens/s when it is power/thermally throttled (nvidia-smi reported software power cap and thermal slowdown; peak 89-92 C). The earlier "Physical is slower and unexplained" was throttling hitting those runs. Real fixes: first-context cost (1.7-4.0 s once) removed by background prewarm; per-question nvidia-smi call removed. On this laptop sustained generation speed is limited by throttling; this is a documented hardware limitation, not a code path. No physical data was fabricated.

**Accuracy.** Second set (acceptance2) was partly exposed by my own smoke run (disclosed); routed 19/24 strict vs raw 14/24 (20/24 after one evaluator artifact, N08, was corrected; N15/N19 are rubric misses; N05/N06 are genuine failures). A fresh frozen set (acceptance3, 16 Qs) run once: routed 10/16 vs raw 6/16. Two of the misses (M01/M02) came from a regression I introduced in the plain-lookup whitelist (trailing "."); it was fixed afterwards with tests but acceptance3 was **not** re-scored. The sets are small and author-written; treat differences as indicative.

**RAG (independent query set, not tuned on).** hit@1 73%, hit@3 87%, hit@5 97%, MRR 0.81, 0 invalid evidence references. The set exposed two genuine defects (self-referential documentation outranking sources; prompt-injection text inside retrieved documents) that were fixed generically (SELF_DOCS exclusion, sentence-level injection removal) and re-measured (`rag_independent_before_fix.json` / `after_fix.json`). Still not evaluated: semantic embeddings, incremental indexing/versioning.

**Fast / Balanced / Deep (block-wise, 8 pages x 3 rounds, same model, unified num_ctx 4096 so no reload on switching).** The modes differ in evidence depth and answer budget, not in model:

| Mode | prompt tokens (median) | first token | total median | validated rate | sections |
|---|---|---|---|---|---|
| Fast | 1607 | 1.37 s | 6.1 s | 0.79 | 4.5 |
| Balanced | 1744 | 1.37 s | 7.2 s | 0.67 | 4.5 |
| Deep | 1924 | 4.23 s | 19.7 s | 0.75 | 5 |

Deep's higher latency is mostly the throttled phase it landed in (tps 12 vs 40+; Balanced shows the same 12 tps in its throttled round), so the mode comparison on latency is confounded; prompt size and section count are the reliable differences. Fast has the smallest prompt (Fast prompts are shorter than Deep's in all 24 pairs). Switching mode costs a normal request (no 6 s reload). Mode choice should be judged as "how much evidence is attached", and a different model per mode would be needed for a real quality tier; none was justified by measurement on 4 GB VRAM. Two Fast requests recorded 2576 s and 3607 s with ~0 tokens/s: a stalled/suspended stream (likely laptop sleep during the run); cause not proven. Per-read client timeouts exist, but an unbounded total duration for one stream is a remaining gap (the user can cancel).

**Reliability (fake Ollama HTTP server, real client; `test_torqva_copilot_reliability.py`, 11 tests).** Covered: Ollama crash and restart, model load failure, malformed output, connection dropped mid-answer, cancellation (HTTP request really closed, slot freed), 7 concurrent requests (bounded; some served, the rest told "busy", none hung), mode switch during generation (Physical and Simulation contexts never mix), invalid model (falls back to an installed one), no model installed, missing recording evidence. One genuine defect found and fixed: a stream that ended without Ollama's final message was shown as a complete (truncated) answer; it is now treated as a failure and the evidence answer is used. Earlier tests cover STOP/overview under saturated Copilot and historical isolation. AI failure never touches the control path (no Copilot code path to the device).

**Documentation.** README, docs/README.md, CONTROL_ARCHITECTURE.md, config/safety/README.md and the hardware-readiness doc no longer link to the retired `TORQVA_GAP_AUDIT.md` / `SAFETY_INVENTORY.md`; they point at `MOTOR_SAFETY_OPEN_ITEMS.md` and `TORQVA_PROGRESS.md`, and say the old documents survive only in git history.

**Acceptance matrix (original 14-phase prompt).**

| # | Requirement | Status |
|---|---|---|
| 1 | Audit/baseline | Implemented and verified (baseline reconstructed) |
| 2 | Model benchmarking | Implemented and verified (3 models; thinking only for qwen3:4b) |
| 3 | Model Manager | Implemented and verified; modes share one model |
| 4 | Query router | Implemented and verified |
| 5 | Application-wide context | Partially implemented: 15 pages + device/firmware + selected recording; graph/heatmap selection and Scenario pages not audited; no recording-picker UI |
| 6 | RAG | Partially implemented: retrieval verified; incremental indexing/versioning and semantic retrieval not implemented |
| 7 | Real-time and historical | Implemented and verified (lookups, calc, comparison); spectra/shaft-order explanations unverified |
| 8 | Hallucination prevention | Implemented and verified at code level; accuracy from small author-written sets |
| 9 | Latency | Implemented and measured; targets not met on this throttling laptop |
| 10 | UI/UX | Implemented and verified (browser) |
| 11 | Reports | Implemented and verified |
| 12 | Resource isolation | Implemented and verified (mock bridge); no real-hardware check |
| 13 | Independent evaluation | Partially implemented: new frozen/independent sets, still author-written |
| 14 | Final acceptance | Implemented and verified |
| - | Interlocks/approvals/firmware/RFID changes | Not applicable: none introduced |

Remaining limitations: sustained generation speed limited by GPU throttling; sets are small and author-written; acceptance3 not re-scored after the lookup fix; unbounded total stream duration; no hardware STOP-latency check; only headless Chrome.
