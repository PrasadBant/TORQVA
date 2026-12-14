# Pin Mapping 3D Studio V2: evidence (13–14 Dec 2026)

All runs were on the review environment (backend on :8012 with no device, Vite on :5181), at 1440x900, with the laptop on AC power. Each GPU was measured under the same conditions before and after the change.

| Folder / file | What it is |
|---|---|
| `baseline/verify_1440x900.json`, `baseline/verify_igpu_1440x900.json` | `e2e/hardware-3d-verify.mjs` before any change (55/55 on each GPU) |
| `baseline/screenshots/` | the old three-mode workspace (light and dark at 1440x900, light at 1366x768) |
| `after/verify_1440x900.json`, `after/verify_igpu_1440x900.json` | the same script on the final code (56/56 on each GPU) |
| `after/verify_dgpu_stable_1.json` | a run on the dGPU before the part cache was added: 54/55, with the full rebuild median at 151 ms (FAIL) |
| `after/studio_verify_1440x900.json` | `e2e/pin3d-studio-verify.mjs`, 106/106: modes, tracing, search, guide, camera, export, quality, themes, layout audit at five sizes, mocked telemetry states, and a 180 s session on the iGPU |
| `after/screenshots/`, `after/layout-before/`, `after/layout-after/` | the after state and the layout fixes |

## Performance

| | dGPU before | dGPU after | iGPU before | iGPU after |
|---|---|---|---|---|
| Orbit FPS (mean) | 144 | 123.1 | 113.1 | 104.3 |
| Frame time p50 / p95 / max (ms) | 6.9 / 7.0 / 7.2 | 7 / 13.9 / 20.9 | 7.0 / 20.8 / 34.7 | 7 / 14.0 / 27.8 |
| Draw calls / triangles while orbiting | 164 / 83.5k | 233 / 155k | 164 / 83.5k | 234 / 155k |
| Full rebuild, median of 5 (ms) | 140.1 | 142.7 | 136.7 | 131.0 |
| Rebuild with parts cached, median of 5 (ms) | n/a | 47.9 | n/a | 45.8 |

The "before" orbit view drew no wiring. The "after" orbit draws all 26 wires, because the new Overview shows them. The comparable "before" scene is the old Full mode: 232 calls and 165k triangles. That scene was never orbit-timed, so the FPS numbers do not compare like with like.

During the 180 s iGPU session, the JS heap went from 41.6 MB to 44.6–46.9 MB. Geometries held at 297–298 and textures at 30.

## Bundle (`vite build`)

| Chunk | Before | After |
|---|---|---|
| Pin3D | 159.95 kB (53.20 kB gzip) | 204.48 kB (67.40 kB gzip) |
| three | 573.40 kB (145.98 kB gzip) | 573.40 kB (145.98 kB gzip) |
