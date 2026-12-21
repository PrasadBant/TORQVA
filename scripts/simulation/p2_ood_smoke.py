"""OOD code-path smoke test (SIMULATED data only). Runs every arm of the final run on THROWAWAY datasets built from the same spec builders as the `ood_faults` and
`ood` roles, with fresh seeds (61001, 61002) outside every recorded seed range and WITHOUT a ROLE_GUARDED.json, so the code path of the one guarded access is
exercised before it is spent. The guarded roles themselves are never opened: the mini suite manifest written here maps two unguarded role names to the smoke
datasets and keeps the real train / val / cal roles (unguarded) for fitting.

Checks: no exception; events with two or more hypotheses are scored (event recall) and the diagnosis abstains / says unknown on them; invalid windows give
None flags (never False) in every candidate; per-config and per-range breakdowns are populated; the completeness check of the final run passes.

    cd backend ; $env:PYTHONUTF8=1 ; python ../scripts/simulation/p2_ood_smoke.py --suite <suite dir>/suite_manifest.json --work <smoke dir> --out <json>
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import p2_common as C  # noqa: E402,I001
import p2_final_run as FR  # noqa: E402
import p2_generate as G  # noqa: E402
import p2_specs as S  # noqa: E402

from torqva.analysis import sim_evaluation as se  # noqa: E402

N = 30
SMOKE = {"smoke_faults": ("ood_faults", 61001), "smoke_ood": ("ood", 61002)}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--suite", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--n", type=int, default=N)
    a = ap.parse_args()
    suite_path = Path(a.suite).resolve()
    suite = json.loads(suite_path.read_text(encoding="utf-8"))
    work = Path(a.work)
    specs = S.suite_specs(400)
    mini = {**suite, "suite_id": suite["suite_id"] + "-smoke", "roles": {r: {**suite["roles"][r], "dir": str((suite_path.parent / suite["roles"][r]["dir"]).resolve())}
                                                                           for r in ("train", "val", "cal")}}
    seed_ranges = [(v["seed_min"], v["seed_max"]) for v in suite["roles"].values()]
    smoke_dirs = {}
    for name, (builder, seed) in SMOKE.items():
        spec = {**specs[builder], "n_experiments": a.n, "base_seed": seed, "config_seed": seed}
        man = G.gen(name, spec, work / name)
        d = work / name / man["dataset_id"]
        assert not (d / se.ds.GUARD_MARKER).exists(), "a smoke dataset must not carry the guard marker"
        seeds = [e["seed"] for e in man["experiments"]]
        clash = [x for x in seeds if any(lo <= x <= hi for lo, hi in seed_ranges)]
        assert not clash, f"smoke seeds inside a recorded range: {clash[:3]}"
        mini["roles"][name] = {"dir": str(d.resolve()), "dataset_id": man["dataset_id"], "content_hash": man["content_hash"], "split": None, "n_experiments": a.n}
        smoke_dirs[name] = d
    mpath = work / "suite_manifest_smoke.json"
    mpath.write_text(json.dumps(mini, indent=1), encoding="utf-8")
    sels = FR.load_selections(FR.SELECTION_DIR)
    cands = FR.existing_candidates() + FR.product_arms() + [FR.build_candidate(s) for s in sels]
    names = [c.name for c in cands]
    print("candidates:", names, flush=True)
    res = se.run_candidates(cands, str(mpath), score_roles=list(SMOKE), final=False, purpose="ood smoke", keep_raw=True, progress=lambda m: print(m, flush=True))
    report = {"label": "SIMULATION - code-path smoke on throwaway datasets, not a result", "datasets": {k: v.name for k, v in smoke_dirs.items()}, "candidates": names,
              "seeds_outside_recorded_ranges": True, "roles": {}}
    forecasting = {"existing:as_deployed"} | {s["candidate_id"] for s in sels if s.get("responsibility") == "prediction"}
    for role, per in res["results"].items():
        d = smoke_dirs[role]
        # validity of every window, from the telemetry of the (unguarded) smoke dataset
        invalid = {}
        for r in se.ds.read_telemetry(d):
            if str(r.get("valid")) in ("0", "False", "false", ""):
                invalid.setdefault(r["experiment_id"], set()).add(round(float(r["t"]), 3))
        n_invalid = sum(len(v) for v in invalid.values())
        rr = {"n_experiments": a.n, "invalid_windows_in_telemetry": n_invalid, "candidates": {}}
        for c, r in per.items():
            raw = r["raw"]["experiments"]
            bad = 0
            checked = 0
            for eid, ts in invalid.items():
                e = raw[eid]
                tt = {t: i for i, t in enumerate(e["t"])}
                for t in ts:
                    if t in tt:
                        checked += 1
                        if e["flags"][tt[t]] is not None:
                            bad += 1
            ns = r["extended"]["non_single_events"]
            bd = r["extended"]["breakdowns"]
            rr["candidates"][c] = {
                "invalid_windows_checked": checked, "invalid_windows_with_a_flag_not_None": bad,
                "event_recall_all": r["extended"]["events"]["recall_all_events"], "events": r["extended"]["events"]["n"],
                "not_assessable": r["extended"]["events"]["not_assessable"],
                "multi_hypothesis_events": ns["multi_hypothesis"], "unmapped_kind_only_events": ns["unmapped_kind_only"],
                "breakdown_groups": {k: len([x for x in bd if x.startswith(k + "=")]) for k in ("motor_config", "ambient_bin_c", "load_bin_nm", "speed_bin", "noise", "profile",
                                                                                                    "simultaneous_faults", "class")},
                "fpr_all_healthy": r["fpr_definitions"]["fpr_all_healthy"]["value"], "fpr_healthy_n": r["fpr_definitions"]["fpr_all_healthy"]["healthy_windows"]}
            if "forecast_paired" in r:
                rr["candidates"][c]["forecast_paired_signals"] = list(r["forecast_paired"]["signals"])
        report["roles"][role] = rr
        report.setdefault("completeness", {})[role] = FR.check_completeness({role: {c: {k: v for k, v in r.items() if k != "raw"} for c, r in per.items()}}, forecasting)
    Path(a.out).write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
    print("wrote", a.out, flush=True)


if __name__ == "__main__":
    main()
