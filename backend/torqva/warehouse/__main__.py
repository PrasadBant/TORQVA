"""The data platform on the command line. Run from the folder `backend`:

    python -m torqva.warehouse --root D generate --experiments 12 --seconds 120      a synthetic dataset below D/synthetic
    python -m torqva.warehouse --root D update [--recordings FOLDER ...]              ingest and process what is new
    python -m torqva.warehouse --root D reprocess                                     rebuild from the stored raw rows
    python -m torqva.warehouse --root D tables | status | verify | quality SOURCE | lineage SOURCE
    python -m torqva.warehouse --root D sql "SELECT ..." [--limit N]
    python -m torqva.warehouse --root D export NAME --kind features --sources SOURCE ...

There is no default folder on purpose: name the one you mean. A warehouse that a running backend uses may be read; a second writer is refused.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Callable, List, Optional

from torqva.warehouse.platform import Warehouse


def show(v: Any) -> None:
    print(json.dumps(v, indent=1, default=str))


def steps() -> Callable[..., None]:
    """Progress on stderr, one line per tenth."""
    last = [-1]

    def say(f: float, text: str = "") -> None:
        if int(f * 10) != last[0]:
            last[0] = int(f * 10)
            print(f"{f:4.0%} {text}", file=sys.stderr)
    return say


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m torqva.warehouse", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", required=True, type=Path, help="folder that holds warehouse/ and synthetic/")
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("generate")
    g.add_argument("--experiments", type=int, default=12)
    g.add_argument("--seconds", type=int, default=120)
    g.add_argument("--seed", type=int, default=1000)
    for name in ("update", "reprocess"):
        u = sub.add_parser(name)
        u.add_argument("--recordings", type=Path, nargs="*", default=[])
        u.add_argument("--synthetic", type=Path, default=None, help="folder with synthetic datasets (default: <root>/synthetic)")
        u.add_argument("--evaluations", type=Path, default=None, help="a benchmark_runs.json")
    for name in ("status", "tables", "verify"):
        sub.add_parser(name)
    for name in ("quality", "lineage"):
        sub.add_parser(name).add_argument("source")
    s = sub.add_parser("sql")
    s.add_argument("statement")
    s.add_argument("--limit", type=int, default=50)
    e = sub.add_parser("export")
    e.add_argument("name")
    e.add_argument("--kind", default="telemetry")
    e.add_argument("--format", default="parquet")
    e.add_argument("--sources", nargs="+", required=True)
    a = ap.parse_args(argv)

    if a.cmd == "generate":
        from torqva.simulation.datasets import DatasetSpec, generate_dataset
        m = generate_dataset(DatasetSpec(n_experiments=a.experiments, duration_s=a.seconds, base_seed=a.seed), a.root / "synthetic", progress=steps())
        show({"source": f"sim:{m['id']}", "experiments": len(m["experiments"]), "content_hash": m["content_hash"]})
        return 0
    syn = getattr(a, "synthetic", None) or a.root / "synthetic"
    wh = Warehouse(a.root / "warehouse", recordings=lambda: getattr(a, "recordings", []), sim_datasets=lambda: syn, evaluations=lambda: getattr(a, "evaluations", None))
    try:
        if a.cmd in ("update", "reprocess"):
            r = wh.update(reprocess=a.cmd == "reprocess", user="cli", progress=steps())
            show(r)
            return 0 if r["status"] == "SUCCEEDED" else 1
        if not wh.exists:
            print(f"there is no warehouse in {a.root}; run update first", file=sys.stderr)
            return 1
        if a.cmd == "status":
            show(wh.overview())
        elif a.cmd == "tables":
            for t in wh.tables()["tables"]:
                print(f"{t['name']:18} {t['rows']:>10}  {t['about']}")
        elif a.cmd == "verify":
            bad = wh.pipe.store.verify()
            show({"files": len(wh.pipe.catalog.all("SELECT 1 FROM files WHERE removed IS NULL")), "problems": bad})
            return 1 if bad else 0
        elif a.cmd == "quality":
            show(wh.quality(a.source))
        elif a.cmd == "lineage":
            show(wh.lineage(a.source))
        elif a.cmd == "sql":
            r = wh.analytics.query(a.statement, limit=a.limit)
            print("\t".join(c["name"] for c in r["columns"]))
            for row in r["rows"]:
                print("\t".join("" if v is None else str(v) for v in row))
        elif a.cmd == "export":
            show({k: v for k, v in wh.export({"name": a.name, "kind": a.kind, "format": a.format, "sources": a.sources}, user="cli").items() if k not in ("splits", "units")})
        return 0
    except (ValueError, KeyError) as e:
        print(f"{type(e).__name__}: {e}", file=sys.stderr)
        return 2
    finally:
        wh.close()


if __name__ == "__main__":
    sys.exit(main())
