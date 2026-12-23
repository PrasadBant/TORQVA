# Phase 6: data engineering and analytics

**Software only.** The hardware stayed disconnected: no serial port, motor command, firmware change, flash or OTA. No model was trained or promoted.

**Status: development-complete.** The owner approved the phase on 23 December 2026 with corrections, which are included. The production data was not migrated: the platform has only processed copies.

Design, data model, rules and commands: [`DATA_PLATFORM.md`](../../architecture/DATA_PLATFORM.md). Everything here was measured on this laptop unless marked otherwise. **NOT VERIFIED** was not done.

## What was there, and what is new

Already complete and reused: the recorder, recording import, the contamination audit (`classify_session`), synthetic datasets with truth and splits, the feature contract, and the job manager.

New: one typed schema over the six header variants of the recordings; Bronze, Silver and Gold tables in Parquet; rejected rows with a reason and a quality result per source; incremental runs with
history, cancel and recovery; an opt-in live feed; read-only SQL; dataset versions with manifests; lineage to the source line; a command line; the page **Data Engineering**; and an
operating-system sandbox for the test workflow.

## Decisions and dependencies

| Dependency | Why |
|---|---|
| `duckdb>=1.5,<2` | SQL over Parquet inside the process. No server and no second database file |
| `pyarrow>=17` | Reads and writes Parquet in bounded batches |

Both were already installed here and are new in `backend/requirements.txt`. The frontend has no new dependency. Rejected alternatives and reasons are in the design document. The documentation service failed during
the work, so the DuckDB behaviour that matters (access control, locked configuration, limits, partition columns) was established by direct probes and is covered by tests.

A separate page was chosen because the Dataset and Recording Workspace manages single recordings, while this one works across all sources in both modes.

## Data model

Measurements are in Parquet: `telemetry` (one row per reading, 31 signals with one unit each), `events`, `edge_results`, `fault_labels`, `model_metrics`, `rejected_rows`, and the summaries `session_summary`, `telemetry_windows`, `speed_bands` and `event_summary`.
A row is identified by `source_id` and `row_no`, the line in the original file; `experiment_id` separates the experiments of a synthetic dataset. Sources, runs, files, versions and quality results are in the SQLite catalogue. Every measurement carries
its mode, origin class, schema version and run. The diagram and the relationships are in the [design document](../../architecture/DATA_PLATFORM.md).

## Measurements

Data: an isolated copy of all 416 recordings and 5 evaluation runs, 207 MB.

| Measure | Result |
|---|---|
| Complete build, all layers | 1,787,601 rows in 31.7 s, 56,400 rows/s (finding and hashing the sources is not included: 8 s) |
| Build again with nothing new | 0.1 s |
| The same build inside the running backend, with a simulation | 43.5 s with discovery; see "Responsiveness during a build" |
| Peak memory of the process during the build | 733 MB. It was 1,160 MB with a 1 GB limit for DuckDB; 512 MB made validation about 9 % slower (18.3 to 19.9 s, one run each) |
| Stored | source `readings.csv` 202.4 MB; Bronze telemetry 26.8 MB, with every line; Silver telemetry 21.0 MB; the whole folder 61.5 MB |
| Twelve library queries | 4 to 37 ms execution; 88 to 123 ms with opening and checking (median of five each, with a synthetic dataset added so that every query returns rows) |
| Live feed at 10 rows/s for 45 s | a row was committed 1.1 s after it was recorded (median), 2.0 s p95, 2.5 s at most; 3.7 % of one core |
| Live feed, catching up on 181,225 rows | 1.1 s; one provisional refresh of that recording 4.4 s |
| Initial frontend JavaScript | the page is a separate 25 kB chunk (9 kB gzip) that loads on first visit |

Formats, same 868,022 validated rows with 48 columns:

| | CSV | JSON lines | Parquet |
|---|---|---|---|
| Size | 267.7 MB | 846.2 MB | 13.7 MB |
| Write | 1,262 ms | 2,272 ms | 640 ms |
| Read one column | 417 ms | 348 ms | 3.5 ms |
| Filter and aggregate | 436 ms | 398 ms | 34 ms |
| One session | 413 ms | 369 ms | 3.2 ms |
| Peak memory | 109 to 131 MB | 122 to 147 MB | 45 to 69 MB |
| Values that differ after a round trip | 0 | 0 | 0 |

The Parquet file here is smaller than the stored Silver table (21.0 MB) for the same rows. It leaves out three columns (flags, arrival time, run id), is one file instead of many, and was written by DuckDB instead of PyArrow; how much each contributes was not measured.

These sizes favour Parquet: the validated table repeats identifiers in every row, which compress to almost nothing. The fair figure for storage is 202.4 MB of recordings against 26.8 MB of Bronze.

### Responsiveness during a build

Software time on this laptop. Nothing here is the time a motor needs to stop: that was not measured.

| | Idle | During the build |
|---|---|---|
| Three existing reading endpoints, p95 | 28 to 31 ms | 26 to 27 ms |
| Simulation command `SET_SPEED` over HTTP, p95 (highest) | 37 ms (47) | 29 ms (105) |
| STOP through `DeviceBridge` with an in-memory transport, median (highest) | 0.03 ms (0.13) | 0.03 ms (0.22) |
| The same STOP past three waiting motion commands | 0.16 ms (0.28) | 0.15 ms (2.2) |
| CPU, memory of the backend | 0.4 cores, 141 MB | 1.9 of 12 cores, 834 MB at most |

In all 100 contended cases the waiting motion commands were rejected as `SUPERSEDED_BY_STOP` and none was sent. For STOP the build ran in the same process, as it does in the backend. Cancelling a running build was answered in 28 ms and the job ended after 3.6 s.
The build shows no measurable slowdown; the lower values are not an improvement.

## Quality of the existing recordings

The storage figures above were taken before the final correction of the clock rule, which moved 3,794 rows from accepted to rejected. The figures of this section are from the build after it.

1,726,148 telemetry rows: **864,228 accepted, 861,920 rejected**. With 61,453 event, edge and evaluation rows, every row read is accounted for.

| Reason | Rows | What it is |
|---|---|---|
| FOREIGN_CLOCK | 657,125 | Simulator rows in 83 Physical recordings. The existing audit already excludes all 83 (82 generated by tests, 1 development run) |
| FOREIGN_CLOCK | 128,033 | Rows with device time in **7 Simulation recordings**, listed below |
| DUPLICATE | 76,762 | Exact repeats |

No recording was changed, and all contamination warnings are kept.

### Simulation recordings with rows of another source

| Recording | Rows with device time | Rows of the simulator |
|---|---|---|
| `20261124_135039_simulation` | 3,070 | 105 |
| `20261124_140127_simulation` | 9,505 | 795 |
| `20261125_125834_simulation` | 263 | 11,112 |
| `20261125_191419_simulation` | 15,465 | 10 |
| `20261125_201432_simulation` | 9,980 | 70 |
| `20261127_153800_simulation` | 85,956 | 90 |
| `20261202_090719_simulation` | 3,794 | 0 |

* **What is certain:** the simulator stamps seconds since its start, so these rows did not come from it. They are stamped in Unix time, as the live telemetry path does, and their times lie inside the recording. The other 118 Simulation recordings have no such row.
* **What cannot be proven:** whether a real motor or a software device sent them. No device identity was recorded, and no Physical recording holds the same rows. They are therefore called neither simulated nor physical.
* **Cause:** in six recordings both clocks were written, which the recorder has refused since. In the seventh the device row came first and set the clock of the recording, so the simulator's own rows were refused. That was still possible; a simulation recording now always keeps the simulator's clock.
* **Marking:** the existing audit now classifies all seven as `UNKNOWN`, with a reason that begins with "contaminated" and a qualification flag. Every use is refused: history, learning, evaluation, calibration and, by default, SQL and dataset versions. Their files are unchanged.
* **Analysis:** page analyses used the larger clock group of a mixed recording, in `20261127_153800_simulation` the foreign one. They now use only the rows on the clock of the recording's mode.
* **A gap found in the platform:** its first rule needed both clocks in one recording, so it accepted the 3,794 rows of the seventh. Now every such row is rejected. Between the builds before and after, only this recording differs, in every table, apart from the changed verdicts.
* A historical assessment of such a recording, made on explicit request, is stored as `UNVERIFIED_RECORDING` instead of `SIMULATED`.
* **Earlier use:** the seven names appear in the stored list of recordings and in a cache of row statistics, but in no stored dataset, model, evaluation or benchmark.
* An audit verdict is now part of a recording's identity in the platform. Before, a new rule would not have reached tables that already existed.

The stored index (`recording_index.json`) was written under the older rules. It is ignored and rebuilt when the backend starts with this version.

## Correctness, reproducibility and lineage

| Check | Result |
|---|---|
| Gold against plain Python over the source CSV | (before the final clock correction) All 24 numeric columns of `session_summary` for all 368 recordings with usable rows, 32 columns of 2,108 windows from 62 recordings, and all 10,297 events: 76,288 values compared, none different (relative tolerance 1e-6). An earlier comparison covered the row count and mean current of every speed band. The other 48 recordings are empty in both |
| A second build made differently (two increments, sources in reverse order, then everything reprocessed) | All nine Silver and Gold tables identical; content hashes of two dataset kinds identical |
| Source files hashed again against the catalogue | 1,295 of 1,295 equal |
| 1,000 random rows traced to their line in the original file (time, speed, voltage) | 1,000 equal |
| Stored files against their checksums | all equal |
| Live feed against a batch | Same final rows, for three chunk sizes (test) |

These checks found three defects, all fixed with a test:

* averages summed by several threads differed in the last digits between builds;
* the "first" temperature was arbitrary when two rows shared a time (up to 0.4 % in the temperature rise);
* the trend of a single reading was NaN, which would have spoiled any average over it. It is now empty.

## Isolation and production data

* The checks of the complete workflow now run in a Windows Low-integrity sandbox: the operating system refuses writes to normal files, whatever program tries. It is proven before each run, and there is no unprotected fallback.
* The four backups match their checksum lists (3,455 files).
* Production data compared with the checksum list taken at the start of the phase: 0 added, 0 removed, 0 changed of 3,455 files, after all tests. No isolation violation occurred. `backend/data/warehouse` does not exist.
* Models: the 20 Physical models are still quarantined, no model is active, and Simulation has none.

## Required verification

Tests are in `backend/tests/test_torqva_p6_warehouse.py` (W), `test_torqva_p6_warehouse_access.py` (A) and `test_torqva_p6_sandbox.py` (S).

| Item | Evidence |
|---|---|
| Schema validation | W `every_unit_is_converted_or_refused`, `a_header_that_cannot_be_read_is_refused_before_processing` |
| Schema evolution | W `the_recorder_and_the_synthetic_datasets_map_completely`, `unknown_columns_and_assumed_units_are_reported_not_guessed`; all six real header variants |
| Streaming ingestion | W `the_stream_ends_with_the_same_rows_as_a_batch`, `the_stream_continues_after_a_restart...`; browser run with the live simulation |
| Batch ingestion | W `every_source_row_is_accounted_for`; the complete build above |
| Duplicates, out-of-order, missing and invalid values | W `values_flags_and_rejects_of_one_recording`, `rows_of_another_clock_are_kept_out...`, `infinite_values_in_a_run...` |
| Idempotent and incremental processing | W `a_second_run_changes_nothing_and_a_new_source_is_the_only_one_read`, `a_changed_recording_replaces_its_rows_and_only_those` |
| Interrupted recovery | W `a_process_that_dies_before_a_commit_loses_nothing_and_repeats_nothing` (several points), `cancelling_keeps_what_was_finished` |
| Quality calculations | W `values_flags_and_rejects_of_one_recording`, `a_frozen_sensor_is_flagged_and_a_steady_motor_is_not` (values set by hand). The scores of the real recordings were not recalculated independently: NOT VERIFIED |
| Partitions | Checked on the complete build: in all 151 files the mode, month, sources and row counts of the content match the folder and the catalogue. This check is not an automated test. W `compaction_and_vacuum_change_no_value` covers merging |
| SQL accuracy | A `sql_results_match_plain_python`, `the_query_library_runs`; the comparison above |
| Access restrictions | A `sql_that_reaches_outside_or_changes_anything_is_refused`, `the_engine_refuses_even_when_the_first_barrier_is_gone`, `time_rows_and_size_are_limited`; roles in the feature audit |
| Versioning, export | A `the_same_input_gives_the_same_version_on_another_warehouse_too`, `a_changed_file_of_a_version_is_found`; browser download against the manifest checksum |
| Lineage | W `lineage_names_every_step_with_checksums_that_hold`; 1,000 rows above |
| Feature equivalence | A `features_equal_the_existing_feature_cache` |
| Physical and Simulation separation | A `a_dataset_that_must_not_exist_is_refused`, `contaminated_recordings_are_hidden_unless_asked_for` |
| Write isolation | S (13 tests); W `a_warehouse_inside_the_real_data_is_refused_in_a_test_run`, `sources_are_only_read` |
| Parquet round trip | W `parquet_keeps_every_digit_the_unit_and_the_origin`; 868,022 rows above |
| Existing AI and simulation behaviour | the complete regression. The simulation engine and the control path were not changed. The final corrections changed which rows and recordings the AI pages accept, not their models |

### Acceptance criteria

| Criterion | Result |
|---|---|
| 1. Real-time simulated and historical data | Met: live feed with the simulation, 416 recordings |
| 2. Reproducible validation and processing | Met: two differently made builds are identical |
| 3. Raw, validated and analytical datasets | Met |
| 4. Useful SQL analytics | Met: twelve library queries and free read-only SQL |
| 5. Data quality and pipeline health | Met: quality per source, backlog, run history, errors |
| 6. Lineage | Met: from a dataset version to the source line |
| 7. Versioned, reproducible datasets | Met. Feature datasets only from 1 Hz data |
| 8. Efficient, bounded resources | Met: 512 MB limit for DuckDB, 733 MB peak of the process, no work when idle |
| 9. Production data protected | Met: 0 of 3,455 files changed; sandbox. The browser, native and release steps of the workflow are outside the sandbox |
| 10. Existing functionality preserved | Met as far as the complete regression shows; not tested on hardware |
| 11. Regression passed | Met: see below |

Ingestion forms that the specification names: **CSV** is the format of recordings and synthetic datasets. **JSON** is read for evaluation runs, manifests, scenarios and session metadata; there is no import of arbitrary JSON telemetry, because no TORQVA source produces it.
**Replay**: any stored recording can be processed again (`reprocess`) or fed through the live path, which is how the live feed was measured; replaying a recording into the live cockpit was not added. The recordings hold no device sequence number, so the line number takes its place.

## Existing files whose behaviour changed

* `backend/main.py`: the data platform is closed after the device bridge on shutdown, so the device never waits for it.
* `backend/torqva/simulation/jobs.py`, `api/simulation_routes.py`: a second family of jobs. The simulation job list shows only simulation jobs, as before.
* `backend/torqva/access/file_acl.py`: see "Permissions of secret files". The reader also took the sandbox's integrity label for a permission; it now stops before that part.
* `backend/torqva/intelligence/recordings.py`, `anomaly.py`, `prediction.py`, `diagnostics.py`, `telemetry/recording.py`, `recording_workspace.py`: the seven recordings above.
* `backend/tests/test_torqva_p12.py`: works on a copy of `docs/eval`, because it changed the modification time of a file in the repository. No assertion was removed.
* `scripts/development/run_all_checks.py`: runs its checks in the sandbox; `--no-sandbox` turns that off.

## Permissions of secret files

`restrict_to_owner` removed inherited permissions but kept one that was granted on the file itself. It now replaces the whole list, reads it back, and fails if anyone but the user and SYSTEM is left. A secret is written only after that.
Tests on throwaway files: Everyone, Authenticated Users, Users, Administrators and an account that no longer exists; a folder and a file made in it later; and a real attempt to open the file without the owner's identity, which succeeds before and is refused after. The POSIX test (modes 600 and 700) is skipped on Windows: NOT VERIFIED.

Existing secret files. Only names and permissions were read, except that the three private keys in use were also checked for a passphrase; no value was printed or stored:

| Where | Category | Who else can read |
|---|---|---|
| In use | Device authentication keys, TLS gateway key, administrator token of the development setup | nobody |
| In use | Firmware signing keys (two), private key of the bench CA | Administrators and the local group `CodexSandboxUsers`; two of the three also an account that no longer exists |
| Older key folder in the user's profile | One more firmware signing key, one CA key, three TLS gateway keys, one provisioning image (holds a Wi-Fi passphrase and a device key) | Administrators and `CodexSandboxUsers` |
| Four backups, and one copy of the repository from Phase 5 | Device authentication keys (five copies) | Administrators, `CodexSandboxUsers` and the account that no longer exists |

This is real exposure, by inheritance from the folders. The group has two enabled accounts and the three keys in use have no passphrase. Whether anybody read the files is not known. Nothing was changed: these are the owner's keys and backups. Recommended, in this order:

1. Restrict the files: `python -m torqva.access.file_acl --fix <file>...` from `backend/`. It works on the backups without changing their content or checksums.
2. When the hardware is connected again, replace the device key, the Wi-Fi passphrase, the bench CA with its gateway keys, and the signing key that devices trust. A new signing key must reach the devices through firmware signed with the old one, or over USB.
3. Delete the older keys if no device needs them.

## Regression

After this run, the corrections of recordings and permissions were made; the last table covers them.

One complete run of `python scripts/development/run_all_checks.py`, in the sandbox, before those corrections:

| Check | Result | Seconds |
|---|---|---|
| Backend | 3,089 collected, 3,089 results: 3,088 passed, 0 failed, 1 skipped | 253 |
| Frontend | 1,063 of 1,063 passed, 89 files | 71 |
| Production build | passed | 30 |
| Repository integrity | 0 errors | 20 |
| Whole workflow | | 253 |

The skipped test checks POSIX file permissions, which Windows does not have. This phase added 143 backend tests in three new files (44, 86 and 13) and 12 frontend tests. An earlier full run during the phase failed in 9 tests under the new sandbox; the causes were fixed and all pass here.
The whole workflow took 336 s at the end of Phase 5; the two runs were on different days and conditions, so no improvement is claimed.

After the corrections:

| Check | Result |
|---|---|
| Backend, every test file, in parallel parts in the sandbox | 3,108 collected: 3,106 passed, 0 failed, 2 skipped (POSIX permissions) |
| Frontend, the two affected test files | 25 passed |
| `npx vite build` | passed |
| Repository integrity, and its own tests | 0 errors; 53 passed |

Eight existing tests in three files failed at first: their made-up "simulation" sessions had Unix timestamps, which is exactly the pattern that is now excluded. The two fixtures use the simulator's clock now; no assertion changed.

Browser (`node e2e/data-engineering.mjs backend`, `frontend/dist` from `npx vite build`, served by an isolated backend in the sandbox): 24 of 24 checks passed. It covers the first run, sources, lineage, SQL and its refusals, building and downloading a feature dataset, the live feed with the simulation, dark mode and phone width.

Firmware tests were not run: no shared contract or firmware file changed.

## Limitations

* The production warehouse does not exist. "Process new data" on the page, pressed by an operator, creates it below `backend/data/warehouse`.
* Feature datasets need 1 Hz data. The verified recordings have other rates and are refused, because resampling would create values that nobody measured.
* The live feed was measured with a recording replayed at 10 rows/s and with the simulator. With real hardware: NOT VERIFIED.
* Deduplication holds inside one source. The same recording under two folder names is two sources.
* A build together with an SQL query, and the physical time to stop during a build: NOT VERIFIED.
* One writer at a time, one computer. Behaviour with much more data than today: NOT VERIFIED.
* The sandbox is Windows only. It does not restrict reading, the network or serial ports, and the native, release and browser steps of the workflow run outside it. The Data Engineering browser script starts its own backend inside it.
* The complete check does not rebuild `frontend/dist`. Run `npx vite build` before the backend serves a new version.
* Who sent the device rows in the seven Simulation recordings cannot be found out from the files.
* Existing private keys and copies of device keys can be read by other local accounts (see above).
* Found, not changed: `scripts/development/measure_stop_contention.py` stops with an error, because the wait for a session renewal that it measures was removed from the backend earlier. `docs/architecture/CONTROL_ARCHITECTURE.md` still describes that wait.

## Evidence outside the repository

`Torqva-data/phase6` holds 2.3 GB. `EVIDENCE_MANIFEST.json` there has the SHA-256 of the 1,000 files worth keeping. Nothing was deleted.

| Class | Size |
|---|---|
| Essential: scripts, results, the final reference build, the final browser check | 61 MB |
| Unique results: the build before the clock correction, the differently made build, the first browser check | 234 MB |
| Needed to repeat a check: small seeds | 7 MB |
| Disposable: benchmark files (`bench/`), rebuilt by `bench.py` | 1,337 MB |
| Disposable: states of the responsiveness, live, command-line and browser runs, an older `dist` | 435 MB |
| Disposable: `copy/`, 1,301 files that all have the checksum of an unchanged production file | 207 MB |

## Files

Changed:

* `AGENTS.md`
* `README.md`
* `backend/main.py`
* `backend/requirements.txt`
* `backend/tests/test_torqva_continuous_intelligence.py`
* `backend/tests/test_torqva_copilot_history.py`
* `backend/tests/test_torqva_feature_audit.py`
* `backend/tests/test_torqva_file_acl.py`
* `backend/tests/test_torqva_p12.py`
* `backend/torqva/access/file_acl.py`
* `backend/torqva/api/simulation_routes.py`
* `backend/torqva/intelligence/anomaly.py`
* `backend/torqva/intelligence/diagnostics.py`
* `backend/torqva/intelligence/prediction.py`
* `backend/torqva/intelligence/recordings.py`
* `backend/torqva/service.py`
* `backend/torqva/simulation/jobs.py`
* `backend/torqva/telemetry/recording.py`
* `backend/torqva/telemetry/recording_workspace.py`
* `docs/README.md`
* `docs/architecture/PROJECT_OVERVIEW.md`
* `docs/architecture/REPOSITORY_STRUCTURE.md`
* `docs/testing/TESTING_WORKFLOWS.md`
* `frontend/src/app/TorqvaApp.jsx`
* `frontend/src/pages/learning/ContinuousIntelligencePage.jsx`
* `frontend/src/shared/api.js`
* `scripts/development/run_all_checks.py`

New:

* `backend/tests/test_torqva_p6_sandbox.py`
* `backend/tests/test_torqva_p6_warehouse.py`
* `backend/tests/test_torqva_p6_warehouse_access.py`
* `backend/tests/test_torqva_simulation_provenance.py`
* `backend/tests/warehouse_fixtures.py`
* `backend/torqva/api/warehouse_routes.py`
* `backend/torqva/warehouse/__init__.py`
* `backend/torqva/warehouse/__main__.py`
* `backend/torqva/warehouse/analytics.py`
* `backend/torqva/warehouse/catalog.py`
* `backend/torqva/warehouse/datasets.py`
* `backend/torqva/warehouse/live.py`
* `backend/torqva/warehouse/pipeline.py`
* `backend/torqva/warehouse/platform.py`
* `backend/torqva/warehouse/schema.py`
* `backend/torqva/warehouse/sources.py`
* `backend/torqva/warehouse/store.py`
* `backend/torqva/warehouse/transforms.py`
* `docs/architecture/DATA_PLATFORM.md`
* `docs/reports/data-engineering-v1/REPORT.md`
* `frontend/e2e/data-engineering.mjs`
* `frontend/src/pages/data/DataPage.jsx`
* `frontend/src/pages/data/DatasetsTab.jsx`
* `frontend/src/pages/data/QueryTab.jsx`
* `frontend/src/pages/data/SourcesTab.jsx`
* `frontend/src/pages/data/data.css`
* `frontend/src/pages/data/format.js`
* `frontend/src/tests/torqva_data_page.test.jsx`
* `scripts/testing/sandbox.py`
