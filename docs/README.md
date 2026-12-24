# TORQVA documentation

Start with the repository [`README.md`](../README.md) for running, testing and the code layout. [`PROJECT_OVERVIEW.md`](architecture/PROJECT_OVERVIEW.md) is a one-file summary of the whole project (purpose, hardware, architecture, status, open issues), written to be shared as context.

## Current architecture

- [Repository structure](architecture/REPOSITORY_STRUCTURE.md)
- [Data platform](architecture/DATA_PLATFORM.md) (recordings and synthetic data as checked tables: flow, data model, quality rules, SQL, dataset versions, lineage, commands)
- [Direct motor control](architecture/CONTROL_ARCHITECTURE.md)
- [Operating limits and link-loss behaviour](architecture/OPERATING_LIMITS.md) (which limit the source applies, in what order, and what is not verified on the board)
- [No-Legacy development policy](architecture/NO_LEGACY_POLICY.md) and the [compatibility register](architecture/COMPATIBILITY_REGISTER.md) (what is kept on purpose, with owner and removal condition)
- [Firmware safety library notes](../config/safety/README.md) and the superseded 27 Nov [motor-safety record](reports/MOTOR_SAFETY_OPEN_ITEMS.md) (the former safety and access inventory was retired with the interlock design)

## Security

- [Security architecture](security/SECURITY_ARCHITECTURE.md), [threat model](security/THREAT_MODEL.md), [credentials and rotation](security/CREDENTIALS_AND_ROTATION.md)

## Deployment and operations

- [Installation](deployment/INSTALLATION.md), [configuration](deployment/CONFIGURATION.md), [Docker](deployment/DOCKER.md)
- [Backup and recovery](deployment/BACKUP_AND_RECOVERY.md), [releases and rollback](deployment/RELEASE_PROCESS.md), [CI and dependencies](deployment/CI_CD.md)

## Status and readiness
| Document | Contents |
|---|---|
| [`TORQVA_V2_FINAL_SOFTWARE_ACCEPTANCE.md`](reports/TORQVA_V2_FINAL_SOFTWARE_ACCEPTANCE.md) | Software acceptance table with automated results (the earlier gap audit was retired) |
| [`TORQVA_HARDWARE_READINESS.md`](hardware/TORQVA_HARDWARE_READINESS.md) | Firmware and integration history by phase (Phases 14-27); sections on interlocks, commissioning and the E-stop describe designs that were retired |
| [`TORQVA_PROGRESS.md`](reports/TORQVA_PROGRESS.md) | Phase-by-phase progress log |
| [`TORQVA_SECURITY_AUDIT.md`](reports/TORQVA_SECURITY_AUDIT.md) | Security, reliability and safety audit of the software |

## Architecture and software
| Document | Contents |
|---|---|
| [`TORQVA_ARCHITECTURE.md`](architecture/TORQVA_ARCHITECTURE.md) | Architecture: firmware, backend layers C1–C6, API, UI |
| [`software.md`](architecture/software.md) | Software overview and firmware build guide |
| [`TORQVA_EVAL_SIM.md`](testing/TORQVA_EVAL_SIM.md) | Simulation evaluation method and results (simulation only, not hardware evidence) |
| [`TORQVA_UI_CONTENT_AUDIT.md`](reports/TORQVA_UI_CONTENT_AUDIT.md) | Page-by-page UI content audit: what was removed, consolidated and kept, and why |
| [`ui-ux-quality-v1/REPORT.md`](reports/ui-ux-quality-v1/REPORT.md) | Interface audit and corrections of Phase 8A: defects by workspace, themes, viewports, accessibility, limitations |
| [`TORQVA_OTA_FIRMWARE_MANAGER.md`](hardware/TORQVA_OTA_FIRMWARE_MANAGER.md) | Firmware Manager: signed ESP32-S3 OTA updates, partitions, signing, lifecycle, rollback, bench test procedure (not yet performed on hardware) |
| [`TORQVA_OTA_LED_BENCH_TEST.md`](testing/TORQVA_OTA_LED_BENCH_TEST.md) | LED-only OTA bench test on a real ESP32-S3 (no motor hardware): bench firmware profile, approval gates, results (1.0.0 → 1.1.0 → 1.1.1 performed), the 1.1.1 USB-serial regression and its 1.1.2 fix (hardware tests pending) |
| [`eval/`](eval) | Committed evaluation artifacts. **Read at runtime** by `backend/torqva/api/routes.py` and written by the `*_study.py` modules, so the folder must stay at `docs/eval/` |

## Hardware
| Document | Contents |
|---|---|
| [`hardware.md`](hardware/hardware.md) | Hardware specification and pin-out |
| [`HARDWARE_WIRING.md`](hardware/HARDWARE_WIRING.md) | Wiring and bench safety specification |
| [`TORQVA_WIRING.md`](hardware/TORQVA_WIRING.md) | Early wiring plan (W0 to W1 target); superseded by `HARDWARE_WIRING.md` and `hardware.md` where they differ |
| [`TORQVA_HARDWARE_BRINGUP_CHECKLIST.md`](hardware/TORQVA_HARDWARE_BRINGUP_CHECKLIST.md) | Operator bring-up checklist |

## History
[`history/`](history) holds retired documents from the earlier `smart-motor-monitor` prototype. They are kept as a record and do not describe the current system.
