# TORQVA Firmware Manager V2.0: implementation and verification report

Status: **implemented and verified in software. Nothing has run on a board.** Every hardware claim is NOT VERIFIED; see `PHYSICAL_ACCEPTANCE_CHECKLIST.md`.
This report does not claim 10/10. It states what was built, what was measured, and what was not.

Scope note: the working tree also holds the earlier Hardware Manager V2 work (registry, watch, saved networks, laptop-follow, `network_switch`, PKI changes). That work is
not part of this change and is listed here only where Firmware Manager depends on it.

## 1. Architecture inspected

- Backend firmware package `backend/torqva/device/firmware/`: `firmware.py` (releases, validation, OTA deployment state machine), the removed `compiler.py` (Docker sketch compiler)
  and `usb_flasher.py` (browser-driven USB path), routes in `api/firmware_routes.py`.
- Board side: `firmware/lib/torqva_core/communication/ota.cpp` (self-test, boot outcome), `shared/device.cpp` (OTA request authorisation), `firmware/src/main.cpp`.
- Shared infrastructure the page had to use rather than rebuild: the Device Bridge (`serial_bridge.py`, `device_link.py`), `DEVICE_OPERATIONS` (`operation_lock.py`), the Wi-Fi
  X to Y to Z coordinator (`provisioning.py`, `network_switch.py`), the hardware registry and its `hardware_change` events, tokens and roles, device keys.
- Frontend: the old seven-workspace page `frontend/src/device/firmware.jsx`, and the Hardware Manager's `usePoll`, `Tabs`, `StepTracker`, `hw-strip` styles.
- The code graph was read first (`graphify-out/GRAPH_REPORT.md`, `graphify explain`) and every claim was checked against the source file it cited.

## 2. Reused (not rebuilt)

Device Bridge and its authenticated session; the operation lock; the existing OTA deployment state machine (`FirmwareManager.deploy`, token, download route, device frames);
the release store (content-addressed, immutable); the ECDSA P-256 verifier; `hardware_change` registry refresh after a verified install; Wi-Fi switch coordination (a flash
WAITS for a switch, never the other way round); tokens and roles; Hardware Manager components and CSS.

## 3. Completed features

- Three tabs only: **Update Firmware | Code Editor | History**, with a device summary strip (device, board, installed firmware, transport, availability, signing).
- Update Firmware: choose a file (or a stored release), see the five automatic checks (image, chip, partition capacity, integrity, signature) plus device identity and
  motor-stopped, **Flash Firmware**. OTA or USB is auto-selected from what the board can do now; the operator can choose, and the page says why a method is unavailable.
- Code Editor: the repository's real firmware tree in Monaco (served from the local bundle), explorer including read-only `platformio.ini`, tabs, search and replace,
  autosave drafts in the browser, manual Save as a revision, dependency and build-flag settings, revision log, problems list with clickable file:line, expandable output,
  Save / Build / Build & Flash. A stale draft is saved against the revision it was made on, so the backend refuses it unless the operator explicitly chooses to overwrite.
- Build: host PlatformIO for the TORQVA project; Docker only for Experiment projects, which are build-only and are never offered for flashing to the rig.
- Signing on the backend host with the existing key infrastructure, including passphrase-encrypted keys (`TORQVA_OTA_SIGNING_PASSPHRASE_FILE` or env); no passphrase is stored
  or logged; the key never enters the build; real states are reported (NOT_CONFIGURED, KEY_MISSING, PASSPHRASE_REQUIRED, WRONG_PASSPHRASE, KEY_MISMATCH, READY, KEY_UNUSABLE).
- Persistent jobs (`jobs.json`), cancellation, duplicate handling (the same source in the same environment reuses the release it already is), immutable artifacts.
- History: real records only (installed, previous, built, uploaded, failed, recovered); one-click restore that says whether it is a **bootloader slot rollback** or a
  **reinstall of the stored, re-verified image**.
- A signature supplied after the file no longer gets lost to deduplication (found by the Opus review; fixed and tested, see 15).

## 4. UI / UX

Compact, consistent with the Hardware Manager, both themes. Stage tracks: Build & Flash = Saving, Compiling, Signing, Verifying, Transferring, Restarting, Validating;
OTA = Verifying, Transferring, Installing, Restarting, Validating; Restore = Preparing, Restoring, Restarting, Validating. A stage is "complete" only if the job record says so;
a percentage is shown only when the board reports a byte count. Captured at 1366x768, 1440x900 and 1920x1080 in light and dark: 18 captures of the three tabs
(`screenshots/after`), 24 of the populated states (`screenshots/states`), none with horizontal overflow or clipped cards, no page errors, no write requests.

**The `screenshots/states` images are FIXTURES.** The review backend has no board, so the read routes for the device, history and jobs were answered with labelled fixtures
(`firmware-manager-states.mjs`). They show how the page renders those states; they are not evidence about a real board. `screenshots/before` is the old manager,
`screenshots/after` is the new one against the real review backend (source tree and files are real, the device is absent).

## 5. OTA authentication findings and corrections

Finding: in a build with `relaxed_interlocks` set (every motor build sets it), `Device::handle_ota` skipped both the session authentication and the machine-state gate.
Corrected in `firmware/lib/torqva_core/shared/device.cpp` (and `device.h`, `main.cpp`): an update request is authenticated and gated on the machine's state in every build, and
neither check reads `relaxed_interlocks` or `direct_mode`. The machine-state part (`maintenance_block_reason`: fresh measurements, no latched trip, drive stopped and measured
standing still, motor supply absent) is shared with `ota_rollback`, which previously had no such gate. The build policy is now one function, `apply_build_policy`, used by the
target and by the tests, so the tests exercise the production configuration rather than a hand-built one (`firmware/test/test_ota/test_main.cpp`). Native result below. On a board: NOT VERIFIED (checklist P1.1).

## 6. PlatformIO implementation

`studio.py` is an overlay workspace over the real `firmware/` tree (repository files are never edited in place; edits are revisions, Reset removes them). `builder.py` snapshots
the workspace, resolves dependencies, builds the chosen environment on the host, parses diagnostics and memory, and refuses to touch a failed build's older artifact.
Environments: `esp32s3_uart_wireless` (default), `esp32s3`, and the others declared in `ENVIRONMENTS`. Real builds were run through the API (section 13).

## 7. Build & Flash

Snapshot, dependencies, environment, compile, sign, verify, authenticate, deploy, restart, reconnect, verify identity. A failed build, a failed signature or a failed check stops
the job before anything is sent; the previously stored image is never flashed in its place. Software-verified with a fake board, a fake `esptool` and a fake clock
(`test_torqva_firmware_flash.py`); NOT VERIFIED on a board.

## 8. History and recovery

Rows come from recorded releases and jobs only. Restore by slot is offered only when the backend can show that slot holds that release; otherwise the stored image is
re-verified and reinstalled. A rollback by the bootloader after a failed first-boot self-test is reported as "Rolled back", never as success.

## 9. Hardware Manager integration

The Hardware Manager owns ports, USB, Wi-Fi, networks, discovery and inventory; Firmware Manager does not duplicate them. One lock (`DEVICE_OPERATIONS`) serves both.
**Verified in software:** a network switch requested while a deployment is in `DOWNLOADING` is refused with `BUSY` naming `wireless_deploy`, sends nothing to the board, and
the same request is accepted after the deployment ends (`test_a_network_switch_requested_during_the_board_download_is_refused_and_accepted_after_it_ends`); a flash
requested during a switch waits, then re-checks the board before starting; a stale deferred request never starts against a changed board. After a verified install the
registry is refreshed through `hardware_change`. Not wired: the base URL the board downloads from is the backend's configured `TORQVA_OTA_PUBLIC_BASE_URL`; the page does
not follow a switch to another network by itself (see 16).

## 10. Restrictions removed / retained

Removed (confirmed obsolete, with the code that implemented them): the Docker sketch compiler and its seven-workspace page, the browser USB flasher, the `jszip` dependency, the
and the "last-known-good" workspace. Retained on purpose: signature verification, partition capacity, integrity, motor-stopped check, authenticated
session, reliable STOP, the board's own validation, rollback, rate limits. No new motor-approval system was added; no stale START or speed is replayed.

## 11. Files

New backend: `backend/torqva/device/firmware/{studio,builder,signing,flash,history,jobs}.py`, `templates/`; tests `test_torqva_firmware_{studio,build,flash}.py`.
Changed backend: `firmware.py` (release completion by signature, in-place), `api/firmware_routes.py` (new routes), `serial_bridge.py`, `service.py`, others from the earlier Hardware Manager work.
Removed backend: `compiler.py`, `usb_flasher.py`. Firmware: `shared/device.{cpp,h}`, `src/main.cpp`, `test/test_ota/test_main.cpp`.
Frontend: new `frontend/src/firmware/` (FirmwareManager, UpdateTab, EditorTab, EditorPanels, CodePane, MonacoEditorLocal, HistoryTab, JobPanel, fwUtil), `app/styles/firmware.css`;
changed `shared/api.js`, `app/TorqvaApp.jsx`, `device/wirelessWorkspace.jsx`; removed `device/firmware.jsx`; tests `torqva_firmware.test.jsx` (rewritten), `torqva_wireless_workspace.test.jsx`;
e2e `firmware-manager-review.mjs`, `firmware-manager-states.mjs`, `torqva-firmware.e2e.mjs` (rewritten); removed `firmware-acceptance.e2e.mjs`, `firmware-workstation-review.mjs`.
Docs: API_REFERENCE, WIRELESS_ARCHITECTURE, COMPATIBILITY_REGISTER, PROJECT_OVERVIEW, REPOSITORY_STRUCTURE, OTA_IMPLEMENTATION_GUIDE, FIRMWARE_UPLOAD_GUIDE,
TORQVA_OTA_FIRMWARE_MANAGER (§11 no longer lists an E-stop input: the architecture has none, and `ota_selftest` never read one); the earlier `docs/reports/firmware-manager/*` are bannered as superseded.
`git status` lists 146 entries for the whole working tree, which includes the earlier Hardware Manager work.

## 12. Test results

All counts are from runs after the last code change, except where stated.

| Suite | Command | Result |
|---|---|---|
| Backend, whole suite | `python -m pytest backend/tests -q -rs` (12 min 40 s, Edge AI toolchain installed) | **1758 passed, 1 failed, 0 skipped** (no skip lines; the p14/p18 firmware-in-the-loop tests ran, `fitl` was rebuilt first) |
| Frontend | `npx vitest run` (re-run after the last edit) | **598 passed in 55 files, 0 failed**; `npx vite build` succeeds |
| Firmware host tests | `python -m platformio test -e native` | **283 passed, 0 failed** (9 suites incl. `test_ota`); run before the last backend-only edits, no firmware file changed since |
| Browser e2e, Firmware Manager | `node e2e/torqva-firmware.e2e.mjs` against the isolated backend (re-run after the final code change) | **28 of 28** |
| Browser review captures | `firmware-manager-review.mjs after`, `firmware-manager-states.mjs` | 18 + 24 captures, 0 layout problems, 0 page errors, 0 blocked writes |
| Integrity check | `python scripts/check_repo_integrity.py` with the new files counted as tracked (temporary git index) | **0 errors**, 15 review items (advisory), 0 stale allowlist entries |
| Integrity tests | `python -m pytest backend/tests/test_repo_integrity.py -q` | **52 passed, 1 failed** against the real index (the failure is the untracked-files case below); the repository test alone, `-k this_repository_passes`, **passes** against a fresh temporary index that counts the new files as tracked |

The one backend failure is `test_repo_integrity.py::test_this_repository_passes_every_integrity_check` in the real working tree: the checker reads `git ls-files`, and the new
files (`studio.py`, `builder.py`, `hardware_registry.py`, two test files, `HARDWARE_MANAGER.md`) are untracked until the owner commits, so every reference to them reads as a
missing path (7 errors, all "does not exist"). It is expected to pass once they are tracked; that is demonstrated with a fresh temporary index, not claimed from the real one. (Do not pass that `GIT_INDEX_FILE` into the whole integrity test file: its other tests create their own repositories and overwrite it.)

The first full backend run of this session (13 min 33 s, started before the final fixes) reported 2 failed, 1755 passed. The second failure was
`test_torqva_p15a.py::test_reset_reason_latches_a_fault_for_watchdog_brownout_and_panic_only`, which pinned the literal text `cfg.direct_mode = !TORQVA_OTA_LED_BENCH;` in
`main.cpp`. That assignment moved into `apply_build_policy` (`device.h`) as part of the OTA authentication fix, so the test now asserts the same behaviour
(`c.direct_mode = !led_bench;` and `apply_build_policy(cfg, TORQVA_OTA_LED_BENCH);`) in its new place. Evidence for the commit message: a design that was deliberately replaced
was pinned by its text; the behaviour it protects is unchanged and is also covered by the native tests on the production policy. No assertion was removed or loosened.

New tests this session: backend `test_a_signature_supplied_after_the_file_completes_the_stored_release`,
`test_a_network_switch_requested_during_the_board_download_is_refused_and_accepted_after_it_ends`; frontend a stale-draft case and a file-then-signature case. Firmware
Manager backend tests (`test_torqva_firmware*.py`, studio, build, flash) all pass inside the whole-suite run.

## 13. Performance (real PlatformIO builds through the API, isolated review backend on :8012)

Conditions as known: one Windows laptop, a Vite dev server serving :5181 during the runs, documentation being edited meanwhile; **power source (mains or battery) and background load were not recorded**.

`esp32s3_uart_wireless`, built through `POST /firmware/builds`, signed with a passphrase-encrypted throwaway key kept outside the repository:

| Build | Wall time | Result |
|---|---|---|
| Cold (first build) | 54.6 s | release 3.3.3, 1,109,920 bytes, all five checks VERIFIED, deployable |
| Same source again | 0.1 s | reused the stored release, not recompiled |
| One-line change to `src/main.cpp` | 44.5 s | release 3.3.4, all five checks VERIFIED, deployable |

Memory reported by the build: RAM 23.6 % (77,496 of 327,680 bytes), flash 33.2 % (1,109,553 of 3,342,336 bytes of the OTA slot).
The incremental gain is small (44.5 s against 54.6 s): the source hash is a build define, so a changed source relinks most of the project. Not a verified speed-up.

Backend responsiveness, `GET /device/status` latency while a build ran (milliseconds): before 8.8 median / 32.2 max; during the cold build 3.9 median / 38.5 max over 208 samples;
after 14.5 median / 22.7 max. The backend stayed responsive. Peak backend process tree during a build: about 1.0 GB resident, 21 processes (PlatformIO and compilers).
CPU was sampled with psutil at 0.5 s and is **not reported**: the sampler's first reading per process is zero and the compiler children are short-lived, so the figure would be a lower bound.
One machine, one run per row, no repetition: indicative, not a benchmark.

## 14. Screenshots

`docs/reports/firmware-manager-v2/screenshots/{before,after,states}`; `states` are fixtures (see 4).

## 15. Opus advisor findings (final review)

- Stale drafts could overwrite a newer revision silently (Save sent the current revision). Fixed: a stale draft is saved against its own revision; an explicit "Overwrite" action exists; vitest case added.
- A signature pasted after the file was lost: the file is stored at once as not deployable and the second upload hit the dedupe path. Fixed in `FirmwareManager.upload` (an unsigned release is completed in place when a signature that verifies arrives for the same bytes; a signature that does not verify changes nothing; history records `release_signed`). Backend test and a vitest case added.
- The claim "a network switch never interrupts a transfer" needed a test; added (section 9).
- CPU figure untrustworthy and release fields read from the wrong key: corrected (section 13).
- The doc listed an E-stop self-test item the architecture does not have: removed.
- The first backend run used `-x --maxfail=50`, which is ambiguous: it was re-run without `-x` after all edits, with skip reasons (section 12: 1758 passed, 1 failed, 0 skipped).
- Second review, before this report was finalised, found: (a) the autosave effect re-tagged stale drafts with the current revision after 600 ms, so the stale-draft fix held for one page load only;
  fixed (a stale draft keeps its own revision until the operator chooses to overwrite) and the vitest case extended to assert the stored revision, and confirmed to FAIL with the fix reverted;
  (b) section 13 stated benchmark conditions that had not been checked: replaced with what is known; (c) the e2e result predated the upload change: re-run, 28 of 28, and the
  file-then-signature order was also checked against the real backend (unsigned upload, then the same bytes with a signature: one release id, deployable, APPROVED);
  (d) the integrity-test row was restated (above). The optional point (a version equality in the signature upgrade) needs no code: the version is read from the image bytes, so the same hash is always the same version, and a claimed version that differs is refused as `VERSION_MISMATCH`.
- This report does not contain a third review. The last verdict is the one above; it asked for the corrections listed, all made.

## 16. Remaining limitations

- No physical verification of anything: USB flash, slot restore, post-flash reconnect (including native-USB re-enumeration), encrypted-key signing accepted by the board, OTA after a network switch.
- Docker experiment builds NOT VERIFIED: the Docker engine was not running here. Refusal paths and command construction are tested only.
- After a network switch the board downloads from the base URL stored in its NVS; Firmware Manager validates only the backend's configured `TORQVA_OTA_PUBLIC_BASE_URL` and does not derive a new address per network.
- The owner's launcher does not export the signing key variables, so signing shows NOT_CONFIGURED or PASSPHRASE_REQUIRED until they are set.
- A board left unbootable by a USB write that failed halfway is not recoverable from the page.
- `playwright-core` is used by the opt-in e2e scripts but is not declared in `frontend/package.json`. `npm uninstall jszip` pruned it from `node_modules`; it was put back with `npm install --no-save`. Declaring it is a decision for the owner.
- The incremental build gain is small (section 13); only identical source is reused without compiling.
- `eslint` is not configured in this project, so no lint result exists.
- The review-environment captures show the page against a backend with no board; connected-board views are fixtures.

## 17. Physical acceptance checklist

`PHYSICAL_ACCEPTANCE_CHECKLIST.md`: 16 steps (P0 to P2), each NOT VERIFIED on hardware, each with the software evidence that exists.

## 18. Hardware, serial and deployment actions taken

None. No serial port was opened, no board was flashed, no motor command was sent, no OTA was performed, the owner's backend on port 8000 was not touched (the review backend ran on 8012 with
a temporary state directory and a throwaway key outside the repository), and nothing was committed or pushed.

## 19. Graphify

Clean rebuild after the deletions and renames: `graph.json` moved aside, `graphify update .` (566 files, 7,868 nodes, 27,892 edges, 132 communities), manifest saved, the old file deleted.
`graphify explain "FlashService"` resolves to `backend/torqva/device/firmware/flash.py`; the removed classes no longer match. `graphify-out/` is not committed.
