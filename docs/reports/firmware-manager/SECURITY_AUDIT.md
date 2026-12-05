# Security audit

> **SUPERSEDED by Firmware Manager V2 (see `docs/reports/firmware-manager-v2/` and `docs/hardware/TORQVA_OTA_FIRMWARE_MANAGER.md`).** This record describes the earlier seven-workspace Firmware Manager (Docker source compilation of uploaded sketches, a browser-driven USB flasher, `compiler.py`, `usb_flasher.py`, last-known-good records). The current page has three tabs (Update Firmware, Code Editor, History), builds the rig's firmware on the host with PlatformIO and uses Docker only for isolated Experiment builds. Kept as the historical record of what was built and measured then; its design statements are not current.

Preserved controls: ECDSA P-256 verification, SHA-256 integrity, image/chip/profile/partition validation, authenticated device identity, one-time deployment downloads, HTTPS requirement, rate limits, motor-idle/device readiness checks and append-only activity history.

Duplicate reuse does not bypass any eligibility check. Unknown drive state now fails closed for OTA and USB; only an authoritative `IDLE` report is accepted. Secrets are not returned by firmware APIs. USB flashing remains opt-in and physically unverified. External AI source transmission remains disabled without provider configuration and explicit consent.

The separate device-level motor start-interlock regression from commit `8daee70` is documented in `FINAL_ACCEPTANCE_AUDIT.md`. It predates and is not bypassed or repaired by Firmware Manager deployment checks.
