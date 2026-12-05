# Secure deployment runbook (prepared, not executed)

Date: 5 December 2026. Branch `cleanup/no-legacy`. **This is a procedure for the owner. Nothing in it has been run.** No service was restarted, no credential was rotated or invalidated, no firewall rule was changed, no serial port was opened and no firmware was built for upload, signed, flashed or deployed over the air while this document was prepared. Every step that changes the live system is marked **OWNER** and needs the owner's own decision.

Status words: **VERIFIED** (read or measured on this machine, by a read-only command), **IN SOURCE** (read in the repository or covered by a host test, not exercised on the running system), **NOT VERIFIED** (needs the board or the owner's session).

## 0. Read first: the running stack was reachable from the network (state at the start of 5 Dec 2026; closed for the development stack in section 0.1)

Measured read-only on 5 Dec 2026 (nothing was changed):

| Fact | Evidence | Status |
|---|---|---|
| The backend (PID 36904) listens on `0.0.0.0:8000`, started 4 Dec 15:40 with `uvicorn main:app --host 0.0.0.0 --port 8000 --reload`. Vite (PID 37452) listens on `0.0.0.0:5173` with `--host 0.0.0.0`. | `Get-NetTCPConnection -State Listen`, process command lines | VERIFIED |
| Windows Firewall has inbound **allow** rules for those ports on the Private and Public profiles (`TORQVA LAN Backend API` TCP 8000, `TORQVA LAN Frontend` TCP 5173) and broad `python.exe` and `node.exe` allow rules for any port. | `Get-NetFirewallRule -Direction Inbound` | VERIFIED |
| The machine is on a Wi-Fi network named "New Horizon College 11", classified **Private**, addresses 172.51.149.x. | `Get-NetConnectionProfile`, `Get-NetIPAddress` | VERIFIED |
| The published development token `torqva-local-dev-token` is **still accepted** by that backend: `GET /api/torqva/me` with it returned **200** on 5 Dec (no token: 401). Earlier, an oversized authenticated POST returned 422, not 413, so the running worker did not have the new request guard either. The launcher log records one `StatReload detected changes in 'torqva\device\hardware_config.py'. Reloading...` and no second "Started server process" line, but the reloader's worker process is still PID 7432, created 4 Dec 15:40 (`Get-CimInstance Win32_Process -Filter "ParentProcessId=36904"`), so the worker has not restarted onto newer code; a pending reload would inherit the launcher's environment (section 3, hazard). | authenticated behaviour probes | VERIFIED |

**What this means.** Any device that can reach 172.51.149.x on ports 8000 or 5173 can sign in to that backend as an administrator with a value that is published in the repository. It is the `dev:sim` stack: its launcher removes `TORQVA_DEVICE_PORT` and `TORQVA_DEVICE_LINK` and sets `TORQVA_AUTOCONNECT=0`, so it has no serial port and no Wi-Fi device link and **cannot command the motor**. An administrator can still read all application data and use the administrator routes (settings, file import, recordings, firmware workspace). That is the exposure described as S-1 in `CLOSURE_REPORT.md`, and it is live now.

**Isolation I recommend before anything else (OWNER).** Any one of these closes it; the first two take effect immediately and need no restart:
1. Leave that network (use a personal hotspot, or disconnect Wi-Fi) while the stack runs.
2. Disable the two firewall rules, from an elevated PowerShell: `Disable-NetFirewallRule -DisplayName 'TORQVA LAN Backend API','TORQVA LAN Frontend'`. **This is not sufficient on its own**, because the generic `Python` and `Node.js JavaScript Runtime` allow rules (any port) also cover a process listening on `0.0.0.0`. Use it together with step 1 or 3.
3. Restart the stack with the new launcher (section 2). The new `dev.mjs` binds both servers to `127.0.0.1`, which makes the firewall irrelevant for them.

I did none of these: the stack is the owner's running service, and a restart also drops the browser session (section 2).

## 0.1 Executed on 5 December 2026 (owner authorised sections 0 to 4 for the development stack; nothing else in this document was run)

| Step | What was done | Result |
|---|---|---|
| Isolation | The task running `npm run dev:sim` was stopped; it left the uvicorn reloader (PID 36904, worker 7432) and Vite (37452) running, so those two process trees were ended with `taskkill /T /F` | no listener on 8000 or 5173 |
| Rotation | `make_token.py` (session scratchpad) called `torqva.access.auth.new_token()` and stored the token with `file_acl.write_private` in `%LOCALAPPDATA%\Torqva\secrets\dev_admin_token.txt` (owner-only, verified). The token was never printed or put in a repository file | digest prefix c612, 43 characters |
| Restart | `TORQVA_DEV_TOKEN` read from that file into the launching shell only, then `npm run dev:sim`. No `--reload` hazard: the new launcher owns the environment | backend `127.0.0.1:8000`, Vite `127.0.0.1:5173` (PowerShell `Get-NetTCPConnection`) |
| Old token | `GET /api/torqva/me` with the published token, directly and through the Vite proxy | **401**, **401** |
| New token | same route | **200** `{"user":"local-dev","role":"admin"}`, also through the Vite proxy |
| No / wrong token | same route | **401**, **401** |
| Network clients | connecting from this PC to its own LAN address `172.51.149.209` on 8000 and 5173 (`Test-NetConnection`) | **refused** (listeners are loopback only). A second physical client could not be used here: NOT VERIFIED from another machine |
| Frontend | the module `src/app/TorqvaApp.jsx` served by Vite contains the new token and not the old one (`import.meta.env.VITE_TORQVA_DEV_TOKEN`) | verified by the served module and proxied API calls; **not** verified in a browser session: close old tabs and open a new one |
| Firewall rules | not changed: disabling them needs an elevated prompt (section 5, owner) | the two `TORQVA LAN` allow rules still exist but nothing listens behind them |
| `device_keys.json` | `file_acl --fix`, then `--check` and `icacls` | owner-only; only `vishu` and SYSTEM remain; content hash unchanged |

To use the replacement token by hand: read the file named above. To rotate again, repeat the procedure with a new file value and restart.

## 1. Order of operations and who does what

| Step | Section | Who | Needs the board | Reversible |
|---|---|---|---|---|
| 0 | Isolate (above) | OWNER | no | yes |
| 1 | Rotate and invalidate the development administrator token | OWNER | no | yes (set another value) |
| 2 | Intentional restart of the development stack, loopback only | OWNER | no | yes |
| 3 | Frontend authentication synchronisation | OWNER | no | yes |
| 4 | Remove the old broad firewall rules (run `configure_lan_firewall.ps1` elevated) | OWNER | no | yes (`-Remove` and re-run) |
| 5 | Build, sign and verify the compatible firmware (no upload) | OWNER or agent with permission | no | yes (artifact only) |
| 6 | Reflash one board (USB or OTA) | OWNER | **yes** | yes (rollback, section 6.5) |
| 7 | Verify USB communication, then Wi-Fi communication | OWNER | **yes** | n/a |
| 8 | Verify wireless network switching after the migration | OWNER | **yes** | yes |

Do 0 to 4 on the PC alone, before touching a board. Do 5 to 8 with the motor supply **off** unless a step says otherwise. Do not run steps 6 to 8 against the simulation stack: they need the full launcher (`npm run dev`, not `dev:sim`), which opens the USB connector and the TLS gateway.

## 2. Rotate and invalidate the exposed development administrator token

**How tokens work here (IN SOURCE).** There is no token database. The backend accepts the bearer tokens whose SHA-256 appears in the `TORQVA_TOKENS` environment variable of **its own process**; the launcher builds that variable from `TORQVA_DEV_TOKEN`, or from the published constant when `TORQVA_DEV_TOKEN` is unset and both servers are on loopback. `access/hardening.py` drops the published constant's digest from the list unless the launcher sets `TORQVA_ALLOW_PUBLIC_DEV_TOKEN=1`, and the launcher sets that only when it is itself using the constant. So:
* A token is **invalidated** by stopping the process that holds it. The old process (PID 36904) keeps accepting the published constant until it exits.
* A token is **rotated** by starting the new process with a different `TORQVA_DEV_TOKEN`. The new process then holds only the new digest, and the published constant is not accepted by it.
* Nothing else stores the old token on disk. Per-device keys (`backend/data` key store) and the OTA release-signing key are separate credentials and are **not** touched by this rotation.

**Procedure (OWNER).** In the PowerShell window that will start the stack:
1. Generate a token: `cd backend; python -m torqva.access.auth` (it prints a token and the matching digest; the token is shown once). Copy the token into a password manager. Do not paste it into a repository file, an issue, or a chat.
2. `$env:TORQVA_DEV_TOKEN = '<the token>'` in that window only (not in a `.env` file, not in `package.json`, not in system environment variables).
3. Stop the old stack (section 3), then start the new one (section 3). The launcher runs the backend with `--reload`; a reload re-uses the environment the **new launcher** gave it, token included, so edits made later do not change the token. (The reload hazard in section 3 concerns only the old process.)

**Verify (OWNER; replace `<new>`; the old value is the published constant):**
```powershell
$h = 'http://127.0.0.1:8000/api/torqva/me'
# old published value must now be refused (expect 401)
curl.exe -s -o NUL -w "old: %{http_code}`n" -H "Authorization: Bearer torqva-local-dev-token" $h
# new value must be accepted (expect 200)
curl.exe -s -o NUL -w "new: %{http_code}`n" -H "Authorization: Bearer <new>" $h
# no token must be refused (expect 401)
curl.exe -s -o NUL -w "none: %{http_code}`n" $h
```
Expected: `old: 401`, `new: 200`, `none: 401`. `/api/health` proves nothing here because it is unauthenticated. Also check that nothing else can reach it, from the PC: `Get-NetTCPConnection -State Listen -LocalPort 8000,5173 | Select LocalAddress, LocalPort` must show `127.0.0.1` (or `::1`) only. From another device on the same network, `http://172.51.149.x:8000/api/torqva/me` must fail to connect.

**If the stack has ever been reachable by someone you do not trust**, treat the data it served as disclosed (recordings, sessions, saved settings) and rotate the **device keys** as well (`scripts/setup/provision_device_key.py`, followed by re-provisioning the board over USB). The simulation stack never held device keys in use, so for this stack alone that is a precaution, not a requirement.

## 3. Intentional restart of the owner's development stack

The stack runs in a terminal session that I do not control. A restart is a decision for the owner because it ends every open browser session and any unsaved work in the application.

1. In the window that is running it, press `Ctrl+C` once and wait for both processes to exit. (If it was started as a background task inside a Claude Code session, stop that task there instead; do not kill PID 36904 or 37452 by hand, which can leave the Vite child running.) Confirm: `Get-NetTCPConnection -State Listen -LocalPort 8000,5173 -ErrorAction SilentlyContinue` returns nothing.
2. Make sure the checked-out tree is the one you intend (this report's changes are uncommitted in the working tree).
3. Start: `cd frontend; $env:PYTHONUTF8 = '1'; npm run dev:sim` (software only). Use `npm run dev` instead only for the physical steps in section 6, with the motor supply off.
4. Expected console line: `TORQVA (software only): backend on http://127.0.0.1:8000 with no device access, app on http://localhost:5173`. If the launcher exits with "the servers would listen on ... which other machines can reach", an old `TORQVA_BACKEND_BIND` or `TORQVA_FRONTEND_BIND` is set in the environment: clear it.
5. Run the probes in section 2.

**Hazard that a restart avoids and a reload does not.** A `uvicorn --reload` restart inherits the environment of the original launcher. If the running stack's launcher did not set `TORQVA_ALLOW_PUBLIC_DEV_TOKEN`, a hot reload onto the new code drops the published token and the page then answers 401 to every call, with no visible cause. That is why a deliberate restart through `dev:sim` is the supported way and a silent reload is not.

## 4. Frontend authentication synchronisation

* In Vite development mode on loopback the launcher passes the token to the page as `VITE_TORQVA_DEV_TOKEN`; `TorqvaApp.jsx` reads it only when `import.meta.env.DEV` is true. With your own `TORQVA_DEV_TOKEN`, the page receives that value, so a restart through the launcher is the synchronisation.
* The page keeps its token in `sessionStorage` (`torqva.token`), per tab. An **already open tab keeps the old value** and will receive 401 after the restart. Close the tab (clears it) and open `http://localhost:5173/` in a new one; or sign out and in.
* If the launcher is told to listen beyond loopback (`TORQVA_FRONTEND_BIND` is a non-loopback address), the page is **not** handed the token; sign in by typing it. The launcher refuses that configuration without your own token.
* Expected after the restart: `GET /api/torqva/me` answers `{"user":"local-dev","role":"admin"}` for the new token (the launcher's token entry), and the Overview page loads without 401 messages in the browser console. I did not run the page against the new launcher: NOT VERIFIED in a browser.

## 5. Remove the old broad firewall rules (OWNER, elevated)

`scripts/development/configure_lan_firewall.ps1` now opens only the ESP32 TLS gateway (TCP 8443) and, whenever it runs, **removes** the older `TORQVA LAN Frontend` and `TORQVA LAN Backend API` rules. Run it from an elevated PowerShell: `powershell -File scripts\development\configure_lan_firewall.ps1`. Then `Get-NetFirewallRule -DisplayName 'TORQVA LAN*'` should list only the gateway rule. The generic `Python` and `Node.js JavaScript Runtime` rules were created by Windows prompts, not by TORQVA; review them in Windows Defender Firewall and restrict or remove them if you do not need other programs to accept connections. The gateway rule is needed only for bench work with the board on the same network.

## 6. Compatible signed firmware and the Wi-Fi MAC protocol migration

**The compatibility rule (IN SOURCE and host tests; NOT VERIFIED on a board).** The Wi-Fi configuration frames (`wifi_cfg`, `wifi_stage`) now carry a version-2 MAC that covers the passphrase. New firmware advertises `"wm":2` in `ota_info` and refuses a version-1 frame (`WIFI_MAC_V2_REQUIRED`). The new backend sends version 2 only to a device that advertises `wm >= 2`; for any other device it **refuses** to send Wi-Fi credentials. The board now on the bench does not advertise `wm`. **Consequence: from the moment a backend running this code serves that board, network switching stops until the board is reflashed.** START, STOP, speed, PWM, telemetry and OTA are not affected, because they do not use these frames.

**The legacy bypass `TORQVA_ALLOW_LEGACY_WIFI_MAC=1` is not part of this plan.** It re-enables an authentication scheme that does not cover the passphrase. Do not put it in `dev.mjs`, `package.json`, a `.env` file, a service definition or the repository. If, and only if, the board cannot be reflashed today and the owner knowingly needs to change a network first, an administrator may set it **in one terminal for one session** (it logs a WARN line on every use) and must unset it in the same sitting. `COMPATIBILITY_REGISTER.md` records it as a temporary stop-gap, and the integrity check lists it, so a permanent use would show up in review.

### 6.1 Build the compatible signed image (no upload; OWNER or with permission)
1. Keys: the release signing private key lives **outside** the repository (`sign_firmware.py keygen --out-dir <private folder>`; the tool refuses a folder inside the repository). Secrets folders created before the ACL change keep their old permissions: run `python -m torqva.access.file_acl --fix <path>` on the CA, gateway and signing keys.
2. Public-key header: `python scripts/build/sign_firmware.py export-header --pub <release_public_key.pem>` (writes the git-ignored `firmware/src/ota_pubkey.h`). Without it the image reports `NO_SIGNING_KEY` and is not OTA-capable.
3. Build: `cd firmware; python -m platformio run -e esp32s3` (or `esp32s3_uart` for the CH343 port, or the Wi-Fi/Edge profile you use). The platform is pinned to `espressif32@7.1.3`; the first build needs the registry or a populated cache. Nothing is uploaded by `run`.
4. Check the image before it goes anywhere: version string `ver=3.3.2` is inside `firmware.bin` (the build's `TORQVA_FW_ID`); record its SHA-256; sign with `python scripts/build/sign_firmware.py sign --key <release_signing_key.pem> --bin firmware/.pio/build/esp32s3/firmware.bin`; keep `firmware.bin.sig` next to it.
5. Recorded evidence from this pass: all 11 environments compile (for example `esp32s3` flash 1,026,400 B = 30.7 %, RAM 21.7 %), and 302 of 302 native firmware tests pass, including the golden MAC vectors that the backend tests reproduce byte for byte. That is compilation and host evidence only.

### 6.2 Reflash one board (OWNER; physical)
Preconditions: the motor power stage is disconnected or its supply is off; the board is on USB or on the bench network; you have the previous `firmware.bin` kept for rollback.
* **If the board already runs an OTA-capable build** (the Firmware Manager shows an OTA capability, not `OTA NOT CONFIGURED`): start the full stack with `npm run dev`, open the Firmware Manager, upload the signed `.bin` and `.sig`, deploy to one device. The OTA path is unchanged by this migration: the backend never needs `wifi_cfg` for it, and the device downloads over HTTPS from the base URL stored in its own NVS. The device installs a version **newer** than the running one only, so the image must be `3.3.2` or later than what is on the board.
* **If it is not OTA-capable, or the OTA path fails**: USB installation by hand as in `TORQVA_OTA_FIRMWARE_MANAGER.md` section 4 (`pio run -e esp32s3 -t upload`). If the partition table of the board differs from `default_8MB.csv`, writing the pinned table changes the layout and needs `esptool erase_flash`, which **erases NVS (keys, Wi-Fi, stored limits)**; re-provision afterwards (`provision_device_key.py`, `provision_ota.py`). Check the table first.

### 6.3 Verify normal USB communication (OWNER; motor supply off)
With `npm run dev` (USB connector on, board plugged in, the serial port free of any other program):
1. Hardware Manager / device page: connection state `CONNECTED`, handshake complete, firmware version `3.3.2` (or the profile's), wiring id as declared, wire protocol as expected, `wm: 2` in the Firmware Manager's device information.
2. Telemetry is **fresh** (age under about 1 s) and every sensor tile shows its real state: a sensor that is not wired must show missing or invalid, not a plausible number.
3. STOP: press STOP in the application; expect the acknowledged, reliable STOP and a `stop_reason` of the operator. (With the supply off nothing moves; this proves the command path and the acknowledgement.)
4. Record `counters` (frames, gaps, bad frames) from the device snapshot before and after five minutes of idle telemetry: gaps and malformed frames should be zero; any non-zero value goes into the physical-validation record.
5. Unplug and replug USB: the application must reconnect and re-authenticate without a restart, and must not show a stale reading as live while disconnected.

### 6.4 Verify Wi-Fi communication (OWNER; motor supply off)
1. The board's Wi-Fi settings point at the gateway (`https://<PC LAN address>:8443`, the CA in NVS must match the gateway certificate). The firewall rule for 8443 exists (section 5) and the PC's network profile allows it.
2. The device opens `/device/link` **through the gateway** (loopback peer to the backend); the backend's link log shows an authenticated session (mutual handshake, session MAC, sequence numbers). A direct connection to `:8000` from another machine must be refused with close code 4403, and the application must not accept a second concurrent link for the same device.
3. Telemetry arrives over Wi-Fi with the same freshness and zero gap/bad-frame counters as over USB. Pull the USB cable while Wi-Fi is up: the source label must change, never freeze on the last value.
4. Communication loss: stop the gateway or disable Wi-Fi on the PC for longer than the heartbeat timeout (**2000 ms**). Expected: the **firmware** stops the drive (`HEARTBEAT_LOST`) without any help from the backend; the application shows the link as lost and the telemetry as stale; on reconnection a fresh authenticated session is created and the motor stays stopped until an authorised START.

### 6.5 Verify wireless network switching after the migration (OWNER; motor stopped)
1. Prerequisite: the Firmware Manager shows `wm: 2` for the board. If it shows nothing, **stop**: the backend will refuse, correctly.
2. Stage a second known network: the application sends a `wifi_stage` frame with the version-2 MAC. Expected: accepted by the device; a staged network is a **trial** with a timeout (clamped 30 to 600 s, three boot tries at most).
3. Commit after the board has joined the second network and the link is re-established there; expected: the second network becomes the stored one.
4. Failure path (do this once): stage a network with a deliberately wrong passphrase; expected: the trial times out and the board returns to the previous network without intervention.
5. While the **motor is running** at low speed under supervision (separate, supervised step), attempt a Wi-Fi configuration: expected `MOTOR_NOT_STOPPED`, and the motor is not disturbed. (That refusal protects the control task from a flash write; it is not an application interlock on motion.)
6. Negative control: an attempted version-1 frame (for example from a backend built before this change) must be refused by the board with `WIFI_MAC_V2_REQUIRED`.

### 6.6 Rollback
* **Firmware:** the OTA path has bootloader rollback (`PENDING_VERIFY`, self-tests, confirm; a failure, crash or reset rolls back to the previous slot). Anti-rollback and secure boot are **not** enabled, so a USB reflash of the previous `firmware.bin` is always possible. Keep the previous image and its signature.
* **Backend:** the Wi-Fi gate is the only behavioural change that affects a not-yet-reflashed board. The supported rollback is to reflash, not to relax the gate.
* **Token:** to roll back a token rotation, start the stack with the previous `TORQVA_DEV_TOKEN` value. Do not return to the published constant on any interface other than loopback; the launcher refuses it.

## 7. Acceptance record to fill in (all blank on purpose)

| # | Check | Expected | Observed | Date / who |
|---|---|---|---|---|
| 1 | Old token, new token, no token against `/api/torqva/me` | 401 / 200 / 401 | | |
| 2 | Listeners on 8000 and 5173 | `127.0.0.1` only | | |
| 3 | Another LAN device reaches 8000 or 5173 | refused | | |
| 4 | Only the gateway rule remains under `TORQVA LAN*` | one rule (8443) | | |
| 5 | Firmware version and `wm` after reflash | 3.3.2 (or profile) and 2 | | |
| 6 | USB telemetry, STOP acknowledged, gap and bad-frame counters | fresh, acked, 0 / 0 | | |
| 7 | Wi-Fi link through the gateway, direct peer refused | authenticated; 4403 | | |
| 8 | Heartbeat-loss stop (2 s) and reconnection | drive stops, fresh session, stays stopped | | |
| 9 | Network switch: stage, commit, wrong-passphrase rollback | as in 6.5 | | |
| 10 | `MOTOR_NOT_STOPPED` while running | refused, motor undisturbed | | |
| 11 | Legacy MAC frame refused | `WIFI_MAC_V2_REQUIRED` | | |

## 8. What this runbook does not claim

No step above has been performed. The firmware behaviour is compiled and host-tested, not run on a board. The Wi-Fi path, the heartbeat stop timing, the OTA rollback and the network switch have **not** been observed on hardware in this work. The second-account ACL check on key files (S-5) also still needs a second Windows account (`CLOSURE_REPORT.md` section 2).
