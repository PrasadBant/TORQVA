"""Fresh independent evaluation of the REGISTERED model on `test_fresh` (protocol frozen in fresh_protocol.py / artifacts/fresh_eval_protocol.json).

    python -m torqva.edge_ai.fresh_eval        # writes artifacts/ea-0.1.0/fresh_evaluation.json

No model is trained, tuned or re-thresholded here. The neural model is loaded exactly as registered (INT8 parameters; FP32 from the stored ONNX). The classical baselines are
refitted with the SAME code and inputs as the original evaluation (healthy training split only) and thresholds come from the original healthy validation split. `self_check()`
proves the machinery by reproducing the stored test_main results before test_fresh is scored.
"""
from __future__ import annotations

import json
import time
from typing import Any, Dict, List

import numpy as np

from . import dataset as D
from . import fresh_protocol as FP
from . import model as M
from . import pipeline as PL
from . import registry as R
from . import schema as S
from . import synth
from .pipeline import RegimeMahalanobis, calibrate, evaluate_method, normalise, persistence_states, window_metrics

METHODS = ("fixed_threshold", "regime_level_crest", "statistical_acoustic", "vibration_statistical", "context_electrical_thermal", "neural_fp32", "neural_int8",
           "fusion_acoustic_vibration", "fusion_multisensor")


class Scorer:
    """Everything needed to score any table with every method, built once from the original healthy train / validation splits."""

    def __init__(self, version: str = "ea-0.1.0"):
        self.art = R.load(version)
        self.norm = self.art.norm
        tr, va = D.build_table("train"), D.build_table("val")
        self.va = va
        ztr = lambda tb: np.clip((tb.feats - self.norm.mean) / self.norm.std, -S.INPUT_CLIP, S.INPUT_CLIP)
        self.z = ztr
        mtr = tr.usable()
        self.stat_ac = RegimeMahalanobis().fit(ztr(tr)[mtr], tr.rpm[mtr])
        self.stat_lvl = RegimeMahalanobis().fit(tr.feats[mtr][:, :2], tr.rpm[mtr])
        run_tr = tr.rpm >= S.MIN_RUNNING_RPM
        self.vib_mu, self.vib_sd = tr.vib[run_tr].mean(0), tr.vib[run_tr].std(0) + 1e-9
        self.stat_vib = RegimeMahalanobis().fit(((tr.vib - self.vib_mu) / self.vib_sd)[run_tr], tr.rpm[run_tr])
        ctx = np.concatenate([tr.elec, tr.temp], axis=1)
        self.ctx_mu, self.ctx_sd = ctx[run_tr].mean(0), ctx[run_tr].std(0) + 1e-9
        self.stat_ctx = RegimeMahalanobis().fit(((ctx - self.ctx_mu) / self.ctx_sd)[run_tr], tr.rpm[run_tr])
        self.onnx = self.art.path / "model_fp32.onnx"
        self.ref = va                                                       # the healthy validation split calibrates every method
        raw = self.raw(va)
        self.thr = {k: calibrate(v[va.usable()], va.rpm[va.usable()]) for k, v in raw.items()}
        self.thr["neural_int8"] = list(self.art.thresholds)                  # the registered thresholds, exactly
        fused = self._fused(va, raw)
        for k, v in fused.items():
            self.thr[k] = calibrate(v[va.usable()], va.rpm[va.usable()])

    def _neural(self, tb, fn):
        s = np.full(len(tb), np.nan)
        u = tb.usable()
        s[u] = fn(M.model_inputs(tb.feats[u], tb.rpm[u], self.norm))
        return s

    def raw(self, tb) -> Dict[str, np.ndarray]:
        z = np.where(np.isfinite(self.z(tb)), self.z(tb), 0.0)
        lv = np.full(len(tb), np.nan)
        lv[tb.usable()] = self.stat_lvl.score(tb.feats[:, :2], tb.rpm)[tb.usable()]
        return {"fixed_threshold": PL._fixed_threshold_scores(tb, self.ref), "regime_level_crest": lv,
                "statistical_acoustic": np.where(tb.usable(), self.stat_ac.score(z, tb.rpm), np.nan),
                "vibration_statistical": self.stat_vib.score((tb.vib - self.vib_mu) / self.vib_sd, tb.rpm),
                "context_electrical_thermal": self.stat_ctx.score((np.concatenate([tb.elec, tb.temp], axis=1) - self.ctx_mu) / self.ctx_sd, tb.rpm),
                "neural_fp32": self._neural(tb, lambda x: M.ort_scores(self.onnx, x)), "neural_int8": self._neural(tb, self.art.int8.scores)}

    def _fused(self, tb, raw) -> Dict[str, np.ndarray]:
        n = {k: normalise(np.nan_to_num(raw[k], nan=0.0), tb.rpm, self.thr[k]) for k in ("neural_int8", "vibration_statistical", "context_electrical_thermal")}
        return {"fusion_acoustic_vibration": np.maximum(n["neural_int8"], n["vibration_statistical"]),
                "fusion_multisensor": np.maximum.reduce([n["neural_int8"], n["vibration_statistical"], n["context_electrical_thermal"]])}

    def all_scores(self, tb) -> Dict[str, np.ndarray]:
        raw = self.raw(tb)
        raw.update(self._fused(tb, raw))
        for k in ("fusion_acoustic_vibration", "fusion_multisensor"):
            raw[k] = np.where(tb.usable(), raw[k], np.nan)
        return raw


def self_check(sc: Scorer) -> Dict[str, Any]:
    """Re-score test_main with THIS machinery and compare with the stored evaluation of the same split. They must agree (the FP32 path differs only by ONNX Runtime vs PyTorch rounding)."""
    te = D.build_table("test_main")
    stored = R.evaluation(sc.art.version)["test_main"]["methods"]
    raw = sc.all_scores(te)
    diffs = {}
    for k in METHODS:
        r = evaluate_method(te, raw[k], sc.thr[k], k)
        diffs[k] = abs(r["overall"]["auroc"] - stored[k]["overall"]["auroc"])
    return {"max_abs_auroc_difference": float(max(diffs.values())), "per_method": {k: float(v) for k, v in diffs.items()}}


def _subset(tb, mask):
    return mask


def evaluate(version: str = "ea-0.1.0") -> Dict[str, Any]:
    t0 = time.time()
    proto = json.loads((D.ARTIFACT_DIR / "fresh_eval_protocol.json").read_text(encoding="utf-8"))
    if proto["protocol_sha256"] != FP.protocol_hash() or proto["session_spec_sha256"] != D.spec_hash("test_fresh"):
        raise RuntimeError("the fresh evaluation protocol changed after it was frozen; refusing to score")
    sc = Scorer(version)
    check = self_check(sc)
    if check["max_abs_auroc_difference"] > 0.003:                       # the machinery must reproduce the stored results before it is allowed to score anything new
        raise RuntimeError(f"self-check failed: {check}")
    fr = D.build_table("test_fresh")
    labels = np.array(FP.scenario_labels())
    scen = labels[fr.session]
    kinds = np.array([fr.kinds[i] for i in fr.session])
    raw = sc.all_scores(fr)
    usable = fr.usable()
    onset_sess = np.array([fr.meta[i].get("onset") is not None for i in fr.session])
    out: Dict[str, Any] = {"version": version, "protocol_id": proto["protocol_id"] if "protocol_id" in proto else FP.PROTOCOL["id"], "protocol_sha256": proto["protocol_sha256"],
                           "split": "test_fresh", "origin": "synthetic", "sessions": len(fr.kinds), "windows": len(fr), "usable_windows": int(usable.sum()),
                           "frozen_spec_sha256": D.spec_hash("test_fresh"), "words_sha256": fr.words_hash, "self_check_vs_stored_test_main": check, "methods": {}}
    pairs = {"steady": ("healthy_steady", "faults_unseen_severities"), "speed_ramps": ("healthy_speed_ramps", "faults_during_speed_ramps"), "shifted": ("shifted_healthy", "shifted_faults")}
    for k in METHODS:
        norm = np.where(usable & np.isfinite(raw[k]), normalise(np.where(np.isfinite(raw[k]), raw[k], 0.0), fr.rpm, sc.thr[k]), np.nan)
        ok = np.isfinite(norm)
        base = evaluate_method(fr, raw[k], sc.thr[k], k)
        m = {"overall": base["overall"], "by_fault": base["by_fault"], "by_severity": base["by_severity"], "nuisance_windows": base["nuisance_windows"], "scenarios": {}}
        for name, (hs, fs) in pairs.items():
            sel = ok & ~onset_sess & (((scen == hs)) | ((scen == fs) & fr.fault))
            if sel.any() and fr.fault[sel].any() and (~fr.fault[sel]).any():
                m["scenarios"][name] = window_metrics(fr.fault[sel], norm[sel])
        # session level
        sess = {"healthy_false_alarm_sessions": {}, "nuisance_alarm_sessions": {}, "onset": {"sessions": 0, "detected": 0, "delays_windows": [], "false_before_onset": 0},
                "gradual": {"sessions": 0, "detected": 0, "severity_at_alarm": [], "false_before_onset": 0}}
        for si, name in enumerate(labels):
            msk = fr.session == si
            st = persistence_states(np.nan_to_num(norm[msk], nan=0.0), ok[msk])
            alarm = bool((st == S.ST_ANOMALY).any())
            if name in ("healthy_steady", "healthy_speed_ramps", "shifted_healthy"):
                d = sess["healthy_false_alarm_sessions"].setdefault(name, {"sessions": 0, "alarms": 0})
                d["sessions"] += 1; d["alarms"] += int(alarm)
            elif name == "nuisance":
                d = sess["nuisance_alarm_sessions"].setdefault(fr.kinds[si], {"sessions": 0, "alarms": 0})
                d["sessions"] += 1; d["alarms"] += int(alarm)
            elif name in ("fault_onset", "gradual_degradation"):
                on = fr.meta[si]["onset"]
                bucket = sess["onset"] if name == "fault_onset" else sess["gradual"]
                bucket["sessions"] += 1
                bucket["false_before_onset"] += int((st[:on] == S.ST_ANOMALY).any())
                after = np.where(st[on:] == S.ST_ANOMALY)[0]
                if len(after):
                    bucket["detected"] += 1
                    if name == "fault_onset":
                        bucket["delays_windows"].append(int(after[0]) + 1)
                    else:
                        total = int(msk.sum()) - on
                        bucket["severity_at_alarm"].append(float(FP.PROTOCOL["scenarios"][-1]["final_severity"]) * (int(after[0]) + 1) / total)
        d = sess["onset"]["delays_windows"]
        sess["onset"]["median_delay_windows"] = float(np.median(d)) if d else None
        g = sess["gradual"]["severity_at_alarm"]
        sess["gradual"]["median_severity_at_alarm"] = float(np.median(g)) if g else None
        m["sessions"] = sess
        out["methods"][k] = m
    out["thresholds_source"] = "original healthy validation split (neural_int8: the registered thresholds)"
    out["wall_seconds"] = round(time.time() - t0, 1)
    out["comparison_with_earlier_splits"] = _compare(out, version)
    return out


def _compare(res: Dict[str, Any], version: str) -> Dict[str, Any]:
    prev = R.evaluation(version)
    rows = {}
    for k in METHODS:
        rows[k] = {"test_main_auroc": prev["test_main"]["methods"][k]["overall"]["auroc"], "test_shift_auroc": prev["test_shift"]["methods"][k]["overall"]["auroc"],
                   "test_fresh_auroc": res["methods"][k]["overall"]["auroc"]}
        rows[k]["drop_vs_test_main"] = rows[k]["test_main_auroc"] - rows[k]["test_fresh_auroc"]
    return rows


if __name__ == "__main__":
    r = evaluate()
    path = D.ARTIFACT_DIR / "ea-0.1.0" / "fresh_evaluation.json"
    path.write_text(json.dumps(r, indent=1), encoding="utf-8")
    print("self-check vs stored test_main, max |dAUROC| =", round(r["self_check_vs_stored_test_main"]["max_abs_auroc_difference"], 6))
    print(f"{'method':28s} AUROC   P     R     F1    FPR     | test_main  shift")
    for k in METHODS:
        o = r["methods"][k]["overall"]
        c = r["comparison_with_earlier_splits"][k]
        print(f"{k:28s} {o['auroc']:.3f} {o['precision']:.3f} {o['recall']:.3f} {o['f1']:.3f} {o['false_positive_rate']:.4f} | {c['test_main_auroc']:.3f}     {c['test_shift_auroc']:.3f}")
