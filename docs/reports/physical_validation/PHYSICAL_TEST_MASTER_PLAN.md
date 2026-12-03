# Physical Test Master Plan (living document)

Goal: turn the software-verified prototype into a physically tested system, using only real measurements. Every claim is classified as NOT TESTED, CONNECTED, MEASURED, SOFTWARE VERIFIED, PHYSICALLY VERIFIED, FAILED or INCONCLUSIVE.

## Standing rules
- One owner of the live serial/Wi-Fi connection. Other agents read snapshots, recordings and source only.
- No motor start, speed change, fault injection, firmware flash or OTA without explicit operator approval.
- Physical and simulation data stay separate.
- No automatic restart after a protective trip. Pause on unexpected behaviour.
- No commit or push. Preserve all existing uncommitted work.

## Phases and status
| Phase | Content | Status |
|---|---|---|
| 0 | Repository handover and baseline | Done (see HARDWARE_COMMISSIONING_REPORT.md) |
| 1 | Live connection verification | **Blocked**: board runs legacy v12 text sketch, no valid tqv1 handshake |
| 2 | Individual sensor verification | NOT TESTED |
| 3 | Physical data quality | NOT TESTED |
| 4 | Healthy motor characterisation (P01–P06) | NOT TESTED |
| 5 | Physical dataset creation | NOT TESTED |
| 6 | Physical reference learning | NOT TESTED |
| 7 | Validate the nine intelligence pages | NOT TESTED |
| 8 | Physical Edge Neural AI optimisation | NOT TESTED |
| 9 | Reliability under live data | NOT TESTED |
| 10 | USB, Wi-Fi and OTA | NOT TESTED |

## Next step (awaiting operator)
Decide the firmware path for COM7 (flash supported `firmware/` `esp32s3_uart`, with explicit approval), and confirm the motor is stopped and the rotor is clear. Do not present RFID cards to the reader while the legacy sketch runs.
