"""Benchmark of the bench_12v simulation engine and the dataset generator. Pure software: no hardware, no backend data written.

Measures, on THIS machine (results are machine-specific, never a property of the engine alone):
  single_run   simulated seconds per wall second for one headless scenario (healthy, and with a fault)
  batch        the same over several scenarios run back to back, and optionally across worker processes
  memory       tracemalloc peak and RSS growth over a long headless run with bounded retention (rows streamed to a counter, not kept)
  determinism  the same scenario run repeatedly gives the same window hash
  dataset      dataset generation throughput (experiments and windows per wall second)

Usage:  python scripts/simulation/benchmark_engine.py [OUT.json] [--hours 6] [--quick] [--procs 2]
OUT.json defaults to the OS temp directory. Writing under backend/data is refused.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import sys
import tempfile
import time
import tracemalloc
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

os.environ.setdefault("TORQVA_AUTOCONNECT", "0")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))


def _rss_mb() -> float:
    try:
        import psutil
        return psutil.Process().memory_info().rss / 1e6
    except ImportError:
        return float("nan")


def _scenario(name: str, duration: int, **kw):
    from torqva.simulation import experiments as ex
    s = ex.template(name)
    s["duration_s"] = duration
    s["stages"] = [st for st in s["stages"] if st["at_s"] <= duration]
    for f in s["faults"]:
        f["start_s"] = min(f["start_s"], duration * 0.3)
        f["ramp_s"] = min(f.get("ramp_s", 0.0), duration * 0.1)
        if f.get("duration_s"):
            f["duration_s"] = min(f["duration_s"], duration * 0.3)
    s.update(kw)
    return s


def _run_one(args):
    name, duration, seed = args
    from torqva.simulation import experiments as ex
    r = ex.run_scenario(_scenario(name, duration, seed=seed))
    return r["virtual_s"], r["timing"]["wall_s"], r["window_hash"]


def bench_single(duration: int) -> dict:
    out = {}
    for name in ("healthy_baseline", "multiple_faults"):
        _run_one((name, 10, 1))                                   # warm-up (imports, JIT-free caches)
        v, w, _ = _run_one((name, duration, 1))
        out[name] = {"virtual_s": v, "wall_s": round(w, 3), "acceleration_x": round(v / w, 1)}
    return out


def bench_batch(n: int, duration: int, procs: int) -> dict:
    jobs = [("rotor_imbalance" if i % 2 else "healthy_baseline", duration, 100 + i) for i in range(n)]
    t0 = time.perf_counter()
    res = [_run_one(j) for j in jobs]
    wall = time.perf_counter() - t0
    virt = sum(r[0] for r in res)
    out = {"scenarios": n, "virtual_s_total": virt, "sequential": {"wall_s": round(wall, 3), "acceleration_x": round(virt / wall, 1)}}
    if procs > 1:
        t0 = time.perf_counter()
        with ProcessPoolExecutor(max_workers=procs) as ex_:
            res2 = list(ex_.map(_run_one, jobs))
        wall2 = time.perf_counter() - t0
        out["processes"] = {"workers": procs, "wall_s": round(wall2, 3), "acceleration_x": round(virt / wall2, 1), "identical_to_sequential": res2 == res
                            or [r[2] for r in res2] == [r[2] for r in res]}
    return out


def bench_memory(hours: float, trace: bool = True) -> dict:
    from torqva.simulation import experiments as ex
    duration = int(hours * 3600)
    sc = _scenario("healthy_baseline", duration)
    sc["stages"] = [{"at_s": 0, "command": "SET_SPEED", "rpm": 1500}]
    counted = {"rows": 0, "labels": 0}
    checkpoints = []
    rss0 = _rss_mb()
    if trace:
        tracemalloc.start()
    t0 = time.perf_counter()
    nxt = [0.1]

    def sink(row, gt):
        counted["rows"] += row is not None
        counted["labels"] += gt is not None

    def progress(frac, _msg):
        if frac + 1e-9 >= nxt[0]:
            nxt[0] += 0.1
            checkpoints.append({"virtual_s": int(frac * duration), "rss_mb": round(_rss_mb(), 1),
                                "tracemalloc_mb": round(tracemalloc.get_traced_memory()[0] / 1e6, 2) if trace else None})

    r = ex.run_scenario(sc, sink=sink, progress=progress)
    wall = time.perf_counter() - t0
    peak = tracemalloc.get_traced_memory()[1] / 1e6 if trace else None
    if trace:
        tracemalloc.stop()
    rss1 = _rss_mb()
    return {"virtual_hours": r["virtual_s"] / 3600.0, "virtual_s": r["virtual_s"], "wall_s": round(wall, 2), "acceleration_x": round(r["virtual_s"] / wall, 1),
            "tracemalloc_enabled": trace, "tracemalloc_peak_mb": round(peak, 2) if peak is not None else None,
            "rss_start_mb": round(rss0, 1), "rss_end_mb": round(rss1, 1), "rss_growth_mb": round(rss1 - rss0, 1),
            "rows_streamed": counted["rows"], "labels_streamed": counted["labels"], "checkpoints": checkpoints[:30],
            "note": "rows were streamed to a counter and not retained; with tracemalloc on the run is slower than the acceleration measured without it"}


def bench_determinism(duration: int, repeats: int = 3) -> dict:
    hs = [_run_one(("multiple_faults", duration, 7))[2] for _ in range(repeats)]
    return {"repeats": repeats, "virtual_s": duration, "hashes": sorted(set(hs)), "identical": len(set(hs)) == 1}


def bench_dataset(n: int, duration: int) -> dict:
    from torqva.simulation import datasets as ds
    spec = ds.DatasetSpec.from_dict({"n_experiments": n, "duration_s": duration, "base_seed": 5, "fault_classes": ["rotor_imbalance", "excess_friction"]})
    with tempfile.TemporaryDirectory(prefix="torqva-bench-ds-") as d:
        t0 = time.perf_counter()
        m = ds.generate_dataset(spec, d)
        wall = time.perf_counter() - t0
        rows = m["quality"]["telemetry_rows"]
        size = sum((Path(d) / m["dataset_id"] / n_).stat().st_size for n_ in ds.DATA_FILES)
    return {"experiments": n, "duration_s": duration, "wall_s": round(wall, 3), "experiments_per_s": round(n / wall, 3), "windows_per_s": round(rows / wall, 1),
            "virtual_s_per_wall_s": round(rows / wall, 1), "dataset_bytes": size}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("out", nargs="?", default=str(Path(tempfile.gettempdir()) / "torqva_engine_benchmark.json"))
    ap.add_argument("--hours", type=float, default=6.0, help="virtual hours of the memory run")
    ap.add_argument("--quick", action="store_true", help="short runs (smoke test of the script itself)")
    ap.add_argument("--procs", type=int, default=2, help="worker processes for the parallel batch (1 = skip)")
    ap.add_argument("--no-tracemalloc", action="store_true")
    a = ap.parse_args()
    out = Path(a.out).resolve()
    if (ROOT / "backend" / "data").resolve() in out.parents:
        print("refusing to write the benchmark under backend/data", file=sys.stderr)
        return 2
    q = a.quick
    from torqva.simulation import experiments as ex
    result = {"schema": "torqva.sim.benchmark/1", "provenance": "SIMULATED", "machine": {"platform": platform.platform(), "python": platform.python_version(),
                                                                                       "cpu_count": os.cpu_count()},
              "engine": ex.engine_info(), "quick": q}
    steps = [("single_run", lambda: bench_single(60 if q else 600)), ("batch", lambda: bench_batch(4 if q else 8, 30 if q else 300, 1 if q else a.procs)),
             ("determinism", lambda: bench_determinism(60 if q else 300)), ("dataset", lambda: bench_dataset(4 if q else 12, 60 if q else 180)),
             ("memory", lambda: bench_memory(0.05 if q else a.hours, not a.no_tracemalloc))]
    for name, fn in steps:
        print(f"[{name}] ...", flush=True)
        result[name] = fn()
        print(json.dumps(result[name], indent=1)[:1500], flush=True)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=1), encoding="utf-8")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
