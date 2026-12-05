# Firmware Manager V2: physical acceptance checklist

Nothing in Firmware Manager V2 has run on a board. Every row below is **NOT VERIFIED on hardware** until a qualified person performs it and records the result in the
"Result" column. The software column says what the automated tests already prove (against a fake board, a fake `esptool`, a fake PlatformIO, and, where stated,
real PlatformIO builds); it is not evidence about the ESP32-S3.

Rules for the bench (from `AGENTS.md`): motor power disconnected for every step marked P0, no motor command sent, the owner's backend on port 8000 left running (use
another port for a second backend), and no step flashes anything unless the owner has said so for that session.

| # | Step | Software-verified (how) | Physically verified | Result (date, who, evidence) |
|---|---|---|---|---|
| P0.1 | Update Firmware, Wi-Fi OTA of a built image N to N+1 on RIG-1 with motor power disconnected: stages Verifying, Transferring (board-reported bytes), Installing, Restarting, Validating; the result appears only after reconnect and identity check | `test_torqva_firmware_flash.py` with a fake board and clock | NOT VERIFIED | |
| P0.2 | After P0.1 the History tab shows N+1 as Installed and N as Previous, and the Hardware Manager shows the new firmware version and source fingerprint without a manual refresh | history rows from recorded jobs; `hardware_change` event test | NOT VERIFIED | |
| P0.3 | Restore by slot rollback (History, N): the page says "bootloader rollback", the board reboots into N, identity and version are verified | `restore_plan` and slot-restore tests with a fake board | NOT VERIFIED | |
| P0.4 | Restore by reinstall of a stored image (the other slot does not hold it): labelled "reinstall", verified, transferred, validated | flash tests | NOT VERIFIED | |
| P0.5 | Update Firmware by USB (CH343 port, application slot at 0x10000 only): NVS (Wi-Fi networks, keys, limits) is unchanged afterwards; the board reconnects on the same port and the job reports verified | fake `esptool` argument and ordering tests; no real write | NOT VERIFIED | |
| P0.6 | USB flash on a native-USB board (`esp32s3`): does the port re-enumerate under another name after the hard reset, and does the page recover? | reconnect is injected and tested; re-enumeration is not modelled | NOT VERIFIED | |
| P0.7 | Build & Flash from an edited `src/main.cpp`: Saving, Compiling, Signing, Verifying, Transferring, Restarting, Validating; the running board reports the new source fingerprint (`cfgx.src`) | fake builds; two real PlatformIO builds without a board (see the report) | NOT VERIFIED | |
| P0.8 | A build with a compile error does not flash anything, the old image keeps running, and the error opens its file at the line | build and `build_flash` failure tests; browser test with a fixture job | NOT VERIFIED | |
| P1.1 | The OTA authentication fix on the motor build: an OTA request without a valid session MAC is refused by the board (the reason codes are asserted in `firmware/test/test_ota/test_main.cpp`) while `relaxed_interlocks` is true | native firmware tests on the production policy (`apply_build_policy`) | NOT VERIFIED | |
| P1.2 | A failed first-boot self-test rolls the board back and the page reports "Rolled back", not success | firmware state machine tests, `ROLLED_BACK` job tests | NOT VERIFIED | |
| P1.3 | Update across a network switch: switch RIG-1 to hotspot Y with the Hardware Manager, then update; no new manual authentication is needed. The device downloads from the base URL in its NVS, so `TORQVA_OTA_PUBLIC_BASE_URL` must name an address reachable on Y | operation lock and revalidation tests; the base URL itself is a static setting | NOT VERIFIED | |
| P1.4 | A switch requested while a transfer runs is refused or queued (never interrupts the transfer) | operation-lock tests | NOT VERIFIED | |
| P1.5 | Motor not stopped: the update is refused (drive not idle) and nothing is written | eligibility tests | NOT VERIFIED | |
| P1.6 | Signing with the passphrase-encrypted release key (`TORQVA_OTA_SIGNING_PASSPHRASE_FILE`): the image built here is accepted by the board's compiled-in public key | signing states tested with generated keys; one encrypted key used on the review backend | NOT VERIFIED | |
| P2.1 | Experiment project: build in a real Docker engine and flash the result to a **separate bench board** (never RIG-1's motor firmware) | refusal paths and argument construction tested; Docker was not running in this environment | NOT VERIFIED | |
| P2.2 | A USB write that fails halfway: how the board behaves and whether the initial USB installation (section 4 of `TORQVA_OTA_FIRMWARE_MANAGER.md`) recovers it | nothing | NOT VERIFIED | |

Sign-off: name, date, firmware versions before and after, the job ids from `GET /firmware/jobs`, and the board's own `ota_info` after each step.
