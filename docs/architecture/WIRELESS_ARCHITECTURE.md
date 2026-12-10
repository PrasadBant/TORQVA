# TORQVA wireless architecture and current limits

## Implemented path

`esp32s3_wireless` builds the production ESP32-S3 firmware with `TORQVA_WIFI_LINK=1`. The board reads Wi-Fi credentials, backend HTTPS URL, CA certificate, and per-device authentication key from NVS, advertises itself on LAN via `ESPmDNS` (`_torqva._tcp.local`), and maintains an outbound TLS WebSocket link to `/api/torqva/device/link` carrying the unified TORQVA JSON protocol frames.

Authenticated motor control (`START`, `SET_SPEED`, `STOP`, `RESET_ESTOP`) flows exclusively through `DeviceBridge`, `SafetySupervisor`, `OperatingConfigManager` (auto-loaded and synced with `PUT /limits`), and HMAC-signed session frames (`cmd`, `cfg`). No raw unauthenticated USB command path or synthetic readiness state exists.

The Firmware Manager (`#/firmware`) has three tabs: **Update Firmware** (select a signed `.bin` and flash it), **Code Editor** (the firmware's real PlatformIO tree; Save, Build, Build & Flash) and **History**. A release is installed either over Wi-Fi OTA (the board downloads it into its inactive slot) or over USB (`esptool` writes the application slot only), whichever the board can do now; the Hardware Manager keeps owning the connection, so installing works on any compatible network the board was moved to. See [TORQVA_OTA_FIRMWARE_MANAGER.md](../hardware/TORQVA_OTA_FIRMWARE_MANAGER.md) and [OTA_IMPLEMENTATION_GUIDE.md](../hardware/OTA_IMPLEMENTATION_GUIDE.md).

## Setup and recovery

1. Set up a device key and OTA signing keys using [TORQVA_OTA_FIRMWARE_MANAGER.md](../hardware/TORQVA_OTA_FIRMWARE_MANAGER.md). Never use development keys in deployment.
2. Build `esp32s3_wireless` (`pio run -e esp32s3_wireless`) and install the base OTA-capable image + NVS credentials over USB once with motor power disconnected.
3. Install PlatformIO Core for the backend's Python (`pip install platformio`) so the Code Editor can build the rig's firmware on the host. Docker and `torqva-pio:latest` (`docker build -t torqva-pio:latest docker/torqva-pio`) are needed only for isolated Experiment builds.
4. Run TORQVA backend (`TORQVA_DEVICE_LINK=1`, `TORQVA_OTA_PUBLIC_KEY`; `TORQVA_OTA_PUBLIC_BASE_URL` only as an external-deployment override) + HTTPS gateway + frontend.
5. Disconnect the USB data cable and operate, build, install firmware, inspect wireless logs, configure Wi-Fi, restart, and restore a previous firmware from `#/device` and `#/firmware`.

USB recovery (`esptool.py` / `pio run -t upload`) remains available whenever Wi-Fi NVS configuration is lost or both OTA slots fail.

## Current verification status

Software compilation (including isolated Docker `.ino` builds), backend (`794` tests), frontend (`285` tests + production bundle), native firmware (`166` tests), and hardware target builds (`esp32s3_wireless`, `esp32s3_uart`, `fitl`) all pass. Physical verification on the connected `COM7` CH343 board (with motor power disconnected) awaits explicit user confirmation before flashing.

## Gateway address changes

See `docs/hardware/WIFI_SETUP_GUIDE.md` ("When the laptop's address changes"). Software only until a firmware that contains `gateway_discovery` has been installed on a board by an authorised OTA and a lease change has been exercised on the bench: NOT VERIFIED on hardware. An image built from 3.3.5 on also carries `src=<source fingerprint>` in its `TORQVA_FW_ID` string, so a release uploaded by hand is checked against the fingerprint the board reports after the update (older images stay unverifiable on that point and are never given a guessed value).

