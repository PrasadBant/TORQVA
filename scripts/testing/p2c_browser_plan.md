# Phase 2 correction pass: browser verification plan (prepared, NOT RUN)

Software only. No serial port, motor, flash, OTA or GPIO. Never ports 8000 or 5173 (the owner's dev stack). Uses the isolated review stack, whose every store lives in a throw-away directory.

## 1. Start the stack on fresh ports

`scripts/development/p78_review_env.py` hard-codes backend port 8012 (and the CORS origin :5181 by default), and an older instance may hold 8012/5181. It is not edited. Use the wrapper:

```text
python scripts/testing/p2c_review_stack.py --check-ports            # shows which ports are free
PYTHONUTF8=1 TORQVA_COPILOT=0 python scripts/testing/p2c_review_stack.py     # backend 8032, Vite 5191 (override with --backend-port / --ui-port)
```

The wrapper refuses 8000, 5173, 8012 and 5181, starts Vite with `TORQVA_VITE_PROXY_TARGET` pointing at the chosen backend and the dev token, and passes `TORQVA_REVIEW_ORIGINS` so the WebSocket origin check accepts the chosen UI port (without it the WebSocket gets 403). It prints `[p78-review] isolated state: <dir>`. Use `TORQVA_COPILOT=0` for the main run; repeat the Copilot step once with the local model if memory allows (about 3 GB free is needed; qwen3:8b exceeds free RAM, llama3.2:3b has a cold load of about 80 s).

Memory: Chrome headless plus Vite plus the backend is the heaviest part of Phase B. Run it after the batched pytest finishes, not during.

## 2. Guard the real stores

Before and after the run:

```text
python scripts/testing/p2c_snapshot_data.py save .tmp/p2c_data_before.json
...run the e2e script...
python scripts/testing/p2c_snapshot_data.py diff .tmp/p2c_data_before.json     # must print "0 added, 0 removed, 0 changed"
```

Any change under `backend/data` during a review run is a failure of the isolation work (REPORT section 1, item 9), whatever the cause.

## 3. Run the e2e script

```text
cd frontend
TORQVA_URL=http://127.0.0.1:5191 TORQVA_TOKEN=torqva-local-dev-token TORQVA_STATE_DIR=<dir printed above> node e2e/p2c-final-verification.mjs
```

`frontend/e2e/p2c-final-verification.mjs` (checked for syntax only) reuses the helper pattern of `sim-phase1-closure.e2e.mjs`: sign-in, `nav`, the authenticated `api()` call, per-page screenshots, response recording. It prints PASS / FAIL / INFO / REVIEW and writes `report.json` and screenshots under `e2e-shots/p2c-final-verification/`. Selectors it depends on that were not verified by running: `nav button.tq-nav`, `[data-testid=copilot-launch|copilot-panel|copilot-status]`, an "Applied results" tab on Performance Evaluation. A selector failure shows as a FAIL naming it; fix the selector, not the check.

## 4. What is checked, by workspace

Workspaces (nav labels of `TorqvaApp.jsx`): Simulation Mode and Scenario Studio, Live Monitor, Anomaly Detection, Failure Prediction, Diagnostic Summary (the Diagnostic Workflow), Action Recommendations, Root Cause Analysis (Investigation), Recovery Verification, Continuous Intelligence, Performance Evaluation (with its "Applied results" tab), and the AI Copilot panel.

| Requirement | How |
|---|---|
| Accurate results | The script does not re-derive numbers. The Applied results tab must show the values of `evidence/applied_results.json`; compare the tab with `REPORT.md` section 3 by eye using the screenshot `evaluation-applied.png`, after `p2c_verify_report_numbers.py` passes. The Vitest test that renders the evidence file already pins the panel to the file |
| Model readiness states | IDLE pass (no scenario) over every workspace: non-empty, no NaN / undefined / stack text, no pageerror; REVIEW lines print the readiness wording found (warming up, not ready, insufficient, not promoted, experimental) |
| Unsupported-condition handling | Scenario D: a healthy run with load 0.03 N·m and noise x2 (outside the live detector's fitted domain). The four diagnosis pages must not state a confident fault diagnosis for a healthy run without an "outside the validated domain / unknown / abstain" wording. The REVIEW line prints what each page says. This depends on the architect adding that wording (REPORT section 7, "Generalisation limits"); if it is not added the check fails, which is the correct finding |
| Missing-data states | IDLE pass, and Scenario B before the clock runs |
| Error handling | `page.route` aborts `GET /evaluation/applied`; the page must still render, show an error or unavailable message and raise no pageerror |
| Provenance | Every workspace in the healthy pass must show a SIMULATED / Simulation Mode marker; the applied tab must say SIMULATION PERFORMANCE / not physical validation |
| Simulation-only labelling | As above; the Applied results tab must label experimental candidates as experimental or not promoted, report the 95 % target as not met and show the out-of-distribution table |
| No ground-truth leakage | Every JSON response recorded during the run is scanned for `ground_truth`, `hidden_from_ai`, `active_faults`; the page text of the applied tab is scanned too. `/simulation/ground-truth` is excluded because it is the explicit recorder route |
| No contradictory duplicate diagnoses | The fault scenario prints the fault names found on Diagnostic Summary, Anomaly Detection, Root Cause Analysis and Action Recommendations. A person must read the REVIEW line and the screenshots: two pages naming different top faults for the same state is a defect. The script does not decide it (it cannot know which phrase is the headline) |
| No physical-device requests in simulation | Every `/api/` request is recorded. FAIL on any non-GET to `/device/*`, any `/ota`, `/serial`, `/provisioning` or firmware flash route, and on `device/ports|connect|disconnect|commands|rfid|histories|diagnostics`. `device/status` polling is allowed |
| Console and HTTP health | No uncaught page error, no 5xx, no NaN / Infinity in any response body; 4xx are listed (expected refusals such as a command with no scenario loaded) |

## 5. Manual steps the script cannot do (record a screenshot and a sentence each)

1. Copilot with the local model: ask for a figure of this report ("what was the event detection rate of the experimental detector") and check the answer says experimental / simulation-only. Ask an unrelated out-of-scope question and check it declines. Do NOT use any benchmark gold question text.
2. A narrow viewport (390 x 844) pass over Performance Evaluation and Anomaly Detection for horizontal overflow (the existing `layout-review.mjs` covers the pages generally).
3. Keyboard focus order on the Applied results tab.
4. Read the REVIEW lines of section 4 (duplicate diagnoses, readiness wording, outside-domain wording) and write the verdict in the closure report.

## 6. Order of work in Phase B

1. Rebuild the firmware test binaries if `pio test -e native` was run (compile only): `firmware/.pio/build/fitl/program.exe`, `.../edge_host/program.exe`.
2. `python scripts/testing/p2c_batched_pytest.py --plan`, then without `--plan` (batched regression; see its docstring). Check the reconciliation: collected = executed, 0 unexecuted.
3. `python scripts/testing/p2c_verify_report_numbers.py` and `python scripts/check_repo_integrity.py` (0 errors; a new untracked doc counts as an error until tracked: verify with a temporary index).
4. `cd frontend && npx vitest run && npx vite build`.
5. Snapshot `backend/data`, start the review stack, run the e2e script, diff `backend/data`, stop the stack.
6. Performance re-measurement: `python scripts/simulation/p2_inference_latency.py` and `p2_core_edge_timing.py` (host only; label NOT ESP32-S3), then update `evidence/inference_latency.json` only if re-run; re-run the number checker.
