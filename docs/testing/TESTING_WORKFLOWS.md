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

## Operating-system sandbox

`scripts/testing/sandbox.py` makes Windows refuse writes. It is the barrier for what the write guard above cannot see: programs that are not Python (`cmd`, PowerShell, git, node) and native libraries
(DuckDB, PyArrow). The guard stays on: it also records the Python refusals that an engine catches.

**What it protects.** Every normal file and folder, so the real data folders, the repository and your profile. No label or permission of an existing folder is changed.

**How it works.** The command gets a Low integrity token (Mandatory Integrity Control; no administrator). Unlabelled files are Medium, and a Low process cannot write to them. Children inherit the token.
Only the scratch folder that the sandbox creates is labelled Low, and `TEMP`, `TMP` and `TMPDIR` point into it. Only the three standard handles are inherited. A Job Object ends the whole process tree.
Before the command runs, a Python child must be refused in a normal folder and succeed in the scratch; otherwise nothing runs (exit code 125).

**In the workflows.** On Windows `run_all_checks.py` runs the backend, collection, frontend, build and integrity checks in the sandbox. `--no-sandbox` turns it off and says so.

* The parent process writes the logs. `backend.xml` is written in the scratch and copied to the log folder afterwards.
* The production build goes to the scratch: **`frontend/dist` is not rebuilt**. Run `npx vite build` in `frontend/` when the backend must serve a new build.
* Vite and Vitest get a generated config in the scratch that imports `vite.config.js`. Vitest reports that `cache.dir` is deprecated; this is expected.
* The fitted models persist in the Low folder `%TEMP%\torqva-sandbox-models`, separate from the unsandboxed cache. Deleting it is safe.
* The native, release (browser, stress, recovery, endurance) and `--e2e` steps run **outside** the sandbox.

**By hand.**

```text
python scripts/testing/sandbox.py -- python -m pytest backend/tests/<file> -q -p no:cacheprovider
python scripts/testing/sandbox.py --scratch %TEMP%\my-run -- <command...>     # keeps the scratch; it must not exist yet, or be one made this way
```

**Limits.**

* Windows only. There is no POSIX version; `available()` is False there.
* It does not restrict reading, the network, serial ports or other devices. It is no substitute for the hardware rules in `AGENTS.md`.
* A refusal in a program that is not Python leaves no record. If that program ignores the error, the run does not show it.
* Places that are already labelled Low stay writable, for example `%USERPROFILE%\AppData\LocalLow`.
* A server already running outside the sandbox can be asked to write on a sandboxed process's behalf.
* Commands that must write the repository or your profile fail: `graphify update`, `platformio run`, `npm install`.
