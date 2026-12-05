# Repository engineering audit, first pass (Engineering Excellence V1.0)

> Continued in `FINAL_REPORT.md` (same folder): AE-04's `SECURITY_AUDIT.md` entry now exists and AE-08 is resolved (AE-14 to AE-16 there). The text below is the first pass as written.

Status: **a first pass, not the completion of the brief.** About eight of the brief's areas were audited with evidence; the rest are marked NOT AUDITED below and are not
claimed. Everything here is software and source verification. No serial port was opened, no motor operated, no firmware flashed, no OTA run, no network switched. The owner's
:8000 backend and :5173 frontend were not touched. Nothing from this pass is committed or pushed (the checkpoint before it is, see section 1).

## 1. Starting point

`cleanup/no-legacy` was pushed to `origin` (github.com/PrasadBant/TORQVA) at `96b2748` before this pass: 9 commits ahead of `origin/main` plus the 21 earlier unpublished ones,
tree clean. Checkpoint verification at that commit: backend 1759 passed / 0 failed (836 s); frontend 640 passed; `pio test -e native` 283/283; `vite build` ok;
`check_repo_integrity` 0 errors (15 review items, the known categories); `test_repo_integrity` 53 passed. No secret, key, token or Wi-Fi password was found in the changed
files or the 21 earlier commits (pattern scan; screenshots sampled by eye: no SSID, no credential). Intermediate commits were not individually built or tested.

## 2. Baseline measurements (this machine, Windows 11, 12 logical CPUs, headless; one run each unless stated)

| Measure | Value |
|---|---|
| Backend tests | 1759 passed, 0 failed, 3 warnings, 836 s |
| Frontend tests | 56 files / 640 tests, about 33 s per full run |
| Firmware native tests | 283 / 283, `-Wall -Wextra`, **0 warnings** (`pio test -e native -v`) |
| ESP32 targets | all 11 compile (list below); 2 warnings, both inside the third-party OneWire library |
| Frontend production build | passes; Monaco chunk 2,312 kB (600 kB gzip), three 573 kB (146 kB gzip), charts 541 kB (153 kB gzip); `Pin3D` chunk 77.3 / 27.2 KB |
| Repository integrity | 0 errors, 15 review items, 0 stale allowlist entries |
| Python static (ruff F-rules) | 43 unused imports, 25 unused variables, 3 empty f-strings across `backend` and `scripts`; the 539 B008 hits are FastAPI `Depends(...)` defaults and are not findings |
| npm audit (frontend) | 8: all dev tooling (vite, vitest, esbuild, vite-node, tinypool) or transitive; see AE-05 |
| pip-audit (backend requirements) | 1 package: `ecdsa` 0.19.2, no fixed version; see AE-06 |

Firmware size (compile only, `pio run -e <env>`, nothing uploaded). Flash limit 3,342,336 B, RAM 327,680 B:

| Environment | Flash used | RAM used |
|---|---|---|
| esp32s3 | 1,025,365 (30.7 %) | 71,184 (21.7 %) |
| esp32s3_edge_ai | 1,038,621 (31.1 %) | 94,144 (28.7 %) |
| esp32s3_wireless_edge_ai | 1,108,317 (33.2 %) | 100,248 (30.6 %) |
| esp32s3_uart | 1,039,109 (31.1 %) | 71,392 (21.8 %) |
| esp32s3_wireless | 1,094,953 (32.8 %) | 77,288 (23.6 %) |
| esp32s3_uart_wireless | 1,109,553 (33.2 %) | 77,496 (23.6 %) |
| esp32s3_uart_wireless_edge_ai | 1,122,869 (33.6 %) | 100,440 (30.7 %) |
| esp32s3_ota_led_v100 / v110 | 962,993 (28.8 %) | 54,340 (16.6 %) |
| esp32s3_ota_led_v111 / v112 | 1,032,489 (30.9 %) | 60,444 (18.4 %) |

NOT MEASURED in this pass: API latency and tail latency, the `/device/status` payload size, event-loop responsiveness, memory and CPU of the backend, code duplication,
complexity, module coupling, build duration. No before/after performance claim is made.

## 3. Audit register (this pass)

| ID | Area | Finding | Evidence | Severity | Status |
|---|---|---|---|---|---|
| AE-01 | Frontend tests, `torqva_app.test.jsx` | Four page-sweep tests (every page, both modes) take 1.1-2.1 s alone and exceed the default 5 s when the whole suite runs in parallel. **Pre-existing:** on the pre-change tree `aa9b4e1` the same test failed in 1 of 3 default-timeout full runs. | Per-test durations from `vitest --reporter=json`; 3 runs on `aa9b4e1` (53 files, 535 tests: 1 failure in run 2). | Low (flaky test, not a product defect) | **Fixed.** A 15 s limit on those four tests only (`PAGE_SWEEP_MS`, with the reason in the file). Full suite then passed at the default timeout in 3 of 3 runs, repeated after the final value. The global limit was not raised. |
| AE-02 | Dependencies | `playwright-core` is imported by 41 e2e scripts but was installed with `npm i --no-save`, so a clean `npm ci` had no browser driver. | grep of imports; absent from `package.json` and the lockfile. | Low | **Fixed.** Declared as a devDependency (`^1.65.2`, the installed version); lockfile updated with `--package-lock-only`; README says `npm ci`. Verified in a scratch `npm ci`: installs, build passes. |
| AE-03 | Evidence handling | The review scripts wrote screenshots and `results.json` into fixed folders (`after`, `states`) with no check, so a re-run would silently replace captured evidence; the two Hardware Manager review scripts also wrote one `results.json` regardless of `MODES`. | Source of 10 scripts. The committed `results.json` files cover every mode that has screenshots, so nothing was lost. | Medium (process risk) | **Fixed.** `frontend/e2e/evidence.mjs`: every file written goes through `evidenceFile()`, which refuses an existing path (exit 2); runs with other parameters add files; `EVIDENCE_OVERWRITE=1` is the explicit override. The results file is named per mode. Tested: two sizes into one folder succeed, a repeat is refused, the override works. The review scripts themselves were not re-run (they need the review stack). |
| AE-04 | OTA authentication (was reported as open) | In a motor build `Device::handle_ota` skipped the MAC/session check and the machine-state gate when `relaxed_interlocks` was true, which motor builds set. | Source before the fix; `test_ota` tests for the production configuration, unauthenticated request, replayed request, independence from the flags, the machine-state gate, the authenticated slot rollback. | High | **Fixed in commit `60e8f50` (pushed, before this pass).** Verified by native tests (283/283) and compilation of all 11 ESP32 targets. **NOT VERIFIED on the board:** it reaches the rig only when firmware is next flashed. `SECURITY_AUDIT.md` does not yet carry an entry for it (open). |
| AE-05 | npm audit | 3 transitive findings fixable without a major upgrade (`cross-spawn` 7.0.6 to 7.1.2, `source-map-js` 1.2.1 to 1.3.0, `ws` 8.21.3 to 8.23.1); 5 remaining are vite, vitest, esbuild, vite-node, tinypool and need major upgrades. | `npm audit --json`. | Low for production (all dev tooling; none is in the built bundle) | **Partly fixed.** The three in the lockfile. Verified only in a scratch `npm ci` (639 of 640 tests pass; the one failure reads `../firmware/.../pinmap.h`, which the scratch copy lacks; build passes). The major upgrades are **deferred**: an uncontrolled upgrade of the test and build tool chain is out of scope. |
| AE-06 | pip-audit | `ecdsa` 0.19.2, PYSEC-2026-1325 (CVE-2024-23342, Minerva timing attack on P-256 signing), no fix version. It is a transitive dependency of `esptool`. | `pip show ecdsa` (required by esptool); no import of `ecdsa` anywhere in `backend`, `scripts` or `firmware`; TORQVA signs and verifies with `cryptography`. | Residual risk, not exploitable through TORQVA code as read | **Accepted, recorded.** Revisit when a fixed release exists. |
| AE-07 | Firmware warnings | Native builds use `-Wall -Wextra` and are clean. The ESP32 environments have **no warning flags**, so target-side warning coverage is effectively off. | `platformio.ini` `build_flags`; 11 target builds show only the OneWire warnings. | Low | **Open (finding).** Not changed: adding flags to production environments is a firmware build change that needs its own validation. |
| AE-08 | Dead assignments in safety and diagnostic code | Computed but unused: `pre_rpm` in `intelligence/recovery.py:1093`; `old` in `safety/limits_manager.py:174` (the reset-to-defaults audit entry records `old_value: None`, so the previous limits are not logged); `started_at` / `stopped_at` in `analysis/report.py:48-49` (not shown in the HTML report). | Source read. | Low | **Open, not changed.** These may be missing uses rather than dead code (a pre/post RPM comparison, an audit detail, a report field). They need an owner decision; nothing was deleted from safety or diagnostic logic. |
| AE-09 | Unused imports | 6 unused imports in new non-test modules and the integrity script. | `ruff --select F401`. | Trivial | **Fixed** (`flash.py`, `hardware_config.py`, `hardware_diag.py`, `check_repo_integrity.py`; the affected tests and the integrity check were re-run). About 37 more in test files and older modules are **left**; test imports can be for side effects and were not mass-edited. |
| AE-10 | Build trust boundary | `studio.py` `exec`s `tools/src_hash.py`. | Read: `BUILD_FILES` copies it from the repository and the operator cannot edit it (`_editable`, `READ_ONLY`). | None | **Not a defect.** Recorded because a scanner flags `exec`. |
| AE-11 | `/device/status` polling | Reported earlier as a heavy shared payload polled too often. | `useDeviceStream.js`: REST reconciliation runs only when the WebSocket has been silent for 30 s, and not while the tab is hidden. | n/a | Mitigated in source. **Payload size and latency NOT MEASURED** in this pass. |
| AE-12 | Repository state | A `core.safecrlf=false` setting I added in the commit phase persisted in `.git/config`. | `git config --get`. | Trivial | **Reverted.** The real Git index was never modified by the audit work; integrity checks used a temporary `GIT_INDEX_FILE`. |

## 4. Direct-control and protection acceptance (source and software tests only)

- No new prerequisite on START, STOP, SET_SPEED, SET_PWM or ramp: since `origin/main` the control and safety code has 6 deleted lines (the earlier cleanup) and no additions;
  `device_routes.py` only lost code. The new refusals in `service.py`, `device_link.py`, `serial_bridge.py` and `provisioning.py` are: Wi-Fi redials are refused after an
  operator ends the Wi-Fi link on purpose (`HELD_BY_OPERATOR`; USB control is unaffected and the operator releases it), and a request to restart authentication is refused while
  the drive is not idle. Neither is a precondition of a motor command.
- The firmware change (AE-04) applies to OTA and slot rollback only; a slot rollback now needs the machine-state gate (measured standstill, no motor supply, no latched trip).
  That is a maintenance condition, not an operating one.
- `test_direct_operator_control.py` is part of the 1759-test backend run. No AI approval, diagnostic readiness, learning, E-stop or commissioning requirement was added.
- Genuine protections (STOP, heartbeat, current/voltage/thermal trips, authenticated sessions, firmware signature) were not edited.
- NOT VERIFIED on hardware: all of the above is source and software.

## 5. What was NOT audited in this pass

Component and state ownership of the React app (effects, subscriptions, leaks); frontend bundle duplication and unused imports; chart pipelines; both Digital Twins' WebGL
lifecycle (the pin twin was checked for remount GPU counts earlier, the motor twin is untouched); backend async and blocking behaviour, lock ordering, the reported backend
timeouts, background-job lifecycle, resource lifecycle; structured error handling; firmware review for buffer, integer and race defects and FreeRTOS task budgets; firmware
profile consistency beyond compilation; Firmware Manager stale-artifact and signing-isolation review beyond reading `studio.py`; DHCP/Windows Wi-Fi recovery assumptions; the
nine intelligence modules' mathematics; provenance of MEASURED/DERIVED/STALE values; calibration consistency across consumers; machine-learning pipelines and leakage; FFT and
Edge AI; Copilot and RAG; authentication, WebSocket origin, file-upload, path-handling and log-redaction review; build isolation (Docker engine availability not checked);
configuration and development/production separation; test-quality review beyond AE-01; coverage measurement; documentation accuracy; the CI `--testTimeout=30000` (left as is;
it hides a new slow test, which is worth deciding separately). A second read-only verification agent pass was not used.

## 6. Scorecard (evidence only)

| Category | Assessment |
|---|---|
| Correctness | Partly evidenced: 1759 + 640 + 283 tests pass; AE-04 fixed; AE-08 open. Not 10/10. |
| Code readability, maintainability, architecture, modularity | NOT VERIFIED (not audited) |
| Security | Partly evidenced: AE-04, AE-05, AE-06, secret scan of the tree and 30 commits. Auth, WebSocket, upload and build isolation NOT AUDITED. |
| Performance | NOT VERIFIED (no live measurement) |
| Reliability | Partly: AE-01 resolved. Concurrency and recovery NOT AUDITED. |
| Frontend, Backend | NOT VERIFIED beyond test and build results |
| Firmware | Partly: all targets compile, native clean at `-Wall -Wextra`, sizes recorded. Source review for memory and timing defects NOT AUDITED; AE-07 open. |
| Hardware integration, Diagnostic intelligence, Data integrity | NOT VERIFIED |
| Dependency quality | Improved (AE-02, AE-05); the 5 dev-tooling advisories and AE-06 remain. |
| Test quality | Improved for AE-01 and AE-03; coverage not measured. |
| Documentation | NOT VERIFIED beyond the corrections made here. |
| Operational readiness | NOT VERIFIED: nothing was run on the rig. |

## 7. Files changed in this pass (uncommitted)

`frontend/src/tests/torqva_app.test.jsx`, `frontend/package.json`, `frontend/package-lock.json`, `frontend/e2e/evidence.mjs` (new), the ten e2e review scripts and
`frontend/e2e/README.md`, `backend/torqva/device/firmware/flash.py`, `backend/torqva/device/hardware_config.py`, `backend/torqva/device/hardware_diag.py`,
`scripts/check_repo_integrity.py`, and this folder. The lockfile now names newer `ws`, `cross-spawn` and `source-map-js` than are installed in the owner's `frontend/node_modules`;
`npm ci` is needed to install them and must not be run while the :5173 dev server is serving from that folder.
