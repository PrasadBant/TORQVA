# Testing workflows

One script, `scripts/development/run_all_checks.py`, runs three workflows. Run it from the repository root with `PYTHONUTF8=1` on Windows. `--plan` prints what a workflow would run.

| Workflow | Command | What it runs | What it proves |
|---|---|---|---|
| Fast development | `python scripts/development/run_all_checks.py fast` | Backend test files that you changed or that name a changed module, four smoke files, the frontend tests related to changed files, the integrity check | Nothing about the rest of the system. **It is not a regression run.** |
| Complete regression | `python scripts/development/run_all_checks.py` | Every backend test, every frontend test, the production build, the integrity check, the backend and the frontend side by side | Every collected backend test has exactly one result |
| Release verification | `python scripts/development/run_all_checks.py release` | The complete regression; then, one at a time, the browser 3D lifecycle, stress, crash recovery and a 60-minute endurance run | The above, plus behaviour under load, after a crash and over time |

The fast workflow is fast for a small change; for one that touches many modules it approaches the complete regression.

Use the fast workflow while you edit, the complete regression before you commit, and the release verification before a release. Add `--native` for the firmware host tests: they
delete the host binaries the backend tests need, so the script runs them last and rebuilds the binaries.

## Before a complete regression

* The Edge AI toolchain in `backend/requirements-edge-ai.txt` and the frontend packages are installed.
* `firmware/.pio/build/fitl/program.exe` and `edge_host/program.exe` exist. The script stops with the build command when they do not, because about 30 tests would skip.
* To prove that a run wrote nothing to the real runtime data, run `python scripts/testing/p2c_snapshot_data.py save <file>` before it and `... diff <file>` after it.

## How the complete regression stays honest

* The script collects the backend tests a second time without xdist and compares the list with the results. A test without a result, or with two, fails the run.
* No result is cached. Skipped tests are listed with their reason in the log.
* A failed check keeps its full log and its last lines are printed. There are no automatic retries.

## Workers and memory

The backend suite uses pytest-xdist with `--dist loadgroup`. The script chooses the workers from the cores and the free memory (about 0.4 GB for each worker, after 2.5 GB for the frontend checks); `--workers N` overrides it.
The slowest modules are listed in `backend/tests/conftest.py` so that they start first. Those lists are scheduling hints: a wrong one costs time and never changes a result.

## Models the tests reuse

Fitting the simulation models takes 8 to 50 s, and every `SimulationService` needs them. The tests share one cache in the temp folder `torqva-test-models` (`TORQVA_TEST_MODEL_CACHE` moves it).

* The product's own store validates each entry: the key contains the engine version, the feature contract, the numpy version and a hash of the fitting source, and the payload has a SHA-256.
  A change of the fitting code therefore refits.
* `backend/tests/test_torqva_p5_model_cache.py` fits both model sets without the cache on every complete run and compares every number with the cached ones.
* Tests of the store use their own empty folder. Deleting the shared folder is always safe: the next run fits again.

## Real data

`backend/torqva/write_guard.py` refuses every write below `backend/data`, `backend/sessions`, `backend/torqva/data` and `sessions` for the whole test session, its workers, plugins, threads and
child Python processes that import `torqva`. A refused write fails the run and is printed as `WRITE TO REAL DATA REFUSED`, even when the code caught the error. A probe outside pytest can protect
itself with `write_guard.arm(<log file>)` before it builds anything.
