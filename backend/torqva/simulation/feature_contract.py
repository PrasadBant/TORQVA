"""Feature contract v2 for the simulation datasets (SIMULATED data only; nothing here talks to a device).

`FEATURE_SCHEMA_VERSION` versions the feature set. Every feature has a formula, a source sensor, a physical-path equivalent (what the real rig's
telemetry path can supply) and a rule for invalid / missing input. A feature with no physical equivalent is flagged `sim_only` and is excluded from
any model that is meant to run on the physical path.

Two layers:
  * generation-time extras (`EXTRA_COLUMNS`): values that need the engine's raw sensor streams (kurtosis of the 800 Hz accelerometer, the
    1 s INA219 spread, the audio zero-crossing rate, ...) are computed while the dataset is generated and stored in `features_ext.csv`
    (opt-in: DatasetSpec.extra_features). They cannot be recomputed afterwards because the raw streams are not stored.
  * derived features (`compute_features`): causal functions of the telemetry row and the extras (no look-ahead, no ground truth, no time index,
    no scenario or noise-scale information). Cached as numpy .npz keyed by dataset content hash + schema version (numpy only; no scikit-learn).

Inputs that must NEVER reach a model: absolute `t`, experiment id, seed, scenario name, noise_scale / noise profile, any label column, any
simulation-internal state (true rpm, fault level, load torque). Estimating the noise level from the signal (for example from `vhf`) is allowed.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

FEATURE_SCHEMA_VERSION = "tqv_feat_v2"

# --------------------------------------------------------------------------------------------- generation-time extras
EXTRA_COLUMNS = ("t", "vib_peak", "vband0", "vband1", "vband2", "vband3", "vband4", "vband5", "vband6", "vband7", "adxl_kurt", "adxl_axis_ratio",
                 "ina_i_std", "ina_v_std", "sound_rms", "sound_peak", "sound_crest", "sound_dom_freq", "sound_centroid", "sound_band_low_pct",
                 "sound_band_mid_pct", "sound_band_high_pct", "audio_kurt", "audio_zcr", "hall_pulses")


def _kurt(x: np.ndarray) -> Optional[float]:
    x = np.asarray(x, float)
    if x.size < 8:
        return None
    x = x - x.mean()
    m2 = float((x * x).mean())
    if m2 < 1e-18:
        return None
    return float((x ** 4).mean() / (m2 * m2) - 3.0)


def _r(v: Any, nd: int = 6) -> Any:
    if v is None:
        return None
    f = float(v)
    return round(f, nd) if math.isfinite(f) else None


def extra_features(sim: Any, w: Any) -> Dict[str, Any]:
    """Extras of the window just generated (`w`), from the engine's raw streams `sim.samples()`. A missing stream gives None, never a made-up value."""
    s = sim.samples() or {}
    out: Dict[str, Any] = {c: None for c in EXTRA_COLUMNS}
    out["t"] = _r(w.t)
    out["vib_peak"] = _r(getattr(w, "vib_peak", None))
    spec = tuple(getattr(w, "vib_spectrum", ()) or ())
    for k in range(8):
        out[f"vband{k}"] = _r(spec[k]) if k < len(spec) else None
    ad = s.get("adxl345") or {}
    if all(k in ad for k in ("x", "y", "z")) and bool(getattr(w, "valid", True)):
        axes = [np.asarray(ad[k], float) - float(np.mean(ad[k])) for k in ("x", "y", "z")]
        var = [float(np.mean(a * a)) for a in axes]
        kk = int(np.argmax(var))
        out["adxl_kurt"] = _r(_kurt(axes[kk]))
        tot = sum(var)
        out["adxl_axis_ratio"] = _r(max(var) / tot) if tot > 1e-18 else None
    ina = s.get("ina219") or {}
    if "current_a" in ina and len(ina["current_a"]) > 2:
        out["ina_i_std"] = _r(np.std(np.asarray(ina["current_a"], float)))
        out["ina_v_std"] = _r(np.std(np.asarray(ina["voltage_v"], float)))
    for k in ("sound_rms", "sound_peak", "sound_crest", "sound_dom_freq", "sound_centroid", "sound_band_low_pct", "sound_band_mid_pct", "sound_band_high_pct"):
        if getattr(w, "sound_valid", True):
            out[k] = _r(getattr(w, k, None))
    mic = s.get("inmp441") or {}
    if "x" in mic and getattr(w, "sound_valid", True):
        x = np.asarray(mic["x"], float)
        out["audio_kurt"] = _r(_kurt(x))
        xc = x - x.mean()
        out["audio_zcr"] = _r(float(np.mean(np.signbit(xc[:-1]) != np.signbit(xc[1:])))) if x.size > 2 else None
    out["hall_pulses"] = int(getattr(w, "hall_pulses", 0))
    return out


# --------------------------------------------------------------------------------------------- the contract table
@dataclass(frozen=True)
class FeatureDef:
    name: str
    formula: str
    source: str                 # sensor or host
    physical: str               # the physical-path equivalent, or why there is none
    sim_only: bool              # True: no physical-path equivalent; excluded from physical-path models
    missing: str                # availability / staleness / invalid handling


def _f(name: str, formula: str, source: str, physical: str, sim_only: bool = False, missing: str = "") -> FeatureDef:
    return FeatureDef(name, formula, source, physical, sim_only, missing)


_HALL = "valid Hall reading; NaN when the window is invalid or the Hall is stalled (<60 rpm): no zero fill"
_INA = "NaN when the window is invalid or the INA219 dropped out; a stale (>2 s) physical reading is UNAVAILABLE, never carried forward"
_ADXL = "NaN when the ADXL345 is invalid or dropped out (window.valid false); the physical device flags a stale vibration frame after 2.5 s"
_MIC = "NaN when sound_valid is false (INMP441 dropout or no signal)"
_DS = "NaN when the DS18B20 is invalid; physical stale limit 5 s"

FEATURES: Tuple[FeatureDef, ...] = (
    _f("rpm", "Hall speed, rpm", "hall", "telemetry `rpm` (MEASURED)", missing=_HALL),
    _f("rpm_err_rel", "(rpm - setpoint) / setpoint when driven and setpoint > 0, else NaN", "hall+host", "telemetry rpm with the commanded setpoint (COMMANDED)",
       missing="NaN when setpoint <= 0 or rpm missing"),
    _f("driven", "closed-loop drive active (1) or not (0)", "host", "command state of the control path", missing="always available"),
    _f("duty", "PWM duty, percent", "firmware", "telemetry `duty` (MEASURED by the firmware)", missing="NaN when the window is invalid"),
    _f("voltage", "INA219 bus voltage, V", "ina219", "telemetry `voltage` (MEASURED)", missing=_INA),
    _f("current", "INA219 current, A", "ina219", "telemetry `current` (MEASURED)", missing=_INA),
    _f("power", "voltage x current, W", "ina219", "DERIVED by the backend from voltage and current", missing=_INA),
    _f("i_per_krpm", "current / max(rpm, 1) x 1000", "ina219+hall", "DERIVED from current and rpm", missing="NaN when either input is NaN"),
    _f("duty_per_krpm", "duty / max(rpm, 1) x 1000", "firmware+hall", "DERIVED from duty and rpm", missing="NaN when either input is NaN"),
    _f("housing", "DS18B20 housing temperature, degC", "ds18b20", "telemetry `housing` (MEASURED)", missing=_DS),
    _f("temp_rise", "housing - ambient", "ds18b20", "DERIVED; the physical rig has one DS18B20, `ambient` is a host/last-known value in simulation only",
       missing="NaN when housing missing"),
    _f("housing_slope_30s", "least-squares slope of housing over the last 30 windows, degC/s (causal)", "ds18b20", "DERIVED from the housing history",
       missing="NaN until 10 valid windows exist"),
    _f("vib_rms", "RMS of the dynamic ADXL345 vector over the 1 s window, g", "adxl345", "device vibration frame `rms_g` (MEASURED; 400 Hz FIFO on the rig, 800 Hz in simulation)",
       missing=_ADXL),
    _f("v1x", "amplitude of the 1x shaft order, g", "adxl345", "device order amplitude vib_o1 (DERIVED on the device)", missing=_ADXL),
    _f("v2x", "amplitude of the 2x order, g", "adxl345", "device order amplitude vib_o2", missing=_ADXL),
    _f("v3x", "amplitude of the 3x order, g", "adxl345", "device order amplitude vib_o3", missing=_ADXL),
    _f("vhf", "band RMS 150 Hz to Nyquist, g", "adxl345", "no device field of this name; NOT VERIFIED as available (the device ships a spectrum, from which a band RMS can be summed)", missing=_ADXL),
    _f("v1x_ratio", "v1x / vib_rms", "adxl345", "DERIVED from device order amplitudes and rms", missing="NaN when vib_rms < 1e-4"),
    _f("vhf_ratio", "vhf / vib_rms", "adxl345", "DERIVED", missing="NaN when vib_rms < 1e-4"),
    _f("vib_crest", "peak / RMS of the window", "adxl345", "device vibration frame `crest` (MEASURED)", missing=_ADXL),
    _f("vib_peak", "peak of the dynamic vector, g", "adxl345", "device vibration frame `peak_g` (MEASURED)", missing=_ADXL),
    _f("vib_dom_freq_order", "dominant frequency / (rpm / 60): the dominant order", "adxl345+hall", "DERIVED from device `dominant_hz` and rpm", missing="NaN when rpm < 60 or the frame is invalid"),
    _f("vband0..vband7", "Hann-window band RMS over the engine's 8 spectrum bands, g (edges SPEC_EDGES_HZ in simulation/sensors.py)", "adxl345",
       "device spectrum frame (first_hz, step_hz, rms_mg) can be re-binned; the simulation's band edges are NOT VERIFIED equal to a re-binned device spectrum", missing=_ADXL),
    _f("adxl_kurt", "excess kurtosis of the highest-variance dynamic axis over the window's 800 samples", "adxl345", "NO: the device ships windowed features and a spectrum, never the raw samples",
       sim_only=True, missing=_ADXL),
    _f("adxl_axis_ratio", "variance of the dominant axis / total dynamic variance", "adxl345", "NO: needs the raw three-axis samples", sim_only=True, missing=_ADXL),
    _f("ina_i_std", "standard deviation of the 100 Hz INA219 current samples in the window, A", "ina219", "NO: the device ships a per-window value", sim_only=True, missing=_INA),
    _f("ina_v_std", "standard deviation of the 100 Hz bus-voltage samples in the window, V", "ina219", "NO: the device ships a per-window value", sim_only=True, missing=_INA),
    _f("sound_dbfs", "20 log10(RMS) of the audio window, dBFS (uncalibrated)", "inmp441", "telemetry `sound_dbfs` (MEASURED, dBFS not dB SPL)", missing=_MIC),
    _f("sound_rms", "linear RMS of the audio window", "inmp441", "telemetry `sound_rms`", missing=_MIC),
    _f("sound_crest", "peak / RMS of the audio window", "inmp441", "telemetry `sound_crest`", missing=_MIC),
    _f("sound_dom_freq", "dominant audio frequency, Hz", "inmp441", "telemetry `sound_dom_freq`", missing=_MIC),
    _f("sound_centroid", "audio spectral centroid, Hz", "inmp441", "telemetry `sound_centroid`", missing=_MIC),
    _f("sound_band_low_pct", "share of audio power in the low band, percent", "inmp441", "NOT VERIFIED: the physical audio path reports 14 edge_feat_v1 bands (edge_ai/features.py), not these 3 shares",
       sim_only=True, missing=_MIC),
    _f("sound_band_mid_pct", "share of audio power in the mid band, percent", "inmp441", "as sound_band_low_pct", sim_only=True, missing=_MIC),
    _f("sound_band_high_pct", "share of audio power in the high band, percent", "inmp441", "as sound_band_low_pct", sim_only=True, missing=_MIC),
    _f("audio_kurt", "excess kurtosis of the decimated (<= 4000 samples) audio window", "inmp441", "PARTIAL: edge_feat_v1 has a kurtosis of a 1024-sample 16 kHz window; the simulation decimates, so the two are not the same quantity",
       sim_only=True, missing=_MIC),
    _f("audio_zcr", "zero-crossing rate of the decimated audio window", "inmp441", "PARTIAL: edge_feat_v1 has zcr of a 1024-sample window; not the same quantity", sim_only=True, missing=_MIC),
    _f("hall_pulses", "Hall pulses counted in the window", "hall", "telemetry pulse counter; NOT VERIFIED as exposed per window", missing="0 when stalled (a real count, not missing)"),
    _f("roll_mean_vib_rms_10s", "mean of vib_rms over the last 10 windows (causal)", "adxl345", "DERIVED from history", missing="NaN until 3 valid windows in the last 10"),
    _f("roll_std_current_10s", "std of current over the last 10 windows (causal)", "ina219", "DERIVED from history", missing="NaN until 3 valid windows in the last 10"),
    _f("roll_std_rpm_10s", "std of rpm over the last 10 windows (causal)", "hall", "DERIVED from history", missing="NaN until 3 valid windows in the last 10"),
    _f("age_valid_s", "seconds since the last valid window (0 when this window is valid); a stale-data indicator, not a physical measurement", "host",
       "DERIVED from receive times", missing="always available"),
)

FORBIDDEN_MODEL_INPUTS = ("t", "experiment_id", "seed", "scenario", "scenario_id", "name", "noise_scale", "noise_profile", "split", "class", "label", "fault_kinds",
                          "fault_active", "hypothesis", "fault_level_max", "active_faults", "true_rpm", "load_torque_nm", "motor_config", "engine_params", "profile",
                          "severity", "step")

DERIVED_NAMES: Tuple[str, ...] = (
    "rpm", "rpm_err_rel", "driven", "duty", "voltage", "current", "power", "i_per_krpm", "duty_per_krpm", "housing", "temp_rise", "housing_slope_30s", "vib_rms", "v1x", "v2x", "v3x",
    "vhf", "v1x_ratio", "vhf_ratio", "vib_crest", "vib_peak", "vib_dom_freq_order", "vband0", "vband1", "vband2", "vband3", "vband4", "vband5", "vband6", "vband7", "adxl_kurt",
    "adxl_axis_ratio", "ina_i_std", "ina_v_std", "sound_dbfs", "sound_rms", "sound_crest", "sound_dom_freq", "sound_centroid", "sound_band_low_pct", "sound_band_mid_pct",
    "sound_band_high_pct", "audio_kurt", "audio_zcr", "hall_pulses", "roll_mean_vib_rms_10s", "roll_std_current_10s", "roll_std_rpm_10s", "age_valid_s")

_SIM_ONLY_NAMES = {"adxl_kurt", "adxl_axis_ratio", "ina_i_std", "ina_v_std", "sound_band_low_pct", "sound_band_mid_pct", "sound_band_high_pct", "audio_kurt", "audio_zcr"}
SIM_ONLY = tuple(n for n in DERIVED_NAMES if n in _SIM_ONLY_NAMES)
PHYSICAL_PATH = tuple(n for n in DERIVED_NAMES if n not in _SIM_ONLY_NAMES)
EXTRA_NEEDED = ("vib_peak", "vband0", "adxl_kurt", "ina_i_std", "sound_rms", "audio_kurt", "hall_pulses")


def contract_hash() -> str:
    body = {"schema": FEATURE_SCHEMA_VERSION, "names": list(DERIVED_NAMES), "extras": list(EXTRA_COLUMNS), "sim_only": list(SIM_ONLY),
            "defs": [(f.name, f.formula, f.source, f.sim_only) for f in FEATURES]}
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------------------------- derived features
def _num(r: Dict[str, Any], k: str) -> float:
    v = r.get(k)
    try:
        return float(v) if v is not None else float("nan")
    except (TypeError, ValueError):
        return float("nan")


def compute_features(rows: Sequence[Dict[str, Any]], ext_rows: Optional[Sequence[Dict[str, Any]]] = None) -> Tuple[np.ndarray, np.ndarray]:
    """Features of ONE experiment, in time order. `rows` are telemetry rows (delivered windows); `ext_rows` the extras rows of the same experiment
    (joined on t; when None the extras-only features are NaN). Returns (X float64 [n, len(DERIVED_NAMES)], valid bool [n]) where valid is the
    window-level validity flag. Causal: row i uses rows <= i only. Never reads t as a feature (t is used only to join the extras)."""
    n = len(rows)
    ix = {k: i for i, k in enumerate(DERIVED_NAMES)}
    X = np.full((n, len(DERIVED_NAMES)), np.nan)
    valid = np.zeros(n, bool)
    ext_by_t: Dict[float, Dict[str, Any]] = {}
    if ext_rows is not None:
        ext_by_t = {round(float(e["t"]), 3): e for e in ext_rows if e.get("t") is not None}
    hist_h: List[float] = []
    hist_v: List[float] = []
    hist_i: List[float] = []
    hist_r: List[float] = []
    last_valid_idx = -1
    for j, r in enumerate(rows):
        ok = bool(r.get("valid", True))
        valid[j] = ok
        if ok:
            last_valid_idx = j
        X[j, ix["age_valid_s"]] = float(j - last_valid_idx) if last_valid_idx >= 0 else float("nan")
        X[j, ix["driven"]] = 1.0 if r.get("driven") else 0.0
        if not ok:
            hist_h.append(float("nan")); hist_v.append(float("nan")); hist_i.append(float("nan")); hist_r.append(float("nan"))
            continue
        rpm, sp, duty = _num(r, "rpm"), _num(r, "setpoint"), _num(r, "duty")
        cur, vol, pw, hs, amb = _num(r, "current"), _num(r, "voltage"), _num(r, "power"), _num(r, "housing"), _num(r, "ambient")
        X[j, ix["rpm"]] = rpm
        if r.get("driven") and sp > 0 and np.isfinite(rpm):
            X[j, ix["rpm_err_rel"]] = (rpm - sp) / sp
        X[j, ix["duty"]], X[j, ix["voltage"]], X[j, ix["current"]], X[j, ix["power"]], X[j, ix["housing"]] = duty, vol, cur, pw, hs
        X[j, ix["i_per_krpm"]] = cur / max(rpm, 1.0) * 1000.0
        X[j, ix["duty_per_krpm"]] = duty / max(rpm, 1.0) * 1000.0
        X[j, ix["temp_rise"]] = hs - amb
        vr = _num(r, "vib_rms")
        for k in ("vib_rms", "v1x", "v2x", "v3x", "vhf", "vib_crest"):
            X[j, ix[k]] = _num(r, k)
        if np.isfinite(vr) and vr >= 1e-4:
            X[j, ix["v1x_ratio"]] = _num(r, "v1x") / vr
            X[j, ix["vhf_ratio"]] = _num(r, "vhf") / vr
        dom = _num(r, "vib_dom_freq")
        if np.isfinite(rpm) and rpm >= 60.0 and np.isfinite(dom):
            X[j, ix["vib_dom_freq_order"]] = dom / (rpm / 60.0)
        if r.get("sound_valid", True):
            for k in ("sound_dbfs",):
                X[j, ix[k]] = _num(r, k)
        e = ext_by_t.get(round(_num(r, "t"), 3)) if ext_by_t else None
        if e is not None:
            for k in ("vib_peak", "vband0", "vband1", "vband2", "vband3", "vband4", "vband5", "vband6", "vband7", "adxl_kurt", "adxl_axis_ratio", "ina_i_std",
                      "ina_v_std", "hall_pulses"):
                X[j, ix[k]] = _num(e, k)
            if r.get("sound_valid", True):
                for k in ("sound_rms", "sound_crest", "sound_dom_freq", "sound_centroid", "sound_band_low_pct", "sound_band_mid_pct", "sound_band_high_pct",
                          "audio_kurt", "audio_zcr"):
                    X[j, ix[k]] = _num(e, k)
        hist_h.append(hs); hist_v.append(vr); hist_i.append(cur); hist_r.append(rpm)
        h = np.asarray(hist_h[-30:], float)
        m = np.isfinite(h)
        if m.sum() >= 10:
            tt = np.arange(len(h), dtype=float)[m]
            X[j, ix["housing_slope_30s"]] = float(np.polyfit(tt, h[m], 1)[0])
        for src, nm, fn in ((hist_v, "roll_mean_vib_rms_10s", np.mean), (hist_i, "roll_std_current_10s", np.std), (hist_r, "roll_std_rpm_10s", np.std)):
            a = np.asarray(src[-10:], float)
            a = a[np.isfinite(a)]
            if a.size >= 3:
                X[j, ix[nm]] = float(fn(a))
    return X, valid


# --------------------------------------------------------------------------------------------- npz cache
def cache_path(cache_dir: Any, content_hash: str, schema_version: str = FEATURE_SCHEMA_VERSION) -> Path:
    return Path(cache_dir) / f"features_{content_hash[:16]}_{schema_version}.npz"


def build_feature_cache(dataset_dir: Any, cache_dir: Any, *, ids: Optional[Sequence[str]] = None, force: bool = False, guarded_ok: bool = False) -> Path:
    """Compute the features of every experiment (or `ids`) of a stored dataset and cache them as one .npz, keyed by the manifest content hash and
    the feature schema version. Contents per experiment e: `<e>/X` float32, `<e>/t` float64 (the join key and nothing else; do not feed it to a model),
    `<e>/valid` bool; plus `names` (the column order) and a JSON `meta` entry. Reuses an existing file whose key matches."""
    from torqva.simulation import datasets as ds
    d = Path(dataset_dir)
    ds._check_guard(d, guarded_ok)                      # a frozen held-out dataset is not featurised outside the final run
    man = ds.load_manifest(d, verify=False)
    path = cache_path(cache_dir, man["content_hash"])
    if path.is_file() and not force and ids is None:
        return path
    want = list(ids) if ids is not None else [e["experiment_id"] for e in man["experiments"]]
    rows: Dict[str, List[Dict[str, Any]]] = {e: [] for e in want}
    ws = set(want)
    for r in ds.read_telemetry(d, guarded_ok=guarded_ok):
        if r["experiment_id"] in ws:
            rows[r["experiment_id"]].append(r)
    ext: Dict[str, List[Dict[str, Any]]] = {}
    if (d / "features_ext.csv").is_file():
        for r in ds.read_csv(d / "features_ext.csv"):
            if r["experiment_id"] in ws:
                ext.setdefault(r["experiment_id"], []).append(r)
    arrays: Dict[str, np.ndarray] = {}
    for e in want:
        X, valid = compute_features(rows[e], ext.get(e) if ext else None)
        arrays[f"{e}/X"] = X.astype(np.float32)
        arrays[f"{e}/t"] = np.array([float(r["t"]) for r in rows[e]])
        arrays[f"{e}/valid"] = valid
    meta = {"schema_version": FEATURE_SCHEMA_VERSION, "contract_hash": contract_hash(), "dataset_content_hash": man["content_hash"],
            "dataset_id": man["dataset_id"], "extras_present": bool(ext), "n_experiments": len(want), "partial": ids is not None}
    out = path if ids is None else path.with_name(path.stem + "_partial.npz")
    Path(cache_dir).mkdir(parents=True, exist_ok=True)
    np.savez(out, names=np.array(DERIVED_NAMES), meta=np.array(json.dumps(meta)), **arrays)
    return out


def load_feature_cache(path: Any, *, expect_hash: Optional[str] = None) -> Dict[str, Any]:
    """Load a feature cache. Verifies the schema version (and the dataset content hash when `expect_hash` is given). Returns
    {"names": [...], "meta": {...}, "exp": {eid: {"X", "t", "valid"}}}."""
    z = np.load(path, allow_pickle=False)
    meta = json.loads(str(z["meta"]))
    if meta["schema_version"] != FEATURE_SCHEMA_VERSION or meta["contract_hash"] != contract_hash():
        raise ValueError(f"feature cache {path} was built with another feature schema ({meta['schema_version']}); rebuild it")
    if expect_hash is not None and meta["dataset_content_hash"] != expect_hash:
        raise ValueError("feature cache belongs to another dataset content hash")
    exp: Dict[str, Dict[str, np.ndarray]] = {}
    for k in z.files:
        if "/" in k:
            e, part = k.split("/", 1)
            exp.setdefault(e, {})[part] = z[k]
    return {"names": [str(n) for n in z["names"]], "meta": meta, "exp": exp}
