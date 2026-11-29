"""Shared intelligence foundation (TORQVA V2.0, Phase 1).

Read-only layers that every intelligence page can reuse:

* ``measurements``: one normalised, provenance-labelled view of the latest telemetry (physical or simulated), including derived quantities
  (power, energy, heating rate, speed stability) and explicit fallbacks. Nothing here sends a byte to the device.
* ``incidents``: one incident registry per mode (physical and simulation records never mix), persisted to a JSON file.
* ``diagnostics``: the Diagnostic Workflow coordinator. It aggregates existing results; it never runs a test or commands the motor.
"""
