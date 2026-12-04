# Rollback and recovery guide

> **SUPERSEDED by Firmware Manager V2 (see `docs/reports/firmware-manager-v2/` and `docs/hardware/TORQVA_OTA_FIRMWARE_MANAGER.md`).** This record describes the earlier seven-workspace Firmware Manager (Docker source compilation of uploaded sketches, a browser-driven USB flasher, `compiler.py`, `usb_flasher.py`, last-known-good records). The current page has three tabs (Update Firmware, Code Editor, History), builds the rig's firmware on the host with PlatformIO and uses Docker only for isolated Experiment builds. Kept as the historical record of what was built and measured then; its design statements are not current.

- **Redeploy saved release:** downloads a previously stored, still-trusted release through the normal validation path.
- **Previous OTA slot:** device-native partition switch, only where reported supported.
- **Automatic rollback:** bootloader/device response to a failed first-boot self-test.
- **USB recovery:** manual physical recovery when OTA is unavailable.

Last known good means a device-confirmed deployment, never the latest upload.
