"""End-to-end future physical-learning workflow, verified on ISOLATED SYNTHETIC FIXTURES.

    physical capture -> dataset qualification -> feature extraction -> training -> independent validation -> quantisation -> embedded artifact -> firmware build

The same code path will later run on real captures. Today it can only run on fixtures, and it cannot promote them:

* a capture manifest carrying `fixture` / `synthetic` is categorised `synthetic` by lifecycle.qualify_session, whatever evidence accompanies it;
* `run(...)` refuses non-physical sessions unless `allow_fixture=True`, and a fixture run is stamped `fixture: true, deployable: false`, writes only under the directory it was given,
  and never touches the model registry (artifacts/), the firmware tree, the ledger or backend/data;
* with `allow_fixture=False` it demands `verified_healthy` sessions that pass lifecycle.readiness, so real data needs real operator evidence.

The firmware-build step compiles the freshly generated header into the real firmware sources and checks the INT32 accumulators of the resulting binary against the Python INT8
model; `compile_esp32` additionally builds the ESP32-S3 target from a throw-away copy of the firmware tree (never the repository's header, never flashed).
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from . import dataset as D
from . import model as M
from . import parity as P
from . import pipeline as PL
from . import schema as S
from . import synth
from .capture import CaptureStore
from .features import extract
from .lifecycle import ModelLedger, compare_champion_challenger, qualify_session, readiness
from .registry import Artifact, evaluation as load_evaluation

FW = D.ROOT / "firmware"


# ------------------------------------------------------------------------------------------------------------------------------------------------
# Stage 1: physical capture (fixture)
# ------------------------------------------------------------------------------------------------------------------------------------------------
def make_fixture_captures(root: Path, n_healthy: int = 36, n_fault: int = 10, windows: int = 30, seed: int = 9100) -> List[str]:
    """Write captures through the REAL CaptureStore (the manifest/checksum/provenance path), flagged as fixtures. Returns the session ids."""
    store = CaptureStore(Path(root) / "capture")
    ids: List[str] = []
    plan = [("healthy", 0.0, i) for i in range(n_healthy)] + [(k, 0.9, i) for i, k in enumerate(("imbalance", "bearing", "electrical", "misalignment", "looseness") * 4)][:n_fault]
    for j, (kind, sev, i) in enumerate(plan):
        s = synth.make_session(seed + j, kind, sev, rpm_mode="ramp" if (j % 6 == 5 and kind == "healthy") else "steady", n_windows=windows, shift=(j % 7 == 3))
        store.enable("fixture-operator", f"fx{kind[:2]}{j}", 60, {"fixture": True, "synthetic": True, "note": "isolated synthetic fixture; not a physical recording"})
        for w, r in zip(s.words, s.rpm):
            store.add_window(w, float(r), None)
        m = store.disable_and_save("fixture")
        ev = {"condition": "healthy" if kind == "healthy" else "fault", "operator_confirmed": True, "sensors_ok": True, "driven_at_speed": True,
              "independent_confirmation": kind != "healthy"}
        (Path(root) / "capture" / m["session_id"] / "evidence.json").write_text(json.dumps(ev), encoding="utf-8")
        ids.append(m["session_id"])
    return ids


# ------------------------------------------------------------------------------------------------------------------------------------------------
# Stage 2 + 3: qualification and feature extraction
# ------------------------------------------------------------------------------------------------------------------------------------------------
def qualify_all(root: Path) -> List[Dict[str, Any]]:
    out = []
    for p in sorted((Path(root) / "capture").iterdir()):
        if not (p / "manifest.json").exists():
            continue
        m = json.loads((p / "manifest.json").read_text(encoding="utf-8"))
        ev = json.loads((p / "evidence.json").read_text(encoding="utf-8")) if (p / "evidence.json").exists() else {}
        cat = qualify_session(m, ev)
        rpm = np.load(p / "rpm.npy")
        out.append({"session_id": m["session_id"], "dir": str(p), "category": cat, "condition": ev.get("condition"), "windows": m["windows"],
                    "rpm_mean": float(np.nanmean(rpm)) if np.isfinite(rpm).any() else None, "origin": m["origin"], "fixture": bool((m.get("context") or {}).get("fixture"))})
    return out


def table_from_sessions(name: str, sessions: List[Dict[str, Any]]) -> D.Table:
    if not sessions:
        raise ValueError(f"{name}: no sessions provided")
    parts = {k: [] for k in ("feats", "quality", "rpm", "session", "window", "fault")}
    kinds, metas = [], []
    for si, s in enumerate(sessions):
        d = Path(s["dir"])
        words = np.frombuffer((d / "windows.i32").read_bytes(), dtype="<i4").reshape(-1, S.WINDOW)
        m = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
        if hashlib.sha256((d / "windows.i32").read_bytes()).hexdigest() != m["sha256"]:
            raise ValueError(f"{s['session_id']}: windows.i32 does not match its manifest checksum")      # a tampered or damaged capture never reaches training
        f, q = extract(words)
        rpm = np.nan_to_num(np.load(d / "rpm.npy"), nan=-1.0)
        w = len(words)
        for k, v in (("feats", f), ("quality", q), ("rpm", rpm), ("session", np.full(w, si)), ("window", np.arange(w)),
                     ("fault", np.full(w, s["condition"] == "fault"))):
            parts[k].append(v)
        kinds.append("fault" if s["condition"] == "fault" else "healthy")
        metas.append({"session_id": s["session_id"], "fixture": s["fixture"]})
    a = {k: np.concatenate(v) for k, v in parts.items()}
    n = len(a["rpm"])
    z = lambda c: np.zeros((n, c))
    is_fix = any(s.get("fixture") or s.get("category") == "synthetic" for s in sessions)
    return D.Table(name, a["feats"], a["quality"], a["rpm"], z(5), z(2), z(1), a["fault"], np.zeros(n, dtype=bool), np.where(a["fault"], 0.9, 0.0), a["session"], a["window"],
                   kinds, metas, "", {"origin": "fixture_synthetic" if is_fix else "physical", "verified_physical": not is_fix})


def split_sessions(sessions: List[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    """Session-level split decided by a hash of the session id (never by window), so overlapping windows of one capture cannot straddle two splits."""
    key = lambda s: hashlib.sha256(s["session_id"].encode()).hexdigest()
    healthy = sorted((s for s in sessions if s["condition"] == "healthy"), key=key)
    faulty = sorted((s for s in sessions if s["condition"] == "fault"), key=key)
    n = len(healthy)
    a, b, c = int(n * 0.55), int(n * 0.70), int(n * 0.82)
    sp = {"train": healthy[:a], "val": healthy[a:b], "calib": healthy[b:c], "test_healthy": healthy[c:], "test_fault": faulty}
    for req in ("train", "val", "calib", "test_healthy", "test_fault"):
        if not sp[req]:
            raise ValueError(f"cannot build disjoint splits: '{req}' split is empty (healthy={len(healthy)}, fault={len(faulty)})")
    return sp


# ------------------------------------------------------------------------------------------------------------------------------------------------
# Stage 4-7: train, validate, quantise, embed
# ------------------------------------------------------------------------------------------------------------------------------------------------
def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def state_sha256(model) -> str:
    h = hashlib.sha256()
    for k, v in sorted(model.state_dict().items()):
        h.update(k.encode())
        h.update(np.ascontiguousarray(v.detach().cpu().numpy()).tobytes())
    return h.hexdigest()


def _eval_methods(tr: D.Table, va: D.Table, th: D.Table, tf: D.Table, norm: D.Normalizer, model, int8: M.Int8Model, thr_int8: List[float], thr_fp32: List[float], origin: str) -> Tuple[dict, dict]:
    """Evaluate classical acoustic baselines alongside FP32 and INT8 neural models on independent test sessions."""
    mtr = tr.usable()
    ztr = lambda tb: np.clip((tb.feats - norm.mean) / norm.std, -S.INPUT_CLIP, S.INPUT_CLIP)
    stat_ac = PL.RegimeMahalanobis().fit(np.where(np.isfinite(ztr(tr)), ztr(tr), 0.0)[mtr], tr.rpm[mtr])
    stat_lvl = PL.RegimeMahalanobis().fit(tr.feats[mtr][:, :2], tr.rpm[mtr])

    def raw_scores(tb: D.Table) -> Dict[str, np.ndarray]:
        u = tb.usable()
        z = np.where(np.isfinite(ztr(tb)), ztr(tb), 0.0)
        sa = np.where(u, stat_ac.score(z, tb.rpm), np.nan)
        lv = np.full(len(tb), np.nan)
        lv[u] = stat_lvl.score(tb.feats[:, :2], tb.rpm)[u]
        nf = np.full(len(tb), np.nan)
        nq = np.full(len(tb), np.nan)
        if u.any():
            xin = M.model_inputs(tb.feats[u], tb.rpm[u], norm)
            nf[u] = M.fp32_scores(model, xin)
            nq[u] = int8.scores(xin)
        return {
            "fixed_threshold": PL._fixed_threshold_scores(tb, va),
            "regime_level_crest": lv,
            "statistical_acoustic": sa,
            "neural_fp32": nf,
            "neural_int8": nq,
        }

    va_raw = raw_scores(va)
    thrs: Dict[str, List[float]] = {k: M.speed_thresholds(va_raw[k][va.usable()], va.rpm[va.usable()], min_count=10) for k in ("fixed_threshold", "regime_level_crest", "statistical_acoustic")}
    thrs["neural_fp32"] = thr_fp32
    thrs["neural_int8"] = thr_int8

    rh, rf = raw_scores(th), raw_scores(tf)
    uh, uf = th.usable(), tf.usable()
    y = np.concatenate([th.fault[uh], tf.fault[uf]])
    rpm_eval = np.concatenate([th.rpm[uh], tf.rpm[uf]])
    methods = {}
    for k in ("fixed_threshold", "regime_level_crest", "statistical_acoustic", "neural_fp32", "neural_int8"):
        raw_ev = np.concatenate([rh[k][uh], rf[k][uf]])
        norm_ev = PL.normalise(raw_ev, rpm_eval, thrs[k])
        methods[k] = {"method": k, "overall": PL.window_metrics(y, norm_ev)}
    split_name = "test_fixture" if origin != "physical" else "test_physical"
    ev_splits = {split_name: {"origin": origin, "sessions": len(th.kinds) + len(tf.kinds), "windows": int(len(y)), "methods": methods}}
    return ev_splits, methods["neural_int8"]["overall"]


def train_and_embed(sessions: List[Dict[str, Any]], out_dir: Path, version: str, seed: int = 7, epochs: int = 120, hidden: Tuple[int, ...] = (8, 3, 8),
                    is_fixture: Optional[bool] = None) -> Dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    if is_fixture is None:
        is_fixture = any(s.get("fixture") or s.get("category") == "synthetic" for s in sessions)
    origin = "synthetic" if is_fixture else "physical"
    sp = split_sessions(sessions)
    tr, va, ca = (table_from_sessions(n, sp[n]) for n in ("train", "val", "calib"))
    th, tf = table_from_sessions("test_healthy", sp["test_healthy"]), table_from_sessions("test_fault", sp["test_fault"])
    leaked = {s["session_id"] for n in ("val", "calib", "test_healthy", "test_fault") for s in sp[n]} & {s["session_id"] for s in sp["train"]}
    if leaked:
        raise AssertionError(f"sessions in both train and another split: {sorted(leaked)}")
    M.HIDDEN, M.DIMS = tuple(hidden), (S.MODEL_INPUTS,) + tuple(hidden) + (S.N_FEATURES,)
    norm = D.fit_normalizer(tr)                                              # training sessions only
    model, info = M.train(tr, va, norm, seed=seed, epochs=epochs, patience=15)
    onnx_info = M.export_onnx(model, out_dir / "model_fp32.onnx")
    xcal = M.model_inputs(ca.feats[ca.usable()], ca.rpm[ca.usable()], norm)   # calibration sessions only
    int8 = M.quantize(M.onnx_layers(out_dir / "model_fp32.onnx"), xcal)
    ort_x = M.ort_int8_crosscheck(out_dir / "model_fp32.onnx", out_dir / "model_int8_ort.onnx", xcal)
    xv = M.model_inputs(va.feats[va.usable()], va.rpm[va.usable()], norm)
    thr = M.speed_thresholds(int8.scores(xv), va.rpm[va.usable()], min_count=10)
    th_fp = M.speed_thresholds(M.fp32_scores(model, xv), va.rpm[va.usable()], min_count=10)
    # independent validation: sessions never used for fitting, calibration or thresholds
    from sklearn.metrics import roc_auc_score
    xs, ys, rp = [], [], []
    for t in (th, tf):
        u = t.usable()
        xs.append(M.model_inputs(t.feats[u], t.rpm[u], norm)); ys.append(t.fault[u]); rp.append(t.rpm[u])
    x, y, r = np.concatenate(xs), np.concatenate(ys), np.concatenate(rp)
    s8, sf = int8.scores(x), M.fp32_scores(model, x)
    idx = np.clip(np.digitize(r, S.SPEED_BINS_RPM[1:-1]), 0, S.N_SPEED_BINS - 1)
    norm8 = s8 / np.asarray(thr)[idx]
    validation = {"windows": int(len(y)), "healthy_windows": int((~y).sum()), "fault_windows": int(y.sum()), "auroc_int8": float(roc_auc_score(y, s8)), "auroc_fp32": float(roc_auc_score(y, sf)),
                  "false_positive_rate": float((norm8[~y] >= 1.0).mean()), "recall": float((norm8[y] >= 1.0).mean())}
    ev_splits, _ = _eval_methods(tr, va, th, tf, norm, model, int8, thr, th_fp, origin)
    with open(out_dir / "edge_model_data.h", "w", encoding="utf-8", newline="\n") as fh:           # LF on every platform, so the checksum is portable
        fh.write(M.header_text(int8, norm, thr, version))
    np.savez(out_dir / "int8_model.npz", **{f"{k}{i}": getattr(l, k) for i, l in enumerate(int8.layers) for k in ("w", "b", "m")}, scales=np.array([[l.s_in, l.s_out] for l in int8.layers]))
    import torch
    torch.save({"state_dict": model.state_dict(), "dims": list(M.DIMS), "seed": seed, "feature_version": S.FEATURE_VERSION, "schema_fingerprint": S.schema_fingerprint(),
                "normalizer": norm.to_json()}, out_dir / "checkpoint.pt")
    t0 = time.perf_counter(); int8.scores(x[:100]); t_int8 = (time.perf_counter() - t0) / max(1, len(x[:100])) * 1e3
    t0 = time.perf_counter(); M.fp32_scores(model, x[:100]); t_fp = (time.perf_counter() - t0) / max(1, len(x[:100])) * 1e3
    comp_hash = M.compiled_model_hash(int8, norm, thr)
    m_hash = comp_hash[:16]
    artifacts = {
        "model_fp32.onnx": _sha(out_dir / "model_fp32.onnx"),
        "int8_model.npz": _sha(out_dir / "int8_model.npz"),
        "edge_model_data.h": _sha(out_dir / "edge_model_data.h"),
        "compiled_model_hash": comp_hash,
        "model_hash": m_hash,
    }
    meta = {"version": version, "feature_version": S.FEATURE_VERSION, "schema_fingerprint": S.schema_fingerprint(), "fixture": bool(is_fixture), "deployable": False,
            "stage": "synthetic_fixture" if is_fixture else "physical_candidate",
            "status": {"trained_on": "isolated synthetic fixtures captured through the capture store" if is_fixture else "verified physical captures from CaptureStore",
                       "physically_calibrated": not is_fixture, "physically_deployed": False, "firmware_integrated": False,
                       "validated": "synthetic_fixture_only" if is_fixture else "physical_independent_evaluation"},
            "architecture": {"type": "speed-conditioned dense autoencoder", "dims": list(M.DIMS), "parameters": info["param_count"],
                             "fp32_bytes": info["param_count"] * 4, "operators": onnx_info["operators"], "int8_artifact_bytes": int8.nbytes()},
            "training": {k: v for k, v in info.items() if k != "curve"}, "training_curve": info["curve"][::max(1, len(info["curve"]) // 80)],
            "split_sessions": {k: len(v) for k, v in sp.items()}, "validation": validation,
            "thresholds": {"int8": thr, "fp32": th_fp, "quantile": 0.995, "regimes_rpm": list(S.SPEED_BINS_RPM)},
            "normalizer": norm.to_json(),
            "onnx": onnx_info, "ort_int8_crosscheck": ort_x,
            "dataset": {"provenance": {"origin": origin, "verified_physical": not is_fixture,
                                       "note": "synthetic fixture captures" if is_fixture else "qualified physical raw captures"}},
            "host_timing_ms_per_window": {"feature_extraction": None, "int8_inference": round(t_int8, 4), "fp32_inference": round(t_fp, 4),
                                          "source": "host_python (numpy on the host). NOT ESP32-S3 timing"},
            "artifacts": artifacts,
            "checksums": {**artifacts, "checkpoint_state": state_sha256(model)}, "seed": seed, "epochs_run": info["epochs_run"]}
    (out_dir / "metadata.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    (out_dir / "evaluation.json").write_text(json.dumps(ev_splits, indent=1), encoding="utf-8")
    art = Artifact(version, out_dir, meta, norm, int8, thr)
    return {"meta": meta, "artifact": art, "model": model, "norm": norm, "x_check": x[:600], "validation": validation, "evaluation": ev_splits}


# ------------------------------------------------------------------------------------------------------------------------------------------------
# Stage 8: firmware build of the freshly generated artifact
# ------------------------------------------------------------------------------------------------------------------------------------------------
def compile_host(header: Path, work: Path) -> Path:
    """Compile the real firmware sources + tools/edge_ai_cli.cpp against a GENERATED header (a copy; the repository header is untouched)."""
    lib = work / "lib" / "edge_ai"
    if lib.parent.exists():
        shutil.rmtree(lib.parent)
    shutil.copytree(FW / "lib" / "torqva_core" / "edge_ai", lib)
    shutil.copy2(header, lib / "edge_model_data.h")
    exe = work / "edge_ai_fixture_cli.exe"
    cmd = ["g++", "-std=gnu++11", "-O2", "-msse2", "-mfpmath=sse", "-ffp-contract=off", "-I", str(work / "lib"), "-I", str(FW / "lib" / "torqva_core"), str(FW / "tools" / "edge_ai_cli.cpp"), *map(str, sorted(lib.glob("*.cpp"))), str(FW / "lib" / "torqva_core" / "shared" / "sha256.cpp"), "-o", str(exe)]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if p.returncode != 0:
        raise RuntimeError(f"host build of the generated artifact failed:\n{p.stderr[:800]}")
    return exe


def compile_esp32(header: Path, work: Path, env: str = "esp32s3_edge_ai") -> Dict[str, Any]:
    """Build the ESP32-S3 target from a throw-away copy of the firmware tree with the generated header swapped in. Never flashes; never touches the repository tree."""
    tree = work / "firmware_copy"
    if tree.exists():
        shutil.rmtree(tree)
    shutil.copytree(FW, tree, ignore=shutil.ignore_patterns(".pio", "__pycache__", "test"))
    shutil.copy2(header, tree / "lib" / "torqva_core" / "edge_ai" / "edge_model_data.h")
    t = time.time()
    p = subprocess.run(["pio", "run", "-e", env], cwd=str(tree), capture_output=True, text=True, timeout=1800)
    out = p.stdout + p.stderr
    import re
    ram = re.search(r"RAM:\s+\[.*?\]\s+([\d.]+)%\s+\(used (\d+) bytes", out)
    fl = re.search(r"Flash:\s+\[.*?\]\s+([\d.]+)%\s+\(used (\d+) bytes", out)
    return {"env": env, "success": p.returncode == 0 and "[SUCCESS]" in out, "seconds": round(time.time() - t, 1), "static_ram_bytes": int(ram.group(2)) if ram else None,
            "flash_bytes": int(fl.group(2)) if fl else None, "flashed": False, "note": "compile of a fixture artifact in a throw-away copy; compile-time linker figures only"}


# ------------------------------------------------------------------------------------------------------------------------------------------------
# The whole workflow
# ------------------------------------------------------------------------------------------------------------------------------------------------
def run(root: Path, allow_fixture: bool = False, version: str = "fx-0.0.1", esp32: bool = False, epochs: int = 120,
        out_dir: Optional[Path] = None, ledger_path: Optional[Path] = None, champion_overall: Optional[Dict[str, Any]] = None,
        actor: str = "pipeline") -> Dict[str, Any]:
    """Run every stage over the captures under `root/capture`. Returns the evidence of each stage; raises if a stage's own check fails."""
    root = Path(root)
    stages: List[Dict[str, Any]] = []

    def stage(name: str, ok: bool, **detail: Any) -> None:
        stages.append({"stage": name, "ok": bool(ok), **detail})
        if not ok:
            raise AssertionError(f"stage {name} failed: {detail}")

    quals = qualify_all(root)
    cats: Dict[str, int] = {}
    for q in quals:
        cats[q["category"]] = cats.get(q["category"], 0) + 1
    stage("qualification", bool(quals), categories=cats, note="fixtures are categorised synthetic whatever evidence accompanies them")
    usable = [q for q in quals if q["category"] in ("verified_healthy", "confirmed_fault") or (allow_fixture and q["category"] == "synthetic" and q["fixture"])]
    if not allow_fixture:
        rd = readiness([{**q, "category": q["category"]} for q in quals])
        stage("readiness", rd["ready"], missing=rd["missing"], have=rd["have"])
    stage("promotion_guard", all(q["category"] == "synthetic" for q in usable) if allow_fixture else all(q["category"] != "synthetic" for q in usable),
          usable=len(usable), note="a fixture run uses only fixture sessions; a real run uses none")
    out_dir = Path(out_dir) if out_dir else (root / "artifact")
    res = train_and_embed(usable, out_dir, version, epochs=epochs, is_fixture=allow_fixture)
    stage("training_and_validation", res["validation"]["auroc_int8"] > 0.7, **{k: round(v, 4) if isinstance(v, float) else v for k, v in res["validation"].items()})
    stage("onnx_operators", set(res["meta"]["architecture"]["operators"]) <= {"Gemm", "Relu"}, operators=res["meta"]["architecture"]["operators"])
    exe = compile_host(out_dir / "edge_model_data.h", root / "build")
    mp = P.model_parity(res["artifact"], res["x_check"], exe=exe)
    hp = P.hash_parity(res["artifact"], exe=exe)
    stage("firmware_build_host", mp["accumulators_bit_identical"] == mp["vectors"] and hp["match"], **mp, hash_parity=hp,
          note="generated header compiled into the real firmware sources; INT32 accumulators and model hash bit-identical to the Python INT8 model")
    esp32_res = None
    if esp32:
        esp32_res = compile_esp32(out_dir / "edge_model_data.h", root / "build")
        stage("firmware_build_esp32s3", esp32_res["success"], **esp32_res)
    verification = {
        "version": version,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "model_parity": mp,
        "model_identity": hp,
        "ort_int8_crosscheck": res["meta"].get("ort_int8_crosscheck"),
        "firmware_builds": {"esp32s3_edge_ai": esp32_res} if esp32_res else None,
        "not_measured": ["inference latency on the ESP32-S3", "runtime heap, internal RAM and PSRAM use", "detection accuracy on live motor operation"],
    }
    (out_dir / "verification.json").write_text(json.dumps(verification, indent=1), encoding="utf-8")
    comparison = None
    if champion_overall is not None:
        split_ev = next(iter(res["evaluation"].values()))["methods"]["neural_int8"]["overall"]
        comparison = compare_champion_challenger(champion_overall, split_ev)
    ledger_events: List[Dict[str, Any]] = []
    if (not allow_fixture) or (ledger_path is not None):
        led = ModelLedger(ledger_path)
        ledger_events.append(led.append("candidate", version, actor, {"fixture": bool(allow_fixture), "model_hash": res["meta"]["artifacts"]["model_hash"], "deployable": False}))
        ledger_events.append(led.append("validated", version, actor, {"auroc_int8": res["validation"]["auroc_int8"], "parity_ok": True, "auto_deploy": False}))
        if comparison is not None:
            ledger_events.append(led.append("compared", version, actor, comparison))
    meta = {**res["meta"], "stages": stages, "fixture": bool(allow_fixture), "deployable": False, "champion_comparison": comparison}
    (out_dir / "metadata.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    (out_dir / "workflow.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    return {"stages": stages, "meta": meta, "artifact": res["artifact"], "dir": str(out_dir), "verification": verification, "comparison": comparison, "ledger_events": ledger_events}


def reproduce(version: str = "ea-0.1.0", work: Optional[Path] = None) -> Dict[str, Any]:
    """Retrain the SHIPPED model from its recorded seed and data in a scratch directory and compare every derived artifact with the registered one. Nothing in artifacts/ is written."""
    from . import registry as R
    work = Path(work) if work else D.ROOT / ".tmp" / "edge_ai" / "reproduce"
    work.mkdir(parents=True, exist_ok=True)
    art = R.load(version)
    tr, va = D.build_table("train"), D.build_table("val")
    norm = D.fit_normalizer(tr)
    M.HIDDEN, M.DIMS = (8, 3, 8), (S.MODEL_INPUTS, 8, 3, 8, S.N_FEATURES)
    model, info = M.train(tr, va, norm, seed=int(art.meta["training"]["seed"]))
    onnx = M.export_onnx(model, work / "model_fp32.onnx")
    calib = D.build_table("calib")
    int8 = M.quantize(M.onnx_layers(work / "model_fp32.onnx"), M.model_inputs(calib.feats[calib.usable()], calib.rpm[calib.usable()], norm))
    th = M.speed_thresholds(int8.scores(M.model_inputs(va.feats[va.usable()], va.rpm[va.usable()], norm)), va.rpm[va.usable()])
    header = M.header_text(int8, norm, th, version)
    reg = art.meta["artifacts"]
    hdr_path = D.ROOT / "firmware" / "lib" / "torqva_core" / "edge_ai" / "edge_model_data.h"
    comp_hash = M.compiled_model_hash(int8, norm, th)
    return {"seed": art.meta["training"]["seed"], "epochs_run": (info["epochs_run"], art.meta["training"]["epochs_run"]),
            "onnx_sha256_equal": onnx["sha256"] == reg["model_fp32.onnx"], "onnx_sha256": onnx["sha256"],
            "header_text_equal": header == hdr_path.read_text(encoding="utf-8"), "header_sha256_equal": hashlib.sha256(header.encode("utf-8")).hexdigest() == reg["edge_model_data.h"],
            "compiled_model_hash": comp_hash, "model_hash": comp_hash[:16],
            "compiled_model_hash_equal": (comp_hash == reg.get("compiled_model_hash")) if reg.get("compiled_model_hash") else (comp_hash == M.compiled_model_hash(art.int8, art.norm, art.thresholds)),
            "state_sha256": state_sha256(model), "norm_equal": bool(np.array_equal(norm.mean, art.norm.mean) and np.array_equal(norm.std, art.norm.std)),
            "int8_weights_equal": all(np.array_equal(a.w, b.w) and np.array_equal(a.b, b.b) and np.array_equal(a.m, b.m) for a, b in zip(int8.layers, art.int8.layers)),
            "thresholds_equal": bool(np.allclose(th, art.thresholds, rtol=0, atol=0))}
