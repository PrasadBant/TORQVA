"""TORQVA Edge Neural AI: an isolated, additive extension.

Acoustic-first neural anomaly detection that runs on the ESP32-S3 (see firmware/lib/torqva_core/edge_ai). This package holds the
host side: the reference feature pipeline (parity-tested against the firmware), the synthetic dataset generator, the PyTorch training and
INT8 export pipeline, the model registry, the evidence adapter and the API. Nothing here can command the motor, and nothing in the
rest of the application imports it except through optional hooks that tolerate its absence.
"""
