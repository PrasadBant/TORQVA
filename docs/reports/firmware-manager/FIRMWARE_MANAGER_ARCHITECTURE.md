# Firmware Manager architecture

> **SUPERSEDED by Firmware Manager V2 (see `docs/reports/firmware-manager-v2/` and `docs/hardware/TORQVA_OTA_FIRMWARE_MANAGER.md`).** This record describes the earlier seven-workspace Firmware Manager (Docker source compilation of uploaded sketches, a browser-driven USB flasher, `compiler.py`, `usb_flasher.py`, last-known-good records). The current page has three tabs (Update Firmware, Code Editor, History), builds the rig's firmware on the host with PlatformIO and uses Docker only for isolated Experiment builds. Kept as the historical record of what was built and measured then; its design statements are not current.

Artifacts are immutable SHA-256-addressed binaries. Releases reference artifacts and retain signed metadata. Deployment records are independent attempts tied to a release, device, operator and transport. Existing legacy release IDs migrate without alteration; `artifacts.json` is generated atomically from stored release checksums.

Deployment authority remains backend- and device-enforced. A transfer is not success: only the expected device-reported firmware identity after restart and self-test reaches `CONFIRMED`.
