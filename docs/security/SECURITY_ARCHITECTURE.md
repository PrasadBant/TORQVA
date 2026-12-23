# Security architecture

What the software does to keep other people out and to keep the operator's data intact. Threats and accepted risks: [THREAT_MODEL.md](THREAT_MODEL.md).
Secrets: [CREDENTIALS_AND_ROTATION.md](CREDENTIALS_AND_ROTATION.md). Deployment settings: [CONFIGURATION.md](../deployment/CONFIGURATION.md).

**Two separate things.** Authorization decides who may send a command. Equipment protection decides what the drive may do. Nothing on this page protects the
motor, and nothing here is a safety certification. What the firmware does and does not evaluate is in [OPERATING_LIMITS.md](../architecture/OPERATING_LIMITS.md).

## Sign-in and roles

* Bearer tokens. The configuration (`TORQVA_TOKENS`) holds only SHA-256 digests; comparison is constant time (`backend/torqva/access/auth.py`).
* With no tokens configured the API answers 503 and does nothing. An unknown or expired token is 401; a role that is too low is 403.
* Roles: viewer (read, and STOP), operator (adds motion commands), admin (adds device, firmware, network and audit). Route list: [API_REFERENCE.md](../architecture/API_REFERENCE.md).
* There is no request throttling: a token is 256 random bits, so guessing is not a practical attack; flooding is not covered.
* An entry may carry `expires` (a malformed value disables the whole API). An expired token can send nothing, STOP included, and its open WebSocket is closed. Without it a token does not expire.
* The development token in the launcher is public. The backend refuses it unless the launcher states that every listener is loopback only (`access/hardening.py`).
* The telemetry WebSocket is read only and signs in with its first message. At most 64 sockets may wait to sign in and 128 may be signed in (close code 4429). Start uvicorn with `--ws-max-size 65536`. Commands, STOP included, are HTTP.

## The web edge (`access/web_guard.py`, `api/request_guard.py`, `main.py`)

* Only loopback `Host` names are answered (421 otherwise) unless `TORQVA_ALLOWED_HOSTS` lists more. This closes DNS rebinding.
* CORS is an explicit list of origins (default: the local development server). A wildcard is ignored. No cross-origin credentials.
* Browser headers: `nosniff`, frame denial, no referrer, a permissions policy, a Content-Security-Policy on HTML, `no-store` on API answers. No HSTS: the backend speaks plain HTTP.
* A request body is read only after the token is checked, and is bounded per route (413).
* API description pages (`/docs`, `/redoc`, `/openapi.json`) are off unless `TORQVA_API_DOCS=1`. The development launcher turns them on for a loopback-only backend.
* Refusals are recorded in a bounded security log with rate-limited lines (`access/security_log.py`); administrators see it in `GET /api/torqva/health/software`.

## Data access

* **SQL** (`warehouse/analytics.py`): one parsed `SELECT` over named tables; DuckDB with external access off, only the live Parquet files allowed and configuration locked;
  limits on rows, bytes, time, memory and parallel queries, each query in its own memory-capped process without the backend's settings. Raw tables are not offered (they hold tag ids and names). See [DATA_PLATFORM.md](../architecture/DATA_PLATFORM.md).
* **Files**: session, firmware-source and release names are validated; refused paths are logged. The code editor can change only `src/`, `include/` and `lib/`;
  `platformio.ini` and the build scripts come from the repository, because a build runs on the host. Credentials are removed from the build process environment.
  ZIP imports are read with bounded sizes, text cells in imported and exported CSV cannot start a spreadsheet formula, and device logs are redacted before viewers see them.
* **Secrets at rest**: written into an empty file that is already restricted to the owner and SYSTEM (POSIX 0600), then read back (`access/file_acl.py`).
  They are not encrypted at rest, except saved Wi-Fi passwords and a signing key made with `sign_firmware.py keygen`.
* **Real data**: tests and isolated instances (`TORQVA_DATA_DIR` elsewhere) are refused writes below the real folders (`write_guard.py`); on Windows the test sandbox
  (`scripts/testing/sandbox.py`) makes the operating system refuse them. See [TESTING_WORKFLOWS.md](../testing/TESTING_WORKFLOWS.md).

## The device link

* The board dials out to a TLS gateway that forwards only the device WebSocket and the two firmware download routes. The board verifies the gateway against the CA in its NVS.
* The backend accepts the device link only from the loopback gateway (or hosts in `TORQVA_DEVICE_LINK_PEERS`). Board and backend prove possession of a per-device key.
* **The firmware does not require that proof for motion commands.** START, STOP and speed or PWM frames are accepted from whatever reaches its command input
  (`firmware/lib/torqva_core/shared/device.cpp`, "Fully direct mode"). Configuration, OTA, Wi-Fi and capture requests still require the authenticated session.
  The backend signs motion frames when a session is active, but the board does not check the signature. Protection of motion commands therefore rests on the API
  sign-in, the USB port and the gateway's TLS. Recorded in [OPERATING_LIMITS.md](../architecture/OPERATING_LIMITS.md); changing it is a firmware decision.
* STOP needs no session and is never queued behind motion commands: [CONTROL_ARCHITECTURE.md](../architecture/CONTROL_ARCHITECTURE.md).

## Firmware updates

Releases are ECDSA P-256 signed over version, size, SHA-256 and target. Backend and board both verify, a downgrade is refused unless asked for, and a new image
must pass a self-test or the board returns to the previous one. There is no Secure Boot and no flash encryption: USB access can write any image.

## Records

The command records and the audit log are held **in memory** and are lost when the backend stops (`backend/main.py` creates the service without a database path).
Recordings, stores and the server log are on disk. Do not rely on the audit log as durable evidence.

## Dependencies and containers

Locked, hashed Python packages and pinned images and actions: [CI_CD.md](../deployment/CI_CD.md). The container and its limits: [DOCKER.md](../deployment/DOCKER.md).
