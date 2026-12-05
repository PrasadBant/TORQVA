# Hardware Manager V2.0: verification record

Design: [docs/architecture/HARDWARE_MANAGER.md](../../architecture/HARDWARE_MANAGER.md). This file records what was measured and what was **not**.

## Software verification

| Check | Result |
|---|---|
| Hardware Manager backend tests (`backend/tests/test_torqva_hardware_manager.py`) | 45 passed |
| Route/role audit (`test_torqva_feature_audit.py`, all new routes listed with their roles, viewer and operator refused on admin routes) | 13 passed |
| Full backend suite (`python -m pytest backend/tests -q -x`, run with the new files staged in a temporary index) | reached `[100%]` with no `F` or `E` in any progress line and no failure summary (checked in the log; the run used `-q -q`, so there is no count line to quote) |
| Frontend (`npx vitest run`) | 54 files, 565 tests passed |
| `npx vite build` | built, no errors |
| `scripts/check_repo_integrity.py` | **5 errors on the working tree** (all are references to new files that are not tracked yet: the new architecture doc, its links, and the audit test's comment); **0 errors once the new files are tracked**, verified with a temporary git index. 15 review items, none introduced by this work. |
| Opt-in browser e2e against the isolated `:5181`/`:8012` servers | `torqva-routing`: 15/16, `torqva-app`: all but one check. The device WebSocket 403 from the review origin was an environment artifact and is fixed: the review environment now passes its own origin through `TORQVA_CORS_ORIGINS` (`scripts/development/p78_review_env.py`); production origin validation is unchanged. |

Test fixtures in `frontend/src/tests/fixtures/hw_*.json` are real backend output (captured from the running review backend, and from the real routes with a handshaken device in good, INA219-fault, stale and firmware-simulation states). None is hand-written.

### Tests that changed (No-Legacy, AGENTS.md rule 4)

The removed design was the old `DevicePage` / `DevicesPage` and their hardcoded inventory and pin map. Each test that pinned it was moved to the behaviour that remains, not weakened:

| Test | Before | Now |
|---|---|---|
| `torqva_wifi_link` (transport truthfulness, authentication state, readiness, Wi-Fi standby, link diagnostics) | rendered `DevicePage` | same assertions on `ConnectionsTab` (testids `hw-transport`, `hw-wifi-status`, `hw-wifi-from`, `wifi-standby`, `wifi-standby-link`, `hw-wifi-details`) |
| `torqva_device` (handshake labels, WebSocket, errors, connect form, state label) | opened the Device tab | open Connections; the connect form test uses the new port select and button |
| `torqva_device` per-sensor availability list (voltage/power invalid, vibration RMS unavailable) | `Sensor status` card of `DevicePage` | the card is gone; per-sensor state is the Hardware tab (`INA219: Invalid readings` with its evidence) and the Live Monitor's `sensor-status-*`. Tested in `torqva_hardware_manager` against real fixtures. |
| `torqva_v12_hardware_ui` hardware inventory (ESP32-S3 N16R8, 0-3000 RPM, LED health, RFID, pins) | hardcoded card | Hardware tab (states, pins from the registry), Peripherals (five LEDs, RFID, OLED), Motor Configuration (`0 – 3000 rpm`, "not recorded" where the repository has no value). The hardcoded `GPIO Pin Map` text is removed with the card; the pins now come from `pinmap.h`. |
| routing, shell, app, `torqva.test` | `#/device/system`, `Device` / `Connection & Readiness` tabs | `#/device/<connections|hardware|configuration|diagnostics>[/<section>]`; the old ids still open the right tab |

## Performance (isolated backend, 30 requests each, localhost)

| Endpoint | Before median / p95 | After median / p95 | Payload |
|---|---|---|---|
| `GET /device/status` | 14.9 / 24.8 ms | 15.6 / 23.9 ms | 12,824 → 12,921 B |
| `GET /device/ports` | 31.1 ms | 23.7 / 32.0 ms | 400 B |
| `GET /device/diagnostics` | 15.1 ms | 2.3 / 22.8 ms | 15,563 B |

The existing endpoints did not slow down with the watch thread and the new fields (differences are within the run-to-run noise of this machine; the `/device/diagnostics` improvement is not claimed). New endpoints: `/hardware/inventory` 15.6 / 22.5 ms and 38,413 B (replaced afterwards by `/hardware/descriptor` and `/hardware/states`, measured below); `/hardware/pins` 15.5 ms, 20 kB; the others 1-9 kB at about 15 ms; `/device/ports/identified` 30.5 ms. Raw numbers: `screenshots/after/api-latency.json`.

**Polling budget (measured in Chrome against the review backend, 60 s steady-state window per tab, `frontend/e2e/hardware-traffic.mjs`; raw: `measurements/traffic-before.json`, `traffic-after.json`, `latency-after.json`).**
The inventory was one 38,415 B response (about 19 kB of it a second copy of the items under `groups`, most of the rest static descriptions, GPIO and detection data), polled every 3 s on the Hardware tab and every 6 s on Connections. It is now two responses: `GET /hardware/descriptor` (15,029 B, fetched once per revision, cached for the session, revalidated by ETag, `304` when unchanged) and `GET /hardware/states` (5,605 B). The states are read again when the backend publishes a `hardware_change` event (the existing WebSocket event stream, no new channel), when the device link changes, and on a 15 s heartbeat; without an open socket they are polled every 3 s.

| Tab, 60 s window | Before | After |
|---|---|---|
| Hardware: inventory/states requests | 20 x 38,415 B = 768,290 B | 4 x 5,605 B = 22,420 B |
| Hardware: all `/api/torqva` traffic | 901,411 B (15,024 B/s), 74 requests | 154,670 B (2,578 B/s), 58 requests |
| Connections: all `/api/torqva` traffic | 536,341 B (8,939 B/s), 80 requests | 174,635 B (2,911 B/s), 74 requests |
| Hardware: browser main thread busy | 0.66 % (script 130 ms) | 0.27 % (script 107 ms) |
| Connections: browser main thread busy | 0.75 % (script 168 ms) | 0.36 % (script 139 ms) |
| Long tasks (> 50 ms) | 0 | 0 |

Backend latency is unchanged by the split (descriptor 15.6 / 20.4 ms, states 15.3 / 24.1 ms median / p95, against 15.6 / 22.5 ms for the combined inventory); the gain is bytes and browser work, not server time. A state change still appears within the debounce time of the watch plus one event round trip. What remains the largest read on every tab is the shared `/device/status` (12,921 B every 3 s, 129 kB per minute); it is not part of the inventory and was not changed. Measured on one laptop with no physical device attached, so the figures describe the page, not a rig.

**Bundle.** Initial JS `index` 314.66 → 269.84 kB, `pages` 22.01 → 10.85 kB, `firmware` 49.61 → 28.55 kB; `charts`, `three`, `coordinator` unchanged. The Hardware Manager is a lazy chunk of 111.54 kB (33.20 kB gzip) plus 10.68 kB CSS, loaded when the page is first opened. Frontend test run: 565 tests in about 30 s.

## Visual verification

`screenshots/before/` (24) and `screenshots/after/` (84 review captures: 7 views, Physical and Simulation, light and dark, 1366×768 / 1440×900 / 1920×1080; plus 20 interaction captures of the wiring diagram, assignment table, an expanded component, the check result and the calibration wizard at 1366×768 and 1440×900). Result: no horizontal overflow, no page errors. The review backend was restarted on the final code before the last capture and fixture refresh (the earlier captures showed `Sequence gaps 0` with no device; now it reads `not reported`).
Observations that are not Hardware Manager defects: the review run in Simulation mode blocked two `POST /simulation/start` calls. They come from the application shell's dev-login auto-start (`TorqvaApp.jsx`, present before this work); no Hardware Manager view sends a write when it opens (Physical mode: 0 writes; a vitest case opens every tab and section and asserts no write function is called).

## NOT VERIFIED

* Any behaviour against a physical board: no serial port was opened, nothing was flashed, no motor was run, no real Wi-Fi switch was done.
* The development board's header layout (the pin views are by GPIO and say so).
* Real INA219, ADXL345, INMP441 and RC522 evidence beyond what the firmware's status frames carry; wiring is "Configured / Verification required" until an admin records an inspection.
* Following the board to another Wi-Fi network from this computer (not supported; documented).
