# Repository structure

```text
TORQVA/
  frontend/                     React/Vite site
    src/app/                    App shell, navigation and global styles
    src/access/                 Sign-in and token handling
    src/control/                Direct Manual Control dashboard
    src/hardware/               Hardware Manager: Connections, Hardware, Configuration, Diagnostics
      pin3d/                    live 3D wiring workspace of the pin mapping (lazy chunk): scene.js selection model, breadboard.js breadboard/net/layout model (pure), parts.js models, engine.js renderer, live.js indicator and live chips, quality.js graphics presets, guide.js / glossary.js / diagnose.js guided wiring, terms and status (pure), GuidePanel.jsx and ConnectionTable.jsx, Pin3D.jsx workspace (Overview / Beginner / Realistic 3D / Inspect / Engineering)
    src/firmware/               Firmware Manager: Update Firmware, Code Editor (Monaco), History
    src/device/                 Wi-Fi provisioning and the device-side wireless workspace
    src/telemetry/              Live stream, sensor readings and ACK presentation
    src/safety/                 Limits, warnings and alarms
    src/pages/                  Physical, simulation and workflow views
    src/components/, shared/    Reusable JSX, charts, 3D and API client
    src/tests/, e2e/            Vitest and browser suites
  backend/                      FastAPI service
    torqva/api/                 HTTP and WebSocket routes
    torqva/control/             Direct command lifecycle and parameter checks
    torqva/device/              Bridge, wire protocol, USB, Wi-Fi; the hardware registry, watch, calibration, configuration, diagnostics and saved networks (see HARDWARE_MANAGER.md)
    torqva/device/firmware/     Firmware Manager: releases and OTA state machine, source workspace (studio), builder, signing, flash service, jobs, history
    torqva/telemetry/           Device state, history, fan-out and recording
    torqva/safety/              Readiness reporting and operating configuration
    torqva/access/              Tokens, roles, device keys, host check and security headers, security log
    torqva/models/, shared/     Common models and persistence
    torqva/incident_pipeline/   Simulation incident loop (gate, Safety Supervisor, dispatcher)
    torqva/analysis/             Diagnostics and recommendation engines, and the Diagnostic Workflow (workflow.py)
    torqva/research/, simulation/ Evaluation studies and simulator
    torqva/warehouse/           Data platform: recordings and synthetic data as Parquet tables, SQL, dataset versions (see DATA_PLATFORM.md)
    data/, tests/               Runtime state and pytest suites
  firmware/                     PlatformIO project
    src/                        ESP32 entry point and board drivers/communication
    lib/torqva_core/            Shared control, protocol, safety and driver logic
    test/, tools/               Native suites and firmware-in-the-loop CLI
  config/                       Seed data and configuration ownership
  scripts/                      Provisioning, builds, development and test tools; check_repo_integrity.py and its allowlist
  .github/workflows/            CI: repository integrity, frontend tests and build, firmware host tests
  docker/                       app/: the application image that compose.yaml builds (docs/deployment/DOCKER.md). torqva-pio/: toolchain for isolated Experiment firmware builds (the rig's firmware builds on the host with PlatformIO)
  tests/                        System and hardware acceptance runbooks
  docs/                         Architecture, hardware, testing, reports and history
  AGENTS.md, CLAUDE.md          Instructions for coding agents (hard rules, commands, code-graph rules)
```

The firmware core remains a PlatformIO library shared by physical profiles, native tests and firmware-in-the-loop. Keeping the reusable firmware logic in that library gives each build the same control and safety implementation. The ESP32 board entry point controls peripheral initialization and actual pin I/O.

`backend/main.py` composes the FastAPI app, while `backend/torqva/service.py` wires the simulation and physical services. Browser unit tests, Playwright scripts, pytest integration tests and firmware tests use their subsystem's existing discovery and dependency setup. Test acceptance entry points are indexed under [tests](../../tests/README.md).

Evaluation artifacts in `docs/eval/` remain at their runtime path. The default operating config lives in `config/defaults/device_config.json`; the applied local runtime file lives under `backend/data/` or at the path selected by the environment. Site credentials and generated binaries are runtime artifacts.
