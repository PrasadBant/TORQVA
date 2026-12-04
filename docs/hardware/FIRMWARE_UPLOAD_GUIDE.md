# Firmware update, build and flash workflow

The Firmware Manager (`#/firmware`) has three tabs. Everything shown is read from the backend; nothing is advanced by the page.

## 1. Update Firmware: flash a compiled, signed image

1. Select the application `.bin` (and its signature, if it is not bundled). The backend checks the image, the ESP32-S3 header, the partition capacity, the SHA-256 and the signature, and shows each result.
2. The device summary and the automatic checks show the board, its installed firmware, the transport, that the session is authenticated and that the motor is stopped.
3. **Flash Firmware** installs it. *Automatic* uses Wi-Fi OTA when the board supports it (the old image stays in the other slot for the bootloader's rollback) and USB otherwise; you may choose either. Settings in flash (NVS: Wi-Fi networks, keys, limits) are never erased.
4. The stages are Verifying, Transferring, Installing, Restarting and Validating. A result is reported only after the board reconnected, proved its identity and an authenticated session, and reports the new version (and, for an image built here, its source fingerprint).

## 2. Code Editor: build and flash from source

The editor shows the real firmware tree (`src/`, `include/`, `lib/`, `test/`, `platformio.ini`). Your edits are drafts in the browser (saved automatically) until **Save** stores them as a source revision on the backend; the repository itself is never modified. **Build** compiles the saved source with PlatformIO on the backend host and stores a signed release; **Build & Flash** continues through installing and validating (Saving, Compiling, Signing, Verifying, Transferring, Restarting, Validating). A failed build never installs an older image. Compiler errors are listed and open their file at the line.

Signing needs the release key in the backend's environment (`TORQVA_OTA_SIGNING_KEY`, and `TORQVA_OTA_SIGNING_PASSPHRASE` or `TORQVA_OTA_SIGNING_PASSPHRASE_FILE` for an encrypted key). The page shows the signing state and the reason when it is not ready; it never asks for a passphrase and the key never reaches a build.

An **Experiment project** is built only in an isolated container, is never stored as a release and is never flashed to the rig.

## 3. History

Every build and upload with what happened when it was sent to a board. A release can be restored: the bootloader's slot rollback when the other slot is proven to hold it, otherwise a verified reinstall; the page says which before you start.

You may also sign externally with `scripts/build/sign_firmware.py sign` and upload `.bin` + `.sig` through **Update Firmware** or `POST /api/torqva/firmware/releases`.
