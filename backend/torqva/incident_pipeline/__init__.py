"""The simulation incident loop.

gate.py, supervisor.py and dispatch.py drive the simulated device only: the decision gate (C3), the Safety Supervisor (no hardware mode) and the command
dispatcher. The Diagnostic Workflow, which serves both modes, is torqva/analysis/workflow.py; its physical side sends commands through
DeviceBridge.request_command, the same direct-control path as the Motor Control page, and never through the supervisor.
See docs/architecture/CONTROL_ARCHITECTURE.md.
"""
