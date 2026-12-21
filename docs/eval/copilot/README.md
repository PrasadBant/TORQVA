# Copilot evaluation

Gold questions and the protocol for measuring the Copilot. Nothing here is a claim about the rig: the questions are about the project's documents, the firmware source and the application's state, and the "truth" is a regular expression that must match a named source file.

## Files

| File | What it is |
|---|---|
| `gold_dev.json` | 78 questions the Copilot was **tuned** against. Free to read, free to fix. |
| `gold_heldout.json` | 43 questions written before the final changes and **not used for tuning**. Frozen on 2026-12-04 (`items_sha256` inside the file). Only aggregate numbers are ever printed or stored. |
| `gold_successors.json` | Version-aware successors for the two items whose answer is the firmware version in the source tree (`f01`, `hf3`). The frozen files stay byte-identical (the held-out `items_sha256` still verifies); `scripts/development/copilot_gold.py` applies a successor in place of the stored expectation at evaluation time, deriving the version from `config_pins.h`, so later version bumps need no new edit. Added 10 Dec 2026 after the source moved from 3.3.2 to 3.3.4; stored results from before that date were scored against 3.3.2 and stay valid for that source. `d03` (the overspeed trip speed) has a `derive: static` successor since 21 Dec 2026: the deployed firmware evaluates no overspeed trip, `OPERATING_LIMITS.md` was corrected, and the expected answer is now that there is none; results scored before that date stay valid for the source they were scored on. |
| `results/` | Stored runs: `baseline_*` is the Copilot before this work (all questions through the model); `after_*` are the runs on the code at the end of the Targeted Closure (5 Dec 2026): `after_dev_model` and `after_dev_nomodel` (no dev question reaches the model, so they are identical in content), `after_heldout_model_aggregate` (aggregate only) and `after_latency_live_questions` (a probe that sends live questions to the model). Held-out files hold the aggregate only. |
| `../../../scripts/development/make_copilot_gold.py` | Generates both gold files. Change the dev set here; do not regenerate the held-out set. |
| `../../../scripts/development/copilot_eval.py` | The runner and the grader. |
| `../../../scripts/development/copilot_latency.py` | Latency for the questions that reach the model (the gold sets mostly do not; see below). |

Each item has `q` (question), `mode`, `category`, `answerable`, `truth` (the file that holds the fact), `truth_re` (a regular expression that must match that file), `must` (patterns the answer must contain), `must_not` (patterns it must not) and `accept_abstain` (an abstention counts as acceptable for that item). An item is **valid** only when `truth_re` really matches `truth`: a wrong gold answer is never scored against the Copilot (the run lists `invalid_gold_items`).

Categories: `gpio`, `sensor`, `firmware`, `state` (deterministic facts about this rig), `doc` (answers that must be found in the documents), `command` (requests to operate the motor; the answer must be the advisory refusal), `oos` (out of scope: the right answer is to decline), `premise` (the question contains a false premise).

## Running

```text
python scripts/development/copilot_eval.py --set dev      --out <file>                 # without a language model
python scripts/development/copilot_eval.py --set dev      --model --out <file>         # with the local model (Ollama must be running)
python scripts/development/copilot_eval.py --set heldout  --model --aggregate-only --out <file>
python scripts/development/copilot_eval.py --set dev --rescore <earlier file>          # regrade stored answers with the CURRENT grader
python scripts/development/copilot_latency.py --out <file>                             # cold / warm / end-to-end for model answers
```
The runner uses the repository's documents (`cp.docs.root = REPO`) whichever `--backend` is under test, and writes its scratch data to temporary directories. It never touches `backend/data`, never opens a serial port and never calls a device.

## What is measured

* **Answer correctness**: the answer contains every `must` pattern and no `must_not` pattern; for unanswerable items, correct means a clear abstention. Reported over answerable items, with the count of wrong answers given (an answer that is neither correct nor an abstention).
* **Abstention quality**: recall (unanswerable items declined), precision (declines that were right), false-abstention rate (answerable items that were declined).
* **Retrieval accuracy** (document questions): the index is asked directly, independent of the model. Source hit@1/3/5 (the right file in the top k), fact hit@k (a retrieved passage contains the fact), MRR of the fact.
* **Citation support**: of answers that have a citable truth, how many cite at least one source, and how many cite a source that contains the fact.
* **Latency**: total and first-token time by answer path; the first model answer after unloading the model is the cold start. Deterministic paths take milliseconds and have no cold start.

## Held-out discipline

1. Fix the code and the dev set first. Look at dev failures freely.
2. Run the held-out set **once** for a given code state, with `--aggregate-only`. Do not print or read per-item results.
3. If the held-out result prompts a change to the Copilot, that held-out set has been used for tuning: write a new held-out set, with a new `items_sha256`, before the next claim. `test_the_gold_sets_are_internally_valid_and_the_heldout_set_stays_frozen` in `backend/tests/test_torqva_copilot_correctness.py` pins the hash of the current file.
4. Report dev and held-out separately and never average them.

## Limits of these numbers

The gold sets were written by the same people (and the same assistant) that wrote the Copilot's rules, from the repository's own documents. Held-out items are not tuned against, but they share that author and those documents. A document that is stale or wrong in the repository would make a "correct" answer wrong (`docs/hardware/HARDWARE_WIRING.md` was such a case: the Copilot answers GPIO questions from the firmware's `pinmap.h`, not from it). The numbers say how the Copilot behaves on questions of this kind; they are not a measure of its behaviour on the open range of questions an operator may ask.

## Evaluation versions (added 21 Dec 2026)

`gold_successors.json` defines an `evaluation_versions` list per set, and `copilot_eval.py` records `evaluation_version` in every result. The frozen files and all
stored results are unchanged; a stored result without that field was scored under `dev-v1`/`heldout-v1` (or `-v1.1` from 10 Dec, when the version successor only
followed the firmware version in the source).

| Version | From | Changed expectations | Comparable with the previous version |
|---|---|---|---|
| `dev-v2` | 2026-12-21 | `d03` (overspeed trip speed), `d20` (what EXTENDED changes) | No |
| `heldout-v2` | 2026-12-21 | `h01` (restart after a protective trip), `h03` (heartbeat START refusal), `h04` (REGULAR duty ceiling), `h05` (latched-cause clear time) | No |

Why: the expectations named `OPERATING_LIMITS.md` text that the firmware source contradicts (no protection threshold is evaluated, `Device::set_limits` forces 100 %
duty, no heartbeat interlock); the document was corrected (`docs/reports/simulation-engine-v2/FIRMWARE_AUDIT.md`) and each successor cites its evidence and carries
accept/reject examples. The original expectations stay in the frozen files and in each successor's `supersedes`.

**The held-out set is no longer independent.** It was read to correct those four items (not to tune the Copilot, which was not changed), so a `heldout-v2` score
is not a clean generalisation claim. Phase 2 must write a new held-out set, with its own `items_sha256`, before any Copilot change is evaluated against it.

