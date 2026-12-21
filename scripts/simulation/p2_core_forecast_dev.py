"""Development driver (val only) for the Phase 2 forecast candidates: existing predictor vs persistence, conformal intervals calibrated on cal in per-experiment blocks."""
import json
import os
import sys
import time
from pathlib import Path

from torqva.analysis import sim_evaluation as se
from torqva.analysis.candidates.forecast import ForecastCandidate

SUITE = "C:/Users/vishu/Downloads/Torqva-data/phase2/suite/suite_manifest.json"
OUT = Path("C:/Users/vishu/Downloads/Torqva-data/phase2/dev_p2core")
LOCK = Path("C:/Users/vishu/AppData/Local/Temp/claude/s/417960117624/scratchpad/p2_cpu.lock")

if __name__ == "__main__":
    while True:
        try:
            os.mkdir(LOCK)
            break
        except FileExistsError:
            time.sleep(30)
    try:
        for base in sys.argv[1:]:
            t = time.time()
            r = se.run_candidate(ForecastCandidate(base), SUITE, score_role="val")
            (OUT / f"fc_{base}_val.json").write_text(json.dumps(r, default=str), encoding="utf-8")
            print("==", base, round(time.time() - t, 1), "s", [k for k in r.keys()])
    finally:
        os.rmdir(LOCK)
