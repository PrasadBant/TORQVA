# 3D Pin Digital Twin: simplified and refined

Status: implemented in software and verified in a real browser against the isolated simulation review backend (:8012 backend, :5181 Vite). **Nothing here was verified on the
physical rig.** No serial port was opened, no motor operated, no firmware flashed, no OTA run; the owner's backend on :8000 and dev server on :5173 were never touched.
Not committed, not pushed.

This refines the first version described in [`REPORT.md`](REPORT.md); it does not rebuild its architecture. The scene model, the shared selection shape, the lazy chunk,
the WebGL fallback, the on-demand render loop and the quality governor are the same. The motor Digital Twin (`shared/twin3d/assembly.js`, `look.js` `pcbTexture`) is untouched.

## 1. What changed, in the order of the brief

| Brief | Now |
|---|---|
| Simplify the default view | **Overview** is the default and draws no wiring. The ESP32-S3 sits in the centre at 2× its size; sensors stand in a back bay, motor and driver and peripherals in two front bays, each on a labelled plate. The scattered ring layout and both arrangements are gone. |
| Three viewing modes | **Overview** (all parts, no wires), **Inspect** (a selection's own pins, signals and wires; unrelated parts dimmed to 50 %), **Full wiring** (all configured connections, with the filters). Choosing a part in Overview switches to Inspect; clearing it returns. |
| Realism | New procedural models: black-mask PCB with real holes and tin rings, gold header pins with tapered tips, shielded WROOM module with antenna meander, two USB-C shells, tact buttons, SMD passives, QFN/gull-wing chips with pin-1 marks, heat-sink combs, green screw terminals with slotted heads, OLED glass over a flex tail, 5 mm LEDs, a buzzer, a steel-can motor with shaft key. Studio lighting and soft shadows are the motor twin's (`studioEnvironment`). |
| Wiring | Orthogonal routes with rounded corners, one track per pad in a corridor sized by the track count, so wires do not cross in the corridor. In Inspect both endpoints are lit and enlarged and the chosen wires are drawn over whatever stands in front of them. Dashed = configured, not verified: all 26 are dashed. |
| Screen use | The stage height is computed from the viewport (min 400 px), so the whole stage is on screen at scroll 0. The toolbar floats over the stage; the details panel is an overlay that exists only while something is selected; the camera shifts so the model stays centred in the free area. The page header on the Hardware Manager is compacted below 860 px height; the notice is one line with More/Less. |
| Accuracy | Pad order, signals, classes and states still come from the registry payload and the firmware pin config. No pin number is hard-coded in the scene. Nothing is drawn for power, ground or motor power (not recorded). |
| Preserved | 12 components, 26 wires on 26 distinct pads, selection of pin / component / wire, search, filters (now in Full wiring), camera controls, fullscreen, shared selection with the Wiring Diagram and Pin Table, live hardware state on frames/LEDs/labels, WebGL fallback and retry, lazy loading, adaptive pixel ratio, light and dark themes. |

Selection behaviour worth knowing: choosing something (click, search, table) frames it with its wires; clearing it undoes that framing unless the person has moved the camera
since. Selecting the controller relates to every wire, so it lights its pads and partner parts, draws no wires, and offers **Show all wiring**.

## 2. What the models are, and are not

Every model is **illustrative and not to scale**; the panel says so ("Illustrative" button, "About this view"). They are generic representations of the module classes in the
registry (for example a TO-92 Hall sensor, an INA219 breakout, a BTS7960 driver board with two heat sinks, a 1.3″ OLED module). **NOT VERIFIED:** that any of them matches the
physical module on the rig in dimensions, header position or layout. Pads on the ESP32 are in *logical* order grouped by the part they serve, not a drawing of the header; the
board note says so. No PCB traces are drawn. No unknown GPIO, power or ground connection is invented.

## 3. Verification (real browser, Chrome on this laptop)

`e2e/hardware-3d-verify.mjs`: **40 checks, 40 passed**, at 1366×768, 1440×900 and 1920×1080 (RTX 3050, DPR 1) and at 1366×768 on the Intel UHD iGPU at DPR 2 and 1.5. The run
covers: default mode is Overview with 0 wires visible; the stage is on screen at scroll 0; real-mouse picking of a part, a wire and a pad; search; filters; Full wiring shows
26 of 26; Inspect on INA219 shows exactly 2 wires with INA219 at opacity 1 and RC522 at 0.5; Inspect on the controller draws none and offers Show all wiring; Overview and Clear
both return the camera to the bench view (distance 496.1 against 496.6 first view); camera limits; fullscreen; theme switch; idle render; hidden page; six remounts with equal GPU counts; context loss → fallback → retry; no console errors.
Measurements are in `measurements/simplified_verify_*.json`. The iGPU runs were made before the last cosmetic change (bay captions hidden while inspecting); that change does not touch rendering cost.

No-scroll check (stage rect at scroll 0 against the viewport height):

| Viewport | Stage top → bottom | Viewport height |
|---|---|---|
| 1366×768 | 321 → 758 | 768 |
| 1440×900 | 341 → 886 | 900 |
| 1920×1080 | 347 → 1066 | 1080 |

At 1366×768 the stage is 437 px high. The page above it (title, tabs, sub-tabs, header row, one-line notice) takes 321 px; that chrome is compacted but not removed.

### Performance against the first version

| | First version | Now |
|---|---|---|
| Draw calls | 364 | 214 |
| Triangles | 45,270 | 59,316 (+31 %) |
| Geometries after load | 377 | 236 |
| Textures / programs | 81 / 21 | 83 / 22 |
| Time to ready (RTX, DPR 1) | 1.9–2.6 s | 2.2–2.9 s on the three runs; 1.7 s and 2.3 s on the iGPU runs (run-to-run noise is of the same size as the difference) |
| Orbit, RTX 3050, DPR 1 | ≈144 fps (display cap) | 144 fps, p95 frame 7.1 ms |
| Orbit, Intel UHD, DPR 1.5 / 2 | not measured on this version before | 135.5 fps / 93.8 fps mean; p95 13.8 / 14.1 ms; pixel ratio held at 1.5 / 2 |
| Selection latency (in page, 6 samples) | 3.5–6.4 ms | max 5.3–7.6 ms across the runs |
| Idle frames in 2 s | 0 | 0–2 |
| `Pin3D` chunk (raw / gzip) | 57.6 / 19.9 KB | 77.3 / 27.2 KB (+19.7 / +7.3 KB) |

Draw calls fell because each part's static meshes are merged per material; the triangle count rose because the models are more detailed (gold pins, rounded housings,
heat-sink combs). Shader compile warnings (X4122, precision) from ANGLE/D3D are the same class as before and are excluded from the console check.

### Screenshots

`screenshots/simplified-3d/`: 9 states × 3 sizes × 2 themes = 54 images and 6 console logs (all "console clean"): default Overview, selected sensor (INA219) Inspect, selected GPIO
Inspect, Full wiring, Top (Full wiring), Top (Overview), Isometric, fullscreen. Fullscreen: `document.fullscreenElement` was set in this headless Chrome, so the shot is a real fullscreen.
The first version's images in `screenshots/after/3d/` are kept as history and were not overwritten.

### Tests

- `torqva_pin3d_scene.test.js`: 40 tests (was 28). New: pads grouped by the serving part, sensors back / others front by registry group, a new component lands in its bay, the bench
  layout (finite positions, no overlaps, corridor, plates), and the mode rules (`wireShown`, `modeAfterSelection`). Tests that pinned the removed arrangements were replaced
  with these; that is a deliberate design removal (No-Legacy), not a weakened test.
- `npx vitest run --testTimeout=30000`: **56 files, 640 tests, all passed.** With the default 5 s timeout, one or two page-sweep tests in `torqva_app.test.jsx` timed out in the
  full parallel run (different ones on different runs) and passed alone (12/12). They do not touch the 3D code. Whether that was already the case before this work was **not
  established** (no baseline run on the untouched tree).
- Motor twin regression, `e2e/torqva-twin.e2e.mjs`: 46 PASS, 0 FAIL, exit code 0.
- `npx vite build`: passes.

## 4. Known limits

- Models are generic and not to scale (section 2); nothing is verified against the physical rig.
- The default Overview at 1366×768 shows 12 part-name labels; neighbours step up a tier with a leader line. Pin and wire labels appear on demand.
- In Full wiring, shared buses lie close together; clicking a trunk shared by several wires selects the pin, as before. Overlapping wires can only be told apart by selecting.
- Inspect on a part whose pads sit directly across from it (the back-row sensors) draws very short wires; that follows from the layout, not an error.
- The unit tests do not exercise WebGL (jsdom); rendering is checked only by the browser scripts above, on one machine and one browser (Chrome), at three sizes.
- Touch input and a real mouse wheel were not exercised beyond what Playwright dispatches.

## 5. Files

Changed: `frontend/src/hardware/pin3d/{scene,parts,engine}.js`, `frontend/src/hardware/pin3d/Pin3D.jsx`, `frontend/src/hardware/PinMapping.jsx`,
`frontend/src/app/styles/hardware.css`, `frontend/src/tests/torqva_pin3d_scene.test.js`, `frontend/e2e/hardware-3d-verify.mjs`, `frontend/e2e/hardware-3d-shots.mjs`,
`docs/architecture/REPOSITORY_STRUCTURE.md`, `docs/reports/hardware-manager-v3/REPORT.md` (superseded notes). New: this report, `screenshots/simplified-3d/`, `measurements/simplified_verify_*.json`.
