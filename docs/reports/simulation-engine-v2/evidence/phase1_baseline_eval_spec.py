"""The 200-experiment evaluation spec of the Simulation Engine V2 baselines (SIMULATED data only; nothing here touches a device).

Generates the dataset into --datasets-dir (use a temporary directory) and evaluates both modes (as_deployed, engine_fitted) on the test split.
The same spec produced Baseline 1 (engine physics-2.0.0, file phase1_baseline_eval_physics-2.0.0.json) and Baseline 2 (engine physics-2.1.0).

    cd backend
    PYTHONUTF8=1 PYTHONPATH=. python ../docs/reports/simulation-engine-v2/evidence/phase1_baseline_eval_spec.py --datasets-dir <temp dir> --out <result.json>
"""
import argparse
import json
import os
import sys
import time
from pathlib import Path

os.environ.setdefault("TORQVA_AUTOCONNECT", "0")
sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "backend"))

from torqva.analysis import sim_evaluation as se   # noqa: E402
from torqva.simulation import datasets as ds       # noqa: E402

SPEC = {"n_experiments": 200, "duration_s": 300, "base_seed": 4242, "recovery_fraction": 0.4, "noise_profiles": {"nominal": 1.0, "noisy": 2.0}}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--datasets-dir", required=True, help="where the dataset is generated (a temporary directory)")
    ap.add_argument("--out", required=True, help="result JSON")
    a = ap.parse_args()
    root = Path(a.datasets_dir)
    t = time.time()
    man = ds.generate_dataset(ds.DatasetSpec.from_dict(SPEC), root, overwrite=True, progress=lambda f, m: None)
    print("generated", man["dataset_id"], man["engine"]["engine_version"], round(time.time() - t, 1), "s", man["quality"], flush=True)
    print("content_hash", man["content_hash"])
    t = time.time()
    out = se.run_evaluation({"dataset_id": man["dataset_id"], "mode": "both", "fit_budget": "small"}, datasets_dir=root,
                            progress=lambda f, m: print(f"{f:.2f} {m}", flush=True))
    print("eval wall", round(time.time() - t, 1))
    Path(a.out).write_text(json.dumps(out, indent=1), encoding="utf-8")
    print(json.dumps(out["comparison"], indent=1))


if __name__ == "__main__":
    main()
