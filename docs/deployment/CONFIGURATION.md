# Configuration

Environment variables read by the backend, the launcher and the container. Set them before starting; a change needs a restart. Secrets:
[CREDENTIALS_AND_ROTATION.md](../security/CREDENTIALS_AND_ROTATION.md).

## Access and web

| Variable | Default | Meaning |
|---|---|---|
| `TORQVA_TOKENS` | none (API answers 503) | JSON list of `{sha256, user, role}`, optionally `expires` (ISO 8601 UTC or unix seconds). A malformed value disables the API. An expired token cannot send STOP either |
| `TORQVA_ALLOWED_HOSTS` | loopback names only | Extra host names or addresses the backend answers to, comma separated, no wildcard. Any other name gets 421 for every request, STOP included |
| `TORQVA_CORS_ORIGINS` | `http://localhost:5173,http://127.0.0.1:5173` | Allowed browser origins; `*` is ignored |
| `TORQVA_API_DOCS` | off | `1` serves `/docs`, `/redoc`, `/openapi.json` |
| `TORQVA_FRONTEND_DIST` | `frontend/dist` | Built web app to serve |
| `TORQVA_FRONTEND_PUBLIC_URL` | `http://localhost:5173/` | Where `/` redirects when no built app is served |
| `TORQVA_ALLOW_PUBLIC_DEV_TOKEN` | off | Set only by the development launcher for loopback listeners. Never set it in a deployment |

## Data

| Variable | Default | Meaning |
|---|---|---|
| `TORQVA_DATA_DIR` | `backend/data` | Data root. Elsewhere: the real folders are write protected in that process |
| `TORQVA_SESSIONS_DIR` | `./sessions` of the working directory; `<data root>/sessions` with `TORQVA_DATA_DIR` | Recordings |
| `TORQVA_WAREHOUSE_DIR`, `TORQVA_SIM_DATASETS_DIR`, `TORQVA_SIM_MODEL_CACHE`, `TORQVA_FIRMWARE_DIR` | below the data root | Data platform, synthetic datasets, model cache, release library |
| `TORQVA_DEVICE_KEYS_FILE`, `TORQVA_DEVICE_CONFIG_FILE`, `TORQVA_CALIBRATION_FILE`, `TORQVA_NETWORKS_FILE`, `TORQVA_HARDWARE_FILE`, `TORQVA_INCIDENTS_FILE`, `TORQVA_INVESTIGATIONS_FILE`, `TORQVA_REFERENCES_FILE`, `TORQVA_INTERVENTIONS_FILE`, `TORQVA_PREDICTIONS_FILE`, `TORQVA_RECOVERY_FILE`, `TORQVA_CONTINUOUS_FILE`, `TORQVA_BENCHMARK_FILE`, `TORQVA_PROVISIONING_HISTORY`, `TORQVA_LAN_ADAPTER_FILE` | below the data root | One store file each |
| `TORQVA_SECRETS_DIR` | `%LOCALAPPDATA%\Torqva\secrets` | CA, gateway and signing keys, network vault key |

## Device

| Variable | Default | Meaning |
|---|---|---|
| `TORQVA_AUTOCONNECT` | `1` | `0` disables USB auto-connect |
| `TORQVA_DEVICE_PORT` | automatic | Pin one serial port |
| `TORQVA_DEVICE_LINK` | `0` | `1` accepts the board's Wi-Fi link |
| `TORQVA_DEVICE_LINK_PEERS` | loopback only | Hosts other than the local gateway that may carry the device link |
| `TORQVA_EXPECTED_DEVICE_ID` | any | Device id the bridge expects |
| `TORQVA_GATEWAY_PORT` | `8443` | Port of the device-facing TLS gateway |
| `TORQVA_LAN_HOST`, `TORQVA_LAN_ADAPTER` | saved adapter, else default route | Address the board dials |
| `TORQVA_LINK_LOG` | none | File for device link events |
| `TORQVA_ALLOW_LEGACY_WIFI_MAC` | off | `1` allows sending Wi-Fi credentials in the old message format to old firmware |

## Firmware releases

| Variable | Default | Meaning |
|---|---|---|
| `TORQVA_OTA_PUBLIC_KEY` | none | Release public key the backend verifies with |
| `TORQVA_OTA_SIGNING_KEY`, `TORQVA_OTA_SIGNING_PASSPHRASE`, `TORQVA_OTA_SIGNING_PASSPHRASE_FILE` | none | Signing of images built in the app |
| `TORQVA_OTA_PUBLIC_BASE_URL` | resolved from the gateway | Override of the device-facing HTTPS address |
| `TORQVA_OTA_MAX_BYTES` | 3264 KiB | Largest image accepted |
| `TORQVA_BUILD_TIMEOUT_S` | `900` | Build watchdog |
| `TORQVA_PIO_IMAGE` | `torqva-pio:latest` | Toolchain image for experiment builds |
| `TORQVA_TLS_CERT`, `TORQVA_TLS_KEY` | from the secrets folder | Used by the launcher for the gateway |

## Optional services

| Variable | Default | Meaning |
|---|---|---|
| `TORQVA_COPILOT` | `1` | `0` turns the local model off |
| `TORQVA_OLLAMA_URL`, `TORQVA_COPILOT_MODEL` | `http://127.0.0.1:11434`, built-in default | Local model server |
| `TORQVA_AI_BASE_URL`, `TORQVA_AI_MODEL`, `TORQVA_AI_API_KEY`, `TORQVA_AI_TIMEOUT_S` | off, timeout 45 | External code assistant; source is sent only after consent |
| `TORQVA_SIM_FIT_PROCESSES` | automatic | Processes for simulation model fitting |
| `TORQVA_C2_VARIANT` | `noise_aware` | Simulation predictor variant |

## Development launcher and Vite

`TORQVA_DEV_TOKEN`, `TORQVA_BACKEND_BIND`, `TORQVA_FRONTEND_BIND` (both loopback by default), `TORQVA_VITE_PROXY_TARGET`, `PYTHON`.

## Using TORQVA from another computer

By default only this computer reaches TORQVA. Two routes; both need a token of your own (`python -m torqva.access.auth` from `backend/`) and serve plain HTTP, so anyone who can listen on
the network can read the token: use a trusted network only, or put a TLS front end before it. The operating system's firewall must allow the port. `<address>` is this computer's address
on that network, for example `192.168.1.50`. Examples are for PowerShell. Tokens, roles, START and STOP work exactly as they do locally.

**A. Development servers** (the page on port 5173; the backend stays on loopback). From `frontend/`:

```text
$env:TORQVA_DEV_TOKEN = "<your token>"
$env:TORQVA_FRONTEND_BIND = "0.0.0.0"
$env:TORQVA_CORS_ORIGINS = "http://localhost:5173,http://127.0.0.1:5173,http://<address>:5173"
npm run dev:sim
```

Open `http://<address>:5173` on the other computer and sign in. Use the address, not a computer name: the web server refuses names it does not know. Without the third line pages and
commands work, but the live connection is refused. The backend receives these requests from the web server as local ones, so `TORQVA_ALLOWED_HOSTS` is not needed here.

**B. The built app from the backend** (port 8000). After `npm run build`, from `backend/`:

```text
$env:TORQVA_TOKENS = '[<the entry printed with the token>]'
$env:TORQVA_ALLOWED_HOSTS = "<address>"
python -m uvicorn main:app --host 0.0.0.0 --port 8000 --no-proxy-headers --ws-max-size 65536
```

Open `http://<address>:8000`. A name or address that is not listed is answered with 421 for every request, **STOP included**. Test STOP from the other computer before you rely on it.

Checked on 23 December 2026 with a simulated board and with the real servers on loopback, using the `Host` and `Origin` headers another computer would send: local, listed, unlisted and
foreign names, sign-in, roles, START, STOP and the live connection. A second physical computer and a firewall were not part of the check.

## Container

`TORQVA_TOKENS` or `TORQVA_TOKENS_FILE`, `TORQVA_TOKENS_JSON`, `TORQVA_PORT`: see [DOCKER.md](DOCKER.md). The container fixes the data, sessions and secrets folders and disables device access.

Variables used only by tests, research scripts and firmware build definitions are not listed.
