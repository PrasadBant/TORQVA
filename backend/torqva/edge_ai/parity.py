"""Python <-> firmware parity. Drives the REAL C++ code (firmware edge_host harness) and compares it with the Python reference.

Reports measured tolerances; nothing here is a claim about ESP32-S3 timing (host execution only).
Build the harness first:  cd firmware && pio run -e edge_host
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np

from . import schema as S
from .dataset import ROOT
from .features import extract
from .model import compiled_model_hash, model_inputs
from .registry import Artifact, load
from .scoring import EdgeScorer

EXE = ROOT / "firmware" / ".pio" / "build" / "edge_host" / "program.exe"


def available() -> bool:
    return EXE.exists()


def run_cli(lines: List[str], timeout: int = 300, exe: Optional[Path] = None) -> List[str]:
    p = subprocess.run([str(exe or EXE)], input="\n".join(lines) + "\n", capture_output=True, text=True, timeout=timeout)
    if p.returncode != 0:
        raise RuntimeError(f"edge_host exited {p.returncode}: {p.stderr[:200]}")
    return p.stdout.strip().splitlines()


def _parse_state(line: str) -> dict:
    head, feats = line.split("|")
    t = head.split()
    return {"state": int(t[1]), "quality": int(t[2]), "severity": int(t[3]), "bin": int(t[4]), "norm": float(t[5]), "mse": float(t[6]),
            "thr": float(t[7]), "valid": int(t[8]), "feats": np.array([float(v) for v in feats.split()])}


def window_line(words: np.ndarray, rpm: float, valid: bool = True) -> str:
    return f"W {rpm:.6f} {1 if valid else 0} " + " ".join(str(int(v)) for v in words)


def feature_parity(words: np.ndarray, rpm: np.ndarray) -> Dict[str, object]:
    """Per-feature numerical differences between the firmware (float32) and the reference (float64) on the same windows."""
    py, pq = extract(words)
    out = run_cli(["X"] + [window_line(w, r) for w, r in zip(words, rpm)])[1:]
    fw = [_parse_state(l) for l in out]
    ok = np.array([f["quality"] != S.Q_NO_SIGNAL and f["quality"] != S.Q_BAD_FEATURES for f in fw]) & np.isfinite(py).all(axis=1)
    cf = np.array([f["feats"] for f in fw])
    d = np.abs(cf[ok] - py[ok])
    scale = np.maximum(np.abs(py[ok]), 1e-9)
    per = {}
    for i, n in enumerate(S.FEATURE_NAMES):
        per[n] = {"max_abs": float(d[:, i].max()), "max_rel": float((d[:, i] / scale[:, i]).max()), "mean_abs": float(d[:, i].mean())}
    return {"windows": int(ok.sum()), "per_feature": per, "max_abs_overall": float(d.max()), "max_rel_overall": float((d / scale).max()),
            "quality_agreement": float(np.mean([f["quality"] == int(pq[i]) for i, f in enumerate(fw)]))}


def model_parity(art: Artifact, x: np.ndarray, exe: Optional[Path] = None) -> Dict[str, object]:
    """INT32 accumulators must be bit-identical; the reconstruction MSE must agree to float32 rounding."""
    out = run_cli(["M " + " ".join(f"{float(v):.9g}" for v in row) for row in x], exe=exe)
    acc_equal = 0
    mse_rel = []
    for row, line in zip(x, out):
        parts = line.split("|")
        mse_c = float(parts[0].split()[1])
        acc_c = np.array([int(v) for v in parts[2].split()])
        y, accs = art.int8.forward(row[None, :].astype(np.float32), trace=True)
        acc_py = np.concatenate([a[0] for a in accs])
        acc_equal += int(np.array_equal(acc_c, acc_py))
        mse_py = float(art.int8.scores(row[None, :].astype(np.float32))[0])
        mse_rel.append(abs(mse_c - mse_py) / max(mse_py, 1e-12))
    return {"vectors": len(x), "accumulators_bit_identical": acc_equal, "max_rel_mse_diff": float(max(mse_rel)), "median_rel_mse_diff": float(np.median(mse_rel))}


def hash_parity(art: Artifact, exe: Optional[Path] = None) -> Dict[str, object]:
    """Verify the firmware `edge::model_hash()` identity matches Python `compiled_model_hash[:16]`."""
    out = run_cli(["H"], exe=exe)
    parts = out[0].split()
    fw_ver, fw_feat, fw_hash, fw_quant = parts[1], parts[2], parts[3].lower(), parts[4]
    fw_loaded = bool(int(parts[5])) if len(parts) > 5 else None
    py_full = compiled_model_hash(art.int8, art.norm, art.thresholds)
    py_short = py_full[:16]
    return {
        "firmware_model_version": fw_ver,
        "firmware_feature_version": fw_feat,
        "firmware_model_hash": fw_hash,
        "firmware_quantization": fw_quant,
        "firmware_model_loaded": fw_loaded,
        "python_compiled_model_hash": py_full,
        "python_model_hash": py_short,
        "match": fw_hash == py_short and py_full.startswith(fw_hash),
    }


def state_parity(art: Artifact, feats: np.ndarray, quality: np.ndarray, rpm: np.ndarray) -> Dict[str, object]:
    """Same feature stream through the firmware state machine and the Python EdgeScorer: states must be identical."""
    sc = EdgeScorer(art.thresholds)
    py_states, mism = [], 0
    lines = ["X"]
    for f, q, r in zip(feats, quality, rpm):
        fv = np.nan_to_num(f, nan=0.0)
        lines.append("F " + " ".join(f"{float(v):.9g}" for v in fv) + f" {int(q)} {float(r):.6f} 1")
    out = run_cli(lines)[1:]
    for (f, q, r), line in zip(zip(feats, quality, rpm), out):
        fw = _parse_state(line)
        mse = None
        if q == S.Q_OK and r >= S.MIN_RUNNING_RPM:
            mse = float(art.int8.scores(model_inputs(f[None, :], np.array([r]), art.norm))[0])
        res = sc.update(mse, float(r), int(q))
        py_states.append(res.state)
        mism += int(res.state != fw["state"])
    return {"windows": len(out), "state_mismatches": mism, "states_seen": sorted(set(py_states))}


# ------------------------------------------------------------------------------------------------------------------------------------------------
# Raw-waveform parity: identical synthetic WAVEFORMS (not summary features) through the Python reference and the real firmware code.
# ------------------------------------------------------------------------------------------------------------------------------------------------
# Measured worst case over the library below (strict float32 host build) times a safety factor of about 3-4; these are what the test asserts.
FEATURE_TOLERANCE_ABS = {"dbfs": 2e-4, "crest": 1e-3, "zcr": 2.5e-3, "kurtosis": 6e-2, "centroid_hz": 5e-2, "flatness": 5e-4, "entropy": 3e-5, "rolloff_hz": 1e-6}
BAND_TOLERANCE_DB = 4e-2


def waveform_library(seed: int = 2026, n_random: int = 150):
    """(name, class, int32 words) for tones, noise, mixtures, DC, impulses, clipping, silence and extreme words, plus `n_random` randomised windows."""
    from .features import words_from_float
    n, fs = S.WINDOW, S.SAMPLE_RATE_HZ
    t = np.arange(n) / fs
    rng = np.random.default_rng(seed)
    out = []
    for f in (31.25, 47.0, 100.0, 250.0, 440.0, 1000.0, 1234.5, 2500.0, 4000.0, 6000.0, 7800.0):
        for a in (0.001, 0.03, 0.5):
            out.append((f"tone_{f}Hz_a{a}", "tone", words_from_float(a * np.sin(2 * np.pi * f * t + 0.3))))
    for lvl in (1e-4, 1e-3, 1e-2, 1e-1, 0.4):
        out.append((f"white_{lvl}", "noise", words_from_float(np.clip(lvl * rng.standard_normal(n), -1, 0.99999))))
        out.append((f"pink_{lvl}", "noise", words_from_float(np.clip(lvl * np.fft.irfft(np.fft.rfft(rng.standard_normal(n)) / np.sqrt(np.arange(1, n // 2 + 2)), n) * 8, -1, 0.99999))))
    for a in (0.02, 0.2):
        for snr in (3, 20):
            out.append((f"tone+noise_a{a}_snr{snr}", "mixed", words_from_float(a * np.sin(2 * np.pi * 900 * t) + a / snr * rng.standard_normal(n))))
    for dc in (0.01, -0.2):
        out.append((f"tone_dc{dc}", "dc", words_from_float(0.05 * np.sin(2 * np.pi * 700 * t) + dc)))
    out.append(("impulse_train", "impulse", words_from_float(np.where(np.arange(n) % 128 == 0, 0.8, 0.0) + 0.002 * rng.standard_normal(n))))
    out.append(("single_impulse", "impulse", words_from_float(np.where(np.arange(n) == 400, 0.9, 0.0) + 1e-3 * rng.standard_normal(n))))
    out.append(("square_300", "square", words_from_float(0.3 * np.sign(np.sin(2 * np.pi * 300 * t)))))
    out.append(("ramp", "ramp", words_from_float(np.linspace(-0.3, 0.3, n))))
    for amp in (1.01, 1.2, 3.0, 20.0):
        out.append((f"clipped_sine_x{amp}", "clipping", words_from_float(np.clip(amp * np.sin(2 * np.pi * 500 * t), -1, 0.9999999))))
    out.append(("full_scale_square", "clipping", words_from_float(np.sign(np.sin(2 * np.pi * 200 * t)) * 0.9999999)))
    out.append(("one_clipped_sample", "clipping", words_from_float(np.where(np.arange(n) == 10, 0.9999999, 0.02 * np.sin(2 * np.pi * 500 * t)))))
    out.append(("two_clipped_samples", "clipping", words_from_float(np.where(np.isin(np.arange(n), (10, 11)), 0.9999999, 0.02 * np.sin(2 * np.pi * 500 * t)))))
    out.append(("silence", "silence", np.zeros(n, dtype=np.int32)))
    out.append(("constant_dc", "silence", words_from_float(np.full(n, 0.1))))
    out.append(("below_floor_noise", "silence", words_from_float(5e-6 * rng.standard_normal(n))))
    out.append(("just_above_floor", "silence", words_from_float(4e-5 * rng.standard_normal(n))))
    out.append(("min_negative", "extreme", np.full(n, np.int32(-2 ** 31), dtype=np.int32)))
    out.append(("alternating_full_scale", "extreme", np.where(np.arange(n) % 2 == 0, np.int32(2 ** 31 - 256), np.int32(-2 ** 31)).astype(np.int32)))
    out.append(("lsb_noise", "extreme", (rng.integers(-3, 4, n).astype(np.int32) << 8)))
    for i in range(n_random):                                     # randomised: 1-3 tones at random frequency/phase/level plus noise at a random level
        x = np.zeros(n)
        for _ in range(int(rng.integers(1, 4))):
            x += 10 ** rng.uniform(-3.5, -0.5) * np.sin(2 * np.pi * rng.uniform(20, 7900) * t + rng.uniform(0, 6.28))
        x += 10 ** rng.uniform(-5, -1) * rng.standard_normal(n)
        out.append((f"random_{i}", "random", words_from_float(np.clip(x, -1, 0.9999999))))
    return out


def waveform_parity(seed: int = 2026, n_random: int = 150) -> Dict[str, object]:
    """Per-feature worst-case differences (absolute and relative) and quality-code agreement between the Python reference and the firmware code."""
    lib = waveform_library(seed, n_random)
    words = np.stack([w for _, _, w in lib])
    py, pq = extract(words)
    fw = [_parse_state(l) for l in run_cli(["X"] + [window_line(w, 1500.0) for w in words])[1:]]
    worst = {n: {"max_abs": 0.0, "max_rel": 0.0, "at": ""} for n in S.FEATURE_NAMES}
    mism, compared = [], 0
    classes: Dict[str, int] = {}
    for i, f in enumerate(fw):
        classes[lib[i][1]] = classes.get(lib[i][1], 0) + 1
        if f["quality"] != int(pq[i]):
            mism.append((lib[i][0], int(pq[i]), f["quality"]))
        if pq[i] in (S.Q_OK, S.Q_CLIPPED) and np.isfinite(py[i]).all():
            compared += 1
            d = np.abs(f["feats"] - py[i])
            for j, n in enumerate(S.FEATURE_NAMES):
                if d[j] > worst[n]["max_abs"]:
                    worst[n] = {"max_abs": float(d[j]), "max_rel": float(d[j] / max(abs(py[i][j]), 1e-9)), "at": lib[i][0]}
    return {"windows": len(lib), "compared": compared, "classes": classes, "quality_mismatches": mism, "per_feature": worst}


def wrong_length_is_rejected() -> bool:
    """A window that is not exactly 1024 samples must be classified BAD_FEATURES by the firmware (and refused by the Python reference)."""
    out = run_cli(["X", f"W 1500 1 " + " ".join("100" for _ in range(512)), f"W 1500 1 " + " ".join("100" for _ in range(1100))])
    a, b = _parse_state(out[1]), _parse_state(out[2])
    short_rejected = a["state"] == S.ST_UNAVAILABLE and a["quality"] == S.Q_BAD_FEATURES
    long_ok = b["quality"] in (S.Q_OK, S.Q_NO_SIGNAL, S.Q_CLIPPED)                # only the first 1024 words are read; the surplus is ignored, never a crash
    try:
        extract(np.zeros(512, dtype=np.int32))
        py_rejects = False
    except ValueError:
        py_rejects = True
    return bool(short_rejected and long_ok and py_rejects)
