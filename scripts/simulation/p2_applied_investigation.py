"""Investigation benchmark (information-gain test selection) on bench_12v episodes. SIMULATION PERFORMANCE, not physical validation.

Layer measured: the simulation incident loop's diagnostic stack (C1 detector -> C3 hypothesis posterior -> C4 test choice by expected information gain),
exactly as `analysis/workbench.run_adaptive` uses it. The Page 5 workspace wraps this layer in SIMULATION (intelligence/investigation.py).
Phases: (1) frozen episode manifest written + hashed; (2) engines see telemetry-derived objects only; (3) labels are read ONLY in `score`.

usage: python p2_applied_investigation.py make-manifest --role dev --n-seeds 5
       python p2_applied_investigation.py run --role dev --out results_investigation_dev.json [--policies info_gain,fixed,random,none]
"""
from __future__ import annotations

import argparse
import copy
import json
import math
import time
from pathlib import Path

import numpy as np

import p2_applied_common as C

HYPS_ORDER = ["overload", "imbalance", "looseness", "cooling_failure", "supply_voltage", "sensor_fault"]
SEVS = (0.4, 0.7, 0.9)
SPEEDS = (1200.0, 1750.0)
WARM_S, FLAG_CAP_S, MIN_EVID, POST_W, BUDGET = 60, 120, 8, 15, 3
P_CONF, MARGIN_CONF, MIN_GAIN = 0.70, 0.30, 0.15
TESTS = ("T1", "T3", "T4")


def make_manifest(role: str, n_seeds: int) -> dict:
    seed0 = C.DEV_SEED0 if role == "dev" else C.TEST_SEED0
    eps, k = [], 0
    for h in HYPS_ORDER:
        for sev in SEVS:
            for sp in SPEEDS:
                for s in range(n_seeds):
                    eps.append({"id": f"inv_{role}_{k:04d}", "seed": seed0 + k, "fault": h, "severity": sev, "setpoint": sp}); k += 1
    for sp in SPEEDS:                                    # healthy episodes (no fault; a speed step is the 'operating change')
        for s in range(max(2, n_seeds)):
            eps.append({"id": f"inv_{role}_{k:04d}", "seed": seed0 + k, "fault": None, "severity": 0.0, "setpoint": sp}); k += 1
    return {"schema": "torqva.p2.applied.investigation/1", "role": role, "engine": "bench_12v", "n_episodes": len(eps), "episodes": eps,
            "params": {"warm_s": WARM_S, "flag_cap_s": FLAG_CAP_S, "min_evidence": MIN_EVID, "posterior_windows": POST_W, "budget": BUDGET}}


def entropy(p) -> float:
    p = np.array([x for x in p if x > 0]); return float(-(p * np.log(p)).sum())


def label(post) -> str:
    return post.label(P_CONF, MARGIN_CONF)


def run_episode(ep, det, tt, hm, dm, policies, rng_seed):
    """Phase 2: build the engine-visible state from telemetry only. Returns (state, truth) where truth is kept aside for `score`."""
    from torqva.simulation import experiments as ex
    from torqva.models.schemas import Hypothesis
    from torqva.analysis.diagnostics import run_test_on_sim
    sim = C.scenario_engine(ep["seed"])
    sim.set_setpoint(ep["setpoint"])
    det, tt = copy.deepcopy(det), copy.deepcopy(tt)
    ws = sim.run(WARM_S)
    tt.reset(ws[0].housing)
    for w in ws:
        tt.update(w)
    if ep["fault"]:
        sim.inject(Hypothesis(ep["fault"]), ep["severity"])
    zs, t_flag = [], None
    for i in range(FLAG_CAP_S):
        w = sim.run(1)[0]
        tt.update(w)
        sc = det.score(w)
        if sc.z is not None and sc.anomalous:
            zs.append(sc.z)
        if len(zs) >= MIN_EVID:
            t_flag = i + 1
            break
    out = {"id": ep["id"], "flagged": t_flag is not None, "t_flag_s": t_flag, "policies": {}}
    if t_flag is None:
        return out
    post0 = hm.posterior(zs[-POST_W:])
    out["post0"] = {"probs": {h.value: p for h, p in post0.probs.items()}, "label": label(post0), "entropy": entropy(post0.probs.values()), "ood": bool(post0.ood)}
    base_sim, base_tt = sim, tt
    for pol in policies:
        rng = np.random.RandomState(rng_seed + ep["seed"])
        post, done, steps = post0, [], []
        for k in range(BUDGET):
            lbl = label(post)
            if pol == "gain_nomin" and k >= 2:
                break                                                # variant: at most two tests, chosen by expected gain, ignoring the gate's confidence and minimum-gain rules
            if pol not in ("none", "gain_nomin") and lbl == "confident" and not (post.top.value in ("looseness", "sensor_fault") and not done):
                break                                                # sufficient evidence (the gate's confidence rule)
            allowed = [t for t in TESTS if t not in done]
            if not allowed or pol == "none":
                break
            exp = None
            if pol in ("info_gain", "gain_nomin"):
                bt = dm.best_test(post, allowed)
                test = bt[0]; exp = bt[1]
                if pol == "info_gain" and exp < MIN_GAIN:
                    steps.append({"stopped": "below_min_gain", "expected_gain": exp}); break
            elif pol == "fixed":
                test = allowed[0]
            else:
                test = allowed[int(rng.randint(len(allowed)))]
            if exp is None:
                exp = float(dm.expected_info_gain(post, test))
            s2 = copy.deepcopy(base_sim); t2 = copy.deepcopy(base_tt)          # each test runs on its own copy of the plant at the flag time
            obs, _ = run_test_on_sim(s2, test, t2)
            h0 = entropy(post.probs.values())
            post = dm.update(post, test, obs)
            done.append(test)
            steps.append({"test": test, "expected_gain": exp, "realised_gain": h0 - entropy(post.probs.values()),
                          "probs": {h.value: p for h, p in post.probs.items()}, "label": label(post), "ood": bool(post.ood)})
        out["policies"][pol] = {"steps": steps, "final_probs": {h.value: p for h, p in post.probs.items()}, "final_label": label(post), "tests_run": len(done)}
    return out


def score(man, results):
    """Phase 3: the ONLY place the fault labels are used."""
    truth = {e["id"]: e["fault"] for e in man["episodes"]}
    from torqva.analysis.sim_evaluation import wilson
    def prop(k, n):
        return {"k": int(k), "n": int(n), "value": (k / n if n else None), "ci95": wilson(int(k), int(n))}
    fa = [r for r in results if truth[r["id"]]]
    healthy = [r for r in results if not truth[r["id"]]]
    out = {"n_fault_episodes": len(fa), "n_healthy_episodes": len(healthy),
           "c1_flagged_fault": prop(sum(r["flagged"] for r in fa), len(fa)),
           "c1_flagged_healthy_false_trigger": prop(sum(r["flagged"] for r in healthy), len(healthy))}
    fl = [r for r in fa if r["flagged"]]
    for pol in sorted({p for r in fl for p in r["policies"]}):
        n = len(fl)
        ent0 = [-sum(p * math.log(p) for p in r["post0"]["probs"].values() if p > 0) for r in fl]
        lg0 = [-math.log(max(r["post0"]["probs"][truth[r["id"]]], 1e-9)) for r in fl]
        lgf = [-math.log(max(r["policies"][pol]["final_probs"][truth[r["id"]]], 1e-9)) for r in fl]
        entf = [-sum(p * math.log(p) for p in r["policies"][pol]["final_probs"].values() if p > 0) for r in fl]
        top1_0 = sum(max(r["post0"]["probs"], key=r["post0"]["probs"].get) == truth[r["id"]] for r in fl)
        top1_f = sum(max(r["policies"][pol]["final_probs"], key=r["policies"][pol]["final_probs"].get) == truth[r["id"]] for r in fl)
        conf_wrong0 = sum(r["post0"]["label"] == "confident" and max(r["post0"]["probs"], key=r["post0"]["probs"].get) != truth[r["id"]] for r in fl)
        conf_wrongf = sum(r["policies"][pol]["final_label"] == "confident" and max(r["policies"][pol]["final_probs"], key=r["policies"][pol]["final_probs"].get) != truth[r["id"]] for r in fl)
        # unnecessary investigation: tests run although the pre-test posterior was already confident and correct (only possible for the looseness/sensor rule) or already correct top-1
        unnec = sum(r["policies"][pol]["tests_run"] > 0 and r["post0"]["label"] == "confident" and max(r["post0"]["probs"], key=r["post0"]["probs"].get) == truth[r["id"]] for r in fl)
        steps = [s for r in fl for s in r["policies"][pol]["steps"] if "realised_gain" in s]
        exp_g = np.array([s["expected_gain"] for s in steps]); real_g = np.array([s["realised_gain"] for s in steps])
        corr = float(np.corrcoef(exp_g, real_g)[0, 1]) if len(steps) > 3 and exp_g.std() > 0 and real_g.std() > 0 else None
        out[pol] = {"n": n, "top1_before": prop(top1_0, n), "top1_after": prop(top1_f, n),
                    "mean_entropy_before_nats": float(np.mean(ent0)), "mean_entropy_after_nats": float(np.mean(entf)),
                    "mean_logscore_true_before": float(np.mean(lg0)), "mean_logscore_true_after": float(np.mean(lgf)),
                    "false_confident_before": prop(conf_wrong0, n), "false_confident_after": prop(conf_wrongf, n),
                    "tests_run_total": int(sum(r["policies"][pol]["tests_run"] for r in fl)), "mean_tests": float(np.mean([r["policies"][pol]["tests_run"] for r in fl])),
                    "mean_expected_gain": float(exp_g.mean()) if len(steps) else None, "mean_realised_gain": float(real_g.mean()) if len(steps) else None,
                    "expected_vs_realised_pearson": corr, "n_test_steps": len(steps),
                    "unnecessary_investigations": prop(unnec, n),
                    "tests_by_name": {t: sum(1 for r in fl for s in r["policies"][pol]["steps"] if s.get("test") == t) for t in TESTS}}
        per = {}
        for h in HYPS_ORDER:
            sub = [r for r in fl if truth[r["id"]] == h]
            if sub:
                per[h] = {"n": len(sub), "top1_after": sum(max(r["policies"][pol]["final_probs"], key=r["policies"][pol]["final_probs"].get) == h for r in sub),
                          "entropy_drop_mean": float(np.mean([(-sum(p * math.log(p) for p in r["post0"]["probs"].values() if p > 0)) - (-sum(p * math.log(p) for p in r["policies"][pol]["final_probs"].values() if p > 0)) for r in sub]))}
        out[pol]["per_fault"] = per
    out["per_fault_flag_rate"] = {h: {"flagged": sum(r["flagged"] for r in fa if truth[r["id"]] == h), "n": sum(1 for r in fa if truth[r["id"]] == h)} for h in HYPS_ORDER}
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["make-manifest", "run"])
    ap.add_argument("--role", default="dev"); ap.add_argument("--n-seeds", type=int, default=3)
    ap.add_argument("--policies", default="info_gain,fixed,random,none"); ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--out", default="results_investigation_dev.json"); ap.add_argument("--dm", default="shipped")
    a = ap.parse_args()
    d = C.ROOT / "investigation" / a.role
    if a.cmd == "make-manifest":
        man = make_manifest(a.role, a.n_seeds)
        print(C.write_manifest(d, "manifest", man, guarded=(a.role != "dev")), man["n_episodes"]); return
    if a.role != "dev":
        raise SystemExit("frozen-test episodes are opened only in the final run through the harness access log; this script refuses them")
    man = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
    det, tt, hm, _dm, info = C.models(); dm = C.dm_variant(a.dm); info = {**info, 'dm_variant': a.dm, 'dm_fitted_on': getattr(dm, 'fitted_on', 'compat_24v'), 'ood_sticky': getattr(dm, 'ood_sticky', False)}
    eps = man["episodes"][: a.limit] if a.limit else man["episodes"]
    pols = a.policies.split(",")
    res, t0 = [], time.time()
    for i, ep in enumerate(eps):
        res.append(run_episode(ep, det, tt, hm, dm, pols, 7))
        if (i + 1) % 20 == 0:
            print(i + 1, round(time.time() - t0, 1), flush=True)
    out = {"label": "SIMULATION PERFORMANCE - not physical validation", "manifest_sha256": (d / "manifest.sha256").read_text().split()[0],
           "model_info": info, "wall_s": round(time.time() - t0, 1), "score": score({"episodes": eps}, res), "per_episode": res}
    (C.ROOT / "results").mkdir(parents=True, exist_ok=True)
    (C.ROOT / "results" / a.out).write_text(json.dumps(out, indent=1, default=float), encoding="utf-8")
    print(json.dumps(out["score"], indent=1, default=float)[:3000])


if __name__ == "__main__":
    main()
