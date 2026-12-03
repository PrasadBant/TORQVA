"""Retrieval relevance of the Copilot's BM25 document index (hit@1, hit@3, latency). Read-only; no model.

    python scripts/development/copilot_rag_eval.py

Decision rule recorded in the report: embeddings are only worth adding if BM25 fails on a representative query set. No embedding model is installed here, so a
semantic comparison was NOT run; this script is the baseline that a future comparison would have to beat.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
from torqva.intelligence.copilot import DocIndex  # noqa: E402


def main() -> int:
    qs = json.loads((ROOT / "backend" / "tests" / "copilot_eval" / "retrieval_queries.json").read_text(encoding="utf-8"))["queries"]
    idx = DocIndex(ROOT)
    t = time.perf_counter()
    idx.build()
    build_s = time.perf_counter() - t
    rows, lat = [], []
    for q in qs:
        t = time.perf_counter()
        res = idx.search(q["q"], k=3)
        lat.append((time.perf_counter() - t) * 1000)
        paths = [r["path"] for r in res]
        hit = [any(e.lower() in p.lower() for e in q["expect"]) for p in paths]
        rows.append({"q": q["q"], "expect": q["expect"], "top3": paths, "hit1": bool(hit and hit[0]), "hit3": any(hit)})
        print(("HIT1" if rows[-1]["hit1"] else "HIT3" if rows[-1]["hit3"] else "MISS"), q["q"], "->", paths[:3])
    n = len(rows)
    s = {"queries": n, "chunks": len(idx.chunks), "build_s": round(build_s, 3), "hit_at_1": round(sum(r["hit1"] for r in rows) / n, 3), "hit_at_3": round(sum(r["hit3"] for r in rows) / n, 3),
         "search_ms_median": round(sorted(lat)[n // 2], 2), "search_ms_max": round(max(lat), 2), "semantic_retrieval": "not evaluated (no embedding model installed)"}
    out = ROOT / "docs" / "reports" / "copilot_bench" / "rag_retrieval.json"
    out.write_text(json.dumps({"summary": s, "rows": rows}, indent=1), encoding="utf-8")
    print(json.dumps(s, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
