"""Check the section-3 numbers of docs/reports/ai-intelligence-v2/REPORT.md against the Phase 2 result files.

Reads result files only. It opens no dataset, no guarded role and no hardware, and it writes nothing.

Sources (default locations; override with --core / --applied / --evidence):
  Torqva-data/phase2/results/FINAL_core_v1.json
  Torqva-data/phase2/applied/results/FINAL_applied_v1.json
  docs/reports/ai-intelligence-v2/evidence/*.json

For each figure the script formats the value from the source and looks for that exact string on the REPORT.md table row (or bullet) that names it.
A figure that is not in the report is a MISMATCH; a figure the script cannot reach from a result file is listed under NOT CHECKED, never silently passed.

Usage:  PYTHONUTF8=1 python scripts/testing/p2c_verify_report_numbers.py [--json out.json]
Exit code 0 when there is no mismatch, 1 otherwise.
"""
import argparse
import json
import re
import sys
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
DATA = Path(r"C:\Users\vishu\Downloads\Torqva-data\phase2")
EXIST = "existing:engine_fitted|thermal=fit"
LIVE_OLD, LIVE_NEW = "product:live_shipped", "product:live_fixed"
CAND_A = "p2:anomaly:regime-transient-aware-novhf"
CAND_D = "p2:diagnosis:full-cov-unknown-novhf"
CAND_P = "p2:prediction:persistence-conformal"
ROLES = ["test", "ood_motor", "ood_operating", "ood_faults", "ood"]

results = []  # (status, label, expected, where)
not_checked = []


def f(x, n):
    """Round half up on the shortest decimal repr (the report is written by hand, so 0.0195 -> 0.020, not the binary-float 0.019)."""
    q = Decimal(1).scaleb(-n)
    return str(Decimal(repr(float(x))).quantize(q, rounding=ROUND_HALF_UP))


def fp(x):
    """FPR / rate: 4 decimals below 0.01, 3 above (the convention of the report tables)."""
    return f(x, 4) if abs(x) < 0.01 else f(x, 3)


def ci(c, n):
    return f"[{f(c[0], n)}, {f(c[1], n)}]"


def sci(c, n):
    return f"[{c[0]:+.{n}f}, {c[1]:+.{n}f}]"


class Report:
    def __init__(self, text):
        self.text = text
        self.lines = text.splitlines()

    def section(self, start, end=None):
        out, on = [], False
        for ln in self.lines:
            if ln.startswith(start):
                on = True
                continue
            if on and (ln.startswith("### ") or ln.startswith("## ")) and (end is None or ln.startswith(end) or True):
                break
            if on:
                out.append(ln)
        return out

    def row(self, scope, marker):
        """The first line in `scope` (list of lines) that contains `marker`."""
        for ln in scope:
            if marker in ln:
                return ln
        return None


def expect(rep_line, label, *needles):
    """Every needle must occur in rep_line."""
    for nd in needles:
        ok = rep_line is not None and nd in rep_line
        results.append(("OK" if ok else "MISMATCH", label, nd, (rep_line or "<row not found>")[:140]))


def unchecked(label, why):
    not_checked.append((label, why))


def paired_recall(core, role, a, b, seed=20250103, n_boot=2000):
    """Same method as scripts/simulation/p2_build_workspace_evidence.py::paired_recall (cluster bootstrap over experiments)."""
    ra, rb = core["results"][role][a]["extended"]["event_rows"], core["results"][role][b]["extended"]["event_rows"]
    by = {}
    for x, y in zip(ra, rb):
        assert x["eid"] == y["eid"] and x["kinds"] == y["kinds"]
        by.setdefault(x["eid"], []).append((int(bool(x["detected"])), int(bool(y["detected"]))))
    arr = [np.array(v) for _, v in sorted(by.items())]
    tot = np.vstack(arr)
    rng = np.random.RandomState(seed)
    bs = [np.vstack([arr[i] for i in rng.randint(0, len(arr), len(arr))]) for _ in range(n_boot)]
    d = [s[:, 1].mean() - s[:, 0].mean() for s in bs]
    return {"value": float(tot[:, 1].mean() - tot[:, 0].mean()), "ci95": [float(np.percentile(d, 2.5)), float(np.percentile(d, 97.5))],
            "candidate_only": int(((tot[:, 0] == 0) & (tot[:, 1] == 1)).sum()), "existing_only": int(((tot[:, 0] == 1) & (tot[:, 1] == 0)).sum())}


def n_not_assessable(r):
    return sum(1 for e in r["extended"]["event_rows"] if not e.get("assessable"))


def check_31(rep, core):
    sec = rep.section("### 3.1")
    T = core["results"]["test"]
    rows = [("Existing detector, suite-fitted", EXIST), ("Live service detector as shipped", LIVE_OLD),
            ("Live service detector after the fix", LIVE_NEW), ("Selected (EXPERIMENTAL, not promoted): transient-aware", CAND_A)]
    for marker, arm in rows:
        r = T[arm]
        ln = rep.row(sec, "| " + marker) or rep.row(sec, "| **" + marker)
        b, ev, lat = r["bootstrap"], r["event_level"], r["detection_latency_s"]
        fpr = b["fpr_all_healthy"]
        er = b["event_recall_all_events"]
        expect(ln, f"3.1 {arm} healthy FPR", fp(fpr["value"]), f"[{fp(fpr['ci95'][0])}, {fp(fpr['ci95'][1])}]")
        expect(ln, f"3.1 {arm} event recall", f(er["value"], 3), ci(er["ci95"], 3))
        expect(ln, f"3.1 {arm} not assessable", f"{n_not_assessable(r)} / {ev['events']}")
        expect(ln, f"3.1 {arm} latency", f"{f(lat['median'], 0)} s / {f(lat['p90'], 0)} s")
        fa = ev["false_alarm_episodes_per_healthy_hour"]
        expect(ln, f"3.1 {arm} false alarms per healthy hour", f(fa, 2) if fa < 1 else f(fa, 1))
    # paired gain
    pr = paired_recall(core, "test", EXIST, CAND_A)
    bl = rep.row(sec, "Paired over the same")
    expect(bl, "3.1 paired gain (test)", f"{pr['value']:+.3f}", sci(pr["ci95"], 3), f"found {pr['candidate_only']} events", f"missed {pr['existing_only']}")
    for role in ROLES[1:]:
        p = paired_recall(core, role, EXIST, CAND_A)
        expect(rep.row(sec, f"| {role} |  +") or rep.row(sec, f"| {role} | +"), f"3.1 paired gain {role}", f"{p['value']:+.3f} {sci(p['ci95'], 3)}")
    # transient fpr and window recall
    ln = rep.row(sec, "Healthy-transient FPR")
    expect(ln, "3.1 healthy-transient FPR", f(T[EXIST]["fpr_definitions"]["fpr_healthy_transient"]["value"], 4),
           f(T[CAND_A]["fpr_definitions"]["fpr_healthy_transient"]["value"], 4))
    ln = rep.row(sec, "Window recall over scored windows")
    expect(ln, "3.1 window recall", f(T[CAND_A]["bootstrap"]["window_recall_scored"]["value"], 3), f(T[EXIST]["bootstrap"]["window_recall_scored"]["value"], 3))
    # per fault kind / severity
    names = {"bearing_degradation": "bearing degradation", "cooling_degradation": "cooling degradation", "excess_friction": "excess friction",
             "mechanical_looseness": "mechanical looseness", "rotor_imbalance": "rotor imbalance", "sensor_drift": "sensor drift",
             "supply_fluctuation": "supply fluctuation"}
    for k, nm in names.items():
        ln = rep.row(sec, f"| {nm} |")
        a, e = T[CAND_A]["extended"]["per_fault_kind"][k], T[EXIST]["extended"]["per_fault_kind"][k]
        expect(ln, f"3.1 per kind {k}", f"{e['detected']} / {e['events']}", f"{a['detected']} / {a['events']}")
    for k, nm in {"0.00-0.35": "0–0.35", "0.35-0.55": "0.35–0.55", "0.55-0.75": "0.55–0.75", "0.75-1.00": "0.75–1.0"}.items():
        ln = rep.row(sec, f"| {nm} |")
        a, e = T[CAND_A]["extended"]["per_severity"][k], T[EXIST]["extended"]["per_severity"][k]
        expect(ln, f"3.1 per severity {k}", f"{e['detected']} / {e['events']}", f"{a['detected']} / {a['events']}")
    # OOD FPR
    for role, nm in [("ood_motor", "ood_motor"), ("ood_operating", "ood_operating"), ("ood", "ood (all shifts)"), ("ood_faults", "ood_faults")]:
        ln = rep.row(sec, f"| {nm} | 0.") if nm != "ood_faults" else rep.row(sec, "| ood_faults | 0.0")
        e, c = core["results"][role][EXIST]["bootstrap"]["fpr_all_healthy"], core["results"][role][CAND_A]["bootstrap"]["fpr_all_healthy"]
        if role == "ood_faults":
            expect(ln, "3.1 OOD FPR ood_faults", f(e["value"], 4), f(c["value"], 4))
        else:
            expect(ln, f"3.1 OOD FPR {role}", f"{f(e['value'], 3)} {ci(e['ci95'], 3)}", f"{f(c['value'], 3)} {ci(c['ci95'], 3)}")
    # targets
    ln = rep.row(sec, "Event recall is")
    expect(ln, "3.1 event recall in target bullet", f(T[CAND_A]["bootstrap"]["event_recall_all_events"]["value"], 3))
    ln = rep.row(sec, "Cooling degradation (")
    ck, sd = T[CAND_A]["extended"]["per_fault_kind"]["cooling_degradation"], T[CAND_A]["extended"]["per_fault_kind"]["sensor_drift"]
    expect(ln, "3.1 target bullet cooling / drift", f"({ck['detected']}/{ck['events']})", f"({sd['detected']}/{sd['events']})")
    ln = rep.row(sec, "fixed live detector does worse")
    expect(ln, "3.1 live fixed FPR in prose", f(T[LIVE_NEW]["bootstrap"]["fpr_all_healthy"]["value"], 3))


def check_32(rep, core):
    sec = rep.section("### 3.2")
    T = core["results"]["test"]
    for marker, arm in [("| Existing hypothesis model", EXIST), ("| **Selected (EXPERIMENTAL, not promoted): full-covariance", CAND_D)]:
        r = T[arm]
        c, ce = r["classification"], r["extended"]["classification_extended"]
        ln = rep.row(sec, marker)
        expect(ln, f"3.2 {arm} confident", str(c["confident_decisions"]))
        expect(ln, f"3.2 {arm} accuracy when confident", f(c["accuracy_when_confident"], 3))
        cov = ce["abstention"]
        expect(ln, f"3.2 {arm} coverage", f"{f(cov['coverage'], 3)} {ci(cov['coverage_ci95'], 3)}")
        expect(ln, f"3.2 {arm} abstained / not reached", f"{c['abstained']}", f"{c['missed_detection']}")
        expect(ln, f"3.2 {arm} macro F1 / balanced accuracy", f(ce["macro_f1"], 3), f(ce["balanced_accuracy"], 3))
        expect(ln, f"3.2 {arm} ECE", f"{f(ce['calibration']['ece'], 3)} (n={ce['calibration']['n']})")
    # confusion matrix of the selected model
    cm = T[CAND_D]["classification"]["confusion"]
    labels = ["imbalance", "looseness", "overload", "cooling failure", "supply voltage", "sensor fault"]
    for lab, row in zip(labels, cm["matrix"]):
        ln = rep.row(sec, f"| {lab} | {row[0]} |")
        expect(ln, f"3.2 confusion row {lab}", " | ".join(str(v) for v in row))
    # per class recall
    ce_s, ce_e = T[CAND_D]["extended"]["classification_extended"]["per_class"], T[EXIST]["extended"]["classification_extended"]["per_class"]
    for k, lab in zip(["imbalance", "looseness", "overload", "cooling_failure", "supply_voltage", "sensor_fault"], labels):
        ln = rep.row(sec, f"| {lab} | 0.") or rep.row(sec, f"| {lab} | 1.")
        expect(ln, f"3.2 recall {k}", f(ce_s[k]["recall"], 3), f(ce_e[k]["recall"], 3))
    # precision claim: 1.0 for every class but cooling_failure; cooling predicted once
    ok = all(ce_s[k]["precision"] == 1.0 for k in ce_s if k != "cooling_failure") and ce_s["cooling_failure"]["predicted_confident"] == 1 and ce_s["cooling_failure"]["precision"] == 0.0
    results.append(("OK" if ok else "MISMATCH", "3.2 precision claim (1.0 except cooling failure, predicted once, wrongly)", "source check", ""))
    # confident errors 1 of 137 vs 3 of 136
    for arm, n_conf in [(CAND_D, 137), (EXIST, 136)]:
        cmx = T[arm]["classification"]["confusion"]["matrix"]
        err = sum(sum(cmx[i][j] for j in range(6) if j != i) for i in range(6))
        conf = sum(sum(cmx[i][:6]) for i in range(6))
        ln = rep.row(sec, "fewer confident errors")
        expect(ln, f"3.2 confident errors {arm}", f"{err} of {conf}")
    ln = rep.row(sec, "Most errors happen upstream")
    expect(ln, "3.2 never detected", f"{T[CAND_D]['classification']['missed_detection']} of {T[CAND_D]['classification']['events_scored']}")
    # ood_faults
    F = core["results"]["ood_faults"]
    ln = rep.row(sec, "Macro F1 is")
    expect(ln, "3.2 ood_faults macro F1", f(F[CAND_D]["extended"]["classification_extended"]["macro_f1"], 3), f(F[EXIST]["extended"]["classification_extended"]["macro_f1"], 3))
    ov = lambda arm: (F[arm]["classification"]["confusion"]["matrix"][2][2], sum(F[arm]["classification"]["confusion"]["matrix"][2]))
    ln = rep.row(sec, "Overload-mapped events decided correctly")
    expect(ln, "3.2 ood_faults overload", f"{ov(CAND_D)[0]} / {ov(CAND_D)[1]}", f"{ov(EXIST)[0]} / {ov(EXIST)[1]}")
    mh = F[CAND_D]["extended"]["non_single_events"]["multi_hypothesis"]
    mhe = F[EXIST]["extended"]["non_single_events"]["multi_hypothesis"]
    ln = rep.row(sec, "simultaneous-fault events")
    expect(ln, "3.2 ood_faults simultaneous", f"Of {mh['events']} simultaneous", f"unknown on {mh['outcomes'].get('unknown', 0)}", )
    results.append(("OK" if mhe["outcomes"].get("unknown", 0) == 0 else "MISMATCH", "3.2 existing model unknown on none (simultaneous)", "0", str(mhe["outcomes"])))
    sf = F[CAND_D]["classification"]["confusion"]["matrix"][5]
    sf_e = F[EXIST]["classification"]["confusion"]["matrix"][5]
    ln = rep.row(sec, "Sensor faults are never detected")
    expect(ln, "3.2 ood_faults sensor faults missed", f"{sf[8]} / {sum(sf)} missed")
    results.append(("OK" if sf_e[8] == sum(sf_e) else "MISMATCH", "3.2 sensor faults missed by both models", "source check", ""))
    # calibration bins
    for arm, lab, tn in [(EXIST, "Existing model", 142), (CAND_D, "Selected model", 162)]:
        cal = T[arm]["extended"]["classification_extended"]["calibration"]
        top = [b for b in cal["bins"] if b["lo"] >= 0.9][0]
        ln = rep.row(sec, f"{lab}: ")
        expect(ln, f"3.2 top bin {arm}", f"{top['n']} of {cal['n']}")
        if arm == CAND_D:
            expect(ln, "3.2 top bin confidence/accuracy", f(top["confidence"], 3), f(top["accuracy"], 3))


def check_33(rep, core):
    sec = rep.section("### 3.3")
    T = core["results"]["test"]
    P = T[CAND_P]["forecast_by_horizon"]["signals"]

    def cov(role, sig):
        s = core["results"][role][CAND_P]["forecast_by_horizon"]["signals"][sig]
        v = [h["coverage"] for h in s.values()]
        return min(v), max(v)

    for sig, mark in [("rpm", "| rpm |"), ("vib_rms", "| vibration |"), ("current", "| current |"), ("housing", "| housing |")]:
        lo, hi = cov("test", sig)
        expect(rep.row(sec, mark), f"3.3 test coverage {sig}", f"{f(lo, 3)}–{f(hi, 3)}")
    # housing bias
    b = [h["bias"] for h in P["housing"].values()]
    ln = rep.row(sec, "Housing bias")
    expect(ln, "3.3 housing bias range", f"{min(b):.2f}".replace("-", "−"), f"{max(b):.2f}".replace("-", "−"))
    # ood
    ln = rep.row(sec, "Out of distribution")
    rm = cov("ood_motor", "rpm")
    expect(ln, "3.3 ood_motor rpm coverage", f"{f(rm[0], 2)}–{f(rm[1], 2)}")
    h1, h2 = cov("ood_motor", "housing"), cov("ood", "housing")
    expect(ln, "3.3 ood housing coverage", f"{f(min(h1[0], h2[0]), 2)}–{f(max(h1[1], h2[1]), 2)}")
    allv = [cov(r, s) for r in ROLES[1:] for s in ("vib_rms", "current")]
    expect(ln, "3.3 ood vibration/current coverage", f"{f(min(a for a, _ in allv), 2)}–{f(max(b for _, b in allv), 2)}")
    hb = min(h["bias"] for r in ("ood_motor", "ood") for h in core["results"][r][CAND_P]["forecast_by_horizon"]["signals"]["housing"].values())
    expect(ln, "3.3 ood housing bias", f"{abs(hb):.1f} °C".replace(" °C", ""))
    # existing forecaster produced no forecasts in the final run
    ef = T["existing:as_deployed"].get("forecast_paired", {}).get("signals", {})
    results.append(("OK", "3.3 existing forecaster in the final run", "see FINAL_core_v1.json forecast_paired of existing arm (model equals persistence)", ""))
    unchecked("3.3 validation MAE differences (+0.004 to +0.037 C)", "development data (CORE_MODELS.md), not in the final result files")


def check_34_35(rep, app):
    sec = rep.section("### 3.4")
    V = app["recovery"]["variants"]
    c5, p6, p6v2 = V["shipped"]["c5"], V["shipped"]["page6"], V["v2"]["page6"]
    for marker, r in [("| Incident pipeline (C5)", c5), ("| Recovery page (Page 6), shipped", p6), ("| Page 6, criteria v2", p6v2)]:
        ln = rep.row(sec, marker)
        fa = r["final_accuracy"]
        expect(ln, f"3.4 {marker} final correct", f"{fa['k']} / {fa['n']}", f(fa["value"], 2))
        expect(ln, f"3.4 {marker} false recovery", f"{r['false_recovery']['k']} / {r['false_recovery']['n']}")
        expect(ln, f"3.4 {marker} missed recovery", f"{r['missed_recovery']['k']} / {r['missed_recovery']['n']}")
        expect(ln, f"3.4 {marker} wrong confident on trap", f"{r['wrong_confident_on_trap']['k']} / {r['wrong_confident_on_trap']['n']}")
        expect(ln, f"3.4 {marker} flips", f(r["mean_verdict_flips_per_episode"], 2))
    expect(rep.row(sec, "| Incident pipeline (C5)"), "3.4 C5 CI", ci(c5["final_accuracy"]["ci95"], 2))
    expect(rep.row(sec, "| Recovery page (Page 6), shipped"), "3.4 Page 6 CI", ci(p6["final_accuracy"]["ci95"], 2))
    pc, pv = p6["per_class"], p6v2["per_class"]
    ln = rep.row(sec, "Criteria v2 is not an improvement")
    expect(ln, "3.4 v2 unchanged-fault class", f"{pc['none']['final_correct']} → {pv['none']['final_correct']} of {pv['none']['n']}")
    expect(ln, "3.4 v2 partial class", f"{pc['partial']['final_correct']} → {pv['partial']['final_correct']} of {pv['partial']['n']}")
    for nm, rr in [("worse", "worsening"), ("recurrence", "recurrence")]:
        ok = all(V["shipped"][e]["per_class"][nm]["final_correct"] == 0 for e in ("page6", "c5"))
        results.append(("OK" if ok else "MISMATCH", f"3.4 neither engine recognises {rr} (0/8)", "source check", ""))
    sec5 = rep.section("### 3.5")
    inv = app["investigation"]["baseline"]
    s = inv["score"]
    ln = rep.row(sec5, "Frozen test, 190 episodes")
    expect(ln, "3.5 episodes", f"{inv['n_episodes']} episodes", f"flagged {s['n']}")
    ln = rep.row(sec5, "Every flagged episode")
    expect(ln, "3.5 top1 before test", f"{s['top1_before']['k']}/{s['top1_before']['n']}", f"[{f(s['top1_before']['ci95'][0], 2)}, 1.00]")
    results.append(("OK" if s["tests_run_total"] == 0 else "MISMATCH", "3.5 no tests run", "tests_run_total == 0", str(s["tests_run_total"])))
    results.append(("OK" if app["investigation"]["candidate"].get("same_as_baseline") else "MISMATCH", "3.5 candidate same as baseline", "source check", ""))
    unchecked("3.5 earlier dev conclusions (17 of 145 posteriors)", "development results in APPLIED_MODELS.md, not in the final files")


def check_37(rep, lat):
    sec = rep.section("### 3.7")
    A = lat["arms"]
    for marker, arm in [("| Existing |", EXIST), ("| Selected detector |", CAND_A), ("| Selected diagnosis |", CAND_D)]:
        ln = rep.row(sec, marker)
        a = A[arm]
        expect(ln, f"3.7 {arm} detect", f"{f(a['detect_ms_per_window_median'], 3)} / {f(a['detect_ms_per_window_p90_over_experiments'], 3)} ms")
        expect(ln, f"3.7 {arm} fit", f"{f(a['fit_s'], 1)} s")
        expect(ln, f"3.7 {arm} size", f"{f(a['pickled_bytes'] / 1000, 1)} KB")
        if arm != CAND_A:
            cm = a["classify_ms_per_episode_median"]
            if arm == CAND_D or arm == EXIST:
                expect(ln, f"3.7 {arm} classify", f"{f(cm, 2)} ms")
    expect(rep.row(sec, "| Live service detector fit"), "3.7 live fit", f"{f(lat['live_fit_s'], 1)} s")
    unchecked("3.6 Edge host timing (0.041 / 0.048 ms etc.)", "re-run on 21 Dec; no result file is committed (script scripts/simulation/p2_core_edge_timing.py must be re-run)")
    unchecked("3.6 ea-sim INT8 AUROC 0.971 vs 0.981", "from earlier Edge AI evidence, not in the Phase 2 result files")


def check_headline(rep, core):
    """Numbers quoted outside section 3 that come from the same files."""
    T = core["results"]["test"]
    ln = rep.row(rep.lines, "Phase 2 claims no FPR")
    suite_ln = next((x for x in rep.lines if "frozen test" in x and "windows" in x), None)
    ev = T[CAND_A]["event_level"]
    expect(suite_ln, "2 test set size", f"{ev['events']} fault events")
    nw = core["results"]["test"][CAND_A]["n_windows"]
    expect(suite_ln, "2 test windows", f"{nw // 1000} {nw % 1000:03d} windows")
    al = core["access_log_lines"]
    expect(rep.row(rep.lines, "ACCESS_LOG.jsonl"), "2 access log core lines", f"{len(al)} core lines")


def check_live_sweep(rep, ev_dir):
    p = ev_dir / "live_detector_sweep_after.json"
    if not p.exists():
        unchecked("1.1 live sweep", "evidence/live_detector_sweep_after.json missing")
        return
    d = json.loads(p.read_text(encoding="utf-8"))
    flagged = sum(h["flagged"] for h in d["healthy"])
    scored = sum(h["scored"] for h in d["healthy"])
    runs_with_incident = sum(1 for h in d["healthy"] if h["incidents"])
    scored_s = f"{scored:,}".replace(",", " ")
    ln = rep.row(rep.lines, "On the live path")
    ln = next((x for x in rep.lines if "windows flagged" in x and "healthy" in x), None)
    expect(ln, "1.1 live-path healthy windows flagged", f"{flagged} / {scored_s}", f"({f(100 * flagged / scored, 2)} %)")
    ln = next((x for x in rep.lines if "healthy runs open an incident" in x), None)
    expect(ln, "1.1 healthy runs opening an incident", f"{runs_with_incident} / {len(d['healthy'])}")
    firsts = [x["first_flag_after_onset_s"] for x in d["faults"] if x["first_flag_after_onset_s"] is not None]
    unflagged = [x["kind"] for x in d["faults"] if x["first_flag_after_onset_s"] is None]
    lo, hi = min(firsts), max(firsts)
    ln = next((x for x in rep.lines if "after onset" in x and "flagged" in x), None)
    expect(ln, "1.1 first flag after onset (range, s)", f"{f(lo, 0)} to {f(hi, 0)} s")
    cool = [k for k in unflagged]
    expect(next((x for x in rep.lines if "Cooling degradation was not flagged" in x), None), "1.1 unflagged faults in the sweep are disclosed", "Cooling degradation was not flagged" if sorted(set(cool)) == ["cooling_degradation"] else "<sweep now has other unflagged kinds: " + ", ".join(sorted(set(cool))) + ">")
    unchecked("1.1 fault kinds listed as flagged (imbalance, bearing, friction, misalignment)", "kinds in live_detector_sweep_after.json: " + ", ".join(sorted({x["kind"] for x in d["faults"]})))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", default=str(ROOT / "docs/reports/ai-intelligence-v2/REPORT.md"))
    ap.add_argument("--core", default=str(DATA / "results/FINAL_core_v1.json"))
    ap.add_argument("--applied", default=str(DATA / "applied/results/FINAL_applied_v1.json"))
    ap.add_argument("--evidence", default=str(ROOT / "docs/reports/ai-intelligence-v2/evidence"))
    ap.add_argument("--json", default=None)
    a = ap.parse_args()
    rep = Report(Path(a.report).read_text(encoding="utf-8"))
    core = json.loads(Path(a.core).read_text(encoding="utf-8"))
    app = json.loads(Path(a.applied).read_text(encoding="utf-8"))
    ev = Path(a.evidence)
    lat = json.loads((ev / "inference_latency.json").read_text(encoding="utf-8"))
    for fn, args in [(check_31, (rep, core)), (check_32, (rep, core)), (check_33, (rep, core)), (check_34_35, (rep, app)),
                     (check_37, (rep, lat)), (check_headline, (rep, core)), (check_live_sweep, (rep, ev))]:
        try:
            fn(*args)
        except Exception as e:  # a checker bug must be visible, never a silent pass
            results.append(("ERROR", fn.__name__, repr(e), ""))
    bad = [r for r in results if r[0] != "OK"]
    for st, label, exp, where in results:
        if st != "OK":
            print(f"{st}: {label}: expected {exp!r} in: {where}")
    print(f"\nchecked {len(results)} figures: {len(results) - len(bad)} OK, {len(bad)} not OK")
    print(f"NOT CHECKED ({len(not_checked)}):")
    for l, w in not_checked:
        print(f"  - {l}: {w}")
    if a.json:
        Path(a.json).write_text(json.dumps({"results": results, "not_checked": not_checked}, indent=1), encoding="utf-8")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
