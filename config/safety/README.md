# Safety configuration

[The firmware safety library](../../firmware/lib/torqva_core/safety/) owns local protections. Compile-time declarations remain in [PlatformIO configuration](../../firmware/platformio.ini) and the board entry point. No E-stop input is part of the architecture (`ESTOP_INPUT = UNCONFIGURED`); the stop paths are the firmware protections and STOP. Which limit applies, in what order, and what a lost host link does are in [the operating limits](../../docs/architecture/OPERATING_LIMITS.md).
