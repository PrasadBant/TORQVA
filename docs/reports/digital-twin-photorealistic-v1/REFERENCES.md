# Digital Twin motor: references, accuracy and asset provenance

The motor of the rig is an "RS-775". That is a **size family**, not one motor: many manufacturers sell motors of this size with different lengths, shafts, slot counts and
windings. The project's records name no manufacturer for the rig's motor, and **the motor was not measured or opened**. The 3D model is therefore a drawing of a
typical motor of this size. It is not manufacturing CAD and must not be used to order or make parts.

## Sources

| Source | Used for |
|---|---|
| Transmotec, "775 series" data sheet, page 26 (outline drawing), read from a copy at `https://www.mikrocontroller.net/attachment/522421/RS_775.pdf` | Outer dimensions and the visible openings |
| The rig layout already in the repository (`frontend/src/shared/twinParts.js`) | Where the motor, bracket, disc and sensors sit |

Only dimensions were taken from the data sheet. Its drawing is copyrighted: it is not reproduced in this repository, in the application or in the report.

## What each dimension rests on

The dimensions are in one file, `frontend/src/shared/twin3d/motorSpec.js`, each with its class. The Component panel shows the basis of every part.

| Class | Meaning | Parts |
|---|---|---|
| DATASHEET | Dimensioned on the outline drawing | Can diameter 42.4 mm, largest diameter 44.6 mm, body length 66 mm, overall length 94 mm, shaft 5 mm with 19 mm beyond the face, front boss 17.5 x 5.8 mm, rear boss 17.5 x 6.5 mm, two M4 holes 29 mm apart, terminals 4.8 x 0.5 mm, 35 mm apart |
| SCALED | Visible on that drawing but not dimensioned; scaled from it, about 1 mm uncertain | Length and gap of the flux ring, sheet thickness, corner radius, ventilation slots in the face, can and end cap |
| REPRESENTATIVE | Not visible from outside, no source for this motor; typical of a two-pole brushed permanent-magnet motor | Magnets, rotor core, windings, commutator, brushes and holders, bearings |

**Not known, and not claimed:** the number of armature slots and commutator segments, turns, wire size, winding pattern, magnet material and arc, brush material, and whether the
bearings are ball bearings or sintered bushings. The model draws one representative slot count, kept in a single constant (`SLOTS`).

## Assets

| Asset | Origin | Licence |
|---|---|---|
| All geometry (motor, rig, boards) | Original, generated in code at run time | Part of this repository |
| All surface textures (brushed and cast metal, laminations, board print, labels, uneven sheen and dust) | Original, generated in code at run time from fixed seeds | Part of this repository |
| Reflection environment (studio light boxes) and the bench under the rig | Original, generated in code | Part of this repository |
| three.js 0.186.1 (renderer, `GTAOPass`, `OrbitControls`) | npm, already a dependency before this work | MIT |

No model file, photograph, texture pack, environment image or font was downloaded or added. No manufacturer logo or part marking is drawn.
