"""Feature extraction parity on identical RAW WAVEFORMS: the Python reference against the real firmware C++ (edge_host harness, strict single precision).

Covers tones across the audio band, noise, mixtures, DC offsets, impulses, clipping, silence, extreme words, wrong-length windows and 150 randomised windows.
Tolerances are the measured worst cases times a 3-4x safety factor (see parity.FEATURE_TOLERANCE_ABS); the measured values are recorded in verification.json.
Host execution only: this bounds the arithmetic difference, it says nothing about ESP32-S3 timing or about the fused multiply-add of its FPU.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from torqva.edge_ai import parity as P
from torqva.edge_ai import schema as S
from torqva.edge_ai.features import extract

pytestmark = pytest.mark.skipif(not P.available(), reason="edge_host harness not built (cd firmware && pio run -e edge_host)")


@pytest.fixture(scope="module")
def result():
    return P.waveform_parity()


def test_library_covers_every_waveform_class(result):
    assert result["windows"] >= 200
    assert {"tone", "noise", "mixed", "dc", "impulse", "square", "ramp", "clipping", "silence", "extreme", "random"} <= set(result["classes"])


def test_signal_quality_classification_is_identical_on_every_waveform(result):
    assert result["quality_mismatches"] == []                                   # NO_SIGNAL / CLIPPED / OK agree, including 1 vs 2 clipped samples and the noise-floor edge


def test_every_feature_is_within_its_measured_tolerance_on_every_waveform(result):
    assert result["compared"] > 150
    for name, w in result["per_feature"].items():
        tol = P.BAND_TOLERANCE_DB if name.startswith("band") else P.FEATURE_TOLERANCE_ABS[name]
        assert w["max_abs"] <= tol, f"{name}: {w['max_abs']:.3e} > {tol:.1e} at {w['at']}"


def test_zero_crossings_do_not_depend_on_how_the_dc_mean_rounds(result):
    # Regression for a real defect found by this test: a product test (x[i-1]*x[i] < 0) missed every crossing that passed through an exact 0.0 sample, and the float32
    # firmware's mean rounded to exactly 0.0 on a symmetric clipped sine (zcr 0.0 vs 0.0616). Sign-bit transitions make both implementations agree.
    # A sample within float32 rounding of the mean can still flip ONE sign decision (1 crossing = 1/1023); the catastrophic 0-vs-63 disagreement cannot recur.
    assert result["per_feature"]["zcr"]["max_abs"] <= 1.5 / (S.WINDOW - 1)
    t = np.arange(S.WINDOW) / S.SAMPLE_RATE_HZ
    from torqva.edge_ai.features import words_from_float
    w = words_from_float(np.clip(1.2 * np.sin(2 * np.pi * 500 * t), -1, 0.9999999))
    py, _ = extract(w)
    fw = P._parse_state(P.run_cli(["X", P.window_line(w, 1500.0)])[1])
    assert abs(fw["feats"][2] - py[0][2]) <= 1.5 / (S.WINDOW - 1) and fw["feats"][2] > 0.05


def test_wrong_length_windows_are_rejected_not_scored():
    assert P.wrong_length_is_rejected()


def test_invalid_windows_never_produce_features_or_a_score():
    z = np.zeros(S.WINDOW, dtype=np.int32)
    out = P._parse_state(P.run_cli(["X", P.window_line(z, 1500.0)])[1])
    assert out["quality"] == S.Q_NO_SIGNAL and out["state"] == S.ST_UNAVAILABLE and out["valid"] == 0 and out["norm"] == 0.0
    loud = np.full(S.WINDOW, np.int32(2 ** 31 - 256), dtype=np.int32)
    loud[::2] = np.int32(-2 ** 31)
    out = P._parse_state(P.run_cli(["X", P.window_line(loud, 1500.0)])[1])
    assert out["quality"] == S.Q_CLIPPED and out["state"] == S.ST_UNAVAILABLE and out["valid"] == 0
