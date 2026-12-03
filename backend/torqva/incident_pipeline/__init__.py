"""Simulation incident pipeline: the deterministic decision gate (C3), Safety Supervisor, command dispatcher and unified diagnostic workflow.

The pipeline drives the simulated device only. Manual physical control does not pass through it (see docs/architecture/CONTROL_ARCHITECTURE.md);
a test enforces that no backend path constructs a hardware-mode context.
"""
