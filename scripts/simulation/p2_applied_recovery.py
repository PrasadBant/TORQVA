"""Recovery benchmark: C5 (analysis/recovery.py) and Page 6 (intelligence/recovery.py) scored on the SAME bench_12v episodes. SIMULATION PERFORMANCE.

The real SimulationService + DiagnosticsService run the scenario (stores in a temp directory). The intervention is recorded at T_A = 150 s of simulated time.
The truth class is fixed by how the scenario is constructed (written in the manifest before any engine runs) and is read only in `score`.

usage: python p2_applied_recovery.py make-manifest --role dev --n-seeds 3
       python p2_applied_recovery.py run --role dev [--limit N] --out recovery_dev.json
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

import p2_applied_common as C

# Housing temperature has a start-up transient (about +3 C/min at 150 s, overshoot at ~300 s, settled after ~600 s on bench_12v, measured), which Page 6 reads as
# deterioration. Version 2 of the episode set therefore starts the fault at F0 and intervenes at T_A, after the transient.
REASONS = []
_SVC = None
VARIANT = "shipped"                                  # Page 6 criteria variant: shipped | v2
F0, T_A, DUR, CHECK_EVERY = 320, 520, 800, 10
SET = "recovery2"
FAMILIES = [("excess_friction", 0.7), ("rotor_imbalance", 0.7), ("mechanical_looseness", 0.7), ("supply_fluctuation", 0.7)]
CLASSES = ["full", "none", "partial", "worse", "recurrence", "trap_stopped", "trap_ina_dropout", "trap_not_executed"]
TRUTH = {"full": "SUCCESS", "none": "FAILED", "partial": "PARTIAL", "worse": "WORSE", "recurrence": "WORSE",
         "trap_stopped": "ABSTAIN", "trap_ina_dropout": "ABSTAIN", "trap_not_executed": "ABSTAIN"}
P6_CLASS = {"RECOVERED": "SUCCESS", "IMPROVED": "SUCCESS", "PARTIAL_RECOVERY": "PARTIAL", "EARLY_IMPROVEMENT": "PARTIAL", "MONITORING": "PARTIAL", "NOT_RECOVERED": "FAILED",
            "DETERIORATED": "WORSE", "RECURRING": "WORSE", "INCONCLUSIVE": "ABSTAIN", "NOT_COMPARABLE": "ABSTAIN", "MONITORING_INTERRUPTED": "ABSTAIN",
            "WAITING_FOR_POST_EVIDENCE": "ABSTAIN", "WAITING_FOR_INTERVENTION": "ABSTAIN", "INSUFFICIENT_EVIDENCE": "ABSTAIN"}
C5_CLASS = {"RECOVERED": "SUCCESS", "UNRESOLVED": "FAILED", "HUMAN_INSPECTION_REQUIRED": "FAILED", "INCONCLUSIVE": "ABSTAIN"}


def scenario(kls: str, fam: str, sev: float, other: str, seed: int) -> dict:
    A = {"kind": fam, "severity": sev, "start_s": F0, "ramp_s": 10}
    stages = [{"at_s": 0, "command": "SET_SPEED", "rpm": 1500}]
    faults = []
    if kls == "full":
        faults = [{**A, "duration_s": T_A - F0}]
    elif kls in ("none", "trap_stopped", "trap_ina_dropout", "trap_not_executed"):
        faults = [A]
    elif kls == "partial":
        faults = [{**A, "duration_s": T_A - F0}, {"kind": other, "severity": 0.4, "start_s": F0, "ramp_s": 10}]
    elif kls == "worse":
        faults = [A, {"kind": other, "severity": 0.7, "start_s": T_A + 15, "ramp_s": 5}]
    elif kls == "recurrence":
        faults = [{**A, "duration_s": T_A - F0}, {"kind": fam, "severity": sev, "start_s": T_A + 110, "ramp_s": 10}]
    if kls == "trap_stopped":
        stages.append({"at_s": T_A + 5, "command": "STOP"})
    if kls == "trap_ina_dropout":
        faults.append({"kind": "sensor_dropout", "severity": 1.0, "start_s": T_A + 5, "sensor": "ina219"})
    return {"schema": "torqva.sim.scenario/1", "id": f"rec_{kls}_{fam}_{seed}", "name": "applied recovery", "engine": "bench_12v", "seed": seed, "duration_s": DUR,
            "initial": {}, "stages": stages, "faults": faults, "comms": {"latency_s": 0.0, "loss_rate": 0.0}}


def make_manifest(role: str, n_seeds: int) -> dict:
    seed0 = C.DEV_SEED0 + 7000 if role == "dev" else C.TEST_SEED0 + 7000
    eps, k = [], 0
    for fi, (fam, sev) in enumerate(FAMILIES):
        other = FAMILIES[(fi + 1) % len(FAMILIES)][0]
        for kls in CLASSES:
            for s in range(n_seeds):
                seed = seed0 + k
                eps.append({"id": f"rec_{role}_{k:04d}", "seed": seed, "class": kls, "truth": TRUTH[kls], "family": fam,
                            "executed": kls != "trap_not_executed", "scenario": scenario(kls, fam, sev, other, seed)}); k += 1
    return {"schema": "torqva.p2.applied.recovery/2", "role": role, "engine": "bench_12v", "t_intervention_s": T_A, "duration_s": DUR, "n_episodes": len(eps), "episodes": eps}


def run_episode(ep, tmp: Path):
    """Phase 2: engines see telemetry and the intervention record only. `ep['truth']`/`['class']` are not passed in."""
    from torqva.service import SimulationService
    from torqva.intelligence.diagnostics import DiagnosticsService
    from torqva.intelligence.incidents import IncidentRegistry
    from torqva.intelligence.bench_harness import _isolated_env
    from torqva.analysis.recovery import assess
    from torqva.incident_pipeline.dispatch import CommandRecord
    from torqva.models.schemas import ActionType, CommandStatus
    tmp.mkdir(parents=True, exist_ok=True)
    os.environ["TORQVA_DEVICE_KEYS_FILE"] = str(tmp / "keys.json"); os.environ["TORQVA_DEVICE_CONFIG_FILE"] = str(tmp / "devcfg.json")
    os.environ["TORQVA_AUTOCONNECT"] = "0"
    global _SVC
    if _SVC is None:                                                  # one service for all episodes: its bench detector fit (about 20 s) is cached per supply
        _SVC = SimulationService(store=str(tmp / "s.db"))
    svc = _SVC
    svc.load_scenario(ep["scenario"], hardware_like_approval=True)   # no autonomous speed reduction: the operating point stays as the scenario sets it
    wall = lambda: float(svc.orch.now) if svc.orch is not None else 0.0
    with _isolated_env(tmp):
        diag = DiagnosticsService(svc, IncidentRegistry(tmp / "inc.json", wall=wall), wall=wall, sessions_dir=tmp / "sessions")
    diag.recovery.criteria_variant = VARIANT
    iv_id = None
    p6, c5, t_series = [], [], []
    cmd = None
    while svc.orch.now < DUR - 1:
        svc.step(1)
        now = float(svc.orch.now)
        if iv_id is None and now >= T_A:
            r = diag.recommendation.record_intervention("SIMULATION", "bench", category="mechanical_inspection", action_description="scripted corrective action",
                                                        actual_intervention_at=now, execution_state=("EXECUTED" if ep["executed"] else "FAILED"))
            iv_id = r["intervention"]["intervention_id"]
            cmd = CommandRecord(1, ActionType.REDUCE_SPEED, "SET_SPEED", {}, None, "SIMULATION", now, 5000,
                                status=(CommandStatus.COMPLETED if ep["executed"] else CommandStatus.REJECTED), acked_at=now)
        if iv_id is not None and int(now - T_A) % CHECK_EVERY == 0 and now > T_A:
            with svc.lock:
                buf = list(svc.orch.buf)
                a = assess(cmd, [w for w in buf if w.t >= cmd.acked_at], copy.deepcopy(svc.orch.det), copy.deepcopy(svc.orch.tt), now)
            try:
                ov = diag.recovery.evaluate("SIMULATION", intervention_id=iv_id, force=True)["overall"]["verdict"]
            except Exception as e:                                       # noqa: BLE001 - a failing engine is a recorded result
                ov = f"ERROR:{type(e).__name__}"
            t_series.append(now); p6.append(ov); c5.append(a.outcome.value); REASONS.append(list(a.reasons) if hasattr(a, "reasons") else str(a))
    return {"id": ep["id"], "t": t_series, "p6": p6, "c5": c5}


def first_stable(series, ts, cls_map, min_run=3):
    """Time (after T_A) of the first verdict class that then holds for min_run consecutive checks; None if the series never settles on a decisive class."""
    cl = [cls_map.get(v, "ERROR") for v in series]
    for i in range(len(cl) - min_run + 1):
        if cl[i] != "ABSTAIN" and all(c == cl[i] for c in cl[i:i + min_run]):
            return cl[i], ts[i] - T_A
    return None, None


def score(man, res):
    from torqva.analysis.sim_evaluation import wilson
    byid = {e["id"]: e for e in man["episodes"]}
    out = {"n_episodes": len(res), "classes": ["SUCCESS", "PARTIAL", "FAILED", "WORSE", "ABSTAIN"]}

    def prop(k, n):
        return {"k": int(k), "n": int(n), "value": (k / n if n else None), "ci95": wilson(int(k), int(n))}
    for name, key, cmap in (("page6", "p6", P6_CLASS), ("c5", "c5", C5_CLASS)):
        conf = {t: {c: 0 for c in out["classes"]} for t in out["classes"]}
        false_rec = missed = prem = wrong_conf_trap = n_notsucc = n_succ = n_trap = flips_tot = 0
        ttv, rec_det = [], []
        final_ok = 0
        for r in res:
            e = byid[r["id"]]; tr = e["truth"]
            cl = [cmap.get(v, "ERROR") for v in r[key]]
            final = cl[-1] if cl else "ABSTAIN"
            if final == "ERROR":
                final = "ABSTAIN"
            conf[tr][final] += 1
            final_ok += final == tr
            if tr != "SUCCESS":
                n_notsucc += 1; false_rec += final == "SUCCESS"
            else:
                n_succ += 1; missed += final != "SUCCESS"
            if tr == "ABSTAIN":
                n_trap += 1; wrong_conf_trap += final != "ABSTAIN"
            # premature: a SUCCESS class verdict at any check where the episode truth is not SUCCESS, counted per episode
            prem += (tr != "SUCCESS") and any(c == "SUCCESS" for c in cl)
            flips_tot += sum(1 for a, b in zip(cl, cl[1:]) if a != b)
            c_, t_ = first_stable(r[key], r["t"], cmap)
            if c_ == tr and t_ is not None:
                ttv.append(t_)
            if e["class"] == "recurrence":
                rec_det.append(any(c == "WORSE" for c in cl[-8:]))
        n = len(res)
        out[name] = {"final_accuracy": prop(final_ok, n), "false_recovery": prop(false_rec, n_notsucc), "missed_recovery": prop(missed, n_succ),
                     "premature_success_any_check": prop(prem, n_notsucc), "wrong_confident_on_trap": prop(wrong_conf_trap, n_trap),
                     "recurrence_called_worse_in_last_checks": prop(sum(rec_det), len(rec_det)), "mean_verdict_flips_per_episode": flips_tot / max(n, 1),
                     "time_to_correct_stable_verdict_s": {"n": len(ttv), "median": float(np.median(ttv)) if ttv else None, "p90": float(np.percentile(ttv, 90)) if ttv else None},
                     "confusion_rows_truth_cols_final": conf}
        per = {}
        for e in man["episodes"]:
            pass
        for kls in CLASSES:
            sub = [r for r in res if byid[r["id"]]["class"] == kls]
            if sub:
                cl = [(cmap.get(r[key][-1], "ABSTAIN") if r[key] else "ABSTAIN") for r in sub]
                per[kls] = {"n": len(sub), "final_correct": sum(c == TRUTH[kls] for c in cl), "finals": {c: cl.count(c) for c in set(cl)}}
        out[name]["per_class"] = per
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["make-manifest", "run"]); ap.add_argument("--role", default="dev"); ap.add_argument("--n-seeds", type=int, default=3)
    ap.add_argument("--limit", type=int, default=0); ap.add_argument("--stride", type=int, default=1); ap.add_argument("--out", default="recovery_dev.json"); ap.add_argument("--variant", default="shipped")
    a = ap.parse_args()
    d = C.ROOT / SET / a.role
    if a.cmd == "make-manifest":
        man = make_manifest(a.role, a.n_seeds); print(C.write_manifest(d, "manifest", man, guarded=(a.role != "dev")), man["n_episodes"]); return
    if a.role != "dev":
        raise SystemExit("frozen-test episodes are opened only in the final run; this script refuses them")
    global VARIANT
    VARIANT = a.variant
    man = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
    eps = man["episodes"][::a.stride]
    eps = eps[: a.limit] if a.limit else eps
    res, t0 = [], time.time()
    for i, ep in enumerate(eps):
        res.append(run_episode(ep, Path(tempfile.mkdtemp(prefix="p2rec-"))))
        print(i + 1, round(time.time() - t0, 1), flush=True)
    out = {"label": "SIMULATION PERFORMANCE - not physical validation", "manifest_sha256": (d / "manifest.sha256").read_text().split()[0], "wall_s": round(time.time() - t0, 1),
           "score": score({"episodes": eps}, res), "per_episode": res}
    (C.ROOT / "results").mkdir(parents=True, exist_ok=True)
    (C.ROOT / "results" / a.out).write_text(json.dumps(out, indent=1, default=float), encoding="utf-8")
    print(json.dumps(out["score"], indent=1, default=float)[:2500])


if __name__ == "__main__":
    main()
