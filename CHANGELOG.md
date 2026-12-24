# Changelog

Summarised from the commit history; the reports under `docs/reports/` hold the evidence and the limits of each phase. No release has been published.

## Unreleased

- Digital Twin (Phase 8B): a new motor model with studio lighting, and 39 components of the rig that can be searched, selected, isolated, hidden and read about in plain language.
  Assembled, transparent, cutaway and exploded views, a guided inspection, an animated "How it works" tour, and optional thermal, vibration and electrical-flow overlays.
  The inside of the motor and the positions on the rig are illustrative, not measured. See `docs/reports/digital-twin-photorealistic-v1/REPORT.md`.
- Action Recommendations: the ramp text now says that the requested ramp is recorded and not sent to the simulator.
- Interface quality (Phase 8A): 99 corrected defects. Texts no longer claim protections the firmware does not evaluate, old values and forecasts are marked as old, and layouts
  hold from 800 px to 3840 px. See `docs/reports/ui-ux-quality-v1/REPORT.md`.
- Device frames: a reported ramp above 1,000 %/s no longer discards the speed, current and voltage of the same frame.
- Security hardening: a Host allowlist, browser security headers, optional token expiry, API description pages off by default, a log of refused requests.
- Data platform and imports: user SQL runs in a separate process with its own memory limit, archive reads are bounded, damaged warehouse files are
  refused instead of copied, and exported text cells cannot run as spreadsheet formulas.
- Opened by a network address, the backend answers only after that address is listed in `TORQVA_ALLOWED_HOSTS`. See `docs/deployment/CONFIGURATION.md`.
- Deployment: a Docker image and compose file for Simulation and analysis, hashed Python locks, raised minimum for `starlette`, extended CI, release
  script. See `docs/deployment/`.

## 2026-12-23

- Data engineering (Phase 6): incremental data platform with quality checks, read-only SQL, versioned datasets, and stricter data isolation.
- Performance (Phase 5): 45 percent less initial JavaScript; display polls pause in a hidden tab.
- Software reliability (Phase 3): stress and endurance runner; development-complete with endurance verification outstanding.

## 2026-12-21 to 2026-12-22

- AI evaluation (Phase 2): frozen evaluation suites and core model fixes; experimental candidates were not promoted.
- Simulation Engine V2 (Phase 1): physics-based 12 V engine, scenarios, faults and synthetic datasets.

## 2026-10-10 to 2026-12-14

- Direct manual control architecture, Firmware Manager, Hardware Manager, Pin Mapping 3D Studio, eight diagnostic pages, signed OTA updates and the
  Wi-Fi device link.
