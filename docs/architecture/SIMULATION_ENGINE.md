# Simulation Engine (Physics Engine V2)

Status: implemented (Phase 1, December 2026; engine `physics-2.1.0`). Everything this engine produces is provenance `SIMULATED`. Nothing in it opens a port, talks to the bridge, or
writes physical calibration, learning or device configuration.

## 1. One engine, two modes

`backend/torqva/simulation/sim.py` `MotorSim` stays the only simulator. `SimParams.bus_voltage_mode` selects the mode:

| Mode | What it is | Who uses it |
|---|---|---|
| `compat_24v` (default) | The original first-order kinematic model. **Bit-identical to the pre-V2 output** (window hashes frozen before the change). | C1–C6 research studies, `analysis/evaluation.py`, `build_models()`, every report that cites those numbers. Registered in `COMPATIBILITY_REGISTER.md`. |
| `bench_12v` | **Physics Engine V2**: the DC-motor ODEs below, integrated at a fixed step, with sampled virtual sensors, a fault schedule and a separate ground-truth channel. Replaces the earlier 4 x 0.25 s quasi-static path in place. | Live Simulation mode when selected, Scenario Studio templates, the dataset generator, batch experiments and the evaluation framework. |

The persisted key stays `bench_12v` (saved lab sessions and Edge AI dataset specs use it). The UI calls it "Physics engine (12 V bench)".

## 2. Physics (bench_12v)

State: armature current `i` (A), shaft speed `w` (rad/s), shaft angle `theta` (rad), housing temperature `T` (degC), energy accumulators.

```
Electrical  L di/dt = V_term - R_a i - K_e w            V_term = D * V_bus
Supply      V_bus   = V_s - R_path * I_bus              I_bus  = D * i      (averaged H-bridge: V_bus*I_bus = V_term*i)
Mechanical  J dw/dt = K_t i - B w - T_c sgn(w) - T_load (T_load is dissipative: it opposes rotation and never drives the shaft
            backwards; the shaft stays stopped while K_t i <= T_c + T_load)
Thermal     C_th dT/dt = P_loss - (T - T_amb) / R_th    P_loss = i^2 R_a + B w^2 + T_c |w| + P_core
```

* Substituting the supply relation gives `L di/dt = D V_s - (R_a + D^2 R_path) i - K_e w`, linear in `(i, w)` for a held duty `D`.
* Integration: exact zero-order-hold discretisation of the linear `(i, w)` system over each control period (`physics_dt_s`, default
  0.010 s = one firmware control update), so the result is exact for the piecewise-constant duty the firmware actually applies, and stable
  for any `L`. Coulomb friction and the stick/slip transition are handled as an event inside the step. Thermal uses the exact exponential
  update with the step's mean loss.
* Driver: BTS7960 enabled = synchronous averaged bridge (current may reverse while decelerating under drive; the supply is treated as
  bidirectional, so `I_bus`, `Window.current` and `E_in` can be slightly negative then). Enabled at duty 0 is a dynamic brake. STOP = driver
  disabled: the inductor current falls to zero within the step (its energy is booked as `E_freewheel`) and the shaft coasts on friction only.
* Control: mirrors `firmware/lib/torqva_core/control/control.h`: OPEN mode (START / SET_PWM: the requested duty, slewed by the ramp
  limiter, default 300 %/s up and down as the deployed motor build sets it, capped at the simulated REGULAR 70 % duty cap unless EXTENDED), CLOSED mode (SET_SPEED: feed-forward from the
  recorded table + PI trim, same ramp limiter). Requested speed, requested duty, applied duty and actual speed are four separate values.
* Energy: `E_in = integral V_bus I_bus dt`, `E_cu`, `E_fric`, `E_core`, `E_kin = J w^2 / 2`, `E_heat_stored`, `E_to_ambient`. Balance is a test.

Parameter provenance (every parameter carries one label, served by `GET /simulation/engine`):

* `FITTED`: least-squares fit to the recorded rig observations in `docs/reports/physical_validation/MOTOR_CALIBRATION_AND_20V_PROFILE_REPORT.md`
  (12 V feed-forward table and the full-PWM supply sag). A fit to a few operating points, not a calibration.
* `ASSUMED`: no source in the repository (for example armature inductance, bearing geometry, sensor time constants). Plausible values for this motor class.
* `CONFIGURABLE`: an experiment input (supply voltage, ambient, load, noise, seed).
* `REPO_DEFAULT`: an existing repository constant kept as is.
* `FIRMWARE_DERIVED`: the value the deployed motor build actually applies, read from `firmware/src/main.cpp` and pinned by a test that parses that file (the duty ramp, 300 %/s). An experiment may override it (a scenario's `initial.ramp_pct_per_s`, a `SET_RAMP` stage or drive command); the override is an experimental input, the default is not.

No value is a manufacturer specification. `calibrated_to_physical_rig` is always `false`.

### Implementation (`simulation/physics.py`)

`Plant` integrates the equations, `DriveController` mirrors the firmware controller, `zoh_matrices` gives the exact discretisation (it agreed with
`scipy.linalg.expm` to about 4e-16 in the Phase 1 review), and the energy accumulators close within the tests' 1e-9 relative tolerance
(`balance_residual`; the review measured 0 at a 30 s steady state).

Fitted values (`scripts/development/fit_physics_params.py`, from 5 measured speed bands, 2 supply-sag pairs and the 5 exercised feed-forward
points; the 3000 rpm table point was never demonstrated on the rig and is excluded): `ke_v_per_krpm` 3.1996 (default 3.2 kept, so
K_e = K_t = 0.030554 V s/rad), `viscous_b` 1.34e-4 N m s/rad, `supply_path_ohm` 2.44 ohm, `nominal_voltage_v` 13.4 V
(held at the recorded open-circuit value). `ra_ohm` 0.65 and `coulomb_nm` 0.015 stay at the repository defaults: a free fit drove them to their
bounds, so the steady points do not identify them. Residuals (output of the fit script, RMS scaled residual 2.11): speed 2.6–7.0 % low at four of five bands; full PWM predicts
2549 rpm against the recorded 2358 (+8 %); bus voltage within 0.05–0.66 V over the seven voltage points. ASSUMED: `la_h` 0.8 mH, copper temperature coefficient, bearing geometry (7 balls,
d/D 0.3), Hall jitter, INA219 noise, DS18B20 lag 6 s, 16 kHz audio, 6 commutator segments, ADXL345 impulse and noise shapes.

Firmware mirror: `hall_ppr` 1 (`HALL_PULSES_PER_REV`), PI gains 0.008 / 0.024, ramp 300 %/s up and down (`FIRMWARE_RAMP_PCT_PER_S`, parsed from `main.cpp:997` by
`test_the_bench_ramp_default_is_parsed_from_the_deployed_firmware_not_duplicated`; `torqva_limits.h` says 30 %/s but the motor build overrides it in `#if !TORQVA_OTA_LED_BENCH`; 50 recorded sessions
report `ru` 300 / `rd` 300 from the device), and, for the simulated REGULAR/EXTENDED tiers, a 70 % duty cap and a 2400 rpm target clamp. **The deployed firmware does not apply that cap or clamp**
(`Device::set_limits` forces the duty ceiling to 100 %, `SET_OPMODE` sets a flag only, the validator accepts any `SET_SPEED`); the simulator keeps them and this is an open owner decision (see
`docs/reports/simulation-engine-v2/FIRMWARE_AUDIT.md`). `SET_OPMODE` resets a `SET_RAMP` to the default, as the firmware does. Not mirrored: the 20 V feed-forward profile, the no-feed-forward PI
branch, `hall_unconfirmed` qualification.

Simulated device protections. **On the physics engine (`bench_12v`) the simulated device evaluates no threshold, because the deployed firmware evaluates none**:
`SafetyMonitor::update()` always returns `drive_allowed = true` (`safety.cpp:46-58`, since commit `d893acc`), so a stored current, voltage window, temperature, heartbeat or RPM-loss limit is reported
but never compared. The bench device stops on `STOP`, `SET_SPEED 0` and an injected estop only. The earlier 6.0 V "floor" came from `ClosedLoopConfig.v_comp_min_v`, the lowest supply at which voltage
compensation scales; that is not an undervoltage protection and it is no longer read by the device, and the constant was removed. The simulated incident pipeline's supervisor (its mandatory-stop rules are a simulation policy with no firmware counterpart) keeps a 6.0 V bench floor (`service.BENCH_SUPERVISOR_VOLT_MIN_V`). History: git HEAD used 9.0 V; Phase 1 lowered it to 6.0 V citing the compensation minimum, which is not an undervoltage protection, so that justification is withdrawn. 6.0 V stays only because 9.0 V or 8.5 V would stop every start of this model. An EXTENDED 100 % start from rest still dips to 5.05 V, which stops the run if an incident is open at that moment. The operator-approved 8.5 V would stop every simulated start, because the model's start-up sag is deeper than the recorded one (lowest driven window over the 13 templates: 6.62 V). Choosing an evidence-based floor is an open owner decision.
The 24 V research mode (`compat_24v`) keeps its frozen protections: temperature 60 degC, instantaneous current 5 A, heartbeat and a 9.0-25.5 V window while driven.
The model's start-up transient is harsher than anything recorded (bus dip to about 5.5 V and an armature peak of 4.9 A at 300 %/s against a recorded lowest of 4.86 V and a maximum INA219
reading of 1.63 A in the first 2 s of a start); see FIRMWARE_AUDIT.md section 5. It is a model discrepancy, reported, not hidden by a threshold.

## 3. Virtual sensors (bench_12v)

`simulation/sensors.py`. Each sensor samples the shared plant state at its own rate inside the 1 s window, with its own seeded RNG stream (enabling one sensor's
fault never perturbs another sensor's noise sequence).

| Sensor | Model |
|---|---|
| A3144 Hall | Pulse times from shaft-angle crossings (`hall_ppr` pulses/rev), period and count RPM as the firmware computes them, timing jitter, missed pulses, low-speed timeout. |
| INA219 | Bus voltage and current sampled at its conversion interval, LSB quantisation, noise, invalid/missing readings. |
| ADXL345 | 3-axis samples at 800 Hz: gravity on the configured mounting orientation, 1x imbalance (centrifugal force at shaft angle), 2x misalignment, looseness harmonics, bearing defect impulses, broadband noise, 4 mg/LSB quantisation, range clipping, dropout. Window features (`vib_rms`, `v1x`, `v2x`, `v3x`, `vhf`, crest, dominant frequency, spectrum) are computed from these samples. |
| DS18B20 | First-order sensor lag on the housing temperature, 750 ms conversion, 0.0625 degC resolution, noise, missing readings. |
| INMP441 | Synthetic audio (commutation, rotational orders, aerodynamic broadband, fault tones, background noise), summarised with the same uncalibrated dBFS features as before (never dB SPL). |
| RC522 | Unchanged `SimPeripherals` events (existing event format). |

## 4. Faults

`backend/torqva/simulation/faults.py`. A `FaultSchedule` of `FaultSpec` entries; several may be active at once.

```python
@dataclass
class FaultSpec:
    kind: str                       # one of FAULT_KINDS
    severity: float                 # (0, 1]
    start_s: float = 0.0            # virtual time of onset (absolute simulation time)
    duration_s: Optional[float] = None   # None = until removed (recovery = end of duration or removal)
    ramp_s: float = 0.0             # linear rise to full severity (gradual degradation)
    intermittent_period_s: Optional[float] = None
    intermittent_duty: float = 0.5  # deterministic on/off pattern from virtual time, not from an RNG
    sensor: Optional[str] = None    # hall | ina219 | adxl345 | ds18b20 | inmp441 (sensor faults only)
    params: Dict[str, float] = field(default_factory=dict)   # kind-specific, e.g. drift_per_s, latency_s, loss_rate
    clears_below_rpm: Optional[float] = None
    id: str = ""                    # assigned by the schedule
    def level(self, t: float) -> float: ...   # effective severity at virtual time t, 0 when inactive
```

`FAULT_KINDS` (layer, mapped `Hypothesis` or `None`, model note):

| kind | layer | Hypothesis | physical effect |
|---|---|---|---|
| `rotor_imbalance` | plant | IMBALANCE | unbalance mass x eccentricity -> 1x centrifugal force |
| `mechanical_looseness` | plant | LOOSENESS | 1x-3x and half-order harmonics, raised crest factor |
| `bearing_degradation` | plant | None | raised viscous and Coulomb friction, bearing defect impulses, broadband |
| `excess_friction` | plant | OVERLOAD | raised Coulomb and viscous friction |
| `mechanical_overload` | plant | OVERLOAD | added load torque |
| `shaft_misalignment` | plant | None | 2x vibration, added friction |
| `thermal_degradation` | plant | None | armature resistance rises with winding temperature beyond copper's coefficient |
| `cooling_degradation` | plant | COOLING_FAILURE | thermal resistance to ambient rises |
| `supply_fluctuation` | plant | SUPPLY_VOLTAGE | supply sag and ripple |
| `sensor_drift` | sensor | SENSOR_FAULT | additive drift on one sensor |
| `sensor_frozen` | sensor | SENSOR_FAULT | the sensor repeats its last value |
| `sensor_dropout` | sensor | SENSOR_FAULT | the sensor returns no valid reading |
| `telemetry_corruption` | link | None | corrupted fields in delivered telemetry (rejected as invalid) |
| `comm_latency` | link | None | telemetry delivered late |
| `packet_loss` | link | None | telemetry windows and acks lost |
| `device_disconnect` | link | None | no telemetry, no acks |

All fault models are simplified, physically motivated models. None is an experimentally validated fault signature.
`MotorSim.inject(hypothesis, severity, clears_below_rpm)` keeps working in both modes; in `bench_12v` it adds the mapped `FaultSpec`.

Fault notes: a sensor fault that `MotorSim.inject(SENSOR_FAULT)` produces is a frozen sensor, which is invisible at steady state, so
`fit_engine_models` fits the hypothesis model's sensor-fault signature on drift and dropout instead. An `ina219` dropout reports 0 V, which the
simulated device treats as a supply fault (a VOLTAGE trip); the `sensor_failure` template therefore drops the ADXL345.

## 5. Ground truth and leakage

* `MotorSim.ground_truth()` returns the true state and the active faults for the last window. It is never part of `Window`, never part of
  `Window.features()`, never passed to a detector, classifier, predictor, Edge AI model or Copilot as input.
* Live views show it only in a panel labelled "Ground truth (hidden from AI)". Datasets store it in separate label columns/files.
* Dataset splits are by experiment (seed and scenario), never by row.

## 6. Simulation clock

`backend/torqva/simulation/clock.py` `SimClock`, owned by `SimulationService`. Virtual time advances in whole 1 s windows. The clock only
decides how many windows to run per wall-clock interval; the windows themselves are identical at every rate (tested: same seed and scenario
at 1x, 10x and headless give the same window hash). States: `IDLE` (no run), `PAUSED`, `RUNNING`. Rates: 1, 2, 5, 10, 20, 50 and `0` = as
fast as possible. The achieved rate is measured and reported; a requested rate the machine cannot reach is reported as such, never claimed.

Implementation: `SimulationService.clock` drives `SimulationService.step()`; a manual step while running does not shift the schedule; a stalled
host drops the debt instead of bursting (`lagging`). The browser no longer advances time: it only polls state.

## 7. REST contract (all under `/api/torqva`, bearer token, every response `provenance: "SIMULATED"`)

| Method and path | Role | Body / result |
|---|---|---|
| `GET /simulation/engine` | viewer | parameters with provenance labels, equations, fault catalogue, sensor catalogue, templates |
| `GET /simulation/clock` | viewer | `{state, rate, achieved_rate, t, steps_total}` |
| `POST /simulation/clock` | operator | `{action: run\|pause\|step\|reset, rate?, steps?}` |
| `POST /simulation/drive` | operator | `{command: START\|SET_PWM\|SET_SPEED\|SET_RAMP\|SET_OPMODE\|STOP, duty_pct?, rpm?, ramp_up?, ramp_down?, mode?}` -> the simulated device's ack (firmware validation mirrored). The one caller in the UI is Direct Manual Control (`frontend/src/control/MotionPanel.jsx`) in Simulation mode; its transport is chosen per click from the selected mode, and `frontend/src/control/simDriveAdapter.js` is the one seam mapping the reply to the panel's ack states |
| `GET /simulation/faults` | viewer | active and scheduled `FaultSpec` list with current level (ground truth: the experimenter's own injection) |
| `POST /simulation/faults` | operator | add a `FaultSpec` |
| `DELETE /simulation/faults/{id}` | operator | remove (recovery) |
| `GET /simulation/samples?sensor=&last=` | viewer | high-rate samples of the most recent windows (bounded) |
| `GET /simulation/ground-truth?last=` | viewer | ground-truth rows (labelled hidden from AI) |
| `GET /simulation/scenarios` | viewer | templates + saved scenarios |
| `POST /simulation/scenarios` | operator | save (create or update) a scenario |
| `POST /simulation/scenarios/{id}/duplicate` | operator | copy |
| `DELETE /simulation/scenarios/{id}` | operator | delete a saved scenario (templates cannot be deleted) |
| `POST /simulation/scenarios/import` | operator | import a scenario JSON |
| `GET /simulation/scenarios/{id}/export` | viewer | scenario JSON |
| `POST /simulation/scenarios/{id}/run` | operator | load into the live run (clock paused at t=0) |
| `POST /simulation/jobs` | operator | `{kind: sweep\|dataset\|evaluation, spec}` -> `{job_id}` (background, cancellable) |
| `GET /simulation/jobs` / `GET /simulation/jobs/{id}` | viewer | progress, status, result |
| `POST /simulation/jobs/{id}/cancel` | operator | cancel |
| `GET /simulation/datasets` / `GET /simulation/datasets/{id}/export?format=csv\|json\|zip` | viewer | generated synthetic datasets |

## 8. Scenario schema

```json
{"schema": "torqva.sim.scenario/1", "id": "...", "name": "...", "description": "...", "template": "healthy_baseline|null",
 "engine": "bench_12v", "seed": 1, "duration_s": 300,
 "initial": {"supply_v": 12.0, "ambient_c": 22.0, "load_torque_nm": 0.0, "noise_scale": 1.0, "mount": "z_up", "ramp_pct_per_s": 300.0},
 "stages": [{"at_s": 0, "command": "SET_SPEED", "rpm": 1500},
            {"at_s": 120, "load_torque_nm": 0.05},
            {"at_s": 240, "command": "STOP"}],
 "faults": [{"kind": "rotor_imbalance", "severity": 0.5, "start_s": 60, "ramp_s": 30}],
 "comms": {"latency_s": 0, "loss_rate": 0.0}}
```

A stage sets any of: `command` (`START`/`SET_PWM` with `duty_pct`, `SET_SPEED` with `rpm`, `SET_RAMP` with `ramp_up`/`ramp_down`, `STOP`),
`load_torque_nm`, `ambient_c`, `supply_v`, `noise_scale`. Stages and fault onsets are applied at exact virtual times.

Templates: `healthy_baseline`, `speed_sweep`, `load_variation`, `startup_shutdown`, `rotor_imbalance`, `bearing_degradation`,
`increasing_friction`, `thermal_response`, `sensor_failure`, `communication_failure`, `progressive_degradation`, `multiple_faults`,
`recovery_evaluation`.

## 8a. Live model set on the physics engine

A live `bench_12v` run uses the baseline detector and thermal tracker fitted on the physics engine's own healthy runs
(`analysis/sim_evaluation.py` `fit_engine_models(hypotheses=False)`, about 1.6 s, once per process), and the research-baseline hypothesis,
diagnostics and intervention models applied in z-space. `status.model_set` says so. The Engineering Lab evaluation measures how far that
transfer holds; on a 200-experiment dataset the unchanged research models did not transfer (window false-positive rate 1.00: every healthy scored window was flagged), which is why the
detector baseline is refitted.

## 8b. Legacy routes: `POST /simulation/start` and `POST /simulation/step` (decision: keep, documented)

Evidence (21 December 2026, greps over the tree). What `start` can do that a scenario plus the backend clock cannot: the research presets (`compat_24v`, the C1-C6 studies' fault,
severity, `clears_below_rpm`, `inject_after_s`, regime and `params_override`), a fault injected at a virtual time through the legacy `scenario` dict, `require_human_approval`, and the
`ambient_c` / `load_torque_nm` / `cooling_factor` / `noise_scale` shortcuts; a scenario (`torqva.sim.scenario/1`) is bench_12v only and cannot express the compat presets. What `step` can do that the
clock cannot: a synchronous, deterministic advance of n windows inside one request (tests and the attestation warm-up cannot wait for a wall-clock rate).

Runtime consumers (not tests): `backend/torqva/api/routes.py` `sim_start` / `sim_step`; the attestation warm-up (`att_hold_start` calls `service.start(None, 0.0, None, 1, 1200, 0)` then `service.step(10)`, `att_capture`
the same with `service.step(60)`) when no run exists. No frontend code calls either route any more (`api.start` / `api.step` were removed); the older e2e scripts `frontend/e2e/dv2-lib.mjs`,
`page2-visual-review.mjs` ... `page6-visual-review.mjs`, `torqva-attestation.e2e.mjs` and `torqva-c2c4.e2e.mjs` POST them to set up a run; `frontend/src/tests/torqva_physical.test.jsx` asserts the UI does not call them. Backend tests: 11 files POST `/simulation/start`, 10 POST `/simulation/step`, and 17 files in total call the routes or `service.start` / `service.step`
(`test_torqva_anomaly_detection`, `_api`, `_attestation`, `_diagnostics`, `_edge_ai_lifecycle`, `_feature_audit`, `_investigation`, `_investigation_engine`, `_p13`, `_p16_serial`, `_recommendation_engine`,
`_recording_qualification_v6`, `_recovery_engine`, `_sim_service_engine`, `_simulation_advanced`, `_workbench`, `_workflow`; the "31 files" in the Phase 1 report is not reproduced by a search that excludes
`__pycache__`). The decision is to keep both routes: no consolidation is justified by the evidence, and no wrapper or compatibility layer is added.

Behaviour while the backend clock is RUNNING. `SimulationService.step` takes `service.lock` once per simulated second, as does the clock thread, so two windows are never run at once and none is run twice.
`POST /simulation/step` now goes through `SimClock.step` (not `SimulationService.step` directly), so the windows it runs are counted in `steps_total` and re-anchor the schedule, the same as a clock-card
single step (`test_legacy_step_route_goes_through_the_backend_clock_while_it_is_running`). `POST /simulation/start` while running calls `clock.attach()`, which pauses the clock and resets its counters. A race found in the
closure review is closed: `SimClock.tick` computes `due` under its lock but runs the steps outside it, so a start or scenario load landing in that gap could step the NEW run with the old run's
debt. Every `attach()`/`detach()` now starts a new run generation; the clock passes the generation it scheduled for to `SimulationService.step`, which refuses a stale one under
`service.lock` (the lock that start/load hold while they attach), and the clock does not count steps across a generation change
(`test_a_tick_scheduled_for_one_run_never_advances_or_counts_against_a_newly_loaded_run`, `test_a_step_scheduled_for_an_earlier_run_never_advances_a_newly_loaded_one`).

## 8c. Operating envelope versus firmware behaviour

The `bench_12v` drive keeps the documented operating envelope: REGULAR 70 % duty and 2400 rpm, EXTENDED 100 % and 3000 rpm. The deployed firmware applies
neither cap: it forces 100 % duty in both modes and accepts any SET_SPEED ≥ 0 (`docs/reports/simulation-engine-v2/FIRMWARE_AUDIT.md`). The owner kept the
envelope on 21 Dec 2026. It is a simulation operating envelope, not a mirror of the firmware, and no protective behaviour was removed to make the two match.
The table of simulation envelope, research profile, intended physical limits and actual firmware behaviour is in `CLOSURE_REPORT.md` section 8b. The supply
sag's limits are in section 8a.

## 9. Isolation

* The engine, the batch runner and the dataset generator construct `MotorSim` / `SimDevice` directly; they never construct
  `SimulationService` (which owns the bridge) and never import `torqva.device`.
* Generated datasets carry `provenance: SIMULATED`, `origin: simulation`, the engine version and the parameter hash, and are stored apart from
  physical recordings.
* Simulation evaluation results are labelled simulation performance, never physical validation.
* `generate_dataset` refuses a directory that holds session recordings and is given the recorder's directory as forbidden.
* Simulation drive and stage commands share the orchestrator dispatcher's sequence counter (`CommandDispatcher.reserve_seq`), never the bridge.

## 10. Verification and limits

Tests: `backend/tests/test_torqva_physics_engine.py` (analytic electrical, mechanical and thermal step responses, time-step convergence, energy
balance, frozen research-mode hashes, sensors, faults), `test_torqva_sim_clock.py`, `test_torqva_sim_experiments.py`,
`test_torqva_sim_datasets.py`, `test_torqva_sim_evaluation.py`, `test_torqva_sim_service_engine.py` (clock rate never changes the data, live
equals headless, drive, faults, ground-truth isolation, scenario library, jobs, no bridge call), and `frontend/src/tests/torqva_sim_engine.test.jsx`.
Benchmark: `scripts/simulation/benchmark_engine.py`.

Memory (measured 20 Dec 2026, one live bench run on the laptop): the orchestrator and the simulated device keep every window of a run, because
the incident pipeline indexes into that history, so a run's memory grows with virtual time (about 3.6 KB traced per window). Every run ends:
a scenario at its `duration_s` (at most 6 h), and a run started without a scenario at `SimulationService.MAX_RUN_S` (6 h). The worst case,
21 600 windows, measured 87.2 MB traced and 302 MB process RSS on `physics-2.1.0` (76.6 MB and 264 MB on `physics-2.0.0`; the difference was not investigated); a reset releases it (traced memory fell to 0.11 MB). Figures: `docs/reports/simulation-engine-v2/RELIABILITY.md`. The ground-truth channel (3 600 rows), the drive log (50) and the high-rate samples (the latest window only) are bounded separately.

Limits: the model is fitted to a handful of recorded operating points and is not a calibration; vibration, acoustic and fault signatures are
simplified physically motivated models, not validated signatures; DC-brake and regeneration behaviour are modelling choices; breakaway as the
current decays through the static-friction threshold at standstill is not modelled. Physical calibration needs: the RS-775 nameplate,
a locked-rotor resistance and inductance measurement, a coast-down (inertia and friction), a thermal step test with the DS18B20 position recorded,
an ADXL345 healthy spectrum per speed, and recorded fault runs with known masses.
