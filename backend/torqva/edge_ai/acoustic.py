"""Progressive availability for the Edge Neural AI page: live acoustic monitoring first, neural levels only on real evidence.

The page must never be wholly unavailable just because no physically trained model exists. Five independent levels, each with its own
status (AVAILABLE / PARTIAL / NOT_READY / NOT_AVAILABLE) and reason:

  L1 live acoustic monitoring         real microphone summaries from the device (dBFS, RMS, peak, crest, clipping, quality) with bounded history
  L2 classical acoustic intelligence  dominant frequency, centroid, band split trends and a speed-conditioned robust statistical change check;
                                      a spectrum/spectrogram ONLY when the device itself reports a spectrum array (never rebuilt from band shares)
  L3 neural candidate training        qualified physical raw-window captures (lifecycle.qualify_session / readiness); counts and what is missing
  L4 validated neural intelligence    only when a registered model has a physical-origin evaluation (a real reconstruction error on physical data)
  L5 physical embedded inference      only from device-origin edge frames (esp32s3, fresh) whose model identity matches a registered artifact

Everything is read only and cheap: no FFT runs here (the device computes features and any spectrum), histories are bounded deques, and the
recording audit is only ever read from a cache that a background thread refreshes. `build()` is a pure function of its inputs so it can be
tested without the application.
"""
from __future__ import annotations

import collections
import hashlib
import json
import math
import statistics
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from torqva.telemetry.device_state import classify_operating_severity, operating_envelope_dict

from . import model as M
from . import schema as S

# INMP441 summary quality codes (firmware lib/torqva_core/sensors/acoustic.h). NOT the edge-frame quality enum (schema.QUALITY_NAMES).
AUDIO_QUALITY = {0: "UNKNOWN", 1: "OK", 2: "NO_DATA", 3: "ALL_ZERO", 4: "CLIPPED", 5: "FAULT"}
AVAILABLE, PARTIAL, NOT_READY, NOT_AVAILABLE = "AVAILABLE", "PARTIAL", "NOT_READY", "NOT_AVAILABLE"
WORKING, NOT_DEPLOYED, MISSING = "WORKING", "NOT_DEPLOYED", "MISSING"

DETAIL_MAX = 600            # ~5 min of 500 ms frames when polled at that rate; gappy at the page's 2 s poll
SPECTRA_MAX = 60
SPECTRUM_BINS_MAX = 256
STATS_MIN_BASELINE = 30
STATS_Z_LIMIT = 4.0
STATS_FEATURES = (("dbfs", "Level", "dBFS"), ("dominant_hz", "Dominant frequency", "Hz"), ("spectral_centroid_hz", "Spectral centroid", "Hz"),
                  ("crest_factor", "Crest factor", ""), ("band_high_pct", "High band share", "%"))
PROVENANCE_DEVICE = "Features computed on the ESP32-S3 from the INMP441; trends and statistics computed on the host."
ADVISORY = ("Live acoustic measurements are relative (dBFS, uncalibrated, not dB SPL). A statistical change against this session's recent readings is "
            "not a fault and the baseline is not a verified healthy reference.")


def _finite(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))


def _num(v: Any) -> Optional[float]:
    return float(v) if _finite(v) else None


def parse_spectrum(raw: Any) -> Optional[Dict[str, Any]]:
    """Accept a device-reported acoustic spectrum when (and only when) it is present and well formed: {db|mag: [...], f1, df[, unit, ts]}.

    Returns None for anything else. Nothing is ever derived from band percentages."""
    if not isinstance(raw, dict):
        return None
    arr = raw.get("db") if isinstance(raw.get("db"), list) else raw.get("mag") if isinstance(raw.get("mag"), list) else None
    if not arr or len(arr) < 4 or len(arr) > SPECTRUM_BINS_MAX or not all(_finite(v) for v in arr):
        return None
    df, f1 = _num(raw.get("df")), _num(raw.get("f1", 0.0))
    if df is None or df <= 0 or f1 is None or f1 < 0:
        return None
    unit = str(raw.get("unit") or ("dB" if "db" in raw else "magnitude"))[:16]
    key = raw.get("ts", raw.get("device_ts_ms", raw.get("seq")))
    return {"db": [round(float(v), 3) for v in arr], "f1": f1, "df": df, "unit": unit, "key": key, "received_unix": _num(raw.get("received_unix"))}


def find_spectrum(snap: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Where a parsed acoustic spectrum may appear once the device link adds it: snapshot.audio.spectrum, snapshot.audio_spectrum or snapshot.asp."""
    a = snap.get("audio") if isinstance(snap.get("audio"), dict) else {}
    for raw in (a.get("spectrum"), snap.get("audio_spectrum"), snap.get("asp")):
        if isinstance(raw, dict) and raw.get("stale") is True:
            continue
        sp = parse_spectrum(raw)
        if sp is not None:
            return sp
    return None


class AcousticTracker:
    """Bounded host-side history of the fields the device model's audio_history does not keep (peak, crest, bands, clipping, quality, rpm),
    plus received spectra. Fed from snapshots, deduplicated by device timestamp; sampled when the page polls, so it can have gaps."""

    def __init__(self, maxlen: int = DETAIL_MAX, spectra: int = SPECTRA_MAX):
        self._lock = threading.Lock()
        self.rows: collections.deque = collections.deque(maxlen=maxlen)
        self.spectra: collections.deque = collections.deque(maxlen=spectra)
        self._last_ts: Optional[Any] = None
        self._last_spec: Optional[Any] = None
        self._session: Optional[Any] = None

    def observe(self, snap: Dict[str, Any], session_key: Any = None) -> None:
        a = snap.get("audio") if isinstance(snap, dict) else None
        with self._lock:
            if session_key != self._session:                      # a new device session: never mix two boards' readings
                self.rows.clear(); self.spectra.clear(); self._last_ts = self._last_spec = None
                self._session = session_key
            if isinstance(a, dict) and a.get("device_ts_ms") is not None and a.get("device_ts_ms") != self._last_ts:
                self._last_ts = a.get("device_ts_ms")
                rpm = ((snap.get("values") or {}).get("rpm") or {})
                self.rows.append({"t": _num(a.get("received_unix")), "valid": bool(a.get("valid")), "quality": AUDIO_QUALITY.get(a.get("quality"), "UNKNOWN"),
                                  "clipping": bool(a.get("clipping")), "dbfs": _num(a.get("dbfs")), "rms": _num(a.get("rms")), "peak": _num(a.get("peak")),
                                  "crest_factor": _num(a.get("crest_factor")), "dominant_hz": _num(a.get("dominant_hz")),
                                  "spectral_centroid_hz": _num(a.get("spectral_centroid_hz")), "band_low_pct": _num(a.get("band_low_pct")),
                                  "band_mid_pct": _num(a.get("band_mid_pct")), "band_high_pct": _num(a.get("band_high_pct")),
                                  "rpm": _num(rpm.get("value")) if rpm.get("valid") and not rpm.get("stale") else None})
            sp = find_spectrum(snap) if isinstance(snap, dict) else None
            if sp is not None:
                k = sp.get("key") if sp.get("key") is not None else tuple(sp["db"])
                if k != self._last_spec:
                    self._last_spec = k
                    self.spectra.append(sp)

    def view(self) -> Dict[str, List[Dict[str, Any]]]:
        with self._lock:
            return {"rows": list(self.rows), "spectra": list(self.spectra)}


# ---------------------------------------------------------------------------------------------------------------------------------------- L2 statistics
def robust_change(rows: List[Dict[str, Any]], latest: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Speed-conditioned robust z-score of the latest reading against this session's recent readings in the same speed regime.

    Abstains (never reports 'within range') when the motor is below running speed, the reading is invalid/clipped, or the baseline is short."""
    label = "Host statistics on device-computed features: robust z (median/MAD) against recent readings at the same speed regime"
    if not latest or not latest.get("valid"):
        return {"available": False, "reason": "no valid acoustic reading to compare"}
    if latest.get("clipping") or latest.get("quality") not in ("OK",):
        return {"available": False, "reason": f"the latest reading is not usable (quality {latest.get('quality')}, clipping {bool(latest.get('clipping'))})"}
    rpm = latest.get("rpm")
    if rpm is None:
        return {"available": False, "reason": "no valid speed reading: statistical change detection needs speed context"}
    if rpm < S.MIN_RUNNING_RPM:
        return {"available": False, "reason": f"motor below running speed ({rpm:.0f} < {S.MIN_RUNNING_RPM:.0f} RPM): statistical change detection abstains on idle room sound"}
    b = S.speed_bin(rpm)
    base = [r for r in rows[:-1] if r.get("valid") and not r.get("clipping") and r.get("quality") == "OK" and r.get("rpm") is not None
            and r["rpm"] >= S.MIN_RUNNING_RPM and S.speed_bin(r["rpm"]) == b]
    if len(base) < STATS_MIN_BASELINE:
        return {"available": False, "reason": f"needs at least {STATS_MIN_BASELINE} usable readings in speed regime {b}; have {len(base)}", "speed_regime": b,
                "baseline_rows": len(base)}
    feats, changed = [], False
    for key, name, unit in STATS_FEATURES:
        xs = [r[key] for r in base if r.get(key) is not None]
        x = latest.get(key)
        if len(xs) < STATS_MIN_BASELINE or x is None:
            continue
        med = statistics.median(xs)
        mad = statistics.median([abs(v - med) for v in xs])
        scale = max(1.4826 * mad, 1e-6 + abs(med) * 0.01)        # floor: a perfectly flat baseline must not turn noise into infinite z
        z = (x - med) / scale
        changed = changed or abs(z) >= STATS_Z_LIMIT
        feats.append({"key": key, "label": name, "unit": unit, "latest": round(x, 4), "median": round(med, 4), "mad": round(mad, 4), "z": round(z, 2)})
    return {"available": True, "state": "CHANGED" if changed else "WITHIN_RANGE", "z_limit": STATS_Z_LIMIT, "speed_regime": b, "baseline_rows": len(base),
            "features": feats, "label": label}


# ---------------------------------------------------------------------------------------------------------------------------------------- registry facts
_HASH_CACHE: Dict[str, tuple] = {}


_FACTS_CACHE: Dict[str, tuple] = {}


def registry_facts(artifact_dir: Path) -> List[Dict[str, Any]]:
    """Per-model facts, cached on the artifact files' modification times so a 2 s poll never re-parses the (large) JSON artifacts."""
    if not artifact_dir.exists():
        return []
    sig = []
    for p in sorted(x for x in artifact_dir.iterdir() if x.is_dir()):
        for f in ("metadata.json", "evaluation.json", "int8_model.npz"):
            q = p / f
            sig.append((p.name, f, q.stat().st_mtime if q.exists() else None))
    key = str(artifact_dir)
    c = _FACTS_CACHE.get(key)
    if c and c[0] == tuple(sig):
        return [dict(m) for m in c[1]]
    facts = _registry_facts(artifact_dir)
    _FACTS_CACHE[key] = (tuple(sig), facts)
    return [dict(m) for m in facts]


def _compiled_hash_from_dir(p: Path, meta: Dict[str, Any]) -> Optional[str]:
    """Compute firmware-matching compiled parameter SHA-256 from weights/normalizer/thresholds."""
    npz = p / "int8_model.npz"
    if npz.exists() and isinstance(meta.get("normalizer"), dict) and isinstance((meta.get("thresholds") or {}).get("int8"), list):
        import numpy as np
        with np.load(npz, allow_pickle=False) as z:
            scales = z["scales"]
            layers = [
                M.Int8Layer(z[f"w{i}"], z[f"b{i}"], z[f"m{i}"], float(scales[i, 0]), float(scales[i, 1]))
                for i in range(len(scales))
            ]
        norm = M.Normalizer.from_json(meta["normalizer"])
        return M.compiled_model_hash(M.Int8Model(layers), norm, list(meta["thresholds"]["int8"]))
    return (meta.get("artifacts") or {}).get("compiled_model_hash") or (meta.get("checksums") or {}).get("compiled_model_hash")


def _registry_facts(artifact_dir: Path) -> List[Dict[str, Any]]:
    """Origin of training data, origin of evaluation splits, int8 file hash, and compiled firmware model hash."""
    out = []
    for p in sorted(x for x in artifact_dir.iterdir() if x.is_dir() and (x / "metadata.json").exists()):
        try:
            meta_path = p / "metadata.json"
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            ev = json.loads((p / "evaluation.json").read_text(encoding="utf-8")) if (p / "evaluation.json").exists() else {}
            npz = p / "int8_model.npz"
            h = None
            comp_h = None
            mt = (npz.stat().st_mtime if npz.exists() else 0.0, meta_path.stat().st_mtime)
            c = _HASH_CACHE.get(str(p))
            if c and c[0] == mt:
                h, comp_h = c[1], c[2]
            else:
                if npz.exists():
                    h = hashlib.sha256(npz.read_bytes()).hexdigest()
                comp_h = _compiled_hash_from_dir(p, meta)
                _HASH_CACHE[str(p)] = (mt, h, comp_h)
            out.append({"version": p.name, "feature_version": meta.get("feature_version"), "schema_fingerprint": meta.get("schema_fingerprint"),
                        "training_origin": ((meta.get("dataset") or {}).get("provenance") or {}).get("origin"),
                        "evaluation_origins": sorted({str((v or {}).get("origin")) for v in ev.values()}) if isinstance(ev, dict) else [],
                        "int8_sha256": h, "compiled_model_hash": comp_h, "model_hash": comp_h[:16] if comp_h else None,
                        "physically_calibrated": bool((meta.get("status") or {}).get("physically_calibrated"))})
        except Exception as e:                                   # one broken artifact must not hide the others
            out.append({"version": p.name, "error": f"{type(e).__name__}: {e}"})
    return out


# ---------------------------------------------------------------------------------------------------------------------------------------- levels
def _lvl(i: str, key: str, title: str, status: str, reason: str, evidence: Optional[Dict[str, Any]] = None, missing: Optional[List[str]] = None) -> Dict[str, Any]:
    d = {"id": i, "key": key, "title": title, "status": status, "reason": reason, "evidence": evidence or {}}
    if missing:
        d["missing"] = missing
    return d


def _edge_extras(e: Dict[str, Any]) -> Dict[str, Any]:
    """Optional identity/resource fields a future edge frame may carry; reported only when present."""
    keys = ("model_hash", "model_sha256", "quantization", "ram_bytes", "flash_bytes", "arena_bytes", "heap_free_bytes", "psram_bytes", "parity")
    return {k: e.get(k) for k in keys if e.get(k) is not None}


def build(snap: Optional[Dict[str, Any]], history_rows: List[Dict[str, Any]], tracked: Dict[str, List[Dict[str, Any]]], models: List[Dict[str, Any]],
          captures: List[Dict[str, Any]], audit: Optional[Dict[str, Any]], mode: str = "PHYSICAL", n: int = 240,
          sim_window: Optional[Dict[str, Any]] = None, now: Optional[float] = None) -> Dict[str, Any]:
    """Assemble the /edge-ai/acoustic answer. Pure: every input is passed in."""
    mode = (mode or "PHYSICAL").upper()
    now = time.time() if now is None else now
    n = max(1, min(int(n), 1800))
    snap = snap or {}
    if mode == "SIMULATION":
        return _build_sim(sim_window, models, captures, audit, now)

    a = snap.get("audio") if isinstance(snap.get("audio"), dict) else None
    handshake = bool(snap.get("handshake"))
    origin = {"physical_device": "PHYSICAL_DEVICE", "device_firmware_simulation": "DEVICE_FIRMWARE_SIMULATION"}.get(snap.get("origin"), "none")
    fw = snap.get("firmware")
    rpm_v = (snap.get("values") or {}).get("rpm") or {}
    rpm = _num(rpm_v.get("value")) if rpm_v.get("valid") and not rpm_v.get("stale") else None

    latest = None
    if a is not None:
        q = AUDIO_QUALITY.get(a.get("quality"), "UNKNOWN")
        recv = _num(a.get("received_unix"))
        latest = {"valid": bool(a.get("valid")), "quality": q, "quality_code": a.get("quality"), "clipping": bool(a.get("clipping")),
                  "rms": _num(a.get("rms")), "dbfs": _num(a.get("dbfs")), "peak": _num(a.get("peak")), "crest_factor": _num(a.get("crest_factor")),
                  "dominant_hz": _num(a.get("dominant_hz")), "spectral_centroid_hz": _num(a.get("spectral_centroid_hz")),
                  "band_low_pct": _num(a.get("band_low_pct")), "band_mid_pct": _num(a.get("band_mid_pct")), "band_high_pct": _num(a.get("band_high_pct")),
                  "received_unix": recv, "age_s": None if recv is None else round(max(0.0, now - recv), 2), "stale": bool(a.get("stale")), "rpm": rpm,
                  "calibration": "uncalibrated dBFS (not dB SPL)"}

    # ---- L1
    if not handshake:
        l1_status, l1_reason = NOT_AVAILABLE, "no device is connected and handshaken"
    elif a is None:
        l1_status, l1_reason = NOT_AVAILABLE, f"the connected firmware ({fw}) has sent no microphone summary frame"
    elif latest["stale"]:
        l1_status, l1_reason = NOT_AVAILABLE, f"the last microphone summary is stale ({latest['age_s']} s old)"
    elif not latest["valid"]:
        l1_status, l1_reason = NOT_AVAILABLE, f"the device reports the microphone reading as invalid (quality {latest['quality']})"
    elif latest["clipping"] or latest["quality"] != "OK":
        l1_status, l1_reason = PARTIAL, f"fresh readings arrive but quality is {latest['quality']}{' with clipping' if latest['clipping'] else ''}"
    else:
        l1_status, l1_reason = AVAILABLE, "fresh, valid microphone summaries arrive from the device (about every 500 ms)"
    live = l1_status in (AVAILABLE, PARTIAL)

    hist = [{"t": r.get("t"), "dbfs": _num(r.get("sound_dbfs")), "rms": _num(r.get("sound_rms")), "dominant_hz": _num(r.get("sound_dom_freq")),
             "centroid_hz": _num(r.get("sound_centroid"))} for r in list(history_rows)[-n:]]
    detail = tracked.get("rows") or []
    spectra = tracked.get("spectra") or []
    detail_rows = [{k: r.get(k) for k in ("t", "peak", "crest_factor", "band_low_pct", "band_mid_pct", "band_high_pct", "clipping", "quality", "rpm")} for r in detail[-n:]]

    # ---- L2
    spectrum = spectra[-1] if spectra else None
    if spectrum is not None and spectrum.get("received_unix") and now - spectrum["received_unix"] > 10:
        spectrum = None
    spec_reason = None if spectrum else (
        f"The deployed firmware ({fw or 'unknown'}) sends acoustic band features only (low/mid/high energy shares, dominant frequency, centroid); "
        "it reports no spectrum array and no raw samples, so no spectrum, spectrogram or FFT can be drawn without inventing data.")
    stats = robust_change(detail, detail[-1] if detail else None) if live else {"available": False, "reason": "needs live acoustic measurements"}
    has_freq = live and latest.get("dominant_hz") is not None and latest.get("band_low_pct") is not None
    if not live:
        l2 = _lvl("L2", "classical_acoustic_intelligence", "Classical acoustic intelligence", NOT_AVAILABLE, "needs live acoustic measurements (level 1)")
    elif not has_freq:
        l2 = _lvl("L2", "classical_acoustic_intelligence", "Classical acoustic intelligence", NOT_AVAILABLE, "the device reports no frequency features")
    else:
        parts = ["dominant frequency, spectral centroid, band split and crest trends are available"]
        parts.append("statistical change detection is active" if stats.get("available") else f"statistical change detection abstains: {stats.get('reason')}")
        parts.append("a device spectrum is available" if spectrum else "no spectrum array is reported by the deployed firmware")
        l2 = _lvl("L2", "classical_acoustic_intelligence", "Classical acoustic intelligence", AVAILABLE if (spectrum and stats.get("available")) else PARTIAL,
                  "; ".join(parts), {"spectrum": bool(spectrum), "statistics": bool(stats.get("available")), "detail_readings": len(detail)})

    levels = [_lvl("L1", "live_acoustic_monitoring", "Live acoustic monitoring", l1_status, l1_reason,
                   {"firmware": fw, "device_identity": snap.get("identity"), "readings_in_history": len(hist), "origin": origin}), l2,
              _l3(captures, audit), _l4(models), _l5(snap, models, now)]
    sg = None
    if len(spectra) >= 2:
        sg = {"rows": [s["db"] for s in spectra[-SPECTRA_MAX:]], "f1": spectra[-1]["f1"], "df": spectra[-1]["df"], "unit": spectra[-1]["unit"]}
    ac_state = None
    if live:
        if latest and (latest.get("clipping") or latest.get("quality") != "OK"):
            ac_state = "warn"
        elif (stats or {}).get("state") in ("CHANGED", "CHANGE_DETECTED"):
            max_z = max((abs(f.get("z") or 0.0) for f in (stats.get("features") or [])), default=0.0)
            ac_state = "crit" if max_z >= 6.0 else "warn"
        else:
            ac_state = "normal"
    op_class = classify_operating_severity(
        rpm=rpm,
        safety_state=snap.get("safety_state") or ((fw or {}).get("state") if isinstance(fw, dict) else None),
        acoustic_status=ac_state,
        online=live,
        rpm_valid=bool(rpm_v.get("valid", True)),
    )
    e_snap = snap.get("edge") if isinstance(snap.get("edge"), dict) else None
    hybrid_context = {
        "classical_acoustic": {
            "level": "L2",
            "status": l2["status"],
            "stats_state": stats.get("state") if isinstance(stats, dict) else None,
            "spectrum_available": spectrum is not None,
        },
        "neural_monitor": {
            "level": "L5",
            "status": levels[4]["status"],
            "execution_source": e_snap.get("execution_source") if e_snap else None,
            "state": S.STATE_NAMES.get(e_snap.get("state_code"), "UNAVAILABLE") if e_snap else "UNAVAILABLE",
            "stale": bool(e_snap.get("stale")) if e_snap else False,
        },
        "merged_into_physical_metrics": False,
        "note": "Classical acoustic, neural unfamiliarity, and physical sensor metrics remain strictly separate.",
    }
    return {"available": live, "mode": mode, "origin": origin if a is not None else "none", "reason": None if live else l1_reason, "provenance": PROVENANCE_DEVICE,
            "firmware": fw, "device_identity": snap.get("identity"), "latest": latest,
            "severity_tier": op_class["tier"], "operating_envelope": operating_envelope_dict(), "operating_classification": op_class,
            "hybrid_context": hybrid_context,
            "history": {"rows": hist, "source": "device model audio history (dBFS, RMS, dominant frequency, centroid)", "n": len(hist)},
            "detail": {"rows": detail_rows, "note": "peak, crest and band shares are sampled on the host when this page polls, so this history can have gaps"},
            "stats": stats, "spectrum": None if spectrum is None else {k: spectrum[k] for k in ("db", "f1", "df", "unit")}, "spectrum_reason": spec_reason,
            "spectrogram": sg, "levels": levels, "pipeline": pipeline(snap, latest, spectrum is not None, captures, models), "advisory": ADVISORY}


def _l3(captures: List[Dict[str, Any]], audit: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    from .lifecycle import readiness
    cats = collections.Counter(c.get("category") for c in captures)
    r = readiness([c for c in captures])
    ev = {"capture_sessions": len(captures), "verified_healthy_sessions": cats.get("verified_healthy", 0), "confirmed_fault_sessions": cats.get("confirmed_fault", 0),
          "unverified_physical_sessions": cats.get("unverified_physical", 0), "excluded_sessions": sum(cats.get(k, 0) for k in ("synthetic", "simulation", "rejected")),
          "verified_healthy_windows": r["have"]["windows"], "speed_regimes": r["have"]["speed_regimes"]}
    missing = list(r["missing"])
    if audit:
        ev["recordings_with_acoustic_summary_physical"] = audit.get("acoustic_summary_physical")
        ev["recordings_with_raw_audio"] = audit.get("with_raw_audio")
        if not audit.get("with_raw_audio"):
            missing.append("raw 1024-sample acoustic windows: existing recordings hold 1 Hz summaries only and cannot train edge_feat_v1")
    else:
        ev["recording_audit"] = "not yet computed (refreshing in the background)"
    missing.append("speed-conditioned captures need a firmware profile with bounded raw capture (Edge-enabled) and operator evidence per session")
    if r["ready"]:
        return _lvl("L3", "neural_candidate_training", "Neural candidate training", AVAILABLE,
                    "enough verified healthy physical captures exist to train a motor-specific candidate (training is an offline, operator-run step)", ev)
    reason = ("no physical raw-window capture exists yet" if not captures else
              f"{len(captures)} capture session(s), {cats.get('verified_healthy', 0)} verified healthy: not enough qualified physical data")
    return _lvl("L3", "neural_candidate_training", "Neural candidate training", NOT_READY, reason, ev, missing)


def _l4(models: List[Dict[str, Any]]) -> Dict[str, Any]:
    ok = [m for m in models if m.get("training_origin") == "physical" and "physical" in (m.get("evaluation_origins") or [])]
    ev = {"registered_models": len(models), "training_origins": ", ".join(sorted({str(m.get("training_origin")) for m in models})) or "none",
          "evaluation_origins": ", ".join(sorted({o for m in models for o in (m.get("evaluation_origins") or [])})) or "none"}
    if ok:
        return _lvl("L4", "validated_neural_intelligence", "Validated neural intelligence", AVAILABLE,
                    f"{', '.join(m['version'] for m in ok)} has reconstruction error measured on physical validation data", ev)
    return _lvl("L4", "validated_neural_intelligence", "Validated neural intelligence", NOT_AVAILABLE,
                "every registered model is synthetic-trained and evaluated on synthetic data only; no reconstruction error on physical validation data exists", ev)


def _l5(snap: Dict[str, Any], models: List[Dict[str, Any]], now: float) -> Dict[str, Any]:
    e = snap.get("edge") if isinstance(snap.get("edge"), dict) else None
    t = ("L5", "physical_embedded_inference", "Physical embedded inference")
    if e is None:
        return _lvl(*t, NOT_AVAILABLE, f"the connected firmware ({snap.get('firmware') or 'none'}) sends no edge inference frames (status.edge is null)")
    src = e.get("execution_source")
    ev = {"execution_source": src, "model_version": e.get("model_version"), "feature_version": e.get("feature_version"),
          "inference_ms": None if e.get("inference_us") is None else e["inference_us"] / 1000.0,
          "feature_ms": None if e.get("feature_us") is None else e["feature_us"] / 1000.0,
          "max_total_ms": None if e.get("max_total_us") is None else e["max_total_us"] / 1000.0,
          "device_identity": snap.get("identity"), **_edge_extras(e)}
    if src != "esp32s3":
        return _lvl(*t, NOT_AVAILABLE, "edge frames come from the firmware's host simulation mode, not the ESP32-S3", ev)
    if e.get("stale"):
        return _lvl(*t, NOT_AVAILABLE, "the last edge frame from the ESP32-S3 is stale", ev)
    m = next((x for x in models if x.get("version") == e.get("model_version")), None)
    if m is None:
        return _lvl(*t, NOT_AVAILABLE, f"the device reports model {e.get('model_version')!r}, which is not a registered artifact: identity unverified", ev)
    if e.get("feature_version") and m.get("feature_version") and e["feature_version"] != m["feature_version"]:
        return _lvl(*t, NOT_AVAILABLE, f"feature version mismatch: device {e['feature_version']} vs artifact {m['feature_version']}", ev)
    dh = e.get("model_hash") or e.get("model_sha256")
    reg_hash = m.get("compiled_model_hash") or m.get("model_hash")
    if dh:
        dh_s = str(dh).strip().lower()
        if not reg_hash:
            return _lvl(*t, NOT_AVAILABLE, "registered artifact has no compiled model hash to verify device identity", ev)
        if len(dh_s) < 16 or not str(reg_hash).lower().startswith(dh_s):
            return _lvl(*t, NOT_AVAILABLE, "the model hash reported by the device does not match the registered artifact", ev)
    ev["hash_verified"] = bool(dh and reg_hash)
    ev["expected_model_hash"] = reg_hash[:16] if reg_hash else None
    ev["training_origin"] = m.get("training_origin")
    notes = [] if dh else ["identity by version and feature version only (the device reports no model hash)"]
    if m.get("training_origin") != "physical":
        notes.append("the model running on the device is synthetic-trained, so its score is not physically validated")
    if not e.get("valid"):
        notes.append("the motor is stopped or below 150 RPM, so on-device inference is not running (no score; not a healthy result)" if e.get("state_code") == 1
                     else "the latest window abstained (no score)")
    return _lvl(*t, AVAILABLE if dh and not notes else PARTIAL, "inference runs on the ESP32-S3 and is reported over the link" + (f"; {'; '.join(notes)}" if notes else ""), ev)


def pipeline(snap: Dict[str, Any], latest: Optional[Dict[str, Any]], has_spectrum: bool, captures: List[Dict[str, Any]], models: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """INMP441 to page, each stage with the live evidence behind its status."""
    hs = bool(snap.get("handshake"))
    fresh = bool(latest and not latest.get("stale"))
    valid = bool(fresh and latest.get("valid"))
    e = snap.get("edge")
    vals = snap.get("values") or {}
    sv = vals.get("sound_dbfs") or {}
    fw = snap.get("firmware")
    st = []

    def add(stage: str, status: str, evidence: str) -> None:
        st.append({"stage": stage, "status": status, "evidence": evidence})

    add("INMP441 microphone and I2S capture (device)", WORKING if valid else (MISSING if not hs else "PARTIAL"),
        f"audio frames valid, quality {latest.get('quality')}" if valid else ("no handshaken device" if not hs else "no fresh valid audio frame"))
    add("On-device acoustic features (RMS, dBFS, peak, crest, dominant, centroid, 3 bands)", WORKING if valid and latest.get("dominant_hz") is not None else MISSING,
        f"dominant {latest.get('dominant_hz')} Hz, centroid {latest.get('spectral_centroid_hz')} Hz" if valid else "no fresh valid features")
    add("Acoustic spectrum array (device)", WORKING if has_spectrum else MISSING,
        "spectrum (asp) frames received" if has_spectrum else f"firmware {fw or 'unknown'} has sent no acoustic spectrum (asp) frame")
    add("Link transport and wire-protocol parsing (audio frames)", WORKING if fresh else MISSING,
        f"last audio frame {latest.get('age_s')} s ago" if fresh else "no fresh audio frame parsed")
    add("Device model values and snapshot (sound_dbfs, sound_rms, sound_dom_freq, sound_centroid, sound_crest)", WORKING if sv.get("valid") and not sv.get("stale") else MISSING,
        f"sound_dbfs={sv.get('value')} ({sv.get('origin')})" if sv else "sound_dbfs absent from status.values")
    add("WebSocket telemetry stream", WORKING if hs else MISSING,
        "by code trace (not observed here): the bridge publishes the full snapshot, audio included, on audio/vib/vsp/edge frames; this page polls /edge-ai/acoustic every 2 s instead")
    add("Recording columns", "PARTIAL",
        "readings.csv has sound_dbfs, sound_rms, sound_dom_freq, sound_centroid, sound_valid; peak, crest, band shares, clipping and quality are not recorded")
    add("Bounded raw acoustic capture", WORKING if captures else NOT_DEPLOYED,
        f"{len(captures)} capture session(s) stored" if captures else "no capture session: needs an Edge-enabled firmware profile on the device")
    add("On-device neural inference (edge frames)", WORKING if (e and e.get("execution_source") == "esp32s3" and not e.get("stale")) else NOT_DEPLOYED,
        "edge frames from the ESP32-S3" if e else f"status.edge is null: firmware {fw or 'unknown'} is not built with TORQVA_EDGE_AI")
    add("Model registry", WORKING if models else MISSING, ", ".join(f"{m.get('version')} ({m.get('training_origin')})" for m in models) or "no artifact")
    add("Edge AI API and page", WORKING, "GET /api/torqva/edge-ai/acoustic answered")
    return st


def _build_sim(w: Optional[Dict[str, Any]], models, captures, audit, now) -> Dict[str, Any]:
    """Simulation mode: the simulator's acoustic summary, labelled SIMULATED. Levels 3-5 can never be reached from simulated input."""
    l3, l4 = _l3(captures, audit), _l4(models)
    l5 = _lvl("L5", "physical_embedded_inference", "Physical embedded inference", NOT_AVAILABLE, "Simulation mode: no physical device inference")
    if not w:
        reason = "no simulation is running"
        return {"available": False, "mode": "SIMULATION", "origin": "none", "reason": reason, "latest": None, "levels": [
            _lvl("L1", "live_acoustic_monitoring", "Live acoustic monitoring", NOT_AVAILABLE, reason),
            _lvl("L2", "classical_acoustic_intelligence", "Classical acoustic intelligence", NOT_AVAILABLE, reason), l3, l4, l5], "pipeline": [],
            "history": {"rows": []}, "detail": {"rows": []}, "stats": None, "spectrum": None, "spectrum_reason": reason, "spectrogram": None, "advisory": ADVISORY}
    ok = bool(w.get("sound_valid"))
    latest = {"valid": ok, "quality": "OK" if ok else "NO_DATA", "clipping": bool(w.get("sound_clipping")), "rms": _num(w.get("sound_rms")), "dbfs": _num(w.get("sound_dbfs")),
              "peak": _num(w.get("sound_peak")), "crest_factor": _num(w.get("sound_crest")), "dominant_hz": _num(w.get("sound_dom_freq")), "spectral_centroid_hz": _num(w.get("sound_centroid")),
              "band_low_pct": _num(w.get("sound_band_low_pct")), "band_mid_pct": _num(w.get("sound_band_mid_pct")), "band_high_pct": _num(w.get("sound_band_high_pct")),
              "rpm": _num(w.get("rpm")), "age_s": None, "stale": False, "calibration": "simulated"}
    lv1 = _lvl("L1", "live_acoustic_monitoring", "Live acoustic monitoring", AVAILABLE if ok else NOT_AVAILABLE,
               "SIMULATED acoustic summary from the simulator (not a physical measurement)" if ok else "the simulated microphone reading is invalid")
    lv2 = _lvl("L2", "classical_acoustic_intelligence", "Classical acoustic intelligence", PARTIAL if ok else NOT_AVAILABLE,
               "SIMULATED band features; the simulator's waveform/FFT are on the signal card and are synthesised, not measured")
    return {"available": ok, "mode": "SIMULATION", "origin": "SIMULATED", "reason": None if ok else "invalid simulated reading",
            "provenance": "SIMULATED: produced by the motor simulator on the host", "latest": latest,
            "severity_tier": classify_operating_severity(rpm=_num(w.get("rpm")), acoustic_status="warn" if w.get("sound_clipping") else "normal", online=ok)["tier"] if ok else "UNAVAILABLE",
            "operating_envelope": operating_envelope_dict(),
            "history": {"rows": [], "source": "simulation"},
            "detail": {"rows": []}, "stats": {"available": False, "reason": "statistical change detection runs only on physical device readings"},
            "spectrum": None, "spectrum_reason": "Simulation mode: see the synthesised spectrum on the signal card (labelled synthesised)", "spectrogram": None,
            "levels": [lv1, lv2, l3, l4, l5], "pipeline": [], "advisory": ADVISORY}


def summarize(full: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Bounded digest of a `build()` result for the intelligence pages (no history, no spectrum arrays, no neural score).

    L1/L2 stay classical device-measured evidence. `embedded_inference` is true only when L5 is available/partial AND execution_source is esp32s3.
    A statistical WITHIN_RANGE is relabelled: it is agreement with this session's recent readings, never proof of health."""
    if not isinstance(full, dict):
        return {"available": False, "reason": "acoustic levels unavailable", "levels": []}
    levels = []
    for lv in full.get("levels") or []:
        d = {k: lv.get(k) for k in ("id", "key", "title", "status")}
        d["reason"] = str(lv.get("reason") or "")[:300]
        if lv.get("id") == "L3":
            d["evidence"] = {k: v for k, v in (lv.get("evidence") or {}).items() if isinstance(v, (int, float, str)) or v is None}
        levels.append(d)
    l5 = next((lv for lv in full.get("levels") or [] if lv.get("id") == "L5"), {})
    e5 = l5.get("evidence") or {}
    embedded = l5.get("status") in (AVAILABLE, PARTIAL) and e5.get("execution_source") == "esp32s3"
    lt = full.get("latest") or None
    st = full.get("stats") or {}
    stats = {"available": bool(st.get("available")), "reason": st.get("reason"), "state": st.get("state"), "speed_regime": st.get("speed_regime"),
             "baseline_rows": st.get("baseline_rows"), "changed_features": [f.get("key") for f in st.get("features") or [] if abs(f.get("z") or 0) >= STATS_Z_LIMIT][:6]}
    if stats["state"] == "WITHIN_RANGE":
        stats["note"] = "Within this session's recent readings only: the baseline is not a verified healthy reference, so this is not a healthy finding."
    return {"available": bool(full.get("available")), "mode": full.get("mode"), "origin": full.get("origin"), "reason": full.get("reason"), "firmware": full.get("firmware"),
            "severity_tier": full.get("severity_tier", "UNAVAILABLE"), "operating_envelope": full.get("operating_envelope") or operating_envelope_dict(),
            "levels": levels, "latest": None if lt is None else {k: lt.get(k) for k in ("dbfs", "quality", "dominant_hz", "spectral_centroid_hz", "age_s", "stale", "valid", "calibration")},
            "stats": stats, "spectrum_available": bool(full.get("spectrum")),
            "embedded": {"embedded_inference": bool(embedded), "execution_source": e5.get("execution_source"), "model_version": e5.get("model_version"),
                         "training_origin": e5.get("training_origin")},
            "advisory": full.get("advisory"), "provenance": full.get("provenance")}
