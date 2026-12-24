# Browser E2E (opt-in)

`torqva.e2e.mjs` drives real Chrome through: sign-in, scenario start with human approval, approve, device ack,
recovery, keyboard navigation, responsive widths (1024/768/390, no horizontal overflow), and a simulated network failure.

    npm ci                      # playwright-core is a devDependency; no browser is downloaded, the scripts drive the installed Chrome
    # a FRESH backend (no simulation started yet) running with TORQVA_TOKENS containing the sha256 of your token, and a frontend
    # without the automatic dev sign-in, e.g. `npx vite --port 5174 --host 127.0.0.1` beside `npm run dev:sim` (admin token
    # torqva-local-dev-token):
    TORQVA_TOKEN=<token> BASE_URL=http://127.0.0.1:5174 node e2e/torqva.e2e.mjs

It selects simulation mode itself (the app opens in physical mode) and checks 30 items. On a backend that already ran a simulation the
"Run/STOP disabled before any simulation" check fails by design. The device WebSocket is refused from a port the backend's CORS list does
not include; `p78_review_env.py` allows the `:5181` review origin through `TORQVA_CORS_ORIGINS` (override with `TORQVA_REVIEW_ORIGINS`), so on that environment there is no console message.

**Run all eight (2 Nov, 304 checks, all passing):**

1. `npm run dev:sim`, then `torqva-app` (86), `torqva-twin` (46), `torqva-workbench` (47) and `torqva-workflow` (30) against `http://localhost:5173/` (automatic dev sign-in).
2. Stop it and start a fresh software-only backend whose `TORQVA_TOKENS` also holds an operator and a viewer token, plus `npx vite --host 127.0.0.1 --port 5173` started without `VITE_TORQVA_DEV_TOKEN` (no automatic sign-in). Then `torqva.e2e.mjs` first (30; it needs the fresh backend), followed by `torqva-lab` (12), `torqva-c2c4` (23) and `torqva-attestation` (32) with `TORQVA_TOKEN=<operator>` and `TORQVA_VIEWER_TOKEN=<viewer>`.

Every script starts and runs scenarios from **Scenario Studio**, the one place with simulator controls; Live Monitor and Overview have none. Pages are reached by their product names (Anomaly Detection, Failure Prediction, Action Recommendations, Diagnostic Investigation, Recovery Verification, Continuous Intelligence, Performance Evaluation, Device & Safety). On Windows with Node 24 the Vite dev server has twice exited silently mid-run; if a script fails with `ERR_CONNECTION_REFUSED`, restart Vite and rerun it.

Not wired into `npm test`: Playwright is not a project dependency (adding it needs sign-off).

`torqva-attestation.e2e.mjs` (Phase 9) drives the Attestation tab: candidate capture, eligibility failures, confirmation gating, attest / activate / roll back, rejection, stale-decision handling, 1024/768/390 px layouts and the read-only viewer. It needs an operator and a viewer token:

    TORQVA_TOKEN=<operator token> TORQVA_VIEWER_TOKEN=<viewer token> node e2e/torqva-attestation.e2e.mjs

Start the frontend with `npm run dev -- --host 127.0.0.1` (the scripts use 127.0.0.1). Use a freshly started backend for a clean candidate/version history.

`torqva-c2c4.e2e.mjs` (Phase 10) drives the Decisions and Evaluation views (prediction status, predicted-vs-observed record, diagnostic-test card, C2/C4 validation card, responsive widths). Start the backend with `TORQVA_C2_VARIANT=noise_aware` to exercise the opt-in predictor:

    TORQVA_TOKEN=<operator token> node e2e/torqva-c2c4.e2e.mjs

`torqva-twin.e2e.mjs` drives the Digital Twin: physical mode with no board (everything UNAVAILABLE, nothing animated, no writes), then a simulation started from Scenario Studio: the shaft animates only while simulation time advances, selection by click and keyboard, the trend chart, the light theme and 1024/768/390 px layouts. For the 3D viewport (WebGL 2) it checks that the canvas really draws, renders only on demand, orbit, Ctrl + scroll zoom (plain scrolling still scrolls the page), the view presets and orthographic projection, picking a part in the scene, isolate, explode, section, recovery from a lost graphics context, the switch to the 2D drawing, no WebGL context or GPU geometry leak over six remounts, and no Three.js warnings (44 checks). Run it against `npm run dev:sim`, then `node e2e/torqva-twin.e2e.mjs`. `playwright-core` is not a project dependency: install it with `npm install --no-save playwright-core` (a later plain `npm install` removes it again).

`twin-views.e2e.mjs` drives the views of the Digital Twin motor (motor alone, exploded, cutaway, X-ray, studies, quality presets, presentation, keyboard), Restore, a lost graphics context, and eight visits to the page without more geometries, textures or canvases. `twin-explore.e2e.mjs` checks exploring: search, tree, isolate, hide, restore, both tours, overlapping labels, themes and sizes (`TORQVA_URL`, a running simulation). With `TORQVA_RIG_URL` and `RIG_STATE=live|stale|none` it checks how readings are labelled in Physical Mode; use it only against an isolated backend with a simulated board or no board. `twin-tools.mjs` is a helper: it opens the toolbar menu that holds a control and selects components.

The app opens in physical mode, so `torqva-lab`, `torqva-c2c4` and `torqva-attestation` set the remembered mode to simulation before loading the page.

`torqva-routing.e2e.mjs` (URL routing) runs against `npm run dev:sim`: a link opens a page, a refresh keeps it, Back / Forward move between pages, a Device & Safety tab is in the URL, simulation mode never opens Safety & Commissioning from a URL, the URL never switches the mode, and opening routes sends no device command, approval or simulation start (15 checks).

`torqva-app.e2e.mjs` (frontend redesign) drives the root route `/` with the dev server's automatic sign-in: every page, SIM provenance labels, simulator controls, the backend-unreachable stale warning and recovery, and 1440/1024/768/390 px layouts. Start everything with `npm run dev` (it launches the backend with a local-only token and the app with the matching dev token), then `node e2e/torqva-app.e2e.mjs`. The older E2E scripts sign in with a typed token, so run them against `npm run dev:ui` plus your own backend started with `TORQVA_TOKENS` (the automatic dev sign-in is off there because `VITE_TORQVA_DEV_TOKEN` is unset).

`torqva-workflow.e2e.mjs` drives the one-click Diagnostic Workflow against `npm run dev:sim`: a scenario that holds its action for approval, the five test patterns with live prerequisites, one double-click that sends exactly one request (with an idempotency key), seven analytical stages completed without another click, the diagnosis, recommended RPM, adjustments and candidate comparison, nothing sent before authorization, exactly one command with the recommended target after it, C5 verification after simulated time passes, the record restored after navigating away, 768/390 px layouts, and the same page in physical mode blocked with no simulator or device traffic (30 checks): `node e2e/torqva-workflow.e2e.mjs`.

`torqva-workbench.e2e.mjs` drives the analyst workflow in simulation mode against `npm run dev:sim`: a scenario that holds its action for approval, C1 conditions and hypotheses, a two-step RPM profile validated and run on a simulator copy (live time unchanged), a custom C2 target that is re-predicted before it can be selected, the C3 gate and Supervisor check and a confirmed request that reaches the simulated device with that exact target, the lifecycle, 1024/768/390 px layouts, the adaptive investigation, the counterfactual lab and its exact re-run, Decision Receipts for an accepted and a refused request, the investigation trace, and the same pages locked in physical mode with no simulator calls (45 checks): `node e2e/torqva-workbench.e2e.mjs`.

`torqva-firmware.e2e.mjs` (Firmware Manager, 3 tabs) uploads the **real compiled image** through Update Firmware: every validation result, a tampered image refused, a duplicate recognised, source code refused; edits, saves and resets `src/main.cpp` in the Monaco Code Editor; reads History; checks that nothing can be flashed without a connected board, the 1440/390 px and dark-theme layouts of all three tabs, and (with `TORQVA_VIEWER_TOKEN`) that a viewer can read but not upload, save or build. It sends no device command, flash, build or restore request, and nothing is flashed. It needs a fresh token backend with `TORQVA_FIRMWARE_DIR=<empty folder>`, `TORQVA_OTA_PUBLIC_KEY=<release_public_key.pem>` (kept outside the repository) and `TORQVA_OTA_PUBLIC_BASE_URL=https://…`:

    TORQVA_TOKEN=<admin> [TORQVA_VIEWER_TOKEN=<viewer>] FW_BIN=<firmware.bin from pio run -e esp32s3> FW_SIG=<its .sig> node e2e/torqva-firmware.e2e.mjs

**Hardware Manager and Firmware Manager review scripts.** These run against the isolated software-only review environment (backend `:8012`, Vite `:5181`, started as described at the top of `hardware-manager-v3-review.mjs`), never against the owner's `:8000` backend, and open no serial port: `hardware-manager-review.mjs`, `hardware-manager-v3-review.mjs`, `firmware-manager-review.mjs` and `firmware-manager-states.mjs` capture the screenshots filed under `docs/reports/`; `hardware-manager-interactions.mjs`, `hardware-history-rows.mjs` and `hardware-traffic.mjs` check interactions, history rows and request traffic; `hardware-3d-verify.mjs` (40 checks of the 3D pin twin: modes, picking, no-scroll stage, camera, fullscreen, context loss, console), `hardware-3d-shots.mjs` (the Overview, Inspect, Full wiring, top, isometric and fullscreen screenshots in both themes at three sizes) and `hardware-3d-probe.mjs` (one quick screenshot) cover the 3D view. Each prints its usage in its first lines. Run them from `frontend/` (`node e2e/<script>.mjs`). The scripts that write screenshots or measurements go through `e2e/evidence.mjs`: every file they write is checked first, and a path that already exists stops the script (exit 2) instead of being overwritten. Runs with different parameters (another theme, size or `MODES`) add files to the same folder; a repeat of the same run is refused, so use a new phase or folder name. `EVIDENCE_OVERWRITE=1` is only for a deliberate regeneration of throw-away output. The Hardware Manager review scripts name their results file after the modes they ran (`results_physical.json`); an earlier version wrote one `results.json` per folder, so a second `MODES` run into the same phase would have replaced the first run's results (the committed `results.json` files cover every mode that has screenshots, so nothing was lost).

**A second stack beside `npm run dev:sim` (4 Nov):** `torqva`, `lab`, `c2c4` and `attestation` read `BASE_URL` (app) and `c2c4` / `attestation` also read `API_URL` (direct API calls, default `http://127.0.0.1:8000/api/torqva`); `torqva-firmware` reads `TORQVA_URL`. So the token suites can run against, for example, a backend on 8001 (`TORQVA_CORS_ORIGINS=http://127.0.0.1:5174`, needed for the WebSocket) and a Vite on 5174 with `TORQVA_VITE_PROXY_TARGET=http://127.0.0.1:8001`, while `npm run dev:sim` keeps 8000/5173. **Run all ten (4 Nov, 342 checks, all passing):** app 89, twin 46, workbench 47, workflow 30, routing 15 against `npm run dev:sim`; torqva 30, lab 12, c2c4 23, attestation 32, firmware 18 against the fresh token stack, in that order.

**Interface audit (Phase 8A).** Both scripts need an isolated review stack, refuse ports 5173 and 8000, and write to `TORQVA_AUDIT_OUT`, which must be outside the repository.

- `ui-audit.mjs` opens every route, tab and expandable section, takes a screenshot of each and lists page overflow, cut text, low contrast, tiny text, small targets, unnamed controls, overlapping controls, duplicate ids and console or HTTP errors. It is a detector, not a certificate: read the pictures too.
- `ui-interactions.mjs` checks navigation, persistence, keyboard and focus, Manual Control on a **simulated** board (`RIG_URL`), failure states and the WebGL lifecycle; `--all` adds the button sweep and duplicate requests.

        TORQVA_URL=http://127.0.0.1:8032 TORQVA_AUDIT_OUT=<dir> node e2e/ui-audit.mjs --theme=light,dark --size=1920x1080
        TORQVA_URL=<simulation app> RIG_URL=<app with a simulated board> TORQVA_AUDIT_OUT=<dir> node e2e/ui-interactions.mjs
