# Firmware library guide

> **SUPERSEDED by Firmware Manager V2 (see `docs/reports/firmware-manager-v2/` and `docs/hardware/TORQVA_OTA_FIRMWARE_MANAGER.md`).** This record describes the earlier seven-workspace Firmware Manager (Docker source compilation of uploaded sketches, a browser-driven USB flasher, `compiler.py`, `usb_flasher.py`, last-known-good records). The current page has three tabs (Update Firmware, Code Editor, History), builds the rig's firmware on the host with PlatformIO and uses Docker only for isolated Experiment builds. Kept as the historical record of what was built and measured then; its design statements are not current.

Upload a signed ESP32-S3 application image in **Firmware Library**. Identical bytes retrieve the saved release and do not create another binary. Select the release, review signature/integrity/compatibility, then move to **Deployment** for explicit authorization. Same filenames do not establish identity; SHA-256 does.
