"""Development baseline of the EXISTING models on benchmark suite v1 (SIMULATED data only). Scores the train and val roles through the harness; the test and ood
roles are never opened here (the harness would refuse them without final=True, and this script has no such flag).

Arms: as_deployed (the live compat_24v-fitted set), engine_fitted with thermal = fit (the code as it is), and engine_fitted with thermal = engine (the stable tracker).
The train role is scored IN-SAMPLE (the models were fitted on it); val is the development estimate and is also the split used to select the forecaster's interval
widths and the hypothesis temperature, so it is not an independent estimate (`selection_split_used_for_scoring` is recorded).

    cd backend ; $env:PYTHONUTF8=1 ; python ../scripts/simulation/p2_dev_baseline.py --suite <suite dir>/suite_manifest.json --out <json>
"""
import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import p2_common as C  # noqa: E402,I001

from torqva.analysis import sim_evaluation as se  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--suite", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    out = {"label": "SIMULATION PERFORMANCE - not physical validation", "suite": a.suite, "feature_note": "existing models use the 10 detector features only", "arms": {}}
    arms = {"as_deployed": dict(mode="as_deployed"), "engine_fitted|thermal=fit": dict(mode="engine_fitted", thermal="fit"),
            "engine_fitted|thermal=engine": dict(mode="engine_fitted", thermal="engine")}
    for name, kw in arms.items():
        for role in ("train", "val"):
            t = time.time()
            r = se.run_candidate(se.ExistingModelsCandidate(**kw), a.suite, score_role=role)
            r["extended"].pop("per_experiment_windows", None)
            r["extended"].pop("event_rows", None)
            out["arms"][f"{name}|{role}"] = r
            print(name, role, round(time.time() - t), "s", "f1", r["window_level"]["f1"], "fpr", r["window_level"]["fpr"], "event_recall", r["event_level"]["event_recall"], flush=True)
            Path(a.out).write_text(json.dumps(out, indent=1, default=str), encoding="utf-8")


if __name__ == "__main__":
    main()
