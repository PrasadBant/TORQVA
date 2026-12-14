# Hardware Manager

The Hardware Manager (`#/device`) is the one place that owns **how the host reaches the board, what the board has, how it is configured and whether it is healthy**.
The Firmware Manager (`#/firmware`) owns building, signing, flashing and OTA. They share the one `DeviceBridge`, the same authentication and the same operation lock
(`DEVICE_OPERATIONS`), so a flash and a Wi-Fi change can never run at the same time.

It reads and presents; it does not add a control path. START, STOP, SET_SPEED, SET_PWM and SET_RAMP are unchanged
([CONTROL_ARCHITECTURE.md](CONTROL_ARCHITECTURE.md)). No Hardware Manager route sends a motion frame, and a test pins that.

## Four tabs

| Tab | URL | What it holds |
|---|---|---|
| Connections (default) | `#/device/connections` | Summary strip (identity, board, firmware, connection, availability, active transport, mode); USB workspace and Wi-Fi workspace side by side; saved networks; the staged network switch; mDNS discovery. |
| Hardware | `#/device/hardware` | The inventory of the rig, one card per component. |
| Configuration | `#/device/configuration/<section>` | `pins` (Pin Mapping), `calibration` (Sensor Calibration), `motor` (Motor Configuration), `peripherals` (Peripherals), and backup/restore. |
| Diagnostics | `#/device/diagnostics` | Run Hardware Check, communication health, Recover Connection, logs, live session events, the admin audit history. |

Old links keep working: `#/control`, `#/connection`, `#/device/system` and `#/device/connection` open Connections; `#/devices` opens Hardware.

## One registry

`backend/torqva/device/hardware_registry.py` is the only catalog of components (ESP32-S3 N16R8, RS-775, BTS7960, A3144, INA219, DS18B20, ADXL345, INMP441, RC522, SH1106,
the health LEDs, the buzzer). Pin assignments are **parsed from `firmware/lib/torqva_core/drivers/pinmap.h`**, not copied, so the page cannot disagree with the firmware.
The frontend reads only the API; it contains no component list and no pin number.

`hardware_watch.py` keeps the debounced change history and the operator's wiring inspections. `calibration.py`, `hardware_config.py`, `hardware_diag.py` and
`saved_networks.py` hold the other four concerns. `api/hardware_routes.py` is the HTTP surface ([API_REFERENCE.md](API_REFERENCE.md)).

## What a state means

A state rests only on what the firmware reported. Nothing is probed (no I2C scan, no GPIO toggling) to produce a state.

| State | Meaning |
|---|---|
| Signal valid / Responding | The device is reporting a valid value for this part now. |
| Awaiting motion / measurement | The part is fine as far as can be told; its value needs the motor to turn or a sample to arrive (for example the Hall sensor at rest). |
| Configured · Verification required | An output-only part (SH1106, LEDs, buzzer, BTS7960 outputs). The firmware cannot read back whether it is wired, so it is never called "detected". |
| Invalid readings / Unresponsive | The device reports the part as faulted, or its readings are rejected. Degraded evidence outranks a valid reading beside it. |
| Stale | The whole board went silent. A lost ESP32 makes every part stale; none is removed or called broken. |
| Unavailable | No device evidence. |
| Unidentified | "Unidentified hardware — configuration or driver required." |

INA219 has no ID register, so it is "responding" only while it delivers valid readings. "Physically verified" is a separate fact: an admin's recorded wiring inspection
(`POST /hardware/verification`). It lapses automatically when the pin map changes.

Provenance travels with every number: `MEASURED`, `DERIVED`, `ESTIMATED`, `STALE`, `UNAVAILABLE`, `SIMULATED`. In Simulation mode the part is shown as `SIMULATED`, never as a real board.

## Connections

* **One transport owner.** `DeviceBridge` owns the USB and the Wi-Fi link. The page asks it; the browser never opens a port.
* **A port that opens is not a TORQVA board.** The device appears only after a valid TORQVA status frame (and, when keyed, a proven per-device key). "Likely ESP32" is a hint from the USB descriptor.
* **Disconnect** releases the port and pauses automatic USB reconnection until the operator connects again. When a Wi-Fi standby link is ready it takes over; the page shows that state before the cable is pulled.
* **Wi-Fi.** SSID, password, *Connect & Switch*. On Wi-Fi this is the staged, coordinated switch (`network_switch.py` with `laptop_follow.py` and `laptop_wifi.py`): the board keeps its working network until the new one is verified and restores it by itself if the new one fails, and this computer follows it (see "Coordinated switching" below).
  Over USB the same button writes the network; USB provisioning does not move this computer. Repeated USB provisioning is not needed for routine changes.
* **Saved networks** are stored on the host, encrypted at rest (`saved_networks.py`). Passwords are never returned by the API, logged, audited, exported or rendered. The "last working" network is remembered.
* **Hold / release.** An admin can end the Wi-Fi link and refuse the board's redials (`device_link.hold`) until released.

### Coordinated switching (board and this computer)

The board dials back to the backend gateway (`https://<this computer's address>:8443`), and this computer's address on the new network is unknown until it joins that network. So the order is:

1. **Prepare**: choose the Wi-Fi adapter (the one on the board's current network; when two adapters qualify, the adapter saved with `python -m torqva.device.lan_address set` breaks the tie, a named adapter in the request overrides it, and with neither the switch asks for a choice), scan, and add a TORQVA-owned Windows profile for the new network (`netsh wlan add profile ... user=current`, no administrator rights; the password sits in a 0600 temporary file that is overwritten and deleted at once, and the profile name starts with `torqva-`).
2. **Probe**: join the new network once to learn this computer's address there, check the network category and an inbound firewall rule for the gateway port, extend the gateway certificate with that address (`pki.add_gateway_host`: same key and CA, the old addresses are kept, at most 6) and check the TLS handshake. The gateway started by `npm run dev:lan` runs with `--follow-cert`: it binds only addresses named in the certificate, retries addresses this computer does not have yet, and reloads the certificate when it changes.
3. **Return** to the previous network (the board has been waiting on it), then **stage** the new network on the board with the learned address.
4. **Follow**: when the board leaves, this computer joins the new network and must get the same address. The board joins, dials back, and the backend verifies identity, authentication, fresh telemetry and command readiness before the **commit**.
5. **Commit**: the new profile becomes auto-connect, the address is pinned, and the OTA base URL is updated only if it was a bare address.

On any failure this computer returns to the previous network **first**, then the board's own automatic revert is awaited and verified. Motor state is untouched: switching is refused while the motor runs, STOP stays reliable, and nothing here is an E-stop.
Use another adapter or a manual address (the page's address field makes the change manual and leaves this computer's Wi-Fi alone) when needed. A computer carried on Ethernet or another route is left alone, with the reason shown.

### Limits that are stated, not hidden

* **Real switching on a physical rig is NOT VERIFIED.** The coordinated switch is tested against a recorded-netsh fake, a firmware-rules fake and a real-TLS loopback test of the certificate follower. `netsh wlan connect`, real DHCP behaviour, Windows' network-category prompts and the owner's running gateway following the certificate have not been exercised. The acceptance steps are in `docs/hardware/WIFI_PROVISIONING_ACCEPTANCE.md`.
* **Parsing is English-only.** `netsh` output is parsed in English; another Windows display language makes the check report that it cannot read the adapter, and nothing is changed.
* **A changed DHCP lease aborts the change.** If this computer gets a different address on the new network than the probe learned, the certificate and the staged address would not match: the switch rolls back and says so.
* **The firewall check is best-effort.** It reports a problem only when the rules it can read show no matching inbound allow rule. A Public network category usually blocks the gateway and cannot be changed without administrator rights: the page names it and you change it in Windows settings.
* **Only the TORQVA profile is touched.** Profiles not named `torqva-` are never deleted or edited, and the computer's other adapters are left alone.
* **A board keeps one saved network.** Saving several profiles on the host does not store several on the board.
* **mDNS discovery cannot see across subnets or through some access points** that block multicast. Discovery reports what it could and could not reach.

## Configuration

* **Pin Mapping**: three synchronized views (board pinout, interactive wiring diagram with zoom and pan, assignment table), duplicate / shared-bus / reserved / strapping analysis, search, filters, export as CSV, Markdown or JSON. **Read-only**: a pin changes by changing firmware.
  The GPIO numbers are the firmware's source configuration. The physical header order of the development board is **NOT VERIFIED** (the board model is not confirmed), so the diagram is by GPIO, not by header position.
  The first view is a **live 3D wiring workspace** (`frontend/src/hardware/pin3d/`). It has five viewing modes: Overview (every connection), Beginner (top-down orthographic plan with large labels), Realistic 3D, Inspect (only what a selection touches) and Engineering (the connection table). A left explorer lists the parts with their status, a searchable wiring list, and a step-by-step guided wiring checklist (user-reported ticks, stored in the browser, never a motor-control condition). Wire colours follow a viewing convention (`pinStyle.js`: red power, black ground, yellow PWM, green SDA, blue SCL, purple SPI, orange digital, pink I²S, teal 1-Wire), never a claim about the physical wire colour, and every colour carries a text tag. Graphics quality has four presets (Auto, Performance, Balanced, Ultra; `pin3d/quality.js`). The sensor and peripheral modules are seated on breadboards, and one jumper is drawn per firmware signal, from its GPIO pad to the module pin's strip. The motor-power path (24 V PSU, INA219 VIN±, BTS7960, bulk capacitor, RS-775) sits in a separate zone, never on a breadboard. Every component, GPIO pad, jumper, breadboard hole, passive part and cable can be selected, and a selection lights its complete electrical path. Its two sources stay apart:
  * **Signal connections** come only from `pinmap.h`.
  * **Power, ground, the passive parts and the motor-power cables** are drawn from the documented intent in `PROJECT_OVERVIEW.md` §2 and `TORQVA_WIRING.md`. The backend serves them as `GET /hardware/pins` → `wiring` (`hardware_registry.documented_wiring()`). They are labelled "documented intent, not verified". Each item carries a verbatim quote that `test_torqva_hardware_wiring_docs.py` checks against its doc. The firmware records no power or ground connection.
  * **Not drawn:** wherever the docs are silent or contradict each other, nothing is connected and the gap is listed as an unknown. Examples are the A3144 supply rail, the BTS7960 → motor cables, the order of the shunt and the driver, and the peripherals' supplies.
  * **Breadboard layout:** hole positions and jumper routes are ILLUSTRATIVE.
  * **Live data:** values are the components' own readings from the inventory and the telemetry stream. A wire or hole has no reading of its own, and no per-wire fault is shown.
  * **No blocking screen:** the last good pin table is cached in the browser. If the backend cannot be reached, the workspace renders from that cache with a connection indicator. With no device, it shows the source configuration.
* **Sensor Calibration**: Select → Reference → Preview → Validate → Save, with history and restore. An unreadable calibration file is kept aside as `<file>.unreadable-<time>` and reported on the page; it is never overwritten by the next save. A calibration is a **host-side correction**: the measured value stays untouched in telemetry, safety checks and recordings, and the corrected value is labelled `DERIVED`.
  Changing a firmware constant (pulses per revolution, shunt resistance) is shown as a *proposal* with the file and constant to change; this page never writes it.
* **Motor Configuration**: read-only. Four columns: rated, firmware, effective and validated. Protections are listed, not editable here; the operating limits panel is the existing one.
* **Peripherals**: RFID keys (existing manager), OLED, LEDs, buzzer. There is no firmware command to test the OLED, LEDs or buzzer, so there is no test button for them.
* **Needs a firmware change** (listed on the Motor and Peripherals pages, never offered as a control): OLED test and settings, LED test, buzzer test, RC522 version value and read test, INMP441 gain and window settings, run-time controller gains and PWM frequency, run-time Hall pulses per revolution and shunt resistance, and a physical emergency-stop input or motor relay (not fitted). `hardware_config.NEEDS_FIRMWARE` is checked by a test against the firmware's command table, so a new firmware command forces a review of the list.
* **Backup / restore**: a versioned file with the device identity and a compatibility check. It excludes every secret. Restore first reports what it would change (`apply=false`); applying restores only host-side records.

## Diagnostics

* **Run Hardware Check** reads what the device already reports. It sends no frame, never starts the motor, and reports one overall result. With no handshaken device the result is **not tested**: a pass of the host-side checks alone is never presented as a hardware pass.
* **Communication health**: each metric names its source (heartbeat round trip, frame sequence gaps, restarts, Wi-Fi signal reported by the board). A metric the device or link does not provide reads "not reported", never `0`. Counters of a device that is not connected are not shown as live.
* **Recover Connection** reuses the bridge: reconnect, rediscover, retry authentication, with bounded retries. It never flashes or replaces firmware, never sends a motion command, never replays a command from before the interruption, and never changes the saved network.
* **Logs**: searchable, filterable, expandable; every export is redacted (passwords, tokens, keys, `Authorization` headers) at write time and again at export.

## Roles

Viewer: read everything, run the passive check. Operator: capture and preview a calibration. Admin: connect, switch networks, save networks, verify wiring, save and restore calibration, back up and restore, recover the connection.
The backend enforces this; the page only hides what a role cannot do. STOP stays available to every signed-in role.

## Obsolete blockers and manual entry: what was found

The audit looked for real callers before anything was removed (No-Legacy policy). What it found:

| Item | Finding | Disposition |
|---|---|---|
| A fictitious E-stop requirement | No production code requires one. `ESTOP_INPUT` and `MOTOR_RELAY` appear only in the pin table as **not fitted**; `check_repo_integrity.py` rejects the retired identifiers. | Nothing to remove. |
| AI, diagnostic, learning and recording approvals on physical control | None remain in the control path (`serial_bridge.py` states that direct operator mode removes application approval gates). They were removed by the earlier No-Legacy changes, not by this one. | Nothing to remove. The approvals that remain belong to the simulation incident pipeline ([COMPATIBILITY_REGISTER.md](COMPATIBILITY_REGISTER.md), Simulation). |
| Manual token entry | None in the Hardware Manager. The browser uses the sign-in token; the per-device key is provisioned, never typed. | Nothing to remove. |
| Manual COM port entry | The port is chosen from a list, refreshed on demand; a single likely-ESP32 port is preselected. Baud rate and expected device id are under *Advanced serial configuration*. | Done in this change. |
| Manual IP entry | The discovery card keeps an optional **manual IP probe** (`POST /device/connect-ip`). mDNS does not cross subnets or some access points, so without it a board on such a network could not be found. | Kept on purpose, as a fallback after discovery. |
| "Backend HTTPS address" in the Wi-Fi card | Optional override under *Advanced*; the backend detects its own address when it is empty. | Kept as an override; not needed for routine use. |
| Repeated USB provisioning | Routine network changes use the staged switch over Wi-Fi (*Connect & Switch*). USB writing is for the first provisioning and for recovery. | Done in this change (wording, saved networks, one-click connect). |
| Confirmations | **Kept:** "Motor power is disconnected; I authorize TORQVA to restart this board" (a USB write restarts the board), and the confirm on *Disconnect Wi-Fi* (it ends the active link). **Added:** none. No other Hardware Manager action asks twice. | Two genuine confirmations kept; no redundant one was found. |

The equipment protections, the authenticated command path and STOP were not touched.

## Where state lives

| What | Where | Persisted |
|---|---|---|
| Hardware change history, wiring inspections | `TORQVA_HARDWARE_FILE` | yes |
| Calibration records | `TORQVA_CALIBRATION_FILE` | yes |
| Saved networks (encrypted) | `TORQVA_NETWORKS_FILE` + the secrets directory | yes |

Under pytest none of these is persisted unless a test names a file, so tests never write `backend/data`.

## Verification status

Everything above is verified by software tests (`backend/tests/test_torqva_hardware_manager.py`, `frontend/src/tests/torqva_hardware_manager.test.jsx` and the updated routing, shell, device and Wi-Fi link tests) and by screenshots in
`docs/reports/hardware-manager/screenshots/`. **No physical verification was done**: no serial port was opened, no board was flashed and no motor was run. Behaviour against a real board, a real Wi-Fi switch, real INA219/ADXL345/INMP441
evidence, and the development board's header layout are **NOT VERIFIED**.
