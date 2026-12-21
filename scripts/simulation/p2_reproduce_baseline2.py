"""Regenerate the full Baseline 2 dataset (engine physics-2.1.0) and check it against the recorded evidence. SIMULATED data only.

Checks: (1) the manifest content hash equals the recorded one, (2) the regenerated data files equal the backup's files byte for byte (when the backup
is present), (3) the evaluation (mode both, fit_budget small, fit_source dataset, split test = the Phase 1 spent split) equals
docs/reports/simulation-engine-v2/evidence/phase2_baseline_eval_physics-2.1.0.json exactly (floats included, wall-clock keys ignored).

    cd backend ; $env:PYTHONUTF8=1 ; python ../scripts/simulation/p2_reproduce_baseline2.py --out <result.json>

The test split of this dataset was inspected in Phase 1 and is SPENT as an independent benchmark: this script only shows that Baseline 2 reproduces.
Datasets go to a directory outside the repository (default: <TORQVA_P2_DATA>/repro).
"""
import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import p2_common as C  # noqa: E402,I001

from torqva.analysis import sim_evaluation as se  # noqa: E402
from torqva.simulation import datasets as ds       # noqa: E402

SPEC = {"n_experiments": 200, "duration_s": 300, "base_seed": 4242, "recovery_fraction": 0.4, "noise_profiles": {"nominal": 1.0, "noisy": 2.0}}
EXPECT_ID = "simds_d4fef4421254"
EXPECT_HASH = "5ab1109d2484353e05cc53a2907ed1ac16548f4831910277ba4f181b1e02f028"
EVIDENCE = C.REPO / "docs" / "reports" / "simulation-engine-v2" / "evidence" / "phase2_baseline_eval_physics-2.1.0.json"
BACKUP = Path(r"C:\Users\vishu\Downloads\Torqva-backups\simulation-engine-v2-baselines\baseline2_physics-2.1.0") / EXPECT_ID


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--datasets-dir", default=str(C.DATA_ROOT / "repro"))
    a = ap.parse_args()
    root = Path(a.datasets_dir)
    t = time.time()
    man = ds.generate_dataset(ds.DatasetSpec.from_dict(SPEC), root, overwrite=True)
    rep = {"dataset_id": man["dataset_id"], "content_hash": man["content_hash"], "engine": man["engine"]["engine_version"],
           "generation_s": round(time.time() - t, 1), "hash_matches": man["content_hash"] == EXPECT_HASH and man["dataset_id"] == EXPECT_ID}
    d = root / man["dataset_id"]
    if BACKUP.is_dir():
        rep["backup_files_identical"] = {n: hashlib.sha256((d / n).read_bytes()).hexdigest() == hashlib.sha256((BACKUP / n).read_bytes()).hexdigest()
                                         for n in ds.DATA_FILES}
    else:
        rep["backup_files_identical"] = "backup not found: NOT CHECKED"
    t = time.time()
    out = se.run_evaluation({"dataset_id": man["dataset_id"], "mode": "both", "fit_budget": "small"}, datasets_dir=root)
    rep["evaluation_s"] = round(time.time() - t, 1)
    ref = json.loads(EVIDENCE.read_text(encoding="utf-8"))
    cur = json.loads(json.dumps(out))                     # JSON round trip, as the evidence file was written
    diffs = C.diff(C.strip_wall(ref), C.strip_wall(cur))
    rep["evaluation_equals_evidence"] = not diffs
    rep["evaluation_digest"] = C.digest(cur)
    rep["differences_first_40"] = diffs
    Path(a.out).write_text(json.dumps({"report": rep, "comparison": out["comparison"]}, indent=1), encoding="utf-8")
    print(json.dumps(rep, indent=1))
    return 0 if rep["hash_matches"] and rep["evaluation_equals_evidence"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
