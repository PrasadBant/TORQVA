# Releases, upgrades and rollback

Nothing is released automatically. The owner tags and publishes.

## Four version lines

| Version | Defined in | Changes when |
|---|---|---|
| **Application** | `version=` of the FastAPI app in `backend/main.py` (the only source; a release is tagged `v<version>`) | the backend or web app is released |
| Firmware | `TORQVA_FW_VERSION` in `firmware/src/drivers/config_pins.h`; a signed release has its own manifest | firmware is built for a board; never by an application release |
| Simulation engine | `ENGINE_VERSION` in `backend/torqva/simulation/sim.py` | simulated behaviour changes |
| AI and Edge AI models | the folder name and `metadata.json` under `backend/torqva/edge_ai/artifacts/`; the diagnostic engines carry their own `ENGINE_VERSION` | a model or engine is retrained or changed |

`frontend/package.json` has a `version` field that is not the application version and is not shown to users.

## Making a release

1. `python scripts/development/run_all_checks.py` passes, and CI is green on the commit.
2. Raise the application version in `backend/main.py` and describe the changes in `CHANGELOG.md`. Commit.
3. Build the release evidence from the clean tree, into a new folder outside the repository:

   ```text
   python scripts/release/build_release.py --out <folder>
   ```

   It writes `release.json` (versions, commit, build time, tool versions, base image digests, lock hashes), a CycloneDX bill of materials for the
   backend lock and one for the web app's runtime packages, a source archive of the commit, and `SHA256SUMS`. `--allow-dirty` is for trial runs; the
   result says `dirty_tree: true` and has no source archive. The build time follows `SOURCE_DATE_EPOCH` when it is set.
4. The owner creates the tag and, if wanted, attaches the folder to a release.

## Upgrade

1. Stop, and back up the data ([DOCKER.md](DOCKER.md); for a native install copy every folder listed in [BACKUP_AND_RECOVERY.md](BACKUP_AND_RECOVERY.md), including
   `backend/sessions`).
2. Note the current commit: `git rev-parse HEAD`.
3. Check out the new release.
4. Docker: `docker compose up --build -d`. Native: install the lock as in [INSTALLATION.md](INSTALLATION.md), then
   `npm ci` and `npm run build` in `frontend/`.
5. Check `/api/health`, sign in, and run a simulation.

## Rollback

1. Stop.
2. Check out the previous commit or tag and repeat step 4 above.
3. If the newer version changed stored data and the older one cannot read it, restore the backup from upgrade step 1.

An application rollback does not change the firmware on a board. Firmware installation and rollback are separate, deliberate steps in the Firmware
Manager (`docs/hardware/TORQVA_OTA_FIRMWARE_MANAGER.md`).
