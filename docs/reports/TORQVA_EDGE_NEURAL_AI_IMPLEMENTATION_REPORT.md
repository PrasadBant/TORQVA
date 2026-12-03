# TORQVA Edge Neural AI: implementation report

IDEATION-26 problem statement: **Industrial Motor Acoustic Anomaly Detector Using Edge Neural Models.**
Date: 2026-12-01. Scope: software only. No board was connected, flashed or powered; COM7 was never opened; nothing was committed or pushed.

> **Read this first.** A genuine on-device neural inference path now exists in firmware source, compiles for the ESP32-S3 and is numerically verified against the Python
> reference on the host. It has **never run on a chip**. The model is trained and evaluated on **synthetic** data (and a separate host-only simulation model on simulator
> data) because no verified driven acoustic recording of this motor exists. Every accuracy number below is a statement about synthetic or simulated data. None of it is
> accuracy on the real motor.

## 1. Handover status

The working tree held about 170 uncommitted files from Antigravity. All were preserved: no reset, stash, revert or delete. Existing edits to shared files were additive and
confined to the places listed in section 38. Antigravity's reported results were not re-derived; the regression results in section 37 are this session's own.

## 2. Problem-statement alignment

| requirement | status |
|---|---|
| acoustic-first (INMP441) | done: 22 acoustic features from the existing 16 kHz, 1024-sample window |
| neural model | done: speed-conditioned dense autoencoder, healthy-only training |
| **runs on the ESP32-S3** | **source written, compiled for the target, host-verified; not run on a chip** |
| lightweight | 449 parameters, 736-byte INT8 artifact, +10,760 B flash, +18,688 B static RAM (compile time) |
| vibration, speed, current, temperature as supporting evidence | done in evaluation and fusion, on synthetic vibration/current/temperature |
| not backend statistics or Ollama presented as edge AI | enforced: execution source is derived from the link, host results can never carry an `esp32s3` label (tested) |

## 3. Existing architecture preservation

* No existing engine, page algorithm, simulation parameter, benchmark, label or recording column was changed.
* A motor-control independence guarantee is tested three ways: firmware (identical actuator output with a healthy and an anomalous result), backend (no control, safety, access or
  device module imports the Edge AI package; the package imports no control code) and a determinism test (a running simulation is bit-identical with and without 3 threads of Edge AI load).
* No new interlock, blocker, approval or dependency between Edge AI and motor operation was added. There is no Edge AI endpoint that commands, deploys, trains or activates anything.
* Failure isolation: the API router registration in `main.py` is wrapped so an Edge AI import error cannot stop the app; every route answers `available:false` with a reason instead of an error.

## 4. New modular architecture

```
firmware/lib/torqva_core/edge_ai/   edge_features, edge_model(+generated data), edge_ai (state machine), edge_types
firmware/src/sensors/edge_ai_glue   platform glue, compiled only with -DTORQVA_EDGE_AI=1
backend/torqva/edge_ai/             schema, features, synth, sim_source, dataset, model, pipeline, scoring, engine, registry, service,
                                    evidence, parity, golden, verify, capture, lifecycle  (+ artifacts/)
backend/torqva/api/edge_ai_routes   read-only API (docs/architecture/EDGE_AI_API.md)
frontend/src/pages/edge_ai/         dedicated workspace; shared/EdgeEvidence.jsx; twin section; copilot intents
```
Optional telemetry frame `{"t":"edge",...}`; existing firmware that never sends it is unaffected, and the backend treats its absence as `edge: null`.

## 5-7. Acoustic acquisition, preprocessing, features

Audit of the existing INMP441 path: I2S 16 kHz, 32-bit words (24-bit MSB-aligned), 1024-sample window, one window about every 0.53 s, existing summary features (RMS, dBFS, peak,
crest, dominant, centroid, three band shares). **Nothing was changed**; the new module reads the same buffer from the same task. Raw audio is not stored or sent.
Preprocessing: DC removal, symmetric Hann window, amplitude-squared FFT scaling, clipping detection (>=2 samples at >=0.994 FS), silence detection, relative dBFS only (never dB SPL).
Feature set `edge_feat_v1` (22): dbfs, crest, zero-crossing rate, kurtosis; centroid, flatness, entropy, 85% roll-off; 14 band energies (31 Hz to 8 kHz, integer bin edges).
Selected on a design-only split, not the test splits; the band layout was extended downward after the first layout missed the 30-47 Hz shaft fundamental (imbalance AUROC 0.94 -> 0.98 on `dev`).
MFCC / log-Mel were not adopted: no evidence they would beat 14 log bands on a 1024-sample window, and they cost more on-device. Harmonic-order tracking is left as future work.

## 8. Vibration and multisensor evidence

Compared on identical terms: acoustic-only neural, vibration-statistical, acoustic+vibration fusion, multisensor fusion. **Vibration, current and temperature are synthetic and
generated from the same fault latent as the sound**, so these comparisons show the pipeline works, not how strong each real sensor is. Missing inputs yield "unavailable"; nothing is
fabricated; a sensor seeing abnormal behaviour is never treated as a faulty sensor.

## 9-10. Historical dataset suitability and dataset preparation

Read-only audit of the 340 indexed recordings (203 physical, 137 simulation): **0 contain raw audio**; 25 carry 1 Hz acoustic summary columns (8 physical, 17 simulation); none can
train `edge_feat_v1`. Splits are defined by seed range and are disjoint by construction (asserted); normalisation is fitted on training only; frozen evaluation specs are hashed in
`artifacts/dataset_manifest.json` and a test fails if they change. Provenance labels every table (`synthetic` / `simulation`, `verified_physical: false`). Synthetic and simulated data
cannot be qualified into any physical category (tested). A bounded, explicitly enabled capture store and authenticated device raw-window protocol are implemented. Physical capture still requires an Edge-enabled firmware profile on the device and operator-controlled acquisition; no raw physical acoustic session has yet been qualified.

## 11-13. Model, training, results

Speed-conditioned dense autoencoder 23 -> 8 -> 3 -> 8 -> 22 (ReLU), 449 parameters, trained on 15,000 healthy synthetic windows (300 sessions), seed 7, deterministic, early stopping at epoch 70.
Architecture sweep on `dev` (healthy+faults, never reported): 228-9,166 parameters; small bottlenecks generalised best (AUROC 0.73-0.97 across candidates; wider models reconstructed anomalies too well).
Threshold per speed regime = 99.5th percentile of healthy validation scores. A 1D CNN and a supervised MLP were **not** built: the input is a 22-value feature vector, Conv adds an operator the
embedded runtime does not have, and no verified fault labels exist for a supervised model. Fault classification and calibrated probabilities are **not claimed**.

## 14. Independent evaluation (frozen splits, synthetic)

`test_main`: 410 sessions / 22,000 windows. `test_shift` (unseen microphone gain and noise floor): 190 sessions / 9,500 windows. Same operating rule for every method.

| method (test_main) | AUROC | precision | recall | F1 | FPR | onset detected | median delay |
|---|---|---|---|---|---|---|---|
| fixed global level/crest limit | 0.651 | 0.899 | 0.122 | 0.216 | 0.0274 | 12/50 | 4.5 win |
| speed-aware level/crest limit | 0.706 | 0.981 | 0.200 | 0.332 | 0.0076 | 13/50 | 5.0 |
| statistical (per-regime Mahalanobis, same 22 features) | **0.923** | 0.989 | 0.745 | 0.850 | 0.0170 | 43/50 | 4.0 |
| vibration statistical (synthetic) | 0.848 | 0.993 | 0.638 | 0.777 | 0.0090 | 32/50 | 4.0 |
| neural FP32 | 0.918 | 0.988 | 0.734 | 0.842 | 0.0180 | 44/50 | 4.0 |
| **neural INT8 (the firmware model)** | 0.912 | 0.987 | 0.711 | 0.827 | 0.0184 | 44/50 | 4.0 |
| acoustic + vibration fusion | 0.979 | 0.991 | 0.916 | 0.952 | 0.0174 | 48/50 | 4.0 |
| multisensor fusion | **0.990** | 0.993 | 0.968 | 0.980 | 0.0144 | 50/50 | 4.0 |

| method (test_shift) | AUROC | recall | F1 | FPR |
|---|---|---|---|---|
| statistical acoustic | 0.934 | 0.874 | 0.900 | **0.1117** |
| neural INT8 | **0.943** | 0.822 | 0.898 | **0.0153** |
| multisensor fusion | 0.998 | 0.982 | 0.988 | 0.0103 |

**Honest reading.** On `test_main` the neural model does **not** beat the strong statistical baseline (0.912 vs 0.923). Under domain shift it is similar in discrimination (F1 0.898 vs 0.900) but
far more robust to false alarms (FPR 1.5% vs 11.2%). The clear win is **multisensor fusion**, not the acoustic network alone. Detection delay is the persistence minimum (4 windows, about 2 s).
Weak spots: looseness (recall about 0.36) and severity 0.25 (recall 0.34). Healthy window false-positive rate is about 1.8%, above the 0.5% calibration target, because 60 validation sessions give a noisy threshold.
Nuisance conditions: clipping and microphone dropout are abstained on 100% of affected windows; ambient noise bursts alarm 68% of burst windows but only 2 of 20 sessions reach a persistent anomaly.
**Integrity disclosure:** `test_main` was inspected once in an early exploratory run (12-band, 24-8-24 prototype) before the `dev` split existed; every later design choice used `dev`; `test_shift` was first scored in the final run. This is recorded in the model metadata.

## 15-17. ONNX, INT8, FP32 vs INT8

PyTorch -> FP32 ONNX (opset 13; only Gemm and Relu; matches torch to 0.0) -> TORQVA INT8 conversion (per-channel INT8 weights, INT32 bias, float requantisation, calibrated on a dedicated split) -> C header.
onnxruntime's own static INT8 of the same graph was produced as an independent cross-check, not the embedded artifact. FP32 vs INT8 on `test_main`: AUROC 0.918 -> 0.912, recall 0.734 -> 0.711, FPR 0.0180 -> 0.0184,
rank correlation 0.975, decision agreement 98.2%. The degradation is small but real and is reported, not hidden.

## 18-20. Runtime selection, firmware source, compilation

**Selected: a purpose-written INT8 dense runtime (about 60 lines, no library, no heap).** ESP-DL needs an ESP-IDF component and this project builds with the Arduino framework (IDF 4.4.7); TFLite Micro would add a
large dependency whose behaviour could not be verified without hardware, for a network of two operator types. The trade-off: no support for other operators, which is acceptable for this model and tested to reject anything else.
Compiled targets (all `SUCCESS`): `esp32s3` (unchanged production), `esp32s3_edge_ai`, `esp32s3_wireless_edge_ai`. Added vs production (linker, compile time): **+10,760 B flash, +18,688 B static RAM** (the feature workspace).
RAM 90,152 / 327,680 B, flash 1,017,649 / 3,342,336 B for the Edge AI profile. Existing profiles are unchanged because everything is behind `TORQVA_EDGE_AI`.

## 21-24. Parity, host verification, deployment readiness, resources

Python reference (float64) vs firmware C++ (float32), 308 windows covering every condition: all 22 features within 2e-5 absolute (centroid 4.5e-3 Hz); worst relative error is kurtosis (2e-3, true value near zero);
quality classification identical. Model: **3,000 of 3,000 INT32 accumulator vectors bit-identical**, MSE within 3.7e-7 relative. State machine: **0 mismatches over 5,500 windows**. A real Python bug was found and fixed by this test
(a stopped motor was reported as UNAVAILABLE instead of NOT_RUNNING). Deployment readiness: artifact, header, build profile and OTA path exist; the shipped `ea-0.1.0` is a synthetic prototype and **should not be flashed as a validated model**.
**Not measured (needs a bench):** inference and feature time on the ESP32-S3, runtime heap/stack/PSRAM, worst-case processing under load, dropped windows on hardware, offline operation, real-sound behaviour, physical accuracy.
Host timing (laptop, numpy): feature extraction 0.06 ms, INT8 inference 0.001 ms per window. These are NOT ESP32 figures. Instrumentation for ESP32 timing exists (`feature_us`, `inference_us`, `max_total_us`) and is reported in the `edge` frame once a board runs it.

## 25-26. Telemetry and backend

Optional `edge` frame (validated strictly; malformed frames rejected), consumed into `DeviceModel.edge`, published on the existing stream and reported as `edge` in the snapshot; execution source is derived from the link
(`esp32s3` only for a handshaken physical board). Spec field names are provided (`edge_ai_available` ... `edge_execution_source`). Optional recording sidecar `edge.csv` (additive; `readings.csv` unchanged; absent for sessions without Edge data; included in exports and checksums).
Registry, service, evidence adapter, read-only API (10 routes) and an advisory incident hook (R9: only a persistent anomaly reported by the real board opens an incident, capped at `warn`).

## 27. Edge AI workspace

Page "Edge Neural AI" in the Intelligence group (both modes): Overview, Acoustic signal, Neural anomaly, Model management (lifecycle stepper, training curve, resources from `verification.json`), Scientific evaluation (all methods incl. ones that beat the neural model,
confusion matrix, ROC/PR, per-fault and per-severity, quantisation, nuisance, integrity notes, origin label), Scenarios and an optional nine-step judge walkthrough. Physical mode draws **no** waveform/spectrum (no raw samples leave the device). Light and dark; screenshots below.

## 28. Eight intelligence pages

One shared `EdgeEvidence` component, inserted (import plus one element) in Diagnostic Workflow, Anomaly Detection, Failure Prediction, Action Recommendations, Diagnostic Investigation, Recovery Verification, Continuous Intelligence and Performance Evaluation.
It fails soft, never merges with other scores, shows the neural score next to (not inside) statistical scores, adds no remaining-useful-life, no automatic action, and never treats a stopped motor or dropout as recovery.
**Limitation:** the Recovery before/after comparison shows "not assessable" today, because the evidence record carries no comparison field yet.

## 29. AI Copilot

Eight question types answered deterministically from artifact metadata, the evaluation file and the live service (no LLM, so it works offline): explain, detect, why-score, frequencies, ESP32-or-laptop, INT8, compare, judge.
The comparison answer states that the neural model did not beat the statistical baseline on `test_main`. Output guards reject "probability", "confirmed fault", ESP32 claims from non-ESP32 sources and "abstaining means healthy". Suggested questions added to the Edge page.

## 30. Digital Twin

INMP441 inspection panel gained an "Edge Neural AI" section (state, score vs 1.0, severity, quality, model, source badge, availability reason, evidence statement and corroborating incidents). The 3D/2D scene is **unchanged**; no scene tint was added because the existing status layer cannot take it without a new toolbar control.
Wording is "unfamiliar sound near the microphone mount", never a fault or a location.

## 31. Simulation compatibility

Both `compat_24v` and `bench_12v` are used (alternating seeds); MotorSim is untouched. **Finding:** the physical-style model scored a healthy simulated motor 5-9x over threshold, a genuine domain gap, so Simulation mode uses a separate host-only reference `ea-sim-0.1.0`
(9,166 parameters, chosen on `sim_dev`; never compiled into firmware). On `sim_test` (196 sessions / 12,240 windows): neural INT8 AUROC 0.971 (FP32 0.986), speed-aware level/crest baseline 0.981 (**higher**), vibration statistical 0.977, multisensor fusion 0.996.
Acoustically silent faults (cooling failure, supply voltage) alarm 0.8% and 1.8% of windows, i.e. the detector correctly stays quiet. Quantisation hurts this larger model more (rank correlation 0.918, recall 0.815 -> 0.780). Nine controlled synthetic scenarios run through the host model, labelled `simulated_input`.

## 32. Future physical learning

Prepared and tested, not exercised on real data: bounded explicitly enabled capture; qualification (`verified_healthy` needs operator evidence, a checksum and sensor-OK; synthetic/simulation can never qualify); readiness gate (20 healthy sessions, 3,000 windows, 3 speed regimes; independent of operating the motor);
champion-challenger recommendation (never deploys); append-only ledger needing a named human and rollback target; acoustic drift check. There is deliberately no deploy/activate function.

## 33-34. Conventional vs neural; limitations

See section 14. Limitations: synthetic training and test data from one generator (in-distribution results are optimistic; `test_shift` partly addresses this); single seed per model; vibration/current/temperature synthetic; the statistical baseline re-implements the same class of method rather than calling the in-app engine
(which runs on 1 Hz summaries); persistence gives a 2 s minimum delay; no calibrated probabilities; no fault classification; looseness and low severity are weak; dBFS is uncalibrated.

## 35. Performance

Laptop: feature extraction 0.06 ms and INT8 inference 0.001 ms per window (host). Concurrency test: 3 threads of Edge AI load do not change a running simulation's output. No ESP32 performance claim is made.

## 36. Browser screenshots

`docs/reports/edge_ai/screenshots/`: page (6 tabs, physical and simulation, light and dark, 1366x768 and 1920x1080), evidence on seven pages (light and dark), twin (simulation and physical, light and dark). Taken against isolated servers; ANOMALY and ESP32-S3 states were seen only through mocked tests, never live.

## 37. Regression results (this session, all agents idle)

| suite | result |
|---|---|
| backend full | 1,388 passed, 30 skipped, **1 failed**: `test_connection_attempts_are_rate_limited_per_address` (WebSocket timing) failed in the 11-minute full run and passed 3/3 alone and with its whole file (10/10); treated as a load-timing flake, not proven unrelated |
| new backend tests | 54 Edge AI + 52 Copilot, all pass (36 Edge AI + parity run again after the final firmware edits) |
| frontend | 484 passed, 48 files (baseline 441 / 45); an earlier `torqva_app` timeout appeared only while agents ran in parallel and did not recur |
| firmware native | 217 passed (206 existing + 11 new) |
| ESP32-S3 builds | `esp32s3`, `esp32s3_edge_ai`, `esp32s3_wireless_edge_ai`: SUCCESS |
| production frontend build | 2,796 modules (baseline 2,781) |

Three existing firmware-config tests had to change because of my work: two pin the exact PlatformIO environment list (extended with the three new environments) and one forbids bare numeric constants (I changed my code to use enums, not the rule).

## 38. Files

New: `backend/torqva/edge_ai/**`, `backend/torqva/api/edge_ai_routes.py`, `backend/torqva/intelligence/copilot_edge.py`, tests `test_torqva_edge_ai{,_parity,_lifecycle}.py` and `test_torqva_copilot_edge_ai.py`, `firmware/lib/torqva_core/edge_ai/**`,
`firmware/src/sensors/edge_ai_glue.*`, `firmware/tools/edge_ai_cli.cpp`, `firmware/test/test_edge_ai/**`, `frontend/src/pages/edge_ai/**`, `shared/EdgeEvidence.jsx`, `shared/twinEdge.jsx`, three CSS files, three frontend test files,
`docs/architecture/EDGE_AI_API.md`, `CLAUDE.md`, `.graphifyignore`, screenshots.
Modified (additive only): `main.py`, `wire_protocol.py`, `serial_bridge.py`, `device_state.py`, `recording.py`, `diagnostics.py` (R9 hook), `copilot.py`, `diagnostics_routes.py`, firmware `device.h`, `device_telemetry.cpp`, `protocol.h/.cpp`, `main.cpp`, `inmp441_mic.cpp`, `platformio.ini`,
frontend `api.js`, `TorqvaApp.jsx`, `Copilot.jsx`, `twin.jsx`, `twin-sim.css`, the eight page files, and the three config tests above.

## 39. Existing functionality preservation

Motor control, RFID, USB, Wi-Fi, OTA, authentication and the independent firmware protections were not edited. The default firmware profiles compile unchanged and pass all 206 pre-existing native tests. The legacy simulation and benchmarks are untouched.

## 40. Remaining physical validation

Pending, not claimed: physical acoustic data collection; motor-specific calibration; flashing a build; measured ESP32 inference latency, memory, stack and worst case; verified offline inference with Wi-Fi/USB/backend/Ollama down;
raw-window capture frame on the device; independent physical detection accuracy; a live ANOMALY frame from a real board through the UI.

## 41. Final acceptance

Software implementation and verification: **accepted with the caveats above.** Hardware-dependent items: **pending, none marked complete.**
Do not describe the shipped model as validated on the real motor.

## Reproduce

```
cd backend && python -m torqva.edge_ai.pipeline && python -m torqva.edge_ai.pipeline --source sim      # train, export, quantise, evaluate
python -m torqva.edge_ai.golden && python -m torqva.edge_ai.verify --build                                # golden vectors, parity, firmware sizes
cd ../firmware && pio test -e native && pio run -e edge_host && pio run -e esp32s3_edge_ai                # firmware tests and compile (never flash)
cd ../backend && python -m pytest -q                                                                       # backend suite
cd ../frontend && npx vitest run && npm run build                                                          # frontend
```

## 42. Final software gap closure

Scope: software only. No hardware was connected, nothing was flashed, COM7 was not opened, nothing was committed or pushed, no recording was deleted, and no motor interlock, AI approval or Edge-AI dependency was added.

### 42.1 Software verified (host, simulator, compiler)

| item | result |
|---|---|
| Bounded raw-window capture (host side) | `capture.py`, `capture_link.py`: windows stored only when all 64 chunks arrived in order and the zlib CRC-32 matches; counters for CRC failures, incomplete windows, foreign frames, out-of-order chunks, device-busy skips. Limits 120 windows, 1-in-2..20, 300 s device / 330 s host. Admin-only start/stop over the existing HMAC session; saved sessions are always `unverified` |
| Capture, firmware side | `EdgeCapture` engine, 12 native tests; one line per device step and only while the output queue is at most a third full; aborted when the session ends. Not run on a board |
| Waveform parity (Python vs firmware C on the host) | 217 windows, 212 compared, 0 quality-class mismatches, every feature inside its asserted tolerance; wrong-length input rejected |
| Zero-crossing defect found and fixed | float32 mean rounding gave 63 vs 0 crossings on a clipped sine. Both implementations now count sign-bit transitions; identical on 3,200 training-like windows, residual at most 1 crossing (asserted at most 1.5/1023). Host harness moved to strict SSE float32 (no x87, no fused multiply-add) |
| Python state-machine twin defect | a stopped motor reported UNAVAILABLE instead of NOT_RUNNING; fixed, found by the parity test |
| Model parity | 3,000/3,000 INT32 accumulator vectors bit-identical; state machine 0 mismatches over 5,500 windows |
| Reproducibility | retraining from the recorded seed twice gives identical ONNX, header, INT8 weights, normaliser and thresholds (checkpoint sha256 0ac02222...) |
| Schema fingerprint | `5ca24b1fe932` stamped on both artifacts; `registry.load` refuses an artifact whose fingerprint differs |
| Dataset-to-model workflow | 46 isolated fixture sessions through qualification, table, split, train, compile (5 stages plus ESP32 compile); every result `synthetic`, `deployable: False`, written to a temp directory only |
| Fresh independent evaluation (`test_fresh`) | see 42.4 |
| WebSocket flake (item 4) | root-caused, fixed without relaxing a timeout or assertion, see 42.5 |

### 42.2 Firmware compiled (never flashed)

| build | static RAM | flash |
|---|---|---|
| `esp32s3` baseline | 71,464 B | 1,007,813 B |
| `esp32s3_edge_ai` | 94,352 B | 1,020,525 B |
| `esp32s3_wireless_edge_ai` | 100,480 B | 1,090,785 B |

Edge AI adds +22,888 B static RAM and +12,712 B flash over baseline. The **unchanged production profile also grew by 924 B flash**: the capture callbacks live in `Device` and are compiled in even when the feature flag is off (they are null and never called). These are linker figures, not runtime heap, stack or PSRAM measurements.

### 42.3 Hardware validation required (all remain unchecked)

Raw capture over the real USB/Wi-Fi link and real I2S audio; measured feature and inference time on the ESP32-S3; runtime heap, stack and PSRAM; behaviour with real motor sound; fused-multiply-add differences on the chip (the host cannot reproduce the ESP32-S3 FPU's MADD.S, so the parity tolerances are host figures); offline operation with Wi-Fi/USB/backend/Ollama down; motor-specific threshold calibration; physical detection accuracy. No on-device inference, physical accuracy, embedded latency or offline operation is claimed anywhere.

### 42.4 Fresh evaluation (`test_fresh`, synthetic, protocol frozen before scoring)

525 sessions, 28,650 windows (20,000 in the overall metrics). Seeds, severities (0.35/0.6/0.85) and scenarios are new; the registered model and the original healthy-validation thresholds were used untouched; the machinery reproduced the stored `test_main` AUROCs exactly (max difference 0.0).

| method | AUROC |
|---|---|
| neural INT8 | 0.930 |
| neural FP32 | 0.936 |
| statistical acoustic | 0.928 (a tie; recall 0.791 vs 0.731, false-positive rate 3.5% vs 1.0%) |
| fusion acoustic+vibration | 0.990 |
| fusion multisensor | 0.995 |

Healthy sessions falsely alarmed: neural 0/190, statistical 5/190. Fault onset detected: neural 40/50, statistical 42/50, fusion 50/50. Gradual degradation: neural 25/30 at median severity 0.40.
**Weak results, reported as found:** looseness AUROC 0.756; recall at severity 0.35 only 0.544; ambient noise raised an alarm in 3/15 sessions (63% of windows); clipping and microphone dropout were fully abstained (no score, correctly); the vibration baseline cannot see electrical faults (AUROC 0.51). Vibration, current and temperature inputs in the fusion rows are synthetic. These numbers are synthetic-data results and say nothing about the real motor.

### 42.5 WebSocket test root cause

`test_connection_attempts_are_rate_limited_per_address` failed only under CPU saturation. The TestClient's event loop closed before the handler's cleanup ran, leaving the bridge "connected" to a dead link. `WsTransport.read_line` now reports LINK_CLOSED when its loop is closed (sticky). The original code failed 3/3 under saturation; the fixed code passed 5/5 saturated and 15/15 idle. A regression test pins the behaviour. No timeout was lengthened and no assertion weakened.

### 42.6 Operational incident

The dev backend on :8000 once served stale code because `--reload` had hung; only my own orphaned processes were stopped and the stack was relaunched. Later the Vite dev server crashed (Windows exit code 0xC0000409, cause not found), and its launcher stopped the backend with it; the stack was restarted with `npm run dev:sim` (software-only, no serial port) and both ports answered 200.

### 42.7 Final regression (all run after the last code change, servers idle)

| suite | result |
|---|---|
| backend full | **1,466 passed, 1 skipped, 0 failed** (11 min 36 s) |
| frontend | **484 passed**, 48 files |
| firmware native | **229 passed** (206 existing + 11 Edge AI + 12 capture) |
| `fitl` and `edge_host` harnesses | rebuilt after the native run (it deletes `fitl`) |
| ESP32-S3 builds | three profiles compile (42.2) |

Section 37 above records the earlier pass and is superseded by this table. Remaining limitations: the shipped model is trained on synthetic data only; the capture path and parity figures are verified on the host, not on the chip.


## 43. Progressive acoustic levels and the edge_ai firmware profile (2026-12-02)

- **Levels.** `GET /api/torqva/edge-ai/acoustic` reports five independent levels, each with its own status and reason: L1 live microphone monitoring, L2 classical acoustic features (dominant frequency, centroid, band shares, a speed-conditioned robust statistical change check; a spectrum only if the device sends one), L3 training readiness (qualified physical raw-window captures), L4 validated neural (needs a physical-origin evaluation), L5 embedded inference (counts only when `execution_source` is `esp32s3`, the frame is fresh and the model identity matches a registered artifact). L1 and L2 are classical device-measured evidence and are never labelled neural. `?view=summary` returns a bounded digest used by the eight intelligence pages; it carries no neural score.
- **Frames.** The wire protocol carries `asp` and `edm` frames and a `renew` frame (see the wire protocol and firmware sources for their exact fields). Device identity is verified through the authenticated session.
- **Build.** Profile `esp32s3_uart_wireless_edge_ai` compiles at RAM 100,472 B and flash 1,122,049 B, against the baseline profile at RAM 77,536 B and flash 1,108,741 B (increase 22,936 B RAM, 13,308 B flash). These are compile-time sizes, not on-device measurements.
- **Deployed versus not.** Not deployed: the edge_ai profile has not been flashed to the board, so L5 is NOT_AVAILABLE on the rig and no inference has run on the ESP32-S3. The shipped model is synthetic-trained and synthetic-evaluated; L3 is NOT_READY and L4 is NOT_AVAILABLE. Nothing in this section is a physical validation.
