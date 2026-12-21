"""The steady gate as a cause (SIMULATED data only; validation splits only).

The existing detector scores a window only when speed is within 3 % of the setpoint (BaselineDetector.steady). Faults and set-point changes break that
condition, so those windows are never scored. This script measures (1) the recall ceiling the gate imposes (share of fault windows scored, events with
zero scored windows) and (2) what a naive transient-aware scorer buys and costs: the same fitted detector applied to every driven valid window, with
the set-point replaced by the measured speed so the operating-point bin is the speed actually reached. Its cost is the healthy-transient false-positive
rate (fault-free windows within 20 s after a scenario stage, the start included).

Also written: noise / speed / load / profile / time-in-run / class breakdowns and the per-severity table of the baseline arm.

    cd backend ; $env:PYTHONUTF8=1 ; python ../scripts/simulation/p2_gate_analysis.py --dataset <dir> [--dataset <dir>] --out <json>
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import p2_common as C  # noqa: E402,I001

import numpy as np  # noqa: E402

from torqva.analysis import sim_evaluation as se  # noqa: E402


class TransientAware(se.ExistingModelsCandidate):
    """Same fitted models; windows that fail the steady gate are scored against the bin of the speed actually reached."""

    def __init__(self, **kw):
        super().__init__("engine_fitted", forecast=False, **kw)
        self.name += ":transient_aware"

    def detect(self, rows):
        with se.feature_dropped(self.drop):
            ws = [se.row_to_window(r) for r in rows]
            flags, scores, zs = [], [], []
            if ws:
                self.tt.reset(ws[0].housing if np.isfinite(ws[0].housing) else 22.0)
            for w in ws:
                if np.isfinite(w.housing) and np.isfinite(w.current):
                    self.tt.update(w)
                if w.valid and w.driven and w.setpoint > 0 and not self.det.steady(w) and np.isfinite(w.rpm) and w.rpm >= 200.0:
                    w.setpoint = float(w.rpm)
                sc = self.det.score(w)
                ok = sc.value is not None and sc.threshold is not None
                flags.append(bool(sc.anomalous) if ok else None)
                scores.append(float(sc.value / sc.threshold) if ok else None)
                zs.append(sc.z if ok else None)
        return flags, scores, {"ws": ws, "zs": zs}


def summary(r: dict) -> dict:
    e = r["extended"]
    return {"events": e["events"], "window_recall": e["window_recall"], "window_fpr": r["window_level"]["fpr"], "window_f1": r["window_level"]["f1"],
            "healthy_transient": e["healthy_transient"], "false_alarm_episodes_per_healthy_hour": r["event_level"]["false_alarm_episodes_per_healthy_hour"],
            "latency_s": e["latency_s"]}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", action="append", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    out = {"label": "SIMULATION PERFORMANCE - not physical validation", "split": "validation only", "datasets": {}}
    for p in a.dataset:
        src = Path(p)
        base = se.run_candidate(se.ExistingModelsCandidate("engine_fitted", thermal="engine", forecast=False), src, score_role="val")
        ta = se.run_candidate(TransientAware(thermal="engine"), src, score_role="val")
        out["datasets"][src.name] = {"baseline_steady_gate": summary(base), "transient_aware": summary(ta), "baseline_breakdowns": base["extended"]["breakdowns"],
                                     "baseline_per_severity": base["extended"]["per_severity"], "baseline_per_fault_kind": base["extended"]["per_fault_kind"]}
        print(src.name, "baseline", base["extended"]["window_recall"]["scored_only"]["value"], base["extended"]["window_recall"]["unscored_as_miss"]["value"],
              "| transient-aware", ta["extended"]["window_recall"]["unscored_as_miss"]["value"], ta["extended"]["healthy_transient"]["fpr_scored"]["value"], flush=True)
        Path(a.out).write_text(json.dumps(out, indent=1, default=str), encoding="utf-8")


if __name__ == "__main__":
    main()
