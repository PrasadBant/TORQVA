# Targeted engineering closure and handover

Date: 5 December 2026. Branch `cleanup/no-legacy`, nothing staged, nothing committed, nothing pushed. This report is new; `CLOSURE_REPORT.md` (its corrections S-1..S-7, CL-1..CL-8, risks R-1/R-4/R-5) is unchanged and still holds. Companion documents written in this pass, all in this folder: `DEPLOYMENT_RUNBOOK.md`, `PHYSICAL_VALIDATION_PROCEDURES.md`, `ENVIRONMENT_VERIFICATION.md`, `evidence-targeted/` (R-4 host model and its output). Evaluation material: `docs/eval/copilot/` (gold sets, README, results).

Nothing was restarted, rotated, flashed, deployed or operated. No serial port was opened. The owner's stack on :8000 and :5173 was left running.

## 1. Conclusion

* **The software foundation is suitable to start the eight-page diagnostic UI/UX redesign.** Backend 1,897 tests (1,895 pass, 1 skipped on Windows, 1 integrity test failed for an expected reason, see section 6), firmware 302 of 302 native tests, all 11 firmware environments compile, the integrity check has 0 errors once the new files are tracked, and the Copilot's answers about this rig's hardware now come from the firmware source rather than from a model.
* **The rig is not ready for physical deployment.** The compatible firmware has never run on a board, the Wi-Fi protocol migration is a coordinated change that has not been performed, two firmware risks (R-4, R-5) are characterised but unmeasured, the I2C failure rate is unmeasured, and the two firewall allow rules for the stack's ports are still enabled (the stack itself was isolated and its token rotated on 5 December, section 8).
* Software readiness is a statement about code, tests and documents. Physical readiness needs the procedures in `PHYSICAL_VALIDATION_PROCEDURES.md` to be run with recorded numbers. I do not claim any of the eight physical items resolved.

## 2. Owner items (status after the owner-authorised security closure, section 8)

1. **Exposure: closed for the development stack.** At the start of 5 December the stack listened on `0.0.0.0:8000` and `:5173` and the published token `torqva-local-dev-token` returned 200 on `/api/torqva/me`. With the owner's authorisation the stack was stopped, the token replaced, and the stack restarted on loopback (section 8). The two `TORQVA LAN` firewall allow rules still exist (disabling them needs an elevated prompt); nothing listens behind them.
2. **`backend/data/device_keys.json`**: was not owner-only; corrected and verified (section 8).
3. The Wi-Fi MAC v2 change makes network switching unavailable for the board on the bench until it is reflashed (`wm` is not advertised by its firmware). START, STOP, speed, PWM, telemetry and OTA are unaffected. The legacy bypass was not enabled and must not be made permanent.

## 3. Software-verified in this pass

| Area | What was done | Evidence |
|---|---|---|
| Copilot: hardware and state facts | `copilot_facts.py` answers GPIO assignments, reverse GPIO lookups, not-fitted hardware, sensor capabilities and lists, firmware version and wiring id (source versus live device labelled separately), and device state, from `pinmap.h`, `config_pins.h` and the hardware catalog parsed at run time. Unrecorded attributes (price, supplier, serial number) get an explicit "not recorded". | 55 new tests, one compares every GPIO answer with an independent parse of `pinmap.h`; gold sets (section 5) |
| Stale wiring document found | `docs/hardware/HARDWARE_WIRING.md` lists the DS18B20 on GPIO 4; the firmware has `TEMP_DATA` on GPIO 6 (`pinmap.h`), and the document says itself that it is a pin map carried over from a retired sketch. The Copilot answers from the firmware. **The document was not edited**: it is a documentation decision for the owner (fix or retire it). | test `the DS18B20 pin is not the stale wiring note's GPIO 4` |
| Copilot: intent and retrieval | Stemmed, stop-worded terms with compound identifiers (RPM_LOSS = rpm-loss); heading weight; phrase bonus; source priors (reports and self-disclaimed documents rank lower); evaluation files excluded from retrieval; line-aligned chunks; a 650-character window centred on the question's terms instead of the first 650 characters. | retrieval metrics section 5 |
| Copilot: document answers | Extractive quotes with `[doc n]` citations, or an explicit abstention. A sentence answers only if it covers at least half of the question's rarity-weighted terms including the rarest one; a quantity question needs a number **in the unit the question names** (a speed needs rpm, a current needs A); live-state questions never use the document path. | dev wrong answers 36 to 2 |
| Copilot: claim-level validator | For model-written text: each sentence must share the question's subject (relevance at least 0.25), and each numeric claim must be stated, with its topic words, in **one retrieved passage** (idf-weighted, rarest topic word required). Sentences stating several values are checked clause by clause. A citation or number that merely exists somewhere in the context no longer passes. | fixtures built from real bad answers: "GPIO 15" for the DS18B20, telemetry boilerplate for pin questions, a number from another topic |
| Copilot: advisory only | Command phrasings in every word order ("turn the motor off", "bring the shaft to 1200 rpm") get the fixed advisory reply; questions about them ("what happens if I turn the motor off?") do not. No path executes or approves anything. | test `the Copilot never executes or approves anything on this path` |
| Existing Copilot tests | My first version broke 10 existing tests. Two were real regressions in the new code (a sensor description returned for "Report the shaft speed"; a live question answered from the documents) and were fixed in the code. Eight stubs streamed the placeholder text `word0 word1 ...`, which the new relevance rule correctly rejects; the stubs now stream an on-topic sentence (`test_torqva_copilot_reliability.py`, `test_torqva_copilot_api.py`). The assertions were not weakened: they check the same streaming, slot and fallback behaviour. | 232 tests in the Copilot files pass |
| R-4 and R-5 investigation | Source reading plus a host model of the Hall ring (the firmware cannot be linked on a host): after a stop, the first pulse pushes the stop gap as a period and the old ring contents are used, so the pre-stop speed is shown as the median for the first two pulses of a restart; a gap of `2^32 us + t` aliases to `t`. UART builds block `loop()` for roughly 15 to 26 ms per telemetry line (arithmetic from the 115200 baud rate and the installed 2.0.17 core's 128-byte FIFO, not a measurement). **No firmware was changed.** | `evidence-targeted/`; procedures in `PHYSICAL_VALIDATION_PROCEDURES.md` sections 2, 3 |
| New tooling | `scripts/development/copilot_eval.py`, `make_copilot_gold.py`, `copilot_latency.py`; `docs/eval/copilot/README.md`. | |

## 4. Deployment-required, physical-validation-required, open risks

**Deployment (owner, coordinated, none performed):** isolate and restart through the new loopback launcher with your own `TORQVA_DEV_TOKEN`; reload the browser tab so `sessionStorage` takes the new token; remove the two broad firewall rules; `file_acl --fix` on existing key files; build and sign the firmware, reflash one board, confirm `wm: 2`, then switch networks. The Docker image `docker/torqva-pio` was not built (daemon stopped).

**Physical validation (owner at the rig, procedures written, nothing run):** comm-loss stop within 2 s and recovery; reliable STOP latency (USB, Wi-Fi, UART build); R-4 stop/restart traces; INA219 failure rate (never measured) and the 2-cycle hold; the 75-minute `micros()` wrap soak; version advertisement agreement (file hash, hello, `ota_info`, pages); Wi-Fi network switching including rollback and `MOTOR_NOT_STOPPED`; supervised direct control with no extra operator step.

**Open engineering risks (carried, none closed):**

| Risk | State |
|---|---|
| R-4 stale Hall ring after a restart | mechanism shown on a host model; how the filter and controller use the first two values was not traced; hardware effect unknown |
| R-5 UART blocking in `loop()` | estimated from arithmetic; the control task runs separately, the serial STOP parse and Wi-Fi polling are what wait; unmeasured |
| R-1 queued command after link loss | unchanged, not tested |
| INA219 tolerance | 2 held cycles is borrowed from the housing-probe guard; real failure rate not measured |
| Edge AI byte-identical reproduction | fails on a fresh install with torch 2.15 / onnx 1.23 (1 of 135 Edge AI tests); passes on torch 2.7.1 / onnx 1.20.1; cause not analysed. Versions are lower bounds only (`ENVIRONMENT_VERIFICATION.md` section 3) |
| Copilot with the local 3B model on live questions | see section 5: every model-written answer to a live question was rejected by the validator in my probe, so the user sees the evidence answer after waiting 3 to 9 s |
| Copilot out-of-scope questions | on the held-out set it answered 2 of 6 questions it should have declined |

## 5. Copilot evaluation

Protocol and limits: `docs/eval/copilot/README.md`. The dev set (78 questions) was used for tuning; the held-out set (43) was run **once** on the final code and only the aggregate was read. Both gold sets were written by me from this repository's documents, so they measure behaviour on questions of this kind, not on the open range of operator questions. Baseline = the Copilot before this work (every question through the model, `llama3.2:3b`).

| Metric | Baseline dev | After dev (tuned) | Baseline held-out | After held-out (once) |
|---|---|---|---|---|
| Answerable questions correct | 15/68 = 22.1 % | 61/68 = **89.7 %** | 12/37 = 32.4 % | 30/37 = **81.1 %** |
| All questions correct (incl. declines) | 29.5 % | 91.0 % | 39.5 % | 79.1 % |
| Wrong answers given | 36 | 2 | 12 | **5** |
| Unanswerable questions declined | 8/10 | 10/10 | 5/6 | **4/6** |
| False abstention rate | 25.0 % | 7.4 % | 35.1 % | 5.4 % |
| Source file in top 1 (document questions) | 50.0 % | **36.4 %** (worse) | 58.3 % | 91.7 % |
| Source file in top 3 / top 5 | 72.7 / 81.8 % | 77.3 / 86.4 % | 100 / 100 % | 100 / 100 % |
| A retrieved passage contains the fact, top 1 / 3 / 5 | 22.7 / 50.0 / 59.1 % | 27.3 / 68.2 / 81.8 % | 33.3 / 41.7 / 41.7 % | 83.3 / 83.3 / 83.3 % |
| Answers that cite a source containing the fact | 3 of 37 answerable | 42 of 48 | 0 of 16 | 22 of 28 |

The dev "after" column is the final code run with the model enabled (`after_dev_model.json`); no dev question reached the model, so it is identical to the run without it. Dev top-1 source retrieval got **worse** (50.0 to 36.4 %) while the fact-level retrieval and the answers improved: the right file is more often second or third because of the source priors that push reports and self-disclaiming documents down, and the answer layer picks the sentence, not the document. I did not tune this. The held-out top-1 rose (58.3 to 91.7 %), so the two sets disagree; with 22 and 12 document questions neither difference is strong evidence.

By category on the held-out set: command 2/2, premise 2/2, firmware 3/3, doc 9/12, sensor 5/6, state 3/4, gpio 6/8, out-of-scope 4/6. **The dev result is tuned and should not be quoted as the expected rate; the held-out figure is the honest one, and it is lower.** The held-out set has now been used once; any further change aimed at it needs a new held-out set.

**Latency** (warm = after the first model answer; this laptop, Intel UHD, `llama3.2:3b`):

| Path | Median (p95) | Note |
|---|---|---|
| Hardware facts (pin, sensor, firmware, state) | 0.1 to 2 ms (p95 up to 9 ms, one firmware lookup 40 ms) | no model |
| Document extract / abstain | 7 to 11 ms (p95 17 ms) | no model |
| Command advisory, direct telemetry | under 1 ms | no model |
| Live diagnostic question, in process, warm | 2.8 to 5.4 s total, first model token about 0.5 to 0.6 s | model ran, answer then rejected by the validator and replaced by the evidence answer (12 of 12) |
| Same, through the HTTP route with auth, warm | 2.8 to 8.4 s (median about 5.1 s) | 12 of 12 replaced by the evidence answer |
| Cold first model answer (model unloaded first) | 8.7 to 9.8 s total, first token 5.5 to 6.6 s in three probe runs (held-out run: 11.3 s) | |
| Baseline, for comparison | model path median 5.2 to 6.3 s (p95 8.9 to 11 s); first answer cold 11.9 s | |

**What this means.** For the questions that have a source of truth (hardware facts, documented values) the Copilot is faster by three orders of magnitude and mostly correct. For open live-state questions the 3B model's prose did not pass the claim validator in any of the 48 answers of two probe runs. In the run that kept the reasons (12 in-process answers), 9 were rejected by the non-numeric prose rule (no single retrieved passage covers the topic words of a sentence), 2 by the older normality and simulation-wording checks, and 1 for a number not stated with its topic. It is the new sentence-level rule, not numeric hallucination, that discards them; that rule can also reject a correct paraphrase of a long evidence summary, and I did not measure how many of the 9 were that. In the second run a simulated scenario was started first, but the stored reasons still say the telemetry was unavailable, so I cannot say the model had live numbers to be right about. **The practical effect: on live questions the model runs for 3 to 9 s, its text is discarded, and the user gets the deterministic evidence answer later than the evidence path alone would have delivered it.** I did not retune the validator (the held-out run is spent). Whether to use a larger model, change the prompt, or skip the model for these questions is the owner's decision and an input to the UI phase (the answer should be labelled as the evidence answer, which `Copilot.jsx` already does for `fallback`). Remaining known weaknesses on the dev set: "What happens when..." and "How do I..." questions get partial or off-target quotes (d01, d12); several multi-part questions abstain (6 of 22 document questions).

## 6. Regression results (exact)

| Check | Result |
|---|---|
| Backend, full suite, real tree, `pytest backend/tests -q -rs`, 13 min 28 s | **1 failed, 1,895 passed, 1 skipped** (the skip is a POSIX-permissions test, not applicable on Windows). The failure was `test_this_repository_passes_every_integrity_check`: it reported 17 errors, all about files this pass added that are untracked, plus fixture paths in my new test that looked like repository paths. I changed the fixtures (`DOCS` prefix), re-ran the test file (55 passed) and verified the integrity check with a throw-away git index: **0 errors**. With the real index the test still fails until the new files are tracked; the full suite was not re-run after the fixture change (only that file, the integrity test and the checker were). |
| Copilot-related files after the last code change | 232 passed, 1 skipped |
| Firmware native | 302 test cases, 302 succeeded |
| Firmware compile | all 11 environments compiled earlier in this pass; firmware was not changed afterwards |
| `fitl` and `edge_host` host binaries | rebuilt after the native run (it deletes them) |
| Integrity checker | 0 errors, 15 review items, 0 stale allowlist entries (throw-away index) |
| Frontend `npx vitest run` | 56 files, **640 tests passed**. No frontend file was changed in this pass. `Copilot.jsx` shows an unknown `fast_path` as its raw id (for example `hardware_fact_pin`, `document_extract`) because `PATH_LABEL` has no entry for the new values, and it ignores the new `evidence` and `retrieval` fields: functional, cosmetic, left for the UI phase. |
| Graphify | `graphify update .` run, manifest saved (8,489 nodes) |
| Git | 0 staged files, HEAD unchanged at `96b2748` |

## 7. Not done, and why

Dynamic React profiling (deferred by instruction); the Docker image build (daemon stopped); the second-account ACL access test (needs administrator rights); everything on the board; a model-comparison for the Copilot; repairing `HARDWARE_WIRING.md`; any firmware change for R-4 or R-5 (needs the measurements first and the owner's decision).

## 8. Security closure executed on 5 December 2026 (owner-authorised)

The owner authorised isolation, credential rotation and a restart of the development stack. No firmware was flashed, no OTA was run, no serial port was opened, the motor was not operated, the legacy Wi-Fi MAC bypass was not enabled, nothing was staged or committed (index empty, HEAD `96b2748`).

| Task | Result |
|---|---|
| Isolate | Old stack ended (the launcher task left the uvicorn reloader and Vite running, so their process trees were ended explicitly). Nothing listened on 8000 or 5173 afterwards. |
| Rotate | New admin token generated with `torqva.access.auth.new_token()` and stored owner-only at `%LOCALAPPDATA%\Torqva\secrets\dev_admin_token.txt`; never printed. The published token's digest is not in the new backend's list. |
| Restart | `npm run dev:sim` with `TORQVA_DEV_TOKEN` from that file. Listeners: `127.0.0.1:8000`, `127.0.0.1:5173`. |
| Old token rejected | 401 directly and through the Vite proxy (re-checked at the end of the session: still 401). |
| New token accepted | 200 `{"user":"local-dev","role":"admin"}` directly and through the proxy (still 200 at the end). No token and a wrong token: 401. |
| Frontend | the Vite-served `TorqvaApp.jsx` module carries the new token and not the old one; API calls through the proxy succeed. Not exercised in a browser session; existing tabs hold the old token in `sessionStorage` and must be closed and reopened. `npx vitest run`: 56 files, 640 tests passed; `vite build` succeeded. |
| Unauthorised network clients | connections to the PC's own LAN address (172.51.149.209) on 8000 and 5173 are refused because the listeners are loopback only. A test from a second machine was not possible here: NOT VERIFIED from another device. |
| `device_keys.json` ACL | `file_acl --fix` then `--check`: owner-only; `icacls` shows only `vishu` and SYSTEM (before: inherited modify access for three other principals and Administrators). Content hash unchanged. A second-account access test still needs a second Windows account. |
| `HARDWARE_WIRING.md` | the DS18B20 data line corrected from `GPIO 4` to `GPIO 6` (`TEMP_DATA` in `pinmap.h`; GPIO 4 is `OLED_SDA`). No other file gives the DS18B20 a different pin (`hardware.md`, `PROJECT_OVERVIEW.md`, the integration report and the tests all say 6). The same document's table also disagrees with `pinmap.h` for the ADXL345 (8/9 versus 16/17), the INA219 (8/9 versus 7/8) and the Hall input (5 versus 9); it is labelled historical and I left those rows alone because only the DS18B20 was in scope. `hardware.md` line 34 gives ADXL345 SDA as GPIO 4 against 16 in `pinmap.h`: also left. |
| Backend, full suite, real tree | **1 failed, 1,895 passed, 1 skipped** in 13 min 30 s (`-rs`). The skip is the POSIX-permission test. The failure is `test_this_repository_passes_every_integrity_check`, because this pass's new files are untracked; on a throw-away index the same test passes and the checker reports **0 errors**. No firmware-harness test was skipped (`fitl` and `edge_host` were present and rebuilt). |
| Firmware | native 302 of 302 earlier in the pass, no firmware change since. |
| Graphify | `graphify update .` and manifest saved: 8,489 nodes, 30,040 edges, 189 communities (no code file changed in this step). |

**Still required before any physical deployment** (unchanged, none done): disable the two `TORQVA LAN` firewall rules from an elevated prompt; reflash the compatible signed firmware and confirm `wm: 2`; then the procedures in `PHYSICAL_VALIDATION_PROCEDURES.md` (comm-loss stop, reliable STOP latency, R-4, R-5, INA219 failure rate, the `micros()` wrap soak, version advertisement, Wi-Fi network switching with rollback); a second-account ACL test; a decision on the Edge AI version pins; the Copilot's handling of live questions with the local model.
