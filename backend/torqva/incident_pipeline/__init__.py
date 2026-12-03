"""The simulation incident loop and the Diagnostic Workflow.

gate.py, supervisor.py and dispatch.py drive the simulated device only: the decision gate (C3), the Safety Supervisor (no hardware mode) and the command
dispatcher. workflow.py is the unified diagnostic workflow for both modes; its physical side sends commands through DeviceBridge.request_command, the same
direct-control path as the Motor Control page, and never through the supervisor. See docs/architecture/CONTROL_ARCHITECTURE.md.
"""
