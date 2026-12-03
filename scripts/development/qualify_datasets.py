#!/usr/bin/env python
"""Dataset qualification (read-only). Re-runnable; writes ONE json file and never edits inputs.

Usage (repo root):  python scripts/development/qualify_datasets.py [--out docs/reports/physical_validation/dataset_qualification.json]

Part 1  audit of sessions/*_physical (session.json + readings.csv + events.csv)
Part 2  analysis of backend/data/diagnostics/ctl_*.jsonl (ctl + cfgx frames), segmented by firmware boot/build and by max_duty window
Part 3  look for operator-reported numbers (voltage/current) in the other recorded data (sessions, sqlite telemetry)

Honesty rules: nothing is inferred silently. Voltage from the ctl 'vc' field is DERIVED (vnom / vc) and labelled as such.
The ctl frames carry no setpoint rpm, voltage or current, so no setpoint error is computed.
"""
import argparse, csv, glob, json, math, os, sqlite3, statistics as st, sys, collections

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
CHANNELS = ["rpm[rpm]", "current[A]", "voltage[V]", "power[W]", "housing_temp[C]", "ambient_temp[C]", "duty[%]", "vib_rms[g]", "score"]
TEMPLATE = (1200.0, 1.5, 24.0, 30.0)  # rpm, A, V, duty% seen in test-fixture rows
OPERATOR = {  # operator-reported, NOT original data
    "pt_38p5": {"pwm": 38.5, "rpm": 1469, "volt": 12.70, "amp": 0.226},
    "pt_70": {"pwm": 70.0, "rpm": (2179, 2188), "volt": 11.49, "amp": 0.836},
    "pt_full": {"pwm": (95.7, 100.0), "rpm": 2373, "volt": 9.39, "amp": 1.504},
    "max_rpm": 2435, "unloaded_volt": 13.26}
RPM_PLAUSIBLE_MAX = 3600.0  # 1.2 x approved 3000 rpm overspeed trip; above this a Hall reading is not credible


def fnum(x):
    try:
        v = float(x)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def sd(v):
    return st.pstdev(v) if len(v) > 1 else 0.0


# ----------------------------------------------------------------------------- part 1
def audit_session(d):
    sid = os.path.basename(d)
    meta = json.load(open(os.path.join(d, "session.json"), encoding="utf-8"))
    prov = meta.get("provenance") or {}
    out = {"session_id": sid, "stopped": meta.get("stopped_at_iso") is not None,
           "json_sample_count": meta.get("sample_count"), "json_duration_s": meta.get("duration_s"),
           "provenance_device_id": prov.get("device_id"), "provenance_firmware": prov.get("firmware"),
           "provenance_handshake": prov.get("handshake"), "has_provenance_block": bool(prov),
           "trigger": meta.get("trigger")}
    with open(os.path.join(d, "readings.csv"), encoding="utf-8", newline="") as f:
        rd = list(csv.DictReader(f))
    cols = list(rd[0].keys()) if rd else []
    out["rows"] = len(rd)
    try:
        with open(os.path.join(d, "events.csv"), encoding="utf-8", newline="") as f:
            ev = list(csv.DictReader(f))
    except FileNotFoundError:
        ev = []
    evc = collections.Counter(e.get("event_type") for e in ev)
    out["event_rows"] = len(ev)
    out["event_types"] = dict(evc)
    out["row_count_mismatch_vs_json"] = (meta.get("sample_count") != len(rd))
    ch = {}
    for c in CHANNELS:
        if c not in cols:
            continue
        vc = c.split("[")[0] + "_valid"
        vals = []
        for r in rd[1:] if c == "rpm[rpm]" and False else rd:
            v = fnum(r.get(c))
            ok = r.get(vc, "1") in ("1", "True", "true") if vc in r else True
            if v is not None and ok:
                vals.append(v)
        if vals:
            ch[c] = {"n": len(vals), "mean": round(st.fmean(vals), 4), "std": round(sd(vals), 4), "min": min(vals), "max": max(vals),
                     "distinct": len(set(vals)), "range": round(max(vals) - min(vals), 4)}
        else:
            ch[c] = {"n": 0}
    out["channels"] = ch
    # constant-run / template detection on (rpm, current, voltage, duty)
    tup = []
    for r in rd:
        t = tuple(fnum(r.get(k)) for k in ("rpm[rpm]", "current[A]", "voltage[V]", "duty[%]"))
        tup.append(t if None not in t else None)
    valid = [t for t in tup if t is not None]
    out["all_four_valid_rows"] = len(valid)
    if valid:
        mode, cnt = collections.Counter(valid).most_common(1)[0]
        longest = run = 1
        for a, b in zip(valid, valid[1:]):
            run = run + 1 if a == b else 1
            longest = max(longest, run)
        out["modal_tuple"] = mode
        out["modal_tuple_fraction"] = round(cnt / len(valid), 4)
        out["longest_constant_run_rows"] = longest
        out["matches_1200_1p5_24_30_template"] = sum(1 for t in valid if t == TEMPLATE) / len(valid)
    ss = collections.Counter(r.get("score_status") for r in rd)
    out["score_status"] = dict(ss)
    out["has_sound_columns"] = "sound_dbfs[dBFS]" in cols
    out["has_vib_spectral_columns"] = "vib_dom_freq[Hz]" in cols
    if out["has_sound_columns"]:
        sv = [fnum(r.get("sound_dbfs[dBFS]")) for r in rd if r.get("sound_valid") in ("1", "True", "true")]
        sv = [x for x in sv if x is not None]
        out["sound_valid_rows"] = len(sv)
        out["sound_std"] = round(sd(sv), 4) if sv else None
    return out


def classify(o):
    """Provisional: every physical session lacks provenance, so none can be called physically verified."""
    tags, reasons = [], []
    n = o["rows"]
    ch = o["channels"]
    if n < 10:
        return ["unqualified_empty_or_stub"], ["fewer than 10 rows"]
    mtf = o.get("matches_1200_1p5_24_30_template", 0) or 0
    modal = o.get("modal_tuple_fraction", 0) or 0
    if mtf >= 0.2:
        reasons.append("%.0f%% of rows equal the 1200 rpm/1.5 A/24 V/30%% template" % (100 * mtf))
        return ["test_fixture"], reasons
    if modal >= 0.9 and n >= 10:
        reasons.append("%.0f%% of rows are one identical (rpm,A,V,duty) tuple" % (100 * modal))
        return ["test_fixture"], reasons

    def rng(k):
        return ch.get(k, {}).get("range", 0) if ch.get(k, {}).get("n", 0) > 1 else 0

    def nn(k):
        return ch.get(k, {}).get("n", 0)
    rpm_rng = rng("rpm[rpm]")
    if nn("rpm[rpm]") >= 30 and rpm_rng >= 200 and ch["rpm[rpm]"]["distinct"] >= 10:
        tags.append("rpm_conditioned")
    if nn("current[A]") >= 30 and nn("voltage[V]") >= 30 and ch["current[A]"]["std"] > 0 and ch["voltage[V]"]["std"] > 0:
        tags.append("electrical")
    if nn("housing_temp[C]") >= 30 and rng("housing_temp[C]") >= 2.0:
        tags.append("thermal")
    if nn("vib_rms[g]") >= 30 and ch["vib_rms[g]"]["std"] > 0:
        tags.append("vibration")
    if o.get("has_sound_columns") and (o.get("sound_valid_rows") or 0) >= 30 and (o.get("sound_std") or 0) > 0:
        tags.append("acoustic")
    ss = o.get("score_status", {})
    nbad = sum(v for k, v in ss.items() if k not in ("OK", "", "None", None))
    nok = ss.get("OK", 0)
    evt = o.get("event_types", {})
    fault_ev = sum(v for k, v in evt.items() if k and any(w in k for w in ("ALERT", "FAULT", "INCIDENT", "TRIP", "STOP_REASON", "WARNING")))
    if n >= 60 and nbad / max(1, n) > 0.2:
        tags.append("investigation")
        reasons.append("%.0f%% of rows have non-OK score status" % (100 * nbad / n))
    elif fault_ev >= 3:
        tags.append("investigation")
        reasons.append("%d fault/alert-type events" % fault_ev)
    if n >= 120 and nok / n >= 0.95 and nn("rpm[rpm]") >= 0.9 * n and ch["rpm[rpm]"]["mean"] > 0 and ch["rpm[rpm]"]["std"] / ch["rpm[rpm]"]["mean"] <= 0.05 and "investigation" not in tags:
        tags.append("healthy_reference_candidate")
        reasons.append("steady rpm (CV<=5%), >=95% OK score, >=120 rows")
    if not tags:
        tags.append("unqualified_low_information")
        reasons.append("no channel shows usable variation")
    return tags, reasons


def part1():
    res = []
    for d in sorted(glob.glob(os.path.join(ROOT, "sessions", "*_physical"))):
        try:
            o = audit_session(d)
            o["classes"], o["class_reasons"] = classify(o)
            o["provenance_ok"] = bool(o["provenance_device_id"] and o["provenance_firmware"] and o["provenance_handshake"])
        except Exception as e:  # report, never hide
            o = {"session_id": os.path.basename(d), "error": repr(e)}
        res.append(o)
    summ = collections.Counter()
    for o in res:
        for c in o.get("classes", ["error"]):
            summ[c] += 1
    return {"count": len(res), "provenance_ok_count": sum(1 for o in res if o.get("provenance_ok")),
            "zero_row_count": sum(1 for o in res if o.get("rows") == 0),
            "class_counts": dict(summ), "sessions": res}


# ----------------------------------------------------------------------------- part 2
def load_ctl(path):
    rows, bad = [], 0
    with open(path, encoding="utf-8") as f:
        for ln in f:
            try:
                rows.append(json.loads(ln))
            except ValueError:
                bad += 1  # a truncated tail line while the file is being appended
    return rows, bad


def seg_stats(frames, cap):
    """frames: ctl frames of one window (consecutive)."""
    ap = [fr["ap"] for fr in frames]
    run = [fr for fr in frames if fr["ap"] > 0.5]
    out = {"frames": len(frames), "driven_frames": len(run)}
    if not run:
        return out
    acc = run[-1]["acc"] - run[0]["acc"]
    rej = run[-1]["rej"] - run[0]["rej"]
    out["pulse_reject_rate_driven_span"] = round(rej / (acc + rej), 5) if acc + rej > 0 and acc >= 0 and rej >= 0 else None
    out["saturated_fraction_of_driven"] = round(sum(1 for fr in run if fr["ap"] >= cap - 0.15) / len(run), 4)
    rf = [fr["rf"] for fr in run if 0 < fr["rf"] <= RPM_PLAUSIBLE_MAX]
    out["rf_max_plausible"] = max(rf) if rf else None
    out["implausible_rr_frames_gt3600"] = sum(1 for fr in frames if fr["rr"] > RPM_PLAUSIBLE_MAX)
    out["implausible_rf_frames_gt3600"] = sum(1 for fr in frames if fr["rf"] > RPM_PLAUSIBLE_MAX)
    return out


def plateaus(frames, cap, vnom, min_s=6.0, tol=1.0):
    """Runs of driven frames whose ap stays within +-tol of the run's first-half median; steady region = last half."""
    res, cur = [], []

    def flush():
        if len(cur) < 8:
            return
        dur = (cur[-1]["ts"] - cur[0]["ts"]) / 1000.0
        if dur < min_s:
            return
        s = cur[len(cur) // 2:]
        rf = [x["rf"] for x in s]
        rr = [x["rr"] for x in s]
        apv = [x["ap"] for x in s]
        rqv = [x["rq"] for x in s]
        vcs = [x["vc"] for x in s]
        acc = s[-1]["acc"] - s[0]["acc"]
        rej = s[-1]["rej"] - s[0]["rej"]
        vcm = st.fmean(vcs)
        res.append({"seq_start": cur[0]["seq"], "seq_end": cur[-1]["seq"], "ts_unix_start": cur[0]["ts_unix"], "duration_s": round(dur, 1), "steady_frames": len(s),
                    "ap_mean": round(st.fmean(apv), 2), "rq_mean": round(st.fmean(rqv), 2), "rq_minus_ap_mean": round(st.fmean(rqv) - st.fmean(apv), 3),
                    "rf_mean": round(st.fmean(rf), 1), "rf_std": round(sd(rf), 1), "rr_mean": round(st.fmean(rr), 1), "rr_std": round(sd(rr), 1),
                    "rr_minus_rf_mean": round(st.fmean(rr) - st.fmean(rf), 2), "rf_cv_pct": round(100 * sd(rf) / st.fmean(rf), 2) if st.fmean(rf) > 0 else None,
                    "ff_mean": round(st.fmean(x["ff"] for x in s), 2), "pi_p_mean": round(st.fmean(x["kp"] for x in s), 2), "pi_i_mean": round(st.fmean(x["ki"] for x in s), 2),
                    "saturated_fraction": round(sum(1 for x in s if x["ap"] >= cap - 0.15) / len(s), 3), "cap_pct": cap,
                    "pulse_reject_rate": round(rej / (acc + rej), 5) if acc + rej > 0 and acc >= 0 and rej >= 0 else None,
                    "vc_mean": round(vcm, 3), "derived_bus_v_if_vc_unclamped": round(vnom / vcm, 2) if 0.6 < vcm < 1.6 and abs(vcm - 1.0) > 1e-9 else None})
    for fr in frames:
        if fr["ap"] <= 0.5:
            flush(); cur = []
            continue
        if cur:
            med = st.median(x["ap"] for x in cur[: max(3, len(cur) // 2)])
            if abs(fr["ap"] - med) > tol or fr["seq"] < cur[-1]["seq"]:
                flush(); cur = []
        cur.append(fr)
    flush()
    return res



def band_stats(frames, lo, hi, vnom):
    """Frame-level statistics for frames whose applied duty lies in [lo, hi] (not required to be a stable plateau)."""
    b = [f for f in frames if lo <= f["ap"] <= hi and 0 < f["rf"] <= RPM_PLAUSIBLE_MAX]
    if not b:
        return {"frames": 0}
    rf = sorted(f["rf"] for f in b)
    q = lambda p: rf[min(len(rf) - 1, int(p * (len(rf) - 1)))]
    vcs = [f["vc"] for f in b if 0.6 < f["vc"] < 1.6 and f["vc"] != 1.0]
    acc = b[-1]["acc"] - b[0]["acc"]
    return {"frames": len(b), "rf_median": q(0.5), "rf_p05": q(0.05), "rf_p95": q(0.95), "rf_mean": round(st.fmean(rf), 1),
            "rw_median": st.median(f["rw"] for f in b), "ap_mean": round(st.fmean(f["ap"] for f in b), 2),
            "vc_mean": round(st.fmean(vcs), 3) if vcs else None, "derived_bus_v_mean": round(vnom / st.fmean(vcs), 2) if vcs else None,
            "derived_bus_v_p05_p95": [round(vnom / q2, 2) for q2 in (sorted(vcs)[int(0.95 * (len(vcs) - 1))], sorted(vcs)[int(0.05 * (len(vcs) - 1))])] if vcs else None}


def robust_max_rpm(frames):
    """Highest windowed rpm (rw) among driven frames where the filtered rpm agrees with it (|rf-rw|<=150) - excludes single-frame Hall glitches."""
    v = [f["rw"] for f in frames if f["ap"] > 0.5 and 0 < f["rw"] <= RPM_PLAUSIBLE_MAX and abs(f["rf"] - f["rw"]) <= 150]
    g = [f["rf"] for f in frames if f["ap"] > 0.5 and 0 < f["rf"] <= RPM_PLAUSIBLE_MAX and abs(f["rf"] - f["rw"]) > 150]
    return {"agreeing_rw_max": max(v) if v else None, "rf_glitch_frames_disagreeing_with_rw": len(g), "rf_glitch_max": max(g) if g else None}


def part2(path):
    rows, bad = load_ctl(path)
    # boot segments: seq reset to a lower value
    segs, cur, prev = [], [], None
    for r in rows:
        if prev is not None and r["seq"] < prev["seq"]:
            segs.append(cur); cur = []
        cur.append(r); prev = r
    if cur:
        segs.append(cur)
    out = {"file": os.path.relpath(path, ROOT), "lines_parsed": len(rows), "lines_unparseable": bad,
           "ctl_frames": sum(1 for r in rows if r["t"] == "ctl"), "cfgx_frames": sum(1 for r in rows if r["t"] == "cfgx"),
           "ts_unix_first": rows[0]["ts_unix"], "ts_unix_last": rows[-1]["ts_unix"], "boot_segments": []}
    all_windows = []
    for i, sg in enumerate(segs):
        cfg = [r for r in sg if r["t"] == "cfgx"]
        ctl = [r for r in sg if r["t"] == "ctl"]
        if not cfg:
            out["boot_segments"].append({"index": i, "note": "no cfgx frame", "ctl_frames": len(ctl)}); continue
        ident = {(c["elf"], c["build"], c["src"]) for c in cfg}
        c0 = cfg[0]
        windows, wcur, wcfg = [], [], None
        # a ctl frame belongs to the latest cfgx at or before it in file order; frames before the first cfgx use the first cfgx
        active = c0
        for r in sg:
            if r["t"] == "cfgx":
                if wcur and r["max_duty"] != active["max_duty"]:
                    windows.append((active, wcur)); wcur = []
                active = r
            else:
                wcur.append(r)
        if wcur:
            windows.append((active, wcur))
        # merge adjacent windows with equal max_duty
        merged = []
        for c, fr in windows:
            if merged and merged[-1][0]["max_duty"] == c["max_duty"]:
                merged[-1][1].extend(fr)
            else:
                merged.append((c, list(fr)))
        sd_ = {"index": i, "elf": c0["elf"], "build": c0["build"], "src": c0["src"], "single_identity": len(ident) == 1,
               "kp": c0["kp"], "ki": c0["ki"], "trim": c0["trim"], "vnom": c0["vnom"], "ff_points": c0["ffn"], "pulse_gating": c0["pg"],
               "ts_unix_start": ctl[0]["ts_unix"] if ctl else None, "ts_unix_end": ctl[-1]["ts_unix"] if ctl else None,
               "seq_min": min(r["seq"] for r in sg), "seq_max": max(r["seq"] for r in sg), "ctl_frames": len(ctl), "windows": []}
        for c, fr in merged:
            cap = c["max_duty"]
            w = {"max_duty": cap, "first_seq": fr[0]["seq"], "last_seq": fr[-1]["seq"], **seg_stats(fr, cap), "plateaus": plateaus(fr, cap, c["vnom"]), "robust_max": robust_max_rpm(fr),
                 "bands": {"ap_38_39": band_stats(fr, 38.0, 39.0, c["vnom"]), "ap_69p9_70p1": band_stats(fr, 69.9, 70.1, c["vnom"]), "ap_95p7_100": band_stats(fr, 95.7, 100.01, c["vnom"])}}
            sd_["windows"].append(w)
            all_windows.append((sd_, w, fr))
        out["boot_segments"].append(sd_)
    # operator comparison, plateaus pooled from every window
    pools = []
    for sg, w, fr in all_windows:
        for p in w["plateaus"]:
            pools.append({**p, "build_index": sg["index"], "build": sg["build"], "elf": sg["elf"], "src": sg["src"], "max_duty_window": w["max_duty"]})
    def sel(lo, hi):
        return [p for p in pools if lo <= p["ap_mean"] <= hi]
    cmp_ = {}
    for name, (lo, hi, want_rpm, want_v) in {"pt_38p5": (37.0, 40.0, 1469, 12.70), "pt_70": (69.5, 70.5, (2179, 2188), 11.49), "pt_full": (95.0, 100.01, 2373, 9.39)}.items():
        ps = sel(lo, hi)
        cmp_[name] = {"operator_rpm": want_rpm, "operator_volt": want_v, "ap_band": [lo, hi], "n_plateaus": len(ps),
                      "plateaus": [{k: p[k] for k in ("build_index", "src", "max_duty_window", "seq_start", "duration_s", "ap_mean", "rf_mean", "rf_std", "rr_mean", "saturated_fraction", "pulse_reject_rate", "vc_mean", "derived_bus_v_if_vc_unclamped")} for p in ps]}
    allctl = [r for r in rows if r["t"] == "ctl"]
    plaus = [r for r in allctl if 0 < r["rf"] <= RPM_PLAUSIBLE_MAX]
    out["max_rf_plausible_overall"] = max(r["rf"] for r in plaus)
    out["max_rr_plausible_overall"] = max(r["rr"] for r in allctl if r["rr"] <= RPM_PLAUSIBLE_MAX)
    out["max_rf_plausible_by_cap"] = {}
    for sg, w, fr in all_windows:
        k = "build%d_cap%g" % (sg["index"], w["max_duty"])
        v = [r["rf"] for r in fr if 0 < r["rf"] <= RPM_PLAUSIBLE_MAX]
        out["max_rf_plausible_by_cap"][k] = max(v) if v else None
    # unloaded: highest implied bus voltage (lowest unclamped vc while ff enabled and driven or idle?) -> report vc distribution only
    vcc = collections.Counter(round(r["vc"], 2) for r in allctl if r["vc"] != 1.0)
    out["vc_value_counts_top"] = vcc.most_common(10)
    out["vc_min_nonunity"] = min((r["vc"] for r in allctl if r["vc"] != 1.0), default=None)
    out["operator_comparison"] = cmp_
    out["operator_reported_reference"] = OPERATOR
    out["has_voltage_current_fields_in_ctl"] = False
    out["ctl_fields_present"] = sorted(allctl[0].keys())
    return out


# ----------------------------------------------------------------------------- part 3
def part3():
    res = {"searched": ["sessions/*/readings.csv voltage[V]/current[A] columns", "backend/data/motor_monitor.db telemetry", "backend/data/diagnostics/*.jsonl"], "hits": []}
    claims = [("voltage[V]", 12.70, 0.015), ("voltage[V]", 11.49, 0.015), ("voltage[V]", 9.39, 0.015), ("voltage[V]", 13.26, 0.015), ("current[A]", 1.504, 0.0006), ("current[A]", 0.836, 0.0006), ("current[A]", 0.226, 0.0006)]
    t_min = 1796152828.0  # first ctl frame; any session overlapping 2026-12-01 19:20 UTC onwards
    sess_after = []
    for d in sorted(glob.glob(os.path.join(ROOT, "sessions", "*"))):
        meta = json.load(open(os.path.join(d, "session.json"), encoding="utf-8"))
        if (meta.get("started_at_unix") or 0) >= t_min - 60 and "physical" in d:
            sess_after.append(os.path.basename(d))
        if "physical" not in d:
            continue
        try:
            rd = list(csv.DictReader(open(os.path.join(d, "readings.csv"), encoding="utf-8", newline="")))
        except OSError:
            continue
        for col, val, tol in claims:
            n = sum(1 for r in rd if (fnum(r.get(col)) is not None and abs(fnum(r[col]) - val) <= tol and r.get(col.split("[")[0] + "_valid", "1") == "1"))
            if n:
                res["hits"].append({"session": os.path.basename(d), "col": col, "value": val, "rows": n, "rows_total": len(rd)})
    res["physical_sessions_started_at_or_after_ctl_log_start"] = sess_after
    try:
        c = sqlite3.connect("file:" + os.path.join(ROOT, "backend", "data", "motor_monitor.db").replace("\\", "/") + "?mode=ro", uri=True)
        mx = c.execute("select count(*), min(timestamp), max(timestamp) from telemetry").fetchone()
        res["sqlite_telemetry"] = {"rows": mx[0], "ts_min": mx[1], "ts_max": mx[2], "overlaps_ctl_log_window": bool(mx[2] and mx[2] >= t_min)}
        c.close()
    except Exception as e:
        res["sqlite_telemetry"] = {"error": repr(e)}
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(ROOT, "docs", "reports", "physical_validation", "dataset_qualification.json"))
    ap.add_argument("--ctl", default=None)
    a = ap.parse_args()
    ctl = a.ctl or sorted(glob.glob(os.path.join(ROOT, "backend", "data", "diagnostics", "ctl_*.jsonl")))[-1]
    result = {"schema": "torqva-dataset-qualification-v1", "generated_by": "scripts/development/qualify_datasets.py", "rpm_plausible_max": RPM_PLAUSIBLE_MAX,
              "part1_sessions": part1(), "part2_ctl": part2(ctl), "part3_voltage_current_search": part3()}
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=1, default=str)
    print("wrote", a.out)


if __name__ == "__main__":
    main()
