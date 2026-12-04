# Firmware Manager implementation plan

> **SUPERSEDED by Firmware Manager V2 (see `docs/reports/firmware-manager-v2/` and `docs/hardware/TORQVA_OTA_FIRMWARE_MANAGER.md`).** This record describes the earlier seven-workspace Firmware Manager (Docker source compilation of uploaded sketches, a browser-driven USB flasher, `compiler.py`, `usb_flasher.py`, last-known-good records). The current page has three tabs (Update Firmware, Code Editor, History), builds the rig's firmware on the host with PlatformIO and uses Docker only for isolated Experiment builds. Kept as the historical record of what was built and measured then; its design statements are not current.

1. Separate artifact, release and deployment persistence; support safe reuse and rollback.
2. Reuse the isolated PlatformIO compiler and expose its infrastructure state.
3. Preserve authenticated USB/Wi-Fi ownership and device-confirmed OTA state.
4. Reuse bounded device logs and capability-reported diagnostics.
5. Keep AI unavailable until an authorized provider and disclosure policy exist.
6. Integrate eight accessible workspaces, test, render and document limitations.

No physical flash, OTA deployment, motor command or firmware deployment is part of automated verification.
