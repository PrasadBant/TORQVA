# Compatibility register

Things that look like leftovers of a retired design but are kept on purpose. An item stays here only while it has a reason, an owner and a
removal condition. If a condition is met, remove the item and its row in the same change. See the [No-Legacy policy](NO_LEGACY_POLICY.md).

Status words follow the policy: **REQUIRED COMPATIBILITY** (something outside this repository depends on it), **ACTIVE** (live behaviour with a
misleading name), **HISTORICAL** (evidence that must not be deleted), **UNCERTAIN** (needs the owner's decision).

## Wire protocol with deployed firmware

The firmware image on a rig (3.2.6 on RIG-1) cannot be changed by a software cleanup, so the backend must keep speaking its protocol. The firmware
source was not edited by the cleanup, so `TORQVA_SRC_HASH` of the source equals the baseline fingerprint.

| Item | Where | Status | Why it stays | Owner | Removal condition |
|---|---|---|---|---|---|
| `RESET_ESTOP` command | `firmware/lib/torqva_core/control/commands.h` (`CmdType`), `backend/torqva/control/manual.py`, `backend/torqva/device/wire_protocol.py` | REQUIRED COMPATIBILITY | `CmdType` is a positional enum; removing a member renumbers every later command (`SET_PWM`, `SET_RAMP`, RFID commands) and breaks a deployed device. | firmware owner | The next protocol version bump that renumbers `CmdType`, flashed to every rig. |
| `EMERGENCY_STOP` safety state string | firmware status frame; `backend/torqva/device/firmware/firmware.py`, `frontend/src/shared/twinPhysMap.js` | REQUIRED COMPATIBILITY | The firmware still reports this state for a protective trip; the UI must display it. It is not an E-stop input: none is configured (`ESTOP_INPUT = UNCONFIGURED`). | firmware owner | Firmware renames the state and is reflashed. |
| `blk`, `fm`, `es` status fields | `firmware/lib/torqva_core/communication/protocol.cpp`, `backend/torqva/device/wire_protocol.py` | REQUIRED COMPATIBILITY | Emitted by deployed firmware; the parser validates and carries them. `fm` is the fault mask whose bit numbers are part of the wire. | firmware owner | Protocol version bump. |
| `TripReason` values 4 and 11 | `firmware/lib/torqva_core/safety/safety.h` | REQUIRED COMPATIBILITY | Retired reasons (`TEMP_RISE`, `EXTERNAL_ESTOP`). Their numbers are never emitted and never reused so the fault-mask bits stay stable. | firmware owner | Protocol version bump. |
| `q` quality-mask bit 3 | `firmware/lib/torqva_core/communication/protocol.h` | REQUIRED COMPATIBILITY | Formerly the ambient probe; reserved and always clear. | firmware owner | Protocol version bump. |
| Start gate named `interlock` (`start_interlock_reason`, `StartInterlockInputs`) | `firmware/lib/torqva_core/safety/interlock.{h,cpp}`, `firmware/lib/torqva_core/shared/device.cpp` | ACTIVE | Not the retired interlock architecture: it is the firmware's fail-closed start gate (authenticated live session, registered watchdog, no latched trip, valid Hall/current/voltage feedback, motor supply present, fresh data). Optional sensors never gate a start. It is a genuine protection; do not delete it because of its name. | firmware owner | Never, unless the protections it enforces move elsewhere. |
| `DeviceConfig.relaxed_interlocks` | `firmware/lib/torqva_core/shared/device.{h,cpp}`, `firmware/src/main.cpp`, firmware tests, `fitl` | ACTIVE | Host simulation, `fitl` and several native tests construct the device with it set. The motor builds also set it, together with `direct_mode`, which re-imposes the session gate on commands; `handle_ota` consults it alone (open finding 1 in `docs/architecture/OPERATING_LIMITS.md`, not changed here). | firmware owner | The OTA gate no longer depends on it and the owner decides whether host simulation still needs it. |
| `TORQVA_SRC_HASH` | `firmware/tools/src_hash.py` | ACTIVE | Hash of `platformio.ini`, `src/` and `lib/torqva_core`. Any edit there (even a comment) changes it, so the binary on a rig stops matching its source. | firmware owner | n/a (keep). Edit firmware source only when a new image will be built and deployed. |

## Simulation

| Item | Where | Status | Why it stays | Owner | Removal condition |
|---|---|---|---|---|---|
| Simulated device e-stop and trip latch | `backend/torqva/simulation/`, `backend/torqva/analysis/incident.py`, `backend/torqva/analysis/pipeline.py` | ACTIVE | The simulator models what the firmware does so incident, prediction and recovery research is realistic. It never drives hardware. Removing it changes simulated results that the evaluation reports cite. | backend owner | The simulator is redesigned and the evaluation re-run. |
| `incident_pipeline`: `gate.py`, `supervisor.py`, `dispatch.py` (the simulation incident loop) | `backend/torqva/incident_pipeline/`, used by `analysis/pipeline.py`, `service.py`, `analysis/workbench.py`, `analysis/attestation.py` | ACTIVE | They drive the simulated incident, intervention, recovery and evaluation pages. The supervisor has no hardware mode (removed: nothing could reach it). Physical commands never pass through them. | backend owner | The simulation incident loop is retired. |
| `incident_pipeline/workflow.py` (Diagnostic Workflow, both modes) | `backend/torqva/incident_pipeline/workflow.py`, routes `/workflow/*`, `frontend/src/pages/workflow/` | ACTIVE | Its simulation side uses the orchestrator and supervisor. Its PHYSICAL side sends SET_SPEED and STOP through `DeviceBridge.request_command` (direct-control path, `diagnostic_guard`), not through the supervisor. The name `incident_pipeline` fits the first three files better than this one; moving it is a separate, pure-move change. | backend owner | The page is retired, or the module is moved. |
| Ambient temperature in the simulator | `backend/torqva/simulation/sim.py`, `analysis/detection.py`, `analysis/prediction.py` | ACTIVE | A simulated environment variable for the thermal model. Physical hardware has no ambient sensor and no ambient channel anywhere on the physical path. | backend owner | The thermal model no longer uses it. |
| Lab session purpose `commissioning` | `backend/torqva/analysis/lab.py`, `frontend/src/pages/simulation/lab.jsx` | ACTIVE | A persisted value in saved lab sessions; a rename needs a data migration. It is a label, not a gate. | backend owner | A migration of saved lab records is scheduled. |

## Data, documents and evidence

| Item | Where | Status | Why it stays | Owner | Removal condition |
|---|---|---|---|---|---|
| Readers for older recording schemas | `backend/torqva/telemetry/recording*.py`, `backend/torqva/intelligence/recordings.py` | ACTIVE | Recordings are evidence; files written by earlier schemas (including an `ambient_temp` column) must remain readable. | backend owner | Never, unless the recordings are migrated. |
| `docs/history/`, `docs/reports/`, `docs/eval/` | docs | HISTORICAL | Research evidence, measurements and decisions. `docs/reports` and `docs/hardware/TORQVA_HARDWARE_READINESS.md` are also Copilot retrieval ground truth, so they are annotated, not deleted. | project owner | Never. |
| `docs/reports/physical_validation/baseline_snapshot_20261202/` | docs | HISTORICAL | A tracked copy of the source taken before physical validation. A recovery baseline. | project owner | Never. |
| `docs/hardware/TORQVA_WIRING.md` | docs | HISTORICAL | Early wiring plan; carries a banner saying it is not the installed wiring. | hardware owner | Superseded by a verified wiring record. |
| `docs/reports/MOTOR_SAFETY_OPEN_ITEMS.md` (and the Wi-Fi report line that repeated its claim) | docs | HISTORICAL | The 27 Nov 2026 record. Its `heartbeat_timeout_ms = 0` claim matches no line of the current source (`firmware/src/main.cpp` sets 2000 ms and nothing at runtime changes it). It carries a superseded banner and is kept as the record of that day; the current statement, with the layers, the per-limit values and what is not verified on the board, is `docs/architecture/OPERATING_LIMITS.md`. | firmware owner | Never removed (history); the banner stays. |

## Build profiles and tooling

| Item | Where | Status | Why it stays | Owner | Removal condition |
|---|---|---|---|---|---|
| OTA LED bench profiles `esp32s3_ota_led_v100`, `v110`, `v111`, `v112` | `firmware/platformio.ini`, `docs/testing/TORQVA_OTA_LED_BENCH_TEST.md`, `backend/tests/test_torqva_p18_firmware_bringup.py`, `backend/torqva/device/firmware/compiler.py`, `frontend/src/device/wirelessWorkspace.jsx` | ACTIVE | An OTA test needs two distinct versions (N to N+1), and each of these is a reproducible build of something the procedure records: 1.0.0 to 1.1.0 (the first update, 500 ms to 100 ms blink, performed on RIG-1), 1.1.0 to 1.1.1 (adds the Wi-Fi link, performed), and 1.1.2 (the USB-output fix; 1.1.1 is its regression baseline and 1.1.2 is not yet verified on hardware, tests A to E in section 11 of the procedure). Their flags are pinned by `test_torqva_p18_firmware_bringup.py`, and `v112` is the profile the Firmware Manager builds. None is confirmed unnecessary, so none is removed. | firmware owner | The owner retires a bench step of the procedure; its version goes with it. |
| `TORQVA_FORCE_UNLOCK` stripped from the environment | `scripts/development/dev.mjs` | ACTIVE | A stale shell variable of a retired flag cannot reach the backend. | backend owner | The variable has been unset everywhere for a release. |
| `python -m` entry points `torqva.edge_ai.golden` and `torqva.edge_ai.verify` | `backend/torqva/edge_ai/` | ACTIVE | Documented CLIs imported by nothing; listed in `scripts/integrity_allowlist.json`. | backend owner | The CLIs are retired. |
