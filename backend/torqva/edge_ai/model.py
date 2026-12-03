"""Compact speed-conditioned acoustic autoencoder: training, ONNX export, INT8 conversion and the bit-exact integer reference.

Pipeline: PyTorch checkpoint -> FP32 ONNX (validated against onnxruntime) -> TORQVA INT8 conversion -> C header for the ESP32-S3 runtime.

The embedded runtime (firmware/lib/torqva_core/edge_ai/edge_model.cpp) executes exactly two operators, a fully connected layer with INT8
weights / INT32 accumulation and ReLU. The converter below reads the ONNX Gemm initialisers and calibrates activation scales on the
dedicated calibration split. `Int8Model.forward` is the integer-exact reference: the C++ runtime must reproduce its int32 accumulators and
INT8 activations bit for bit (tests/parity), and its float outputs to float32 rounding.

onnxruntime's own static INT8 quantisation of the same ONNX graph is produced as an independent cross-check only; it is not what runs
on the board (ORT quantised operators are not available in the embedded runtime).
"""
from __future__ import annotations

import hashlib
import io
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np

from . import schema as S
from .dataset import Normalizer, Table

HIDDEN = (8, 3, 8)       # chosen on the design-only dev split (see reports); wider autoencoders reconstructed anomalies too well
DIMS = (S.MODEL_INPUTS,) + HIDDEN + (S.N_FEATURES,)
MODEL_VERSION = "ea-0.1.0"
INPUT_SCALE = S.INPUT_CLIP / 127.0


# --------------------------------------------------------------------------------------------------------------------------------------
# PyTorch model and training
# --------------------------------------------------------------------------------------------------------------------------------------
def _torch():
    import torch
    return torch


def build_module():
    torch = _torch()
    nn = torch.nn
    layers = []
    for i in range(len(DIMS) - 1):
        layers.append(nn.Linear(DIMS[i], DIMS[i + 1]))
        if i < len(DIMS) - 2:
            layers.append(nn.ReLU())
    return nn.Sequential(*layers)


def param_count(m) -> int:
    return int(sum(p.numel() for p in m.parameters()))


def model_inputs(feats: np.ndarray, rpm: np.ndarray, norm: Normalizer) -> np.ndarray:
    z = np.clip((feats - norm.mean) / norm.std, -S.INPUT_CLIP, S.INPUT_CLIP)
    r = np.clip((rpm - norm.rpm_mean) / norm.rpm_std, -S.INPUT_CLIP, S.INPUT_CLIP)
    return np.concatenate([z, r[:, None]], axis=1).astype(np.float32)


def train(train_t: Table, val_t: Table, norm: Normalizer, seed: int = 7, epochs: int = 400, patience: int = 25, lr: float = 3.0e-3,
          batch: int = 256, noise: float = 0.05, hidden_note: str = "") -> Tuple[object, dict]:
    """Healthy-only training. Early stopping on the healthy validation split. Deterministic for a given seed on CPU."""
    torch = _torch()
    torch.manual_seed(seed)
    np.random.seed(seed)
    torch.use_deterministic_algorithms(True)
    mt, mv = train_t.usable(), val_t.usable()
    xt = torch.from_numpy(model_inputs(train_t.feats[mt], train_t.rpm[mt], norm))
    xv = torch.from_numpy(model_inputs(val_t.feats[mv], val_t.rpm[mv], norm))
    model = build_module()
    opt = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=1.0e-4)
    sched = torch.optim.lr_scheduler.ReduceLROnPlateau(opt, factor=0.5, patience=8, min_lr=1.0e-5)
    g = torch.Generator().manual_seed(seed)
    best, best_state, bad, hist = float("inf"), None, 0, []
    n = xt.shape[0]
    t0 = time.time()
    for ep in range(epochs):
        model.train()
        perm = torch.randperm(n, generator=g)
        tot = 0.0
        for i in range(0, n, batch):
            idx = perm[i:i + batch]
            x = xt[idx]
            xin = x + noise * torch.randn(x.shape, generator=g)
            xin[:, -1] = x[:, -1]                                              # the speed context is not corrupted
            loss = torch.mean((model(xin) - x[:, :S.N_FEATURES]) ** 2)
            opt.zero_grad()
            loss.backward()
            opt.step()
            tot += float(loss) * len(idx)
        model.eval()
        with torch.no_grad():
            vloss = float(torch.mean((model(xv) - xv[:, :S.N_FEATURES]) ** 2))
        sched.step(vloss)
        hist.append({"epoch": ep + 1, "train_loss": tot / n, "val_loss": vloss, "lr": opt.param_groups[0]["lr"]})
        if vloss < best - 1.0e-6:
            best, bad = vloss, 0
            best_state = {k: v.clone() for k, v in model.state_dict().items()}
        else:
            bad += 1
            if bad >= patience:
                break
    model.load_state_dict(best_state)
    model.eval()
    info = {"seed": seed, "epochs_run": len(hist), "best_val_loss": best, "train_windows": int(n), "val_windows": int(xv.shape[0]), "lr": lr,
            "batch": batch, "denoise_sigma": noise, "early_stopping_patience": patience, "wall_seconds": round(time.time() - t0, 1),
            "curve": hist, "param_count": param_count(model), "architecture": list(DIMS), "note": hidden_note,
            "torch": torch.__version__, "deterministic": True}
    return model, info


def fp32_scores(model, x: np.ndarray) -> np.ndarray:
    """Reconstruction MSE per window in standardised space (x: model inputs, float32)."""
    torch = _torch()
    with torch.no_grad():
        xt = torch.from_numpy(x)
        return torch.mean((model(xt) - xt[:, :S.N_FEATURES]) ** 2, dim=1).numpy().astype(np.float64)


# --------------------------------------------------------------------------------------------------------------------------------------
# ONNX
# --------------------------------------------------------------------------------------------------------------------------------------
def export_onnx(model, path: Path) -> dict:
    torch = _torch()
    import onnx
    import onnxruntime as ort
    path.parent.mkdir(parents=True, exist_ok=True)
    dummy = torch.zeros(1, S.MODEL_INPUTS)
    torch.onnx.export(model, dummy, str(path), input_names=["features"], output_names=["reconstruction"], opset_version=13,
                      dynamic_axes={"features": {0: "batch"}, "reconstruction": {0: "batch"}}, dynamo=False)
    onnx.checker.check_model(onnx.load(str(path)))
    sess = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
    rng = np.random.default_rng(0)
    x = rng.normal(0, 1.5, (512, S.MODEL_INPUTS)).astype(np.float32)
    with torch.no_grad():
        ref = model(torch.from_numpy(x)).numpy()
    out = sess.run(None, {"features": x})[0]
    ops = sorted({n.op_type for n in onnx.load(str(path)).graph.node})
    return {"path": str(path.name), "bytes": path.stat().st_size, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "operators": ops,
            "max_abs_diff_vs_torch": float(np.abs(ref - out).max()), "opset": 13}


def onnx_layers(path: Path) -> List[Tuple[np.ndarray, np.ndarray]]:
    """(weight [out, in], bias [out]) of each Gemm, in graph order. Rejects any graph that is not Gemm / Relu only."""
    import onnx
    from onnx import numpy_helper
    g = onnx.load(str(path)).graph
    init = {i.name: numpy_helper.to_array(i) for i in g.initializer}
    layers = []
    for n in g.node:
        if n.op_type == "Gemm":
            w, b = init[n.input[1]], init[n.input[2]]
            trans_b = next((a.i for a in n.attribute if a.name == "transB"), 0)
            layers.append((w if trans_b else w.T, b))
        elif n.op_type != "Relu":
            raise ValueError(f"operator {n.op_type} is not supported by the embedded runtime")
    return layers


def ort_int8_crosscheck(fp32_path: Path, int8_path: Path, calib_x: np.ndarray) -> dict:
    """onnxruntime static INT8 (QDQ) of the same graph: an independent cross-check, not the embedded artifact."""
    try:
        from onnxruntime.quantization import CalibrationDataReader, QuantFormat, QuantType, quantize_static

        class _Reader(CalibrationDataReader):
            def __init__(self, x):
                self.it = iter([{"features": x[i:i + 1]} for i in range(0, min(len(x), 500))])

            def get_next(self):
                return next(self.it, None)

        quantize_static(str(fp32_path), str(int8_path), _Reader(calib_x), quant_format=QuantFormat.QDQ, activation_type=QuantType.QInt8,
                        weight_type=QuantType.QInt8, per_channel=True)
        return {"ok": True, "path": int8_path.name, "bytes": int8_path.stat().st_size}
    except Exception as e:      # reported, never hidden
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


def ort_scores(path: Path, x: np.ndarray) -> np.ndarray:
    import onnxruntime as ort
    sess = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
    y = sess.run(None, {"features": x.astype(np.float32)})[0]
    return np.mean((y - x[:, :S.N_FEATURES]) ** 2, axis=1).astype(np.float64)


# --------------------------------------------------------------------------------------------------------------------------------------
# INT8 conversion and bit-exact integer reference
# --------------------------------------------------------------------------------------------------------------------------------------
@dataclass
class Int8Layer:
    w: np.ndarray       # (out, in) int8
    b: np.ndarray       # (out,) int32, scaled by s_in * s_w[c]
    m: np.ndarray       # (out,) float32: s_in*s_w[c]/s_out for hidden layers; s_in*s_w[c] (dequantisation) for the last layer
    s_in: float
    s_out: float        # 0.0 for the last layer (float output)


class Int8Model:
    def __init__(self, layers: List[Int8Layer]):
        self.layers = layers

    @staticmethod
    def quantize_input(x: np.ndarray) -> np.ndarray:
        return np.clip(np.rint(x.astype(np.float32) / np.float32(INPUT_SCALE)), -127, 127).astype(np.int8)

    def forward(self, x: np.ndarray, trace: bool = False):
        """x: float32 (B, 21) standardised inputs. Returns float32 reconstruction (B, 20) [and per-layer int32 accumulators]."""
        a = self.quantize_input(x).astype(np.int32)
        accs = []
        for i, ly in enumerate(self.layers):
            acc = a @ ly.w.astype(np.int32).T + ly.b[None, :]
            accs.append(acc)
            if i < len(self.layers) - 1:
                q = np.rint(np.maximum(acc, 0).astype(np.float32) * ly.m[None, :])
                a = np.clip(q, 0, 127).astype(np.int32)
            else:
                y = acc.astype(np.float32) * ly.m[None, :]
        return (y, accs) if trace else y

    def scores(self, x: np.ndarray) -> np.ndarray:
        y = self.forward(x)
        d = (y.astype(np.float32) - x[:, :S.N_FEATURES].astype(np.float32)) ** 2
        return d.mean(axis=1, dtype=np.float32).astype(np.float64)

    def nbytes(self) -> int:
        return int(sum(l.w.size + 4 * l.b.size + 4 * l.m.size for l in self.layers))


def quantize(fp32_layers: List[Tuple[np.ndarray, np.ndarray]], calib_x: np.ndarray, percentile: float = 99.99) -> Int8Model:
    """Per-output-channel symmetric INT8 weights; activation scales from the calibration split (percentile of |activation|)."""
    a = calib_x.astype(np.float64)
    s_in = INPUT_SCALE
    out: List[Int8Layer] = []
    for i, (w, b) in enumerate(fp32_layers):
        w = w.astype(np.float64)
        sw = np.maximum(np.abs(w).max(axis=1), 1.0e-12) / 127.0
        wq = np.clip(np.rint(w / sw[:, None]), -127, 127).astype(np.int8)
        bq = np.rint(b.astype(np.float64) / (s_in * sw)).astype(np.int64)
        bq = np.clip(bq, -(2 ** 31), 2 ** 31 - 1).astype(np.int32)
        z = a @ w.T + b
        last = i == len(fp32_layers) - 1
        if not last:
            act = np.maximum(z, 0.0)
            s_out = max(float(np.percentile(act, percentile)), 1.0e-6) / 127.0
            out.append(Int8Layer(wq, bq, (s_in * sw / s_out).astype(np.float32), s_in, s_out))
            a, s_in = act, s_out
        else:
            out.append(Int8Layer(wq, bq, (s_in * sw).astype(np.float32), s_in, 0.0))
    return Int8Model(out)


# --------------------------------------------------------------------------------------------------------------------------------------
# Thresholds, artifact writing
# --------------------------------------------------------------------------------------------------------------------------------------
def speed_thresholds(scores: np.ndarray, rpm: np.ndarray, quantile: float = 0.995, min_count: int = 200) -> List[float]:
    """Per speed-regime threshold: a high quantile of the HEALTHY validation scores in that regime (global fallback for sparse regimes)."""
    glob = float(np.quantile(scores, quantile))
    th = []
    for i in range(S.N_SPEED_BINS):
        m = (rpm >= S.SPEED_BINS_RPM[i]) & (rpm < S.SPEED_BINS_RPM[i + 1])
        th.append(float(np.quantile(scores[m], quantile)) if m.sum() >= min_count else glob)
    return th


def header_text(model: Int8Model, norm: Normalizer, thresholds: List[float], version: str = MODEL_VERSION) -> str:
    def arr(a, ctype, name, fmt=None):
        flat = np.asarray(a).reshape(-1)
        body = ", ".join((fmt % v) if fmt else str(int(v)) for v in flat)
        return f"static const {ctype} {name}[{flat.size}] = {{{body}}};\n"
    o = ["// GENERATED by backend/torqva/edge_ai/model.py: do not edit. INT8 acoustic autoencoder for the TORQVA Edge Neural AI module.\n",
         "// SYNTHETIC-DATA PROTOTYPE: trained on synthetic acoustic sessions only; not calibrated on the physical motor.\n",
         "#pragma once\n#include <stdint.h>\n\nnamespace torqva_edge { namespace model {\n\n",
         f'static const char kVersion[] = "{version}";\n', f'static const char kFeatureVersion[] = "{S.FEATURE_VERSION}";\n',
         f"static const uint8_t kLayers = {len(model.layers)};\n", "static const uint8_t kDims[%d] = {%s};\n" % (len(DIMS), ", ".join(map(str, DIMS))),
         "static const float kInputScale = %.9ef;\n" % INPUT_SCALE]
    for i, ly in enumerate(model.layers):
        o.append(arr(ly.w, "int8_t", f"kW{i}"))
        o.append(arr(ly.b, "int32_t", f"kB{i}"))
        o.append(arr(ly.m, "float", f"kM{i}", "%.9ef"))
    o.append(arr(norm.mean, "float", "kMean", "%.9ef"))
    o.append(arr(norm.std, "float", "kStd", "%.9ef"))
    o.append("static const float kRpmMean = %.9ef;\nstatic const float kRpmStd = %.9ef;\n" % (norm.rpm_mean, norm.rpm_std))
    o.append(arr(thresholds, "float", "kThreshold", "%.9ef"))
    o.append("\n}}  // namespace torqva_edge::model\n")
    return "".join(o)


def array_checksum(arrs) -> str:
    h = hashlib.sha256()
    for a in arrs:
        h.update(np.ascontiguousarray(a).tobytes())
    return h.hexdigest()


def _f32_header(values) -> bytes:
    """Match firmware `%.9e` float32 formatting used in `edge_model_data.h`."""
    arr = np.asarray(values, dtype=np.float64).reshape(-1)
    return np.array([float(f"{float(v):.9e}") for v in arr], dtype="<f4").tobytes()


def compiled_model_hash(
    model: Int8Model,
    norm: Normalizer,
    thresholds: List[float],
    input_scale: float = INPUT_SCALE,
) -> str:
    """Bit-for-bit compiled parameter SHA-256 matching firmware `edge::model_hash()` (first 16 hex chars)."""
    dims = [int(model.layers[0].w.shape[1])] + [int(ly.w.shape[0]) for ly in model.layers]
    h = hashlib.sha256()
    h.update(np.asarray(dims, dtype=np.uint8).tobytes())
    h.update(_f32_header([input_scale]))
    for ly in model.layers:
        h.update(np.ascontiguousarray(ly.w, dtype=np.int8).reshape(-1).tobytes())
        h.update(np.ascontiguousarray(ly.b, dtype="<i4").reshape(-1).tobytes())
        h.update(_f32_header(ly.m))
    h.update(_f32_header(norm.mean))
    h.update(_f32_header(norm.std))
    h.update(_f32_header([norm.rpm_mean, norm.rpm_std]))
    h.update(_f32_header(thresholds))
    return h.hexdigest()


def model_hash(
    model: Int8Model,
    norm: Normalizer,
    thresholds: List[float],
    input_scale: float = INPUT_SCALE,
) -> str:
    """Short 16-hex compiled model identifier reported by firmware `edge::model_hash()`."""
    return compiled_model_hash(model, norm, thresholds, input_scale=input_scale)[:16]

