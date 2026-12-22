"""Page 7 — Continuous Intelligence: evidence qualification, dataset registry, drift monitoring, candidate training, model governance.

Owns (and only owns): learning-evidence qualification, session-grouped dataset registry, drift monitoring, bounded cancellable training jobs, the
model registry (candidate -> validated -> active, rollback), champion/challenger comparison and passive shadow evaluation. It does NOT detect (Page 2),
forecast (Page 3), recommend (Page 4), investigate (Page 5), verify recovery (Page 6) or benchmark the whole system (Page 8). It reuses:
  * the recording audit manifest (``recordings.py``) for provenance and per-use exclusion,
  * the Page 6 contract ``page7-recovery-learning-evidence-v1`` (read only; its ``eligible_for_physical_model_training`` / ``auto_retrain_permitted``
    are never overridden),
  * ``DiagnosticsService._history()`` for the live telemetry window (read only).

Trainable family implemented here: ``robust_reference`` — per-speed-bin median/MAD of electrical signals learned from healthy, driven, steady windows.
It is a *reference model*, not a competing anomaly detector: it exposes ``score_rows`` so Page 2 / Page 8 can consume it, and nothing is rewired
automatically. No code path here writes to the device, changes a limit or touches firmware (tests assert zero bridge writes).

Scientific rules enforced in code:
  * splits are by SESSION (never by window), deterministic from the session id and a seed, and recorded in a split manifest;
  * preprocessing (bin edges, medians, MAD) is fitted on TRAIN only; the alarm threshold is calibrated on CALIBRATION only; VALIDATION gates activation;
    HOLDOUT is used once, for the champion/challenger comparison;
  * acceptance criteria are constants defined before any candidate is evaluated;
  * with no independently labelled faults, detection recall is UNAVAILABLE; the synthetic-injection sensitivity is labelled SYNTHETIC and is never
    reported as physical accuracy;
  * physical learning needs VERIFIED_PHYSICAL recordings (manifest ``allowed.physical_learning``); there are none today, and the page says so.
"""
from __future__ import annotations

import copy
import csv
import hashlib
import json
import math
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from torqva.intelligence.snapshots import clone, load_json_store, write_json_atomic
from torqva.shared.interpreter import short_turns
from torqva.telemetry.device_state import operating_envelope_dict

ENGINE_VERSION = "continuous-intelligence-v1"
POLICY_VERSION = "p7-policy-v2"   # v2: the sensitivity-regression check applies only when the champion itself is within the false-alarm policy on the holdout
CONTRACT_P6_IN = "page7-recovery-learning-evidence-v1"
SIGNALS = ("current", "voltage", "power")                     # modelled per speed bin (housing temperature is a transient, forecast by Page 3)
PRIMARY = ("rpm", "current", "voltage", "housing")           # must be measured for a window to count
BIN_RPM = 250.0
TASKS = ("healthy_reference", "anomaly_model", "forecast_calibration", "fault_model", "recommendation_outcomes")
MAX_JOBS, MAX_HISTORY, MAX_SHADOW = 100, 300, 50

# Acceptance policy, fixed before any candidate is evaluated (recorded with every validation report).
POLICY = {
    "version": POLICY_VERSION,
    "min_sessions": 4,                    # at least one session per split (train / calibration / validation / holdout)
    "min_rows_per_session": 60,
    "min_duration_s": 30.0,
    "min_valid_fraction": 0.95,
    "min_driven_fraction": 0.80,
    "max_rpm_cv_pct": 8.0,
    "target_false_alarm": 0.01,           # calibration target (per row)
    "max_validation_false_alarm": 0.03,   # validation gate for a candidate
    "injection_sigma": 4.0,               # synthetic sensitivity probe: offset of k robust sigmas on one signal
    "regression_tolerance": 0.005,        # champion/challenger: absolute false-alarm regression tolerated
    "sensitivity_tolerance": 0.02,        # champion/challenger: absolute sensitivity regression tolerated
    "improve_margin_far": 0.005,
    "improve_margin_sens": 0.03,
    "min_bin_rows": 20,
}


def _regime_from_voltage(v: Optional[float]) -> Optional[str]:
    if v is None or not math.isfinite(v):
        return None
    if 0.0 < v <= 15.5:
        return "12V"
    if 16.5 <= v < 26.0:
        return "20V"
    return None


def reference_applicability(
    ref: Optional[Dict[str, Any]],
    mode: str,
    device_id: Optional[str],
    rpm: Optional[float],
    duty: Optional[float],
    voltage: Optional[float] = None,
    supply_profile: Optional[str] = None,
) -> Dict[str, Any]:
    """Pure: may the active Page 7 reference model be used for THIS live frame? Every refusal has a code, so Page 2 falls back (registry reference or
    rolling statistics) and says why. A model is never applied across modes, devices, schemas, supply regimes or speed bins it was not trained on."""
    if not ref:
        return {"applicable": False, "code": "NO_ACTIVE_MODEL", "reason": "no validated reference model is active"}
    want_scope = "PHYSICAL" if mode == "PHYSICAL" else "SIMULATION_RESEARCH"
    if ref.get("mode") != mode or ref.get("scope") != want_scope:
        return {"applicable": False, "code": "SCOPE_MISMATCH", "reason": f"model scope {ref.get('scope')} is not valid in {mode} mode"}
    sch = ref.get("feature_schema") or {}
    if not set(SIGNALS) <= set(sch.get("signals") or []) or float(sch.get("bin_rpm") or 0) != BIN_RPM:
        return {"applicable": False, "code": "SCHEMA_INCOMPATIBLE", "reason": "the model's feature schema is not the one Page 2 reads"}
    devs = ref.get("device_ids") or []
    if mode == "PHYSICAL" and (not devs or not device_id or device_id not in devs):
        return {"applicable": False, "code": "DEVICE_MISMATCH", "reason": f"model trained on {', '.join(devs) or 'no recorded device'}; live device is {device_id or 'unknown'}"}
    if rpm is None or rpm <= 0 or not duty or duty <= 0:
        return {"applicable": False, "code": "MOTOR_NOT_DRIVEN", "reason": "the model describes driven operation; the motor is not driven or speed is not measured"}

    fit = ref.get("fit") or {}
    b_key = str(_bin(rpm))
    bins = fit.get("bins", {})
    live_prof = supply_profile if supply_profile in ("12V", "20V") else _regime_from_voltage(voltage if (voltage is not None and voltage >= 8.0) else None)
    ref_prof = fit.get("supply_profile") or ref.get("supply_profile")
    if ref_prof is None and b_key in bins:
        v_med = ((bins[b_key] or {}).get("voltage") or {}).get("median")
        ref_prof = _regime_from_voltage(float(v_med)) if isinstance(v_med, (int, float)) else None

    if ref_prof == "MIXED":
        by_reg = fit.get("by_regime") or {}
        if live_prof in ("12V", "20V"):
            reg_fit = by_reg.get(live_prof)
            if not reg_fit:
                return {"applicable": False, "code": "VOLTAGE_REGIME_MISMATCH", "reason": f"model has no {live_prof} regime reference"}
            if b_key not in (reg_fit.get("bins") or {}):
                return {"applicable": False, "code": "UNFAMILIAR_SPEED_BIN", "reason": f"{rpm:.0f} rpm is outside the {live_prof} speed bins the model was trained on"}
            return {"applicable": True, "code": "APPLICABLE", "reason": f"active validated model matches mode, device, schema, {live_prof} supply and speed bin"}

    if ref_prof in ("12V", "20V") and live_prof in ("12V", "20V") and ref_prof != live_prof:
        return {"applicable": False, "code": "VOLTAGE_REGIME_MISMATCH", "reason": f"model trained on {ref_prof} supply; live bus is {live_prof}"}

    if b_key not in bins:
        return {"applicable": False, "code": "UNFAMILIAR_SPEED_BIN", "reason": f"{rpm:.0f} rpm is outside the speed bins the model was trained on"}
    return {"applicable": True, "code": "APPLICABLE", "reason": "active validated model matches mode, device, schema and speed bin"}


class LearningError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def _f(x: Any) -> Optional[float]:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _digest(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str, separators=(",", ":")).encode()).hexdigest()


def _median(xs: List[float]) -> float:
    s = sorted(xs)
    n = len(s)
    return s[n // 2] if n % 2 else 0.5 * (s[n // 2 - 1] + s[n // 2])


def _mad_sigma(xs: List[float], med: float) -> float:
    return 1.4826 * _median([abs(x - med) for x in xs]) if xs else 0.0


def _quantile(xs: List[float], q: float) -> float:
    s = sorted(xs)
    if not s:
        return float("nan")
    i = min(len(s) - 1, max(0, int(math.ceil(q * len(s))) - 1))
    return s[i]


def _split_of(session_id: str, seed: int) -> float:
    return int(hashlib.sha256(f"{seed}:{session_id}".encode()).hexdigest()[:8], 16) / 0xFFFFFFFF


def assign_splits(session_ids: List[str], seed: int) -> Dict[str, str]:
    """Deterministic SESSION-level split. Sessions are ranked by a seeded hash and dealt round-robin to
    train, calibration, validation, holdout so that every split gets a session whenever there are >= 4."""
    order = sorted(session_ids, key=lambda s: (_split_of(s, seed), s))
    names = ("train", "calibration", "validation", "holdout")
    out: Dict[str, str] = {}
    for i, s in enumerate(order):
        # first four fill each split once; the remainder go mostly to train (the data-hungry step)
        out[s] = names[i] if i < 4 else ("train" if i % 2 == 0 else names[(i // 2) % 4])
    return out


# --------------------------------------------------------------------------------------------------------------- session reading
_OPTIONAL_CSV_COLS = (
    ("vib_rms", "vib_rms[g]", "vib_rms_valid", False),
    ("vib_peak", "vib_peak[g]", "vib_rms_valid", True),
    ("vib_dom_freq", "vib_dom_freq[Hz]", "vib_rms_valid", True),
    ("vib_o1", "vib_o1[g]", "vib_rms_valid", True),
    ("vib_o2", "vib_o2[g]", "vib_rms_valid", True),
    ("vib_o3", "vib_o3[g]", "vib_rms_valid", True),
    ("sound_dbfs", "sound_dbfs[dBFS]", "sound_valid", False),
    ("sound_dom_freq", "sound_dom_freq[Hz]", "sound_valid", False),
    ("sound_centroid", "sound_centroid[Hz]", "sound_valid", False),
)


def read_session_rows(session_dir: Path, limit: int = 20000) -> List[Dict[str, Any]]:
    """Rows of one recorded session (read only). Values are None unless the recorder marked them valid."""
    p = Path(session_dir) / "readings.csv"
    rows: List[Dict[str, Any]] = []
    try:
        with p.open("r", encoding="utf-8", newline="") as fh:
            rd = csv.DictReader(fh)
            fieldnames = set(rd.fieldnames or ())
            present_opt = [spec for spec in _OPTIONAL_CSV_COLS if spec[1] in fieldnames]
            for r in rd:
                def col(name: str, valid: str, fallback_empty: bool = False) -> Optional[float]:
                    v = _f(r.get(name))
                    vf = r.get(valid, "1")
                    if fallback_empty and vf in (None, ""):
                        vf = "1"
                    ok = vf in ("1", "True", "true")
                    return v if (v is not None and ok) else None
                t = _f(r.get("time_s"))
                if t is None:
                    continue
                row: Dict[str, Any] = {
                    "t": t, "rpm": col("rpm[rpm]", "rpm_valid"), "current": col("current[A]", "current_valid"),
                    "voltage": col("voltage[V]", "voltage_valid"), "housing": col("housing_temp[C]", "housing_temp_valid"),
                    "duty": col("duty[%]", "duty_valid"),
                }
                for key, cname, vname, fb_empty in present_opt:
                    row[key] = col(cname, vname, fallback_empty=fb_empty)
                rows.append(row)
                if len(rows) >= limit:
                    break
    except OSError:
        return []
    for r in rows:
        r["power"] = (r["voltage"] * r["current"]) if (r["voltage"] is not None and r["current"] is not None) else None
    return rows


def fast_window_quality(session_dir: Path, limit: int = 20000) -> Dict[str, Any]:
    """Same numbers as ``window_quality(read_session_rows(...))`` from one streaming pass over the CSV (no per-row dicts). Used for qualification, which
    needs summary figures per recording; training still reads full rows."""
    p = Path(session_dir) / "readings.csv"
    cols = {"t": "time_s", "rpm": "rpm[rpm]", "cur": "current[A]", "volt": "voltage[V]", "hs": "housing_temp[C]", "duty": "duty[%]",
            "vib_rms": "vib_rms[g]", "sound_dbfs": "sound_dbfs[dBFS]"}
    valid = {"rpm": "rpm_valid", "cur": "current_valid", "volt": "voltage_valid", "hs": "housing_temp_valid", "duty": "duty_valid",
             "vib_rms": "vib_rms_valid", "sound_dbfs": "sound_valid"}
    n = complete = driven = 0
    t_first = t_last = None
    mean = m2 = 0.0
    has_vib_rms = False
    has_acoustic = False
    max_rpm: Optional[float] = None
    try:
        with p.open("r", encoding="utf-8", newline="") as fh:
            rd = csv.reader(fh)
            header = next(rd, None)
            if not header:
                return window_quality([])
            ix = {h: i for i, h in enumerate(header)}
            ti = ix.get(cols["t"])
            if ti is None:
                return window_quality([])
            idx = {k: (ix.get(c), ix.get(valid.get(k, ""))) for k, c in cols.items() if k != "t"}

            def val(row: List[str], k: str) -> Optional[float]:
                ci, vi = idx[k]
                if ci is None or ci >= len(row):
                    return None
                if vi is not None and vi < len(row):
                    if row[vi] not in ("1", "True", "true"):
                        return None
                try:
                    v = float(row[ci])
                except ValueError:
                    return None
                return v if math.isfinite(v) else None

            for row in rd:
                if ti >= len(row):
                    continue
                try:
                    t = float(row[ti])
                except ValueError:
                    continue
                if not math.isfinite(t):
                    continue
                n += 1
                if t_first is None:
                    t_first = t
                t_last = t
                rpm, cur, volt, hs, duty = val(row, "rpm"), val(row, "cur"), val(row, "volt"), val(row, "hs"), val(row, "duty")
                if rpm is not None and (max_rpm is None or rpm > max_rpm):
                    max_rpm = rpm
                if not has_vib_rms and val(row, "vib_rms") is not None:
                    has_vib_rms = True
                if not has_acoustic and val(row, "sound_dbfs") is not None:
                    has_acoustic = True
                if rpm is not None and cur is not None and volt is not None and hs is not None:
                    complete += 1
                    if (duty or 0) > 0 and rpm > 0:
                        driven += 1
                        d = rpm - mean
                        mean += d / driven
                        m2 += d * (rpm - mean)
                if n >= limit:
                    break
    except OSError:
        return window_quality([])
    span = (t_last - t_first) if n > 1 else 0.0
    cv = None
    if driven > 1 and mean > 0:
        cv = 100.0 * math.sqrt(m2 / driven) / mean
    return {"rows": n, "duration_s": round(span, 3), "valid_fraction": round(complete / n, 4) if n else 0.0, "driven_fraction": round(driven / n, 4) if n else 0.0,
            "rpm_cv_pct": None if cv is None else round(cv, 3), "driven_rows": driven,
            "has_vib_rms": has_vib_rms, "has_acoustic": has_acoustic, "max_rpm": None if max_rpm is None else round(max_rpm, 1)}


def window_quality(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Pure quality summary of a session window, used by qualification."""
    n = len(rows)
    span = (rows[-1]["t"] - rows[0]["t"]) if n > 1 else 0.0
    complete = [r for r in rows if all(r.get(k) is not None for k in PRIMARY)]
    driven = [r for r in complete if (r.get("duty") or 0) > 0 and (r.get("rpm") or 0) > 0]
    rp = [r["rpm"] for r in driven]
    cv = None
    if len(rp) > 1 and (sum(rp) / len(rp)) > 0:
        m = sum(rp) / len(rp)
        cv = 100.0 * math.sqrt(sum((x - m) ** 2 for x in rp) / len(rp)) / m
    all_rpms = [r["rpm"] for r in rows if r.get("rpm") is not None]
    return {"rows": n, "duration_s": round(span, 3), "valid_fraction": round(len(complete) / n, 4) if n else 0.0,
            "driven_fraction": round(len(driven) / n, 4) if n else 0.0, "rpm_cv_pct": None if cv is None else round(cv, 3), "driven_rows": len(driven),
            "has_vib_rms": any(r.get("vib_rms") is not None for r in rows),
            "has_acoustic": any(r.get("sound_dbfs") is not None for r in rows),
            "max_rpm": round(max(all_rpms), 1) if all_rpms else None}


# --------------------------------------------------------------------------------------------------------------- the robust reference model
def _bin(rpm: float) -> int:
    return int(rpm // BIN_RPM)


def _voltage_regime(vs: List[float]) -> str:
    if not vs:
        return "UNSCOPED"
    med = _median(vs)
    n_12 = sum(1 for v in vs if v <= 15.5)
    n_20 = sum(1 for v in vs if v >= 16.5)
    if n_12 > 0 and n_20 > 0 and min(n_12, n_20) / len(vs) >= 0.05:
        return "MIXED"
    if med <= 15.5:
        return "12V"
    if med >= 16.5:
        return "20V"
    return "MIXED"


def _fit_bins(rows: List[Dict[str, Any]]) -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
    by: Dict[int, Dict[str, List[float]]] = {}
    for r in rows:
        if r.get("rpm") is None or (r.get("duty") or 0) <= 0 or r["rpm"] <= 0:
            continue
        if any(r.get(k) is None for k in SIGNALS):
            continue
        b = by.setdefault(_bin(r["rpm"]), {k: [] for k in SIGNALS})
        for k in SIGNALS:
            b[k].append(r[k])
    bins: Dict[str, Any] = {}
    for b, d in by.items():
        n = len(d["current"])
        if n < POLICY["min_bin_rows"]:
            continue
        ent: Dict[str, Any] = {"n": n}
        for k in SIGNALS:
            med = _median(d[k])
            ent[k] = {"median": med, "sigma": max(_mad_sigma(d[k], med), 1e-6)}
        bins[str(b)] = ent
    ac_bins: Dict[str, Any] = {}
    vib_bins: Dict[str, Any] = {}
    for b in bins:
        driven_b = [r for r in rows if r.get("rpm") is not None and (r.get("duty") or 0) > 0 and r["rpm"] > 0 and str(_bin(r["rpm"])) == b]
        sub = [r for r in driven_b if _f(r.get("sound_dbfs")) is not None]
        if len(sub) >= POLICY["min_bin_rows"]:
            sd = [float(r["sound_dbfs"]) for r in sub]
            med_s = _median(sd)
            ac_entry: Dict[str, Any] = {"n": len(sd), "sound_dbfs": {"median": med_s, "sigma": max(_mad_sigma(sd, med_s), 1.5)}}
            df = [float(r["sound_dom_freq"]) for r in sub if _f(r.get("sound_dom_freq")) is not None]
            if len(df) >= POLICY["min_bin_rows"]:
                med_f = _median(df)
                ac_entry["sound_dom_freq"] = {"median": med_f, "sigma": max(_mad_sigma(df, med_f), 25.0)}
            ac_bins[str(b)] = ac_entry

        vr = [float(r["vib_rms"]) for r in driven_b if _f(r.get("vib_rms")) is not None]
        vp = [float(r["vib_peak"]) for r in driven_b if _f(r.get("vib_peak")) is not None]
        if len(vr) >= POLICY["min_bin_rows"] or len(vp) >= POLICY["min_bin_rows"]:
            vib_entry: Dict[str, Any] = {"n": max(len(vr), len(vp))}
            if len(vr) >= POLICY["min_bin_rows"]:
                med_vr = _median(vr)
                vib_entry["vib_rms"] = {"median": med_vr, "sigma": max(_mad_sigma(vr, med_vr), 1e-4)}
            if len(vp) >= POLICY["min_bin_rows"]:
                med_vp = _median(vp)
                vib_entry["vib_peak"] = {"median": med_vp, "sigma": max(_mad_sigma(vp, med_vp), 1e-4)}
            vib_bins[str(b)] = vib_entry
    return bins, ac_bins, vib_bins


def fit_reference(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Fit per-speed-bin median/MAD on TRAIN rows only (driven and fully measured), grouped by supply regime (12V vs 20V)."""
    valid_rows = [
        r for r in rows
        if r.get("rpm") is not None and (r.get("duty") or 0) > 0 and r["rpm"] > 0 and not any(r.get(k) is None for k in SIGNALS)
    ]
    vs = [float(r["voltage"]) for r in valid_rows]
    sp = _voltage_regime(vs)
    if sp == "MIXED":
        by_regime: Dict[str, Any] = {}
        for reg_name, sub_rows in (
            ("12V", [r for r in valid_rows if float(r["voltage"]) <= 15.5]),
            ("20V", [r for r in valid_rows if float(r["voltage"]) >= 16.5]),
        ):
            r_bins, r_ac, r_vib = _fit_bins(sub_rows)
            if r_bins:
                reg_ent: Dict[str, Any] = {
                    "supply_profile": reg_name,
                    "voltage_median_v": round(_median([float(r["voltage"]) for r in sub_rows]), 2),
                    "bins": r_bins,
                    "rows": sum(b["n"] for b in r_bins.values()),
                }
                if r_ac:
                    reg_ent["optional_acoustic_bins"] = r_ac
                if r_vib:
                    reg_ent["optional_vibration_bins"] = r_vib
                by_regime[reg_name] = reg_ent
        dom = max(by_regime.values(), key=lambda x: x["rows"]) if by_regime else None
        out: Dict[str, Any] = {
            "bin_rpm": BIN_RPM,
            "signals": list(SIGNALS),
            "supply_profile": "MIXED",
            "voltage_median_v": round(_median(vs), 2) if vs else None,
            "bins": dict(dom["bins"]) if dom else {},
            "by_regime": by_regime,
            "mixed_regime_warning": "Mixed 12V and 20V rows detected; grouped separately by supply_profile instead of pooling distributions.",
        }
        if dom and dom.get("optional_acoustic_bins"):
            out["optional_acoustic_bins"] = dict(dom["optional_acoustic_bins"])
        if dom and dom.get("optional_vibration_bins"):
            out["optional_vibration_bins"] = dict(dom["optional_vibration_bins"])
        return out

    bins, ac_bins, vib_bins = _fit_bins(valid_rows)
    out = {"bin_rpm": BIN_RPM, "signals": list(SIGNALS), "supply_profile": sp, "bins": bins}
    if vs:
        out["voltage_median_v"] = round(_median(vs), 2)
    if ac_bins:
        out["optional_acoustic_bins"] = ac_bins
    if vib_bins:
        out["optional_vibration_bins"] = vib_bins
    return out


def score_rows(model: Dict[str, Any], rows: Iterable[Dict[str, Any]]) -> List[Optional[Dict[str, Any]]]:
    """Per-row robust deviation: max |z| over modelled signals, or None when the row is outside the model's validated operating regime
    (not driven, an unmodelled speed bin, or a missing signal). 'Unfamiliar' is reported, never scored as an anomaly."""
    out: List[Optional[Dict[str, Any]]] = []
    bins = model.get("bins", {})
    by_regime = model.get("by_regime") if model.get("supply_profile") == "MIXED" else None
    for r in rows:
        rpm = r.get("rpm")
        if rpm is None or rpm <= 0 or (r.get("duty") or 0) <= 0 or any(r.get(k) is None for k in SIGNALS):
            out.append(None)
            continue
        if by_regime is not None:
            reg = _regime_from_voltage(float(r["voltage"]))
            ent = (by_regime.get(reg) or {}).get("bins", {}).get(str(_bin(rpm))) if reg else None
        else:
            ent = bins.get(str(_bin(rpm)))
        if ent is None:
            out.append(None)
            continue
        zs = {k: (r[k] - ent[k]["median"]) / ent[k]["sigma"] for k in SIGNALS}
        worst = max(zs, key=lambda k: abs(zs[k]))
        out.append({"z": abs(zs[worst]), "signal": worst})
    return out


def far(model: Dict[str, Any], rows: List[Dict[str, Any]], threshold: float) -> Dict[str, Any]:
    sc = [s for s in score_rows(model, rows) if s is not None]
    if not sc:
        return {"rate": None, "n_scored": 0, "n_alarms": 0, "n_rows": len(rows), "coverage": 0.0}
    a = sum(1 for s in sc if s["z"] > threshold)
    return {"rate": a / len(sc), "n_scored": len(sc), "n_alarms": a, "n_rows": len(rows), "coverage": len(sc) / len(rows) if rows else 0.0}


def injection_sensitivity(model: Dict[str, Any], rows: List[Dict[str, Any]], threshold: float, k_sigma: float) -> Dict[str, Any]:
    """SYNTHETIC probe: add k robust sigmas to each modelled signal in turn on otherwise healthy rows and count alarms. A sanity check of
    threshold sensitivity — not a measurement of physical fault-detection accuracy."""
    bins = model.get("bins", {})
    by_regime = model.get("by_regime") if model.get("supply_profile") == "MIXED" else None
    per: Dict[str, Dict[str, int]] = {k: {"n": 0, "hit": 0} for k in SIGNALS}
    for r in rows:
        rpm = r.get("rpm")
        if rpm is None or rpm <= 0 or (r.get("duty") or 0) <= 0 or any(r.get(k) is None for k in SIGNALS):
            continue
        if by_regime is not None:
            reg = _regime_from_voltage(float(r["voltage"]))
            ent = (by_regime.get(reg) or {}).get("bins", {}).get(str(_bin(rpm))) if reg else None
        else:
            ent = bins.get(str(_bin(rpm)))
        if ent is None:
            continue
        for k in SIGNALS:
            z = abs((r[k] + k_sigma * ent[k]["sigma"] - ent[k]["median"]) / ent[k]["sigma"])
            per[k]["n"] += 1
            per[k]["hit"] += 1 if z > threshold else 0
    n = sum(v["n"] for v in per.values())
    return {"scope": "SYNTHETIC_INJECTION", "k_sigma": k_sigma, "rate": (sum(v["hit"] for v in per.values()) / n) if n else None, "n": n,
            "per_signal": {k: (v["hit"] / v["n"] if v["n"] else None) for k, v in per.items()}}


def psi(ref_edges: List[float], ref_props: List[float], values: List[float]) -> Optional[float]:
    """Population stability index of ``values`` against reference proportions over fixed edges (None if too few values)."""
    if len(values) < 30 or not ref_props:
        return None
    counts = [0] * len(ref_props)
    for v in values:
        i = sum(1 for e in ref_edges if v > e)
        counts[min(i, len(counts) - 1)] += 1
    tot = float(sum(counts))
    s = 0.0
    for c, p in zip(counts, ref_props):
        a, e = max(c / tot, 1e-4), max(p, 1e-4)
        s += (a - e) * math.log(a / e)
    return s


def _ref_hist(values: List[float], nb: int = 8) -> Dict[str, Any]:
    edges = [_quantile(values, i / nb) for i in range(1, nb)]
    counts = [0] * nb
    for v in values:
        counts[min(sum(1 for e in edges if v > e), nb - 1)] += 1
    n = float(len(values))
    return {"edges": edges, "props": [c / n for c in counts], "n": len(values)}


# --------------------------------------------------------------------------------------------------------------- engine
class _ModeState:
    def __init__(self) -> None:
        self.datasets: List[Dict[str, Any]] = []
        self.models: List[Dict[str, Any]] = []
        self.jobs: List[Dict[str, Any]] = []
        self.shadow: List[Dict[str, Any]] = []
        self.history: List[Dict[str, Any]] = []
        self.knowledge: List[Dict[str, Any]] = []
        self.active_id: Optional[str] = None
        self.activation_stack: List[Optional[str]] = []
        self.latest_assessment: Optional[Dict[str, Any]] = None
        self.seq = {"ds": 0, "mdl": 0, "job": 0, "sh": 0, "kb": 0}

    def to_dict(self) -> Dict[str, Any]:
        return {"datasets": self.datasets, "models": self.models, "jobs": self.jobs[-MAX_JOBS:], "shadow": self.shadow[-MAX_SHADOW:], "history": self.history[-MAX_HISTORY:],
                "knowledge": self.knowledge[-MAX_HISTORY:], "active_id": self.active_id, "activation_stack": self.activation_stack,
                "latest_assessment": self.latest_assessment, "seq": self.seq}


class ContinuousIntelligenceEngine:
    def __init__(self, diagnostics: Any, wall: Optional[Callable[[], float]] = None, store_path: Optional[Path] = None, sessions_dir: Optional[Path] = None):
        self.diag = diagnostics
        self.wall = wall or time.time
        self._mu = threading.RLock()
        self._modes: Dict[str, _ModeState] = {"PHYSICAL": _ModeState(), "SIMULATION": _ModeState()}
        self._cancel: Dict[str, threading.Event] = {}
        self._threads: Dict[str, threading.Thread] = {}
        self._qcache: Dict[str, Tuple[Any, Dict[str, Any]]] = {}
        self._qual_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
        self._meta_audit_cache: Dict[str, Tuple[Tuple[int, int, int, int], Dict[str, Any], Optional[Dict[str, Any]], Any]] = {}
        self._fallback_audit: Optional[Tuple[Path, Any]] = None
        self._state_cache: Dict[str, Tuple[Any, Dict[str, Any]]] = {}
        self._facts_dirty = False
        self.sessions_dir = Path(sessions_dir) if sessions_dir else None
        env_p = os.environ.get("TORQVA_CONTINUOUS_FILE")
        if store_path is not None:
            self.store_path: Optional[Path] = Path(store_path)
        elif env_p:
            self.store_path = Path(env_p)
        else:
            from torqva.storage_paths import default_store      # no persistence unless the composition root registered a data directory
            self.store_path = default_store("continuous_intelligence.json")
        self._facts_path: Optional[Path] = self.store_path.with_name("p7_session_facts.json") if self.store_path else None
        self._load()
        self._load_facts()

    # ------------------------------------------------------------------ persistence
    @staticmethod
    def _mode(mode: str) -> str:
        m = str(mode or "PHYSICAL").strip().upper()
        if m not in ("PHYSICAL", "SIMULATION"):
            raise LearningError(400, "BAD_MODE", f"Unsupported mode '{mode}'")
        return m

    def _load(self) -> None:
        if self.store_path is None:
            return
        load_json_store(self.store_path, self._apply_stored, reset=lambda: self._modes.update({m: _ModeState() for m in self._modes}),
                        lists=('datasets', 'models', 'jobs', 'shadow', 'history', 'knowledge'), maps=('seq',))

    def _apply_stored(self, raw: Dict[str, Any]) -> None:
        for m in ("PHYSICAL", "SIMULATION"):
            md = (raw.get("modes") or {}).get(m) or {}
            st = self._modes[m]
            st.datasets, st.models = list(md.get("datasets") or []), list(md.get("models") or [])
            st.jobs, st.shadow = list(md.get("jobs") or []), list(md.get("shadow") or [])
            st.history, st.knowledge = list(md.get("history") or []), list(md.get("knowledge") or [])
            st.active_id, st.activation_stack = md.get("active_id"), list(md.get("activation_stack") or [])
            st.latest_assessment = md.get("latest_assessment")
            if st.active_id and any(x.get("id") == st.active_id and x.get("quarantine") for x in st.models):
                st.active_id = None                            # a quarantined model is never the active reference, whatever the file says
            st.seq.update(md.get("seq") or {})
            for j in st.jobs:                                  # a job that was running when the process ended did not finish
                if j.get("status") in ("QUEUED", "RUNNING"):
                    j["status"], j["error"], j["finished_at"] = "FAILED", "interrupted by a backend restart", self.wall()

    def _load_facts(self) -> None:
        """Per-recording quality facts persisted across restarts, valid only while the file's size and mtime are unchanged (recordings are immutable)."""
        if self._facts_path is None or not self._facts_path.exists():
            return
        try:
            raw = json.loads(self._facts_path.read_text(encoding="utf-8"))
            for k, v in (raw.get("facts") or {}).items():
                q = dict(v["quality"])
                q.setdefault("has_vib_rms", False)
                q.setdefault("has_acoustic", False)
                q.setdefault("max_rpm", None)
                self._qcache[k] = (tuple(v["sig"]), {"quality": q, "device_id": None})
        except (OSError, ValueError, TypeError, KeyError):
            self._qcache = {}

    def _flush_facts(self) -> None:
        if self._facts_path is None or not self._facts_dirty:
            return
        try:
            if not write_json_atomic(self._facts_path, {"schema": 1, "facts": {k: {"sig": list(v[0]), "quality": v[1]["quality"]} for k, v in self._qcache.items() if v[0] is not None}}, prefix="torqva_p7f_"):
                return
            self._facts_dirty = False
        except OSError:
            pass

    def _flush(self) -> None:
        if self.store_path is None:
            return
        try:
            self.store_path.parent.mkdir(parents=True, exist_ok=True)
            data = {"schema_version": ENGINE_VERSION, "policy_version": POLICY_VERSION, "saved_at": self.wall(), "modes": {m: s.to_dict() for m, s in self._modes.items()}}
            write_json_atomic(self.store_path, data, prefix="torqva_p7_")
        except OSError:
            pass

    def _log(self, st: _ModeState, event: str, by: str, **kw: Any) -> None:
        st.history.append({"at": self.wall(), "event": event, "by": by, **kw})

    # ------------------------------------------------------------------ evidence qualification
    def _session_roots(self) -> List[Path]:
        if self.sessions_dir is not None:
            return [Path(self.sessions_dir)]
        if getattr(self.diag, "sessions_dir", None) is not None:
            return [Path(self.diag.sessions_dir)]
        try:
            from torqva.telemetry.recording import recorder
            dirs = [Path(d) for d in recorder.all_dirs()]
            if dirs:
                return dirs
        except Exception:  # noqa: BLE001
            pass
        return [self.diag._sessions_dir()]

    def _session_root(self) -> Path:
        return self._session_roots()[0]

    def _resolve_session_dir(self, sid: str) -> Path:
        for root in self._session_roots():
            cand = root / sid
            if cand.is_dir():
                return cand
        return self._session_root() / sid

    _ITER_TTL_S = 2.0

    def _iter_sessions(self, mode: str) -> List[Tuple[Path, Dict[str, Any], Dict[str, Any]]]:
        """Session list with a short TTL so repeated state/count calls do not re-stat every session; a finalized or changed recording shows within the TTL."""
        c = getattr(self, "_iter_cache", None)
        if c is None:
            c = self._iter_cache = {}
        try:
            sig = tuple((str(r), r.stat().st_mtime_ns) for r in self._session_roots() if r.is_dir())     # a new or removed session folder changes the root's mtime
        except OSError:
            sig = None
        hit = c.get(mode)
        if hit and hit[2] == sig and time.monotonic() - hit[0] < self._ITER_TTL_S:
            return list(hit[1])
        out = self._iter_sessions_uncached(mode)
        c[mode] = (time.monotonic(), out, sig)
        return list(out)

    def _iter_sessions_uncached(self, mode: str) -> List[Tuple[Path, Dict[str, Any], Dict[str, Any]]]:
        roots = [r for r in self._session_roots() if r.is_dir()]
        out: List[Tuple[Path, Dict[str, Any], Dict[str, Any]]] = []
        if not roots:
            return out
        audit = self.diag._audit() if (self.sessions_dir is None and len(roots) == 1) else None
        if audit is None:
            roots_key = tuple(str(r) for r in roots)
            if self._fallback_audit is not None and self._fallback_audit[0] == roots_key:
                audit = self._fallback_audit[1]
            else:
                from torqva.intelligence.recordings import RecordingAudit
                audit = RecordingAudit(None, roots)
                self._fallback_audit = (roots_key, audit)
        # Pre-populate audit cache once via incremental index scan to avoid O(N^2) manifest Path.resolve() calls
        if not getattr(audit, "_cache", None) and hasattr(audit, "_scan"):
            try:
                audit._scan()
            except Exception:  # noqa: BLE001
                pass
        seen_names: set = set()
        for base in roots:
            try:
                entries = sorted((e for e in os.scandir(base) if e.is_dir()), key=lambda e: e.name)
            except OSError:
                continue
            for entry in entries:
                if entry.name in seen_names:
                    continue
                d = Path(entry.path)
                mp = d / "session.json"
                rp = d / "readings.csv"
                try:
                    mst = mp.stat()
                except OSError:
                    continue
                seen_names.add(entry.name)
                try:
                    rst = rp.stat()
                    rd_sig = (int(rst.st_mtime_ns), int(rst.st_size))
                except OSError:
                    rd_sig = (0, 0)
                sig = (int(mst.st_mtime_ns), int(mst.st_size), rd_sig[0], rd_sig[1])
                key = entry.path
                cached = self._meta_audit_cache.get(key)
                if cached and cached[0] == sig and cached[3] is audit:
                    meta, cl = cached[1], cached[2]
                    if str(meta.get("mode", "")).upper() != mode:
                        continue
                    if cl is None:
                        cl = audit.lookup(d)
                        self._meta_audit_cache[key] = (sig, meta, cl, audit)
                    out.append((d, meta, cl))
                    continue
                try:
                    meta = json.loads(mp.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if str(meta.get("mode", "")).upper() != mode:
                    self._meta_audit_cache[key] = (sig, meta, None, audit)
                    continue
                cl = audit.lookup(d)
                self._meta_audit_cache[key] = (sig, meta, cl, audit)
                out.append((d, meta, cl))
        return out

    @staticmethod
    def _task_verdicts(mode: str, cl: Dict[str, Any], q: Dict[str, Any], dup_of: Optional[str]) -> Dict[str, Dict[str, Any]]:
        """Per learning task: eligible or not, with every reason. Eligibility is task-specific."""
        scope = "PHYSICAL" if mode == "PHYSICAL" else "SIMULATION_RESEARCH"
        common: List[str] = []
        if mode == "PHYSICAL":
            if cl["class"] != "VERIFIED_PHYSICAL" or not cl["allowed"].get("physical_learning"):
                common.append(f"recording class {cl['class']}: {cl['reason']} (physical learning needs VERIFIED_PHYSICAL)")
            dq = cl.get("dataset_qualification") or {}
            if not dq.get("finalized") or not dq.get("checksums_match"):
                common.append("recording is active, incomplete, mutable, or its finalized checksums do not match")
        else:
            if cl["class"] != "SIMULATION":
                common.append(f"recording class {cl['class']} is not a clean simulation recording")
        if dup_of:
            common.append(f"content duplicates session {dup_of}")
        qual: List[str] = []
        if q["rows"] < POLICY["min_rows_per_session"]:
            qual.append(f"{q['rows']} rows (needs {POLICY['min_rows_per_session']})")
        if q["duration_s"] < POLICY["min_duration_s"]:
            qual.append(f"{q['duration_s']:.0f} s (needs {POLICY['min_duration_s']:.0f} s)")
        if q["valid_fraction"] < POLICY["min_valid_fraction"]:
            qual.append(f"{q['valid_fraction'] * 100:.1f} % rows fully measured (needs {POLICY['min_valid_fraction'] * 100:.0f} %)")
        steady: List[str] = []
        if q["driven_fraction"] < POLICY["min_driven_fraction"]:
            steady.append(f"motor driven in {q['driven_fraction'] * 100:.0f} % of rows (needs {POLICY['min_driven_fraction'] * 100:.0f} %)")
        if q["rpm_cv_pct"] is None or q["rpm_cv_pct"] > POLICY["max_rpm_cv_pct"]:
            steady.append(f"speed CV {q['rpm_cv_pct']} % (limit {POLICY['max_rpm_cv_pct']} %)" if q["rpm_cv_pct"] is not None else "no measured speed while driven")
        out: Dict[str, Dict[str, Any]] = {}
        for t in TASKS:
            why = list(common) + list(qual)
            if t in ("healthy_reference", "anomaly_model"):
                why += steady
                # Stable operation alone does not establish healthy operation: no independent healthy label exists for a bare recording.
                why.append("no independent healthy-state confirmation is attached to this recording; it is a candidate only, validated on held-out sessions")
                eligible = not (common or qual or steady)
                reasons = [] if eligible else why
                out[t] = {"eligible": eligible, "label_status": "CANDIDATE_HEALTHY_UNCONFIRMED", "reasons": reasons or ["clean, measured, steady, driven window; used as an unconfirmed-healthy candidate"]}
            elif t == "forecast_calibration":
                eligible = not (common or qual)
                out[t] = {"eligible": eligible, "label_status": "NOT_REQUIRED", "reasons": (why if not eligible else ["measured series usable for forecast-residual calibration (Page 3 forecast history is still required)"])}
            elif t == "fault_model":
                out[t] = {"eligible": False, "label_status": "NO_INDEPENDENT_FAULT_LABEL", "reasons": why + ["a bare recording carries no independently confirmed fault label"]}
            else:
                out[t] = {"eligible": False, "label_status": "NO_VERIFIED_INTERVENTION", "reasons": why + ["intervention outcomes come only from Page 6 handovers"]}
        for v in out.values():
            v["scope"] = scope
        return out

    def _session_facts(self, d: Path, cl: Dict[str, Any]) -> Dict[str, Any]:
        """Quality facts of one recording, cached on (file size, mtime): recordings are immutable, so the CSV is parsed once, not on every page poll."""
        try:
            st_ = (d / "readings.csv").stat()
            sig = (int(st_.st_size), int(st_.st_mtime_ns))
        except OSError:
            sig = None
        key = str(d)
        hit = self._qcache.get(key)
        if hit and sig is not None and hit[0] == sig:
            return hit[1]
        facts = {"quality": fast_window_quality(d), "device_id": None}
        self._qcache[key] = (sig, facts)
        self._facts_dirty = True
        return facts

    QUALIFY_TTL_S = 5.0
    qualify_cache_in_tests = False                              # tests that exercise the cache itself set this; every other test sees fresh evidence

    def _qualify_ro(self, mode: str) -> Dict[str, Any]:
        """Internal cached qualification lookup (caller must treat returned dict as read-only)."""
        mode = self._mode(mode)
        now = time.monotonic()
        ttl = 0.0 if (os.environ.get("PYTEST_CURRENT_TEST") and not self.qualify_cache_in_tests) else self.QUALIFY_TTL_S
        hit = self._qual_cache.get(mode)
        if hit and now - hit[0] < ttl:
            return hit[1]
        out = self.qualify_fresh(mode)
        self._qual_cache[mode] = (now, out)
        return out

    def qualify(self, mode: str) -> Dict[str, Any]:
        """Evidence qualification, reused for a few seconds: pages poll it and each call otherwise walks every recording folder. A new recording
        or a recovery hand-over shows up within QUALIFY_TTL_S; dataset building and training call ``qualify_fresh`` and never see a stale answer."""
        return clone(self._qualify_ro(mode))

    def qualify_fresh(self, mode: str) -> Dict[str, Any]:
        mode = self._mode(mode)
        sess = self._iter_sessions(mode)
        seen: Dict[str, str] = {}
        records: List[Dict[str, Any]] = []
        for d, meta, cl in sess:
            sha = (cl.get("files", {}).get("readings.csv") or {}).get("sha256")
            dup = seen.get(sha) if sha else None
            if sha and not dup:
                seen[sha] = d.name
            q = self._session_facts(d, cl)["quality"]
            tv = self._task_verdicts(mode, cl, q, dup)
            records.append({"session": d.name, "class": cl["class"], "class_reason": cl["reason"], "device_id": (meta.get("provenance") or {}).get("device_id"),
                            "duration_s": q["duration_s"], "quality": q, "content_sha256": sha, "duplicate_of": dup, "tasks": tv,
                            "rejected": not any(v["eligible"] for v in tv.values())})
        self._flush_facts()
        handovers = self._handovers(mode)
        return {"mode": mode, "policy": POLICY, "sessions": records, "handovers": handovers, "funnel": self._funnel(mode, records, handovers),
                "class_counts": self._class_counts(records)}

    @staticmethod
    def _class_counts(records: List[Dict[str, Any]]) -> Dict[str, int]:
        c: Dict[str, int] = {}
        for r in records:
            c[r["class"]] = c.get(r["class"], 0) + 1
        return c

    def _funnel(self, mode: str, records: List[Dict[str, Any]], handovers: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        n = len(records)
        prov = [r for r in records if (r["class"] == "VERIFIED_PHYSICAL" if mode == "PHYSICAL" else r["class"] == "SIMULATION")]
        qual = [r for r in prov if r["quality"]["valid_fraction"] >= POLICY["min_valid_fraction"] and r["quality"]["rows"] >= POLICY["min_rows_per_session"]
                and r["quality"]["duration_s"] >= POLICY["min_duration_s"]]
        dedup = [r for r in qual if not r["duplicate_of"]]
        elig = [r for r in dedup if r["tasks"]["healthy_reference"]["eligible"]]
        return [{"stage": "Recorded sessions", "count": n, "detail": f"{n} {mode.lower()} recordings found"},
                {"stage": "Provenance accepted", "count": len(prov), "detail": "VERIFIED_PHYSICAL" if mode == "PHYSICAL" else "clean SIMULATION recordings"},
                {"stage": "Quality accepted", "count": len(qual), "detail": "enough rows, duration and fully measured samples"},
                {"stage": "De-duplicated", "count": len(dedup), "detail": "identical readings content counted once"},
                {"stage": "Eligible for reference learning", "count": len(elig), "detail": "driven, steady, healthy-candidate windows"},
                {"stage": "Recovery handovers", "count": len(handovers), "detail": f"{sum(1 for h in handovers if h['p7']['eligible_for_physical_model_training'])} eligible for physical training"}]

    def _handovers(self, mode: str) -> List[Dict[str, Any]]:
        """Page 6 handovers, read only. Page 7 re-evaluates each one against its own task rules; Page 6's flags are never raised here."""
        rec = getattr(self.diag, "recovery", None)
        if rec is None:
            return []
        try:
            hist = rec.history(mode, limit=200)["records"]
        except Exception:                                      # noqa: BLE001 - an unreadable recovery store must not break qualification
            return []
        out, seen = [], {}
        for r in hist:
            try:
                ho = rec.page7_handover(mode, recovery_id=r.get("recovery_id"))
            except Exception:                                  # noqa: BLE001
                continue
            if ho.get("contract_version") != CONTRACT_P6_IN:
                continue
            reasons: List[str] = []
            fp, dup = ho.get("content_fingerprint"), None
            if fp:
                dup = seen.get(fp) or ho.get("duplicate_of")
                seen.setdefault(fp, ho.get("recovery_id"))
            if dup:
                reasons.append(f"duplicate evidence of {dup}")
            if mode != "PHYSICAL":
                reasons.append("simulation evidence is never physical training data")
            if not ho.get("eligible_for_physical_model_training"):
                reasons += [x for x in (ho.get("eligibility_reasons") or [])][:4]
            if str(ho.get("confirmation_provenance", "")).startswith("UNCONFIRMED"):
                reasons.append("fault label is a suspected hypothesis, not an independently confirmed label")
            usable = {"recommendation_outcomes": bool(ho.get("execution_provenance") not in ("OPERATOR_REPORTED", "UNCONFIRMED", None) and not dup and mode == "PHYSICAL"),
                      "healthy_reference": bool(ho.get("eligible_candidate_healthy_reference") and not dup),
                      "fault_model": False}
            out.append({"recovery_id": ho.get("recovery_id"), "handover_id": ho.get("handover_id"), "verdict": ho.get("recovery_verdict"), "incident_id": ho.get("incident_id"),
                        "device_id": ho.get("device_id"), "p7": {k: ho.get(k) for k in ("eligible_for_physical_model_training", "eligible_candidate_healthy_reference", "auto_retrain_permitted",
                                                                                   "learning_suitability", "content_fingerprint", "duplicate_of", "execution_provenance", "confirmation_provenance")},
                        "usable_for": usable, "reasons": reasons or ["accepted for recommendation-outcome experience only"]})
        return out

    # ------------------------------------------------------------------ datasets
    def build_dataset(self, mode: str, user: str, task: str = "healthy_reference", seed: int = 7) -> Dict[str, Any]:
        mode = self._mode(mode)
        if task not in ("healthy_reference", "anomaly_model"):
            raise LearningError(400, "UNSUPPORTED_TASK", f"dataset building is supported for healthy_reference and anomaly_model, not {task}")
        q = self.qualify_fresh(mode)
        elig = [r for r in q["sessions"] if r["tasks"][task]["eligible"] and not r["duplicate_of"]]
        excl = [{"session": r["session"], "class": r["class"], "reasons": r["tasks"][task]["reasons"][:3] if not r["tasks"][task]["eligible"] else ["duplicate"]}
                for r in q["sessions"] if r not in elig][:200]
        with self._mu:
            st = self._modes[mode]
            if len(elig) < POLICY["min_sessions"]:
                rec = {"id": None, "status": "INSUFFICIENT_EVIDENCE", "task": task, "mode": mode, "eligible_sessions": len(elig), "required_sessions": POLICY["min_sessions"],
                       "message": f"{len(elig)} eligible {'verified physical' if mode == 'PHYSICAL' else 'simulation'} sessions; at least {POLICY['min_sessions']} are required so "
                                  "that train, calibration, validation and holdout each contain a whole session.",
                       "excluded": excl, "scope": "PHYSICAL" if mode == "PHYSICAL" else "SIMULATION_RESEARCH"}
                self._log(st, "dataset_refused", user, task=task, eligible=len(elig))
                self._flush()
                return rec
            sids = [r["session"] for r in elig]
            splits = assign_splits(sids, seed)
            by_id = {r["session"]: r for r in elig}
            st.seq["ds"] += 1
            ds = {"id": f"DS-{mode[:3]}-{st.seq['ds']:04d}", "version": 1, "mode": mode, "task": task, "status": "READY", "created_at": self.wall(), "created_by": user,
                  "scope": "PHYSICAL" if mode == "PHYSICAL" else "SIMULATION_RESEARCH", "seed": seed, "policy_version": POLICY_VERSION,
                  "feature_schema": {"signals": list(SIGNALS), "bin_rpm": BIN_RPM, "key": "speed bin"},
                  "label_provenance": "CANDIDATE_HEALTHY_UNCONFIRMED (no independent healthy confirmation); not usable as fault labels",
                  "sessions": sids, "split_manifest": splits, "device_ids": sorted({r["device_id"] for r in elig if r["device_id"]}),
                  "class_distribution": {"healthy_candidate": len(sids)},
                  "coverage": {"rows": sum(r["quality"]["driven_rows"] for r in elig), "duration_s": round(sum(r["duration_s"] for r in elig), 1)},
                  "exclusions": excl, "content_fingerprint": _digest({"s": sorted((s, by_id[s]["content_sha256"]) for s in sids), "splits": splits, "seed": seed}),
                  "applicable_models": []}
            st.datasets.append(ds)
            self._log(st, "dataset_built", user, dataset=ds["id"], sessions=len(sids))
            self._flush()
            return copy.deepcopy(ds)

    # ------------------------------------------------------------------ training jobs
    def start_training(self, mode: str, user: str, dataset_id: Optional[str] = None, seed: int = 7, wait: bool = False) -> Dict[str, Any]:
        mode = self._mode(mode)
        with self._mu:
            st = self._modes[mode]
            ds = next((d for d in reversed(st.datasets) if d["id"] == dataset_id), None) if dataset_id else next((d for d in reversed(st.datasets) if d.get("status") == "READY"), None)
            st.seq["job"] += 1
            jid = f"TJ-{mode[:3]}-{st.seq['job']:04d}"
            job = {"id": jid, "mode": mode, "model_family": "robust_reference", "status": "QUEUED", "created_at": self.wall(), "created_by": user, "seed": seed,
                   "dataset_id": ds["id"] if ds else None, "progress": 0.0, "phase": "queued", "started_at": None, "finished_at": None, "error": None, "model_id": None,
                   "config": {"bin_rpm": BIN_RPM, "signals": list(SIGNALS), "policy": POLICY_VERSION}}
            st.jobs.append(job)
            if ds is None:
                job.update(status="INSUFFICIENT_DATA", finished_at=self.wall(), progress=0.0, phase="done",
                           error="no READY dataset: build one from qualified evidence first (Page 7 needs >= 4 eligible sessions)")
                self._log(st, "training_refused", user, job=jid)
                self._flush()
                return copy.deepcopy(job)
            running = [j for j in st.jobs if j["status"] in ("QUEUED", "RUNNING") and j["id"] != jid]
            if running:
                job.update(status="FAILED", finished_at=self.wall(), error=f"another training job ({running[0]['id']}) is still running; one bounded worker at a time")
                self._flush()
                return copy.deepcopy(job)
            ev = threading.Event()
            self._cancel[jid] = ev
            self._log(st, "training_queued", user, job=jid, dataset=ds["id"])
            self._flush()
        t = threading.Thread(target=self._run_job, args=(mode, jid, ds["id"], seed), name=f"torqva-train-{jid}", daemon=True)
        self._threads[jid] = t
        t.start()
        if wait:
            t.join(timeout=300)
        return self.get_job(mode, jid)

    def cancel_job(self, mode: str, jid: str, user: str) -> Dict[str, Any]:
        mode = self._mode(mode)
        with self._mu:
            j = next((x for x in self._modes[mode].jobs if x["id"] == jid), None)
            if j is None:
                raise LearningError(404, "NOT_FOUND", f"no job {jid}")
            if j["status"] not in ("QUEUED", "RUNNING"):
                raise LearningError(409, "NOT_RUNNING", f"{jid} is {j['status'].lower()}")
            ev = self._cancel.get(jid)
            if ev:
                ev.set()
            self._log(self._modes[mode], "training_cancel_requested", user, job=jid)
        t = self._threads.get(jid)
        if t:
            t.join(timeout=30)
        return self.get_job(mode, jid)

    def get_job(self, mode: str, jid: str) -> Dict[str, Any]:
        with self._mu:
            j = next((x for x in self._modes[self._mode(mode)].jobs if x["id"] == jid), None)
            if j is None:
                raise LearningError(404, "NOT_FOUND", f"no job {jid}")
            return copy.deepcopy(j)

    def _set_job(self, mode: str, jid: str, **kw: Any) -> None:
        with self._mu:
            j = next(x for x in self._modes[mode].jobs if x["id"] == jid)
            j.update(kw)

    def _run_job(self, mode: str, jid: str, dsid: str, seed: int) -> None:
        try:
            with short_turns():
                self._run_job_steps(mode, jid, dsid, seed, self._cancel[jid])
        finally:
            with self._mu:
                self._cancel.pop(jid, None)
                self._threads.pop(jid, None)
                st = self._modes[mode]
                del st.jobs[:-MAX_JOBS], st.history[:-MAX_HISTORY]          # the file keeps this many; so does the process

    def _run_job_steps(self, mode: str, jid: str, dsid: str, seed: int, ev: threading.Event) -> None:
        def cancelled() -> bool:
            if ev.is_set():
                self._set_job(mode, jid, status="CANCELLED", finished_at=self.wall(), phase="cancelled")
                with self._mu:
                    self._flush()
                return True
            return False

        try:
            self._set_job(mode, jid, status="RUNNING", started_at=self.wall(), phase="loading sessions", progress=0.05)
            with self._mu:
                ds = copy.deepcopy(next(d for d in self._modes[mode].datasets if d["id"] == dsid))
            rows_by: Dict[str, List[Dict[str, Any]]] = {"train": [], "calibration": [], "validation": [], "holdout": []}
            n_sess = {k: 0 for k in rows_by}
            for i, s in enumerate(ds["sessions"]):
                if cancelled():
                    return
                sp = ds["split_manifest"][s]
                rows_by[sp] += read_session_rows(self._resolve_session_dir(s))
                n_sess[sp] += 1
                self._set_job(mode, jid, progress=0.05 + 0.35 * (i + 1) / len(ds["sessions"]))
            if cancelled():
                return
            self._set_job(mode, jid, phase="fitting reference on train sessions only", progress=0.45)
            fit = fit_reference(rows_by["train"])
            if not fit["bins"]:
                self._set_job(mode, jid, status="INSUFFICIENT_DATA", finished_at=self.wall(), phase="done", progress=1.0,
                              error=f"no speed bin has >= {POLICY['min_bin_rows']} driven rows in the train sessions")
                with self._mu:
                    self._log(self._modes[mode], "training_insufficient", "system", job=jid)
                    self._flush()
                return
            if cancelled():
                return
            self._set_job(mode, jid, phase="calibrating alarm threshold on calibration sessions", progress=0.6)
            cal = [s["z"] for s in score_rows(fit, rows_by["calibration"]) if s is not None]
            if len(cal) < 30:
                self._set_job(mode, jid, status="INSUFFICIENT_DATA", finished_at=self.wall(), phase="done", progress=1.0,
                              error="calibration sessions yield fewer than 30 scored rows (speed bins unseen in training)")
                with self._mu:
                    self._log(self._modes[mode], "training_insufficient", "system", job=jid)
                    self._flush()
                return
            thr = _quantile(cal, 1.0 - POLICY["target_false_alarm"])
            if cancelled():
                return
            self._set_job(mode, jid, phase="validating on validation sessions", progress=0.75)
            val_far = far(fit, rows_by["validation"], thr)
            val_inj = injection_sensitivity(fit, rows_by["validation"], thr, POLICY["injection_sigma"])
            hist = _ref_hist([r["current"] for r in rows_by["train"] if r.get("current") is not None])
            if cancelled():
                return
            with self._mu:
                st = self._modes[mode]
                st.seq["mdl"] += 1
                mid = f"MDL-{mode[:3]}-{st.seq['mdl']:04d}"
                parent = st.active_id
                crit = []
                ok_cov = val_far["n_scored"] >= 30
                crit.append({"id": "V1", "name": "validation covered", "passed": ok_cov, "detail": f"{val_far['n_scored']} validation rows scored (needs 30)"})
                ok_far = val_far["rate"] is not None and val_far["rate"] <= POLICY["max_validation_false_alarm"]
                crit.append({"id": "V2", "name": "validation false-alarm rate", "passed": bool(ok_far),
                             "detail": f"{None if val_far['rate'] is None else round(val_far['rate'] * 100, 2)} % (limit {POLICY['max_validation_false_alarm'] * 100:.0f} %)"})
                ok_sens = val_inj["rate"] is not None and val_inj["rate"] >= 0.5
                crit.append({"id": "V3", "name": "synthetic injection sensitivity", "passed": bool(ok_sens),
                             "detail": f"{None if val_inj['rate'] is None else round(val_inj['rate'] * 100, 1)} % of +{POLICY['injection_sigma']:g}σ injections alarm (SYNTHETIC probe, needs >= 50 %)"})
                passed = all(c["passed"] for c in crit)
                model = {"id": mid, "family": "robust_reference", "version": sum(1 for m in st.models) + 1, "mode": mode, "scope": ds["scope"],
                         "state": "VALIDATED" if passed else "REJECTED", "parent_version": parent, "dataset_id": dsid, "dataset_fingerprint": ds["content_fingerprint"],
                         "training_job": jid, "created_at": self.wall(), "seed": seed, "feature_schema": ds["feature_schema"], "device_ids": ds["device_ids"],
                         "artifact": {"fit": fit, "threshold_z": thr, "reference_hist_current": hist}, "artifact_digest": _digest({"fit": fit, "thr": thr}),
                         "split_sessions": n_sess,
                         "validation": {"policy": POLICY_VERSION, "criteria": crit, "passed": passed, "false_alarm": val_far, "injection": val_inj,
                                        "detection_recall": {"status": "UNAVAILABLE", "reason": "no independently labelled fault recordings exist for this model's scope"},
                                        "calibration": {"rows": len(cal), "target_false_alarm": POLICY["target_false_alarm"], "threshold_z": thr}},
                         "holdout": None, "activation": None, "limitations": [
                             "learned from unconfirmed-healthy candidate windows; no independent healthy confirmation exists",
                             "covers only the speed bins seen in training; other speeds are reported unfamiliar, never scored",
                             "detection recall against real faults is unavailable (no labelled fault recordings)",
                             "the injection probe is synthetic and is not a measurement of physical detection accuracy"
                         ] + (["simulation research scope: not evidence about the physical motor"] if mode == "SIMULATION" else [])}
                st.models.append(model)
                d = next(x for x in st.datasets if x["id"] == dsid)
                d["applicable_models"].append(mid)
                self._log(st, "model_trained", "system", model=mid, job=jid, state=model["state"])
                self._flush()
            self._set_job(mode, jid, status="COMPLETED", finished_at=self.wall(), phase="done", progress=1.0, model_id=mid, result_state=model["state"])
            with self._mu:
                self._flush()
        except Exception as e:                                  # noqa: BLE001 - a failed job is recorded, never raised into the API
            self._set_job(mode, jid, status="FAILED", finished_at=self.wall(), phase="failed", error=f"{type(e).__name__}: {e}"[:300])
            with self._mu:
                self._flush()

    # ------------------------------------------------------------------ registry reads
    def _model(self, mode: str, mid: str) -> Dict[str, Any]:
        m = next((x for x in self._modes[mode].models if x["id"] == mid), None)
        if m is None:
            raise LearningError(404, "NOT_FOUND", f"no model {mid}")
        return m

    @staticmethod
    def _slim(m: Dict[str, Any]) -> Dict[str, Any]:
        d = {k: copy.deepcopy(v) for k, v in m.items() if k != "artifact"}
        bins_ = (m.get("artifact") or {}).get("fit", {}).get("bins", {})
        d["artifact"] = {"digest": m.get("artifact_digest"), "bins": sorted(bins_.keys(), key=int), "bin_rows": {k: bins_[k]["n"] for k in sorted(bins_, key=int)}, "bin_rpm": (m.get("artifact") or {}).get("fit", {}).get("bin_rpm"),
                         "threshold_z": (m.get("artifact") or {}).get("threshold_z")}
        return d

    def get_model(self, mode: str, mid: str) -> Dict[str, Any]:
        with self._mu:
            return self._slim(self._model(self._mode(mode), mid))

    def active_reference(self, mode: str) -> Optional[Dict[str, Any]]:
        """Cheap read-only view of the ACTIVE model for Page 2 (no deep copy of the registry). Only an ACTIVE, validated, holdout-passed model is ever
        returned: candidates, shadow models and rejected or superseded versions are invisible to detection."""
        with self._mu:
            mode = self._mode(mode)
            st = self._modes[mode]
            m = next((x for x in st.models if x["id"] == st.active_id), None) if st.active_id else None
            if m is None or m.get("state") != "ACTIVE" or m.get("quarantine") or not m.get("validation", {}).get("passed"):
                return None
            return {"id": m["id"], "version": m["version"], "digest": m["artifact_digest"], "mode": m["mode"], "scope": m["scope"], "device_ids": list(m.get("device_ids") or []),
                    "supply_profile": m["artifact"]["fit"].get("supply_profile"),
                    "feature_schema": m["feature_schema"], "fit": m["artifact"]["fit"], "threshold_z": m["artifact"]["threshold_z"], "dataset_id": m["dataset_id"]}

    def active_model(self, mode: str) -> Optional[Dict[str, Any]]:
        """The active reference model's artifact for in-process consumers (Page 2 / Page 8). Read only; None when nothing is active."""
        with self._mu:
            st = self._modes[self._mode(mode)]
            m = self._model(self._mode(mode), st.active_id) if st.active_id else None
            return copy.deepcopy(m) if (m is not None and not m.get("quarantine")) else None

    # ------------------------------------------------------------------ champion / challenger on the HOLDOUT (used once per challenger)
    def compare(self, mode: str, challenger_id: str, user: str) -> Dict[str, Any]:
        mode = self._mode(mode)
        with self._mu:
            st = self._modes[mode]
            ch = self._model(mode, challenger_id)
            champ = self._model(mode, st.active_id) if st.active_id and st.active_id != challenger_id else None
            ds = next(d for d in st.datasets if d["id"] == ch["dataset_id"])
            if ch.get("holdout"):
                return copy.deepcopy(ch["holdout"])               # the holdout is evaluated once per challenger; the result is reused, not re-tuned
        rows: List[Dict[str, Any]] = []
        for s in ds["sessions"]:
            if ds["split_manifest"][s] == "holdout":
                rows += read_session_rows(self._resolve_session_dir(s))

        def evaluate(m: Dict[str, Any]) -> Dict[str, Any]:
            t0 = time.perf_counter()
            thr = m["artifact"]["threshold_z"]
            f = far(m["artifact"]["fit"], rows, thr)
            inj = injection_sensitivity(m["artifact"]["fit"], rows, thr, POLICY["injection_sigma"])
            return {"model": m["id"], "false_alarm": f, "injection": inj, "runtime_ms": round((time.perf_counter() - t0) * 1000, 2), "coverage": f["coverage"]}

        cres = evaluate(ch)
        kres = evaluate(champ) if champ else None
        checks: List[Dict[str, Any]] = []
        if cres["false_alarm"]["n_scored"] < 30:
            verdict, why = "INSUFFICIENT_EVIDENCE", "the holdout sessions yield fewer than 30 scored rows; superiority cannot be established"
        elif kres is None:
            ok = cres["false_alarm"]["rate"] <= POLICY["max_validation_false_alarm"]
            checks.append({"id": "H1", "name": "holdout false-alarm within policy (no champion to compare)", "passed": ok, "detail": f"{cres['false_alarm']['rate'] * 100:.2f} %"})
            verdict, why = ("ELIGIBLE_NO_CHAMPION" if ok else "NOT_ELIGIBLE"), ("no champion exists; the candidate meets the absolute holdout policy" if ok else "holdout false-alarm exceeds policy")
        else:
            dfar = cres["false_alarm"]["rate"] - kres["false_alarm"]["rate"]
            dsens = (cres["injection"]["rate"] or 0) - (kres["injection"]["rate"] or 0)
            checks += [{"id": "H2", "name": "no false-alarm regression", "passed": dfar <= POLICY["regression_tolerance"], "detail": f"Δ {dfar * 100:+.2f} pp"},
                       ({"id": "H3", "name": "no sensitivity regression (synthetic)", "passed": dsens >= -POLICY["sensitivity_tolerance"], "detail": f"Δ {dsens * 100:+.1f} pp"}
                        if kres["false_alarm"]["rate"] <= POLICY["max_validation_false_alarm"] else
                        {"id": "H3", "name": "sensitivity comparison not meaningful", "passed": True, "detail": "the champion alarms above the false-alarm policy on this holdout, so its sensitivity is not a fair reference (alarming constantly is trivially sensitive)"}),
                       {"id": "H4", "name": "genuine improvement on at least one metric", "passed": (-dfar >= POLICY["improve_margin_far"]) or (dsens >= POLICY["improve_margin_sens"]),
                        "detail": "false-alarm improves ≥ 0.5 pp or sensitivity improves ≥ 3 pp"}]
            ok = all(c["passed"] for c in checks)
            verdict = "CHALLENGER_BETTER" if ok else "CHAMPION_RETAINED"
            why = "no regression and a genuine improvement" if ok else "; ".join(c["name"] for c in checks if not c["passed"]) + " not satisfied — the champion is retained"
        res = {"challenger": cres, "champion": kres, "checks": checks, "verdict": verdict, "reason": why, "holdout_sessions": sum(1 for s in ds["sessions"] if ds["split_manifest"][s] == "holdout"),
               "holdout_rows": len(rows), "evaluated_at": self.wall(), "criteria_policy": POLICY_VERSION,
               "notes": ["the holdout is evaluated once per challenger and never used for fitting or threshold choice", "agreement between models is not ground truth"]}
        with self._mu:
            ch["holdout"] = res
            self._log(self._modes[mode], "compared", user, model=challenger_id, verdict=verdict)
            self._flush()
        return copy.deepcopy(res)

    # ------------------------------------------------------------------ activation / rollback / rejection
    def activate(self, mode: str, mid: str, user: str, reason: str = "") -> Dict[str, Any]:
        mode = self._mode(mode)
        if not user:
            raise LearningError(400, "OPERATOR_REQUIRED", "activation needs a named operator")
        with self._mu:
            st = self._modes[mode]
            m = self._model(mode, mid)
            if m["mode"] != mode:
                raise LearningError(409, "CROSS_MODE", "a model cannot be activated in a different mode")
            if m.get("quarantine"):
                raise LearningError(409, "QUARANTINED", f"{mid} is quarantined ({m['quarantine'].get('reason', '')[:120]}); it can never be activated")
            if st.active_id == mid:
                raise LearningError(409, "ALREADY_ACTIVE", f"{mid} is already active")
            if m.get("scope") != ("PHYSICAL" if mode == "PHYSICAL" else "SIMULATION_RESEARCH"):
                raise LearningError(409, "SCOPE_MISMATCH", f"a {m.get('scope')} model cannot become the {mode} reference")
            if m["state"] not in ("VALIDATED", "SUPERSEDED"):
                raise LearningError(409, "NOT_VALIDATED", f"{mid} is {m['state'].lower()}; only a validated model can be activated")
            if not (m.get("holdout") and m["holdout"]["verdict"] in ("CHALLENGER_BETTER", "ELIGIBLE_NO_CHAMPION")) and m["state"] != "SUPERSEDED":
                raise LearningError(409, "NO_HOLDOUT_PASS", f"{mid} has not passed the champion/challenger holdout comparison")
            prev = st.active_id
            # atomic: all state changes happen under one lock, after every check
            if prev:
                self._model(mode, prev)["state"] = "SUPERSEDED"
            m["state"] = "ACTIVE"
            m["activation"] = {"by": user, "at": self.wall(), "reason": reason[:200], "previous": prev}
            st.activation_stack.append(prev)
            st.active_id = mid
            self._log(st, "activated", user, model=mid, previous=prev)
            self._flush()
            return self._slim(m)

    def rollback(self, mode: str, user: str, reason: str = "") -> Dict[str, Any]:
        mode = self._mode(mode)
        with self._mu:
            st = self._modes[mode]
            if not st.active_id or not st.activation_stack:
                raise LearningError(409, "NOTHING_TO_ROLL_BACK", "there is no earlier activation to restore")
            cur = self._model(mode, st.active_id)
            prev_id = st.activation_stack[-1]
            if prev_id and self._model(mode, prev_id).get("quarantine"):
                raise LearningError(409, "QUARANTINED", f"{prev_id} is quarantined and cannot be restored")      # nothing has changed
            st.activation_stack.pop()
            cur["state"] = "SUPERSEDED"
            cur["rolled_back"] = {"by": user, "at": self.wall(), "reason": reason[:200]}
            if prev_id:
                prev = self._model(mode, prev_id)
                prev["state"] = "ACTIVE"
                prev["activation"] = {**(prev.get("activation") or {}), "restored_by": user, "restored_at": self.wall()}
            st.active_id = prev_id
            self._log(st, "rolled_back", user, from_model=cur["id"], to_model=prev_id)
            self._flush()
            return {"active_id": prev_id, "rolled_back": cur["id"]}

    def quarantine(self, mode: str, mid: str, user: str, reason: str, provenance: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Keep the model record but make it unselectable: it can never be activated, restored by rollback or served as the active reference. Used for
        models proven to come from a benchmark or fixture rig (provenance says why). A quarantined ACTIVE model is deactivated. Idempotent."""
        mode = self._mode(mode)
        if not user or not str(reason).strip():
            raise LearningError(400, "REASON_REQUIRED", "a quarantine needs a named operator and a reason")
        with self._mu:
            st = self._modes[mode]
            m = self._model(mode, mid)
            if m.get("quarantine"):
                return self._slim(m)
            m["quarantine"] = {"by": user, "at": self.wall(), "reason": str(reason)[:300], "original_state": m.get("state"), "provenance": copy.deepcopy(provenance or {})}
            m["state"] = "QUARANTINED"
            if st.active_id == mid:
                st.active_id = None
            self._log(st, "quarantined", user, model=mid, reason=str(reason)[:200])
            self._flush()
            return self._slim(m)

    def reject(self, mode: str, mid: str, user: str, reason: str) -> Dict[str, Any]:
        mode = self._mode(mode)
        with self._mu:
            m = self._model(mode, mid)
            if m["state"] == "ACTIVE":
                raise LearningError(409, "ACTIVE", "roll back or supersede the active model instead")
            m["state"], m["rejected"] = "REJECTED", {"by": user, "at": self.wall(), "reason": reason[:200]}
            self._log(self._modes[mode], "rejected", user, model=mid)
            self._flush()
            return self._slim(m)

    def _live_rows(self, mode: str) -> List[Dict[str, Any]]:
        """Recent live telemetry rows for ``mode`` only: the physical device history in PHYSICAL mode, the simulator's windows in SIMULATION mode.
        A mode never reads the other mode's telemetry (a physical window must not be scored against a simulation model, or the reverse)."""
        if mode == "PHYSICAL":
            try:
                rows, _ = self.diag._history()
            except Exception:                                  # noqa: BLE001
                return []
            return list(rows)
        svc = getattr(self.diag, "service", None)
        tel = getattr(svc, "telemetry", None)
        if not callable(tel):
            return []
        try:
            rows = list(tel(300))
        except Exception:                                      # noqa: BLE001
            return []
        out = []
        for r in rows:
            r = dict(r)
            r["power"] = (r["voltage"] * r["current"]) if (r.get("voltage") is not None and r.get("current") is not None) else None
            out.append(r)
        return out

    # ------------------------------------------------------------------ shadow evaluation (passive)
    def shadow_evaluate(self, mode: str, mid: str, user: str) -> Dict[str, Any]:
        """Score the SAME recent live telemetry with the active model and the candidate. Passive: nothing is written to incidents, recommendations or
        the device; agreement is not ground truth."""
        mode = self._mode(mode)
        with self._mu:
            st = self._modes[mode]
            cand = self._model(mode, mid)
            act = self._model(mode, st.active_id) if st.active_id and st.active_id != mid else None
        rows = self._live_rows(mode)
        n_rows = len(rows)

        def run(m: Dict[str, Any]) -> Dict[str, Any]:
            t0 = time.perf_counter()
            thr = m["artifact"]["threshold_z"]
            sc = score_rows(m["artifact"]["fit"], rows)
            flags = [None if s is None else (s["z"] > thr) for s in sc]
            return {"flags": flags, "scored": sum(1 for f in flags if f is not None), "alarms": sum(1 for f in flags if f), "runtime_ms": round((time.perf_counter() - t0) * 1000, 2)}

        rc = run(cand)
        ra = run(act) if act else None
        agree = dis = both = 0
        if ra:
            for a, b in zip(ra["flags"], rc["flags"]):
                if a is None or b is None:
                    continue
                both += 1
                agree += 1 if a == b else 0
                dis += 0 if a == b else 1
        res = {"id": None, "mode": mode, "candidate": mid, "active": act["id"] if act else None, "rows_available": n_rows, "at": self.wall(), "by": user,
               "candidate_summary": {k: v for k, v in rc.items() if k != "flags"}, "active_summary": ({k: v for k, v in ra.items() if k != "flags"} if ra else None),
               "comparable_rows": both, "agreement": (agree / both) if both else None, "disagreements": dis,
               "status": "NO_LIVE_DATA" if n_rows == 0 else ("COMPLETED" if rc["scored"] else "NO_SCORABLE_ROWS"),
               "notes": ["passive: no incident, recommendation, verdict or device frame was created or changed",
                         "agreement between two models is not independent ground truth",
                         "rows outside a model's validated speed bins are reported unscored"]}
        with self._mu:
            st = self._modes[mode]
            st.seq["sh"] += 1
            res["id"] = f"SH-{mode[:3]}-{st.seq['sh']:04d}"
            st.shadow.append(res)
            self._log(st, "shadow_evaluated", user, model=mid, id=res["id"])
            self._flush()
        return copy.deepcopy(res)

    # ------------------------------------------------------------------ drift
    def drift(self, mode: str) -> Dict[str, Any]:
        """Data drift of the live window against the ACTIVE model's training distribution, kept apart from operating-context change.
        Drift never edits the model or reference; it only reports and suggests evidence collection."""
        mode = self._mode(mode)
        with self._mu:
            st = self._modes[mode]
            act = self._model(mode, st.active_id) if st.active_id else None
        rows = self._live_rows(mode)
        driven = [r for r in rows if (r.get("duty") or 0) > 0 and (r.get("rpm") or 0) > 0]
        base: Dict[str, Any] = {"mode": mode, "rows": len(rows), "driven_rows": len(driven), "method": "population stability index on motor current (8 reference quantile bins) + speed-bin familiarity",
                                "thresholds": {"psi_moderate": 0.10, "psi_significant": 0.25, "min_rows": 30}, "never_modifies_model": True}
        if act is None:
            return {**base, "status": "UNAVAILABLE", "reason": "no active reference model; there is nothing to measure drift against"}
        fit = act["artifact"]["fit"]
        known = [r for r in driven if str(_bin(r["rpm"])) in fit["bins"]]
        unfamiliar = len(driven) - len(known)
        ctx = {"familiar_rows": len(known), "unfamiliar_rows": unfamiliar, "unfamiliar_fraction": (unfamiliar / len(driven)) if driven else None}
        cur = [r["current"] for r in known if r.get("current") is not None]
        h = act["artifact"].get("reference_hist_current") or {}
        p = psi(h.get("edges", []), h.get("props", []), cur)
        if p is None:
            return {**base, "status": "INSUFFICIENT_LIVE_DATA", "operating_context": ctx, "psi": None, "reason": f"{len(cur)} familiar driven rows; at least 30 are needed"}
        level = "SIGNIFICANT" if p >= 0.25 else ("MODERATE" if p >= 0.10 else "STABLE")
        sug = {"STABLE": "no action", "MODERATE": "collect more evidence in this regime before judging", "SIGNIFICANT": "collect qualified evidence and prepare a candidate; the active model is not changed automatically"}[level]
        note = "a speed or demand change moves the current distribution without the motor degrading; PSI here is conditioned on speed bins seen in training only"
        return {**base, "status": level, "psi": round(p, 4), "operating_context": ctx, "suggestion": sug, "reason": note}

    # ------------------------------------------------------------------ Page 3 forecast calibration (read only; no second forecaster)
    def forecast_calibration(self, mode: str) -> Dict[str, Any]:
        mode = self._mode(mode)
        try:
            state = self.diag.prediction.state(mode)
        except Exception as e:                                 # noqa: BLE001
            return {"status": "UNAVAILABLE", "reason": f"Page 3 state unavailable: {type(e).__name__}"}
        rel = (state or {}).get("reliability") or {}
        cov = rel.get("coverage") or rel.get("interval_coverage")
        return {"status": "OBSERVED" if rel else "UNAVAILABLE", "reliability": rel, "coverage": cov, "candidate_calibration": None,
                "reason": ("empirical coverage is reported as observed by Page 3; a calibration candidate is not produced because verified physical forecast residuals are not available"
                           if rel else "Page 3 has no verified forecast history yet"),
                "scope": "SIMULATION results do not transfer to the physical motor"}

    # ------------------------------------------------------------------ knowledge base (qualified entries only; separate from model training)
    def publish_knowledge(self, mode: str, user: str, kind: str, ref: str) -> Dict[str, Any]:
        mode = self._mode(mode)
        with self._mu:
            st = self._modes[mode]
            if kind == "model_validation":
                m = self._model(mode, ref)
                if not m.get("validation"):
                    raise LearningError(409, "NOT_QUALIFIED", "the model has no validation report")
                body = {"title": f"Validation report {m['id']}", "summary": f"{m['family']} v{m['version']} state {m['state']}; criteria "
                        + "; ".join(f"{c['id']} {'pass' if c['passed'] else 'fail'}" for c in m["validation"]["criteria"]), "source": m["id"], "digest": m["artifact_digest"]}
            elif kind == "recovery_outcome":
                ho = next((h for h in self._handovers(mode) if h["recovery_id"] == ref), None)
                if ho is None or ho["p7"].get("duplicate_of"):
                    raise LearningError(409, "NOT_QUALIFIED", "no qualified, non-duplicate recovery handover with that id")
                body = {"title": f"Recovery outcome {ref}", "summary": f"verdict {ho['verdict']}; execution {ho['p7'].get('execution_provenance')}", "source": ref, "digest": ho["p7"].get("content_fingerprint")}
            else:
                raise LearningError(400, "UNSUPPORTED_KIND", "only model_validation and recovery_outcome entries can become knowledge; operator notes and LLM text cannot")
            if any(k["source"] == body["source"] for k in st.knowledge):
                raise LearningError(409, "ALREADY_PUBLISHED", "this source is already in the knowledge base")
            st.seq["kb"] += 1
            devs = list(self._model(mode, ref).get("device_ids") or []) if kind == "model_validation" else ([ho["device_id"]] if kind == "recovery_outcome" and ho.get("device_id") else [])
            ent = {"id": f"KB-{mode[:3]}-{st.seq['kb']:04d}", "kind": kind, "mode": mode, "scope": "PHYSICAL" if mode == "PHYSICAL" else "SIMULATION_RESEARCH", "published_by": user, "at": self.wall(),
                   "status": "ACTIVE", "version": 1, "device_ids": devs, "qualification": "QUALIFIED_BY_PAGE7",
                   "reliability": "INTERNAL_QUALIFIED", "retrieval_note": "evidence for explanation; not an instruction and not model training", **body}
            st.knowledge.append(ent)
            self._log(st, "knowledge_published", user, entry=ent["id"])
            self._flush()
            return copy.deepcopy(ent)

    def revoke_knowledge(self, mode: str, kid: str, user: str, reason: str) -> Dict[str, Any]:
        mode = self._mode(mode)
        with self._mu:
            st = self._modes[mode]
            e = next((k for k in st.knowledge if k["id"] == kid), None)
            if e is None:
                raise LearningError(404, "NOT_FOUND", f"no knowledge entry {kid}")
            if e.get("status") == "REVOKED":
                raise LearningError(409, "ALREADY_REVOKED", f"{kid} is already revoked")
            e["status"], e["revoked"] = "REVOKED", {"by": user, "at": self.wall(), "reason": reason[:200]}
            self._log(st, "knowledge_revoked", user, entry=kid)
            self._flush()
            return copy.deepcopy(e)

    def retrievable_knowledge(self, mode: str, device_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """Entries the Copilot index may retrieve right now: same mode, ACTIVE (not revoked), compatible with the live device, and not invalidated by the
        source they were published from (a rejected model's validation report stops being knowledge). Unqualified material never gets here."""
        mode = self._mode(mode)
        out = []
        with self._mu:
            st = self._modes[mode]
            for e in st.knowledge:
                if e.get("status") != "ACTIVE" or e.get("mode") != mode or e.get("qualification") != "QUALIFIED_BY_PAGE7":
                    continue
                if mode == "PHYSICAL" and e.get("device_ids") and device_id and device_id not in e["device_ids"]:
                    continue
                if e["kind"] == "model_validation":
                    m = next((x for x in st.models if x["id"] == e["source"]), None)
                    if m is None or m.get("state") == "REJECTED":
                        continue
                out.append(copy.deepcopy(e))
        return out

    # ------------------------------------------------------------------ concise summary for Page 1 (reads existing results; calculates nothing new)
    def verified_physical_count(self) -> int:
        """Fast, cycle-free VERIFIED_PHYSICAL count for upstream Page 1-6 metadata (never calls Recovery handovers)."""
        hit = self._qual_cache.get("PHYSICAL")
        if hit and (time.monotonic() - hit[0]) < self.QUALIFY_TTL_S and isinstance(hit[1], dict):
            return int((hit[1].get("class_counts") or {}).get("VERIFIED_PHYSICAL") or 0)
        return sum(1 for _, _, cl in self._iter_sessions("PHYSICAL") if cl.get("class") == "VERIFIED_PHYSICAL")

    def summary(self, mode: str) -> Dict[str, Any]:
        mode = self._mode(mode)
        q = self.qualify(mode)                                    # cached per recording
        with self._mu:
            st = self._modes[mode]
            models = list(st.models)
            hist = list(st.history)
            active = next((m for m in models if m["id"] == st.active_id), None)
            blocked = {m["id"] for m in models if m["state"] == "QUARANTINED"}               # records only: never a candidate, and its activation is not a current fact
            usable = [m for m in models if m["id"] not in blocked]
            latest = usable[-1] if usable else None
            last_act = next((h for h in reversed(hist) if h["event"] in ("activated", "rolled_back") and (h.get("model") or h.get("to_model")) not in blocked), None)
        eligible = q["funnel"][4]["count"]
        drift = self.drift(mode)
        if active:
            ready = "ACTIVE_MODEL"
        elif usable:
            ready = "CANDIDATES_ONLY"
        elif eligible >= POLICY["min_sessions"]:
            ready = "READY_TO_TRAIN"
        else:
            ready = "INSUFFICIENT_EVIDENCE"
        return {"readiness": ready, "quarantined_models": len(blocked), "scope": "PHYSICAL" if mode == "PHYSICAL" else "SIMULATION_RESEARCH",
                "active_model": {"id": active["id"], "version": active["version"], "activated_at": (active.get("activation") or {}).get("at")} if active else None,
                "eligible_sessions": eligible, "required_sessions": POLICY["min_sessions"], "verified_physical_sessions": q["class_counts"].get("VERIFIED_PHYSICAL", 0),
                "latest_candidate": {"id": latest["id"], "state": latest["state"], "validation_passed": bool(latest["validation"]["passed"]),
                                     "false_alarm": latest["validation"]["false_alarm"]["rate"]} if latest else None,
                "latest_activation": {"event": last_act["event"], "at": last_act["at"], "by": last_act["by"], "model": last_act.get("model") or last_act.get("to_model")} if last_act else None,
                "drift": drift.get("status"), "operating_envelope": operating_envelope_dict(), "page": "learning"}

    @staticmethod
    def _family_readiness(q: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Evidence preparation for families that cannot be trained yet: what exists, what is required, nothing manufactured."""
        H = q.get("handovers") or []
        sess = q.get("sessions") or []
        fault_ok = sum(1 for r in sess if r["tasks"]["fault_model"]["eligible"])
        fc_ok = sum(1 for r in sess if r["tasks"]["forecast_calibration"]["eligible"])
        out_ok = sum(1 for h in H if h["usable_for"].get("recommendation_outcomes"))
        return [
            {"family": "fault_model", "supported": False, "reason": "no independently confirmed fault labels",
             "readiness": {"eligible_labelled_recordings": fault_ok, "required": 20, "have_label_source": False,
                           "needed": "recordings with an independently confirmed fault label (workshop-induced fault, confirmed repair); suspected hypotheses are weak labels and are excluded"}},
            {"family": "forecast_calibration", "supported": False, "reason": "no verified physical forecast residuals",
             "readiness": {"eligible_measured_recordings": fc_ok, "required": 8, "needed": "measured recordings plus Page 3 verified forecast history for the same signals; synthetic calibration does not transfer"}},
            {"family": "recommendation_outcomes", "supported": False, "reason": "no verified intervention outcomes; Page 4 keeps its documented ranking weights",
             "readiness": {"qualified_outcomes": out_ok, "required": 10, "needed": "confirmed (not operator-reported) interventions with comparable before/after windows from Page 6; improvement alone is not causal attribution"}},
        ]

    @staticmethod
    def _calibration_plan(mode: str, q: Dict[str, Any], fc: Dict[str, Any], models: List[Dict[str, Any]], active: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """5-task readiness and exact blocking prerequisites for physical calibration & learning."""
        sessions = q.get("sessions") or []
        handovers = q.get("handovers") or []
        verified_phys = q["class_counts"].get("VERIFIED_PHYSICAL", 0)
        clean_sim = q["class_counts"].get("SIMULATION", 0)
        prov_ok = verified_phys > 0 if mode == "PHYSICAL" else clean_sim > 0

        elig_ref = sum(1 for r in sessions if r["tasks"]["healthy_reference"]["eligible"] and not r.get("duplicate_of"))
        elig_anom = sum(1 for r in sessions if r["tasks"]["anomaly_model"]["eligible"] and not r.get("duplicate_of"))
        elig_fc = sum(1 for r in sessions if r["tasks"]["forecast_calibration"]["eligible"] and not r.get("duplicate_of"))

        fc_rel = (fc.get("reliability") or {}) if isinstance(fc, dict) else {}
        fc_residuals = int(fc_rel.get("verified_count") or 0)
        confirmed_faults = sum(
            1 for h in handovers
            if str((h.get("p7") or {}).get("confirmation_provenance") or "") == "HUMAN_CONFIRMED"
            and not (h.get("p7") or {}).get("duplicate_of")
            and (mode != "PHYSICAL" or (h.get("p7") or {}).get("eligible_for_physical_model_training"))
        )
        non_op_handovers = sum(1 for h in handovers if (h.get("usable_for") or {}).get("recommendation_outcomes"))

        vib_sessions = sum(1 for r in sessions if (r.get("quality") or {}).get("has_vib_rms"))
        acoustic_sessions = sum(1 for r in sessions if (r.get("quality") or {}).get("has_acoustic"))
        elig_vib = sum(1 for r in sessions if r["tasks"]["healthy_reference"]["eligible"] and not r.get("duplicate_of") and (r.get("quality") or {}).get("has_vib_rms"))
        elig_acoustic = sum(1 for r in sessions if r["tasks"]["healthy_reference"]["eligible"] and not r.get("duplicate_of") and (r.get("quality") or {}).get("has_acoustic"))
        max_rpms = [r["quality"]["max_rpm"] for r in sessions if (r.get("quality") or {}).get("max_rpm") is not None]
        max_rpm_observed = max(max_rpms) if max_rpms else None

        def prov_prereq() -> Dict[str, Any]:
            if mode == "PHYSICAL":
                return {"id": "VERIFIED_PHYSICAL", "label": "Verified physical recordings", "met": verified_phys > 0, "have": verified_phys, "required": 1}
            return {"id": "SIMULATION", "label": "Clean simulation recordings (research only)", "met": clean_sim > 0, "have": clean_sim, "required": 1}

        has_validated = any(m.get("state") == "VALIDATED" for m in models)

        def _ref_status(elig: int) -> str:
            if active:
                return "ACTIVE"
            if has_validated:
                return "VALIDATED"
            return "READY" if (prov_ok and elig >= POLICY["min_sessions"]) else "BLOCKED"

        ref_blockers: List[str] = []
        if mode == "PHYSICAL" and verified_phys == 0:
            ref_blockers.append("VERIFIED_PHYSICAL recordings required (0 found)")
        elif mode == "SIMULATION" and clean_sim == 0:
            ref_blockers.append("clean SIMULATION recordings required (0 found)")
        if elig_ref < POLICY["min_sessions"]:
            ref_blockers.append(f"at least {POLICY['min_sessions']} steady non-duplicate eligible sessions required ({elig_ref} available)")

        anom_blockers: List[str] = []
        if mode == "PHYSICAL" and verified_phys == 0:
            anom_blockers.append("VERIFIED_PHYSICAL recordings required (0 found)")
        elif mode == "SIMULATION" and clean_sim == 0:
            anom_blockers.append("clean SIMULATION recordings required (0 found)")
        if elig_anom < POLICY["min_sessions"]:
            anom_blockers.append(f"at least {POLICY['min_sessions']} steady non-duplicate eligible sessions required ({elig_anom} available)")

        fc_blockers: List[str] = []
        if mode != "PHYSICAL":
            fc_blockers.append("PHYSICAL mode required (simulation forecast calibration does not transfer to the physical motor)")
        elif verified_phys == 0:
            fc_blockers.append("VERIFIED_PHYSICAL recordings required (0 found)")
        if elig_fc < 8:
            fc_blockers.append(f"at least 8 eligible measured sessions required ({elig_fc} available)")
        if fc_residuals == 0:
            fc_blockers.append("Page 3 verified forecast residuals required (0 verified forecasts)")
        fc_blockers.append("forecast calibration candidate fitting is read-only/deferred until physical residuals exist")

        fault_blockers: List[str] = []
        if mode != "PHYSICAL":
            fault_blockers.append("PHYSICAL mode required for physical fault models")
        elif verified_phys == 0:
            fault_blockers.append("VERIFIED_PHYSICAL recordings required (0 found)")
        if confirmed_faults < 20:
            fault_blockers.append(f"at least 20 recordings with Page 5 HUMAN_CONFIRMED fault labels required ({confirmed_faults} available)")
        fault_blockers.append("unconfirmed suspected hypotheses are excluded as weak labels")

        rec_blockers: List[str] = []
        if mode != "PHYSICAL":
            rec_blockers.append("PHYSICAL mode required (simulation interventions do not calibrate physical rankings)")
        elif verified_phys == 0:
            rec_blockers.append("VERIFIED_PHYSICAL recordings required (0 found)")
        if non_op_handovers < 10:
            rec_blockers.append(f"at least 10 Page 6 non-operator-reported verified recovery handovers required ({non_op_handovers} available)")
        rec_blockers.append("OPERATOR_REPORTED and UNCONFIRMED handovers are excluded")

        tasks: List[Dict[str, Any]] = [
            {
                "task": "healthy_reference",
                "title": "Healthy reference",
                "supported": True,
                "ready": bool(prov_ok and elig_ref >= POLICY["min_sessions"]),
                "status": _ref_status(elig_ref),
                "eligible_count": elig_ref,
                "required_count": POLICY["min_sessions"],
                "blocking_prerequisites": ref_blockers,
                "prerequisites": [
                    prov_prereq(),
                    {"id": "MIN_SESSIONS", "label": "Steady non-duplicate sessions", "met": elig_ref >= POLICY["min_sessions"], "have": elig_ref, "required": POLICY["min_sessions"]},
                ],
                "note": "Learns per-speed-bin electrical (and optional acoustic/vibration) robust baselines from unconfirmed-healthy candidate windows.",
            },
            {
                "task": "anomaly_model",
                "title": "Anomaly threshold calibration",
                "supported": True,
                "ready": bool(prov_ok and elig_anom >= POLICY["min_sessions"]),
                "status": _ref_status(elig_anom),
                "eligible_count": elig_anom,
                "required_count": POLICY["min_sessions"],
                "blocking_prerequisites": anom_blockers,
                "prerequisites": [
                    prov_prereq(),
                    {"id": "MIN_SESSIONS", "label": "Steady non-duplicate sessions", "met": elig_anom >= POLICY["min_sessions"], "have": elig_anom, "required": POLICY["min_sessions"]},
                ],
                "note": "Calibrates robust z-score alarm threshold on held-out calibration sessions; detection recall remains UNAVAILABLE without fault labels.",
            },
            {
                "task": "forecast_calibration",
                "title": "Forecast interval calibration",
                "supported": False,
                "ready": False,
                "status": "BLOCKED",
                "eligible_count": elig_fc,
                "required_count": 8,
                "verified_residuals": fc_residuals,
                "blocking_prerequisites": fc_blockers,
                "prerequisites": [
                    prov_prereq(),
                    {"id": "MIN_SESSIONS", "label": "Measured sessions", "met": elig_fc >= 8, "have": elig_fc, "required": 8},
                    {"id": "PAGE3_RESIDUALS", "label": "Page 3 verified forecast residuals", "met": fc_residuals > 0, "have": fc_residuals, "required": 1},
                ],
                "note": "Needs Page 3 verified physical forecast residuals on the same signals; simulation calibration never transfers.",
            },
            {
                "task": "fault_model",
                "title": "Supervised fault classification",
                "supported": False,
                "ready": False,
                "status": "BLOCKED",
                "eligible_count": confirmed_faults,
                "required_count": 20,
                "blocking_prerequisites": fault_blockers,
                "prerequisites": [
                    prov_prereq(),
                    {"id": "PAGE5_CONFIRMED_LABELS", "label": "Page 5 HUMAN_CONFIRMED fault labels", "met": confirmed_faults >= 20, "have": confirmed_faults, "required": 20},
                ],
                "note": "Requires independently confirmed fault labels (e.g. workshop-induced fault or confirmed repair); suspected hypotheses are excluded.",
            },
            {
                "task": "recommendation_outcomes",
                "title": "Recommendation outcome calibration",
                "supported": False,
                "ready": False,
                "status": "BLOCKED",
                "eligible_count": non_op_handovers,
                "required_count": 10,
                "blocking_prerequisites": rec_blockers,
                "prerequisites": [
                    prov_prereq(),
                    {"id": "PAGE6_NON_OPERATOR_HANDOVERS", "label": "Page 6 non-operator verified handovers", "met": non_op_handovers >= 10, "have": non_op_handovers, "required": 10},
                ],
                "note": "Requires non-operator-reported verified interventions with comparable before/after windows from Page 6.",
            },
        ]
        return {
            "mode": mode,
            "scope": "PHYSICAL" if mode == "PHYSICAL" else "SIMULATION_RESEARCH",
            "verified_physical_sessions": verified_phys,
            "channel_coverage": {
                "total_sessions": len(sessions),
                "with_vib_rms": vib_sessions,
                "with_acoustic": acoustic_sessions,
                "eligible_with_vib_rms": elig_vib,
                "eligible_with_acoustic": elig_acoustic,
                "max_rpm_observed": max_rpm_observed,
            },
            "tasks": tasks,
        }

    def export_report(self, mode: str, fmt: str = "json") -> Dict[str, Any]:
        """Internal engineering record of the learning state (never a certification)."""
        st = self.state(mode)
        rep = {"report_schema": ENGINE_VERSION, "disclaimer": "Internal TORQVA engineering record; not an independently certified document.", "mode": st["mode"], "generated_at": st["generated_at"],
               "readiness": st["readiness"], "policy": st["policy"], "funnel": st["qualification"]["funnel"], "recording_classes": st["qualification"]["class_counts"],
               "datasets": [{k: d[k] for k in ("id", "scope", "task", "content_fingerprint", "split_manifest") if k in d} for d in st["datasets"]],
               "models": [{k: m.get(k) for k in ("id", "family", "version", "state", "scope", "dataset_id", "artifact_digest", "validation", "holdout", "limitations")} for m in st["models"]],
               "active_model": (st["active_model"] or {}).get("id"), "drift": st["drift"], "history": st["history"][:40], "limitations": st["limitations"],
               "calibration_plan": st["calibration_plan"],
               "evidence_readiness_for_unsupported_families": [f for f in st["families"] if not f.get("supported")]}
        if fmt == "pdf":
            from torqva.intelligence import pdf_report as PR
            secs = [(k.replace("_", " ").upper(), PR.flatten(v)) for k, v in rep.items() if k not in ("report_schema", "disclaimer")]
            return {**PR.pdf_response(f"torqva-continuous-intelligence-{st['mode'].lower()}.pdf", PR.render_pdf(f"Continuous Intelligence report ({st['mode']})", rep["disclaimer"], secs)), "report": rep}
        return {"format": "json", "report": rep}

    @staticmethod
    def _compact_qualification_for_state(q: Dict[str, Any]) -> Dict[str, Any]:
        """Slim repeated boilerplate in qualification.sessions for /continuous/state while keeping every session and task verdict."""
        slim_sessions: List[Dict[str, Any]] = []
        for s in q.get("sessions") or []:
            tasks_in = s.get("tasks") or {}
            tasks_out = {}
            for tk, tv in tasks_in.items():
                reasons = [str(r)[:120] for r in (tv.get("reasons") or [])[:2]]
                tasks_out[tk] = {
                    "eligible": tv.get("eligible"),
                    "label_status": tv.get("label_status"),
                    "scope": tv.get("scope"),
                    "reasons": reasons,
                }
            slim_sessions.append({
                "session": s.get("session"),
                "class": s.get("class"),
                "class_reason": str(s.get("class_reason") or "")[:120],
                "device_id": s.get("device_id"),
                "duration_s": s.get("duration_s"),
                "quality": s.get("quality"),
                "duplicate_of": s.get("duplicate_of"),
                "tasks": tasks_out,
                "rejected": s.get("rejected"),
            })
        return {
            "mode": q.get("mode"),
            "policy": q.get("policy"),
            "sessions": slim_sessions,
            "handovers": q.get("handovers") or [],
            "funnel": q.get("funnel") or [],
            "class_counts": q.get("class_counts") or {},
        }

    def _observed_patterns(self, mode: str, q: Dict[str, Any]) -> Dict[str, Any]:
        """Compute non-mutating speed-bin operating summaries over valid driven rows of `mode` only (no auto-activation)."""
        elig_sessions = [r["session"] for r in (q.get("sessions") or []) if (r.get("tasks") or {}).get("healthy_reference", {}).get("eligible") and not r.get("duplicate_of")]
        rows: List[Dict[str, Any]] = []
        source_kind = "qualified_sessions"
        for sid in elig_sessions[:12]:
            try:
                rows.extend(read_session_rows(self._resolve_session_dir(sid)))
            except Exception:  # noqa: BLE001
                pass
        if not rows:
            # Inspect live mode-specific telemetry strictly isolated by mode
            source_kind = "live_window_only"
            rows = list(self._live_rows(mode))

        driven = [
            r for r in rows
            if r.get("valid", True) and isinstance(r.get("rpm"), (int, float)) and float(r["rpm"]) > 100.0
        ]
        bins: Dict[int, List[Dict[str, Any]]] = {}
        for r in driven:
            b = int(float(r["rpm"]) // BIN_RPM)
            bins.setdefault(b, []).append(r)

        def _med(vals: List[float], digits: int = 2) -> Optional[float]:
            if not vals:
                return None
            s = sorted(vals)
            mid = len(s) // 2
            m = s[mid] if len(s) % 2 else 0.5 * (s[mid - 1] + s[mid])
            return round(m, digits)

        bin_rows: List[Dict[str, Any]] = []
        for b in sorted(bins):
            pts = bins[b]
            bin_rows.append({
                "speed_bin": f"{b * BIN_RPM}–{(b + 1) * BIN_RPM} rpm",
                "sample_count": len(pts),
                "median_rpm": _med([float(x["rpm"]) for x in pts], 0),
                "median_current_a": _med([float(x["current"]) for x in pts if isinstance(x.get("current"), (int, float))], 3),
                "median_voltage_v": _med([float(x["voltage"]) for x in pts if isinstance(x.get("voltage"), (int, float))], 2),
                "median_power_w": _med([float(x["power"]) for x in pts if isinstance(x.get("power"), (int, float))], 1),
                "median_housing_c": _med([float(x["housing"]) for x in pts if isinstance(x.get("housing"), (int, float))], 1),
            })

        return {
            "mode": mode,
            "source_kind": source_kind,
            "qualified_sessions_used": len(elig_sessions),
            "driven_rows": len(driven),
            "meets_training_gate": len(elig_sessions) >= POLICY["min_sessions"],
            "scope": "PHYSICAL_CANDIDATE_ONLY" if mode == "PHYSICAL" else "SIMULATION_RESEARCH",
            "bins": bin_rows[:12],
            "note": (
                f"Summarised {len(driven)} valid driven row(s) across {len(bin_rows)} speed bin(s)."
                if bin_rows
                else "No valid driven rows (>100 rpm) found in qualifying sessions or active telemetry for this mode."
            ),
        }

    def _fault_experiences(self, mode: str, q: Dict[str, Any], incident_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """Gather verified fault experiences & recovery handovers strictly within `mode`."""
        experiences: List[Dict[str, Any]] = []
        seen: set = set()
        if hasattr(self.diag, "registry"):
            try:
                incs = self.diag.registry.list(mode, limit=25)
                if incident_id:
                    incs = sorted(incs, key=lambda i: 0 if i.get("id") == incident_id else 1)
                for inc in incs[:12]:
                    iid = inc.get("id")
                    if not iid:
                        continue
                    key = f"inc:{iid}"
                    seen.add(key)
                    experiences.append({
                        "kind": "incident",
                        "id": iid,
                        "title": inc.get("title") or iid,
                        "state": inc.get("state"),
                        "severity": inc.get("severity"),
                        "eligible_for_fault_training": bool(inc.get("verified_fault_label") and mode == "PHYSICAL"),
                        "provenance": "SIMULATED" if mode == "SIMULATION" else "OBSERVED",
                        "note": inc.get("summary") or inc.get("condition") or "",
                    })
            except Exception:  # noqa: BLE001
                pass
        for ho in (q.get("handovers") or [])[:12]:
            rid = ho.get("recovery_id")
            if not rid or f"ho:{rid}" in seen:
                continue
            seen.add(f"ho:{rid}")
            experiences.append({
                "kind": "recovery_outcome",
                "id": rid,
                "incident_id": ho.get("incident_id"),
                "title": f"Recovery {ho.get('recovery_id')} ({ho.get('verdict')})",
                "state": ho.get("verdict"),
                "eligible_for_fault_training": bool((ho.get("p7") or {}).get("eligible_for_physical_model_training")),
                "provenance": (ho.get("p7") or {}).get("confirmation_provenance") or mode,
                "note": (ho.get("reasons") or ["Reviewed individually by verification criteria"])[0],
            })
        return experiences

    def _reference_profiles(self, mode: str) -> Dict[str, Any]:
        """Read-only view of existing reference profiles & statistical versions for `mode`."""
        profiles: List[Dict[str, Any]] = []
        if mode == "PHYSICAL":
            refs = getattr(getattr(self.diag, "service", None), "references", None)
            if refs is not None:
                try:
                    rr = refs.readiness()
                    act = refs.active()
                    if act:
                        profiles.append({
                            "id": f"ref-v{act.get('version')}",
                            "kind": "statistical_healthy_reference",
                            "version": act.get("version"),
                            "state": act.get("state", "ACTIVE"),
                            "device_id": act.get("device_id"),
                            "scope": "PHYSICAL",
                        })
                    for cand in (refs.list_candidates() if hasattr(refs, "list_candidates") else [])[:6]:
                        profiles.append({
                            "id": cand.get("id"),
                            "kind": "statistical_reference_candidate",
                            "version": cand.get("version"),
                            "state": cand.get("state"),
                            "device_id": cand.get("device_id"),
                            "scope": "PHYSICAL",
                        })
                    return {"readiness": rr, "profiles": profiles}
                except Exception:  # noqa: BLE001
                    pass
        else:
            att = getattr(self.diag, "attestation", None)
            orch = getattr(getattr(self.diag, "service", None), "orch", None)
            if att is not None:
                try:
                    ref_data = att.references(orch)
                    act_ver = ref_data.get("active_version")
                    for v in (ref_data.get("versions") or [])[-6:]:
                        profiles.append({
                            "id": f"sim-ref-v{v.get('version')}",
                            "kind": "simulation_reference",
                            "version": v.get("version"),
                            "state": "ACTIVE" if v.get("version") == act_ver else v.get("status", "RECORDED"),
                            "device_id": "SIMULATOR",
                            "scope": "SIMULATION",
                        })
                    return {"readiness": {"state": "ACTIVE" if act_ver else "AVAILABLE", "detail": f"Active sim reference: {act_ver or 'sim-c1'}"}, "profiles": profiles}
                except Exception:  # noqa: BLE001
                    pass
        return {"readiness": {"state": "UNAVAILABLE", "detail": "No active statistical reference loaded"}, "profiles": profiles}

    def learn_from_results(self, mode: str, user: str, *, seed: int = 7, incident_id: Optional[str] = None) -> Dict[str, Any]:
        """Execute supported Continuous Intelligence operations cleanly across full or partial evidence.

        Never fabricates training readiness, never leaks between PHYSICAL and SIMULATION modes, and never auto-activates a model.
        """
        mode = self._mode(mode)
        self._qual_cache.pop(mode, None)
        q = self.qualify_fresh(mode)
        elig = [r for r in q["sessions"] if (r.get("tasks") or {}).get("healthy_reference", {}).get("eligible") and not r.get("duplicate_of")]
        patterns = self._observed_patterns(mode, q)
        experiences = self._fault_experiences(mode, q, incident_id=incident_id)
        refs = self._reference_profiles(mode)

        with self._mu:
            st = self._modes[mode]
            running = any(j["status"] in ("QUEUED", "RUNNING") for j in st.jobs)
            cur_models = list(st.models)
            cur_datasets = list(st.datasets)

        action_taken = "assessment_only"
        action_detail = None
        holdout_result = None
        candidate_model = None

        if not running and len(elig) >= POLICY["min_sessions"]:
            uncompared = next((m for m in reversed(cur_models) if not m.get("holdout") and m.get("state") == "VALIDATED"), None)
            if uncompared is not None:
                holdout_result = self.compare(mode, uncompared["id"], user)
                candidate_model = uncompared["id"]
                action_taken = "holdout_compared"
                action_detail = f"Evaluated candidate {uncompared['id']} on held-out split ({holdout_result.get('verdict')}); manual activation remains required."
            else:
                elig_ids = sorted(r["session"] for r in elig)
                latest_ds = next((d for d in reversed(cur_datasets) if d.get("status") == "READY" and sorted(d.get("sessions") or []) == elig_ids), None)
                if latest_ds is None:
                    ds_out = self.build_dataset(mode, user, task="healthy_reference", seed=seed)
                    if ds_out.get("id"):
                        latest_ds = ds_out
                if latest_ds and latest_ds.get("id"):
                    has_model_for_ds = any(m.get("dataset_id") == latest_ds["id"] and m.get("state") != "REJECTED" for m in cur_models)
                    if not has_model_for_ds:
                        job = self.start_training(mode, user, dataset_id=latest_ds["id"], seed=seed, wait=True)
                        candidate_model = job.get("model_id")
                        action_taken = "candidate_trained"
                        if candidate_model:
                            holdout_result = self.compare(mode, candidate_model, user)
                            action_taken = "candidate_trained_and_compared"
                            action_detail = f"Built split {latest_ds['id']}, trained {candidate_model}, and ran holdout check ({holdout_result.get('verdict')}); manual confirmation required to activate."
                        else:
                            action_detail = f"Dataset {latest_ds['id']} split ready; training status: {job.get('status')}."
                    else:
                        action_taken = "dataset_and_models_current"
                        action_detail = f"Evaluated {len(elig)} qualifying recordings; candidate models are already up to date on dataset {latest_ds['id']}."
        else:
            missing_n = max(0, POLICY["min_sessions"] - len(elig))
            action_detail = (
                f"Assessed {len(q['sessions'])} recording(s) ({len(elig)}/{POLICY['min_sessions']} qualifying), {len(experiences)} experience record(s), and {patterns['driven_rows']} driven pattern row(s). Needs {missing_n} more qualifying recording(s) before candidate model training."
            )

        assessment = {
            "at": self.wall(),
            "by": user,
            "mode": mode,
            "status": "completed" if len(elig) >= POLICY["min_sessions"] else ("partial" if (patterns["driven_rows"] > 0 or len(q["sessions"]) > 0 or len(experiences) > 0) else "insufficient"),
            "training_ready": len(elig) >= POLICY["min_sessions"],
            "eligible_count": len(elig),
            "required_count": POLICY["min_sessions"],
            "total_sessions": len(q["sessions"]),
            "observed_patterns": patterns,
            "fault_experiences_count": len(experiences),
            "action_taken": action_taken,
            "candidate_model": candidate_model,
            "holdout_verdict": (holdout_result or {}).get("verdict"),
            "summary": action_detail,
        }
        with self._mu:
            st = self._modes[mode]
            st.latest_assessment = assessment
            self._log(st, "learning_assessment", user, eligible=len(elig), action=action_taken, model=candidate_model)
            self._flush()
        self._state_cache.pop(mode, None)
        return {"mode": mode, "assessment": assessment, "state": self.state(mode)}

    # ------------------------------------------------------------------ state for the page
    def state(self, mode: str) -> Dict[str, Any]:
        mode = self._mode(mode)
        q = self._qualify_ro(mode)
        with self._mu:
            st = self._modes[mode]
            st_sig = (
                len(st.datasets),
                len(st.jobs),
                tuple((j.get("id"), j.get("status"), j.get("progress")) for j in st.jobs[-3:]),
                len(st.models),
                st.active_id,
                len(st.shadow),
                len(st.history),
                len(st.knowledge),
                sum(1 for k in st.knowledge if k.get("status") == "REVOKED"),
            )
            pred_modes = getattr(getattr(self.diag, "prediction", None), "_modes", None)
            pred_key = getattr(pred_modes.get(mode), "cache_key", None) if isinstance(pred_modes, dict) and mode in pred_modes else None
            live_rows = self._live_rows(mode)
            live_sig = (len(live_rows), live_rows[-1].get("t") if live_rows else None)
            cache_key = (id(q), st_sig, pred_key, live_sig)
            cached = self._state_cache.get(mode)
            if cached and cached[0] == cache_key:
                return clone(cached[1])
            models = [self._slim(m) for m in reversed(st.models)]
            active = next((m for m in models if m["id"] == st.active_id), None)
            jobs = copy.deepcopy(list(reversed(st.jobs))[:30])
            datasets = copy.deepcopy(list(reversed(st.datasets))[:20])
            shadow = copy.deepcopy(list(reversed(st.shadow))[:10])
            history = copy.deepcopy(list(reversed(st.history))[:60])
            knowledge = copy.deepcopy(list(reversed(st.knowledge))[:30])
        n_elig = q["funnel"][4]["count"]
        if active:
            readiness = {"state": "ACTIVE_MODEL", "detail": f"{active['id']} is the active reference model"}
        elif any(m["state"] != "QUARANTINED" for m in models):
            readiness = {"state": "CANDIDATES_ONLY", "detail": "candidate models exist; none is active"}
        elif n_elig >= POLICY["min_sessions"]:
            readiness = {"state": "READY_TO_TRAIN", "detail": f"{n_elig} eligible sessions; a dataset can be built"}
        else:
            readiness = {"state": "INSUFFICIENT_EVIDENCE", "detail": f"{n_elig} of {POLICY['min_sessions']} eligible sessions needed before a dataset can be built"}
        n_blocked = sum(1 for m in models if m["state"] == "QUARANTINED")
        if n_blocked and not active:
            readiness["detail"] += f"; no validated active model is available ({n_blocked} quarantined model(s) can never be activated)"
        limits = ["there are zero VERIFIED_PHYSICAL recordings; physical learning is unavailable until verified evidence exists" if mode == "PHYSICAL" and q["class_counts"].get("VERIFIED_PHYSICAL", 0) == 0
                  else ("simulation results are research evidence only and say nothing about the physical motor" if mode == "SIMULATION" else "physical models cover only the speeds and conditions seen in training"),
                  "no independent healthy confirmation or fault labels exist; models learn unconfirmed-healthy candidates only",
                  "detection recall is unavailable without independently labelled faults", "model activation never changes motor protection, firmware or manual control"]
        drift = self.drift(mode)
        fc = self.forecast_calibration(mode)
        cal_plan = self._calibration_plan(mode, q, fc, models, active)
        task_readiness = {t["task"]: t for t in cal_plan["tasks"]}
        observed_patterns = self._observed_patterns(mode, q)
        fault_experiences = self._fault_experiences(mode, q)
        reference_profiles = self._reference_profiles(mode)
        with self._mu:
            latest_assessment = copy.deepcopy(self._modes[mode].latest_assessment)
        payload = {
            "mode": mode, "engine": ENGINE_VERSION, "policy": POLICY, "generated_at": self.wall(), "readiness": readiness,
            "operating_envelope": operating_envelope_dict(),
            "qualification": self._compact_qualification_for_state(q), "datasets": datasets,
            "jobs": jobs, "models": models, "active_model": active, "shadow": shadow, "history": history, "knowledge": knowledge, "drift": drift,
            "forecast_calibration": fc, "calibration_plan": cal_plan, "task_readiness": task_readiness, "limitations": limits,
            "observed_patterns": observed_patterns,
            "fault_experiences": fault_experiences,
            "reference_profiles": reference_profiles,
            "latest_assessment": latest_assessment,
            "families": [
                {"family": "robust_reference", "supported": True, "description": "per-speed-bin median/MAD reference of current, voltage and power learned from session-split candidate-healthy windows"},
                self._family_readiness(q)[0], self._family_readiness(q)[1], self._family_readiness(q)[2]],
            "copilot_context": {"p7_readiness": readiness["state"], "eligible_sessions": n_elig, "active_model": active["id"] if active else None, "models": len(models),
                                "verified_physical_sessions": q["class_counts"].get("VERIFIED_PHYSICAL", 0), "drift": drift.get("status")}}
        self._state_cache[mode] = (cache_key, clone(payload))
        return payload
