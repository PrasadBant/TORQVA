"""End-to-end Edge AI pipeline: train -> export -> INT8 -> threshold calibration -> frozen evaluation -> artifact + firmware header.

    python -m torqva.edge_ai.pipeline            # full run, writes artifacts/<version>/ and the firmware model header
    python -m torqva.edge_ai.pipeline --ablation # architecture sweep on the design-only dev split (never the frozen test splits)

Every method is judged under ONE operating rule: its alarm threshold is the 99.5th percentile of its own scores on the healthy
validation split, per speed regime. No method gets a hand-tuned threshold, and no threshold is ever derived from a test split.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import platform
import time
from pathlib import Path
from typing import Callable, Dict, List

import numpy as np

from . import dataset as D
from . import model as M
from . import schema as S
from . import sim_source, synth
from .features import extract
from .scoring import EdgeScorer

SOURCES = {
    "synth": dict(version=M.MODEL_VERSION, hidden=(8, 3, 8), train="train", val="val", calib="calib", dev="dev", tests=("test_main", "test_shift"), faults=synth.FAULT_KINDS,
                  nuisance=synth.NUISANCE_KINDS, silent=(), header=True, stage="synthetic_prototype", origin="synthetic",
                  trained_on="synthetic acoustic sessions only", maker=synth.make_session,
                  example_kinds=(("healthy", 0.0), ("imbalance", 0.75), ("bearing", 0.75), ("looseness", 0.75), ("electrical", 0.75))),
    "sim": dict(version="ea-sim-0.1.0", hidden=(96, 24, 96), train="sim_train", val="sim_val", calib="sim_calib", dev="sim_dev", tests=("sim_test",), faults=sim_source.ACOUSTIC_FAULTS,
                nuisance=sim_source.NUISANCE_KINDS, silent=sim_source.SILENT_FAULTS, header=False, stage="simulation_reference", origin="simulation",
                trained_on="simulated acoustic windows derived from MotorSim summaries (compat_24v and bench_12v); host-only Simulation-mode reference",
                maker=sim_source.make_sim_session, example_kinds=(("healthy", 0.0), ("imbalance", 0.75), ("looseness", 0.75), ("overload", 0.75))),
}
ART = D.ARTIFACT_DIR
FW_HEADER = D.ROOT / "firmware" / "lib" / "torqva_core" / "edge_ai" / "edge_model_data.h"
WINDOW_PERIOD_S = 0.53          # nominal firmware cadence: two 64 ms reads plus the 400 ms task delay


# --------------------------------------------------------------------------------------------------------------------------------------
# Baseline detectors (identical inputs and operating rule as the neural model)
# --------------------------------------------------------------------------------------------------------------------------------------
class RegimeMahalanobis:
    """Per speed regime, Ledoit-Wolf shrunk Mahalanobis distance to the healthy training distribution (a strong classical baseline)."""

    def __init__(self):
        self.mu: List[np.ndarray] = []
        self.prec: List[np.ndarray] = []

    def fit(self, x: np.ndarray, rpm: np.ndarray) -> "RegimeMahalanobis":
        from sklearn.covariance import LedoitWolf
        for i in range(S.N_SPEED_BINS):
            m = (rpm >= S.SPEED_BINS_RPM[i]) & (rpm < S.SPEED_BINS_RPM[i + 1])
            lw = LedoitWolf().fit(x[m] if m.sum() > 50 else x)
            self.mu.append(lw.location_)
            self.prec.append(lw.precision_)
        return self

    def score(self, x: np.ndarray, rpm: np.ndarray) -> np.ndarray:
        out = np.full(len(x), np.nan)
        for i in range(S.N_SPEED_BINS):
            m = (rpm >= S.SPEED_BINS_RPM[i]) & (rpm < S.SPEED_BINS_RPM[i + 1])
            d = x[m] - self.mu[i]
            out[m] = np.einsum("ij,jk,ik->i", d, self.prec[i], d) / x.shape[1]
        return out


def _bin_index(rpm: np.ndarray) -> np.ndarray:
    idx = np.digitize(rpm, S.SPEED_BINS_RPM[1:-1])
    return np.clip(idx, 0, S.N_SPEED_BINS - 1)


def calibrate(val_scores: np.ndarray, val_rpm: np.ndarray, q: float = 0.995) -> List[float]:
    return M.speed_thresholds(val_scores, val_rpm, q)


def normalise(scores: np.ndarray, rpm: np.ndarray, thr: List[float]) -> np.ndarray:
    return scores / np.asarray(thr)[_bin_index(rpm)]


# --------------------------------------------------------------------------------------------------------------------------------------
# Metrics
# --------------------------------------------------------------------------------------------------------------------------------------
def _curve(y, s, kind: str, n: int = 60):
    from sklearn.metrics import precision_recall_curve, roc_curve
    if kind == "roc":
        fpr, tpr, _ = roc_curve(y, s)
        g = np.linspace(0, 1, n)
        return {"fpr": g.tolist(), "tpr": np.interp(g, fpr, tpr).tolist()}
    p, r, _ = precision_recall_curve(y, s)
    g = np.linspace(0, 1, n)
    return {"recall": g.tolist(), "precision": np.interp(g, r[::-1], p[::-1]).tolist()}


def window_metrics(y: np.ndarray, norm: np.ndarray) -> dict:
    from sklearn.metrics import average_precision_score, roc_auc_score
    y = y.astype(bool)
    pred = norm >= 1.0
    tp, fp = int((pred & y).sum()), int((pred & ~y).sum())
    fn, tn = int((~pred & y).sum()), int((~pred & ~y).sum())
    prec = tp / (tp + fp) if tp + fp else 0.0
    rec = tp / (tp + fn) if tp + fn else 0.0
    return {"n_windows": int(len(y)), "n_fault": int(y.sum()), "n_healthy": int((~y).sum()), "auroc": float(roc_auc_score(y, norm)),
            "average_precision": float(average_precision_score(y, norm)), "precision": prec, "recall": rec,
            "f1": (2 * prec * rec / (prec + rec)) if prec + rec else 0.0, "specificity": tn / (tn + fp) if tn + fp else 0.0,
            "false_positive_rate": fp / (fp + tn) if fp + tn else 0.0, "false_negative_rate": fn / (fn + tp) if fn + tp else 0.0,
            "confusion": {"tp": tp, "fp": fp, "fn": fn, "tn": tn}}


def persistence_states(norm_seq: np.ndarray, usable_seq: np.ndarray) -> np.ndarray:
    sc = EdgeScorer([1.0] * S.N_SPEED_BINS)
    out = np.zeros(len(norm_seq), dtype=np.int8)
    for i, (v, u) in enumerate(zip(norm_seq, usable_seq)):
        out[i] = sc.update(float(v) if u else None, 1500.0, S.Q_OK if u else S.Q_NO_SIGNAL).state
    return out


def session_metrics(t: D.Table, norm: np.ndarray, usable: np.ndarray, nuisance_kinds=synth.NUISANCE_KINDS) -> dict:
    """Persistence-level behaviour: healthy-session false alarms, nuisance-session false alarms, detection delay after fault onset."""
    res = {"healthy_sessions": 0, "healthy_false_alarm_sessions": 0, "nuisance": {}, "onset": {"sessions": 0, "detected": 0, "delays_windows": [],
           "false_before_onset": 0}}
    for si, kind in enumerate(t.kinds):
        m = t.session == si
        st = persistence_states(norm[m], usable[m])
        on = t.meta[si].get("onset")
        if on is not None:
            r = res["onset"]
            r["sessions"] += 1
            if (st[:on] == S.ST_ANOMALY).any():
                r["false_before_onset"] += 1
            after = np.where(st[on:] == S.ST_ANOMALY)[0]
            if len(after):
                r["detected"] += 1
                r["delays_windows"].append(int(after[0]) + 1)
        elif kind == "healthy":
            res["healthy_sessions"] += 1
            res["healthy_false_alarm_sessions"] += int((st == S.ST_ANOMALY).any())
        elif kind in nuisance_kinds:
            d = res["nuisance"].setdefault(kind, {"sessions": 0, "alarm_sessions": 0, "usable_windows": 0, "windows": 0})
            d["sessions"] += 1
            d["alarm_sessions"] += int((st == S.ST_ANOMALY).any())
            d["usable_windows"] += int(usable[m].sum())
            d["windows"] += int(m.sum())
    d = res["onset"]["delays_windows"]
    res["onset"]["median_delay_windows"] = float(np.median(d)) if d else None
    res["onset"]["median_delay_s"] = float(np.median(d) * WINDOW_PERIOD_S) if d else None
    return res


def evaluate_method(t: D.Table, raw_scores: np.ndarray, thr: List[float], name: str, fault_kinds_=synth.FAULT_KINDS, nuisance_kinds=synth.NUISANCE_KINDS,
                    silent_kinds=()) -> dict:
    usable = t.usable() & np.isfinite(raw_scores)
    norm = np.where(usable, normalise(np.where(np.isfinite(raw_scores), raw_scores, 0.0), t.rpm, thr), np.nan)
    kinds = np.array([t.kinds[i] for i in t.session])
    onset_session = np.array([t.meta[i].get("onset") is not None for i in t.session])
    base = usable & ~onset_session
    healthy = base & (kinds == "healthy")
    fault_kinds = {k: base & (kinds == k) & t.fault for k in fault_kinds_}
    anyfault = np.any(list(fault_kinds.values()), axis=0)
    sel = healthy | anyfault
    out = {"method": name, "overall": window_metrics(t.fault[sel], norm[sel]), "by_fault": {}, "by_severity": {}}
    for k, m in fault_kinds.items():
        s2 = healthy | m
        w = window_metrics(t.fault[s2], norm[s2])
        out["by_fault"][k] = {"auroc": w["auroc"], "recall": w["recall"], "n_fault": w["n_fault"]}
    sev_sets = sorted({float(v) for v in t.severity[anyfault]})
    for sv in sev_sets:
        s2 = healthy | (anyfault & np.isclose(t.severity, sv))
        w = window_metrics(t.fault[s2], norm[s2])
        out["by_severity"][f"{sv:.2f}"] = {"auroc": w["auroc"], "recall": w["recall"], "n_fault": w["n_fault"]}
    out["sessions"] = session_metrics(t, np.nan_to_num(norm, nan=0.0), usable, nuisance_kinds)
    nu = {}
    for k in nuisance_kinds:
        m = (kinds == k) & t.nuisance
        if m.any():
            nu[k] = {"nuisance_windows": int(m.sum()), "scored": int((m & usable).sum()), "abstained": int((m & ~usable).sum()),
                     "window_alarm_rate_among_scored": float((norm[m & usable] >= 1.0).mean()) if (m & usable).any() else None}
    out["nuisance_windows"] = nu
    sil = {}
    for k in silent_kinds:                                         # real simulated faults that do not change the sound: an acoustic detector should stay quiet
        m = (kinds == k) & t.fault & usable & ~onset_session
        if m.any():
            sil[k] = {"windows": int(m.sum()), "alarm_rate": float((norm[m] >= 1.0).mean())}
    out["acoustically_silent_faults"] = sil
    out["_norm"] = norm
    out["_sel"] = sel
    return out


# --------------------------------------------------------------------------------------------------------------------------------------
# Pipeline
# --------------------------------------------------------------------------------------------------------------------------------------
def _hash_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _fixed_threshold_scores(t: D.Table, ref: D.Table) -> np.ndarray:
    """Conventional fixed limits on overall level and crest factor (global, not speed aware), scaled so 1.0 = the healthy 99.5th percentile."""
    u = ref.usable()
    d0 = np.quantile(ref.feats[u, 0], 0.5), np.quantile(ref.feats[u, 0], 0.995)
    c0 = np.quantile(ref.feats[u, 1], 0.5), np.quantile(ref.feats[u, 1], 0.995)
    return np.maximum((t.feats[:, 0] - d0[0]) / (d0[1] - d0[0]), (t.feats[:, 1] - c0[0]) / (c0[1] - c0[0]))


def run(version: str = None, write: bool = True, seed: int = 7, source: str = "synth") -> dict:
    cfg = SOURCES[source]
    version = version or cfg["version"]
    FK, NK, SK = cfg["faults"], cfg["nuisance"], cfg["silent"]
    M.HIDDEN = cfg["hidden"]                                     # architecture chosen per source on its design-only dev split
    M.DIMS = (S.MODEL_INPUTS,) + M.HIDDEN + (S.N_FEATURES,)
    t_all = time.time()
    D.assert_no_leakage()
    tr, va, ca, de = (D.build_table(cfg[k]) for k in ("train", "val", "calib", "dev"))
    tests = [(n, D.build_table(n)) for n in cfg["tests"]]
    norm = D.fit_normalizer(tr)
    model, info = M.train(tr, va, norm, seed=seed)

    out_dir = ART / version
    out_dir.mkdir(parents=True, exist_ok=True)
    onnx_info = M.export_onnx(model, out_dir / "model_fp32.onnx")
    xcal = M.model_inputs(ca.feats[ca.usable()], ca.rpm[ca.usable()], norm)
    int8 = M.quantize(M.onnx_layers(out_dir / "model_fp32.onnx"), xcal)
    ort_x = M.ort_int8_crosscheck(out_dir / "model_fp32.onnx", out_dir / "model_int8_ort.onnx", xcal)

    def model_scores(tb: D.Table, fn: Callable[[np.ndarray], np.ndarray]) -> np.ndarray:
        s = np.full(len(tb), np.nan)
        u = tb.usable()
        s[u] = fn(M.model_inputs(tb.feats[u], tb.rpm[u], norm))
        return s

    fp_fn = lambda x: M.fp32_scores(model, x)
    q_fn = lambda x: int8.scores(x)
    th_fp = calibrate(fp_fn(M.model_inputs(va.feats[va.usable()], va.rpm[va.usable()], norm)), va.rpm[va.usable()])
    th_q = calibrate(q_fn(M.model_inputs(va.feats[va.usable()], va.rpm[va.usable()], norm)), va.rpm[va.usable()])

    # --- baselines, fitted on the healthy TRAINING split only ---
    mtr = tr.usable()
    ztr = lambda tb: np.clip((tb.feats - norm.mean) / norm.std, -S.INPUT_CLIP, S.INPUT_CLIP)
    stat_ac = RegimeMahalanobis().fit(ztr(tr)[mtr], tr.rpm[mtr])
    run_tr = tr.rpm >= S.MIN_RUNNING_RPM
    vib_mu, vib_sd = tr.vib[run_tr].mean(0), tr.vib[run_tr].std(0) + 1e-9
    zv = lambda tb: (tb.vib - vib_mu) / vib_sd
    stat_vib = RegimeMahalanobis().fit(zv(tr)[run_tr], tr.rpm[run_tr])
    stat_lvl = RegimeMahalanobis().fit(tr.feats[mtr][:, :2], tr.rpm[mtr])        # speed-aware conventional level + crest-factor limits
    ctx_tr = np.concatenate([tr.elec, tr.temp], axis=1)
    ctx_mu, ctx_sd = ctx_tr[run_tr].mean(0), ctx_tr[run_tr].std(0) + 1e-9
    zc = lambda tb: (np.concatenate([tb.elec, tb.temp], axis=1) - ctx_mu) / ctx_sd
    stat_ctx = RegimeMahalanobis().fit(zc(tr)[run_tr], tr.rpm[run_tr])

    def raw_methods(tb: D.Table) -> Dict[str, np.ndarray]:
        z = np.where(np.isfinite(ztr(tb)), ztr(tb), 0.0)
        sa = np.where(tb.usable(), stat_ac.score(z, tb.rpm), np.nan)
        sv = stat_vib.score(zv(tb), tb.rpm)
        sc = stat_ctx.score(zc(tb), tb.rpm)
        lv = np.full(len(tb), np.nan)
        lv[tb.usable()] = stat_lvl.score(tb.feats[:, :2], tb.rpm)[tb.usable()]
        return {"fixed_threshold": _fixed_threshold_scores(tb, va), "regime_level_crest": lv, "statistical_acoustic": sa, "vibration_statistical": sv,
                "context_electrical_thermal": sc, "neural_fp32": model_scores(tb, fp_fn), "neural_int8": model_scores(tb, q_fn)}

    methods_val = raw_methods(va)
    thr: Dict[str, List[float]] = {k: calibrate(v[va.usable()], va.rpm[va.usable()]) for k, v in methods_val.items()}
    thr["neural_fp32"], thr["neural_int8"] = th_fp, th_q

    # Fusion is built from the already-normalised member scores and re-calibrated on healthy validation like every other method.
    def fused_methods(tb: D.Table, raw: Dict[str, np.ndarray]) -> Dict[str, np.ndarray]:
        n = {k: normalise(np.nan_to_num(raw[k], nan=0.0), tb.rpm, thr[k]) for k in ("neural_int8", "vibration_statistical", "context_electrical_thermal")}
        return {"fusion_acoustic_vibration": np.maximum(n["neural_int8"], n["vibration_statistical"]),
                "fusion_multisensor": np.maximum.reduce([n["neural_int8"], n["vibration_statistical"], n["context_electrical_thermal"]])}
    fv = fused_methods(va, methods_val)
    for k, v in fv.items():
        thr[k] = calibrate(v[va.usable()], va.rpm[va.usable()])

    report: Dict[str, dict] = {"splits": {}}
    for name, tb in tests:
        raw = raw_methods(tb)
        raw.update(fused_methods(tb, raw))
        for k in ("fusion_acoustic_vibration", "fusion_multisensor"):
            raw[k] = np.where(tb.usable(), raw[k], np.nan)
        res = {}
        for k, v in raw.items():
            r = evaluate_method(tb, v, thr[k], k, FK, NK, SK)
            if k in ("neural_int8", "statistical_acoustic", "fixed_threshold", "regime_level_crest", "vibration_statistical", "fusion_multisensor"):
                sel = r["_sel"]
                y = tb.fault[sel]
                r["roc"] = _curve(y, r["_norm"][sel], "roc")
                r["pr"] = _curve(y, r["_norm"][sel], "pr")
            res[k] = {a: b for a, b in r.items() if not a.startswith("_")}
            res[k]["_norm_keep"] = None
            res[k].pop("_norm_keep")
        # FP32 vs INT8 agreement on the same windows
        from scipy.stats import spearmanr
        rf = evaluate_method(tb, raw["neural_fp32"], thr["neural_fp32"], "neural_fp32", FK, NK, SK)
        rq = evaluate_method(tb, raw["neural_int8"], thr["neural_int8"], "neural_int8", FK, NK, SK)
        both = np.isfinite(rf["_norm"]) & np.isfinite(rq["_norm"])
        a, b = rf["_norm"][both], rq["_norm"][both]
        quant = {"windows": int(both.sum()), "spearman_rank_correlation": float(spearmanr(a, b)[0]), "mean_abs_norm_score_diff": float(np.abs(a - b).mean()),
                 "median_relative_score_diff": float(np.median(np.abs(a - b) / np.maximum(a, 1e-9))),
                 "decision_agreement": float(((a >= 1.0) == (b >= 1.0)).mean()), "auroc_fp32": res["neural_fp32"]["overall"]["auroc"],
                 "auroc_int8": res["neural_int8"]["overall"]["auroc"], "f1_fp32": res["neural_fp32"]["overall"]["f1"], "f1_int8": res["neural_int8"]["overall"]["f1"],
                 "precision_fp32": res["neural_fp32"]["overall"]["precision"], "precision_int8": res["neural_int8"]["overall"]["precision"],
                 "recall_fp32": res["neural_fp32"]["overall"]["recall"], "recall_int8": res["neural_int8"]["overall"]["recall"],
                 "false_positive_rate_fp32": res["neural_fp32"]["overall"]["false_positive_rate"], "false_positive_rate_int8": res["neural_int8"]["overall"]["false_positive_rate"]}
        report["splits"][name] = {"methods": res, "quantization": quant, "sessions": len(tb.kinds), "windows": len(tb), "origin": cfg["origin"],
                                  "frozen_spec_sha256": D.spec_hash(name), "words_sha256": tb.words_hash}

    # Host timing (CPU numpy, labelled host_python; NOT ESP32 timing)
    rngw = np.random.default_rng(1)
    s = cfg["maker"](5, "healthy", n_windows=200)
    t0 = time.perf_counter(); f, q = extract(s.words); t_feat = (time.perf_counter() - t0) / 200 * 1e3
    xx = M.model_inputs(f, s.rpm, norm)
    t0 = time.perf_counter(); int8.scores(xx); t_int8 = (time.perf_counter() - t0) / 200 * 1e3
    t0 = time.perf_counter(); fp_fn(xx); t_fp = (time.perf_counter() - t0) / 200 * 1e3

    # Example spectra for the UI signature comparison (synthetic, labelled)
    examples = {}
    for kind, sev in cfg["example_kinds"]:
        ex = cfg["maker"](777, kind, sev, n_windows=4)
        ff, _ = extract(ex.words[1:2])
        sp = np.abs(np.fft.rfft(((ex.words[1] >> 8) / S.FULL_SCALE) * np.hanning(S.WINDOW))) ** 2
        examples[kind] = {"rpm": float(ex.rpm[1]), "band_db": ff[0, 8:].round(2).tolist(),
                          "spectrum_db": (10 * np.log10(sp[:512] / (np.hanning(S.WINDOW).sum() ** 2) + 1e-12)).round(1).tolist(), "features": ff[0].round(3).tolist()}
    healthy_sig = {}
    m = tr.usable()
    for i in range(S.N_SPEED_BINS):
        mm = m & (tr.rpm >= S.SPEED_BINS_RPM[i]) & (tr.rpm < S.SPEED_BINS_RPM[i + 1])
        healthy_sig[str(i)] = {"rpm_range": [S.SPEED_BINS_RPM[i], S.SPEED_BINS_RPM[i + 1]], "band_db_mean": tr.feats[mm, 8:].mean(0).round(2).tolist(),
                               "band_db_std": tr.feats[mm, 8:].std(0).round(2).tolist(), "windows": int(mm.sum())}

    meta = {
        "version": version, "feature_version": S.FEATURE_VERSION, "schema_fingerprint": S.schema_fingerprint(), "stage": cfg["stage"], "source": source,
        "status": {"trained_on": cfg["trained_on"], "physically_calibrated": False, "physically_deployed": False,
                   "firmware_integrated": bool(cfg["header"]), "validated": f"{cfg['origin']}_independent_evaluation_only"},
        "architecture": {"type": "speed-conditioned dense autoencoder", "dims": list(M.DIMS), "parameters": info["param_count"],
                         "fp32_bytes": info["param_count"] * 4, "int8_artifact_bytes": int8.nbytes(), "operators": onnx_info["operators"]},
        "training": {k: v for k, v in info.items() if k != "curve"}, "training_curve": info["curve"][::max(1, len(info["curve"]) // 80)],
        "normalizer": norm.to_json(), "thresholds": {"int8": th_q, "fp32": th_fp, "quantile": 0.995, "regimes_rpm": list(S.SPEED_BINS_RPM)},
        "scoring": {"persist_enter": S.PERSIST_ENTER, "persist_exit": S.PERSIST_EXIT, "exit_level": S.EXIT_LEVEL, "min_running_rpm": S.MIN_RUNNING_RPM},
        "onnx": onnx_info, "ort_int8_crosscheck": ort_x,
        "dataset": {"manifest": D.freeze_manifest(), "provenance": D._provenance(cfg["train"])},
        "host_timing_ms_per_window": {"feature_extraction": round(t_feat, 4), "int8_inference": round(t_int8, 4), "fp32_inference": round(t_fp, 4),
                                       "source": "host_python (numpy on the development laptop). NOT ESP32-S3 timing"},
        "integrity_notes": [
            "test_main was inspected once in an early exploratory run (an earlier 12-band, 24-8-24 prototype) before the design-only dev split existed.",
            "All feature-layout and architecture choices afterwards used the dev split only; test_shift was first scored in the final run.",
            "The neural model trains on healthy sessions only; fault sessions exist only in dev/test data and were never used to fit any method.",
            "Every method's alarm threshold is the 99.5th percentile of its own healthy validation scores per speed regime."],
        "examples": examples, "healthy_signature": healthy_sig,
        "environment": {"python": platform.python_version(), "numpy": np.__version__, "platform": platform.platform()},
        "wall_seconds": round(time.time() - t_all, 1),
    }
    report["meta"] = meta
    if write:
        np.savez(out_dir / "int8_model.npz", **{f"{k}{i}": getattr(l, k) for i, l in enumerate(int8.layers) for k in ("w", "b", "m")},
                 scales=np.array([[l.s_in, l.s_out] for l in int8.layers]))
        comp_hash = M.compiled_model_hash(int8, norm, th_q)
        meta["artifacts"] = {
            "model_fp32.onnx": _hash_file(out_dir / "model_fp32.onnx"),
            "int8_model.npz": _hash_file(out_dir / "int8_model.npz"),
            "compiled_model_hash": comp_hash,
            "model_hash": comp_hash[:16],
        }
        if cfg["header"]:                                           # only the physical-style reference is ever compiled into firmware
            FW_HEADER.parent.mkdir(parents=True, exist_ok=True)
            with open(FW_HEADER, "w", encoding="utf-8", newline="\n") as fh:                  # LF on every platform, so the registered checksum is portable
                fh.write(M.header_text(int8, norm, th_q, version))
            meta["artifacts"].update({"edge_model_data.h": _hash_file(FW_HEADER), "firmware_header_path": str(FW_HEADER.relative_to(D.ROOT)).replace("\\", "/")})
        (out_dir / "metadata.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
        (out_dir / "evaluation.json").write_text(json.dumps(report["splits"], indent=1), encoding="utf-8")
        (ART / "dataset_manifest.json").write_text(json.dumps(D.freeze_manifest(), indent=1), encoding="utf-8")
    return report


def ablation(source: str = "synth") -> List[dict]:
    """Architecture sweep scored on the design-only `dev` split (healthy + faults). Not a reported result."""
    from sklearn.metrics import roc_auc_score
    cfg = SOURCES[source]
    tr, va, de = (D.build_table(cfg[k]) for k in ("train", "val", "dev"))
    norm = D.fit_normalizer(tr)
    rows = []
    for hidden in ((4, 2, 4), (8, 2, 8), (8, 3, 8), (12, 3, 12), (12, 4, 12), (16, 6, 16), (24, 8, 24), (32, 10, 32), (48, 12, 48), (64, 16, 64), (96, 24, 96)):
        M.HIDDEN = hidden
        M.DIMS = (S.MODEL_INPUTS,) + hidden + (S.N_FEATURES,)
        m, info = M.train(tr, va, norm)
        u = de.usable()
        s = M.fp32_scores(m, M.model_inputs(de.feats[u], de.rpm[u], norm))
        kinds = np.array([de.kinds[i] for i in de.session[u]])
        sel = (kinds == "healthy") | np.isin(kinds, cfg["faults"])                   # acoustically silent faults are not part of the acoustic target
        rows.append({"hidden": list(hidden), "params": info["param_count"], "dev_auroc": round(float(roc_auc_score(de.fault[u][sel], s[sel])), 4)})
        print(rows[-1])
    return rows


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--ablation", action="store_true")
    ap.add_argument("--no-write", action="store_true")
    ap.add_argument("--source", choices=sorted(SOURCES), default="synth")
    a = ap.parse_args()
    if a.ablation:
        ablation(a.source)
    else:
        r = run(write=not a.no_write, source=a.source)
        for sp, v in r["splits"].items():
            print(sp, {k: round(m["overall"]["auroc"], 3) for k, m in v["methods"].items()})
