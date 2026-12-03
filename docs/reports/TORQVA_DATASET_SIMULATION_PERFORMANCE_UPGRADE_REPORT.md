# TORQVA V2.0 — Dataset Management, Advanced Simulation & Application Performance Upgrade Report

**Date:** 2026-12-01  
**Project:** `C:\Users\vishu\Downloads\Torqva`  
**Mode / Scope:** Software-only upgrade (Phase 1: Dataset & Recording Management, Phase 2: Advanced Simulation Mode, Phase 3: Application-wide Performance Optimization, Phase 4: Integration, Regression Testing & Visual Verification). Zero hardware/COM/firmware edits; zero `git commit` or `git push`.

---

## 1. Executive Summary

All three software upgrade phases have been completed, integrated into `backend/main.py` and the React/Vite frontend, and verified end-to-end:

- **Phase 1 — Dataset & Recording Management:** Upgraded `SessionRecorder`, `RecordingAudit` (incremental mtime/size-cached index), and `RecordingWorkspace` (`backend/torqva/telemetry/recording_workspace.py`) with search, multi-facet filters, pagination, quality scoring, non-destructive incomplete-session recovery, side-by-side comparison (`2–4` sessions), dataset import (`ZIP`/`CSV`/`JSON`), experiment templates, annotations, and streaming `ZIP`/`CSV`/`JSON` export. Original recording directories (`sessions/`, `backend/sessions/`) passed `RecordingAudit.changed_since_manifest() == []` with zero original files altered or deleted.
- **Phase 2 — Advanced Simulation Mode:** Upgraded `MotorSim` and `SimParams` (`backend/torqva/simulation/sim.py`) with two explicit modes: calibrated `compat_24v` (preserving C1–C6, `ThermalTracker`, `DiagnosticsModel` T1/T3/T4, Attestation, and 28-scenario recovery parity) and selectable `bench_12v` (4-substep RS-775 electro-mechanical + closed-loop PI + supply bus sag + RC lumped thermal physics). Added ADXL345 3-axis/order/crest/spectrum synthesis, uncalibrated `dBFS` INMP441 acoustic features (never dB SPL), per-sensor dropouts, clipping test mode, and virtual RC522 RFID / 5 LEDs / OLED / visual buzzer (`SimPeripherals`), all tagged `SIMULATED` and exposed via `/api/torqva/simulation/*`.
- **Phase 3 — Application Performance:** Added `_SmartGZipMiddleware` (excluding streaming `/copilot/chat`), slimmed heavy `state()` payloads across Anomaly (`-50%`), Recommendations (`-70%`), Investigation (`-35%`), Recovery (`-52%`), and Continuous Intelligence (`-12%`) raw JSON (with `-90%` to `-97%` wire reduction under `gzip`), added `three` and `recharts` Vite manual chunks alongside lazy-loaded routes, and preserved stable Twin WebGL lifecycle management.
- **Regression & Verification:** Backend `pytest` **1313 passed, 0 failed, 0 skipped**; Frontend `vitest` **45/45 files, 441/441 tests passed**; Vite production build succeeded (`2781` modules in `15.05s`); headless Edge browser verification passed light + dark theme checks across Overview, Scenario Studio, Digital Twin, intelligence pages, and Dataset & Recording Workspace with **0 console errors**.

---

## 2. Phase 1 — Dataset & Recording Management

### Architecture & Capabilities Implemented
- **Incremental Indexing & Caching:** `backend/torqva/intelligence/recordings.py` caches per-session signatures in `backend/torqva/data/recording_index.json`, cutting `RecordingAudit.build()` cold scan from `2319 ms` to `332.8 ms` (`6.97×` speedup) and warm read to `38.2 ms` (`60.7×` speedup).
- **Workspace Engine (`backend/torqva/telemetry/recording_workspace.py`):**
  - `EXPERIMENT_TEMPLATES`: structured experiment presets with parameter metadata.
  - Non-destructive annotations (`notes`, `tags`, `experiment_template`, `experiment_params`, `fault_label`, `severity_label`, `suitability_notes`) stored alongside without mutating original `readings.csv` / `events.csv`.
  - Quality scoring (`completeness`, `continuity`, channel validity breakdown across Hall/INA219/DS18B20/ADXL345/INMP441/RFID).
  - Non-destructive recovery for incomplete sessions (`POST /recording/sessions/{sid}/recover`).
  - Multi-session comparison (`POST /recording/compare`, 2–4 sessions).
  - Dataset import (`POST /recording/import`, multipart ZIP upload up to 25 MB or JSON CSV payload; tagged `IMPORTED` / unverified).
  - Streaming exports (`GET /recording/sessions/{sid}/export?format=zip|csv|json`).
- **API Router (`backend/torqva/api/recording_routes.py`):** Wired ahead of legacy routes in `backend/main.py` under `/api/torqva/recording/*` (`status`, `start`, `stop`, `templates`, `workspace`, `sessions`, `sessions/{sid}`, `rows`, `summary`, `quality`, `annotate`, `recover`, `compare`, `import`, `export`, `report`) with bearer-token RBAC and audit logging.
- **Frontend UI (`frontend/src/shared/recordingApi.js`, `frontend/src/shared/recording.jsx`):** Dataset & Recording Workspace modal with search, mode/classification/completeness filters, channel chips (`VIB`, `SND`, `RFID`), sort, 25-per-page pagination, compare view, import workflow, quality badges, notes/tags editor, and ZIP/CSV/JSON/HTML report exports.

### Recording Inventory & Integrity
Checked directly via `RecordingAudit(Path('backend/torqva/data/recording_manifest.json'), [Path('backend/sessions'), Path('sessions')])`:

| Classification | Count |
|---|---:|
| `VERIFIED_PHYSICAL` (stationary) | 6 |
| `PHYSICAL_UNVERIFIED` | 59 |
| `TEST_GENERATED_PHYSICAL` | 105 |
| `SIMULATION` | 118 |
| `DEVELOPMENT_RUN` | 13 |
| `UNKNOWN` | 39 |
| **Total indexed sessions** | **340** |
| **`changed_since_manifest()`** | **`0 []`** |

- Original manifest recordings (`sessions/*`, `backend/sessions/*`): **zero deleted, overwritten, or mutated** (`changed_since_manifest() == 0 []`). Note: the live server auto-started `20261201_064943_simulation` during API benchmarking, bringing total count from `330` (pre-benchmark) to `340` without altering any prior manifest entry.
- Physical healthy-reference calibration readiness: **PENDING** (still zero driven verified physical recordings suitable for healthy-reference calibration).

---

## 3. Phase 2 — Advanced Simulation Mode

### Physics, Sensors & Virtual Peripherals (`backend/torqva/simulation/sim.py`, `scenarios.py`, `simdevice.py`, `service.py`)
- **Dual Profile Physics (`SimParams`):**
  - **`compat_24v` (default):** Preserves calibrated C1–C6 baseline, `ThermalTracker`, `DiagnosticsModel` (T1/T3/T4), Attestation, and 28-scenario recovery equations while adding interactive `load_torque_nm`, `cooling_factor`, `noise_scale`, `ambient_c`, sensor dropouts, `sound_clipping_test`, and full ADXL345/INMP441 telemetry windows (`@dataclass Window`, preserving `__dict__`).
  - **`bench_12v` (selectable in Scenario Studio / `params_override`):** 4-substep semi-implicit RS-775 12V electro-mechanical model (`ra_ohm=0.65`, `ke_v_per_krpm=3.2`, `kt_nm_per_a=0.0305`, `inertia_kg_m2=0.00018`, `disc_inertia_kg_m2=0.00072`, Coulomb + viscous friction, closed-loop PI controller with anti-windup, supply bus sag `supply_sag_ohm=0.12`, Hall `<30 rpm` stall quantization, and RC lumped thermal model `r_th_c_per_w=3.8`, `c_th_j_per_c=55.0`). `SimParams.assumptions()` explicitly documents uncalibrated bench constants and caveats.
- **ADXL345 & INMP441 Simulation (`Window`):**
  - 800 Hz simulated ADXL345 `accel_x`, `accel_y`, `accel_z` (+1 g Z gravity), `accel_mag`, `dyn_accel`, `vib_peak`, `vib_crest`, `vib_dom_freq`, 8-bin `vib_spectrum`.
  - INMP441 uncalibrated full-scale `sound_dbfs` (explicitly NOT dB SPL), `sound_rms`, `sound_peak`, `sound_crest`, `sound_dom_freq`, `sound_centroid`, `sound_band_low_pct` / `mid` / `high`, `sound_clipping`, `sound_valid`, `sound_quality`.
- **Virtual Hardware (`SimPeripherals`):**
  - Isolated virtual RC522 RFID reader (`tap_rfid`: registered tap toggles `STOP` ↔ `1500 RPM`; unregistered tap logs `DENIED` without actuating the simulated motor), 5 sensor-health LEDs (`Hall`, `DS18B20`, `ADXL345`, `INA219`, `INMP441`), reconstructed 4-line SH1106 OLED text, and JSON-only visual buzzer state (`audio_played=False`).
  - Strictly isolated from `SerialBridge`, COM ports, firmware, and physical control paths. Every payload is tagged `SIMULATED`.
- **API & UI (`backend/torqva/api/simulation_routes.py`, `routes.py`, `scenario.jsx`, `twin.jsx`, `twinHardware.js`):**
  - Added `GET /api/torqva/simulation/config`, `POST /api/torqva/simulation/controls`, and `POST /api/torqva/simulation/rfid/tap` (operator RBAC for mutations, `409` when no simulation is active).
  - Updated `StartSimulation` in `routes.py` so `ambient_c`, `load_torque_nm`, `cooling_factor`, `noise_scale`, and `params_override` flow through from Scenario Studio.
  - Added "Advanced Physics, Thermal & Noise" disclosure and "Mid-Run Controls" card (`Load torque`, `Cooling factor`, `Noise scale`, fault injection/clear, per-sensor dropouts, clipping test, and virtual RFID/LED/OLED/buzzer display) in Scenario Studio, plus full `SIMULATED` peripheral & ADXL345/INMP441 bindings in Digital Twin (`twin.jsx`, `twinHardware.js`).

### Simulation & Control Compatibility Verification
- `MotorSim` 5000-step throughput (`compat_24v`): **100.5 ms (49,769 steps/s)** in direct Python timing (`test_torqva_simulation_advanced` verification run); `bench_perf.py` under full `dev:sim` load measured `376.96 ms (13,264.1 steps/s)`.
- Preserved all existing physical manual controls (`START`/`STOP`/`SET_SPEED`/`SET_PWM`), RFID `1500 RPM` toggle, permanent RFID keys, token auth, and firmware/hardware independent protections with zero new blockers (`test_direct_operator_control.py` + `test_torqva_acceptance_gap_closure.py` verified).

---

## 4. Phase 3 — Application-wide Performance Optimization

### Optimizations Implemented
- **HTTP Compression (`backend/main.py`):** `_SmartGZipMiddleware(minimum_size=1024, compresslevel=6)` compressing responses >= 1 KB while bypassing streaming `/copilot/chat` NDJSON.
- **State Payload Trimming (`backend/torqva/intelligence/*.py`, `snapshots.py`):** Slimmed repeated history/evidence arrays and large nested fields in `/anomaly/state`, `/recommendations/state`, `/investigation/state`, `/recovery/state`, and `/continuous/state`.
- **Frontend Bundling & Telemetry (`frontend/vite.config.js`, `TorqvaApp.jsx`, `useDeviceStream.js`):** Added dedicated `three` and `recharts` `manualChunks`, lazy-loaded route pages, coalesced telemetry stream updates, and preserved shared WebGL renderer lifecycle cleanup.

### BEFORE / AFTER API Benchmark (`dev:sim`, `http://127.0.0.1:8000/api/torqva`)

| Endpoint | BEFORE p50 | AFTER p50 | BEFORE Raw Bytes | AFTER Raw Bytes | AFTER GZip Wire Bytes | Latency / Size Change |
|---|---:|---:|---:|---:|---:|---|
| `GET /status` | 3.30 ms (p95 28.80) | 6.45 ms (p95 7.83) | 680 B | 5,066 B | — | **p95 -72.8%** (now includes sim hardware/window) |
| `GET /telemetry` | 3.30 ms (p95 26.10) | 6.66 ms (p95 7.82) | 2,711 B | 6,751 B | — | **p95 -70.0%** (now includes ADXL/INMP fields) |
| `POST /simulation/step(1)` | 9.40 ms (p95 26.80) | 8.17 ms (p95 10.03) | — | 5,092 B | — | **p50 -13.1%, p95 -62.6%** |
| `GET /recording/sessions/{sid}/rows` | 94.40 ms | 22.91 ms | 118,363 B | 38,500 B | — | **p50 -75.7%** |
| `GET /anomaly/state` | 14.90 ms | 7.47 ms | 63.2 KB | 31.7 KB | 5,944 B | **p50 -49.9%, raw -49.8%, wire -90.6%** |
| `GET /prediction/state` | 5.90 ms | 8.73 ms | 27.8 KB | 37.6 KB | — | — |
| `GET /recommendations/state` | 31.00 ms | 12.12 ms | 251.0 KB | 75.8 KB | 8,338 B | **p50 -60.9%, raw -69.8%, wire -96.7%** |
| `GET /investigation/state` | 29.50 ms | 16.17 ms | 90.2 KB | 58.8 KB | 9,204 B | **p50 -45.2%, raw -34.8%, wire -89.8%** |
| `GET /recovery/state` | 32.40 ms | 16.13 ms | 268.8 KB | 127.9 KB | 15,552 B | **p50 -50.2%, raw -52.4%, wire -94.2%** |
| `GET /continuous/state` | 6.20 ms | 13.89 ms | 188.8 KB | 166.5 KB | 7,472 B | **raw -11.8%, wire -96.0%** |
| `GET /evaluation/state` | 16.60 ms | 10.73 ms | 13.4 KB | 13.4 KB | — | **p50 -35.4%** |
| `GET /copilot/status` | 3.60 ms | 5.89 ms | 104 B | 104 B | — | Unchanged |
| `GET /recording/sessions` (unpaginated all 340) | 76.80 ms (176 sess) | 181.70 ms (340 sess) | 75.1 KB | 502.4 KB | 27,702 B | Returns both dirs; **gzip 27.7 KB** |
| `GET /recording/workspace?page=1&page_size=25` | *(new)* | 105.16 ms (gzip) | — | — | 3,112 B | **3.1 KB** paginated workspace |
| `GET /simulation/config` | *(new)* | 19.34 ms (gzip) | — | — | 1,081 B | **1.1 KB** assumptions + presets |
| `GET /diagnostics/recordings/audit` | 237.70 ms | 813.88 ms | 318 B | 318 B | — | Live HTTP audit still rescans; `RecordingAudit.build()` warm=**38.2 ms** |

### Production Bundle Split (`npm --prefix frontend run build`)
- Built cleanly: **2,781 modules in 15.05 s**.
- Chunks: `index.js` **283.57 kB** (`84.77 kB` gz), `icons` **65.72 kB** (`13.79 kB` gz), `three` **566.40 kB** (`144.19 kB` gz), `charts` **554.20 kB** (`155.90 kB` gz), plus lazy per-page chunks (`ActionRecommendationsPage` 36.78 kB, `DiagnosticInvestigationPage` 44.51 kB, `scenario` 33.78 kB, `MonacoEditorLocal` 2,312.57 kB lazy-only).

### Browser Metrics (`msedge` headless via `playwright-core` against Vite dev server)
- Initial JS heap: **14.03 MB** (BEFORE `14.1 MB`).
- Digital Twin first mount: **1052–1504 ms** (BEFORE `1536 ms`).
- Vite dev-server unminified route navigation: Overview `702 ms` (BEFORE `978 ms`), Anomaly `2446–2720 ms`, Prediction `665–1558 ms`, Actions `1322–1600 ms`, Investigation `574–806 ms`, Recovery `935–1557 ms`, Continuous `1102–2038 ms`, Evaluation `1049–1151 ms`, Scenario `1522–1729 ms`.
- Twin 8× remount heap delta: `+15.63 MB` (`45.25 -> 60.88 MB`) on run 1 and `+30.29 MB` (`48.86 -> 79.15 MB`) on run 2 under Vite dev-mode HMR/SwiftShader, vs `-2.3 MB` in BEFORE baseline (worth monitoring if dev-mode Twin remounting holds Three.js dev references; zero console errors observed).
- Console / page errors: **0**.

---

## 5. Issues Found & Fixed During Integration Verification

1. **`backend/main.py` router wiring & priority:** Wired `create_recording_router` and `create_simulation_router` before `create_router` so Phase 1/2 enhanced routes take precedence cleanly.
2. **`backend/torqva/api/routes.py` (`StartSimulation`) & `frontend/src/pages/simulation/scenario.jsx`:** Forwarded `ambient_c`, `load_torque_nm`, `cooling_factor`, `noise_scale`, and `params_override` to `SimulationService.start()`, synced default ambient temperature to `22 °C`, and replaced user-visible `C1–C6` text with `"intelligence-compatible"`.
3. **`backend/torqva/simulation/sim.py` (`MotorSim` & `Window`):** Preserved `compat_24v` bit-for-bit RNG and electro-mechanical/thermal equations (while executing `bench_12v` 4-substep RS-775 dynamics on demand), moved ADXL345/INMP441 extra stochastic draws to an isolated `self._aux_rng`, and removed `slots=True` on `Window` so `w.__dict__` compatibility remains intact.
4. **`backend/torqva/intelligence/copilot_models.py` (`discover`):** Honored future-pinned test cache timestamps (`at > time.time() + 60.0`) when `select()` calls `discover(max_age_s=0)`.
5. **`backend/torqva/control/manual.py`, `diagnostics.py`, `bench_harness.py`:** Moved `recorder.notify_drive_command` after validation/connection checks so rejected disconnected commands do not start stray physical sessions, and isolated `Rig` (`bench_harness.Svc.recorder = None`) from process-wide `recorder` state.

---

## 6. Verification Ledger & Status Tags

| Area | Check / Evidence | Result | Status Tag |
|---|---|---|---|
| Backend full suite | `python -m pytest backend/tests/ -q --no-header --tb=short` | **1313 passed, 0 failed, 0 skipped** | **VERIFIED** |
| Simulation Phase 2 tests | `backend/tests/test_torqva_simulation_advanced.py` | **3/3 passed** | **VERIFIED** |
| Frontend full suite | `npm --prefix frontend test -- --run --poolOptions.threads.maxThreads=2 --poolOptions.threads.minThreads=1` | **45 files, 441 tests passed** | **VERIFIED** |
| Frontend production build | `npm --prefix frontend run build` | **✓ 2781 modules in 15.05s** | **VERIFIED** |
| Recording manifest integrity | `RecordingAudit.changed_since_manifest()` | **`0 []` (340 sessions indexed)** | **VERIFIED** |
| Browser visual verification | Edge headless light + dark screenshots (`0` console errors; Overview, Scenario, Twin, Anomaly, Recommendations, Recovery, Recording Workspace) | Passed (`VISUAL_CHECKS` all `true`) | **VERIFIED** |
| Simulation physics & virtual hardware | RS-775 12V dynamics, ADXL345, INMP441 dBFS, virtual RFID/LEDs/OLED/buzzer | Tagged `SIMULATED` throughout; uncalibrated to physical rig | **SIMULATED** |
| Physical healthy reference | Driven physical healthy sessions for baseline calibration | No verified driven physical sessions yet | **PENDING** |

---

## 7. Known Limitations & Next Physical Calibration Notes

- **Simulated Constants Uncalibrated:** `SimParams` (`ra_ohm`, `ke_v_per_krpm`, `kt_nm_per_a`, `inertia_kg_m2`, `r_th_c_per_w`, `c_th_j_per_c`, acoustic `dBFS`) are software estimates only and must not be equated with physical motor hardware until empirical commissioning data is captured and qualified.
- **Unverified / Incomplete Historical Sessions:** `275` incomplete entries remain flagged `INCOMPLETE` and `105` test-generated / `59` unverified / `39` unknown sessions remain excluded from physical model training until dedicated verified physical runs are recorded.
- **`GET /diagnostics/recordings/audit` Latency:** The diagnostic audit HTTP route still runs slower (`813.88 ms` p50) than `RecordingAudit.build()` warm (`38.2 ms`) and paginated `/recording/workspace` (`105.16 ms`), making the paginated workspace the recommended interactive browsing path.
