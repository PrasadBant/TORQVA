# Simulation Engine V2: reliability, performance and memory

Engine `physics-2.1.0` (bench ramp default 300 %/s, firmware-derived protection thresholds), working tree of 21 Dec 2026 (uncommitted). All numbers are **simulation measurements on this laptop**, not physical validation.
Nothing here opened a serial port, commanded a motor, started a server or wrote `backend/data`: probes use the test suite's isolation environment (`PYTEST_CURRENT_TEST`, temporary state and dataset directories), and the device bridge's `request_command` is replaced by a recorder (0 calls in every run).

**Machine and conditions.** 11th Gen Intel Core i5-11400H, 6 cores / 12 logical, 15.7 GiB RAM, Windows 11 (10.0.26300), Python 3.13.12. Plugged in for the reliability probe (`on_battery: false`); power state was NOT RECORDED for the other runs. The coordinator stated nothing else heavy was running; each probe was run alone, one after another.
The Phase A run of the reliability probe happened while other agents were using the machine; its timings were noisy and are superseded by the numbers below (its hashes and memory figures were the same).
Raw outputs: `evidence/phase2_reliability_probe_physics-2.1.0.json`, `evidence/phase2_benchmark_engine_physics-2.1.0.json`.

## 1. Tests (`backend/tests/test_torqva_sim_reliability.py`)

Re-run on the final tree: **9 passed in 42.4 s** (alone). Together with `test_torqva_sim_service_engine` (first), `sim_clock`, `sim_experiments` and `sim_datasets` on the earlier 2.1.0 tree: 114 passed in 98 s. Bounds in the tests leave wide margins over the measurements below; a leak injected on purpose
(40 KB per reset, or one thread per reset) made the reset test fail.

| Test | Property |
|---|---|
| `test_fifty_reset_cycles_keep_traced_memory_and_threads_flat` | 50 load+step+reset cycles: traced memory growth under 512 KiB, no new thread |
| `test_memory_of_a_run_is_released_by_a_reset` | more than 90 % of a 600-window run's traced memory returns after a reset |
| `test_all_thirteen_templates_load_back_to_back_and_step` | every template loads, steps, windows one second apart, no clock error, no new thread |
| `test_pause_resume_and_single_step_semantics_through_the_clock_api` | step on paused, time frozen while paused, resume without a gap or repeat, step while running pauses, clamp at the scenario end, reset |
| `test_a_run_at_maximum_rate_stops_itself_at_the_scenario_end_and_never_advances_beyond` | run ends PAUSED at the duration; a further step does not move time |
| `test_window_hashes_are_identical_at_1x_10x_50x_maximum_stepped_and_headless` | same window hash at every rate, stepped, scripted clock (fake time), and headless values equal to 6 decimals |
| `test_batch_job_cancellation_ends_the_work_and_the_worker_threads` | dataset and sweep jobs cancel; a queued job never starts; no files left; workers end after manager shutdown |
| `test_clock_shutdown_ends_the_clock_thread` | clock thread ends |
| `test_nothing_reached_the_physical_bridge` | 0 bridge calls |

## 2. Reliability probe (`scripts/simulation/reliability_probe.py`, tracemalloc on for resets, templates and release)

| Measurement | Result |
|---|---|
| 50 reset cycles (30 windows each) | traced memory 1.942 MB after warm-up, 1.961, 1.962, 1.960, 1.973, **1.968 MB** after 10, 20, 30, 40, 50 cycles: growth 0.026 MB. RSS 133.2 MB to 131.1 MB (-2.06 MB). `threading.active_count()` 1 throughout (delta 0). 30.0 s wall under tracemalloc |
| 13 templates back to back (30 windows each) | all 13 stepped 30 of 30, state PAUSED, no error; thread delta 0; 7.19 s wall under tracemalloc (about 0.55 to 0.6 s per template) |
| Memory released by a reset | 1 200 windows: traced 1.986 MB before, 9.101 MB after (**6.07 KB per window**), **1.983 MB after reset** (released 100 %). RSS 136.9 MB after the run, 131.3 MB after reset |
| Window hash, 40-window `rotor_imbalance` scenario | stepped one by one, burst of 7, 10x, 50x, maximum: all `b248e998b5f3dd37`. 1x real-time clock, first 6 windows: `a40ce63094acfcf8`, identical to the first 6 windows of the others. Headless runner rpm, vib_rms, housing equal the live values to 6 decimals |
| Wall time of those runs | 10x: 4.17 s for 40 windows; 50x: 0.94 s; maximum: 0.45 s; 1x: 6.05 s for 6 windows |
| Dataset job cancelled at 3.0 % progress | cancel to finished 0.003 s, status CANCELLED; the queued second job CANCELLED without starting; 0 files left in the datasets directory; threads 2 before, 3 while running, 3 after cancel (the idle worker stays by design), 2 after the manager's shutdown; no new thread alive afterwards |
| Clock thread after `shutdown()` | not alive |
| Bridge calls | 0 |

RSS differs between probe runs (about 54 MB in the Phase A run, about 131 MB here at the same point). The cause was not investigated (NOT VERIFIED); the traced-memory figures, which are what the tests bound, agree between the runs to within 0.03 MB.

## 3. Performance (`scripts/simulation/benchmark_engine.py`, defaults, 6 virtual hours)

| Measurement | Result |
|---|---|
| One headless run, healthy, 600 virtual s | 1.416 s wall: **423.6x** real time |
| One run with several faults | 1.993 s: **301.1x** |
| Batch of 8 scenarios, 2 400 virtual s | sequential 7.157 s (335.3x); 2 worker processes 4.415 s (543.6x); process results identical to sequential: true |
| Determinism, 3 repeats of 300 s | identical hash `31c4db71...` |
| Dataset generation, 12 experiments of 180 s | 6.228 s: 1.93 experiments/s, 346.8 windows/s; 540 080 bytes |
| Headless 6 virtual hours, rows streamed, tracemalloc on | 281.2 s wall (76.8x, slowed by tracemalloc); tracemalloc peak 1.51 MB; RSS 55.8 to 56.6 MB (+0.9 MB); checkpoints flat at 57.7 to 57.8 MB RSS and 0.68 MB traced; 21 600 rows and 21 600 labels streamed |
| Engine parameter hash | `3981d5c23fe4d34405ed667f94c31745fdce307f3708daf9487fe4940038768e` |

### Live clock at maximum rate (`max_rate_probe.py`, `SimulationService` + `SimClock`, rate 0, 30 s wall each, no tracemalloc)

| Template (duration 21 600 s, STOP stage removed) | Virtual s in 30.0 s wall | Rate | Clock's own achieved-rate reading | lagging / error |
|---|---|---|---|---|
| healthy_baseline | 4 569 | **152.3x** | 150.3x | false / none |
| rotor_imbalance | 4 084 | **136.1x** | 130.2x | false / none |

(Engine `physics-2.0.0`, from the Phase 1 report: 152x and 145x; the clock's own readings 156x and 133x.)

### Live 6 h run memory (`live_memory_probe.py . 7`, one live bench run without a scenario, tracemalloc on, stops at the 6 h cap)

| Virtual time | RSS | Traced | Windows held (buf / scores / device) | Wall |
|---|---|---|---|---|
| 600 s | 125.4 MB | 4.37 MB | 600 | 8.0 s |
| 3 600 s | 159.7 MB | 21.53 MB | 3 600 | 45.5 s |
| 10 800 s | 208.2 MB | 47.76 MB | 10 800 | 141.6 s |
| **21 600 s (cap)** | **302.1 MB** | **87.19 MB** | 21 600 each | 287.0 s |

After a reset in the same run: traced **0.11 MB**, `buf` 0. `/status`-style state JSON stayed 16.3 to 16.4 KB at every checkpoint. Bridge calls 0. Slope: about 4.0 KB of traced memory per simulated second (87.19 MB over 21 600 s).
Phase 1 (`physics-2.0.0`, same probe): 76.6 MB traced and 264 MB RSS at the cap, 0.4 MB after reset; the 2.1.0 run holds 10.6 MB more traced memory at the cap. The cause of that difference was not investigated. The 6 h run took 287 s wall (about 75x) because tracemalloc was on; the untraced live rates are the table above.

## 4. Not measured

* Browser-level behaviour at 10x on 2.1.0 (the Phase 1 browser check was on 2.0.0; no browser was used in this phase).
* Power state (battery or plugged in) for the benchmark, max-rate and live-memory runs.
* The cause of the RSS difference between probe runs and of the 10.6 MB larger live-run history on 2.1.0.
* Anything on physical hardware. All of this is simulation.
