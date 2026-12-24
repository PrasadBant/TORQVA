# Phase 8B: photorealistic, explorable Digital Twin

Status: implemented and tested in software, approved for commit by the owner on 24 December 2026. Hardware was disconnected for the whole phase.

The work had two rounds. Round 1 rebuilt the motor, the lighting and the rendering. Round 2 made every component of the rig selectable and explained, added the guided tours, and
gave the boards, the supply and the wiring the same level of detail.

## Result

The existing Digital Twin was reworked in place; there is no second implementation. The model has 39 components that can be selected, isolated and hidden one by one: the motor and its
13 parts, the sensors, the electronics, the mounting parts and the wiring. Each has a plain-language explanation and says what is known about it.

**The inside of the motor is representative, not measured. The positions of the parts on the rig are not verified either.** The interface, the exported pictures and
`REFERENCES.md` say so.

## What is modelled and what is illustrative

| Basis | Parts |
|---|---|
| Dimensioned on a 775-size data sheet | Can, overall and shaft lengths and diameters, bosses, M4 holes, terminals |
| Scaled from that drawing (about 1 mm uncertain) | Flux ring, sheet thickness, corner radii, ventilation slots |
| Fitted according to the firmware configuration; board shape typical, position not verified | Controller, driver, INA219, Hall sensor, DS18B20, ADXL345, microphone, RFID reader and key, OLED, LEDs, buzzer, signal and USB wiring |
| Named in the hardware notes; size, shape and position illustrative | Base, bracket, motor support, disc and its magnet, 24 V supply, power wiring |
| Representative of this kind of motor | Magnets, rotor core, windings, commutator, brushes and holders, bearings |
| Explanation only, never live data | Moving current, magnetic-field, push and rotation arrows in the tours |

RS-775 is a size family. The rig's motor was not measured or opened and its manufacturer is not recorded. Slot count, turns, wire size, magnet material and bearing type are
unknown and not claimed. No ambient temperature sensor and no emergency stop is drawn or listed. Details: `REFERENCES.md`.

**Voltage:** the hardware notes and the drawing say 24 V. The simulator uses a 12 V supply by default, so a simulated reading near 11 V is expected and is marked as simulated.

## Exploring

- **Explore components** opens a searchable component tree and numbers on the model. Hovering highlights a part. Selecting one moves the camera to a side from which it can be seen.
- A row of quick actions with words is always visible above the model: Reset, Explode / Put together, zoom, Fit, Focus, Isolate, Hide, Show all, Present and Full screen.
  Reset returns to the whole model.
- Assembled, transparent, cutaway and exploded views, the last with a continuous slider.
- Each component explains where it is, what it does, how it works, why it matters, what a problem can look like, and what TORQVA measures about it. A symptom is never presented as
  proof of an internal failure.
- **Inspection** walks through 15 components from the outside to the inside. **How it works** explains in 8 short animated steps how electricity becomes rotation. It is marked
  "Illustration, not live data" and does not use or change the reported speed.
- Presentation view with optional slow rotation and PNG export, labelled "3D render, not a photograph".
- Exploring belongs to the 3D model. Switching to the 2D drawing ends it.
- Every control changes the drawing only. None sends a request to the rig.

## Telemetry and honesty

- Shaft motion follows only a valid, current speed. Unknown motion freezes the shaft, and missing, stale, disconnected and replayed data are named on the canvas.
- Readings beside a part carry their source and state: live, simulated, derived, stale or unavailable. Physical Mode without a board shows no values and never changes to simulation.
- *Thermal* applies the single housing reading to the metal housing. There is no temperature field and no internal temperature.
- *Vibration* moves the drawing by an illustrative amount that follows the RMS value; it is not a displacement.
- *Electrical flow* follows the measured current only. It stands still when the reading is stale or missing.
- The magnetic field and the push on the coils appear only in the tour, as an explanation. Nothing measures or calculates them.
- No fault probability is assigned to a part, and no AI threshold was changed.

## Architecture

The 3D code is in `frontend/src/shared/twin3d/`, the page and its texts are beside it in `frontend/src/shared/`.

| File | Responsibility |
|---|---|
| `twinParts.js`, `twinGuide.js` | Components with their positions; explanations, basis and tour steps |
| `twinExplore.js`, `twinExplorer.jsx` | Rules of the view state; search, tree, actions and explanation panel |
| `motorSpec.js`, `motor.js`, `motorWindings.js`, `geometry.js` | Motor dimensions with their basis, solids, coils, shared geometry helpers |
| `assembly.js`, `wires.js` | The rig: solids grouped by part and material; routes of the wiring |
| `streams.js` | Moving arrows of the tours and the electrical-flow overlay |
| `materials.js`, `surfaces.js`, `finish.js`, `stage.js` | Materials, generated surface textures, unevenness of real surfaces, lights, bench and reflections |
| `pipeline.js`, `presets.js` | Rendering passes, quality presets |
| `sectionCap.js`, `xray.js`, `studies.js`, `viewModes.js` | Section faces, see-through casing, overlays, shared definitions |
| `engine.js` | Scene, camera, picking, draw-on-demand loop, context recovery |
| `viewport.jsx`, `overlay.js`, `PartCard.jsx`, `TourCard.jsx` | Toolbar, labels, reading and tour cards |

`look.js`, `quality.js` and `rendererPool.js` are shared with Pin Mapping and were not changed.

## Rendering

- **Realism pass after round 2.** The rig stands on a bench that fades out, and the USB cable lies on it. Metals have uneven sheen and rolled lines, and flat tops carry a trace of dust.
  The heat sink, base plate and stand-offs have sharper shapes. Direct light and shadow are stronger, and the depth of field of Cinematic is weaker. Selected and flagged parts keep
  their real colour and are marked by a thin outline, a label and a marker.
- The bench, the dust and the surface marks are a setting. They are the same on every drawing and say nothing about the condition of the rig.
- "Save image" leaves the bench out, so the model can be placed on any background.
- Physically based metal, copper, plastic, magnet and board materials. All geometry, surface detail and reflections are generated in code. No model, photograph, texture or font was
  downloaded or added, and there is no new package. The renderer is three.js 0.186.1 (MIT), already a dependency.
- While something moves, the scene is rasterised with multisampling. Once it is still, a fixed number of slightly shifted pictures is averaged, with screen-space ambient occlusion,
  and drawing stops. **This is not ray tracing or path tracing.**

| Preset | Averaged pictures | Purpose |
|---|---|---|
| Eco | none | Weak GPUs, battery |
| Balanced (default) | 12 | Everyday use |
| High | 32 | Discrete GPU |
| Ultra | 64 | Still inspection |
| Cinematic | 96, depth of field | Presentation pictures |

Presets change resolution, sampling and shading only, never geometry or data.

## Measurements

Laptop on AC power, headless Chrome 159 with a real GPU (Direct3D 11 through ANGLE), device pixel ratio 1, camera dragged with the frame limit off. Three runs of each version, taken
alternately. The table gives the lowest and highest result. These are uncapped rendering rates, not what a 60 Hz display shows.

| GPU, Balanced | Size | Round 1, FPS | Final, FPS | Round 1, p95 ms | Final, p95 ms |
|---|---|---|---|---|---|
| RTX 3050 Laptop | 1366×768 | 179 to 199 | 153 to 159 | 6.4 to 7.6 | 7.3 to 8.4 |
| RTX 3050 Laptop | 1920×1080 | 144 to 151 | 132 to 143 | 7.6 to 8.7 | 8.2 to 9.8 |
| RTX 3050 Laptop | 2560×1440 | 118 to 123 | 115 to 136 | 10.5 to 10.6 | 9.1 to 11.6 |
| Intel UHD | 1366×768 | 52 to 63 | 57 to 59 | 21.4 to 25.5 | 22.5 to 24.5 |
| Intel UHD | 1920×1080 | 42 to 44 | 34 to 40 | 29.0 to 30.8 | 32.0 to 56.4 |
| Intel UHD | 2560×1440 | 26 to 29 | 26 to 27 | 40.9 to 65.1 | 48.3 to 49.9 |

**What became slower:** the final version is slower on the RTX 3050 at 1366×768 and 1920×1080, and on Intel UHD at 1920×1080. In the other three cases the ranges overlap.
**The final version does not reach 60 FPS on Intel UHD at any of these sizes.**

Absolute rates vary between sessions: the same round 1 build measured 166 to 172 FPS on the RTX 3050 and 66 on Intel UHD at 1366×768 earlier the same day. Only the comparison
within one session is reliable. The version before the phase was not measured again in this session.

Higher presets at 2560×1440 on the RTX 3050, two runs of each version:

| Preset | Round 1, FPS | Final, FPS | 60 FPS target |
|---|---|---|---|
| High | 41 to 44 | 38 to 42 | **not met** |
| Ultra | 16 to 17 | 17 | **not met** |

Earlier the same day the round 1 build measured 76 (High) and 41 (Ultra). It was slower in this session too, so the difference is not caused by the final changes. The cause was not
found. The lower numbers are the ones to plan with. Cinematic was not measured again (41 in the earlier session). Balanced is the preset for 1440p use.

| Measure, same session | Round 1 | Final |
|---|---|---|
| Draw calls, shadow pass included | 268 | 295 |
| Triangles drawn, shadow pass included | 414,055 | 474,159 |
| Geometries / textures / programs | 142 / 26 / 33 | 156 / 27 / 33 |
| JavaScript heap, garbage collected | 14.2 to 14.5 MB | 14.7 to 15.0 MB |
| Frames drawn while idle | 0 | 0 |

Compared with the version before the phase: 114,321 triangles then (earlier session), all JavaScript 6,654,066 to 6,767,245 bytes (+1.7 %) and 3D viewport chunk 81,218 to 160,814
bytes, both including the realism pass. No model or texture files in either version.

**Realism pass, measured against round 2** (Balanced, three alternating runs of each, a later session):

| GPU | Size | Round 2, FPS | Realism pass, FPS |
|---|---|---|---|
| RTX 3050 Laptop | 1366×768 | 167 to 180 | 143 to 151 |
| RTX 3050 Laptop | 1920×1080 | 134 to 140 | 131 to 136 |
| RTX 3050 Laptop | 2560×1440 | 117 to 119 | 113 to 115 |
| Intel UHD | 1366×768 | 57 to 59 | 49 to 54 |
| Intel UHD | 1920×1080 | 35 to 40 | 30 to 36 |
| Intel UHD | 2560×1440 | 26 to 27 | 24 to 25 |

It is slower in every case, by about 3 % on the RTX 3050 at 2560×1440 and about 10 % on Intel UHD. One round 2 run on the RTX 3050 at 1920×1080 stalled at 58 FPS and is left out of the
table; during development one run of the new version on Intel UHD stalled at 9 FPS. Neither came back in the repeated runs, and the cause was not found. The pass adds one texture,
four shader programs and about 2,400 triangles, and no draw calls. High, Ultra and Cinematic were not measured again.

**Selecting a component:** all 39 were selected in the assembled, cutaway and exploded views. The page was blocked for at most 102 ms (RTX) and 118 ms (Intel), and for less than 50 ms in
the median case. The first version of the camera search blocked for up to 1,143 ms; it was replaced.

## Memory and WebGL lifecycle

- Twenty visits to the page: event listeners stay at 355 and page elements at 3,112. The heap rises from 11.9 to 14.7 MB and levels off (round 1 build: 14.4 MB).
- **Correction:** the first version of this report described a permanent rise of about 0.24 MB and 115 listeners per visit. The measuring script caused it, by keeping references to
  removed pages. It does not occur when the script keeps none.
- Twelve rounds of exploring and touring on one page: heap 13.7 to 16.3 MB, geometries 156 to 179 and then constant.
- Eight visits leave one canvas and no additional geometries or textures. A lost graphics context is recovered with the view intact.

## Verification

| Check | Result |
|---|---|
| Complete frontend suite | 1,134 of 1,134 in 92 files. In one earlier run, one test of the Diagnostic Investigation page failed; it then passed three times alone and in the repeated complete run. That page was not changed. The cause of the single failure was not found |
| `twin-explore.e2e.mjs` (new): simulation / live board / stale / no device | 31 of 31, 4 of 4, 4 of 4, 4 of 4 |
| `twin-views.e2e.mjs` (new) | 36 of 36 |
| `twin-hardware.e2e.mjs` | 80 of 80 in two consecutive runs. One earlier run gave 79: the LED state was read before the test data had arrived |
| `torqva-twin.e2e.mjs` | 46 of 46 |
| `ui-interactions.mjs`, whole application | 317 of 317 |
| Backend tests of the recommendation text (round 1) | 20 of 20 |
| Complete regression (`run_all_checks.py`) before the commit | Passed: backend 3,267 passed and 2 skipped of 3,269, frontend, production build and integrity check. None of the 3,458 runtime data files changed |
| Production build | Built, no errors |
| Secret scan (Gitleaks) and repository integrity check | No leaks; 0 errors, and 53 of 53 tests of the check itself. |

"Live board" and "stale" used a simulated board, not hardware.

**Not run:**

- `twin-final.e2e.mjs`: it needs real recordings, which the isolated test data does not contain. Its selectors were updated, but the script was not executed.
- 3840×2160, other browsers, other GPUs, a physical 1440p monitor, a screen reader, and telemetry from the real rig: NOT VERIFIED.

## Isolation and production data

All checks used an isolated backend with synthetic data, and a simulated board. No serial port was opened, no physical command was sent, and no firmware was changed.

**Three production data files changed during the phase, on 24 December at 19:40:49:** `action_recommendations.json`, `diagnostic_investigations.json` and `recovery_verifications.json`. This
was when the normal application was started at the owner's request; the backend saves its history again at start. The tests did not cause it. Copies of the earlier files were kept.
The same behaviour may explain some of the earlier unexplained data changes, but that is not proven. The round 2 tests changed none of the 3,458 production data files.
The 20 quarantined models and the seven excluded recordings were not touched.

## Action Recommendations text

The ramp recommendation now says that the requested ramp is recorded and not sent to the simulator. The recommendation logic is unchanged.

## What is needed for a more exact model

No photograph or CAD file of this rig or motor was available. In order of usefulness:

1. **Motor label**, readable, and photographs of the motor from the shaft end, the terminal end and both sides.
2. **Caliper measurements:** can diameter and length, flux ring length and diameter, shaft diameter and free length, front boss, distance between the mounting screws.
3. **Whole rig** from the front, back, both sides and straight above, with a ruler on the base plate.
4. **Disc and Hall sensor:** disc diameter, thickness and holes, position of the magnet, gap to the sensor.
5. **Each board** from the front and back, and close-ups of the wiring at both ends with its colours.
6. **Supply label**, and the manufacturer's drawing or STEP file of the exact motor if it exists.

The inside can only be confirmed by opening a motor of the same type or from a manufacturer's section drawing.

## Acceptance criteria

| Criterion | Status |
|---|---|
| Visible improvement, lighting and realism | For the owner to judge; no realism score is given |
| Mechanically coherent motor with internal detail | Met; the inside is representative |
| Every reasonable component selectable and explained | Met, 39 components |
| Exploded, cutaway, transparent views and tours | Met |
| Telemetry stays truthful | Met with simulation, a simulated board, stale data and no device; real rig NOT VERIFIED |
| Smooth interaction | Met on the RTX 3050 with Balanced; Intel UHD is usable but below 60 FPS |
| Both themes, compact desktop, keyboard | Met |
| No idle rendering, bounded memory, WebGL protections | Met |
| Control, security and production data | No control or authentication code changed; data as described above |

## Remaining limitations

1. The inside of the motor is representative, and positions on the rig are not measured.
2. Intel UHD stays below 60 FPS. High and Ultra do not reach 60 FPS at 2560×1440 on the RTX 3050.
3. Labels can cover part of the drawing in close-up and exploded views. The number of a part behind another part is drawn faint once the camera is still.
4. The documented deficiencies of the physical equipment protection are unchanged and need a separate review before powered operation.

## Pictures

Pictures of the required views in both themes are kept outside the repository, in the folder `phase8b` of the project's data folder. The current set is in `r2/final`; the before and after pairs of the realism pass are in `r3`.

## Changed files

Modified (21):

- `CHANGELOG.md`
- `backend/tests/test_torqva_recommendation_engine.py`
- `backend/torqva/intelligence/recommendation.py`
- `docs/architecture/PROJECT_OVERVIEW.md`
- `frontend/e2e/README.md`
- `frontend/e2e/torqva-twin.e2e.mjs`
- `frontend/e2e/twin-final.e2e.mjs`
- `frontend/e2e/twin-hardware.e2e.mjs`
- `frontend/e2e/twin-shots.mjs`
- `frontend/e2e/ui-interactions.mjs`
- `frontend/src/app/styles/twin-sim.css`
- `frontend/src/shared/twin.jsx`
- `frontend/src/shared/twin3d/assembly.js`
- `frontend/src/shared/twin3d/engine.js`
- `frontend/src/shared/twin3d/overlay.js`
- `frontend/src/shared/twin3d/viewport.jsx`
- `frontend/src/shared/twinParts.js`
- `frontend/src/shared/twinPhysMap.js`
- `frontend/src/shared/twinReplayBar.jsx`
- `frontend/src/tests/torqva_twin3d.test.jsx`
- `frontend/src/tests/torqva_twin3d_engine.test.js`

New (28):

- `docs/reports/digital-twin-photorealistic-v1/REFERENCES.md`
- `docs/reports/digital-twin-photorealistic-v1/REPORT.md`
- `frontend/e2e/twin-explore.e2e.mjs`
- `frontend/e2e/twin-tools.mjs`
- `frontend/e2e/twin-views.e2e.mjs`
- `frontend/src/shared/twin3d/PartCard.jsx`
- `frontend/src/shared/twin3d/TourCard.jsx`
- `frontend/src/shared/twin3d/finish.js`
- `frontend/src/shared/twin3d/geometry.js`
- `frontend/src/shared/twin3d/materials.js`
- `frontend/src/shared/twin3d/motor.js`
- `frontend/src/shared/twin3d/motorSpec.js`
- `frontend/src/shared/twin3d/motorWindings.js`
- `frontend/src/shared/twin3d/pipeline.js`
- `frontend/src/shared/twin3d/presets.js`
- `frontend/src/shared/twin3d/sectionCap.js`
- `frontend/src/shared/twin3d/stage.js`
- `frontend/src/shared/twin3d/streams.js`
- `frontend/src/shared/twin3d/studies.js`
- `frontend/src/shared/twin3d/surfaces.js`
- `frontend/src/shared/twin3d/viewModes.js`
- `frontend/src/shared/twin3d/wires.js`
- `frontend/src/shared/twin3d/xray.js`
- `frontend/src/shared/twinExplore.js`
- `frontend/src/shared/twinExplorer.jsx`
- `frontend/src/shared/twinGuide.js`
- `frontend/src/tests/torqva_twin_explore.test.jsx`
- `frontend/src/tests/torqva_twin_views.test.jsx`
