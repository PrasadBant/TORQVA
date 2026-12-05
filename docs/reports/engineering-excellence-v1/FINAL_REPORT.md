# Engineering Excellence V1.0: continuation register and final report

Date: 4 Dec 2026. Branch `cleanup/no-legacy`, checkpoint `96b2748` (pushed). **Nothing in this report is committed, staged or pushed.**
`REPORT.md` in this folder is the first-pass register (AE-01 to AE-12) and is kept as written, with a pointer to this file where its status changed.

Everything here is source reading, host tests, compilation and measurements on an isolated review backend (:8012). No serial port was opened, no motor operated, no firmware
flashed, no OTA run, no network switched. The owner's :8000 backend and :5173 frontend were neither stopped nor restarted and are still running. Because that stack runs with `--reload` and Vite hot-swap (`npm run dev:sim`), it picked up this continuation's backend and frontend edits live and **now runs the edited code**; the firmware was not flashed. `frontend/node_modules` is still older than the lockfile (`npm ci` was not run). **Every firmware change below is NOT VERIFIED on
the board.** Where an area is only partly inspected the table says PARTIAL and names what was not read; nothing is marked complete unless it was inspected and verified.

## 1. Results (exact)

Run after the last code change of this continuation (firmware change included), on the working tree, nothing committed:

| Check | Result | First-pass baseline |
|---|---|---|
| Backend `pytest backend/tests` | **1785 passed, 1 skipped, 0 failed**, 3 warnings (torch/onnx deprecation), 830 s. The skip is the POSIX-only key-permission test on Windows. | 1759 passed, 836 s |
| Frontend `vitest run` (default timeout) | **56 files, 640 tests passed**, 44.7 s | 56 / 640 |
| Frontend `vite build` | passes (11.7 s) | passes |
| Firmware `pio test -e native` | **283 / 283** | 283 / 283 |
| `pio run` for all 11 ESP32 environments | **11 succeeded** (10 min). 22 warning lines, all in the third-party OneWire library, none in TORQVA code. Nothing uploaded. | 11 succeeded |
| `pio run -e fitl` | rebuilt after the native run (the native run deletes it) | n/a |
| `scripts/check_repo_integrity.py` (temporary index, real index not touched) | **0 errors**, 15 review items (the known categories), 0 stale allowlist entries | same |
| `test_repo_integrity.py` (temporary index) | **53 passed** | 53 |
| Graphify `update` + manifest | 8,098 nodes, 28,670 edges, 162 communities | 8,045 / 28,504 / 147 |

Repository state at the end: **0 staged paths**, HEAD still `96b2748`, nothing committed or pushed. 44 modified tracked files (the first-pass files plus this continuation's) and 3 untracked paths: `backend/tests/test_torqva_discovery_probe_input.py`, `frontend/e2e/evidence.mjs`, this folder. `graphify-out` and `frontend/dist` are ignored.

Not run: any Docker build, any hardware or OTA step, the e2e review scripts (they need the review stack and write evidence), a POSIX run of the key-permission test.

Firmware size after this continuation (`pio run`, nothing uploaded; flash limit 3,342,336 B, RAM 327,680 B). Compared with the first-pass table it grew by +332 to +424 bytes of flash and exactly +32 bytes of RAM in every environment (`main.cpp` grew):

| Environment | Flash used | RAM used |
|---|---|---|
| esp32s3 | 1,025,765 (30.7 %) | 71,216 (21.7 %) |
| esp32s3_edge_ai | 1,039,029 (31.1 %) | 94,176 (28.7 %) |
| esp32s3_wireless_edge_ai | 1,108,721 (33.2 %) | 100,280 (30.6 %) |
| esp32s3_uart | 1,039,525 (31.1 %) | 71,424 (21.8 %) |
| esp32s3_wireless | 1,095,365 (32.8 %) | 77,320 (23.6 %) |
| esp32s3_uart_wireless | 1,109,977 (33.2 %) | 77,528 (23.7 %) |
| esp32s3_uart_wireless_edge_ai | 1,123,281 (33.6 %) | 100,472 (30.7 %) |
| esp32s3_ota_led_v100 / v110 | 963,325 (28.8 %) | 54,372 (16.6 %) |
| esp32s3_ota_led_v111 / v112 | 1,032,849 (30.9 %) | 60,476 (18.5 %) |

## 2. Corrected defects (all with a regression test unless stated)

| ID | Area | Defect | Fix | Test / evidence |
|---|---|---|---|---|
| AE-13 | Backend, event loop | The dataset import and firmware upload routes were `async` and ran blocking work (parsing, hashing, disk) on the event loop, so every other request waited. | `run_in_threadpool` for `import_upload`, `import_json_payload` (`recording_routes.py`) and `fm.upload` (`firmware_routes.py`). | Measured with a 0.6 s import running: worst `/health` ping 131 ms before, 23 ms after. `test_a_slow_dataset_import_does_not_stall_other_requests` (cheap requests must each wait under 0.3 s). The firmware upload route was fixed the same way; it has no separate timing test. |
| AE-14 | Safety audit trail | Reset-to-defaults replaced every limit but logged `old_value: None`, so what had been in force was lost. (This was the `old` variable that looked unused in `limits_manager.py`: it was a missing use, not dead code.) | The change-log entry now carries `previous_limits` (value and enabled flag per limit). No threshold, default or validation changed. | Test appended to `test_torqva_operating_ranges.py`. |
| AE-15 | Session report | `started_at`/`stopped_at` were computed in `analysis/report.py` and never shown (missing use). | Shown in the report subtitle (`—` when absent). | Assertion added in `test_torqva_recording.py`. |
| AE-16 | Dead code | `pre_rpm` in `recovery.py` `_assess_comparability` was assigned and never read. | Removed (checked: no reader; the comparability result does not use it). | `test_torqva_recovery*` in the full run. |
| AE-17 | Frontend resource | `useAlarm` (`physical.jsx`) created an `AudioContext` and never closed it on unmount. | Closed in an unmount effect, guarded for an already-closed context. | Existing 640 frontend tests pass. **No dedicated test** (jsdom has no `AudioContext`). |
| AE-18 | Copilot | "Which GPIO is the Hall sensor on?" and "What pins does the INA219 use?" were answered with the list of sensors that are or are not reporting, because the question contains "which" and "sensor". Measured on the review backend before the fix. | The reporting list is returned only for a plain availability question (`_plain_lookup` with a small extra word set); pin and wiring questions go to the documents path. Side effect: availability phrasings with words outside that set ("which sensors are online", "what sensors do I have") no longer get the list and fall to the evidence answer. | `test_direct_telemetry_answers_come_from_measurements_and_never_invent` extended (4 list questions still answered, 4 sensor questions no longer); 160 Copilot tests pass. |
| AE-19 | Build security | The environment name of the **experiment** project reached `sh -c "... pio run -e {env}"` in the isolated image and a host path with only a length limit (the allow-list covered only the TORQVA project). Administrator-only; confined to the no-network container. | `[A-Za-z0-9_]{1,40}` for every project. | `test_the_experiment_environment_name_is_validated_before_it_reaches_a_shell_command`. |
| AE-20 | Path handling | A drive-relative id (`D:x`) replaces the base directory when joined on Windows; three inline id checks only rejected `/`, `\` and `..`; `/edge-ai/evaluation/{version}` had no allow-list. Read-only analysis of a `readings.csv` or `evaluation.json` outside the folder; viewer role. | `validate_session_id` at the three sites; a name pattern on the evaluation route. Real session names (`20261120_193809_physical`) all match. | `test_session_ids_that_could_leave_the_sessions_directory_are_refused`, `test_the_evaluation_route_refuses_...`. The drive-relative join was reproduced with `pathlib` first. |
| AE-21 | Manual probe | `?`, `#`, `@` passed the host check; the port was not range-checked; a non-numeric port returned 500; the multicast/unspecified refusal never took effect (it raised inside the `try` that caught it). Administrator-only. | Hostname pattern, port 1-65535, the address check restructured, route returns 422. | `test_torqva_discovery_probe_input.py` (21 cases; the probe itself is replaced, nothing is contacted). |
| AE-22 | Secrets at rest | CA, gateway and release-signing private keys were written with default permissions. | Owner-only (`0600`) on POSIX through `_write_private`. | Test skipped on Windows: **not verified on this machine.** |
| AE-23 | Firmware, current sensing | `main.cpp` never checked the INA219 driver's own `success()`. The library leaves `value` uninitialised when a register read fails, so for up to 2 s after the bus fails (until the liveness timer expires) current and voltage could be stack residue accepted as a valid measurement. The comment said the driver returns "stale/zero". | A read counts only when `success()` is true, through the same `ReadFailGuard(3)` the housing probe uses: one or two consecutive failed reads hold the last good (post-median) values, the third makes `current_valid`/`voltage_valid` false, and after an outage nothing old is held. `CURRENT_FEEDBACK_INVALID` is evaluated only in the start gate (`Device::start_gate_reason`), not as a continuous output gate; while driving, an invalid essential signal trips `SENSOR_INVALID` only after 500 ms of continuous invalidity, and any valid sample resets that timer, so one failed read cannot stop a running drive. No limit, threshold, gain, calibration or debounce time changed. | All 11 ESP32 environments compile and native passes 283/283 (section 1), run after the final form of this change. `main.cpp` is not host-testable: **NOT VERIFIED on the board.** **Trade-off, stated for the owner because this touches a protection path:** while an I2C read is failing, the instantaneous over-current comparison can see a held value up to two control cycles (about 20 ms) old before the signal goes invalid on the third failure. That is strictly better than the previous behaviour (up to 2 s of undefined data accepted as valid) and slightly slower to flag than marking a failed read invalid at once, which was the first form of this fix; the guard was chosen to match the housing probe and to avoid telemetry flicker on a single NACK. |
| AE-24 | Firmware, Hall timing | `micros()` wraps every 71.58 min, so after that long without a pulse the elapsed time read small again and `pulse_recent` was true for about 2 s: a phantom speed from the last stored period and `MOTOR_TURNING` for the maintenance gate. | Once the timeout has been seen for a pulse timestamp it stays timed out until a new timestamp arrives (`s_seen_last`, `s_stale`). | Compiles. The other direct use of the elapsed time (the coast estimate) sits inside the `pulse_recent` block, so it is covered. Not host-testable; **NOT VERIFIED on the board.** |
| AE-25 | Firmware, discovery | `wifi_link.cpp` carried its own `TORQVA_FW_VERSION` fallback ("1.1.2"), so wireless builds that do not set the flag advertised that over mDNS while the firmware reports "3.3.2". The only backend consumer of that TXT field is the discovery list's `firmware` display value (`discovery.py:129`); no version comparison or environment selection reads it. | The local fallback removed; the file includes `config_pins.h` like `ota_esp32.cpp`. | `esp32s3_wireless`, `esp32s3_ota_led_v112` compile. mDNS content **NOT VERIFIED**. |
| AE-26 | Documentation accuracy | `builder.py` stated that nothing executes operator-supplied scripts; a registry library added by spec is third-party code built on the host. `SECURITY_AUDIT.md` and `OPERATING_LIMITS.md` still described the OTA hole as open. | Wording corrected; `SECURITY_AUDIT.md` updated twice (OTA correction; this pass); `OPERATING_LIMITS.md` section 5 corrected. | Read. |
| AE-27 | Dev launcher | The `--sim` banner said 127.0.0.1 while both servers bind every interface, with an administrator dev token. | A warning that names the real bind; the default is **not** changed (documented for the Wi-Fi bench). | `node --check`. **Owner decision open.** |

First-pass items now closed: AE-04 (the `SECURITY_AUDIT.md` entry exists), AE-08 (three of three resolved: AE-14, AE-15, AE-16).

## 3. Measurements

Review backend on 127.0.0.1:8012 (started before this continuation's later edits and not reloaded; none of those edits touch the hot GET paths), Windows 11, 12 logical CPUs, simulation mode, no device. 87 parameter-free GET routes, 1 cold + 5 warm calls each:

| Measure | Value |
|---|---|
| Warm median over all 87 routes | median 15.3 ms, 95th percentile 31.0 ms |
| `/api/health` | 1.7 ms warm median |
| `/device/status` | 12,921 bytes, 2.9 ms warm median (26.8 ms worst) |
| Largest payloads | `/evaluation/c2c4` 51 kB (31 ms); `/evaluation/latest` 32 kB (46 ms); `/hardware/pins` 20 kB (15 ms) |
| Slow routes (all expected) | `/device/networks/laptop` 2.5 s (runs the operating system's Wi-Fi tools, user-triggered, threadpool); `/device/discover` 1.06 s (a 1 s scan window, user-triggered) |
| Event-loop stall during a 0.6 s dataset import | worst ping 131 ms before the fix, 23 ms after (AE-13) |
| Copilot, evidence path (no model) | 3-33 ms to the final answer for 8 questions; measured with `use_model=false`, so **latency with the local language model is NOT MEASURED** (earlier project notes record about 80 s for a cold load) |

NOT MEASURED: telemetry ingestion rate and latency (the `/ws` stream is silent without a device and none was attached), diagnostic POST latency under load, backend memory and CPU
over time, frontend runtime performance (frames, long tasks) beyond the earlier twin measurements, code coverage. No before/after performance claim is made for anything not listed above.
Frontend: page-sweep tests cost 30-120 ms per page, which is lazy module loading (the cause of AE-01); no product performance defect was found there.

## 4. Scope-completion matrix (the brief's 15 mandatory items)

| # | Item | Status | What was inspected and verified | What was NOT |
|---|---|---|---|---|
| 1 | React architecture, rendering, lifecycle, WebSocket, resources | **PARTIAL** | Effect, timer, listener, socket and context cleanup grep over the app; `useDeviceStream` reconciliation rule; AudioContext leak found and fixed (AE-17); page-sweep cause (AE-01); 640 tests. | Component-by-component state ownership and duplicate-subscription review; chart pipeline; bundle duplication; the motor twin's WebGL lifecycle. |
| 2 | FastAPI architecture, async, locking, timeouts, resources | **PARTIAL** | Every `async def` handler checked for blocking work; two found and fixed (AE-13). Inventory of about 50 `threading` locks (grep). In `serial_bridge.py` I read `_write_command` and `_send_line` (the writer lock is the only lock held across a transport write) and `retry_authentication`; `operation_lock.py` is documented as never waiting (docstring read, not stress-tested). | No formal lock-order proof, no stress or deadlock test; background-job and thread lifecycle at shutdown; timeouts of every outbound call; structured-error review. |
| 3 | Firmware C/C++ across profiles | **PARTIAL** | Read-only review of `main.cpp`, `device.cpp`, `commands.cpp`, `auth.cpp`, `ota_esp32.cpp`, `wifi_link.cpp`, `usb_out.cpp` (agent; four findings re-verified by me, three fixed, one deferred); all 11 environments compile; native clean at `-Wall -Wextra`. | `sha256.cpp`, `edge_model`/`edge_features`/`edge_capture`, DSP bodies, `wifi_trial.h`, sdkconfig watchdog settings, `tools/*`; ESP32 environments still have no warning flags (AE-07). |
| 4 | Eight diagnostic engines + Edge Neural AI | **PARTIAL** | Division and denominator guards spot-checked in `copilot_edge`, `recovery`, `hypotheses`, `learning`, `prediction`: all guarded. | A full mathematical verification of each engine was **not** performed. No engine was found wrong, and none was proven right beyond its existing tests. |
| 5 | ML, FFT, ONNX, features, validation | **PARTIAL** | Splits are disjoint by seed and `assert_no_leakage` is tested; normalisation is fitted on the training split only (read); the pipeline documents that thresholds come from the validation split, never from a test split, and `calibrate()` takes only validation scores and speeds (docstring and signature read; the whole training path was not traced); Hann window and floored logarithms in `features.py`; firmware/Python parity tests (bit-identical int32 accumulators, model hash, abstention). | The leakage guard compares seeds, not content; ONNX export and runtime efficiency not measured; training sets are synthetic and simulator-derived by design (no physical training data exists: the models are software-only and unvalidated on a chip, as the project already states). |
| 6 | Copilot and RAG | **PARTIAL** | Grounding, untrusted-text sanitising and certainty notice read and covered by 160 passing tests; latency measured on the evidence path; one routing defect found and fixed (AE-18); retrieval sources inspected for six questions (the limits and duty questions retrieved `OPERATING_LIMITS.md`; the heartbeat question retrieved a page report rather than the architecture document). | Retrieval precision/recall was not benchmarked; model-path latency and answer quality not measured. |
| 7 | Auth, authorization, upload, OTA, signing, build isolation, credentials | **PARTIAL (most verified)** | Route-by-role matrix and 401 tests exist and pass (run). Four defects fixed (AE-19 to AE-22), wording corrected (AE-26), launcher warning (AE-27). **Reported by the read-only review and not re-read by me:** constant-time token comparison that fails closed, no CORS wildcard, administrator-only OTA deployment with the signature verified at upload and on the device, no on-disk extraction in recording zip import, argument lists (no shell) for esptool and the Windows Wi-Fi tools. | Items listed as open in `SECURITY_AUDIT.md` (body-size cap, `/device/link` peers, access-log token, failed-auth throttling). `service.py` persistence, frontend token storage and the `flash.py` state machine beyond eligibility were not read. |
| 8 | Firmware Manager claims vs source/tests | **Verified, with a qualification** | Build environment strips secrets (`build_environment`, tested); the compile process receives no key in its environment (signing happens afterwards in the backend process); cancel and timeout kill the whole process tree (tested); experiment projects compile only in the isolated image and never fall back to the host (tested). **Qualification:** TORQVA-project builds run as the backend's operating-system user, so a third-party registry library added by an administrator could in principle read the key files. The claim holds for TORQVA's own code and environment, not against such a library; the docstring now says so. Docker was not exercised (not available here). | A real isolated build; the signing path on hardware. |
| 9 | Unused values in `recovery.py`, `limits_manager.py`, `report.py` | **Complete** | Each traced to its use: two were missing uses (fixed AE-14, AE-15), one dead (AE-16). | |
| 10 | Page-sweep performance | **Complete** | Pre-existing (1 of 3 default runs failed on the old tree); cost is intrinsic lazy-module loading, 30-120 ms per page; test-only timeout of 15 s on four tests. | |
| 11 | API responsiveness measurement | **PARTIAL** | Section 3. | Telemetry ingestion, diagnostic latency under load, resource use. |
| 12 | Dependency advisories | **Complete (assessed)** | `ecdsa` CVE-2024-23342: transitive via `esptool`, no import in TORQVA, no fix exists, residual risk accepted. npm: 3 fixed in the lockfile; 5 dev-tooling majors (vite, vitest, esbuild, vite-node, tinypool) deferred, none in the built bundle. | The lockfile is newer than the owner's installed `node_modules` until `npm ci` is run (not while :5173 serves from it). |
| 13 | Regression coverage, edge cases | **PARTIAL** | Section 2 lists the new tests. | Coverage was not measured. Gaps the review named and I did not close: WebSocket cross-origin, dev-launcher bind, zip bomb limits, OTA token expiry and download cap, body-size limits. |
| 14 | `SECURITY_AUDIT.md` OTA correction | **Complete** | Two dated entries; source verification separated from physical deployment. | Physical verification belongs to the owner after the next flash. |
| 15 | Advisor review, Graphify, report | **Done** | Two Advisor reviews. The first found claims that had not been run (Graphify, all 11 environments, the integrity check, `vite build`) and asked whether the INA219 change could gate outputs; checking the start gate and the 500 ms debounce led to the switch to the shared `ReadFailGuard`, and all 11 environments, integrity and the build were then run. It also had rows 2 and 5 narrowed to what was read and the Graphify claim made true. The second required a positive test for the Edge AI name check (the real versions pass; test added), the AE-23 trade-off and evidence, the :8000 wording, a self-contained git line and an integrity re-run after the last edit. Graphify updated (section 1). | The Advisor reviews read this session's work; they are not independent testing. |

## 5. Open items and limitations

Firmware risks that were read but **not reproduced or changed** (from the read-only review; none was exercised, and each could be wrong):
- R-1: after a link loss the session key stays valid until its time-to-live; the device records no receive time, so a queued non-STOP command can run late (mitigated: queue reset on a new link; a heartbeat is needed to start).
- R-2: `cfg` and `wifi_cfg` write NVS while holding the main mutex with no idle gate, so an authenticated configuration frame during a run may interrupt the control task for the flash write.
- R-3: an authenticated Wi-Fi configuration frame during an OTA resume can race the base-URL string; a terminal OTA event can be dropped if a mutex is busy for 50 ms.
- R-4: the speed ring buffer can feed a stale period into the first pulses after a restart.
- R-5: UART builds can block `loop()` for tens of milliseconds per telemetry line, and `loop()` also reads the serial STOP.
- R-6: the passphrase is not covered by the Wi-Fi configuration MAC (wire-format change needed).
- AE-07: the ESP32 environments have no warning flags; `platform = espressif32` is unpinned and `main.cpp` uses two 2.x-only APIs (`timerBegin`, `esp_task_wdt_init`) with no 3.x branch.

Backend: the open items in the second `SECURITY_AUDIT.md` update. CI keeps a global 30 s test timeout, which hides a new slow test (a separate decision). The code graph (`graphify-out`) is refreshed at the end of the run (see section 1); it is not committed.

Scorecard: no category is rated 10/10. Evidence supports: tests pass at every layer listed in section 1; four security defects (AE-19 to AE-22) and the correctness or reliability defects AE-13, AE-17, AE-18, AE-23, AE-24 and AE-25 corrected (tests where the code is host-testable); the OTA correction
documented. It does not support claims about runtime performance beyond section 3, physical behaviour, intelligence-engine accuracy, or anything marked NOT VERIFIED.

## 6. Files changed in this continuation (uncommitted)

Backend: `torqva/api/recording_routes.py`, `firmware_routes.py`, `device_routes.py`, `edge_ai_routes.py`; `torqva/analysis/report.py`; `torqva/device/discovery.py`, `pki.py`,
`firmware/builder.py`; `torqva/intelligence/copilot.py`, `diagnostics.py`, `anomaly.py`, `recovery.py`; `torqva/safety/limits_manager.py`. Tests: `test_torqva_recording.py`,
`test_torqva_operating_ranges.py`, `test_torqva_error_correction.py`, `test_torqva_firmware_build.py`, `test_torqva_diagnostics.py`, `test_torqva_edge_ai.py`,
`test_torqva_laptop_follow.py`, `test_torqva_discovery_probe_input.py` (new). Firmware: `src/main.cpp`, `src/communication/wifi_link.cpp`. Frontend: `src/pages/physical/physical.jsx`.
Scripts: `scripts/development/dev.mjs`. Docs: `docs/reports/SECURITY_AUDIT.md`, `docs/architecture/OPERATING_LIMITS.md`, this folder. Plus the first-pass files listed in `REPORT.md` section 7.
