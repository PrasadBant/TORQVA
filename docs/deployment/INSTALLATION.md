# Installation (native)

For running the rig or developing. A container for Simulation and analysis only: [DOCKER.md](DOCKER.md). Settings: [CONFIGURATION.md](CONFIGURATION.md).

## Prerequisites

Python 3.13, Node.js 24 with npm, Git. `uv` is convenient but optional. PlatformIO only for firmware work. Developed on Windows 11.

## Backend

From the repository root, the locked and hashed runtime set (what a deployment should use). Activate `.venv` between the two commands:

```text
uv venv .venv
uv pip install --require-hashes -r backend/requirements.lock
```

For development and tests instead: `python -m pip install -r backend/requirements.txt` in a virtual environment. Edge AI training additionally needs
`backend/requirements-edge-ai.txt`. This development route was not run as part of the check below.

## Web app

```text
cd frontend
npm ci
npm run build
```

The backend serves `frontend/dist` itself when it exists (another folder: `TORQVA_FRONTEND_DIST`). For development use `npm run dev:sim` (no device access) or
`npm run dev` (with the rig) as described in the [README](../../README.md).

## First start

```text
cd backend
python -m torqva.access.auth
```

Keep the token; put the printed config entry, inside `[ ]` with a name and role, into the environment variable `TORQVA_TOKENS`. Then:

```text
python -m uvicorn main:app --host 127.0.0.1 --port 8000 --no-proxy-headers --ws-max-size 65536
```

Check: `GET /api/health` answers 200; `GET /api/torqva/me` answers 401 without a token and 200 with `Authorization: Bearer <token>`. Without any configured
token the API answers 503. Sign in at `http://127.0.0.1:8000`. Stop with Ctrl+C: an open recording is finalized on shutdown.

Keep the backend on loopback. Access from another computer: [the exact steps](CONFIGURATION.md#using-torqva-from-another-computer).
Wi-Fi device setup: [WIFI_SETUP_GUIDE.md](../hardware/WIFI_SETUP_GUIDE.md). Data to back up: [BACKUP_AND_RECOVERY.md](BACKUP_AND_RECOVERY.md).

## Updating Python packages

Do not upgrade packages inside an environment that works. Build a new one from the lock, check it, then switch; the old one is the way back.

```text
uv venv .venv-new
uv pip install --python .venv-new --require-hashes -r backend/requirements.lock
```

Start the backend with the Python of `.venv-new` on another port and an empty `TORQVA_DATA_DIR`, check `/api/health`, sign in, and start and stop a simulation. To move to newer versions,
regenerate the lock first ([CI_CD.md](CI_CD.md)) and run the complete regression.

A computer that runs TORQVA with its system-wide Python keeps whatever versions that Python has. On 23 December 2026 the complete regression passed with fastapi 0.136.1, starlette 1.11.2,
anyio 4.16.0, idna 3.22, certifi 2026.11.20 and pygments 2.21.1. Prefer a virtual environment: other programs may need other versions.

## What was verified (23 December 2026)

| Check | Result |
|---|---|
| Fresh virtual environment with `uv` from `backend/requirements.lock` with hashes, empty cache | Installed; about 2 minutes on the development laptop |
| Backend from that environment on an empty data folder | Up in 16 s; health 200; 401 without a token; `/me` 200; a simulation started and stopped; clean shutdown |
| `npm ci` from a copy of `package.json` and the lock file | 306 packages, about 32 s |
| Web build into a scratch folder, served by the backend | Built in about 30 s; `GET /` 200 |
| Linux native installation | NOT VERIFIED. The container build and the CI jobs run on Linux; see [DOCKER.md](DOCKER.md) and [CI_CD.md](CI_CD.md) |
| macOS, ARM | NOT VERIFIED |
