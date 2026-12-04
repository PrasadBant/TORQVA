# OTA implementation guide

TORQVA's OTA system spans `firmware/src/communication/ota_esp32.cpp`, `firmware/lib/torqva_core/communication/ota.cpp`, `backend/torqva/device/firmware/firmware.py`, `backend/torqva/api/firmware_routes.py`, and the Firmware Manager services beside `firmware.py`: `studio.py` (source workspace), `builder.py` (PlatformIO builds), `signing.py`, `flash.py` (update, Build & Flash and restore jobs), `jobs.py` and `history.py`. The operator-facing pages are in `frontend/src/firmware/`; see `TORQVA_OTA_FIRMWARE_MANAGER.md`.

## Build & Compilation Pipeline

- **TORQVA project builds on the host (PlatformIO)**: the Code Editor's source is the repository's real firmware tree plus an overlay of operator edits (`studio.py`). A build takes an immutable snapshot, materialises it incrementally, runs `python -m platformio run -e <env>` at below-normal priority with a watchdog timeout and process-tree cancellation, strips every credential-like variable from the build environment, and refuses an image that does not carry the snapshot's source fingerprint and requested version. Two builds never run at once.
- **Experiment projects are isolated**: a project that is not the rig's firmware is built only inside an ephemeral container (`--network none --read-only --cap-drop ALL`, limited memory and processes), is never stored as a release and is never flashed to the motor firmware slot. Docker is required for this and is not used for TORQVA builds.
- **Signing happens on the backend host, outside any build**: `signing.py` reads the release key named by `TORQVA_OTA_SIGNING_KEY` and, when the key is passphrase-encrypted, the passphrase from `TORQVA_OTA_SIGNING_PASSPHRASE` or `TORQVA_OTA_SIGNING_PASSPHRASE_FILE`. It reports why an image cannot be signed (not configured, key missing, passphrase required, wrong passphrase, not the trusted key's pair) and never returns key material.
- **Two ways to install a verified release**: Wi-Fi OTA (the board downloads the image into its inactive slot) or USB (`esptool` writes the application slot only at 0x10000; NVS and the bootloader are never touched). `FlashService` chooses from what the board can do now and revalidates a request that waited for the board.
- **Resumable HTTPS Transfer (`206 Partial Content`)**: `ota_esp32.cpp` tracks received bytes across transient chunk failures and issues HTTP `Range: bytes=<offset>-` requests against `/api/torqva/firmware/ota/{rid}/image?t=...` so interrupted transfers do not restart from zero or corrupt flash.
- **Persistent State (`deployments.json`)**: `FirmwareStore` persists deployment history and active snapshots without leaking ephemeral tokens across backend restarts.

## Boot Validation & Rollback

- **Automatic Rollback**: `verifyRollbackLater()` prevents automatic confirmation on first boot until TORQVA's self-test confirms initialization, sensors (or bench profile), identity/key, host link, stopped outputs, watchdog, and OTA state. Failed boots automatically revert to the prior slot (`ROLLED_BACK`).
- **Restore**: `POST /api/torqva/firmware/restore` either asks the bootloader to select the other slot (`ota_rollback`, only when the backend can prove that slot holds that release) or reinstalls the stored, re-verified image. The History tab says which of the two a restore will be before it is started.

## Pre-requisites for Physical ESP32 Verification

Initial USB provisioning on `COM7` (with motor power disconnected) installs the pinned `default_8MB.csv` partition table, `esp32s3_wireless` base image, NVS Wi-Fi/CA/URL config, and per-device 32-byte key before cable-free wireless OTA begins.
