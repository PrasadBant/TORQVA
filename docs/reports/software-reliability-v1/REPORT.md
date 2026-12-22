# Phase 3: software reliability, stress testing and failure recovery

**Software only.** The hardware stayed disconnected: no serial port, motor command, firmware change, flash or OTA. Nothing here says anything about the motor or
the firmware.

**Status: Phase 3 is development-complete, with endurance verification outstanding** (accepted by the owner on 23 December 2026). The corrections of Phase 3 and Phase 3B are
finished and tested. **A complete 60-minute run with the browser attached on the final code was not achieved**, so p95 below 100 ms with a browser is not verified either.
This is not a production certification and not a claim of zero memory leaks. The first section covers Phase 3B; sections 1 to 12 are the record of the checkpoint
(commit `db7aae2`) and describe the code as it was then.

Everything here was measured or tested unless marked otherwise. **ESTIMATE** is derived from measurements. **NOT VERIFIED** was not done.

## Phase 3B: completion of the open findings

### Status of the checkpoint findings

| Finding at the checkpoint | Status now |
|---|---|
| Backend private memory grows slowly | **Corrected where a cause was found.** Flat from minute 30 to 60 in both 60-minute runs. A small remainder in the accelerated test is unexplained (below) |
| One 32 MB jump in private memory | **Consistent with a numpy reservation**, reproduced separately but not traced in an endurance run: each additional simultaneous caller reserves about 32 MB, the working set stays flat, and repeating adds nothing. scipy was not cleared |
| Browser heap grows on Pin Mapping and Digital Twin | **Main cause corrected** (each Pin Mapping visit left a renderer behind). Growth is much lower, **not zero** |
| WebGL context leak when a 3D page is left while its context is lost | **Corrected** |
| The check "no context is left behind after the context losses" fails | **Passes, check unchanged.** Pin Mapping now keeps one reusable renderer, so the idle baseline it compares with is 2 instead of 1 |
| API p95 below 100 ms during endurance | **Not proven for the full workload.** 64 ms on the final code almost without a browser; 103 ms with one, before the last speed-up |
| Endurance runs flagged "not passed" | Wrong requests corrected in the runner. The final backend run passed |
| Possible duplicate recordings | **Not duplicates**: starting a run records automatically, and the operator's recording is a second, separate one |
| 6-hour and 24-hour endurance, Intel graphics, a real language model, physical hardware | NOT PERFORMED / NOT VERIFIED |

### Root causes and corrections

| Problem | Root cause | Correction |
|---|---|---|
| `GET /recovery/state` answered HTTP 500 once in the first 60-minute run | A period of fewer than 4 samples has no temperature slope, and the comparison did not expect an unknown value. The defect is older than Phase 3 | Unknown is no evidence of worsening. The new test fails on the old code |
| Slow pages (overview, recovery, investigation) | The same expected information gain was computed 8 times per plan for at most 3 values; many slow deep copies; a slow JSON encoder | Computed once per distinct input; faster copy; faster encoder with the same text |
| Backend memory | Two histories had no limit: recovery handovers and investigation snapshots | Bounded to 80 and 60; what is still referenced is kept. An unknown handover id now answers 404 instead of returning a different handover |
| WebGL and browser memory | Each Pin Mapping visit created a renderer that was never released; some 3D resources were not disposed | One common renderer pool implementation for both 3D pages; the remaining resources are disposed |
| Invalid endurance requests | Fault names that do not exist, and a sensor fault without a sensor, in the test script | Corrected; all 9 fault types are accepted |

By design, the audit log and the recording index still grow with use (about 12.6 KB per simulated cycle and 9 KB per recording in the accelerated test).

### 60-minute runs, before and after

| | Checkpoint (before 3B) | 3B, first run | 3B, final run |
|---|---|---|---|
| Product source digest | `9290fb8d07f8f107` | `f1b6008e985a0134` | `0c5e11cebdf6a667` |
| Wall-clock time | 60.2 min | 60.5 min | 60.2 min |
| Virtual time (not uptime) | 308 min | 311 min | 311 min |
| Browser attached | no | yes, 52.6 min | only the first 1 to 2 min |
| Requests | 20,872 | 23,302 | 23,773 |
| HTTP 5xx | 0 | 1 | 0 |
| Refused requests | 14 | 0 | 0 |
| API p50 / p95 / p99 | 8 / **226** / 1052 ms | 5 / **103** / 281 ms | 4 / **64** / 195 ms |
| `/diagnostics/overview` p50 / p95 | 467 / 2887 ms | 169 / 520 ms | 132 / 338 ms |
| `/recovery/state` p50 / p95 | 55 / 1620 ms | 38 / 285 ms | 26 / 203 ms |
| `/investigation/state` p50 / p95 | 226 / 650 ms | 57 / 237 ms | 41 / 164 ms |
| Routes with p95 below 100 ms | 4 of 28 | 21 of 28 | 25 of 28 |
| Private memory, median of minutes 5-10 / 30-35 / 55-60 | 580 / 585 / 619 MB | 602 / 642 / 640 MB | 594 / 600 / 599 MB |
| CPU mean (100 % = one core) | 52 % | 35 % | 21 % |
| Threads: last / most | 33 / 35 | 33 / 41 | 32 / 35 |
| WebSocket connections lost | 0 | 0 | 0 |
| Recordings on disk: checked / damaged / overlapping | not checked | 158 / 0 / 0 | 158 / 0 / 0 |
| Dataset jobs finished | 19 | 20 | 20 |
| Runner verdict | NOT passed | NOT passed | passed |

| Final run | API p95 | Private memory, last | Lost connections | Unexpected responses |
|---|---|---|---|---|
| 0 to 16 min | 44 ms | 591 MB | 0 | 0 |
| 16 to 30 min | 65 ms | 600 MB | 0 | 0 |
| 30 to 60 min | 81 ms | 599 MB | 0 | 0 |

| Browser | Rounds | Heap, first / last | Heap growth per round, second half | Errors | Failed checks |
|---|---|---|---|---|---|
| Checkpoint, 25.6 min | 82 | 20.5 / 33.0 MB | 0.098 MB | 0 | 0 |
| 3B, first run, 52.6 min | 176 | 18.2 / 25.6 MB | 0.012 MB | 0 | 0 |

- **The latency columns were not measured under equal conditions.** The checkpoint run shared the machine with other runs and was partly in Modern Standby. The first 3B run had
  a browser attached and two short read-only checks beside it. The final run had almost no browser load. Memory, errors and recordings do not depend on that.
- **The browser part of the final run is missing.** The browser process ended after round 2, about one minute after it started, without an error message or a result file. The cause is
  unknown, and its exit code was not recorded because of a mistake in the calling script. The same frontend build had run for 52.6 minutes without an error in the first run.
  A repetition was prepared and then **skipped by decision of the owner**.
- **Browser heap over the same window** (rounds 42 to 82): 0.016 MB per round, against 0.098 MB at the checkpoint. The table's 0.012 MB is from a longer run, where growth flattens.
- p95 rose during the final run (44, 65, 81 ms) while histories filled to their limits. Whether it would rise further after an hour is NOT VERIFIED.
- In the first run the 32 MB step came at minute 17. In the final run there was none after the warm-up.
- Recording integrity checks each recording for its id, completeness, row count, checksum, and overlap in time with others.

### Verification of the final code

| Check | Result |
|---|---|
| Backend tests, complete suite | 2,821 collected and executed: 2,820 passed, 0 failed, 1 skipped (POSIX permission bits do not apply on Windows) |
| Frontend tests, complete suite | 1,050 passed in 87 files |
| 3D check of the hardware views | 56 of 56 pass; median rebuild 94 ms (limit 150 ms) |
| `frontend/e2e/reliability-3d.mjs` | every check passes, including the one that failed at the checkpoint |
| Repository integrity | 0 errors, 16 items listed for manual review |
| Firmware tests and builds | not run; no firmware file was changed |
| Production frontend build | current: no frontend source is newer than the build that was measured |
| Real data | 3,455 files compared by SHA-256: 0 changed, 0 missing, 0 added |
| Quarantined models | 20 of 20 still quarantined, none active |

**Wall-clock endurance in Phase 3B:** 60.5 minutes (first run, with a browser for 52.6 minutes, ended with one server error) and 60.2 minutes (final code, passed).
The virtual time in the table is simulation time, not uptime.

### Remaining limitations

- A 60-minute run with the browser on the final code, and therefore p95 below 100 ms with a browser attached: **NOT VERIFIED**.
- The early end of the browser process: cause unknown.
- Browser memory still grows slightly (0.012 to 0.016 MB per round of all pages).
- Endurance runs of 6 and 24 hours: deferred, NOT PERFORMED.
- Intel graphics, a real language model, and physical hardware: verification pending, NOT VERIFIED.
- `test_physical_candidate_workflow_end_to_end_with_ledger_and_no_auto_promotion` **failed once** (INT8 AUROC 0.58, limit 0.7) while other tests ran beside it, then passed in 79 further
  runs, 75 of them with a varied clock (14 attempts with a faulty clock probe are not counted), and in the final regression. The cause is unknown; the test and the training code were not changed.
  The full-precision model had an AUROC of 0.86, so the loss appeared at quantization. The split of the sessions depends on the clock second, so the training data differ from run to run.
- The accelerated memory test still showed a small growth that is not explained completely (about 0.11 MB per cycle before the limits were added).
- The first simulation start of a new process took 38.8 s in the first run, because the models are fitted then.
- Not investigated: about 260 KB of browser heap per visit of the Live page in simulation mode, and a shader counter that rises although the number of live objects stays flat. GPU memory was not measured.
- The points of section 11 that are not listed above remain open.

Raw results: folder `Torqva-data/phase3b`, next to the repository. The first run is in `run1_found_crash`.

**Files changed in Phase 3B:** `backend/torqva/intelligence/` (`incidents.py`, `investigation.py`, `recovery.py`, `snapshots.py`), `frontend/src/shared/rendererPool.js` (new),
`frontend/src/shared/twin3d/engine.js`, `frontend/src/hardware/pin3d/engine.js`, `scripts/testing/reliability/` (`endurance.py`, `harness.py`), and the tests
`backend/tests/test_torqva_p3b_latency.py` (new), `backend/tests/test_torqva_p3b_memory.py` (new), `frontend/src/tests/reliability_3d.test.js`, `frontend/src/tests/torqva_twin3d_engine.test.js`.

---

# Record of the checkpoint (commit `db7aae2`)

## 1. Summary

- **Real data: 0 of 3,455 files changed.** All 20 contaminated models are still quarantined.
- **60 minutes of wall-clock endurance** without a crash, a server error or a lost WebSocket connection; also 30 minutes with a browser attached and 15 minutes on old and new code.
- **The most serious defects are corrected:** recordings that overwrote each other (6 of 6 on the old code), damaged stores that were silently replaced, and a device STOP
  request that waited about 20 s while simulations were starting (now at most 162 ms; software response time, no device connected).
- **Load:** p95 below 100 ms holds up to 8 clients that never pause (old code: 4). Throughput is 14 to 24 % higher at every level.
- **Tests:** 2,805 of 2,806 backend tests pass and 1 does not apply on Windows; 1,043 of 1,043 frontend tests pass.

**Not reached or not known:**

- The latency target is **not met** under the endurance workload: p95 was 161 to 264 ms. In the 15-minute comparison it was 161 ms on old and new code.
- **Backend memory growth is unexplained**: slow growth of about 6 to 18 MB per hour (ESTIMATE), faster than on the old code, and one step of 32 MB in both longer runs.
- The browser heap also still grows slowly. "No leak" is not claimed anywhere.
- The three endurance runs on the new code are flagged "not passed" by the runner, because of a wrong request in the runner itself (section 4).
- One 3D check fails (section 11).
- The endurance runs were made just before two small last corrections (section 2).

### Initial assessment

All backend services, the WebSocket, storage, recording, datasets, simulation, jobs, AI runtime, Copilot and the frontend were reviewed, and suspected weaknesses were tested.
The main weaknesses of the old code were:

- **Shared worker threads:** STOP waited behind slow requests. This was the most serious single point of failure.
- **Storage:** every store had its own way of reading and saving, most of them silent on errors; folder names could collide.
- **Silent failures:** background loops, the recording writer and several saves did not report errors.
- **State after a disconnect:** the browser could show old data as live.
- **Growth without a limit:** fitted models, benchmark and training bookkeeping.

### Targets

| Target | Old code | New code | Result |
|---|---|---|---|
| No crash | 0 in 15 min | 0 in 15, 30 and 60 min | met |
| No change to real data | | 0 of 3,455 files | met |
| No silent corruption | recordings overwritten, damaged stores replaced | 0 of 6 overwritten; 0 invalid files after 6 kills | met in these tests |
| No unexplained memory growth | 5 MB per hour in 15 min | 15 MB per hour in 15 min; see section 4 | **not met** |
| Bounded queues | full job queue answered HTTP 500 | refused with a reason; recording queue stayed at 0 | met |
| API p95 below 100 ms, clients without pause | up to 4 clients | up to 8 clients | met up to 8 clients |
| API p95 below 100 ms, endurance workload | 161 ms | 161 to 264 ms | **not met** |
| About 60 FPS in 3D | not measured | 222 and 228 fps (RTX 3050) | met; Intel graphics NOT VERIFIED |
| A killed backend is shown on the page (one sample each) | 2,567 ms | 29 and 34 ms | improved |

## 2. What was measured, and on which code

- Old code: commit `2621874`, in a separate checkout. New code: `2621874` plus the changes in section 12.
- **The code changed twice after the endurance runs had started**, so not every result is from the final code:

| Product source digest | Difference | Measured on it |
|---|---|---|
| `9290fb8d07f8f107` | | 15, 30 and 60-minute runs, kill and crash recovery; the 3D figures use a browser build with the same frontend code |
| `123e81524e44ac11` | the device STOP and the simulation STOP have separate threads | full backend suite |
| `677e3aaeb3447a85` (final) | Pin Mapping releases its key listener (browser only) | load, graceful stop and WebSocket recovery, frontend suite, final browser run, the existing 3D check |

- Host: Windows 11 laptop, 12 logical CPUs, 15.7 GB of RAM of which 3 to 4 GB was free, mains power. Sleep was blocked, but the display was not: Windows was in
  Modern Standby from 16:42 to 17:00, that is during most of the 15-minute pair, the first browser run on the new build, and minutes 6 to 24 of the 60-minute run
  and the first two minutes of the 30-minute run. The processes kept working (no gap above
  5.2 s between samples), but latency and CPU of these runs are affected. The load figures in section 5 were taken with the display held on and no standby.
- Isolation: every backend was started by `scripts/testing/reliability/isolated_backend.py`. Its storage is a throw-away directory, a write to a real data
  directory is refused and logged, and opening a serial port is refused.
- The final endurance runs overlapped to save time: the 60-minute run ran beside the others. The 15-minute old/new pair ran at the same time as each other, so
  both saw the same conditions. **Latency from these runs is therefore latency on a shared machine.** Memory, errors and recovery do not depend on that.

## 3. Defects found and corrected

How each line was shown to be real: most were reproduced by a failing test or a measurement on commit `2621874`. Marked **(w)**: the failing test ran on the
working copy just before the correction, not on that commit. Marked **(r)**: found by reading the code, then covered by a test.

### Data loss and storage

| Severity | Defect | Root cause | Correction |
|---|---|---|---|
| High | A recording overwrote another one started in the same second. Starting a simulation starts an automatic recording, so a manual recording straight after it destroyed it: 6 of 6 on the old code, 0 of 6 now | Folder name was only a timestamp | A folder is reserved by creating it; a second one gets a suffix |
| High | A damaged JSON store was read as empty, and the next save overwrote the damaged original | Each store had its own loader that ignored errors | One loader: the original is kept, valid parts are used, a file that could not be read is never overwritten, the problem is reported |
| High | One recording with a malformed `session.json` made the whole recording list fail (w) | Values used without checks | Metadata is checked when read |
| Medium | A failed or full disk while recording was silent; the row count included rows that never reached the disk | Writer errors were swallowed | Dropped rows, write errors and completeness are recorded and shown |
| Medium | A failed save of notes, calibration, limits or an imported session was reported as saved | Save results ignored | Notes and imports are refused with HTTP 507; calibration and limits return `persisted` |
| Medium | Two imports with the same name in one second shared a folder; one damaged dataset hid all others (w) | As above | Folder reserved; each entry is read on its own |
| Low | A killed dataset job left its partial folder for ever | Only a normal end cleaned up | The next generation removes abandoned work folders (exact name pattern, another process, untouched for an hour) |

### Availability

| Severity | Defect | Root cause | Correction |
|---|---|---|---|
| High | **A STOP request waited up to 20.2 s** while 45 first simulation starts were waiting for the models | STOP shared 40 worker threads with every other route, and even its token check needed one | The device STOP has threads of its own, apart from those of the simulation STOP; the token check needs none |
| Medium | A STOP could still wait 1.0 to 1.6 s during a model fit | Python lets a computing thread keep the interpreter for 5 ms per turn | Shorter turns, only while long background work runs |
| Medium | A reply that stalled after its headers left a page waiting for ever, and later polls joined the same dead request | The read timeout covered the headers only | It covers the whole reply |
| Medium | Starting a recording blocked every other request while the previous one was finalized | Disk work on the event loop | Moved to a worker thread |
| Medium | A stalled Copilot answer held the only model slot after the user had left (w) | The read could not be cancelled | Leaving the page aborts the read |

### Wrong or misleading state

| Severity | Defect | Correction |
|---|---|---|
| High | A silent socket or a hung backend left old telemetry shown as live; so did a closed socket with REST answering 500 | Ping after 5 s of silence, 6 s to answer; freshness is cleared when neither source delivers |
| Medium | A Copilot answer that was cut off was shown as a finished answer, although it had never been checked (r) | Shown as an error with Retry |
| Medium | Malformed or truncated model replies ended the Copilot stream with no result (w) | Always a final event that says what happened |
| Medium | Late replies overwrote newer state, or signed out a new session | Late replies are dropped |
| Medium | A benchmark cancelled during its last suite, or whose suites all failed, was reported as completed | Reported as cancelled or failed |
| Medium | The failure of a replaced simulation run paused the new one; simultaneous run requests started several clock threads (8 of 8 in the test); Reset could replay another start than the one loaded | Checked by run; one thread; stored under the lock |
| Medium | A full job queue answered HTTP 500; a wrong dataset spec was accepted and failed later | Both are refused at once with the reason (422) |
| Low | A WebSocket client that was too slow lost events without knowing; a slow sign-in was treated as a rejected token (r) | It receives the current state again; it gets its own close code (4408) and the page retries |
| Low | Background loops hid their failures | Counted, logged once a minute, shown in software health |

### Growth and speed

| Defect | Correction |
|---|---|
| Fitted simulation models, benchmark and training bookkeeping grew without a limit | Bounded |
| Every visit to Pin Mapping left one key listener and one detached page element behind | Removed when the page is left |
| Pin Mapping Studio left a WebGL context behind for each context loss followed by Retry | Released |
| A full 3D rebuild regenerated identical geometry | Shared; see section 7 |
| Several page requests unpacked the whole edge model file to read one field | Cached until the file changes |

## 4. Endurance (wall-clock time)

| | 15 min, old code | 15 min, new code | 30 min, with a browser | 60 min, sustained |
|---|---|---|---|---|
| Wall-clock time | 15.7 min | 15.0 min | 30.5 min | 60.2 min |
| Virtual time simulated | 79 min | 75 min | 154 min | 308 min |
| Process alive at the end / tracebacks | yes / 0 | yes / 0 | yes / 0 | yes / 0 |
| Requests | 5,825 | 5,622 | 10,499 | 20,872 |
| HTTP 5xx or lost requests | 0 | 0 | 0 | 0 |
| Refused requests (422, runner mistake) | 6 | 6 | 9 | 14 |
| Latency p50 / p95 / p99 | 5 / 161 / 459 ms | 4 / 161 / 428 ms | 10 / 264 / 819 ms | 8 / 226 / 1052 ms |
| Recordings started / on disk (with automatic ones) | 20 / 22 | 19 / 38 | 39 / 78 | 78 / 156 |
| Dataset jobs finished / failed | 5 / 0 | 5 / 0 | 10 / 0 | 19 / 0 |
| WebSocket connections lost | 0 | 0 | 0 | 0 |
| CPU, mean (100 % = one core) | 31 % | 29 % | 57 % | 52 % |
| Peak working set | 418 MB | 370 MB | 339 MB | 369 MB |
| Private memory after warm-up: first, last | 578, 578 MB | 581, 585 MB | 590, 624 MB | 578, 620 MB |
| Private memory, fitted slope | 5 MB per hour | 15 MB per hour | 61 MB per hour | 53 MB per hour |
| Threads: first, last, most | 22, 21, 25 | 25, 32, 35 | 30, 32, 42 | 26, 33, 35 |
| Handles: first, last, most | 208, 207, 212 | 220, 235, 239 | 274, 260, 303 | 224, 239, 240 |
| Recording queue, longest | 0 | 0 | 0 | 0 |
| Longest gap between samples (sleep check) | 5.1 s | 5.0 s | 5.2 s | 5.1 s |
| Writes to real data / serial attempts | 0 | 0 | 0 | 0 |

- **The three new-code runs carry the flag "passed: false" (as does the old-code run).** The only reason is the row "Refused requests": the runner asked for a sensor fault without naming a sensor, and
  the backend refused it correctly. The result files were not edited. The runner is corrected (all 9 fault types were then accepted in a separate check); the runs were not repeated.
- **Memory.** Private memory was nearly flat except for one step of 32 MB, at minute 42 of the 60-minute run and at minute 27 of the 30-minute run. The working set did not
  change at that moment, so the memory was reserved, not used. The cause of the step
  is not known, and the old code was not run long enough to compare it.
- **Slow growth, unresolved.** Outside the step private memory grew by about 6 to 18 MB per hour (ESTIMATE from 5-minute medians). The new code grew faster than the old one in
  both 15-minute comparisons (15 against 5 MB per hour here, 15 against 7 in the earlier, discarded pair). The additional threads do not explain all of it, because growth
  went on after their number had settled. One possible reason, not tested: the new code keeps all recordings (38 on disk against 22). The working set at the end was lower than at the start because Windows trimmed it.
- **Threads.** The new code starts about 8 more threads than the old code: fixed-size pools (8 for reading recordings, 3 of the event loop). In the 60-minute run the count
  stayed at 32 to 33 from minute 8 on.
- The 60-minute run submitted 20 dataset jobs: 19 finished and one was still running at the end.
- **Latency did not improve in the 15-minute comparison**: p95 is the same.

**Virtual time is something else.** The simulation clock ran at five times real time in these runs; the virtual seconds are listed separately and are not
endurance. **No 6-hour or 24-hour run was made**, because it was not authorized.

## 5. Load

Old and new code were measured alternately, two rounds each, on an otherwise quiet machine without standby. The new code is the final one.

**STOP while the server is busy** (software response time only; no device was connected; both rounds shown):

| Situation | Old | New |
|---|---|---|
| 45 first simulation starts at once: slowest device STOP | 20,194 and 19,654 ms | 162 and 130 ms |
| the same: p95 | 20,194 and 19,654 ms | 7 and 5 ms |
| the same: STOPs sent | 2 and 2 | 210 and 206 |
| 32 clients reading without pause: device STOP p95 | 78 and 95 ms | 49 and 56 ms |
| the same: simulation STOP p95 | 75 and 93 ms | 134 and 59 ms |

On the old code fewer STOPs could be sent because each one waited.

**Rising number of clients, each sending its next request without pause** (mean of the two rounds):

| Clients | Old: requests/s | Old: p95 | New: requests/s | New: p95 | Failed |
|---|---|---|---|---|---|
| 1 | 234 | 11 ms | 287 | 8 ms | 0 |
| 2 | 238 | 26 ms | 295 | 19 ms | 0 |
| 4 | 226 | 64 ms | 275 | 37 ms | 0 |
| 8 | 196 | 163 ms | 234 | 80 ms | 0 |
| 16 | 179 | 325 ms | 206 | 151 ms | 0 |
| 32 | 160 | 611 ms | 183 | 279 ms | 0 |
| 64 | 135 | 898 ms | 165 | 617 ms | 0 |

- **Sustainable load:** 8 clients that never pause keep p95 below 100 ms (83 and 78 ms in the two rounds), about 230 requests per second. With 16 clients it does not hold.
  A page polls every few seconds, so real use is far below this.
- **Bottleneck:** one CPU core, because Python runs one thread at a time. In an earlier round the server used about 1.1 cores under load. Beyond that, requests wait; none failed.
- **The simulation STOP** did not improve reliably: p95 134 and 59 ms, against 75 and 93 ms before.
- **Clock:** 10x and 50x were held exactly; the maximum was about 150x real time.
- **Job queue:** 26 submissions gave 1 running, 20 queued and 5 clear refusals; all jobs settled within 12 s.

**WebSocket clients with synthetic telemetry at 50 Hz** (mean of the two rounds; each page is sent at most 5 updates per second by design):

| Clients | Connected | Lost | Publication to receipt p95, old / new | API p95 meanwhile, old / new |
|---|---|---|---|---|
| 1 | all | 0 | 190 / 177 ms | 30 / 18 ms |
| 10 | all | 0 | 187 / 191 ms | 34 / 26 ms |
| 25 | all | 0 | 188 / 191 ms | 55 / 32 ms |
| 50 | all | 0 | 191 / 192 ms | 54 / 35 ms |
| 100 | all | 0 | 193 / 194 ms | 72 / 55 ms |

## 6. Failure and recovery

| Injected failure | Result on the new code |
|---|---|
| Process killed during a run, a recording, a dataset job and a benchmark | Restarted in 1.8 s; a WebSocket client was back 1.8 s after the kill. 75 of 80 recorded rows were on disk and recovered; the rest were still in memory. The recording is marked incomplete. |
| Killed 6 times during heavy writing | 126 JSON files, 0 invalid. Two temporary files were left; they are ignored. |
| Graceful stop during a recording | Finalized; 41 of 41 rows on disk |
| 100 clients that vanish without closing | 0 left on the server |
| Restart with 30 connected clients | All 30 reconnected within 0.1 s of the server being ready |
| A command sent over the read-only WebSocket | Refused, connection closed |
| Motion commands after any restart or reconnect | **None was replayed** (backend test, and browser tests with START, SET_SPEED and simulation Run) |
| Activation of the 20 quarantined models, on a copy of the store | 20 of 20 refused; none active |

**After a restart:** recordings, incidents, models, benchmark results and settings are restored, and an interrupted benchmark is marked failed with the reason.
The simulation run, its clock and the list of simulation jobs are reset; an interrupted job disappears from the list.

## 7. Browser and 3D

Headless Chrome with the production build, moving through the pages in both modes, with failed, malformed and slow replies injected.

| Browser run | Rounds | Heap | Heap growth per round, all / second half | Listeners per round, second half | Unexpected errors |
|---|---|---|---|---|---|
| Old build, 5.6 min | 12 | 20.0 to 24.2 MB | 0.37 / 0.14 MB | 2.0 | 0 |
| New build before the last correction, 5 to 6 min | 12 | 20.1 to 25.4 MB | 0.46 / 0.26 MB | 2.0 | 0 |
| The same build, 25.6 min, attached to the 30-minute backend run | 82 | 20.5 to 33.0 MB | 0.11 / 0.10 MB | 2.0 | 0 |
| Final build, 5.7 min | 12 | 19.7 to 25.0 MB | 0.47 / 0.26 MB | **0** | 0 |

- The longer run showed that listeners grew by exactly 2 per round. Cause: each visit to Pin Mapping left one key listener on the document. Corrected, with a test that
  fails without the correction. The old build had the same leak.
- **The heap still grows**, and in the 12-round runs the new build did not grow less than the old one. The correction did not reduce
  the heap growth. What remains is mainly on two pages: about 160 to 180 KB per visit of Pin Mapping and 130 to 160 KB per visit of the Digital Twin (8 visits each). The cause is
  unknown. The final build had no long browser run.
- A killed backend was shown on the page within 34 ms. The page recovered on its own 14.5 s after the new process was started; that includes the start of the backend.

The 3D figures were taken before the listener correction, which only changes what happens when the page is left.

| 3D measurement (RTX 3050, headless Chrome, production build) | Old | New |
|---|---|---|
| Full Pin Studio rebuild, median | 146 ms | 98 ms (alternating old/new, 36 each); 92 ms in a separate run |
| Full Pin Studio rebuild, p90 | 175 ms | 114 ms; 109 ms |
| Draw calls, geometries, textures of the rebuilt model | 436 / 297 / 30 | the same |
| Orbiting the Digital Twin | not measured | 228 fps, p95 frame 4.5 ms, 127 draw calls |
| Orbiting Pin Studio | not measured | 222 fps, p95 frame 8.3 ms, 233 draw calls |

The 150 ms limit of the existing check was not changed. Its intermittent failures are consistent with the old median of 146 ms.
**On the final build the complete existing check passed in 3 of 3 runs (56 of 56 checks each)**, with rebuild medians of 90, 97 and 93 ms.

## 8. Data protection

Before the phase, `backend/data`, `backend/sessions`, `backend/torqva/data` and `sessions` were copied and every copy was verified by SHA-256. After the last
test run every file was compared again: **3,455 files, 0 changed, 0 missing, 0 added.** No measurement run recorded a write to a real data directory or an attempt to open a
serial port. The backups are kept outside the repository.

All 20 contaminated models are still quarantined, none is active, and the warnings are unchanged.

## 9. New: software health

`GET /api/torqva/health/software` (viewer) reports the state of the backend process: requests, latency, recent server errors, WebSocket clients, background
loops, jobs, queues, clock, models, stores with problems, memory and threads. It never describes the motor and blocks nothing. There is no page for it yet.

The reliability scripts are in `scripts/testing/reliability/` (see its README) and `frontend/e2e/reliability-*.mjs`. The ordinary test suite does not collect them.

## 10. Verification

| Check | Result |
|---|---|
| Backend tests, final backend code | 2,806 collected, 2,806 executed: 2,805 passed, 0 failed, 1 skipped (POSIX permission bits do not apply on Windows) |
| Frontend tests, final code | 1,043 passed in 87 files |
| Production build | succeeds |
| Repository integrity | 0 errors, 16 items listed for manual review; its own tests pass (53) |
| Firmware tests and builds | not run in this phase; no firmware file was changed |

New regression tests are in `backend/tests/test_torqva_p3_*.py`, `frontend/src/tests/reliability_*` and one case in `torqva_copilot_ux.test.jsx`.

### Tests that were called flaky

| Test | Finding |
|---|---|
| Firmware deployment "never comes back" | **Not reproduced** in 7 runs. Cause unknown. Nothing was changed. |
| Recovery benchmark | Not reproduced in 3 runs |
| 3D rebuild time | Real: the work took close to the limit. Made faster; the original check now passes 3 of 3 runs. |
| New clock-thread test of this phase | Found at the checkpoint: it also counted the clock thread of an earlier test, so it failed in one file order. Test corrected; it still fails on the old code. |
| New full-queue test of this phase | Found at the checkpoint: 1 failure in 12 runs, because it did not wait until the first job had left the queue. Test corrected (12 of 12 passes); it still fails on the old code. |
| Simulation job concurrency | Already corrected in Phase 2; 3 of 3 runs passed |

## 11. Limitations and open points

- **The latency target (p95 below 100 ms) is NOT met under the endurance workload.** 12 of 28 routes met it (10 on the old code) and p95 over all requests was 161 ms on both. The median is below 100 ms for 26 of 28. `/diagnostics/overview` is the slowest (median 244 ms, p95 1.5 s) and did not get faster: it recomputes the analysis for every new sample.
- **Backend memory** grows slowly and shows one step of 32 MB; both unexplained (section 4).
- **Browser memory** grows slowly on both the old and the new build (section 7). The cause was not found, so "no leak" is not claimed.
- **3D:** leaving a 3D view while its context is lost, with the context restored afterwards, keeps one extra WebGL context per view. That one check fails. Shader handles also grow by about 26 for each time the twin is opened.
- **Not reproduced (from reading):** in the simulation pipeline a window without a valid score counts towards clearing an anomaly. Changing it would change detection results, so it was left for a decision.
- **Interrupted simulation jobs** vanish from the list after a restart instead of being shown as interrupted.
- **The cache of fitted models on disk** has no size limit.
- **A Copilot Stop** while a model is still loading takes effect only at the timeout.
- **NOT VERIFIED:** a real Ollama model, any real device or telemetry, Intel graphics, 6-hour and 24-hour runs, real power loss, a really full disk (simulated in tests).
- Three files `backend/data/torqva_*.tmp` from an earlier phase are still there; they were not touched.
- Hardware findings from earlier phases stay open in `docs/reports/MOTOR_SAFETY_OPEN_ITEMS.md`.

Mistakes made during this phase, for the record:
- The first two baseline runs used a faulty workload (a missing route, invalid job specs, unknown fault names). They were discarded and repeated.
- The final endurance runs still contained one wrong request: `sensor_dropout` without a sensor. The backend refused it (422) as it should, and the runner marked those runs as not passed.
- The display was not held on during the endurance runs (section 2).
- The first "new code" load figures were taken while Windows was in Modern Standby. They were discarded and repeated.
- The first version of the separate STOP threads was shared by the device STOP and the simulation STOP, so a blocked simulation could delay the device STOP. Found in review, reproduced by a test, corrected.
- A first version of the shorter interpreter turns was permanent and doubled p95 with 32 or more clients. It was found by the load test and limited to background work.

## 12. Raw results and files

The raw results are kept outside the repository, in a folder `Torqva-data/phase3` next to it, with `SHA256SUMS` and `PROVENANCE.md`.


**Modified (48):**

- `backend/main.py`
- `backend/tests/test_torqva_feature_audit.py`
- `backend/torqva/access/device_keys.py`
- `backend/torqva/api/device_routes.py`
- `backend/torqva/api/diagnostics_routes.py`
- `backend/torqva/api/recording_routes.py`
- `backend/torqva/api/routes.py`
- `backend/torqva/device/calibration.py`
- `backend/torqva/device/hardware_watch.py`
- `backend/torqva/device/provisioning.py`
- `backend/torqva/device/saved_networks.py`
- `backend/torqva/edge_ai/evidence.py`
- `backend/torqva/edge_ai/lifecycle.py`
- `backend/torqva/edge_ai/registry.py`
- `backend/torqva/intelligence/benchmark.py`
- `backend/torqva/intelligence/copilot.py`
- `backend/torqva/intelligence/copilot_models.py`
- `backend/torqva/intelligence/diagnostics.py`
- `backend/torqva/intelligence/incidents.py`
- `backend/torqva/intelligence/investigation.py`
- `backend/torqva/intelligence/learning_hub.py`
- `backend/torqva/intelligence/prediction.py`
- `backend/torqva/intelligence/recommendation.py`
- `backend/torqva/intelligence/recordings.py`
- `backend/torqva/intelligence/recovery.py`
- `backend/torqva/intelligence/references.py`
- `backend/torqva/intelligence/snapshots.py`
- `backend/torqva/safety/device_config.py`
- `backend/torqva/service.py`
- `backend/torqva/sim_model_store.py`
- `backend/torqva/simulation/clock.py`
- `backend/torqva/simulation/datasets.py`
- `backend/torqva/simulation/jobs.py`
- `backend/torqva/telemetry/events.py`
- `backend/torqva/telemetry/recording.py`
- `backend/torqva/telemetry/recording_workspace.py`
- `docs/architecture/API_REFERENCE.md`
- `frontend/src/app/TorqvaApp.jsx`
- `frontend/src/hardware/hwUtil.js`
- `frontend/src/hardware/pin3d/engine.js`
- `frontend/src/hardware/pin3d/parts.js`
- `frontend/src/pages/simulation/engineLab.jsx`
- `frontend/src/shared/api.js`
- `frontend/src/shared/copilot/Copilot.jsx`
- `frontend/src/shared/recordingApi.js`
- `frontend/src/telemetry/useDeviceStream.js`
- `frontend/src/tests/torqva_copilot_ux.test.jsx`
- `scripts/testing/p2c_snapshot_data.py`

**New (25):**

- `backend/tests/test_torqva_p3_ai_engines.py`
- `backend/tests/test_torqva_p3_copilot.py`
- `backend/tests/test_torqva_p3_datasets.py`
- `backend/tests/test_torqva_p3_jobs_clock.py`
- `backend/tests/test_torqva_p3_model_store.py`
- `backend/tests/test_torqva_p3_recorder.py`
- `backend/tests/test_torqva_p3_recording_io.py`
- `backend/tests/test_torqva_p3_service_health.py`
- `backend/tests/test_torqva_p3_stores.py`
- `backend/torqva/api/software_health.py`
- `backend/torqva/shared/interpreter.py`
- `backend/torqva/shared/loop_health.py`
- `docs/reports/software-reliability-v1/REPORT.md`
- `frontend/e2e/reliability-3d.mjs`
- `frontend/e2e/reliability-browser.mjs`
- `frontend/e2e/reliability-lib.mjs`
- `frontend/src/hardware/pin3d/roundedBox.js`
- `frontend/src/tests/reliability_3d.test.js`
- `frontend/src/tests/reliability_network.test.jsx`
- `scripts/testing/reliability/README.md`
- `scripts/testing/reliability/endurance.py`
- `scripts/testing/reliability/harness.py`
- `scripts/testing/reliability/isolated_backend.py`
- `scripts/testing/reliability/recovery.py`
- `scripts/testing/reliability/stress.py`
