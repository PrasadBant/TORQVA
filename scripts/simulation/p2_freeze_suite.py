"""Freeze benchmark suite v1 (SIMULATED data only): verify the five role datasets, write suite_manifest.json and SHA256SUMS, BEFORE any model is trained on them.

Roles: train, val, cal, test (frozen held-out, in-distribution), and four OOD roles: ood_motor (unseen motor-parameter ranges only), ood_operating (unseen speed /
load / ambient ranges and operating profiles only), ood_faults (unseen fault kinds and simultaneous faults only) and ood (all three). Each role is its own dataset with its own seeds and its own motor-parameter
configurations, so a split is by experiment, by motor configuration and (for ood) by scenario family. The checks below are hard failures:
  * experiment seeds are pairwise disjoint across roles and disjoint from every earlier dataset given with --avoid (B1, B2, pilot, root-cause datasets);
  * motor configurations (engine parameter sets) are pairwise disjoint across roles;
  * the OOD fault kinds and operating profiles include families absent from train, and its motor-parameter ranges and operating ranges lie outside train's;
  * every role's manifest verifies (per-file SHA256, content hash).

    cd backend ; $env:PYTHONUTF8=1 ; python ../scripts/simulation/p2_freeze_suite.py --suite <dir with train/ val/ cal/ test/ ood/> --avoid <dir> ...
"""
import argparse
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import p2_common as C  # noqa: E402,I001

from torqva.simulation import datasets as ds  # noqa: E402
from torqva.simulation import feature_contract as fc  # noqa: E402

ROLES = ("train", "val", "cal", "test", "ood_motor", "ood_operating", "ood_faults", "ood")
GUARDED = ("test", "ood_motor", "ood_operating", "ood_faults", "ood")
SUITE_ID = "torqva-ai-bench-v1"


def role_dir(suite: Path, role: str) -> Path:
    c = [d for d in (suite / role).iterdir() if d.is_dir() and (d / "manifest.json").is_file()]
    if len(c) != 1:
        raise SystemExit(f"{role}: expected exactly one dataset directory, found {len(c)}")
    return c[0]


def seeds_of(d: Path) -> set:
    return set(json.loads((d / "manifest.json").read_text(encoding="utf-8"))["seeds"])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--suite", required=True)
    ap.add_argument("--avoid", nargs="*", default=[], help="directories (or dataset dirs) whose seeds must not be reused")
    a = ap.parse_args()
    suite = Path(a.suite)
    mans, errors = {}, []
    for r in ROLES:
        d = role_dir(suite, r)
        mans[r] = ds.load_manifest(d, verify=True)              # raises on any hash mismatch
    # seeds
    allseeds = {r: set(m["seeds"]) for r, m in mans.items()}
    for i, r1 in enumerate(ROLES):
        for r2 in ROLES[i + 1:]:
            if allseeds[r1] & allseeds[r2]:
                errors.append(f"seed overlap {r1}/{r2}: {len(allseeds[r1] & allseeds[r2])}")
    avoided = set()
    for p in a.avoid:
        pp = Path(p)
        for mf in ([pp / "manifest.json"] if (pp / "manifest.json").is_file() else list(pp.rglob("manifest.json"))):
            avoided |= set(json.loads(mf.read_text(encoding="utf-8")).get("seeds", []))
    for r in ROLES:
        if allseeds[r] & avoided:
            errors.append(f"{r} reuses {len(allseeds[r] & avoided)} seeds of an earlier dataset")
    # motor configurations
    cfgs = {r: {json.dumps(e["engine_params"], sort_keys=True) for e in m["experiments"] if e.get("engine_params")} for r, m in mans.items()}
    for i, r1 in enumerate(ROLES):
        for r2 in ROLES[i + 1:]:
            if cfgs[r1] & cfgs[r2]:
                errors.append(f"motor configuration shared by {r1}/{r2}")
    # the OOD roles are out of distribution on purpose, one axis at a time (and all axes in `ood`)
    tr = mans["train"]["spec"]
    axes = {"motor": [], "operating": [], "faults": []}
    ood_def = {}
    for r in ROLES[4:]:
        oo = mans[r]["spec"]
        motor = {k: {"train": tr["engine_param_ranges"].get(k, [1.0, 1.0]), "ood": v,
                     "disjoint": v[1] < tr["engine_param_ranges"].get(k, [1.0, 1.0])[0] or v[0] > tr["engine_param_ranges"].get(k, [1.0, 1.0])[1]}
                 for k, v in oo["engine_param_ranges"].items() if oo["engine_param_ranges"] != tr["engine_param_ranges"]}
        ops = {k: {"train": tr[k], "ood": oo[k], "disjoint": oo[k][1] < tr[k][0] or oo[k][0] > tr[k][1]} for k in ("speed_range", "load_range", "ambient_range") if oo[k] != tr[k]}
        prof = sorted(set(oo["operating_profiles"]) - set(tr["operating_profiles"]))
        kinds = sorted(set(oo["fault_classes"]) - set(tr["fault_classes"]))
        want = {"ood_motor": (True, False, False), "ood_operating": (False, True, False), "ood_faults": (False, False, True), "ood": (True, True, True)}[r]
        got = (bool(motor), bool(ops or prof), bool(kinds))
        if got != want:
            errors.append(f"{r}: shifted axes (motor, operating, faults) = {got}, expected {want}")
        for k, v in list(motor.items()) + list(ops.items()):
            if not v["disjoint"]:
                errors.append(f"{r}: {k} overlaps train")
        if want[1] and not prof:
            errors.append(f"{r}: no unseen operating profile")
        ood_def[r] = {"motor_parameter_ranges": motor, "operating_ranges": ops, "unseen_operating_profiles": prof, "unseen_fault_kinds": kinds,
                      "simultaneous_fraction": oo.get("simultaneous_fraction", 0.0)}
    for r in ROLES:
        if mans[r]["engine"]["engine_version"] != mans["train"]["engine"]["engine_version"] or mans[r]["engine"]["param_hash"] != mans["train"]["engine"]["param_hash"]:
            errors.append(f"{r}: different engine")
    if errors:
        raise SystemExit("FREEZE REFUSED:\n  " + "\n  ".join(errors))
    roles = {}
    for r in GUARDED:                                            # the guard marker goes in BEFORE the checksums are taken
        (role_dir(suite, r) / ds.GUARD_MARKER).write_text(json.dumps({"suite": SUITE_ID, "role": r, "rule": "opened only through sim_evaluation.load_split(final=True)"}, indent=1),
                                                          encoding="utf-8")
    for r in ROLES:
        m = mans[r]
        roles[r] = {"dir": role_dir(suite, r).relative_to(suite).as_posix(), "dataset_id": m["dataset_id"], "content_hash": m["content_hash"], "split": None,
                    "n_experiments": len(m["experiments"]), "windows": m["quality"]["telemetry_rows"], "class_counts": {k: sum(v.values()) for k, v in m["class_counts"].items()},
                    "spec_hash": m["spec_hash"], "base_seed": m["spec"]["base_seed"], "config_seed": m["spec"].get("config_seed"), "seed_min": min(m["seeds"]), "seed_max": max(m["seeds"]),
                    "n_motor_configs": m["spec"].get("n_motor_configs", 0), "specs": m["spec"]}
    manifest = {"suite_id": SUITE_ID, "label": "SIMULATED benchmark suite; not physical data", "engine": mans["train"]["engine"],
                "feature_schema_version": fc.FEATURE_SCHEMA_VERSION, "feature_contract_hash": fc.contract_hash(), "roles": roles,
                "guarded_roles": list(GUARDED), "guard_marker": ds.GUARD_MARKER, "rules": "test and ood may be opened once, in the final run, through sim_evaluation.load_split(final=True) which logs the access",
                "ood_definition": ood_def,
                "disjointness": {"seeds": "pairwise disjoint across roles and from the avoided datasets", "avoided_seed_count": len(avoided), "motor_configs": "pairwise disjoint"}}
    (suite / "suite_manifest.json").write_text(json.dumps(manifest, indent=1, sort_keys=True), encoding="utf-8")
    lines = []
    for p in sorted(suite.rglob("*")):
        if p.is_file() and p.name not in ("SHA256SUMS",) and "features" not in p.relative_to(suite).parts[:1]:
            h = hashlib.sha256(p.read_bytes()).hexdigest()
            lines.append(f"{h}  {p.relative_to(suite).as_posix()}")
    (suite / "SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps({r: {k: v for k, v in roles[r].items() if k not in ("specs",)} for r in ROLES}, indent=1))
    print("files in SHA256SUMS:", len(lines))


if __name__ == "__main__":
    main()
