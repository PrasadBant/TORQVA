# Backup and recovery

## What to back up

With the backend **stopped** (so that nothing is half written), copy all of these. There is no built-in whole-system backup.

| Folder | Holds |
|---|---|
| `backend/data` | Stores (incidents, investigations, recommendations, predictions, recovery, references, calibration, limits), device keys (**secret**), warehouse, synthetic datasets, firmware releases and board backups |
| `backend/sessions` and `sessions` | Recordings. Both are used |
| `backend/torqva/data` | Recording index and annotations |
| `<secrets>` | Keys and certificates: separately, owner-only. See [credentials](../security/CREDENTIALS_AND_ROTATION.md) |

With `TORQVA_DATA_DIR` set, all but `<secrets>` are below that one folder (recordings in `sessions/`). In Docker: the volume, see [DOCKER.md](DOCKER.md).
Keep backups outside the repository, restrict who can read them (they contain device keys), and write a checksum manifest (Git Bash):

```text
cd <backup folder> && find . -type f -print0 | xargs -0 sha256sum > ../<name>.SHA256SUMS
cd <backup folder> && sha256sum -c --quiet ../<name>.SHA256SUMS
```

`sha256sum -c` checks the listed files; it does not report extra ones. The **Hardware Manager** can also export calibration and wiring inspections
(`GET /hardware/backup`); a restore applies only what fits the connected hardware. It is not a backup of the data.

## Restore

Stop the backend, move the current folders aside (do not delete them), copy the backup into the same places, verify the manifest, start, and check
`GET /api/torqva/health/software` for store problems. To inspect a backup without touching anything, copy it to a new folder and start a backend with
`TORQVA_DATA_DIR` there (recordings in its `sessions/`, the index and annotations files directly in it) and `TORQVA_AUTOCONNECT=0`; that process is refused writes
to the real folders.

## When something is damaged

| Damage | What happens | What to do |
|---|---|---|
| A JSON store is damaged | Kept as `<name>.corrupt`, the store starts empty, shown in software health. A store that is locked is not overwritten | Repair or restore the file, restart |
| `device_config.json`, `hardware_calibration.json`, `device_keys.json` damaged | The original is kept before anything is written; a damaged key file yields no keys | Restore from backup; do not provision new keys over it |
| Recording without a stop, or with a cut-off line | Listed as incomplete; never used as dataset evidence | "Recover" in the recordings workspace (`POST /recording/sessions/{id}/recover`) writes a summary; the files are not changed |
| Recording changed after it was closed | Its checksums no longer match and it is excluded from datasets | Restore the session folder |
| Warehouse file missing or damaged | A step that would build from the file is refused and names it; otherwise the damage goes unnoticed until verified | See "Repairing the warehouse" below |
| Warehouse catalogue damaged | Every warehouse operation fails; the file is left as it is | Restore the `warehouse` folder, or move it aside and process again. Exported dataset versions exist only there: keep them in the backup |
| Backend killed during a job | Builds, flashes, evaluation and warehouse runs are marked interrupted or failed at the next start; committed warehouse sources are kept | Run the job again. A leftover `*.tmp` file in the data folder is an unfinished save |

Run `verify` after any restore or disk problem; an ordinary update checks only the files it builds from, and a query checks none.

### Repairing the warehouse

From `backend/`: `python -m torqva.warehouse --root <data> verify`. It names damaged files, not the recordings inside them.

* **A `bronze` (raw) file is listed:** if a backup of the `warehouse` folder passes `verify`, restore it. Otherwise the warehouse has to be built again:
  recordings share files, and reprocessing, forgetting a source, merging and dataset exports refuse to build from a damaged file, so the damage stays visible in
  `verify`. Stop the backend, rename `<data>/warehouse`, then run
  `python -m torqva.warehouse --root <data> update --recordings <recording folders> --synthetic <data>/sim_datasets` and `verify`. This needs the original
  recordings. Exported dataset versions stay as files in the renamed folder (`datasets/`), but the rebuilt warehouse does not list them: keep that folder.
* **Only `silver` or `gold` files are listed:** `python -m torqva.warehouse --root <data> reprocess --recordings <recording folders> --synthetic <data>/sim_datasets`,
  then `verify` again. If it fails, rename the folder and process again as above.

## Application rollback

Back up first, check out the previous version, reinstall, start ([RELEASE_PROCESS.md](RELEASE_PROCESS.md)). Firmware rollback is separate.

## What was verified (23 December 2026, on copies only)

* An existing backup of 3,454 files matched its checksum manifest (the device key file was not read).
* A partial copy of older data (stores from a 21 December backup, 25 recordings from each recording folder of a 22 December backup) was read by the current code:
  recordings, incidents, recovery history, annotation, recovery of a recording, a simulation; no store problems.
* The last commit before Phase 6 (`f311aab`) started on a similar partial copy of the current data, read the same, wrote an annotation and ran a simulation.
* Both copies left out the `diagnostics`, `firmware` and `firmware_backups` folders, logs and keys (a synthetic key file was used).
* Damage cases are covered by `backend/tests/test_torqva_p7_recovery_data.py` and the earlier store, recording, dataset, warehouse and build tests. Killed jobs are simulated in those tests; no real process was killed.
* NOT VERIFIED: a full-size restore into a running installation, a Docker volume restore as part of this check, recovery after power loss, and anything on the board.
