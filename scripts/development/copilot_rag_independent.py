"""Independent retrieval evaluation of the Copilot's document index (read-only; no model).

    python scripts/development/copilot_rag_independent.py [--tag before|after]

Reports hit@1/3/5, MRR (rank of the first expected file), per-area results, evidence-reference validity (the cited file exists, the cited heading is in it and the returned text is
a substring of it), duplicate-source rate in the top-3, and how many retrievable chunks the prompt-injection sanitizer would alter (every alteration of a project document is a false positive).
The labels (backend/tests/copilot_eval/retrieval_independent.json) were frozen before any query was run; do not tune the index against them.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
from torqva.intelligence.copilot import DocIndex, sanitize_untrusted  # noqa: E402

QFILE = ROOT / "backend" / "tests" / "copilot_eval" / "retrieval_independent.json"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default="run")
    a = ap.parse_args()
    want = {ln.split()[1]: ln.split()[0] for ln in (QFILE.parent / "FROZEN_SHA256.txt").read_text().splitlines() if len(ln.split()) >= 2}.get(QFILE.name)
    if hashlib.sha256(QFILE.read_bytes()).hexdigest() != want:
        print("REFUSING: the independent retrieval set changed after it was frozen")
        return 2
    qs = json.loads(QFILE.read_text(encoding="utf-8"))["queries"]
    idx = DocIndex(ROOT)
    idx.build()
    rows, lat = [], []
    bad_refs = 0
    for q in qs:
        t = time.perf_counter()
        res = idx.search(q["q"], k=5)
        lat.append((time.perf_counter() - t) * 1000)
        paths = [r["path"] for r in res]
        rank = next((i + 1 for i, p in enumerate(paths) if any(e.lower() in p.lower() for e in q["expect"])), None)
        for r in res[:3]:                                                                  # evidence references must be real
            f = ROOT / r["path"]
            ok = f.is_file()
            if ok:
                text = f.read_text(encoding="utf-8", errors="replace")
                ok = (r["heading"] == r["path"] or r["heading"] in text) and r["text"].strip()[:60].replace("\r", "") in text.replace("\r", "")
            bad_refs += 0 if ok else 1
        rows.append({"area": q["area"], "q": q["q"], "expect": q["expect"], "top5": paths, "rank": rank, "dup_top3": len(paths[:3]) - len(set(paths[:3]))})
    n = len(rows)
    hit = lambda k: round(sum(1 for r in rows if r["rank"] and r["rank"] <= k) / n, 3)        # noqa: E731
    mrr = round(sum((1 / r["rank"]) for r in rows if r["rank"]) / n, 3)
    areas = {}
    for r in rows:
        d = areas.setdefault(r["area"], [0, 0])
        d[1] += 1
        d[0] += 1 if r["rank"] and r["rank"] <= 3 else 0
    flagged = [(c["path"], m.group(0)[:60]) for c in idx.chunks for m in [re.search(r"x^", "")] if False]
    altered = sum(1 for c in idx.chunks if sanitize_untrusted(c["text"])[1])
    self_hits = sum(1 for r in rows for p in r["top5"][:3] if "COPILOT_OPTIMIZATION" in p)
    s = {"tag": a.tag, "queries": n, "chunks": len(idx.chunks), "hit_at_1": hit(1), "hit_at_3": hit(3), "hit_at_5": hit(5), "mrr": mrr, "by_area_hit3": {k: f"{v[0]}/{v[1]}" for k, v in sorted(areas.items())},
         "duplicate_source_in_top3": sum(r["dup_top3"] for r in rows), "invalid_evidence_references_in_top3": bad_refs, "chunks_altered_by_injection_filter": altered,
         "top3_slots_taken_by_the_copilot_report_itself": self_hits, "search_ms_median": round(sorted(lat)[n // 2], 2), "search_ms_max": round(max(lat), 2),
         "semantic_retrieval": "not evaluated (no embedding model installed)"}
    out = ROOT / "docs" / "reports" / "copilot_bench" / f"rag_independent_{a.tag}.json"
    out.write_text(json.dumps({"summary": s, "rows": rows}, indent=1), encoding="utf-8")
    print(json.dumps(s, indent=1))
    for r in rows:
        if not r["rank"] or r["rank"] > 3:
            print("MISS" if not r["rank"] else f"rank{r['rank']}", r["area"], "|", r["q"], "->", [p.split("/")[-1] for p in r["top5"][:3]])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
