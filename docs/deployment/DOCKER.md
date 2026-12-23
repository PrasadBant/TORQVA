# TORQVA in Docker

One container with the backend and the built web app, for **Simulation and analysis on this computer**. It is not a way to run the motor rig: no serial
device is mapped, it never auto-connects, the device link is off, and it holds no firmware build tools. Running the rig stays the native setup in the
repository README.

## First start

From the repository root, with Docker running:

```text
docker compose run --rm torqva python -m torqva.access.auth
```

It prints a token (keep it: it is shown once and is what you sign in with) and a config entry that holds only the token's SHA-256. Put the entry, inside
`[ ]` and with a real name and role (`viewer`, `operator` or `admin`), into a file named `.env` next to `compose.yaml` (git ignores it):

```text
TORQVA_TOKENS='[{"sha256":"<from the command>","user":"alice","role":"admin"}]'
```

Then:

```text
docker compose up --build -d
```

and open `http://127.0.0.1:8080`. Set `TORQVA_PORT` in `.env` to use another port. An optional `"expires"` in an entry is described in
`backend/torqva/access/auth.py`.

There is no default token. With no token, malformed JSON, the development token published in this repository, or a data folder it cannot write, the
container exits with a message that says which of these it is (`docker compose logs`). Because of `restart: unless-stopped` it then retries until you
stop it with `docker compose down`.

### Token list as a secret file

Instead of the environment variable, leave `TORQVA_TOKENS` unset and give the JSON list as a file:

```text
TORQVA_TOKENS_JSON=<path to the file> docker compose -f compose.yaml -f docker/app/compose.token-file.yaml up -d
```

The file keeps its host permissions inside the container; on Linux it must be readable by uid 10001.

## What the container is allowed to do

| Setting | Value |
|---|---|
| Published address | `127.0.0.1` only. The connection is plain HTTP: do not publish it on a network |
| User | uid 10001, no login shell; all capabilities dropped; `no-new-privileges` |
| File system | read-only; writable are the `data` volume (`/data`) and a memory-backed `/tmp` |
| Limits | 3 GB memory, 512 processes and threads; a user SQL query runs in a child process with its own 1 GB limit |
| Not present | serial devices, Docker socket, repository mounts, compilers, pip, npm, git, `backend/data`, recordings, keys, tests |

To reach it by another host name (for example behind a TLS proxy you run yourself) list the name in `TORQVA_ALLOWED_HOSTS`; other names are answered
with 421. `TORQVA_API_DOCS=1` serves the API description pages, which are off by default.

## Features that report themselves unavailable in the container

- **Physical mode:** no device is connected, so device commands are rejected with "DEVICE NOT CONNECTED" and live readings are absent.
- **Copilot model answers:** no local Ollama is reachable; the deterministic answers remain.
- **Edge AI training and export:** torch, onnx, onnxruntime, scipy and scikit-learn (`backend/requirements-edge-ai.txt`) are not installed. The model
  registry and the stored model descriptions are readable.
- **Firmware build:** PlatformIO is not installed.
- **Memory figures** in benchmarks (psutil is not installed).

## Data: backup, restore, removal

The volume is `torqva_data`. `docker compose down` keeps it; `docker compose down -v` **deletes it**. What is in it, and what else to keep: [BACKUP_AND_RECOVERY.md](BACKUP_AND_RECOVERY.md).

Backup (stop first, so that no recording is half written). Name a folder **outside the repository** that does not exist yet: it receives recordings
and anything under `/data/secrets`.

```text
docker compose stop
docker compose cp torqva:/data <new backup folder outside the repository>
docker compose start
```

Restore into a new, empty volume, so that nothing written by a newer version stays behind. `down -v` deletes the current volume: check the backup first.
The third command also resets ownership and permissions, which a copy through the host does not keep.

```text
docker compose down -v
docker compose create
docker run --rm --network none --user 0 --entrypoint sh -v torqva_data:/data -v <absolute path of the backup folder>:/backup:ro torqva-app:local -c "cp -a /backup/. /data/ && chown -R 10001:10001 /data && chmod -R u=rwX,go= /data"
docker compose up -d
```

## Upgrade and rollback

See [RELEASE_PROCESS.md](RELEASE_PROCESS.md).

## Changing the image

`docker/app/Dockerfile` pins both base images by digest and installs Python packages from `backend/requirements.lock` with hashes. The build context is
an allowlist (`.dockerignore`): a new folder the backend must read needs a line there and a `COPY` in the Dockerfile.

## Measured

On the development laptop (Windows 11, Docker Desktop, 23 Dec 2026), two runs: image 170 MB compressed, about 700 MB unpacked; first build about
5 minutes; first start with an empty volume to a healthy `/api/health` 3 to 6 s; start of a stopped container 3 to 4 s; simulation models ready 20 to 26 s after
the first warm request. Not measured: Linux hosts, macOS, ARM, peak memory during the model fit.
