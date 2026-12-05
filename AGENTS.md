# TORQVA: instructions for coding agents

TORQVA is an ESP32-S3 + BTS7960 motor rig with a Python/FastAPI backend and a React/Vite cockpit. The control architecture is **direct manual control**:
an authenticated operator sends START, STOP, SET_SPEED, SET_PWM and SET_RAMP; the backend validates and forwards them; the firmware validates again and
enforces the equipment protections. See `docs/architecture/CONTROL_ARCHITECTURE.md`.

## Hard rules (they outlive any task)

1. **Hardware.** Never open a serial port, operate the motor, flash firmware or run an OTA deployment unless the owner explicitly tells you to in this session.
   Firmware is compiled (`pio run -e <env>`) and tested natively (`pio test -e native`) only. Backend tests never scan or open real ports.
2. **No fabricated evidence.** Never invent a measurement, a benchmark number or a scientific result. Say NOT VERIFIED when you did not verify it.
3. **Protections stay.** Do not weaken or bypass current, voltage, temperature, overspeed, RPM-loss or heartbeat protection, authenticated commands, or the
   reliable STOP. Do not change calibration, controller gains, pin mappings or physical limits as a side effect of other work.
4. **Do not weaken a test** to make it pass. A test that pins a design that was deliberately removed is changed with the evidence stated in the commit message;
   a test of behaviour that remains is fixed in the code.
5. **Git.** No force-push, no push without the owner's instruction, no remote repository settings changes. Do not commit `graphify-out/`, `backend/data/`
   runtime files, secrets or generated build output.
6. **Port 8000 is the owner's running backend.** Never stop it. Use another port (for example 8012) for your own runs.
7. **Scratch scripts write real data.** A probe that does not run under pytest writes `backend/data`. Point it at a temporary directory with the
   environment variables the tests use, or use a throwaway rig.

## The No-Legacy policy

One architecture at a time. When a design is replaced, remove the old one in the same change: code, tests that pinned it, documentation, imports.
Read `docs/architecture/NO_LEGACY_POLICY.md` before deleting or adding anything that looks like a leftover, and
`docs/architecture/COMPATIBILITY_REGISTER.md` for what is kept on purpose (wire names of deployed firmware, the simulation, historical evidence).
Never delete something because of its name, age, a missing text-search hit or a static-analysis report: find real callers first, print the definition,
and ask when the evidence is not conclusive.

Run the repository checks before you finish:

```text
python scripts/check_repo_integrity.py                       # static; 0 errors required
python -m pytest backend/tests/test_repo_integrity.py -q     # tests of the check itself
```

If the check flags something intentional, fix the code or document first; add an entry to `scripts/integrity_allowlist.json` only with a written reason.

## Commands

| What | Command |
|---|---|
| Backend tests (all) | `python -m pytest backend/tests -q` (about 12 minutes; needs the Edge AI toolchain in `backend/requirements-edge-ai.txt`: torch, onnx, onnxruntime, scipy, scikit-learn) |
| Firmware host tests | `cd firmware && python -m platformio test -e native` |
| Firmware-in-the-loop binary | `cd firmware && python -m platformio run -e fitl` (rebuild it after `pio test -e native`, which deletes it, or the p14 and p18 tests skip silently) |
| Frontend tests and build | `cd frontend && npx vitest run && npx vite build` |
| Dev run | `npm run dev` from `frontend/` (backend on 8000, Vite on 5173); `--sim` for no hardware |
| Windows | Run Python with `PYTHONUTF8=1`. Use the file tools for scripts that contain backslashes; shell heredocs mangle them (a `\b` can become a 0x08 byte). |

## Layout

`backend/torqva/` api, control, device, telemetry, safety, access, analysis, intelligence (Copilot, RAG, the nine intelligence pages), edge_ai,
incident_pipeline (simulation incident loop: gate, supervisor, dispatcher), simulation, research. The Diagnostic Workflow is `analysis/workflow.py`; its physical side commands through the bridge. `firmware/lib/torqva_core/` is the shared firmware core; `firmware/src/` is the board
entry point. `frontend/src/` pages, control, device, telemetry, shared (charts, 3D twin). `docs/` architecture, hardware, testing, reports, history.
Details: `docs/architecture/REPOSITORY_STRUCTURE.md`.

## The code graph

`graphify-out/` holds a code knowledge graph; the rules for using and rebuilding it are in `CLAUDE.md`. Read `GRAPH_REPORT.md` and query through the CLI
before opening source, never load `graph.json` whole, and do a clean rebuild after deleting or renaming a code file.
