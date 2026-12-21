"""Why is the existing models' healthy FPR about 0.0006 on benchmark suite v1 against 0.08 to 0.21 on Baseline 2 and 0.175 on RC_300 (SIMULATED data only)?

One-factor-at-a-time reverts. The base arm S is the suite's in-distribution spec (p2_specs.DIVERSE) at a small n on a fresh seed. Each revert arm changes ONE
factor of S back to its Baseline 2 value (the Baseline 2 spec is LEGACY_LIKE); B2L is the Baseline 2 spec on the same machinery, size and seed. S and B2L are
replicated on a second seed to show seed-to-seed spread. Every arm: 140 train / 70 val experiments of 300 s, split by experiment. The existing engine-fitted
models (thermal = fit, the code as it is, and thermal = engine) are fitted on the arm's train split and scored on its val split (and, in-sample, on train)
through the harness, with the one FPR definition (fpr_all_healthy) and a cluster-bootstrap interval over experiments. Test and OOD data are never touched.

    cd backend ; $env:PYTHONUTF8=1 ; python ../scripts/simulation/p2_fpr_decomp.py --work <dir> --out <json>
"""
import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import p2_common as C  # noqa: E402,I001
import p2_generate as G  # noqa: E402
import p2_specs as S  # noqa: E402

from torqva.analysis import sim_evaluation as se  # noqa: E402

N, SPLIT = 210, [0.6667, 0.3333, 0.0]


def base(seed: int) -> dict:
    return {**S.DIVERSE, "n_experiments": N, "base_seed": seed, "config_seed": seed, "split_fractions": SPLIT, "extra_features": False}


def revert(spec: dict, *drop, **put) -> dict:
    d = {k: v for k, v in spec.items() if k not in drop}
    d.update(put)
    return d


def arms() -> dict:
    s1, s2 = base(51001), base(51002)
    a = {"S": s1, "S_seed2": s2,
         "R_noise": revert(s1, noise_profiles={"nominal": 1.0, "noisy": 2.0}),
         "R_config": revert(s1, "engine_param_ranges", "n_motor_configs", "config_seed"),
         "R_stratify": revert(s1, stratify_conditions=False),
         "R_onset": revert(s1, "onset_range"),
         "R_profiles": revert(s1, "operating_profiles"),
         "R_ops": revert(s1, speed_range=[600.0, 2000.0], ambient_range=[20.0, 25.0], severity_range=[0.3, 0.9]),
         "R_faultmix": revert(s1, "intermittent_fraction", "simultaneous_fraction", "progressive_fraction", "disturbance_fraction", recovery_fraction=0.4),
         "B2L": {**S.LEGACY_LIKE, "n_experiments": N, "base_seed": 51001, "split_fractions": SPLIT},
         "B2L_seed2": {**S.LEGACY_LIKE, "n_experiments": N, "base_seed": 51002, "split_fractions": SPLIT}}
    # the size contrast: the Baseline 2 spec at the suite's scale (400 train / 200 val experiments) and the suite spec's own seed-matched twin is the suite itself
    a["B2L_big"] = {**S.LEGACY_LIKE, "n_experiments": 600, "base_seed": 51003, "split_fractions": SPLIT, "fault_classes": list(S.TRAIN_CLASSES)}
    a["B2L_big2"] = {**a["B2L_big"], "base_seed": 51004}
    for k in ("R_noise", "R_config", "R_stratify", "R_onset", "R_profiles", "R_ops", "R_faultmix"):
        a[k]["fault_classes"] = list(S.TRAIN_CLASSES)
    a["B2L"]["fault_classes"] = a["B2L_seed2"]["fault_classes"] = list(S.TRAIN_CLASSES)
    return a


def arms_large() -> dict:
    """The same reverts at a training size where the suite spec's FPR has collapsed (the learning curve: 240 train experiments, 60 val)."""
    n, split, seed = 300, [0.8, 0.2, 0.0], 51005
    s1 = {**base(seed), "n_experiments": n, "split_fractions": split}
    a = {"L_S": s1,
         "L_noise": revert(s1, noise_profiles={"nominal": 1.0, "noisy": 2.0}),
         "L_config": revert(s1, "engine_param_ranges", "n_motor_configs", "config_seed"),
         "L_stratify": revert(s1, stratify_conditions=False),
         "L_onset": revert(s1, "onset_range"),
         "L_profiles": revert(s1, "operating_profiles"),
         "L_ops": revert(s1, speed_range=[600.0, 2000.0], ambient_range=[20.0, 25.0], severity_range=[0.3, 0.9]),
         "L_faultmix": revert(s1, "intermittent_fraction", "simultaneous_fraction", "progressive_fraction", "disturbance_fraction", recovery_fraction=0.4),
         "L_B2": {**S.LEGACY_LIKE, "n_experiments": n, "base_seed": seed, "split_fractions": split}}
    for v in a.values():
        v["fault_classes"] = list(S.TRAIN_CLASSES)
    return a


def head(r: dict) -> dict:
    f = r["fpr_definitions"]
    b = r["bootstrap"]
    return {"fpr_all_healthy": f["fpr_all_healthy"], "fpr_scored_healthy": f["fpr_scored_healthy"], "fpr_steady": f["fpr_steady"], "fpr_healthy_transient": f["fpr_healthy_transient"],
            "fpr_by_elapsed_time": {k: v["value"] for k, v in f["fpr_by_elapsed_time"].items()}, "bootstrap": {k: b[k] for k in ("fpr_all_healthy", "event_recall_all_events", "window_recall_scored")},
            "events": r["extended"]["events"]["n"], "not_assessable": r["extended"]["events"]["not_assessable"],
            "fpr_by_noise": {k: v["fpr"]["value"] for k, v in r["extended"]["breakdowns"].items() if k.startswith("noise=")},
            "per_experiment_healthy": f["per_experiment_healthy"], "fit": {k: r["fit"].get(k) for k in ("healthy_sequences", "healthy_windows", "thermal_tracker_fitted", "detector_bins", "thermal_a", "thermal_b")}}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--large", action="store_true", help="the n = 300 arms (240 train / 60 val)")
    a = ap.parse_args()
    work, out = Path(a.work), Path(a.out)
    res = json.loads(out.read_text(encoding="utf-8")) if out.exists() else {"label": "SIMULATION PERFORMANCE - not physical validation", "arms": {}}
    for name, spec in (arms_large() if a.large else arms()).items():
        if a.only and name not in a.only:
            continue
        G.gen(name, spec, work / name)
        d = next((work / name).glob("simds_*"))
        res["arms"][name] = {"spec": spec, "dataset": d.name}
        for th in ("fit", "engine"):
            for role in ("val", "train"):
                t = time.time()
                r = se.run_candidate(se.ExistingModelsCandidate("engine_fitted", thermal=th, forecast=False), d, score_role=role)
                res["arms"][name][f"{th}|{role}"] = head(r)
                h = res["arms"][name][f"{th}|{role}"]
                print(name, th, role, "fpr_all", round(h["fpr_all_healthy"]["value"], 4), [round(x, 4) for x in h["bootstrap"]["fpr_all_healthy"]["ci95"]],
                      "ER", round(h["bootstrap"]["event_recall_all_events"]["value"], 3), round(time.time() - t), "s", flush=True)
        out.write_text(json.dumps(res, indent=1, default=str), encoding="utf-8")


if __name__ == "__main__":
    main()
