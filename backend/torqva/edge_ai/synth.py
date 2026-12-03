"""Deterministic SYNTHETIC acoustic sessions for the Edge Neural AI pipeline.

There are no verified driven physical acoustic recordings of this motor yet, so the first model is trained and evaluated on synthetic
sessions. Everything produced here is labelled synthetic end to end (see dataset.py provenance) and must never be promoted into a
verified physical dataset. The generator is a physically motivated sketch (shaft harmonics, brush-commutation tone, housing resonances,
aerodynamic noise, microphone floor, per-session placement/gain/noise variation), not a model of the real RS-775 motor: synthetic accuracy
is evidence the pipeline works and says nothing about accuracy on the real machine.

Fault families are used ONLY to build evaluation data; the neural model is trained on healthy sessions alone.
Each session also carries correlated synthetic vibration / current / temperature features so that vibration-only and multisensor
baselines can be compared with the acoustic model under identical conditions.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional

import numpy as np

from . import schema as S
from .features import words_from_float

N = S.WINDOW
_T = np.arange(N, dtype=np.float64) / S.SAMPLE_RATE_HZ
_F = np.fft.rfftfreq(N, 1.0 / S.SAMPLE_RATE_HZ)

FAULT_KINDS = ("imbalance", "misalignment", "bearing", "looseness", "electrical")
NUISANCE_KINDS = ("ambient_noise", "clipping", "mic_dropout")
ALL_KINDS = ("healthy",) + FAULT_KINDS + NUISANCE_KINDS
COMMUTATOR_SEGMENTS = 12     # synthetic assumption for the commutation tone (not measured)


@dataclass
class Session:
    session_id: str
    kind: str                       # one of ALL_KINDS
    words: np.ndarray               # (W, 1024) int32
    rpm: np.ndarray                 # (W,) measured speed, with Hall jitter
    severity: np.ndarray            # (W,) 0 for healthy windows
    fault: np.ndarray               # (W,) bool: a genuine fault is present in this window
    nuisance: np.ndarray            # (W,) bool: a nuisance condition (not a fault) is present in this window
    vib: np.ndarray                 # (W, 5) synthetic vib_rms, crest, o1, o2, o3
    elec: np.ndarray                # (W, 2) synthetic current mean, ripple
    temp: np.ndarray                # (W, 1) synthetic housing temperature rise
    meta: Dict[str, object]


def _shaped_noise(rng: np.random.Generator, env: np.ndarray) -> np.ndarray:
    """Unit-RMS noise windows with magnitude spectrum `env` ((W, 513) or (513,))."""
    w = env.shape[0] if env.ndim == 2 else 1
    white = rng.standard_normal((w, N))
    y = np.fft.irfft(np.fft.rfft(white, axis=1) * env, n=N, axis=1)
    return y / np.maximum(y.std(axis=1, keepdims=True), 1.0e-12)


def _bump(f0: float, q: float) -> np.ndarray:
    return 1.0 / (1.0 + ((_F - f0) / (f0 / q)) ** 2)


def make_session(seed: int, kind: str = "healthy", severity: float = 0.0, rpm_mode: str = "steady", n_windows: int = 50,
                 shift: bool = False, onset: Optional[int] = None, session_id: Optional[str] = None, ramp: bool = False) -> Session:
    """One recording session. `severity` in [0, 1]; `onset` (window index) makes the fault start part-way (healthy before it);
    `ramp` raises the severity linearly from 0 at the onset to `severity` at the end (gradual degradation)."""
    if kind not in ALL_KINDS:
        raise ValueError(f"unknown session kind {kind!r}")
    rng = np.random.default_rng(int(seed))
    w = int(n_windows)
    # Operating point
    if rpm_mode == "ramp":
        a, b = (rng.uniform(250, 1400), rng.uniform(1500, 2850))
        if rng.random() < 0.5:
            a, b = b, a
        rpm_true = np.linspace(a, b, w)
    else:
        rpm_true = np.full(w, rng.uniform(500, 2850)) * (1.0 + 0.004 * rng.standard_normal(w))
    rpm = rpm_true * (1.0 + 0.005 * rng.standard_normal(w))                       # Hall RPM measurement jitter
    r = rpm_true / 1800.0
    fs = rpm_true / 60.0
    # Per-session variation: microphone placement/gain, noise floor, housing resonances, source strength
    g_sd, nf_mu, rs_sd = (6.0, -76.0, 0.15) if shift else (2.0, -84.0, 0.05)
    gain = 10.0 ** (rng.normal(0.0, g_sd) / 20.0)
    floor = 10.0 ** (rng.normal(nf_mu, 2.0) / 20.0)
    res = [f * (1.0 + rng.normal(0.0, rs_sd)) for f in (480.0, 1900.0, 4200.0)]
    src = float(np.exp(rng.normal(0.0, 0.15)))
    hum = 10.0 ** (rng.normal(-86.0, 3.0) / 20.0)
    # Severity per window (fault onset)
    sev = np.zeros(w)
    is_fault_kind = kind in FAULT_KINDS
    if is_fault_kind:
        sev[:] = severity
        if onset is not None:
            sev[:int(onset)] = 0.0
            if ramp and w > int(onset):
                sev[int(onset):] = np.linspace(0.0, severity, w - int(onset) + 1)[1:]
    # --- tonal parts ---
    phi = rng.uniform(0, 2 * np.pi, (w, 12))
    a1 = 0.0010 * src * r ** 1.2
    harm = np.stack([a1, 0.5 * a1, 0.30 * a1, 0.15 * a1, 0.08 * a1, 0.04 * a1], axis=1)             # (W, 6) healthy shaft harmonics
    commut = 0.0015 * src * r
    if kind == "imbalance":
        extra = sev * 0.012 * r ** 2
        harm[:, 0] += extra
        harm[:, 1] += 0.25 * extra
    elif kind == "misalignment":
        harm[:, 1] += sev * 0.008 * r
        harm[:, 2] += sev * 0.005 * r
        harm[:, 0] += 0.2 * sev * 0.008 * r
    elif kind == "electrical":
        commut = commut * (1.0 + 3.0 * sev)
    x = np.zeros((w, N))
    for h in range(6):
        x += harm[:, h:h + 1] * np.sin(2 * np.pi * (h + 1) * fs[:, None] * _T[None, :] + phi[:, h:h + 1])
    x += commut[:, None] * np.sin(2 * np.pi * COMMUTATOR_SEGMENTS * fs[:, None] * _T[None, :] + phi[:, 6:7])
    x += commut[:, None] * 0.4 * np.sin(2 * np.pi * 2 * COMMUTATOR_SEGMENTS * fs[:, None] * _T[None, :] + phi[:, 7:8])
    # --- broadband parts ---
    aero_env = 1.0 / (1.0 + (_F / 1500.0) ** 1.2)
    aero = 0.0040 * src * r ** 1.6
    x += (aero * (r > 0.1))[:, None] * _shaped_noise(rng, aero_env)
    for k, (fr, amp) in enumerate(zip(res, (0.0007, 0.0006, 0.0004))):
        x += (amp * src * r ** 1.3)[:, None] * _shaped_noise(rng, _bump(fr, 8.0))
    x += floor * rng.standard_normal((w, N))
    x += hum * np.sin(2 * np.pi * 50.0 * _T[None, :] + rng.uniform(0, 2 * np.pi, (w, 1)))
    # --- fault noise ---
    if kind == "bearing":
        hf = 0.006 * sev * np.sqrt(np.maximum(r, 0.05))
        carrier = _shaped_noise(rng, _bump(3800.0, 1.5))
        am = 1.0 + 0.8 * np.sin(2 * np.pi * 3.6 * fs[:, None] * _T[None, :] + phi[:, 8:9])
        x += hf[:, None] * carrier * am
    elif kind == "looseness":
        x += (sev * 0.004 * r)[:, None] * np.sin(2 * np.pi * 0.5 * fs[:, None] * _T[None, :] + phi[:, 9:10])
        x += (sev * 0.003 * r)[:, None] * np.sin(2 * np.pi * 1.5 * fs[:, None] * _T[None, :] + phi[:, 10:11])
        imp = (rng.random((w, N)) < 0.0015 * (sev[:, None] > 0)).astype(np.float64) * rng.standard_normal((w, N))
        x += (sev * 0.010 * r)[:, None] * np.fft.irfft(np.fft.rfft(imp, axis=1) * _bump(900.0, 2.0), n=N, axis=1) * 8.0
    elif kind == "electrical":
        x += (0.004 * sev)[:, None] * _shaped_noise(rng, _bump(5200.0, 1.2))
    # --- nuisance conditions (a healthy motor) ---
    nuis = np.zeros(w, dtype=bool)
    if kind == "ambient_noise":
        hit = rng.random(w) < 0.4
        burst = _shaped_noise(rng, _bump(900.0, 0.8))
        mod = 0.5 * (1.0 + np.sin(2 * np.pi * rng.uniform(3, 8) * _T[None, :] + rng.uniform(0, 6.28, (w, 1))))
        x += (hit * rng.uniform(0.004, 0.02, w))[:, None] * burst * mod
        nuis = hit
    x *= gain
    if kind == "clipping":
        hit = rng.random(w) < 0.5
        peak = np.maximum(np.abs(x).max(axis=1), 1.0e-9)
        x = np.where(hit[:, None], np.clip(x * (1.6 / peak[:, None]), -0.99999, 0.99999), x)
        nuis = hit
    if kind == "mic_dropout":
        hit = rng.random(w) < 0.4
        x[hit] = 0.0
        nuis = hit
    words = words_from_float(np.clip(x, -1.0, 0.9999998))
    # --- correlated synthetic vibration / electrical / thermal evidence ---
    vib_rms = (0.015 + 0.030 * r ** 1.5)
    o1 = 0.010 * r ** 1.5
    o2 = 0.005 * r ** 1.5
    o3 = 0.003 * r ** 1.5
    crest = np.full(w, 3.0)
    cur = 0.5 + 1.1 * r ** 1.3
    ripple = 0.03 + 0.02 * r
    trise = 5.0 + 8.0 * r
    if kind == "imbalance":
        o1 = o1 + 0.08 * sev * r ** 2
        vib_rms = np.sqrt(vib_rms ** 2 + (0.06 * sev * r ** 2) ** 2)
    elif kind == "misalignment":
        o2 = o2 + 0.05 * sev * r
        o1 = o1 + 0.015 * sev * r
        vib_rms = np.sqrt(vib_rms ** 2 + (0.03 * sev * r) ** 2)
    elif kind == "bearing":
        vib_rms = vib_rms + 0.006 * sev
        crest = crest + 0.8 * sev
        trise = trise + 2.0 * sev
        cur = cur + 0.08 * sev
    elif kind == "looseness":
        o1, o2, o3 = o1 + 0.03 * sev * r, o2 + 0.03 * sev * r, o3 + 0.03 * sev * r
        vib_rms = np.sqrt(vib_rms ** 2 + (0.04 * sev * r) ** 2)
        crest = crest + 1.5 * sev
        cur = cur + 0.25 * sev
        ripple = ripple + 0.03 * sev
        trise = trise + 3.0 * sev
    elif kind == "electrical":
        ripple = ripple + 0.12 * sev
        trise = trise + 1.5 * sev
    vib = np.stack([vib_rms, crest, o1, o2, o3], axis=1) * (1.0 + 0.10 * rng.standard_normal((w, 5)))
    elec = np.stack([cur, ripple], axis=1) * (1.0 + 0.05 * rng.standard_normal((w, 2)))
    temp = (trise * (1.0 + 0.04 * rng.standard_normal(w)))[:, None]
    fault = sev > 0.0
    return Session(session_id or f"syn-{kind}-{seed}", kind, words, rpm, sev, fault, nuis, vib, elec, temp,
                   {"seed": int(seed), "rpm_mode": rpm_mode, "shift": bool(shift), "onset": onset, "severity": float(severity),
                    "synthetic": True, "gain_db": float(20 * np.log10(gain)), "floor_dbfs": float(20 * np.log10(floor))})


def window_from_sim(rpm: float, rms: float, crest: float, band_pct, clipping: bool, valid: bool, seed: int = 0) -> np.ndarray:
    """A raw 1024-sample window consistent with the summary the existing MotorSim already reports (rpm, RMS, crest, three band shares).

    Used to run genuine HOST neural inference on simulated acoustic state. The result is labelled 'simulated_input': it is derived from the
    simulator's summary, not measured, and the simulator's hidden ground truth is never an input.
    """
    if not valid or rms <= 0.0:
        return np.zeros(N, dtype=np.int32)
    rng = np.random.default_rng(int(seed))
    low, mid, high = (max(float(b), 0.0) for b in band_pct)
    tot = max(low + mid + high, 1.0e-6)
    fs = max(rpm, 0.0) / 60.0
    x = np.zeros(N)
    for h in range(1, 7):                                    # tonal part inside the low band
        x += (0.5 ** (h - 1)) * np.sin(2 * np.pi * h * fs * _T + rng.uniform(0, 6.28))
    low_env = (_F >= 50) & (_F < 400)
    mid_env = (_F >= 400) & (_F < 2000)
    high_env = (_F >= 2000) & (_F < 8000)
    parts = []
    for share, mask in ((low, low_env), (mid, mid_env), (high, high_env)):
        n = _shaped_noise(rng, mask.astype(np.float64))[0]
        parts.append(n * np.sqrt(share / tot))
    sig = x / max(x.std(), 1e-9) * np.sqrt(0.5 * low / tot) + parts[0] * 0.7 + parts[1] + parts[2]
    sig = sig / max(sig.std(), 1e-9) * rms
    if crest > 3.0:                                           # raise crest with a few impulses, as the simulator does for looseness/overload
        k = int(min(12, (crest - 3.0) * 4))
        idx = rng.integers(0, N, k)
        sig[idx] += rms * (crest - 2.5) * rng.choice([-1, 1], k)
    if clipping:
        sig = np.clip(sig * (1.6 / max(np.abs(sig).max(), 1e-9)), -0.99999, 0.99999)
    return words_from_float(np.clip(sig, -1.0, 0.9999998))
