# Wireless security audit (25 Nov 2026)

## Verified in source, container isolation tests, and backend/firmware suites

- The production ESP32 build loads its 32-byte per-device key from NVS and enables authentication when provisioned.
- Both USB and Wi-Fi enter the unified `Device::on_line` protocol. Unauthenticated raw USB PWM/reset bypasses, `direct_mode`, `universal_mode`, and synthetic readiness reporting are removed (`ValueError` / `404`).
- Authorized motor control (`START`, `SET_SPEED`, `STOP`, `RESET_ESTOP`) uses `OperatingConfigManager` (`device_config.py`), `LimitsManager`, `SafetySupervisor`, and authenticated HMAC session commands (`cmd`, `cfg`, `sys`, `wifi_cfg`), keeping all firmware watchdogs, limits, interlocks, and hardware fault masks active.
- Remote system actions (`POST /device/restart`, `POST /device/wifi`, manual slot/release OTA rollback) require `ADMIN` role authentication over the API AND an active per-device HMAC-SHA256 session (`sid`, monotonic `seq`, `m`). Control characters and non-HTTPS URLs are rejected in Wi-Fi provisioning requests.
- Source compilation runs in an isolated container (`torqva-pio:latest`) with `--network none`, `--read-only` root filesystem, writable scratch `tmpfs` `/tmp`, `--cap-drop ALL`, `--security-opt no-new-privileges`, `--memory 2g`, `--cpus 2`, and `--pids-limit 256`. Host secrets, NVS data, and ECDSA release signing keys are never mounted or exposed inside containers; signing happens strictly on the host after build completion when `TORQVA_OTA_SIGNING_KEY` is set. *(Superseded by Firmware Manager V2: the rig's firmware is now built on the host with PlatformIO; only Experiment projects use the container.)*
- Archive uploads enforce extension whitelisting (`.ino`, `.cpp`, `.c`, `.h`, `.hpp`, `.zip`, `.bin`), zip-slip path traversal rejection, symlink rejection, and extraction byte caps (`20 MB`).
- OTA downloads use short-lived deployment tokens, ECDSA P-256 verification, SHA-256 digest checks, ESP32-S3 header/identity checks, motor-stopped verification, and HTTP `Range` byte resumption without persisting tokens.

## Physical verification boundary

The build and security controls are verified across host unit/integration suites (`794` backend, `285` frontend, `166` native firmware) and live `--network none` Docker `.ino` compilation. Physical ESP32-S3 flashing and hardware verification on `COM7` remain pending explicit user confirmation with motor power disconnected.

## Update 4 Dec 2026: OTA requests are authenticated in every firmware build (source-verified; not yet on the rig)

- **Defect (found by source reading, recorded in `docs/architecture/OPERATING_LIMITS.md`):** `Device::handle_ota` checked the HMAC session and the machine-state gate only when
  `relaxed_interlocks` was false. Motor builds set it, so in a motor build an update request skipped both. The image itself was still verified against the compiled-in
  release key, so an unsigned image could not be installed; the exposure was an unauthenticated request starting a download and stopping the drive.
- **Correction (commit `60e8f50`):** authentication (`verify_message`, session binding, replay counter) and `ota_block_reason` run in every build and read neither
  `relaxed_interlocks` nor `direct_mode`. `ota_rollback` is gated the same way (`maintenance_block_reason`: fresh measurements, no latched trip, drive idle and measured
  standing still, motor supply absent) and is refused while an update runs. The build policy lives in `apply_build_policy()` (`device.h`), called by `main.cpp` and the tests.
  Motion commands are unaffected: START, STOP and speed keep their existing gates.
- **Source verification:** `firmware/test/test_ota` covers the production configuration, an unauthenticated update, a replayed update, independence from the application
  flags, the machine-state gate and the authenticated slot rollback; `pio test -e native` 283/283; all 11 ESP32 environments compile (`pio run`, no upload).
- **Not verified:** no image carrying this correction has been flashed to the rig, and no OTA was run on hardware. Physical verification (an unauthenticated update line
  refused by the real board, an authenticated one accepted with the motor stopped) remains to be done by the owner after the next flash.
- **Dependencies (4 Dec 2026):** see `docs/reports/engineering-excellence-v1/REPORT.md` (AE-05, AE-06). `ecdsa` 0.19.2 (CVE-2024-23342, no fixed release) is a transitive
  dependency of `esptool` only; TORQVA signs and verifies with `cryptography`.

## Update 4 Dec 2026 (second pass): source-verified findings and what stays open

Verified in source by reading (the findings came from a read-only review and were each re-checked against the code before anything was changed). Nothing was run on the rig.

Corrected, with regression tests:
- **Path ids.** `analyze_session` (diagnostics, anomaly, prediction back-test) rejected only `/`, `\` and `..`. A Windows drive-relative id such as `D:x` replaces the base directory
  when joined, so it escaped the sessions folder (read-only analysis of a `readings.csv` found there). The three checks now use `validate_session_id`; the Edge AI
  `/evaluation/{version}` route had no allow-list and now has one.
- **Experiment build environment.** The environment name of the experiment project went into a `sh -c` command inside the isolated image and into a host path with only a length
  limit. It is now `[A-Za-z0-9_]{1,40}` for every project (before: only the TORQVA project was checked).
- **Manual device probe (`/device/connect-ip`, administrator).** `?`, `#` and `@` passed the host check, the port was not range-checked and a non-numeric port returned 500. The
  multicast and unspecified address refusal never took effect (it raised inside the `try` that caught it). All three are fixed.
- **Private keys at rest.** The CA, gateway and release-signing keys are now written owner-only (`0600`) on POSIX. On Windows the file keeps the per-user ACL of the secrets
  folder and chmod has no effect; the new test is skipped there, so it is **not verified on this machine**.
- **Wording.** `builder.py` claimed that nothing executes operator-supplied scripts. A registry library added by spec is third-party code that PlatformIO builds on the host (a
  library may carry its own build script); the text now says so. Adding a library is an administrator decision; pin an exact version.
- **Dev launcher.** `npm run dev` binds both servers to every interface (a documented default for the Wi-Fi bench) and signs the app in with an administrator dev token, while the
  `--sim` banner said 127.0.0.1. It now prints a warning naming the bind when it is not loopback. The default itself was not changed: set `TORQVA_BACKEND_BIND` and
  `TORQVA_FRONTEND_BIND` to `127.0.0.1` when no other machine needs access. **Open (owner decision).**

Open, not changed (reasons given):
- Request bodies are parsed before authentication and have no size cap on the JSON and multipart routes (FastAPI behaviour; fix is a middleware with per-path limits).
- `/device/link` does not refuse non-loopback peers; the TLS gateway assumes a loopback-only backend, which the default dev bind does not guarantee. A change here needs the
  Wi-Fi link tested on the board.
- The OTA download token appears in the backend access log (`?t=`; valid 30 minutes, 12 downloads); the gateway strips it from its own log.
- No throttling or audit of failed bearer/WebSocket authentication; `/docs` and `/openapi.json` are public; a few error responses include exception text.
- Firmware: the `wifi_cfg` / `wifi_stage` MAC does not cover the passphrase (`device.cpp`; the backend and `test_wifi` use the same canonical string). Covering it changes the
  wire format shared with deployed firmware, so it needs a versioned protocol change.
- The OTA and Wi-Fi-configuration state interactions listed in `docs/reports/engineering-excellence-v1/FINAL_REPORT.md` (register, risks R-1 to R-6) were read, not reproduced.

## Update 4 Dec 2026 (final closure pass): the open items above, resolved or restated with their actual status

Source- and test-verified in this repository; **none of it is verified on the rig** (no board was flashed, no serial port opened). Details and numbers: `docs/reports/engineering-excellence-v1/CLOSURE_REPORT.md`.

- **Administrator token exposure: resolved in the launcher and backend.** `dev.mjs` binds both servers to `127.0.0.1` unless `TORQVA_BACKEND_BIND` / `TORQVA_FRONTEND_BIND` say otherwise, and
  refuses the published development token on any non-loopback bind (a token of your own is required: `python -m torqva.access.auth`). The backend itself drops the published token's digest unless
  the launcher passes `TORQVA_ALLOW_PUBLIC_DEV_TOKEN=1` (loopback only); a drop is logged without any credential. A page served to the network is never given a token. The firewall script opens only the
  ESP32 TLS gateway (`:8443`) and removes the older app and API rules. Rotation: choose a new token and restart. Residual: a bare `vite` (`npm run dev:ui`) still defaults to all interfaces.
- **`/device/link`: peer restriction added.** Only loopback (where the TLS gateway connects from) or an address/CIDR in `TORQVA_DEVICE_LINK_PEERS` may open the link; others are closed with code 4403 and
  logged as `PEER_NOT_ALLOWED`. `X-Forwarded-For` is honoured only from a loopback peer (the gateway); from any other peer, listed or not, it is ignored. Device authentication (per-device-key handshake and session MACs) is unchanged and still decides which device
  may command.
- **Request bodies: bounded and authenticated first.** `torqva/api/request_guard.py` (innermost middleware) answers 401/503 before reading a body on every POST/PUT/PATCH/DELETE under `/api/torqva/`, and cuts a
  body off with 413 at a per-route cap (firmware image: OTA partition size + 1 MiB; dataset import: 26 MiB; firmware source files: 16 MiB; restores: 4 MiB; anything else: 2 MiB), by `Content-Length` and by
  counting streamed bytes. The role (403) is still decided by the route.
- **OTA token in the access log: redacted** (`?t=` is rewritten in `uvicorn.access`).
- **Wi-Fi configuration MAC: version 2 implemented; needs a firmware deployment.** The MAC now covers the passphrase in a length-prefixed canonical string (`wifi2|…`, `wstage2|…`, `"v":2`). Firmware
  advertises `"wm":2` in `ota_info`; it refuses a version 1 frame (`WIFI_MAC_V2_REQUIRED`) and never falls back. The backend refuses to send a passphrase to a device that does not advertise `wm` unless an
  administrator sets `TORQVA_ALLOW_LEGACY_WIFI_MAC=1` (logged at WARN on every use; registered in `COMPATIBILITY_REGISTER.md`). **The firmware currently on the rig predates this: coordinated network switching and
  the direct Wi-Fi update stop working against it until it is reflashed (or the opt-in is set).** `wifi_cfg` also now requires a stopped motor, like `wifi_stage` (its flash write held the main mutex and forced
  the outputs off mid-run).
- **Private keys: Windows ACLs.** `torqva/access/file_acl.py` writes each secret (CA, gateway and release-signing keys, device key store, vault key, the temporary Wi-Fi profile) into a file that was restricted
  with `icacls` (inheritance removed; only the current user and SYSTEM) before any secret byte was written, and reads the DACL back for verification. Verified on real NTFS ACLs of temporary files, with a
  negative control. **Not verified: access from a second Windows account** (this machine has no administrator rights to create one). Existing key files are not rewritten; `python -m torqva.access.file_acl --fix PATH`
  restricts them.
- **OTA base-URL race (firmware R-3): corrected** (the download copies `g_base` under the configuration lock). Compiled only.
- **Still open:** no throttling or audit of failed bearer/WebSocket authentication; `/docs` and `/openapi.json` are public; a few error responses include exception text; firmware R-4 (the Hall period ring is not
  cleared across a long stop) and R-5 (UART builds can block `loop()` while writing a telemetry line) were read and left unchanged because they sit on the speed-feedback and serial paths and need the rig.

## Update 23 Dec 2026: the items left open above

Source- and test-verified; nothing was run on the rig. Current description: `docs/security/SECURITY_ARCHITECTURE.md`.

- **Refused sign-ins are recorded** (bounded security log, visible to administrators in the software health report).
- **API description pages** are off unless `TORQVA_API_DOCS=1`.
- **No request throttling remains**, deliberately: tokens are 256-bit random values, so guessing is not practical, and nothing may delay an authorized STOP. Flooding is not covered.
- **Key files:** older key files on the development machine that another local group could read were restricted to the owner on 23 December 2026. Replacing those keys is still recommended.

- **Error responses:** the diagnostics, Edge AI and core routes changed in this pass remove local paths from the messages they return.
