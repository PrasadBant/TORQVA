# Reliability runner

Measures the real backend under load, over time and through crashes. It is separate from the test suite: nothing here is collected by pytest.

Every script starts its own backend through `isolated_backend.py`: all storage goes to a throw-away directory, a write to the real data directories is refused
and logged as a violation, no serial port can be opened, and ports 8000, 5173, 8012 and 5181 are refused. Results are JSON files; write them outside the
repository. `--repo <checkout>` runs the same work against another version for a before/after comparison.

| Script | What it does | Time |
|---|---|---|
| `endurance.py --minutes N --out F` | A seeded mixed workload: runs, faults, resets, recordings, exports, dataset jobs, page polling, WebSocket clients. N is wall-clock time; virtual time is reported apart. | N min |
| `stress.py --out F [--only stop,api,ws,clock,jobs]` | STOP latency while the server is saturated, then rising numbers of HTTP and WebSocket clients, the clock at its limit, a full job queue | about 3 min |
| `recovery.py --out F [--only crash,kills,graceful,websocket]` | Kill during a run, a recording, a dataset job and a benchmark; repeated kills during writes; graceful stop; vanished, invalid and reconnecting clients | about 2 min |

Browser counterparts: `frontend/e2e/reliability-browser.mjs` and `frontend/e2e/reliability-3d.mjs`.

The scripts keep Windows awake while they run. Run one at a time on an otherwise idle machine, or label the latency figures as contended.
`TORQVA_DATA_DIR` and the other storage variables are set by the scripts; never point `--state` or `--learning-copy` at `backend/data`, use a copy.
