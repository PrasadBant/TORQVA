# Hardware Manager V3: simplified UI and the 3D Pin Digital Twin

Status: implemented in software and verified in a real browser against the isolated simulation review backend. **Nothing here was verified on the physical rig.** No serial
port was opened, no motor operated, no firmware flashed, no OTA run, and the owner's backend on :8000 was never stopped (reviews ran on :8012 / :5181).
Not committed, not pushed.

> **Superseded in part.** The 3D view was later simplified (Overview / Inspect / Full wiring modes, a bench layout, new part models). The current design and its measurements are in [`SIMPLIFIED_3D_REPORT.md`](SIMPLIFIED_3D_REPORT.md). Where this report describes the Assembled / Wiring-layout arrangements, hover-only labels, the 57.6 KB chunk or the 28-test scene suite, it describes the first version only; `screenshots/after/3d/` and `measurements/pin3d_verify_*` are the evidence of that first version and are kept as history.

Everything below is measured or read from the code in this session. Where something was not verified it says NOT VERIFIED.

## 1. UI/UX problems found and what was done

Found by reading the "before" captures (`screenshots/before/`, 42 images, 3 laptop sizes × 2 themes × 7 views) and the page heights in `screenshots/*/results.json`.

| Area | Problem | Change |
|---|---|---|
| Connections | USB, Wi-Fi status, saved networks, history and recovery stacked into one very long page; IP, port, gateway, TLS and recovery internals always visible | Two workspaces side by side (USB, Wireless). Status strip on top. Advanced detail behind "Advanced connection details", "Network details" and "Advanced serial configuration". Add-network form is a disclosure. Recovery actions stay available. |
| Provisioning history | Tall multi-line cards with full error text | Compact table (Date/time, Operation, Network, Result, Details), 5 newest rows, "View history" for the rest, full text in an expandable row. Nothing is deleted. Measured row height 56.1–56.6 px at all three sizes, including a 400-character error (spec: 44–64 px; `hardware-history-rows.mjs`, `screenshots/after/history/`, synthetic rows because the review backend has no history). |
| Hardware | Large cards, model name repeated under the name, an empty "No dedicated pins" row, the change log always open | One part per aligned row: name, model, purpose, pins, honest state, chevron for details. Groups: Controller, Measurement sensors, Motor and driver, Peripherals. Change history collapsed. Truthful discovery, freshness and "no device data" states unchanged. |
| Configuration | Four sections competed for space; backup/restore was prominent | Compact segmented secondary navigation (Pin Mapping, Sensor Calibration, Motor Configuration, Peripherals). Pin Mapping is the workspace. Backup and restore is a disclosure. |
| Diagnostics | Logs, traces and metrics shown before the answer | Run Hardware Check → result → Recover first; communications, logs and live events are disclosures. A check that could not run is never shown as a pass. |
| Shell | Large card padding, repeated headings, a PageHead subtitle that repeated the tab | `hw-shell` compaction; one heading. |

Document height of each view (light theme, `results.json`, px, lower is less scrolling):

| View | 1366 before → after | 1440 before → after | 1920 before → after |
|---|---|---|---|
| Connections | 3224 → 1782 | 3152 → 1734 | 2921 → 1639 |
| Hardware | 1951 → 1808 | 1928 → 1808 | 1745 → 1435 |
| Pin Mapping | 2310 → 1166 | 2268 → 1298 | 1960 → 1364 |
| Calibration | 1585 → 1279 | 1532 → 1238 | 1265 → 1080 |
| Motor config | 2047 → 1758 | 2047 → 1758 | 1898 → 1599 |
| Peripherals | 1647 → 1373 | 1647 → 1373 | 1596 → 1313 |
| Diagnostics | 1554 → 938 | 1554 → 938 | 1546 → 1080 |

Note on Hardware: this is the view that improved least. The first pass left it as tall as before (1951 px at 1366). The one-part-per-row layout removed the repeated model line, the empty pins row and the ragged card grid (1808 px at 1366 and 1440), and at 1700 px and wider the rows run two to a line (1435 px at 1920). At laptop widths the gain is mostly alignment and a single scan path, not much less scrolling.
Pin Mapping is lower than before because the workspace is a viewport-sized 3D stage, not because it shows less. At 1366×768 the stage starts below the page header, notice and toolbar, so about 340 px of it is visible before scrolling (the Fullscreen button gives the whole screen); an earlier version scrolled the page to the stage on open, which displaced the whole app shell and was removed.

Layout checks (`results.json`): 42 captures, 0 horizontal overflow, 0 clipped cards, 0 controls outside the viewport, 0 page errors, 0 blocked writes.

## 2. Before / after screenshots

- Before: `screenshots/before/` (Hardware Manager as it was). After: `screenshots/after/` (same views, same sizes, both themes).
- 3D states: `screenshots/after/3d/` — default, ESP32, INA219, BTS7960, a selected wire, top view with all labels, assembled arrangement; light and dark at 1366×768, 1440×900, 1920×1080 (42 images + console logs, all "console clean").
- Interactions (diagram, table, expanded part, check result, calibration wizard): `screenshots/after/interactions/`.

## 3. Final structure

Four tabs, exactly: **Connections · Hardware · Configuration · Diagnostics**. Configuration has four sections: Pin Mapping · Sensor Calibration · Motor Configuration · Peripherals.

```
frontend/src/hardware/
  PinMapping.jsx      page: three synchronized views (3D Digital Twin default, Wiring Diagram, Pin Table), exports, analysis
  pinStyle.js         signal-class styles shared by the 2D views and the 3D legend
  pin3d/
    scene.js          PURE model: registry data in, scene + selection + search + filter out (no Three.js, no DOM)
    parts.js          procedural part models and PBR materials (illustrative, not to scale)
    engine.js         Three.js renderer (class PinTwinEngine)
    Pin3D.jsx         workspace: floating toolbar (mode, search, filter), camera controls, legend, overlay details panel, fallback hand-off
```

`Pin3D` is a lazy chunk. It is fetched only when the 3D tab is shown; the WebGL probe lives inside it, so no 3D code loads on any other page (the existing Digital Twin e2e check "the 3D code is not loaded on other pages" caught and now enforces this).

## 4. 3D implementation

- **Stack:** plain `three@0.186` (the project's existing dependency, shared `three` chunk), `OrbitControls`, the shared `look.js` (studio PMREM environment, brushed texture) and `quality.js`. The motor twin (`shared/twin3d/engine.js`) and `twinHardware.js` were not touched.
- **Single source of truth:** `/hardware/pins` (parsed from `firmware/lib/torqva_core/drivers/pinmap.h` by the backend registry) plus `/hardware/descriptor` and `/hardware/states` composed by `useInventory`. No GPIO number, signal name or component name is written in the 3D code. What is written is presentation geometry (where each part sits on the bench) and one plain-language sentence per component id. A component the registry adds later gets an automatic position and the registry's own text (unit-tested).
- **Board:** an *illustrative* ESP32-S3 development board (labelled so, in the panel). The pads are in logical GPIO order on two rows, because the dev board is `NOT_VERIFIED`: the CH343 chip identifies only the USB-serial bridge, so the real header order is not known and is not drawn. 31 pads: 26 assigned plus 5 reserved GPIOs that are real pads; flash/PSRAM/non-existent GPIOs are not pads.
- **Parts (all procedural, approximate, replaceable in `parts.js`):** ESP32-S3, A3144, INA219, DS18B20, ADXL345, INMP441, RC522, BTS7960, SH1106, RS-775 motor, five LEDs, buzzer. Solder-mask colour and silhouettes only; no traces, vias or reference designators are drawn, because the real layouts are not known and invented artwork would read as fact.
- **Rendering:** `MeshStandardMaterial` (PBR) with a PMREM studio environment, key/rim/fill lights, soft contact shadows (`PCFShadowMap`; three 0.186 removed `PCFSoftShadowMap`), shadow map rendered once and re-rendered only on a rebuild, a round studio floor faded with an alpha map. **No screen-space ambient occlusion**: the contact shadows stand in for it. Light and dark themes re-light the same scene.
- **Wires:** one tube per pin-table row that has a GPIO (26). Colour = signal class (PWM/enable, pulse, I²C, 1-Wire, I²S, SPI, indicator), with a text legend, so colour is never the only cue. All 26 rows are `verification_required`, so **every wire is drawn dashed**; the legend says "dashed = wiring not verified". A row would draw solid only if the registry reported `physically_verified` (unit-tested; **not seen rendered**, because no wire is verified). Shared buses show as one wire per signal on its own pad. Power, ground and motor power are not recorded by the firmware, so none is drawn; the "Power and ground" filter says so instead of showing an empty scene.
- **Selection** (`{gpio[,component][,signal]}`, the shape the other two views already used): a pad is a pin selection, a part is a component selection, a wire is a wire selection. A selection highlights the pad, the wire and the part, dims the rest, and the same selection is highlighted in the Wiring Diagram and the Pin Table. Selecting the controller relates every wire; its pad labels are shown only where they do not collide.
- **Picking:** raycasting; pads are instanced; wires have invisible fat pick tubes. A pad under the pointer wins over wires crossing in front of it (found in browser testing; wires of other pads covered the pad).
- **Labels:** DOM chips, hover and selected only by default, optional "All labels", overlap and occlusion management (selected labels always win; the rest are dropped on collision).
- **Camera:** orbit, zoom, pan; polar angle 2°–86° (cannot go under the bench or flip), distance 40–1500, pan target clamped; smooth moves (instant under `prefers-reduced-motion`); Top, Front, Iso, Reset, Fit all, Focus selection, fullscreen.
- **Filters:** all, power and ground, sensors, buses, motor and driver, peripherals, selected only. **Search:** component, GPIO or signal; Enter or click focuses the 3D item.
- **Layout (first version):** two arrangements, Assembled overview and Wiring layout. Replaced by the single bench layout and the three viewing modes; see `SIMPLIFIED_3D_REPORT.md`.
- **Live data:** the panel shows state, freshness, and a reading only when the live snapshot carries one with provenance; otherwise "—" / "unavailable". Nothing is animated as a measurement. The sensor LED lamps follow the firmware's LED mirror only when the handshake and fresh telemetry exist.
  **NOT VERIFIED with a live device**: none was attached, so the live-reading path was exercised only with the captured payload fixtures.
- **Startup:** shaders are compiled with `compileAsync` before the first draw, so the cold-cache compile no longer blocks the page in one 1.4 s call (the workspace says "Preparing the 3D scene…" meanwhile). See §8.
- **Lifecycle:** on-demand render loop (idle = 0 frames), no drawing while the page is hidden, a fresh canvas per engine, full disposal plus `forceContextLoss` on unmount, `webglcontextlost` hands over to the fallback.
- **Fallback and recovery:** without WebGL 2, on renderer failure, or on context loss, the tab shows the reason and the same data as the logical GPIO view and the wiring diagram; the Pin Table has every detail. A **Retry 3D view** button remounts the view with a fresh renderer (verified after a forced context loss: one canvas, frames drawn again).

## 5. Verified component and pin coverage

From the live model in the browser (`engine.model.counts`) and `hw_pins.json`:

| | |
|---|---|
| Components modelled | 12 of 12 registry components (esp32, motor, bts7960, a3144, ina219, ds18b20, adxl345, inmp441, rc522, sh1106, leds, buzzer) |
| Signal wires | 26 of 26 pin-table rows with a GPIO: pwm 4, pulse 1, i2c 6, onewire 1, i2s 3, spi 5, gpio_out 6 |
| Pads | 31 (26 assigned, 5 reserved); 26 pads have a wire |
| Rows without a GPIO | 0 |
| Not fitted (listed, not drawn) | ESTOP_INPUT, MOTOR_RELAY, LOCAL_RESET_BUTTON, RGB_PIN |
| Components with no pins | esp32 (controller), motor: shown as parts, no wire drawn |
| Physically verified wires | **0 of 26** |

"Verified" above means *covered from the firmware source and the registry*; it does not mean checked on hardware.

## 6. Unverified physical details (what is missing, and what would replace it)

- The development board model and its header order (needs the board's name or photo/datasheet). Pads are logical.
- The module-to-header mapping of every GPIO, i.e. whether GPIO 18 is really on the physical pin the model suggests.
- Dimensions, connector types and pin counts of every sensor and driver module (the models are generic silhouettes sized by approximation). Needs the exact modules' datasheets; replace in `parts.js`.
- Real wire colours, lengths and routing (arcs are stylised), and where each part is mounted on the rig.
- Power, ground, motor-power and shield wiring, supply voltages (not recorded by the firmware).
- That any wire is physically connected: all 26 are `verification_required`. The operator inspection flow in Diagnostics is what would change a wire to solid.
- The 3D view of the motor, driver and relay power path; the Digital Twin page holds the (separate) motor model.

## 7. Interaction demonstrations

Driven with a real mouse in Chrome (`e2e/hardware-3d-verify.mjs`), 30 checks, run at all three sizes, on two GPUs, at device pixel ratios 1, 1.5 and 2 and under 6× CPU throttle; all pass (the production-build run passes 29, the 30th being the review backend refusing the preview server's WebSocket origin):
click a part, a wire and a pad; selection survives a trip through the Pin Table and back and is highlighted there; search (component, GPIO, no-match); all seven filters with their wire counts (all 26, sensors 9, buses 15, motor 4, peripherals 13, selected 1, power "none recorded"); Top/Front/Iso; zoom limits; orbit limits; pan clamp; Reset; arrangement switch; All labels (14 visible, no pile-up); fullscreen; theme switch; idle and hidden rendering; six remounts; context loss → fallback → Retry; in-page selection latency; console clean.
Screenshots of these states are in `screenshots/after/3d/`.

## 8. Performance (measured; raw data in `measurements/*.json`)

Machine: this laptop, Chrome (headless), WebGL 2 through ANGLE/D3D11. GPUs: NVIDIA RTX 3050 Laptop (forced with `--force_high_performance_gpu`) and Intel UHD (Chrome's default here). Dev server unless stated.

| Run (1440×900 unless stated) | Orbit fps mean | Frame interval p50 / p95 / max | `render()` CPU ms (EMA) | Pixel ratio (lowest during orbit → after release) | Ready | JS heap |
|---|---|---|---|---|---|---|
| RTX 3050, 1366×768 | 143.8 | 6.9 / 7.1 / 13.9 | 3.2 | 1 → 1 | 2.6 s | 42 MB |
| RTX 3050 | 143.8 | 6.9 / 7.0 / 13.9 | 3.2 | 1 → 1 | 2.0 s | 49 MB |
| RTX 3050, 1920×1080 | 143.8 | 6.9 / 7.1 / 13.9 | 3.3 | 1 → 1 | 2.0 s | 52 MB |
| Intel UHD | 144.0 | 6.9 / 7.0 / 7.2 | 3.4 | 1 → 1 | 1.6 s | 50 MB |
| Intel UHD, DPR 1.5 | 140.8 | 6.9 / 7.1 / 20.9 | 4.1 | 1.5 → 1.5 | 2.0 s | 55 MB |
| Intel UHD, DPR 2 | 104.1 | 7.0 / 14.0 / 21.0 | 3.5 | 2 → 2 | 2.1 s | 38 MB |
| Intel UHD, DPR 2, 6× CPU throttle | 17.8 | 55.5 / 76.4 / 97.2 | 39.7 | **1.5** → 2 | 5.7 s | 55 MB |
| Production build (`vite preview`), RTX | 143.3 | 6.9 / 7.0 / 14.0 | 3.3 | 1 → 1 | 2.6 s | 52 MB |

- **Frame rate:** 144 fps is this display's rAF rate, not a rendering ceiling. The scene keeps up with it on both GPUs at DPR 1 and 1.5; at DPR 2 on the Intel GPU it runs at 104 fps mean (p95 14 ms).
- **Adaptive resolution:** the governor (shared `quality.js`) did not need to act in the unthrottled runs. Under 6× CPU throttle at DPR 2 (17.8 fps) it stepped the ratio down from 2 to 1.5 during the orbit and restored full resolution when the camera stopped. The throttled run is an emulation of a slow CPU, not a measurement of a slow machine.
- **Idle and hidden:** 0 frames in 2 s while idle (2 on the production run, limit 3) and 0 while the page is hidden. Orbit damping is per frame, so after a release the scene keeps drawing for about 1 s at 144 fps and about 3.5 s under 6× throttle, then stops.
- **Selection latency (in-page, pointer events → panel heading changed, 6 samples each):** 1.7–7.8 ms on both GPUs; 27–46 ms under 6× CPU throttle. Includes picking, the React update and the DOM commit; excludes paint.
- **Scene:** 364 draw calls, 45 270 triangles, 377 geometries, 81 textures, 21 shader programs; scene build 80–111 ms.
- **Start-up, cold browser profile (cold shader cache), production build, three fresh launches:** first frame at 1.9–2.6 s from navigation. Of that, engine construction is ~0.94 s (0.8 s is the shared PMREM environment build) and the first draw is ~125 ms; the shader compile (`compileAsync`) is ~0.7 s and no longer blocks the page in one call. Before `compileAsync` the same production build took ~4.0 s cold (init 0.97 s + one 1.44 s blocking first draw) and 0.9 s warm. Network is not the cost: every request finished within 350 ms.
  The longest main-thread stall during a cold start is now 1.4–2.2 s (module evaluation plus the environment build), where it was one 2.3 s stall followed by a 1.4 s one.
- **Bundle (production build):** `Pin3D` chunk 57.6 KB raw / 19.9 KB gzip, loaded on demand. `HardwareManager` 111.7 → 117.2 KB raw (32.96 → 34.3 KB gzip) including the simplified UI. `three` chunk 566.4 → 570.6 KB raw (shared with the motor twin). Main `index` chunk 270.2 → 270.5 KB.
- **Remount check:** six remounts leave one canvas and identical geometry (377) and texture (81) counts, no "too many WebGL contexts" warning.
- **Not measured:** GPU time (no timer queries), GPU memory, battery, a machine other than this laptop, a non-headless browser.

## 9. Test results

Re-run at the end of the work, on the final tree:

- Frontend unit/component, final run on the finished tree: `npx vitest run` — **56 files, 628 tests, all passed** (598 before this work; +28 scene-model tests, +2 Pin Mapping tests). `npx vite build` succeeds.
- New: `torqva_pin3d_scene.test.js` (28 tests: scene model from the registry data, never-verified-unless-registry-says-so, no invented power wiring, parts without pins, shared GPIO, automatic placement, selection semantics, filters, search, panel data, and the availability states: no device / responding / INA219 fault / silent board / unidentified / unknown, with nothing removed for being unresponsive). Added to `torqva_hardware_manager.test.jsx`: opens on the 3D tab and falls back with an explanation (and a working Retry) without WebGL 2; one selection means the same in every view.
- Updated with evidence: two tests and one e2e script clicked tabs named "Wiring diagram" and "Assignment table". The spec renames them "Wiring Diagram" and "Pin Table"; only the names changed.
- Real-browser: `hardware-3d-verify.mjs` 30/30 at 1366×768, 1440×900 and 1920×1080 (RTX 3050), 30/30 on the Intel UHD at DPR 1, 1.5, 2 and DPR 2 under 6× CPU throttle; 29/30 on the production build (the one failure: the review backend rejects the WebSocket origin of the preview server, a review-environment setting, not the app).
- `hardware-history-rows.mjs`: row height, overflow, expand and View history at all three sizes: PASS.
- Regression: `torqva-twin.e2e.mjs` (motor twin: 3D, orbit, picking, context loss, remounts, physical/simulation modes, themes, no writes): 46 PASS, 0 FAIL, run against the isolated :5181 environment (it caught the lazy-load regression described below). `hardware-manager-v3-review.mjs`: 42 captures, 0 layout problems, 0 page errors, 0 blocked writes. `hardware-manager-interactions.mjs`: 0 page errors, 0 blocked writes.
- `python scripts/check_repo_integrity.py` (fresh temporary git index so untracked files count as tracked): **0 errors**, 15 review items ("retired-sounding word" notes in backend, firmware and `wirelessWorkspace.jsx`, none in files this work created). `pytest backend/tests/test_repo_integrity.py`: 53 passed with the temporary index; with the real index one test (`test_this_repository_passes_every_integrity_check`) fails for the known untracked-files reason, not for this work.
- Backend tests were not run: no backend file was changed by this work.

Defects found by testing and fixed during the work (so they are not left in the code): the engine reused a canvas whose context had been released (renderer failed to start on remount) → a fresh canvas per engine; `PCFSoftShadowMap` no longer exists in three 0.186; a continuous render loop at idle (frames were running when nothing moved); the dark theme drew a black stage (a canvas-coloured fade blends towards black) → alpha-map floor; a pad click showed the component panel (`{gpio, component}` was resolved as a component selection); wires of other pads covered pads and swallowed their clicks; a `scrollIntoView` on opening the 3D tab displaced the whole app shell (removed); disposing an engine whose context was already lost logged a WebGL warning (guarded); a static import made the 3D support module load on every Hardware Manager page (caught by the existing Digital Twin e2e); an import cycle between `PinMapping.jsx` and `Pin3D.jsx` (caught by the integrity check).

## 10. Remaining limitations

- No physical verification of anything (see §6). The model is illustrative and says so.
- Procedural models are approximate silhouettes, not CAD; they are replaceable per component in `parts.js`.
- No screen-space AO; shadows only.
- Live-reading and handshaken-device paths of the 3D panel were tested with captured fixtures, not a live device.
- At 1366×768 the 3D stage is only partly visible before scrolling (about 340 px); Fullscreen gives the whole screen. The Hardware Manager page above the stage was not shrunk further.
- Touch input, `prefers-reduced-motion` and the real Fullscreen API were not exercised in a browser (headless toggles the workspace class; the camera code honours reduced motion by reading the media query, untested). Keyboard: the toolbar, search, filters and panel are keyboard-operable; the canvas itself is `role="img"` with a text description, and the Wiring Diagram and Pin Table are its text equivalents. Selecting inside the canvas needs a pointer (search is the keyboard route to the same selection).
- Measured on one laptop, headless Chrome, development server.
- Wire dashes are the only "unverified" cue besides the legend and panel text; there is no animated or other-colour treatment.

## 11. Modified files

Hardware Manager UI (Part A): `frontend/src/device/wifiProvisioning.jsx`, `frontend/src/hardware/{ConnectionsTab,HardwareManager,HardwareTab,BackupRestore,DiagnosticsTab,ConfigurationTab}.jsx`, `frontend/src/app/styles/{hardware,wifi}.css`.
3D twin (Parts B–F): new `frontend/src/hardware/PinMapping.jsx` (rewritten), `frontend/src/hardware/pinStyle.js`, `frontend/src/hardware/pin3d/{scene,parts,engine}.js`, `frontend/src/hardware/pin3d/Pin3D.jsx`.
Tests: new `frontend/src/tests/torqva_pin3d_scene.test.js`; changed `frontend/src/tests/torqva_hardware_manager.test.jsx`.
E2E/review scripts: new `frontend/e2e/{hardware-manager-v3-review,hardware-3d-shots,hardware-3d-probe,hardware-3d-verify,hardware-history-rows}.mjs`; changed `frontend/e2e/{wifi-provisioning-review,hardware-manager-interactions}.mjs`.
Docs: `docs/architecture/REPOSITORY_STRUCTURE.md`, this report and `docs/reports/hardware-manager-v3/` (screenshots, measurements).
Also changed during the final review: `engine.js` start-up (`compileAsync`, init marks), the Retry button in `PinMapping.jsx`, the removal of the auto-scroll in `Pin3D.jsx`, two-column inventory rows at ≥1700 px in `hardware.css`.
Not touched: backend, firmware, the motor twin (`shared/twin3d/*`), calibration, protections, OTA, the Firmware Manager.

### A mistake in this session, and what was done about it

Running `hardware-manager-interactions.mjs` for the regression check wrote its screenshots into the previous task's report folder (`docs/reports/hardware-manager/screenshots/after/`), replacing 20 `interaction-*` images there with captures of the new UI. That folder is untracked, so the originals cannot be restored from git, and the V2 README does not cite them. The 20 images were moved to `screenshots/after/interactions/` here, where they belong, and the script now writes there.
