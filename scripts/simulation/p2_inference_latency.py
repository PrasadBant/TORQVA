"""Host inference latency, fit time and model size of the existing models and the Phase 2 selections (HOST, this laptop; NOT an ESP32-S3 figure).

Fits every arm on the suite's unguarded roles (train / val / cal) exactly as the final run does, then times `detect` per window and `classify` per alarm
episode on 40 validation experiments (repeated 3 times; the median is reported). Model size is the pickled byte size of the fitted candidate object.
Opens no guarded role. Usage: python scripts/simulation/p2_inference_latency.py <suite_manifest.json> <out.json>
"""
import json
import os
import pickle
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
os.environ.setdefault("PYTEST_CURRENT_TEST", "p2_inference_latency")

from torqva.analysis import sim_evaluation as se  # noqa: E402
from torqva.analysis.candidates import selection as SEL  # noqa: E402


def arms():
    sel = {r: json.loads((ROOT / "docs/reports/ai-intelligence-v2/selection" / f"{r}.json").read_text(encoding="utf-8")) for r in ("anomaly", "diagnosis")}
    out = [("existing:engine_fitted|thermal=fit", lambda: se.ExistingModelsCandidate(thermal="fit")),
           ("p2:anomaly:regime-transient-aware-novhf", lambda: SEL.anomaly_factory(sel["anomaly"])),
           ("p2:diagnosis:full-cov-unknown-novhf", lambda: SEL.diagnosis_factory(sel["diagnosis"]))]
    return out


def main(src: str, out: str) -> None:
    source = Path(src)
    val = se.load_split(source, "val")
    rows = val.rows()
    ids = sorted(val.ids)[:40]
    res = {"label": "HOST inference latency (Windows laptop, numpy, single thread of Python); NOT an ESP32-S3 figure", "experiments": len(ids), "arms": {}}
    for name, make in arms():
        cand = make()
        t0 = time.perf_counter()
        se.fit_candidate(cand, source)
        fit_s = time.perf_counter() - t0
        per_win, per_ep, per_exp = [], [], []
        for _ in range(3):
            nw, tw, ne, te = 0, 0.0, 0, 0.0
            for e in ids:
                rr = [{k: v for k, v in r.items() if k != "experiment_id"} for r in rows[e]]
                t = time.perf_counter()
                flags, scores, aux = cand.detect(rr)
                dt = time.perf_counter() - t
                tw += dt
                nw += len(rr)
                per_exp.append(1e3 * dt / max(len(rr), 1))
                for ep in se.episodes_from_flags(flags):
                    t = time.perf_counter()
                    cand.classify(rr, flags, scores, aux, ep)
                    te += time.perf_counter() - t
                    ne += 1
            per_win.append(1e3 * tw / max(nw, 1))
            if ne:
                per_ep.append(1e3 * te / ne)
        try:
            size = len(pickle.dumps(cand))
        except Exception as e:  # noqa: BLE001 - a non-picklable model is reported, not hidden
            size = f"not picklable: {type(e).__name__}"
        res["arms"][name] = {"fit_s": round(fit_s, 2), "detect_ms_per_window_median": round(statistics.median(per_win), 4),
                             "detect_ms_per_window_runs": [round(x, 4) for x in per_win],
                             "detect_ms_per_window_p90_over_experiments": round(sorted(per_exp)[int(0.9 * (len(per_exp) - 1))], 4),
                             "n_experiment_timings": len(per_exp),
                             "classify_ms_per_episode_median": round(statistics.median(per_ep), 4) if per_ep else None,
                             "pickled_bytes": size}
        print(name, res["arms"][name], flush=True)
    t = time.perf_counter()
    se.fit_live_bench_models(supply_v=12.0)
    res["live_fit_s"] = round(time.perf_counter() - t, 2)
    Path(out).write_text(json.dumps(res, indent=1), encoding="utf-8")
    print("wrote", out)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
