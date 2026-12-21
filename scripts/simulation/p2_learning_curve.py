"""Learning curve of the EXISTING engine-fitted models against training-set size (SIMULATED data only; the validation split of the pilot dataset only).

The pilot dataset (p2_specs.PILOT: 800 diverse experiments, 600 train / 200 val) is the data; nested, class-stratified subsets of its train split of
50, 100, 200, 400 and 600 experiments (three random nestings per size below 600) are fitted with fit_from_dataset (thermal = fit, the code as it is, and
engine, the stable tracker) and scored on the fixed validation split through the harness.

Flattening rule, fixed BEFORE the run: the smallest size n such that, for each headline metric (window F1, event recall, accuracy when confident), the
mean at n is within max(0.02, one standard deviation across the nestings at n) of the mean at 600, and the mean at the next size does not move by more
than 0.02 either. The chosen size is the training-set size of the frozen suite.

    cd backend ; $env:PYTHONUTF8=1 ; python ../scripts/simulation/p2_learning_curve.py --pilot <dataset dir> --out <json>
"""
import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import p2_common as C  # noqa: E402,I001

import numpy as np  # noqa: E402

from torqva.analysis import sim_evaluation as se  # noqa: E402

SIZES = (50, 100, 200, 400, 600)
METRICS = ("window_f1", "event_recall", "accuracy_when_confident")


def head(r: dict) -> dict:
    return {"window_f1": r["window_level"]["f1"], "window_fpr": r["window_level"]["fpr"], "window_recall_scored": r["window_level"]["recall"],
            "event_recall": r["event_level"]["event_recall"], "accuracy_when_confident": r["classification"]["accuracy_when_confident"],
            "events": r["event_level"]["events"], "balanced_accuracy": r["extended"]["classification_extended"]["balanced_accuracy"],
            "macro_f1": r["extended"]["classification_extended"]["macro_f1"], "thermal_fitted": r["fit"].get("thermal_tracker_fitted"),
            "false_alarm_episodes_per_healthy_hour": r["event_level"]["false_alarm_episodes_per_healthy_hour"]}


def nested(train_ids, classes, seed, configs):
    """Nested, class-stratified subsets. Within a class the order cycles through the motor configurations (a random experiment of each configuration in
    turn), so every class sees every motor configuration as soon as it has as many experiments as there are configurations (the coverage floor)."""
    rng = np.random.RandomState(seed)
    by = {}
    for e in train_ids:
        by.setdefault(classes[e], []).append(e)
    perm = {}
    for c in sorted(by):
        groups = {}
        for i in rng.permutation(len(by[c])):
            groups.setdefault(configs.get(by[c][i]), []).append(by[c][i])
        order, keys = [], sorted(groups, key=lambda k: str(k))
        while any(groups.values()):
            for k in rng.permutation(len(keys)):
                if groups[keys[k]]:
                    order.append(groups[keys[k]].pop(0))
        perm[c] = order
    return lambda n: [e for c in perm for e in perm[c][: int(np.ceil(n / len(perm)))]]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pilot", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--repeats", type=int, default=3)
    a = ap.parse_args()
    src = Path(a.pilot)
    train = se.load_split(src, "train")
    out = {"label": "SIMULATION PERFORMANCE - not physical validation", "dataset_id": train.dataset_id, "train_experiments": len(train.ids), "sizes": list(SIZES),
           "runs": []}
    for th in ("fit", "engine"):
        for rep in range(a.repeats):
            pick = nested(train.ids, train.classes, 1000 + rep, {e["experiment_id"]: e.get("motor_config") for e in train.manifest["experiments"]})
            for n in SIZES:
                if n == SIZES[-1] and rep > 0:
                    continue                                     # the full train split is one fit (the nestings coincide)
                ids = pick(n)
                t = time.time()
                r = se.run_candidate(se.ExistingModelsCandidate("engine_fitted", thermal=th, forecast=False), src, score_role="val", fit_ids=ids)
                row = {"thermal": th, "repeat": rep, "n_train_requested": n, "n_train": len(ids), **head(r)}
                out["runs"].append(row)
                print(th, rep, n, len(ids), {k: (round(v, 3) if isinstance(v, float) else v) for k, v in row.items() if k in METRICS}, round(time.time() - t), "s", flush=True)
        Path(a.out).write_text(json.dumps(out, indent=1), encoding="utf-8")
    # summary + the pre-registered rule
    summ = {}
    for th in ("fit", "engine"):
        rows = [x for x in out["runs"] if x["thermal"] == th]
        full = [x for x in rows if x["n_train_requested"] == SIZES[-1]]
        per = {}
        for n in SIZES:
            rs = [x for x in rows if x["n_train_requested"] == n] if n != SIZES[-1] else full
            per[n] = {m: {"mean": float(np.nanmean([x[m] for x in rs if x[m] is not None])) if any(x[m] is not None for x in rs) else None,
                          "sd": float(np.nanstd([x[m] for x in rs if x[m] is not None])) if len([x for x in rs if x[m] is not None]) > 1 else 0.0, "n_fits": len(rs)}
                      for m in METRICS + ("window_fpr", "balanced_accuracy", "macro_f1")}
        chosen = None
        for i, n in enumerate(SIZES[:-1]):
            ok = all(per[n][m]["mean"] is not None and per[SIZES[-1]][m]["mean"] is not None
                     and abs(per[n][m]["mean"] - per[SIZES[-1]][m]["mean"]) <= max(0.02, per[n][m]["sd"]) for m in METRICS)
            nxt = SIZES[i + 1]
            ok2 = all(per[n][m]["mean"] is not None and per[nxt][m]["mean"] is not None and abs(per[nxt][m]["mean"] - per[n][m]["mean"]) <= 0.02 for m in METRICS)
            if ok and ok2:
                chosen = n
                break
        summ[th] = {"per_size": per, "chosen_size_by_rule": chosen, "rule_returned_none": chosen is None}
    out["summary"] = summ
    cands = [s_["chosen_size_by_rule"] for s_ in summ.values()]
    out["chosen_size"] = max(c for c in cands if c is not None) if any(c is not None for c in cands) else SIZES[-1]       # fallback: the largest size measured
    out["chosen_size_note"] = ("the larger of the two thermal arms' sizes; if the rule returned None for both, the largest size measured (a lower bound: the curve did not "
                               "flatten within the pilot). The existing per-bin Gaussians probably saturate early, so this is a lower bound for a learned model; the train role can be "
                               "extended later without touching test or ood.")
    Path(a.out).write_text(json.dumps(out, indent=1), encoding="utf-8")
    print(json.dumps({th: s["chosen_size_by_rule"] for th, s in summ.items()}), "chosen", out["chosen_size"])


if __name__ == "__main__":
    main()
