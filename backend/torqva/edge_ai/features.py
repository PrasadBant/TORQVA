"""Reference acoustic feature extraction (edge_feat_v1).

This is the specification the ESP32-S3 implementation (firmware/lib/torqva_core/edge_ai/edge_features.cpp) is tested against: the same
sampling rate, window length, window function, FFT scaling, band edges, units and logarithms. Input is exactly what the firmware sees: one
window of 1024 INMP441 words (24-bit signed, MSB-aligned in 32 bits). Output levels are relative dBFS, never dB SPL.
"""
from __future__ import annotations

import numpy as np

from . import schema as S

_HANN = (0.5 * (1.0 - np.cos(2.0 * np.pi * np.arange(S.WINDOW) / (S.WINDOW - 1)))).astype(np.float64)   # symmetric Hann
_HANN_SUM_SQ = float(_HANN.sum() ** 2)
_BINS = np.arange(S.WINDOW // 2 + 1)


def words_from_float(x: np.ndarray) -> np.ndarray:
    """Normalised float samples in [-1, 1) -> the int32 words an INMP441 delivers (24-bit value << 8, saturated)."""
    q = np.clip(np.rint(np.asarray(x, dtype=np.float64) * S.FULL_SCALE), -S.FULL_SCALE, S.FULL_SCALE - 1.0).astype(np.int64)
    return (q << 8).astype(np.int32)


def float_from_words(words: np.ndarray) -> np.ndarray:
    return (np.asarray(words, dtype=np.int32) >> 8).astype(np.float64) / S.FULL_SCALE


def extract(words: np.ndarray):
    """Features for a batch of windows. words: (B, 1024) or (1024,) int32.

    Returns (features (B, 20) float64, quality (B,) int8 using schema.Q_* codes: Q_OK, Q_NO_SIGNAL, Q_CLIPPED, Q_BAD_FEATURES).
    A clipped window still yields features (the caller decides whether to use them); a silent window yields NaN features.
    """
    words = np.atleast_2d(np.asarray(words, dtype=np.int32))
    if words.shape[1] != S.WINDOW:
        raise ValueError(f"window must hold {S.WINDOW} samples, got {words.shape[1]}")
    b = words.shape[0]
    raw24 = (words >> 8).astype(np.float64)
    clipped = (np.abs(raw24) >= S.CLIP_LEVEL).sum(axis=1) >= S.CLIP_MIN_SAMPLES
    x = raw24 / S.FULL_SCALE
    x = x - x.mean(axis=1, keepdims=True)                                       # DC removal (INMP441 has a small DC offset)
    rms = np.sqrt((x * x).mean(axis=1))
    peak = np.abs(x).max(axis=1)
    dbfs = 20.0 * np.log10(np.maximum(rms, 1.0e-6))
    crest = np.minimum(peak / np.maximum(rms, 1.0e-9), 100.0)
    # Sign-bit transitions with zero counted as non-negative. The product form (x[i-1]*x[i] < 0) misses a crossing that passes through an exact 0.0 sample, and whether a
    # sample is exactly 0.0 after DC removal depends on float rounding of the mean (float32 firmware vs float64 reference). Identical on all 3,200 noisy training-like windows.
    neg = x < 0.0
    zcr = (neg[:, :-1] != neg[:, 1:]).sum(axis=1) / float(S.WINDOW - 1)
    m2 = np.maximum((x * x).mean(axis=1), 1.0e-20)
    kurt = (x ** 4).mean(axis=1) / (m2 * m2) - 3.0

    spec = np.fft.rfft(x * _HANN, axis=1)
    p = (spec.real ** 2 + spec.imag ** 2) / _HANN_SUM_SQ                          # amplitude-squared scaling: a full-scale sine puts ~0.25 in one bin
    bands = np.stack([p[:, S.BAND_EDGES_BINS[i]:S.BAND_EDGES_BINS[i + 1]].sum(axis=1) for i in range(S.N_BANDS)], axis=1)
    band_db = 10.0 * np.log10(bands + S.EPS_POWER)

    ps = p[:, S.FLATNESS_FIRST_BIN:S.WINDOW // 2]                                  # bins [4, 512)
    k = _BINS[S.FLATNESS_FIRST_BIN:S.WINDOW // 2].astype(np.float64)
    total = ps.sum(axis=1) + S.EPS_POWER
    centroid = (ps * (k * S.BIN_HZ)).sum(axis=1) / total
    gm = np.exp(np.log(ps + S.EPS_POWER).mean(axis=1))
    flatness = gm / (ps.mean(axis=1) + S.EPS_POWER)
    q = ps / total[:, None]
    entropy = -(q * np.log(q + S.EPS_POWER)).sum(axis=1) / np.log(float(ps.shape[1]))
    csum = np.cumsum(ps, axis=1)
    roll_idx = (csum < (S.ROLLOFF_FRACTION * total)[:, None]).sum(axis=1)
    rolloff = (roll_idx + S.FLATNESS_FIRST_BIN) * S.BIN_HZ

    feats = np.concatenate([np.stack([dbfs, crest, zcr, kurt, centroid, flatness, entropy, rolloff], axis=1), band_db], axis=1)
    quality = np.full(b, S.Q_OK, dtype=np.int8)
    quality[clipped] = S.Q_CLIPPED
    silent = rms < S.SILENCE_RMS
    quality[silent] = S.Q_NO_SIGNAL
    feats[silent] = np.nan
    bad = ~np.isfinite(feats).all(axis=1)
    quality[bad & ~silent] = S.Q_BAD_FEATURES
    return feats, quality


def standardize(feats: np.ndarray, mean: np.ndarray, std: np.ndarray, rpm: np.ndarray, rpm_mean: float, rpm_std: float) -> np.ndarray:
    """Model input: 20 standardised features (+-6 sigma clip) followed by the standardised speed context."""
    z = np.clip((feats - mean) / std, -S.INPUT_CLIP, S.INPUT_CLIP)
    r = np.clip((np.asarray(rpm, dtype=np.float64) - rpm_mean) / rpm_std, -S.INPUT_CLIP, S.INPUT_CLIP)
    return np.concatenate([z, r[:, None]], axis=1)
