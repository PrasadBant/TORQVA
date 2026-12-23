# Data platform

How recordings, synthetic datasets and evaluation results become checked, queryable and versioned data. Code: `backend/torqva/warehouse/`, routes in
`backend/torqva/api/warehouse_routes.py`, page **Data Engineering** (`frontend/src/pages/data/`). Results and measurements: `docs/reports/data-engineering-v1/REPORT.md`.

The platform **reads** what TORQVA already records and writes only its own folder. It has no path to the motor, a serial port, a model or a calibration, and it never changes a recording.

## Flow

```text
 device or simulator -> SessionRecorder -> sessions/<id>/ readings.csv, events.csv, edge.csv, session.json      (unchanged, stays the original)
 recording import (existing route)      -^        |
 simulation dataset job -> simulation_datasets/   |   labels, splits, manifest                                  (unchanged)
 AI evaluation -> benchmark_runs.json             |                                                             (unchanged)
                                                  v
   closed files: batch run        recording in progress: live feed (opt-in)
                          \        /
   BRONZE  the text of every line, with source, line number and arrival time
      |    one validation, for batch and live
   SILVER  typed, one unit per signal, UTC and elapsed time, flags;  rejected rows with their reason
      |
   GOLD    session_summary, telemetry_windows, speed_bands, event_summary
      |
      +--> read-only SQL (API, page, command line)
      +--> dataset versions: data, labels, manifest
```

Everything is stored below `backend/data/warehouse/` (`TORQVA_WAREHOUSE_DIR` moves it; git ignores it):
`bronze|silver|gold/<table>/mode=<MODE>/month=<YYYY-MM>/*.parquet`, `catalog.db` (SQLite), `datasets/<name>/v<N>/`, `tmp/`.
Nothing exists there until an operator starts the first run, and no thread or connection stays open when nothing runs.

## What existed, and what was missing

| Area | Before | Now |
|---|---|---|
| Ingestion of live data, buffering, recording | Complete: the bridge, the store and `SessionRecorder` | Reused. The recorder's file is the buffer of the live feed |
| Import of a recording | Complete: checked ZIP import | Reused. An imported recording is a source like any other |
| Origin and contamination of a recording | Complete: `classify_session` | Reused. Its class, reason and qualification are carried to every table |
| Synthetic datasets with truth and splits | Complete: `simulation/datasets.py` | Reused as sources |
| Model features | Complete: `feature_contract` | Reused. No second definition |
| Jobs with progress and cancel | Complete: `simulation/jobs.py` | Reused, one more job family |
| Typed data across recordings, one schema for the six header variants | Missing: every reader parsed CSV itself | `warehouse/schema.py` |
| Rejected rows with a reason, quality per source | Partial: per-frame validity flags | `warehouse/transforms.py` |
| Queries across recordings | Missing | DuckDB over Parquet |
| Incremental processing, run history, lineage | Missing | `warehouse/pipeline.py`, `catalog.py` |
| Versions of datasets made from recordings | Missing | `warehouse/datasets.py` |

## Technology decisions

| Choice | Reason |
|---|---|
| **Parquet**, zstd | Typed, compressed, column-wise. Immutable files make a commit and a lineage simple |
| **DuckDB** in memory, over the Parquet files | SQL with windows and joins inside the process. No server, no database file, no second copy |
| **SQLite** for the catalogue | Already used here, transactional. The list of live files is the commit point |
| **PyArrow** | Reads and writes the Parquet files in bounded batches |
| FastAPI, the job manager, React | Existing |

Rejected: Kafka, Spark, Airflow, Kubernetes, Redis and any database server (one computer, one writer, about 200 MB of recordings); a persistent DuckDB file (a second truth and a second
lock beside the Parquet files); Delta or Iceberg (the catalogue does the little that is needed); pandas or Polars for the transformations (SQL covers them); a second telemetry queue (the
recorder's file already survives a crash). Add one only when a measurement shows that this design is the limit.

## Ingestion contracts

| Source | Id | Ready when |
|---|---|---|
| Recording, own or imported | `rec:<folder>` | it is closed; the running one only through the live feed |
| Synthetic dataset | `sim:<dataset id>` | its manifest and checksums match |
| Evaluation run | `eval:<run id>` | it is in `benchmark_runs.json` |

* **Identity** is the content: SHA-256 of the files, and for a recording the version of the audit rules, so that a new verdict reaches the tables. The same content is skipped; changed content replaces the earlier rows of that source in one transaction.
* **Guarantee.** Reading is at-least-once. A commit is atomic and a source is replaced as a whole, so the tables hold each accepted row once. This is a property of the tables of one
  warehouse with one writer (`writer.lock`), not a general exactly-once claim.
* **Order.** Rows are sorted by time inside their session. A row that arrives late is kept and flagged `out_of_order`.
* **Live feed.** Off until an operator switches it on. It looks every 2 s, takes complete lines, at most 1 MB at a time, and commits them together with the file position. A slow feed falls behind
  in the file; it cannot slow the recorder, telemetry or a command. Validated rows follow at most every 30 s or 20 times the cost of the refresh, whichever is longer, and are marked `PROVISIONAL`.
  When the recording closes it is ingested once more from the closed files, so the final rows do not depend on how the stream was cut. A provisional physical recording is hidden from analysis.
* **Schema.** A column is recognised by its base name and its unit by the header. A known unit is converted, an unknown unit stops that source. A new column stays in Bronze and is listed as
  unmapped. A signal that a recording never had is NULL, never zero. Two columns for one signal stop the source.
* **Not possible:** rows of the live simulator are recorded at the recorder's rate; the platform cannot restore samples that were never recorded.

## Data model

```mermaid
erDiagram
  sources ||--o{ telemetry : "source_id"
  sources ||--o{ events : "source_id"
  sources ||--o{ edge_results : "source_id"
  sources ||--o{ rejected_rows : "source_id"
  sources ||--o{ model_metrics : "source_id"
  sources ||--o{ scenarios : "source_id (synthetic)"
  scenarios ||--o{ telemetry : "source_id, experiment_id"
  telemetry ||--o| fault_labels : "source_id, row_no (synthetic)"
  telemetry }o--|| session_summary : "source_id, experiment_id"
  telemetry }o--|| telemetry_windows : "+ window_no (10 s)"
  telemetry }o--|| speed_bands : "+ band_from_rpm (250 rpm)"
  events }o--|| event_summary : "source_id, event_type"
  sources ||--o{ state : "layer: input, version, run"
  runs ||--o{ files : "run_id"
  files }o--o{ sources : "file_sources"
  sources ||--o| quality : "source_id"
  runs ||--o{ dataset_versions : "run_id"
```

`sources`, `state`, `runs`, `run_errors`, `files`, `file_sources`, `quality` and `datasets` are in the catalogue; the others are Parquet. In SQL, `sources` appears as `sessions`.

| Column group of `telemetry` | Meaning |
|---|---|
| `source_id`, `row_no` | Key. `row_no` is the line below the header of the original file |
| `experiment_id` | Synthetic data only, otherwise NULL |
| `event_time` (UTC), `elapsed_s`, `ingested_at` | When it was measured, seconds since the session began, when the platform took it. `event_time` is NULL where the source has only a relative time |
| `mode`, `source_kind` | PHYSICAL or SIMULATION; never derived from the values |
| `origin_class`, `qualification`, `excluded` | The verdict of the existing audit on the recording |
| 31 signals | One name and one unit each. The kind (`measured`, `commanded`, `derived`, `estimated`), the sensor and the sensor's limits are in the table `signals` |
| `quality`, `flags` | GOOD, PARTIAL or SUSPECT, and why |
| `schema_version`, `run_id` | The definition and the run that made the row |

## Quality rules

1. **A fault is data.** A high temperature, a stall or strong vibration is kept and not flagged. Only a value that the sensor cannot report is left empty (`unusable value`).
2. **A row is rejected only** when it is `MALFORMED` (wrong number of cells), has a `MISSING_TIME` or `INVALID_TIME`, repeats another row exactly (`DUPLICATE`), or is on a
   `FOREIGN_CLOCK` (rows of a simulator inside a physical recording; or any row in Unix time in a simulation, as the simulator stamps seconds since its start). An event without a type is `MISSING_TYPE`. The reason and line number are in `rejected_rows`; the line stays in Bronze.
3. **Flags**: `out_of_order`, `time_collision`, `gap_before` (more than 5 usual intervals and more than 2 s), a frozen value (a noisy sensor that repeats for 30 s), a value the device marked
   invalid, power that does not match voltage and current. A gap or a value marked invalid by the device does not make a row SUSPECT.
4. **A source** gets eight dimensions: completeness, validity, uniqueness, consistency, timeliness, ordering, conformity, source integrity. The score is the lowest one, not an average.
   A dimension that cannot be judged is `null`. Foreign rows or a wrong checksum mean FAIL; from 0.95 it is PASS, otherwise WARN.
5. **Quality is not permission.** Contaminated and development recordings stay hidden from analysis by default, whatever their score. This includes seven Simulation recordings that hold rows of
   an unknown source ([report](../reports/data-engineering-v1/REPORT.md#simulation-recordings-with-rows-of-another-source)); the audit names them `UNKNOWN`, with a reason that begins with "contaminated".
6. Energy and running time never bridge a gap.

## Transformations

A run finds what is new or changed, then builds Bronze, Silver and Gold in groups of at most 32 MB of source or 60 sources. Each group is one commit. `state` holds the input and the
version of each layer. The version of Silver and Gold is a hash of their SQL, so a changed rule reprocesses exactly what depends on it, from Bronze, without reading the source again.

| Situation | What happens |
|---|---|
| Nothing new | Every source is skipped |
| Cancelled | Committed groups stay, the next run continues |
| The process dies | The unfinished group is not visible. The next run marks the old run `INTERRUPTED`, removes the unlisted files and continues |
| One source cannot be read | It is recorded in `run_errors`, the others continue, the run is `PARTIAL` |
| A second writer | Refused at once; reading continues |
| A source disappears | Its rows stay, and `backlog.gone` counts it. Only an administrator's "forget" removes them |
| Small files | Merged per partition after a run; replaced files are deleted after a grace time |

Aggregation uses one thread on purpose: with several, floating-point sums differ in the last digits between two builds.

## SQL

```sql
-- Vibration against the previous session of the same mode (window function)
SELECT source_id, started_at, vib_rms_mean_running_g,
       vib_rms_mean_running_g - lag(vib_rms_mean_running_g) OVER (PARTITION BY mode ORDER BY started_at) AS change_g
FROM session_summary WHERE running_s > 30 ORDER BY started_at;

-- Current of healthy and faulty synthetic experiments (join, CTE)
WITH c AS (SELECT source_id, experiment_id, class FROM scenarios)
SELECT c.class, count(*) AS experiments, avg(s.current_mean_a) AS current_a
FROM session_summary s JOIN c USING (source_id, experiment_id) GROUP BY ALL ORDER BY ALL;

-- One hour of a day (time filter)
SELECT source_id, avg(rpm) AS rpm, max(housing_c) AS housing_c FROM telemetry
WHERE event_time >= TIMESTAMP '2026-12-05 17:00:00' AND event_time < TIMESTAMP '2026-12-05 18:00:00' GROUP BY source_id;
```

The page has twelve more. What a query may do: one `SELECT` over the tables listed on the page. The parsed statement is checked first; DuckDB then runs with external
access off, only the live Parquet files allowed and its configuration locked. That second barrier still allows writing to an allowed file, so the parse check is what keeps
a query read only. Each query runs in a **separate process** (`warehouse/query_worker.py`) with a 1 GB memory cap, below normal priority, without `TORQVA_` or
credential-like environment variables, and is killed when it misses the time limit. Limits: 512 MB DuckDB memory, 2 threads, 2 queries at a time, 20 s, 5,000 rows, 8 MiB.
Bronze is not offered, because raw event text holds RFID tag ids and names.

| Role | May |
|---|---|
| viewer | read, query, download dataset versions |
| operator | start and cancel runs, switch the live feed, build a dataset version |
| admin | remove a source from the tables ("forget"); the recording itself stays |

## Dataset versions

`telemetry` (validated rows), `features` (through the existing feature contract, only for 1 Hz data, because the contract counts rows as seconds; other rates are refused, not resampled) and
`sessions`. Physical and simulated sources are never mixed in one dataset, and excluded sources are refused.

* A version never changes. The same specification and content return the existing version.
* `manifest.json` holds the sources with their checksums, the versions of the transformations, the split, the columns with units, and checksums of the files.
* The content hash covers the values in a fixed order, not run ids, times or file bytes.
* The split assigns **whole recordings or experiments**. With few of them, `val` or `test` can be empty; the manifest shows it. A dataset with its own split keeps it.
* Labels are a separate file and never a feature column. The frozen benchmark and held-out sets are not read or written here.

## Lineage

`dataset version -> run -> Gold and Silver files -> Bronze files -> source files`, each with a SHA-256, a run and a version. For one row, `source_id` and `row_no` give the line in the original file.
Open a source on the page, `GET /api/torqva/warehouse/sources/{id}/lineage`, or `lineage` on the command line. Steps whose information does not exist (an old recording without
provenance, for example) are listed under "not available", never filled in.

## Isolation and recovery

* The tests and measurement scripts use their own folder and copies. `backend/torqva/write_guard.py` refuses Python writes below the real data folders; it cannot see DuckDB or PyArrow, so the warehouse
  asks it before each write, and `scripts/testing/sandbox.py` makes Windows refuse every write, whatever program makes it (`docs/testing/TESTING_WORKFLOWS.md`).
* Pipeline health is shown on the Data Engineering page only. It says nothing about the motor.
* `verify` compares every live file with its checksum. A damaged or lost warehouse is rebuilt: move the folder away and run `update`; the originals are the source of truth. Dataset versions are the exception:
  they are in `datasets/`, so keep that folder. A rebuilt version has the same content hash if the sources and the transformation versions are the same.

## Commands

Run from `backend/`. There is no default folder on purpose; the tables go to `D/warehouse`, synthetic datasets to `D/synthetic`.

```text
set D=%TEMP%\torqva-data                                                         (PowerShell: $D = "$env:TEMP\torqva-data"; Git Bash: D=$TEMP/torqva-data)
python -m torqva.warehouse --root %D% generate --experiments 12 --seconds 120    a synthetic dataset
python -m torqva.warehouse --root %D% update                                     ingest, validate, summarise; add --recordings FOLDER for copies of recordings
python -m torqva.warehouse --root %D% tables                                     tables, rows, columns
python -m torqva.warehouse --root %D% quality sim:ID                             quality of one source; ids are in: sql "SELECT source_id FROM sessions"
python -m torqva.warehouse --root %D% lineage sim:ID
python -m torqva.warehouse --root %D% sql "SELECT class, count(*) FROM scenarios GROUP BY ALL"
python -m torqva.warehouse --root %D% export my-set --kind features --sources sim:ID
python -m torqva.warehouse --root %D% reprocess                                  rebuild Silver and Gold from Bronze
python -m torqva.warehouse --root %D% verify
```
