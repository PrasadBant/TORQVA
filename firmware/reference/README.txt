TORQVA V2.0 — Antigravity handover

Copy the two files into firmware/reference/ in the existing TORQVA repository.
 torqva_arduino_v12.ino: byte-for-byte original Arduino testing sketch.
 torqva_hardware_v12_contract.h: updated intended hardware contract and nominal
 0–3000 RPM range, for integration into the existing authoritative configuration.

Neither file is a production firmware release. Do not flash the original sketch
as the TORQVA production firmware. It includes unvalidated actuation logic and
uses plain-text serial output. The header is an integration reference, not a
replacement motor controller. Preserve the production wire protocol, existing
wireless/OTA security and verified independent protection requirements.

Use the Antigravity prompt provided in chat. Keep motor power disconnected while
verifying board identity and communications. Production source and compilation
are not available in this package and must be handled in the local repository.
