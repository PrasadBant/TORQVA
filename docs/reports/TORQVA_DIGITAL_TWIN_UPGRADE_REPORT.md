# TORQVA Digital Twin Upgrade Report

Date: 2026-11-30. Scope: software only (no ESP32, no COM port, no motor power, no firmware change or flashing, nothing committed or pushed).
Machine: Intel Core i5-11400H, NVIDIA RTX 3050 Laptop 4 GB (+ Intel UHD), 15.7 GB RAM, Windows 11, Chrome (headless) rendering on the RTX 3050 through ANGLE/D3D11 (`--force_high_performance_gpu`; the GL renderer string is recorded in every `perf.json`).

How to read this report. Every number is labelled **measured** (from this machine), **mocked** (software telemetry injected at the HTTP boundary), **recorded** (a saved session) or **illustrative / unverified** (drawn from the pin map and component types, not from the real rig). Nothing below is physical validation.

## 1. Executive summary

The existing premium 3D twin was kept and extended, not rebuilt. It now shows the complete current rig: it gained the **RC522 RFID reader, the RFID key, the INMP441 microphone, the fifth sensor-status LED (GPIO 42), the buzzer and the OLED as its own selectable part**, with SPI and I²S cable bundles. Component panels list pins (checked in a test against `firmware/lib/torqva_core/drivers/pinmap.h`), the accelerometer panel shows the device-computed vibration (RMS, peak, crest, dominant frequency, spectrum, shaft orders), the microphone shows uncalibrated dBFS, and the RFID panel shows reader health, key count and the last event (pseudonymised hash).
LEDs are lit only from the firmware-reported `sensor_health_leds`. The key slides to the reader only for a reported RFID event (or a recorded one during replay). The shaft is eased to the **measured** speed and drawn **frozen, not stopped**, whenever its motion is unknown.
New: scene views (Standard / Wiring / Sensors / Diagnostic / Telemetry), a Wiring switch, a **historical replay** driven by one clock from a new read-only rows endpoint, a read-only summary of the eight intelligence pages, and Copilot buttons that pass the selected component as read-only context.
Verified: frontend 429 tests (18 new), backend tests (see §24), production build, **80/80 browser checks** in dark and light themes with mocked telemetry, and a before/after performance probe: ~143 fps (the 144 Hz display limit) before and after, draw calls 98 → 129.

## 2. Original Digital Twin architecture (audited)

`pages/physical/twin.jsx` and `pages/simulation/twin.jsx` map the device stream / simulator onto one shared workspace (`shared/twin.jsx`), which draws either the 3D viewport (`shared/twin3d/`: `assembly.js` procedural geometry merged per node/part/material, `engine.js` Three.js engine with on-demand rendering, shared renderer lease, quality governor, `viewport.jsx` toolbar and markers) or a 2D fallback (`twinModel.jsx`). Component metadata is data (`twinParts.js`). The twin is read-only by construction (a test forbids command APIs in its modules). Existing strengths kept: PBR materials, studio reflection map, soft shadows and ambient occlusion on still frames, explode / section / isolate, camera presets, status layer, snapshots, shared WebGL renderer, disposal on unmount.

Defects found in the audit and corrected:
- The vibration notes said the firmware computes no vibration RMS; the backend now carries a device-computed FIFO RMS window (`vib`, `vibration`, spectrum, orders). Texts and mapping corrected (physical and simulation panels, limitations list).
- The LED strip had four LEDs "drawn unlit because their state is not reported"; `sensor_health_leds` now reports five.
- The controller was listed as USB-only; the Wi-Fi link exists.
- A stale or disconnected shaft was only "drawn still" with a note, which can read as "stopped". It is now an explicit UNKNOWN (frozen) state.
- The KPI "Total acceleration (incl. gravity)" was the headline accelerometer figure; the device-computed vibration RMS now takes its place (total acceleration stays in the panel).

## 3. Hardware inventory audit

Confirmed against `pinmap.h` (authoritative; it matches the reference table in the task): ESP32-S3 N16R8, RS-775, BTS7960/IBT-2, A3144, INA219, DS18B20, ADXL345, INMP441, RC522, SH1106, five LEDs, buzzer, 24 V supply, base and bracket. `UNUSED_GPIO_INTENTIONAL = 15`, `RGB_PIN`, `MOTOR_RELAY`, `LOCAL_RESET_BUTTON`, `ESTOP_INPUT` are unconfigured, so no component was drawn for them.
Already correct: motor, shaft/disc, bracket/base, Hall, DS18B20, ADXL345, INA219, BTS7960, ESP32-S3, 24 V supply, harness. Missing: RC522, RFID key, INMP441, fifth LED, buzzer (as a part), OLED (merged into the controller). Outdated: vibration/LED/controller text (above). Incorrect wiring: none verifiable (the real wiring is not documented); the added buses follow the header. Unused/duplicate scene objects: none found; a test asserts every component id is unique.

## 4–6. New components, placement, wiring

| Component | 3D model | Placement |
|---|---|---|
| RC522 | blue 40×60 mm board on stand-offs, MFRC522 chip with pads, three printed antenna loops, crystal, 8-pin header, "RC522" silkscreen | representative: back-right of an extended base plate |
| RFID key | blue fob with tab, key ring, moulded label disc | at rest beside the reader; slides to it only for an RFID event |
| INMP441 | 14×13.5 mm board on an aluminium post with foot plate, MEMS can with acoustic port, 6-pin header, silkscreen | representative: faces the motor |
| Five LEDs + resistors | one material per LED so each lights independently | strip board in front of the controller |
| Buzzer | cylinder with sound port | on the LED strip |
| OLED | own selectable part (was merged into the controller) | moved 14 mm so the cable lane stays clear |

The base plate was **extended 80 mm on the +x side** (300 → 380 mm) so the new modules sit on the plate and nothing floats. This is a representative layout decision, not a measurement. Wiring: orange SPI bundle (GPIO 1, 2, 3, 40, 41 + power) from the controller header to the RC522 header; green I²S bundle (GPIO 47, 48, 46) to the microphone; a short signal lead for the LED/buzzer strip. Routes run low and clear of parts. Existing power and signal harness unchanged. **Pin assignments are verified against firmware source; cable paths, colours, connectors and all positions are representative and unverified.** The Wiring switch hides the harness; it is also hidden in the exploded view.

Draw-call budget: the geometry test's merged-mesh limit was raised from 96 to 130 because the new components add merged meshes (now 129 draw calls with shadows).

## 7. Motor animation architecture

`engine.js` keeps the drawn shaft speed (`shownRpm`) and eases it towards the reported speed at ≤1500 rpm/s (a 0 → 1500 rpm step takes about a second, so there is no visual jump), using elapsed time (`advanceAngle`, frame-rate independent, clamped dt). The drawn rate is still 1/40 of real, which avoids frame-rate aliasing at high rpm and is stated on screen. Three states, exposed as `data-motion`:
- **turning**: fresh, valid, physical, measured speed above 50 rpm (or the recorded speed in replay).
- **stopped**: fresh, valid measured speed at or below 50 rpm; the shaft decelerates to rest.
- **unknown**: stale, lost, invalid or missing speed, backend unreachable, firmware simulation mode: the shaft **freezes**; it is neither kept turning nor slowed, because neither is a measurement.
The requested speed (setpoint) is shown as such and never drives the shaft (test: setpoint 1500 with no valid measured speed → `known: false`). Direction is not animated (the polarity is not verified). Simulation uses the simulator's speed only while simulation time advances.

## 8–13. Telemetry, RFID, acoustic, vibration

All data come from the existing snapshot (`snap.values`, `audio`, `vib`, `rfid`, `sensor_health_leds`); no second telemetry system, no extra polling.
- **INA219**: voltage, current, power (DERIVED badge), status LIVE/STALE/INVALID/UNAVAILABLE; no mechanical power or efficiency is claimed.
- **DS18B20**: housing and ambient (optional probe), trend link to Live Monitor.
- **ADXL345**: X/Y/Z, total acceleration incl. gravity, device-computed vibration RMS, peak, crest factor, dominant frequency, sampling rate, FIFO overruns, spectrum chart (device bins), shaft-order amplitudes. No displacement is derived; no exaggerated shaking is drawn.
- **INMP441**: relative level (**uncalibrated dBFS**, with the note "NOT sound pressure"), RMS, peak, crest, dominant frequency, centroid, band energies, clipping (shown as a warning; the level is then flagged unreliable). No dB SPL anywhere (tested).
- **RFID**: reader health (online / not detected / unknown), registered-key count, enrolment window, last event with action, authorization, 1500 rpm request for START, hash shown truncated to 8 characters. The key moves for a reported event less than 6 s old; its tone is ok (START/STOP), crit (denied / unregistered) or info (enrolment); the caption states the real key position is unknown. It never executes anything.
- **OLED**: the firmware does not send screen contents; the panel shows a **reconstruction** from telemetry, labelled as such.
- **LEDs / buzzer**: LEDs lit only while the firmware reports them healthy and telemetry is fresh and physical; otherwise "unknown" (dark, and called unknown, not "off"). The buzzer has no reported state; the twin never plays sound (tested: no `AudioContext`/`Audio`).

## 14. Component interaction

Every part is selectable by click, marker, chip, the accessible select list and keyboard; hover highlight, selection outline, Focus, Isolate, camera reset and Esc clear are from the existing engine. The panel shows name, model, role, readings with units and provenance, freshness/status, pins, evidence, limitations, and read-only Copilot buttons. Callout cards appear only for parts that have a reading (OLED and buzzer have none), so the scene is not cluttered; markers remain on every part.

## 15. Diagnostic intelligence integration

A slowly polled (20 s, hidden-tab aware) read-only card shows the overall condition and one finding per intelligence page from `GET /diagnostics/overview`, each with its provenance badge and a link to the owning page; a prediction is captioned as a forecast, not a confirmed failure. In simulation the existing evidence/hypothesis machinery still applies (scenario ground truth kept apart from TORQVA's ranking; hypotheses never drawn on the model). **The engines name no component, so the twin does not highlight a part from them**; it highlights only what the source attributes to a part (invalid readings, firmware trips, simulated ground truth). No diagnosis is fabricated and no engine algorithm was touched. Recommendations remain informational; there is no execute control.

## 16. Historical replay

New read-only endpoint `GET /recording/sessions/{sid}/rows?max_points=N` (viewer role; evenly thins rows; returns the header the file was written with, blanks and invalid values as `null`, and events; session ids are validated against path traversal; no write method exists). `ReplayBar` (recording picker, play/pause, seek, 0.5–10× speed, "Back to live") drives **one clock**; the recorded row at that time is mapped through the same mapping as live data, so all parts share one timestamp. The scene says **HISTORICAL REPLAY**, readings are tagged RECORDED, and a measurement the recording lacks (an older schema without microphone or vibration columns, LEDs, RFID health) is shown UNAVAILABLE and nothing is filled in. Recorded `RFID_LOCAL_ACTION` events move the key around their own time. Replay lists only recordings of the page's own mode (Physical page: physical recordings; Simulation page: simulation recordings) and sends nothing to the device. Verified with a mocked v1 recording (e2e) and unit tests for v1 and v2 schemas. Not exercised with a real long recording in a browser.

## 17. Physical and Simulation separation

Physical page: disconnected → every live value UNAVAILABLE, motion UNKNOWN, geometry only, static inspection and replay still available; last-known values are marked STALE. Simulation page: the new components show "not simulated" and have no values (the simulator provides no microphone, RFID or LED data; nothing is invented); LEDs unlit/unknown, key at rest. Mode changes go through the existing page switch, which unmounts the other mode's twin (state, replay and intelligence poll are per mount). A structure test forbids page-to-page imports, so the shared physical mapping now lives in `shared/twinPhysMap.js` (re-exported by the page).

## 18. Copilot integration

Selecting a component sends nothing. The panel's "Ask Copilot" and "Explain for a judge" buttons (rendered only inside the Copilot provider) pass `selection {kind: 'twin_component', id, label, summary, detail, source}` through the existing `build_context` evidence path (backend test: it appears as `selected_item`, unknown fields are dropped). No second chatbot, no change to the Copilot architecture; the twin renders and works without it. The Copilot's twin suggestions gained component questions.

## 19. Rendering performance (measured, `frontend/e2e/twin-perf-probe.mjs`, simulation run, 1440×900, RTX 3050 via D3D11, 10 s of rAF frames)

| | before | after |
|---|---|---|
| mean FPS (dark / light) | 143.3 / 144.0 | 143.5 / 143.7 |
| frame time p50 / p95 / p99 (ms) | 6.9 / 7.0 / 7.1 | 6.9 / 7.0 / 7.1 |
| worst frame (ms) | 34.8 / 7.2 | 27.8 / 20.8 |
| draw calls | 98 | 129 |
| triangles | 48,946 | 56,306 |
| geometries / textures / programs | 98–99 / 13–20 / 23–30 | 130 / 22 / 33 |
| twin ready (dark, cold / light, warm) | 2.76 s / 0.99 s | 1.77 s / 0.75 s (noisy; not a regression signal) |

The display is 144 Hz, so ~144 fps means the twin holds the display's refresh with headroom; this does not show the headroom above it. Unchanged: on-demand rendering when still, quality governor, shared renderer, pixel-ratio bound. New work per telemetry frame is state-only (LED emissive, key position, easing); no geometry, material or texture is created per update.

## 20. CPU, GPU and memory (measured)

| | before | after |
|---|---|---|
| JS heap | 22.4 / 23.7 MB | 26.4 / 22.9 MB |
| main-thread busy while animating | 25.8 / 25.9 % | 31.4 / 31.9 % |
| GPU utilisation (nvidia-smi, mean over the run) | not sampled | 13.5 % |
| VRAM, peak | not sampled | 501 MB (whole browser session) |
| GPU temperature peak | not sampled | 82 °C |

"Before" GPU figures were not captured before the first edit (not reconstructed). Memory stability across repeated mounts relies on the existing disposal tests and the existing e2e (no WebGL context or geometry leak across remounts); this upgrade did not add a separate long-duration soak test.

## 21. Bundle size

| | before | after |
|---|---|---|
| 3D viewport chunk (three.js, lazy) | 708,645 B (186.1 kB gzip) | 715,366 B (188.4 kB gzip) |
| twin page chunks (lazy) | 56.4 kB (8.1 + 8.8 + 39.5) | 88.6 kB (9.3 + 79.3) |

The twin page chunk grew about 32 kB for replay, hardware mapping, the second 2D row, pins and the intelligence card. The main chunk size before the change was not recorded.

## 22. UI/UX

Added: scene-view segmented control, Wiring switch, replay bar, pin tables, spectrum, intelligence card, Copilot buttons, motion-unknown banner, key-event note, expanded 2D schematic row (RC522, key, INMP441, five LEDs lit from state, buzzer, OLED), updated inventory table and limitations. Verified at 1440, 1024, 768 and 390 px in both themes with no horizontal overflow. Not changed: layout, colour tokens, existing controls. The toolbar now has more rows; presets keep each purpose separate (progressive disclosure). No sensor-reading duplication was added to the scene.

## 23. Browser screenshots

`docs/reports/digital_twin/before/` (original, dark and light) and `docs/reports/digital_twin/after/`: `stage-disconnected-*`, `stage-live-rfid-event-*` (mocked telemetry: lit LEDs, RFID START, key note), `stage-replay-*` (older-schema recording: UNAVAILABLE sensors), `twin-1024-*`, `twin-simulation-*`. Each `perf.json` holds the raw measurements. The live and replay images use **mocked and recorded** values, not hardware.

## 24. Test results

- Frontend: **429 passed** (411 before; +18 in `torqva_twin_hardware.test.js`: inventory, pins against `pinmap.h` and the task's table, LED/key/microphone semantics, motion state, requested-vs-measured, replay v1/v2, simulation honesty, read-only guard). Production build succeeds.
- Existing twin tests changed only where the hardware or behaviour genuinely changed: the merged-mesh budget (96 → 130), the engine mock gained `setIndicators`, `setMotion` now carries a third argument, and the "no request at all" test now allows exactly the read-only overview request and still forbids any non-GET and any other request.
- Backend: `test_torqva_twin_replay.py` (10 tests: rows, thinning, older schema, id safety, route authentication/404/no write, Copilot component selection). Full backend suite (FITL rebuilt first): **1289 passed, 1 failed**. The failure was the route-inventory audit, which correctly flagged the new `GET /recording/sessions/{sid}/rows`; its table now lists the route as viewer-only, and that file plus the replay and recording tests were rerun: 27 passed. The whole suite was not rerun a second time after that one-line test-table fix. The production build succeeds (one transient EPERM on `dist/assets` was a file lock; the retry built cleanly, and a scratch-directory build also passed).
- Browser: `e2e/twin-hardware.e2e.mjs` **80/80** (dark + light): inventory, no duplicates, pins, microphone label, wiring switch, five scene views, mocked live telemetry (turning shaft, key event, four of five LEDs lit in 2D), motion unknown for missing speed and stale telemetry, spectrum, replay (badge, seek, speed follows recording, RFID event, UNAVAILABLE microphone, invalid recorded speed → unknown, exit), overflow at four widths, **no non-GET request in the run**, no console errors. The pre-existing twin e2e (`torqva-twin.e2e.mjs`) first reported **one failure**: GL_INVALID_VALUE warnings when the viewport is unmounted while its (now larger: 33 programs) shader set is still compiling in the background. It is a latent race in the engine's `dispose()`, made visible by the longer compile. Fixed by deferring the engine's GPU teardown (and the renderer-lease return) until the in-flight compile settles (bounded at 8 s); after the fix it passes **46/46**, and the Copilot e2e passes **55/55**.
- Reliability: WebGL unavailable and renderer failure fall back to the 2D schematic (existing tests, still passing; the 2D view now includes the new parts); engine tests cover context loss/restore, disposal and renderer reuse; the intelligence card shows "unavailable" if the overview fails and the twin keeps working; replay load errors are shown without affecting live data.

## 25. Modified files

Backend: `telemetry/recording.py` (+`get_session_rows`), `api/routes.py` (+read-only rows route), `tests/test_torqva_twin_replay.py`. Frontend: `shared/twinParts.js`, `twin3d/assembly.js`, `twin3d/engine.js`, `twin3d/look.js`, `twin3d/viewport.jsx`, `shared/twin.jsx`, `twinModel.jsx`, `twinHardware.js` (new), `twinPhysMap.js` (new, moved from the page), `twinReplay.js` (new), `twinReplayBar.jsx` (new), `twin3d/engine.js` also gained deferred GPU teardown (above), `pages/physical/twin.jsx`, `pages/simulation/twin.jsx`, `shared/api.js`, `shared/copilot/Copilot.jsx` (suggestions), `components/components.jsx` (DEVICE provenance, HISTORICAL source), `app/styles/twin-sim.css`, tests (`torqva_twin_hardware.test.js` new; `torqva_twin.test.jsx`, `torqva_twin3d.test.jsx` updated), e2e (`twin-hardware.e2e.mjs`, `twin-perf-probe.mjs`, `twin-shots.mjs` new). The working tree also carries earlier uncommitted work from previous sessions; it was not reviewed here.

## 26. Preservation

No firmware, RFID control, motor-control, safety, device-bridge, authentication, OTA or intelligence-engine file was modified. No interlock, blocker, approval or mandatory workflow was added. The twin imports no command API (tested for every new module) and the e2e run issued no write request. Manual START/STOP, RPM/PWM, RFID start/stop/registration/sync, USB/Wi-Fi, existing Copilot and recordings are untouched; the only backend change is one new read-only GET.

## 27. Remaining limitations

- All new geometry and every position, cable route and colour are **representative**; none is measured, and the base plate was extended to hold the new modules. Not a CAD-accurate or electrically authoritative replica.
- LED colours are representative. The OLED is a reconstruction. The buzzer has no state.
- The engines name no component, so no part is highlighted from their findings.
- Simulation provides no microphone, RFID or LED data; those parts are blank there.
- Replay shows physical recordings on the Physical page and simulation recordings on the Simulation page; recordings contain neither LED states nor RFID reader health, and no acoustic peak or band energies (those show UNAVAILABLE).
- Replay and live telemetry were verified with **mock and recorded data only**; the lit-LED and key animation was verified by browser attributes and the 2D schematic plus screenshots, not by comparison with a real board.
- "Before" GPU utilisation, VRAM and temperature were not captured; memory growth over hours was not soaked. Frame rate is capped by the 144 Hz display.
- Only headless Chrome was used (no Edge/Firefox, no screen reader).

## 28. Hardware-dependent verification still required

With the rig connected: that the RC522, key, microphone and LED positions, colours and cable routes match the build; that `sensor_health_leds` order matches the physical LED order (LED1..LED5); real RFID START/STOP events driving the key; real microphone clipping behaviour; a physical Hall/measured-speed run against the animation; USB and Wi-Fi telemetry interruption on the real stream; and real-recording replay for a newly recorded v2 session.

## 29. Final software acceptance status

Implemented and software-verified: inventory and models for all confirmed components, pin metadata equal to firmware source, indicator/motion/RFID/acoustic/vibration semantics, selection and panels, wiring and scene views, replay, mode separation, read-only intelligence summary, Copilot component context, performance and bundle measurements, tests and build. **Not physically verified** (see §27–28). No requirement of the task was left unimplemented, except highlighting components from the intelligence engines, which would require attribution the engines do not provide (deliberately not invented).

## 30. Final gap closure (software-only; supersedes §15, §16, §17 and §27 where it says so)

**1. Component-level diagnostic visualization (new: `shared/twinEvidence.js`).** A read-only association from engine evidence to the component whose sensor carries the signal, using the existing signal identifiers (`vib_rms` → ADXL345, `housing` → DS18B20, `current` → INA219, `rpm` → Hall, `sound_*` → INMP441, `duty` → driver). Sources: Anomaly Detection findings (`affected_signals`), Failure Prediction warnings (`signal`), Diagnostic Investigation hypotheses (the `signal` of their supporting and contradicting evidence). The kinds are kept apart and labelled with the engine's own words: **measured abnormality**, **predicted risk** ("a forecast, not a confirmed failure"), **suspected**, **supported**, **confirmed**, **contradicted**. Every item states that the sensor is where the reading is observed and that this does not mean the component is faulty; a suspected or supported hypothesis states that the physical fault location is not established. A tint is never the fault colour (measured = warn, the rest = info). A finding with no signal, or only signals with no component on this rig (e.g. the simulation posterior), is attached to no part and stays in the general summary card. Hypotheses INSUFFICIENT_EVIDENCE / UNRESOLVED and resolved warnings show nothing. Evidence is polled read-only every 20 s per mode, ignored when the mode changes, and not applied during replay. The "Evidence" toolbar button now counts parts, not items. No engine file was modified. Verified by unit tests (mapping, kinds, caveats, unattributable input, malformed input) and in the browser with mocked engine state (3 parts marked, the unattributable finding marks none, correct labels per part, an unnamed part says so).

**2. Simulation.** Reviewed the simulator: its window carries only `t, rpm, duty, voltage, current, housing, vib_rms, valid`; `simdevice.py` and `sim.py` contain no microphone, RFID or LED model. So there is nothing meaningful to integrate, and nothing was invented: in Simulation the RC522, INMP441 and LEDs show "not simulated" with no value, no LED is lit and the key stays at rest, and the simulation's vibration remains labelled as the simulator's quantity. A test asserts the simulator window has no such field, so if one is ever added the test fails and the twin must be wired to it honestly. The simulation engine was not changed.

**3. Historical replay, verified on the project's real recordings.** `backend/sessions` holds 173 recordings: 161 old 19-column files, 2 intermediate (25-column, sound but no vibration), and 10 current 38-column files with acoustic and vibration data; three have RFID events (e.g. `20261130_000223_physical`: 20,448 rows, 11 RFID events including a DENIED tap). In a GPU Chrome run against them:
- the Physical page listed only physical recordings (40), the Simulation page only simulation recordings (3), and switching mode left replay with no state carried over;
- the v2 recording replayed over 2044 s; recorded RFID events moved the key at their own times (STOP at ~18 s, DENIED at ~22.8 s with the denied tone, back at rest between), the recorded acoustic level showed as RECORDED uncalibrated dBFS, vibration columns mapped, seeking changed every KPI together, and 10× play advanced the clock ~10 s per second;
- the v1 recording left the microphone UNAVAILABLE and invented no RFID event; a simulation recording left the microphone unavailable;
- **a real defect was found and fixed:** real recordings stamp readings with the wall clock (epoch seconds) but events with seconds since the session start, so events would have been placed at the wrong time. `get_session_rows` now returns both on one axis (seconds from the first reading, with the original start returned as `t0`); a backend test covers it;
- a schema-v2 fixture written by the real recorder (acoustic, vibration, accelerometer, RFID events) is replayed in unit tests: one timestamp across all parts, an invalid recorded microphone frame stays invalid, no LED is ever lit from a recording.
Replay cannot send a motor command: the replay modules import no command API (tested for every module), the only endpoints they call are `recordingSessions`, `recordingRows` and the three read-only state getters, and the run issued no write request other than the app shell's own simulation driver (`POST /simulation/start`, started by choosing Simulation mode; the twin is not its source).
Limits: the recorded RFID START is shown with the firmware's default 1500 rpm target because recordings do not store the target; the DENIED reason and tag hash come from the event text; the recordings contain no LED state or reader health.

**4. Final rendering verification** (normal Chrome on the RTX 3050 via ANGLE/D3D11, 1440×900, isolated stack, `e2e/twin-final.e2e.mjs`, screenshots in `docs/reports/digital_twin/final/`): all six new components can be selected and framed; orbit by drag and Ctrl+wheel zoom work; hiding the wiring removes draw calls (374 → 357 in a still frame); the still frame with shadows and ambient-occlusion passes is 374 draw calls and 160k triangles (the 129 / 56k in §19 was the animating frame, which does not run those passes; the still-frame figure was not measured before the upgrade, so no before/after claim is made for it). Scene cleanup: after 2 warm-up and 12 further remounts the geometry, texture and program counts were identical (128 / 22 / 22), the canvas was removed on leaving the page and exactly one canvas existed on it. Memory: collected JS heap 34.1 MB → 35.6, 36.8, 38.2 MB across the 12 remounts, i.e. about +4 MB (+12%), within the 20% bound the test sets, **not flat**; it was not run long enough to say whether it plateaus. Layout: no horizontal overflow at 1920, 1440, 1024, 768 and 390 px in dark and light. No console errors or Three/WebGL warnings. Frame-rate benchmarks were not repeated.

**5. Regression.** Backend full suite after the route-inventory correction: 1290 passed (before the replay time-axis change); the final full run after that change: **1291 passed, 0 failed** (FITL rebuilt). Frontend final clean run: **438 passed, 0 failed** (two earlier full runs each had one 5 s timeout in `torqva_app.test.jsx` under load, different tests each time; that file passes 12/12 when run alone, twice). Frontend: 438 tests; build succeeds. Browser: `twin-hardware` 80/80, existing `torqva-twin` 46/46, `twin-final` 49/49 (after correcting three assertions of the test itself, not of the product: still-frame draw calls, canvas coordinates for the drag, and a wrong expectation of the heap check's noise; none of the product behaviour checked was weakened).

**Remaining hardware-dependent limitations (unchanged by this phase).** Real RFID events and LED order from a connected board; real microphone clipping; physical Hall speed driving the animation; USB/Wi-Fi interruption on the live stream; a newly recorded session with a real LED/RFID-health column (none exists today); the real placement, colours and cable routes of the added modules; Edge/Firefox and screen-reader checks; a long-duration memory soak.
