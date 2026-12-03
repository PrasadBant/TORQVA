# TORQVA V2.0 — Updated Hardware, Production Firmware & 0–3000 RPM Integration Report

**Date:** 2026-11-30  
**Target Hardware:** ESP32-S3 N16R8 + RS-775 DC Motor (0–3000 RPM) via CH343 UART (`COM7`) + Wi-Fi + Signed OTA  
**Primary Firmware Environment:** `esp32s3_uart_wireless` (`TORQVA_FW_VERSION "3.3.0"`, Arduino-ESP32 `2.0.17` / ESP-IDF `4.4`)  
**Flashing & Motor Status:** `esp32s3_uart_wireless` (`3.3.0`) flashed to `COM7` after confirming external DC motor power disconnected (`Bus: 0.26–0.30 V`). Motor not operated.

---

## 1. Executive Summary & Deliverables Completed

1. **Reference Installer Verification (`firmware/reference/`)**: Executed `Install_TORQVA_References.ps1` cleanly and verified SHA-256 digests of the three reference files:
   - `firmware/reference/torqva_arduino_v12.ino` (`C1FC0F0CB45C8F3553960C208D916D7D3D8E26A910A0927DBFB086D1AF994837`)
   - `firmware/reference/torqva_hardware_v12_contract.h` (`40ED5D754CA8F889E302EC5F5D11D3F0D8E1DCA96313F6E7A5CADAFEE72A5969`)
   - `firmware/reference/README.txt` (`D42357987D2A5FD921CEADE1D37E73811867A3EDE28A9F89874359C35CD66C55`)
2. **Hardware Port & Boot-Strapping Audit (`COM7`)**: Verified `USB-Enhanced-SERIAL CH343 (COM7)` (`USB VID:PID=1A86:55D3 SER=5C93109760 LOCATION=1-1`) via `pio device list` (currently streaming plain-text Arduino v12 diagnostic lines). Verified electrical compatibility of `GPIO 3` (SPI MOSI output, JTAG strap unused with default eFuses) and `GPIO 46` (INMP441 SD tri-states when BCLK/WS idle during reset), kept `GPIO 15` intentionally unused (`UNUSED_GPIO_INTENTIONAL = 15`, `ESTOP_INPUT = UNCONFIGURED`), and disabled NeoPixel RGB (`GPIO 48` assigned to INMP441 `MIC_WS`).
3. **Production Firmware Integration (`firmware/`)**: Upgraded pin mapping, `0–3000 RPM` policy (`HALL_MIN_PERIOD_US = 2500` glitch floor preserved for overspeed detection), non-blocking FreeRTOS INMP441 I2S 1024-point radix-2 FFT acoustic analyzer (`dbfs` floored at `-120.0`, honest uncalibrated label), dependency-free SPI RC522 driver + SHA-256 pseudonymized tag authorization (`rfid_auth`), 5 sensor-health LEDs (`GPIO 10, 11, 12, 13, 42`), 2 s non-blocking sensor-fault buzzer (`GPIO 14`), updated SH1106 OLED status layout, and configured direct operator control (`cfg.direct_mode = !TORQVA_OTA_LED_BENCH`, `cfg.relaxed_interlocks = !TORQVA_OTA_LED_BENCH`, `lim.volt_min_v = 0.0f`) so manual START, speed, and ramp commands are never blocked by `ESTOP_LATCHED` or `VOLTAGE_LOW` interlocks.
4. **Backend, Recording Schema v2 & 8-Page Intelligence Integration (`backend/`)**: Extended wire protocol validation & telemetry state (`audio`, `hw`, `rfid`), updated recording CSV schema v2 while preserving v1 backward compatibility, updated `operating_policy.py` for `0–3000 RPM`, integrated uncalibrated acoustic channels + `0–3000 RPM` speed regimes across Pages 1–8 without loud-sound-only false alerts or fabricated acoustic RUL, and resolved underlying benchmark defects (`7/29` duplicate recommendation categories → `0.0`, `2/6` irrelevant thermal emissions → `0.0`, `I1`/`I6`/`I8`–`I11` investigation false positives → `1.0` precision/recall, and `V3` partial recovery classification → `PARTIAL_RECOVERY`).
5. **Frontend Hardware Manager, Live Monitor & Physical Range UI (`frontend/`)**: Added Hardware Inventory / 5 LEDs / RC522 / GPIO v12 Pin Map card to `DevicePage`, added `INMP441` uncalibrated dBFS telemetry channels, `MIC:` pill, band energy card, and RFID event feed to `DeviceLive`, added `esp32s3_uart_wireless` / `esp32s3_uart` build profile options to `wirelessWorkspace.jsx`, and updated `classifyRpm` / `ZONE_META` to `300–3000 RPM` normal operating band.

---

## 2. Authoritative GPIO Pin Map & Strapping Verification

| Subsystem | Pin Constant | GPIO | Notes / Compatibility |
|---|---|---:|---|
| OLED SH1106 | `OLED_SDA`, `OLED_SCL` | 4, 5 | Software I2C annunciator |
| DS18B20 Temp | `TEMP_DATA` | 6 | 1-Wire (`LED_TEMP` = GPIO 11) |
| INA219 V/I | `INA_SDA`, `INA_SCL` | 7, 8 | I2C Bus 1 (`LED_INA` = GPIO 13) |
| A3144 Hall RPM | `HALL_INPUT` | 9 | Interrupt 1 PPR nominal (`LED_MOTOR` = GPIO 10) |
| ADXL345 Accel | `ADXL_SDA`, `ADXL_SCL` | 16, 17 | I2C Bus 0 (`LED_ACCEL` = GPIO 12) |
| INMP441 Mic (I2S) | `MIC_DIN`, `MIC_BCLK`, `MIC_WS` | 46, 47, 48 | 16 kHz / 1024 FFT (`LED_MIC` = GPIO 42); GPIO 46 tri-states at idle |
| RC522 RFID (SPI) | `RFID_SS`, `SCK`, `MOSI`, `MISO`, `RST` | 1, 2, 3, 40, 41 | GPIO 3 is MOSI output; local STOP-safe / allowlisted START |
| BTS7960 Driver | `R_EN`, `L_EN`, `RPWM`, `LPWM` | 18, 21, 38, 39 | Forward PWM 20 kHz, LPWM held LOW |
| Alert Buzzer | `BUZZER` | 14 | 2 s non-blocking fault chirp |
| Reserved / Disabled | `UNUSED_GPIO_INTENTIONAL`, `ESTOP_INPUT`, `RGB_PIN` | 15, `-1`, `-1` | GPIO 15 intentionally unused; NeoPixel disabled (GPIO 48 = WS) |

---

## 3. Compiled Firmware Artifacts & PlatformIO Verification

Built sequentially on `framework-arduinoespressif32 @ 4.20017.260907` (Arduino-ESP32 `2.0.17`, ESP-IDF `4.4`) after final edits:

| Check / Environment | Status | Duration | RAM / Flash / Count | Artifact SHA-256 |
|---|---|---:|---|---|
| `pio test -d firmware -e native` | **PASSED** | `00:00:13.271` | `189 test cases: 189 succeeded` | — |
| `pio run -d firmware -e fitl` | **SUCCESS** | `00:00:01.827` | Host FITL harness build | — |
| `pio run -d firmware -e esp32s3_uart_wireless` **(Primary)** | **SUCCESS** | `00:00:16.301` | RAM `22.4%` (`73272 B`), Flash `32.4%` (`1081969 B`, `.bin` `1,082,336 B`) | `BA3B66344AD9EDE03626463EB1DFEEB2D9663E05129160394A1AE96CDFA29850` |
| `pio run -d firmware -e esp32s3_uart` | **SUCCESS** | `00:00:42.189` | RAM `20.5%` (`67144 B`), Flash `30.2%` (`1011025 B`, `.bin` `1,011,392 B`) | `F87B3090D137A9314AF4D68A3590F313159C6B4BBD44EEAF369A70E10D01BACB` |
| `pio run -d firmware -e esp32s3_wireless` | **SUCCESS** | `00:00:40.630` | RAM `22.3%` (`73080 B`), Flash `31.9%` (`1067381 B`, `.bin` `1,067,744 B`) | `7CA97FDFA58FE53FDFBD261FA67B42DBCEA1038924AA363E57690A7FDA60DCBB` |

---

## 4. Backend, Intelligence Engines & Recording Schema Verification

- **Full Pytest Suite (`pytest backend/tests -q`)**: **`1077 passed in 689.46s (0:11:29)`** (zero failures, zero skipped), including new [`backend/tests/test_torqva_v12_integration.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/tests/test_torqva_v12_integration.py) and reconciled static contracts in [`test_torqva_p19_pins.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/tests/test_torqva_p19_pins.py), [`test_torqva_p15a.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/tests/test_torqva_p15a.py), [`test_torqva_p21_legacy_retired.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/tests/test_torqva_p21_legacy_retired.py), and [`test_torqva_investigation_engine.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/tests/test_torqva_investigation_engine.py).
- **Benchmark Suite Fixes (Synthetic Evaluation Scope — BM-0001 frozen tables untouched)**:
  - `suite_investigation`: `precision=1.0`, `recall=1.0`, `f1=1.0` (`tp=11, fp=0, fn=0`), `exact_match=1.0`, `abstention_correct_on_healthy=1.0` across `I1`–`I12`.
  - `suite_recommendation`: `irrelevant_in_top3_rate=0.0`, `duplicate_option_rate=0.0`, `relevance_at_3=1.0`, `rank1_acceptable=1.0`.
  - `suite_recovery`: `accuracy=1.0` (`13/13`), `false_recovery_rate=0.0`, `V3` accurately verdicted `PARTIAL_RECOVERY` (`PARTIAL`).
  - Added `acoustic_feature_comparison` suite in [`benchmark.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/benchmark.py) / [`bench_suites.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/intelligence/bench_suites.py).
- **Recording & Data Integrity**: Extended [`recording.py`](file:///c:/Users/vishu/Downloads/Torqva/backend/torqva/telemetry/recording.py) `READINGS_HEADER` with `sound_dbfs[dBFS]`, `sound_rms`, `sound_dom_freq[Hz]`, `sound_centroid[Hz]`, `sound_valid`, `comm_interruptions`; verified v1 legacy CSV backward compatibility; existing recorded sessions preserved.

---

## 5. Frontend Verification & Visual Check Boundary

- **`npm --prefix frontend run test:low`**: **41 test files passed (41), 396 tests passed (396)** in `71.46s` (includes [`torqva_v12_hardware_ui.test.jsx`](file:///c:/Users/vishu/Downloads/Torqva/frontend/src/tests/torqva_v12_hardware_ui.test.jsx) and updated `0–3000 RPM` tests in [`torqva_physical.test.jsx`](file:///c:/Users/vishu/Downloads/Torqva/frontend/src/tests/torqva_physical.test.jsx)).
- **`npm --prefix frontend run build`**: Production Vite bundle succeeded in `10.67s`.
- **`node scripts/test/check-layer-ids.mjs`**: Passed (`ok: no layer id left in backend prose`).
- **Live Browser DevTools Check Limitation**: Direct Chrome DevTools connection was unavailable on this host (`Could not find DevToolsActivePort`), so live Chromium layout overflow (`scrollWidth <= innerWidth`) remains unverified in Chrome and relies on JSDOM unit tests plus Vite production bundle verification. Both temporary review servers were cleanly stopped after the check.

---

## 7. Live Deployment & Motor-Disconnected Hardware Verification (`COM7`)

1. **Pre-Flash Identity & Zero-Bus Verification (`COM7`)**:
   - External DC supply disconnection confirmed live prior to reset (`Bus: 0.26–0.30 V`, `Current: -0.1 mA`, `State: STOP`).
   - Board identity verified via `esptool.py --port COM7 --baud 115200 flash_id`: `ESP32-S3 (QFN56) (revision v0.2)`, `WiFi, BLE, Embedded PSRAM 8MB (AP_3v3)`, `40MHz`, `MAC: 44:b1:76:ce:48:a8`, `Detected flash size: 16MB`.
2. **Flash Upload (`esp32s3_uart_wireless`)**:
   - `pio run -d firmware -e esp32s3_uart_wireless -t upload --upload-port COM7` **SUCCEEDED (`40.027 s`)**; bootloader (`0x0`), partition table (`0x8000`, `default_8MB.csv`), `boot_app0` (`0xe000`), and application (`0x10000`, `1,082,336 B`) hashes verified while NVS (`0x9000`) remained preserved.
3. **Live Serial, Wire Protocol & Hardware Subsystem Verification (`18/18` checks audited)**:
   - **Firmware & Protocol**: `status` reported `fw: "3.3.0"`, `wiring: "W2-V12-CH343-UNVERIFIED"`, `mode: "HW"`, `drive: "IDLE"`, `ctl: 1`, `proto: 1`, `dev: "RIG-1"`, `blk: ""`, `fm: 0`. Frames (`fast`, `slow`, `accel`, `audio`, `hw`, `status`, `ota_info`, `wifi_state`, `net_info`, `link_diag`) parsed cleanly via `torqva.device.wire_protocol.parse_frame`.
   - **Device Auth & Manual Control**: Authenticated session active (`session.active: true`, `sid: "6149fb9973a3ddbe"`, `key_provisioned: true`), `control_blockers: []`; live `STOP` command `#10545` executed with hardware ACK (`state: "EXECUTED"`, `ack_reason: "STOPPED"`).
   - **5 Sensors, RC522, LEDs, Buzzer, OLED**:
     - `DS18B20`: `housing: 25.12 °C` (`valid`, `LED2: 1`).
     - `INA219`: `v: 0.04 V`, `i: -0.00 A` (`valid`, `LED4: 1`).
     - `ADXL345`: `ax: 0.082 g`, `ay: 0.542 g`, `az: 0.815 g`, `mag: 0.982–0.987 g` (`valid`, `LED3: 1`, `vibration` derived `0.0064 g`).
     - `INMP441`: `ok: 1`, `dbfs: -44.45` to `-41.1 dBFS` (`UNCCALIBRATED_DBFS`), `rms: 0.00599`, `f0: 46.9–548.5 Hz`, `fc: 911.1 Hz`, `bl/bm/bh: 27.7–40.5% / 52.5–64.7% / 7.7–8.8%`, `clip: 0`, `LED5: 1`.
     - `Hall A3144`: `rpm: 0.0`, `q: 7` / `sens[0]: 0` (`untested/awaiting pulse at standstill`, intentionally `invalid` per `device_telemetry.cpp:22` until rotor spins).
     - `RC522`: `hw.rfid: 1` (`Connected / ONLINE`!). Notice `RFID` card tap was not physically swiped remotely; reader SPI init & health passed.
     - `Buzzer / OLED`: Buzzer output stays silent at `STOP`/healthy sensor states (`no active fault chirp`); SH1106 task initialized (`oled_task` pinned core 1, `oled_task_stack_free: 2108 B`) — visual OLED pixels & LEDs require bench optical check.
   - **OTA, Wi-Fi & Independent Reboot Recovery**: `ota_info` confirmed `cap: 1`, `run: "ota_0"`, `psz: 3342336`. `wifi_state` confirmed NVS SSID `"OnePlus 12"` preserved (`absent_network_scans: 5`, `wifi_disconnect_code: 201` because `"OnePlus 12"` hotspot and gateway `https://10.71.51.194:8443` were offline on test LAN `New Horizon College`). `POST /api/torqva/device/restart` rebooted the ESP32-S3 (`restarts: 0 -> 1`, `ts_ms` reset) and automatically re-handshook cleanly back to `CONNECTED`, `fw: "3.3.0"`, `session.active: true`.
   - **Backend, 8 Intelligence Pages, Recording v2 & Headless Chrome UI**:
     - All 8 intelligence endpoints returned HTTP 200 consuming live `COM7` telemetry (`P1` readiness reported `'9 measured signals fresh; microphone live (-43.1 dBFS, uncalibrated); not available: Shaft speed'`).
     - Schema-v2 recording verified (`feature_schema: "torqva-csv-v2"`, `sample_count: 25`, `sound_dbfs[dBFS]`, `readings_sha256`, `events_sha256`, blank invalid `rpm`).
     - Headless Chromium check across Overview, Hardware Manager (`Connection & Readiness`), Live Monitor, and Pages 2–8 reported **`consoleErrors: []`**, **`pageErrors: []`**, **`overflow: 0`** on all 10 views, `dev-hw-inventory` (`ESP32-S3 N16R8`, `0–3000 RPM nominal`, `TEMP:OK · ACCEL:OK · INA:OK · MIC:OK`), `dev-pinmap` (`GPIO 46` present), `sensor-status-sound_dbfs` (`MIC: VALID`), and `dev-acoustic-rfid` (`MIC ONLINE`).
     - Fixed two React duplicate-key warnings found during Chrome inspection (`prediction.py` monotonic `forecast_seq` + `FailurePredictionPage.jsx` `<option>` key, and `charts.jsx` `Heatmap` column/row keys), verified afterwards with `pytest test_torqva_prediction_engine.py test_torqva_v12_integration.py` (`16 passed in 6.98s`), `vitest` (`41/41` files, `396/396` tests in `70.51s`), and `vite build` (`11.31s`).

4. **Remaining Requirements Before Powered Motor Testing & Real-Data Calibration**:
   1. Physical inspection: clear rotating-disc guard, magnet clearance (A3144), and bench verification of LED1–LED5, buzzer chirp, and OLED screen visibility.
   2. Connect external 12–24 V bench supply (`9.0–26.5 V` protection window), verify `fast.v` reading matches bench PSU voltmeter, and manually test A3144 Hall pulses (`sens[0] = 1`, `q = 23`) + E-stop / `STOP` cut before any sustained drive.
   3. For live Wi-Fi / wireless OTA verification: power on `"OnePlus 12"` (or stage current LAN SSID + run `ota_https_gateway.py` on the matching IP) so ESP32 associates and promotes from USB to Wi-Fi.
   4. After powered bring-up, collect qualified `VERIFIED_PHYSICAL` steady runs across `0–3000 RPM` (`INMP441` + 4 core sensors) to train and validate a physical `robust_reference` baseline on Page 7.

