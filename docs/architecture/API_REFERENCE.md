# Wireless and Firmware Manager API reference

All paths below use the `/api/torqva` prefix. Website routes enforce bearer-token RBAC (`viewer` / `operator` / `admin`) audited by `test_torqva_feature_audit.py`. A command record being `SENT` means transport delivery occurred; only a device acknowledgement establishes execution.

| Method and path | Minimum role | Actual behavior |
|---|---|---|
| `GET /health/software` | Viewer | Health of the backend process only, never of the motor: uptime, request counts and latency, recent server errors, WebSocket clients and dropped events, background loops, simulation jobs and clock, model state, recorder queue, stores that could not be read or saved, memory and threads; for administrators also the security events under `security`. `state` is `OK` or `DEGRADED` with `reasons`; it blocks nothing. |
| `GET /device/status` | Viewer | Real bridge connection, transport, device handshake, session and telemetry validity. |
| `GET /device/history` | Viewer | Physical signal history with null gaps for unavailable readings. |
| `POST /device/connect` | Admin | Open a named USB serial port (`CONNECTING` until a real `status` frame arrives). |
| `POST /device/disconnect` | Admin | Disconnect the active bridge transport. |
| `POST /device/commands` | Operator (`STOP`: Viewer) | Validate the command in `control/manual.py` and send it as an authenticated HMAC command through `DeviceBridge`; the firmware validates it again and enforces the protections. See [CONTROL_ARCHITECTURE.md](CONTROL_ARCHITECTURE.md). |
| `GET /device/discover` | Viewer | Query mDNS (`_torqva._tcp.local` on `224.0.0.251:5353`) plus active bridge link status. |
| `POST /device/connect-ip` | Admin | Manual IP/port fallback probe with reachability & HTTP/TCP banner inspection. |
| `GET /device/wifi` | Viewer | Device-reported `net_info` (IP, SSID, RSSI, MAC, heap, uptime) and Wi-Fi WebSocket state. |
| `POST /device/wifi` | Admin | Update SSID/password/`https://` backend URL on the ESP32 over HMAC-signed `wifi_cfg` frame. |
| `POST /device/restart` | Admin | Send HMAC-signed `sys` `restart` command when motor drive is `IDLE`. |
| `GET /device/logs` | Viewer | Searchable/filterable wireless & serial log ring buffer (`log`, `ack`, system events). |
| `GET /device/logs/download` | Viewer | Download wireless/serial logs as `.txt` or `.jsonl`. |
| `GET /hardware/descriptor` | Viewer | The static half of the hardware inventory: component descriptions, GPIO configuration, detection methods, calibration kinds, the board, what discovery can and cannot do. Identical for every device; carries a content-hash `revision` as its `ETag` and answers `304` to a matching `If-None-Match`. |
| `GET /hardware/states` | Viewer | The dynamic half: a state per component with device-reported evidence, freshness, provenance and physical-verification status, plus counts, the device's own report and `descriptor_revision`. The page reads it again when a `hardware_change` event arrives on the WebSocket (and on a slow heartbeat); without the socket it polls. |
| `GET /hardware/pins`, `GET /hardware/pins/export?format=csv\|md\|json` | Viewer | The pin table parsed from `firmware/lib/torqva_core/drivers/pinmap.h`, with duplicate, shared-bus, reserved and strapping findings. Read-only. |
| `GET /hardware/events` | Viewer | Debounced hardware change history (optionally one component). |
| `POST /hardware/verification`, `DELETE /hardware/verification/{component}` | Admin | Record or withdraw an operator's physical wiring inspection. Not a firmware fact; it lapses when the pin map changes. |
| `GET /hardware/calibration` | Viewer | Per-channel host-side calibration state, history and the firmware constants a change would need. |
| `POST /hardware/calibration/{channel}/capture`, `.../preview` | Operator | Read a stable sample of the measured value; compute a correction from reference points without saving it. |
| `POST /hardware/calibration/{channel}/save`, `.../restore` | Admin | Save a validated correction as a host-side record (the measured value stays unmodified in telemetry), or restore an earlier record. |
| `GET /hardware/motor`, `GET /hardware/peripherals` | Viewer | Read-only motor configuration (rated, firmware, effective, validated) and peripheral state. |
| `GET /hardware/backup`, `POST /hardware/restore` | Admin | Export a configuration backup without secrets; check a backup for compatibility (`apply=false`) or apply the host-side parts (`apply=true`). |
| `GET /hardware/comms`, `GET /hardware/logs`, `GET /hardware/logs/export` | Viewer | Communication metrics (each names its source; unsupported is null), searchable redacted logs, and a redacted export. |
| `POST /hardware/check` | Viewer | The non-motion Hardware Check. Reads what the device already reports; sends no frame to the device. |
| `GET /hardware/recovery` | Viewer | The recovery plan for the current state. |
| `POST /hardware/recovery` | Admin | Recover the connection with the existing bridge machinery (reconnect, rediscover, retry authentication). Never flashes, never moves the motor. |
| `GET /device/ports/identified` | Admin | Serial ports with a likely-ESP32 hint from the USB descriptor, and whether the port is in use. A hint only; the handshake is the proof. |
| `POST /device/wifi-link/hold`, `POST /device/wifi-link/release` | Admin | End the Wi-Fi link and refuse the board's redials until released. |
| `GET /device/networks`, `POST /device/networks`, `DELETE /device/networks/{net_id}` | Admin | Saved Wi-Fi networks. Passwords are encrypted at rest and never returned. |
| `POST /device/networks/{net_id}/connect` | Admin | Start a staged, coordinated network switch: the board keeps its working network until the new one is verified, and this computer follows it and returns on failure. |
| `POST /provisioning/network-switch` | Admin | The same switch from an SSID and password; optional `adapter` names the Wi-Fi adapter of this computer, and an explicit `base_url` makes the change manual (this computer's Wi-Fi is left alone). |
| `GET /device/networks/laptop?ssid=&adapter=` | Admin | Read-only plan for this computer: the adapter, whether it will follow, why not, the notes and the adapters found. Nothing is changed. |
| `GET /firmware/status` | Viewer | The Firmware Manager's one status read: the device (identity, transport, OTA capability, source fingerprint), the update methods available now and the recommended one, signing state (never key material), PlatformIO and Docker availability, running jobs. |
| `GET /firmware/studio/{project}/tree`, `/file?path=`, `/revisions` | Viewer | The Code Editor workspace of `torqva` (the rig's real firmware tree plus the operator's overlay) or `experiment`: files with their state, revision, declared libraries and definitions, saved-revision log. |
| `PUT /firmware/studio/{project}/files` | Admin | Save changed files (text, or `null` to delete) as one new source revision. A stale `expect_revision` is refused with `409 STALE_REVISION`; sources that include absolute paths, `.incbin` or files outside the project are refused. |
| `POST /firmware/studio/{project}/reset` | Admin | Discard the overlay of one file (back to the repository's text). |
| `PUT /firmware/studio/{project}/config` | Admin | Libraries (`owner/name[@version]` registry specs) and `-D` definitions of the next build; the version, identity and protection definitions are refused. |
| `POST /firmware/builds` | Admin | Start a build (`{project, env, version}`): snapshot, compile, sign on the host, verify, store as an immutable release. The same source and environment reuse the existing release. |
| `POST /firmware/build-flash` | Admin | Build, then install on the connected board (`{env, method: auto\|ota\|usb, device_id}`). A failed build never installs an older artifact. |
| `POST /firmware/flash` | Admin | Install a stored release (`{release_id, method, device_id}`) by Wi-Fi OTA or USB; refused at once with the reasons when it cannot run, and a repeat request returns the running job. |
| `POST /firmware/restore` | Admin | Restore a release: the bootloader's slot rollback when the other slot is proven to hold it, otherwise a verified reinstall. |
| `GET /firmware/jobs`, `/jobs/{id}`, `/jobs/{id}/log` | Viewer | Persistent job records (stages, real transfer percentage, diagnostics, memory use, result) and the full build log. |
| `POST /firmware/jobs/{id}/cancel` | Admin | Cancel a build that has not reached the transfer. |
| `GET /firmware/history` | Viewer | One row per release with status (installed, previous, compiled, uploaded, failed, rolled back, verification pending), build and source facts, attempts and the restore plan. |
| `GET /firmware/releases`, `/releases/{rid}` | Viewer | Stored releases; one release with its checks, eligibility, methods and restore plan. |
| `POST /firmware/releases` | Admin | Upload a signed `.bin` (and its signature, text or file). Identical bytes return the stored release. |
| `GET /firmware/experiment/artifacts/{sha}` | Admin | Download an Experiment build (never a release, never flashed to the rig). |
| `GET /firmware/deployments`, `/deployments/{dep_id}` | Viewer | The OTA deployment state machine's records (device-reported stage, bytes, events). |
| `GET /firmware/assistant/status`, `POST /firmware/assistant/analyze` | Viewer / Admin | Advisory analysis of build output or source; it cannot edit, sign or deploy. |
| `GET /firmware/ota/{rid}/manifest?t=…` | Device token | Short-lived release manifest over HTTPS. |
| `GET /firmware/ota/{rid}/image?t=…` | Device token | Resumable image download over HTTPS supporting `Range: bytes=…` (`206 Partial Content`). |
| WebSocket `/device/link` | Device protocol | Outbound ESP32 TLS WebSocket carrying TORQVA frames. |
