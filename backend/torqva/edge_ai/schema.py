"""Shared contracts for the Edge Neural AI pipeline. The firmware (edge_features.h / edge_model_data.h) must agree with every constant here;
the parity tests fail when they drift."""
from __future__ import annotations

from typing import Optional

FEATURE_VERSION = "edge_feat_v1"
SAMPLE_RATE_HZ = 16000
WINDOW = 1024                       # samples per analysis window (64 ms); the firmware mic task already acquires exactly this
BIN_HZ = SAMPLE_RATE_HZ / WINDOW    # 15.625 Hz
FULL_SCALE = 8388608.0              # 2**23: INMP441 24-bit signed full scale
CLIP_LEVEL = 8340000.0              # |sample| >= this counts as clipped (0.994 of full scale)
CLIP_MIN_SAMPLES = 2
SILENCE_RMS = 2.0e-5                # normalised RMS below this is "no signal" (the INMP441 noise floor sits near 1e-4)
EPS_POWER = 1.0e-12

# Band edges in FFT bins (15.625 Hz each): 14 bands covering 31 Hz to 8 kHz. Integer edges so both implementations slice identically.
# The layout starts at bin 2 so the shaft fundamental of a 1800-2800 RPM motor (30-47 Hz) falls inside a band; chosen on the design-only
# `dev` split (a 12-band layout starting at 62.5 Hz scored lower on imbalance), never on the frozen evaluation splits.
BAND_EDGES_BINS = (2, 4, 6, 8, 12, 16, 24, 32, 48, 64, 96, 128, 192, 288, 512)
N_BANDS = len(BAND_EDGES_BINS) - 1

TIME_FEATURES = ("dbfs", "crest", "zcr", "kurtosis")
SPECTRAL_FEATURES = ("centroid_hz", "flatness", "entropy", "rolloff_hz")
BAND_FEATURES = tuple(f"band{i}_db" for i in range(N_BANDS))
FEATURE_NAMES = TIME_FEATURES + SPECTRAL_FEATURES + BAND_FEATURES
N_FEATURES = len(FEATURE_NAMES)     # 22
MODEL_INPUTS = N_FEATURES + 1       # + speed context
SPEED_FULL_SCALE_RPM = 3000.0
MIN_RUNNING_RPM = 150.0             # below this the motor is treated as stopped and the model abstains (idle room noise is not a motor signal)
ROLLOFF_FRACTION = 0.85
FLATNESS_FIRST_BIN = 4              # spectral flatness / entropy / centroid use bins [4, 512)
SPEED_BINS_RPM = (150.0, 900.0, 1500.0, 2100.0, 3001.0)   # per-regime thresholds: 4 speed bins
N_SPEED_BINS = len(SPEED_BINS_RPM) - 1
INPUT_CLIP = 6.0                    # standardised inputs are clipped to +-6 sigma before the model

# Edge anomaly state codes (identical in firmware, telemetry, backend and UI).
ST_UNAVAILABLE = 0     # no valid window / model / speed context
ST_NOT_RUNNING = 1     # motor stopped or too slow: the model abstains
ST_NORMAL = 2
ST_SUSPECT = 3         # a window above threshold, not yet persistent
ST_ANOMALY = 4         # persistent unfamiliar sound
STATE_NAMES = {0: "UNAVAILABLE", 1: "NOT_RUNNING", 2: "NORMAL", 3: "SUSPECT", 4: "ANOMALY"}
PERSIST_ENTER = 4      # consecutive windows with normalised score >= 1.0
PERSIST_EXIT = 6       # consecutive windows below EXIT_LEVEL
EXIT_LEVEL = 0.85

# Input quality codes.
Q_OK = 0
Q_NO_SIGNAL = 1
Q_CLIPPED = 2
Q_NO_SPEED = 3
Q_STOPPED = 4
Q_BAD_FEATURES = 5
QUALITY_NAMES = {0: "OK", 1: "NO_SIGNAL", 2: "CLIPPED", 3: "NO_SPEED_CONTEXT", 4: "MOTOR_STOPPED", 5: "BAD_FEATURES"}

EXECUTION_SOURCES = ("esp32s3", "host_python", "host_firmware_c", "simulated_input", "historical", "unavailable")


def speed_bin(rpm: float) -> int:
    """Index of the per-regime threshold for a running speed (clamped); callers must have checked rpm >= MIN_RUNNING_RPM."""
    for i in range(N_SPEED_BINS):
        if rpm < SPEED_BINS_RPM[i + 1]:
            return i
    return N_SPEED_BINS - 1


def severity_tier_for_edge(
    state_code: Optional[int],
    severity: Optional[float] = None,
    quality_code: Optional[int] = None,
    rpm: Optional[float] = None,
    *,
    nominal_rpm_max: float = SPEED_FULL_SCALE_RPM,
    overspeed_protect_rpm: float = 3600.0,
) -> str:
    """Map Edge Neural AI state/severity/quality and shaft RPM to NORMAL / WARNING / CRITICAL / UNAVAILABLE."""
    import math

    if rpm is not None and math.isfinite(float(rpm)) and float(rpm) >= overspeed_protect_rpm:
        return "CRITICAL"
    if state_code in (None, ST_UNAVAILABLE):
        return "UNAVAILABLE"
    if quality_code in (Q_NO_SIGNAL, Q_CLIPPED, Q_NO_SPEED, Q_BAD_FEATURES):
        return "WARNING"
    if state_code == ST_ANOMALY:
        sev_v = float(severity) if (severity is not None and math.isfinite(float(severity))) else 0.0
        return "CRITICAL" if sev_v >= 0.7 else "WARNING"
    if state_code == ST_SUSPECT:
        return "WARNING"
    if rpm is not None and math.isfinite(float(rpm)) and float(rpm) > nominal_rpm_max:
        return "WARNING"
    return "NORMAL"


def schema_fingerprint() -> str:
    """SHA-256 over everything a trained model silently depends on: sampling rate, window, band edges, feature order and names, speed regimes, clipping and silence
    levels, input clip. A model artifact is only compatible with firmware and backend that produce the same fingerprint."""
    import hashlib
    import json
    payload = {"version": FEATURE_VERSION, "fs": SAMPLE_RATE_HZ, "window": WINDOW, "bands": list(BAND_EDGES_BINS), "features": list(FEATURE_NAMES), "inputs": MODEL_INPUTS,
               "speed_bins": list(SPEED_BINS_RPM), "min_running_rpm": MIN_RUNNING_RPM, "clip": [CLIP_LEVEL, CLIP_MIN_SAMPLES], "silence": SILENCE_RMS, "input_clip": INPUT_CLIP,
               "rolloff": ROLLOFF_FRACTION, "first_bin": FLATNESS_FIRST_BIN, "persist": [PERSIST_ENTER, PERSIST_EXIT, EXIT_LEVEL], "zcr": "sign_transitions_zero_nonnegative"}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
