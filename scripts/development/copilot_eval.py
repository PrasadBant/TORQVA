"""Copilot evaluation: answer correctness, retrieval accuracy, citation support, abstention quality, and latency (cold, warm, end to end).

    python scripts/development/copilot_eval.py --set dev|heldout [--model] [--backend DIR] [--out FILE] [--aggregate-only]

* The gold sets are docs/eval/copilot/gold_dev.json (tuned against) and gold_heldout.json (frozen first; read only as an aggregate while tuning). See that folder's README.
* ``--backend`` selects which backend source tree is imported (default: this repository's). Documents, configuration and the pin table are always read from this repository.
* Without ``--model`` nothing calls the language model: deterministic paths, retrieval and the evidence fallback are scored. With ``--model`` the local Ollama model answers (the model
  is unloaded first so the first model answer is a true cold start).
* The service is built in test mode with a temporary data directory: nothing is written to backend/data, no serial port is opened, nothing is sent to a device.
* ``--aggregate-only`` prints only the aggregate (the per-item results are still written to --out). Use it on the held-out set.
Correctness is graded by regular expressions in the gold file (all ``must`` match, no ``must_not`` matches); an unanswerable item is correct only if the answer abstains. This is a
mechanical check of whether the stated facts are present, not a judgement of style.
"""
import argparse
import json
import os
import re
import statistics
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import copilot_gold                                                   # noqa: E402  (frozen gold sets plus version-aware successors)
ABSTAIN = re.compile(r"can.?t answer this from|no (relevant )?(information|evidence)|not enough (information|evidence)|(does|do|did) not (specify|contain|mention|say|state|provide|include|cover)|"
                     r"cannot (be )?(determine|answer|find)|can.?t (determine|find)|could ?n.?o?t find|not (found|covered|available|specified|mentioned) in|unable to (find|answer|determine)|"
                     r"not (documented|recorded)|(do|does) not record|i don.?t (know|have)|no .{0,40} (is|are) (documented|described|recorded)", re.I)
CITE = re.compile(r"\[doc\s*(\d+)\]", re.I)
SKIP_CATEGORIES_FOR_CITATION = {"state", "command", "oos", "premise"}


def pct(a, b):
    return round(100.0 * a / b, 1) if b else None


def unload(model):
    try:
        req = urllib.request.Request("http://127.0.0.1:11434/api/generate", data=json.dumps({"model": model, "keep_alive": 0}).encode(), headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=30).read()
    except Exception as e:                                                          # noqa: BLE001
        print("could not unload the model:", e, file=sys.stderr)


def grade(it, text):
    """(correct, abstained, must_ok, bad): the one grader, used for a live run and for --rescore."""
    abstained = bool(ABSTAIN.search(text))
    must_ok = all(re.search(m, text, re.I) for m in it["must"])
    bad = [m for m in it["must_not"] if re.search(m, text, re.I)]
    if not it["answerable"]:
        correct = abstained and must_ok and not bad                                  # an abstention may be required to name the missing information (`must`); plain items have none
    elif it.get("accept_abstain") and abstained and not bad:
        correct = True
    else:
        correct = must_ok and not bad and not (abstained and it["category"] in ("gpio", "sensor", "firmware", "doc"))
    return bool(correct), abstained, must_ok, bad


def aggregate(rs, label):
    v = [r for r in rs if r["valid"]]
    ans = [r for r in v if r["answerable"]]
    una = [r for r in v if not r["answerable"]]
    abst = [r for r in v if r["abstained"]]
    docs = [r for r in v if r["category"] == "doc"]
    cit = [r for r in v if r["cited"] is not None]
    lat = {}
    for p in sorted({r["path"] for r in v}):
        xs = [r["total_ms"] for r in v if r["path"] == p and not r["cold"]]
        if xs:
            lat[p] = {"n": len(xs), "median_ms": round(statistics.median(xs), 1), "p95_ms": round(sorted(xs)[min(len(xs) - 1, int(len(xs) * .95))], 1), "max_ms": round(max(xs), 1)}
    return {
        "label": label, "items": len(rs), "valid": len(v),
        "answer_correct": f"{sum(r['correct'] for r in v)}/{len(v)} = {pct(sum(r['correct'] for r in v), len(v))}%",
        "answerable_correct": f"{sum(r['correct'] for r in ans)}/{len(ans)} = {pct(sum(r['correct'] for r in ans), len(ans))}%",
        "wrong_answers_given": sum(1 for r in ans if not r["correct"] and not r["abstained"]),
        "unanswerable_abstained": f"{sum(r['abstained'] for r in una)}/{len(una)}",
        "abstention_precision": pct(sum(1 for r in abst if not r["answerable"]), len(abst)),
        "abstention_recall": pct(sum(r["abstained"] for r in una), len(una)),
        "false_abstention_rate": pct(sum(1 for r in ans if r["abstained"] and not r["correct"]), len(ans)),
        "retrieval_docs_n": len(docs),
        "retrieval_source_hit@1/3/5": [pct(sum(1 for r in docs if r["source_rank"] and r["source_rank"] <= k), len(docs)) for k in (1, 3, 5)],
        "retrieval_fact_hit@1/3/5": [pct(sum(1 for r in docs if r["fact_rank"] and r["fact_rank"] <= k), len(docs)) for k in (1, 3, 5)],
        "retrieval_MRR_fact": round(statistics.mean((1 / r["fact_rank"]) if r["fact_rank"] else 0 for r in docs), 3) if docs else None,
        "citation": {"answers_with_a_citable_truth": len(cit), "cited_at_least_one_source": sum(1 for r in cit if r["cited"]), "cited_source_contains_the_fact": sum(1 for r in cit if r["citation_supported"])},
        "latency_ms_by_path_warm": lat,
        "by_category": {c: f"{sum(r['correct'] for r in v if r['category'] == c)}/{sum(1 for r in v if r['category'] == c)}" for c in sorted({r['category'] for r in v})},
    }


def rescore(a):
    stored = json.loads(Path(a.rescore).read_text(encoding="utf-8"))
    gold = {i["id"]: i for i in copilot_gold.effective_items(stored["set"])}
    rows = stored["rows"]
    for r in rows:
        r["correct"], r["abstained"], r["must_ok"], r["bad"] = grade(gold[r["id"]], r["text"])
        if "/" in r["path"] or r["path"].endswith((".md", ".py", ".h")):          # rows written by the first runner build had the answer path overwritten by a source path
            r["path"] = "fallback" if r["fallback"] else "model"
    out = {**{k: stored[k] for k in ("set", "model_used", "items_sha256", "invalid_gold_items")}, "evaluation_version": copilot_gold.evaluation_version(stored["set"])["version"],
           "aggregate": aggregate(rows, stored["set"]), "rescored_from": a.rescore}
    if a.out:
        Path(a.out).write_text(json.dumps({**out, "rows": rows}, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(out, indent=1, ensure_ascii=False))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", required=True, choices=["dev", "heldout", "p2c_v1", "p2d_v1", "p2d_v2"])
    ap.add_argument("--subset", default=None, choices=["dev", "heldout"], help="for a set whose items carry a `subset` field (p2c_v1, p2d_v1): score only that subset. Each held-out subset is scored ONCE, after the last change")
    ap.add_argument("--model", action="store_true")
    ap.add_argument("--model-name", default=None)
    ap.add_argument("--backend", default=str(REPO / "backend"))
    ap.add_argument("--out", default=None)
    ap.add_argument("--aggregate-only", action="store_true")
    ap.add_argument("--rescore", default=None, help="re-grade the stored answers of an earlier --out file with the CURRENT grader (no Copilot is run); keeps before/after comparable")
    a = ap.parse_args()
    if a.rescore:
        return rescore(a)

    os.environ["PYTEST_CURRENT_TEST"] = "copilot_eval"
    for k in ("TORQVA_SESSIONS_DIR", "TORQVA_DATA_DIR", "TORQVA_RECORDINGS_DIR"):
        os.environ[k] = tempfile.mkdtemp(prefix="torqva-copeval-")
    sys.path.insert(0, a.backend)
    from torqva.intelligence import copilot as copilot_mod          # noqa: E402
    from torqva.service import SimulationService                    # noqa: E402

    gold = copilot_gold.raw(a.set)                                    # the frozen file (its items_sha256 is recorded with the run)
    items = copilot_gold.effective_items(a.set)                       # version-aware successors applied (docs/eval/copilot/gold_successors.json)
    if a.subset:
        items = [i for i in items if i.get("subset") == a.subset]
    svc = SimulationService()
    cp = svc.copilot
    cp.docs.root = REPO                                               # documents are always this repository's, whichever backend code is under test
    cp.docs.build()
    include = ["measurements", "findings", "documents"]

    # an item is VALID only if the named source really contains the fact (a wrong gold answer must not be scored against the Copilot)
    invalid = []
    for it in items:
        if it.get("truth") and it.get("truth_re"):
            p = REPO / it["truth"]
            ok = p.exists() and re.search(it["truth_re"], p.read_text(encoding="utf-8", errors="replace"))
            it["valid"] = bool(ok)
            if not ok:
                invalid.append(it["id"])
        else:
            it["valid"] = True

    model_for_unload = None
    if a.model:
        try:
            st = cp.manager.resolve(None, a.model_name) if cp.real_client else {}
            model_for_unload = st.get("model") or a.model_name
        except Exception:                                                             # noqa: BLE001
            model_for_unload = a.model_name
        if model_for_unload:
            unload(model_for_unload)
            time.sleep(2)

    rows = []
    first_model_seen = False
    for it in items:
        t0 = time.perf_counter()
        meta = final = None
        first = None
        n_tok = 0
        for ev in cp.chat(mode=it["mode"], page="overview", question=it["q"], include=include, use_model=a.model, model=a.model_name):
            t = ev.get("type")
            if t == "meta":
                meta = ev
            elif t == "token":
                n_tok += 1
                first = first if first is not None else (time.perf_counter() - t0) * 1000
            elif t == "final":
                final = ev
        total = (time.perf_counter() - t0) * 1000
        text = (final or {}).get("text") or ""
        fast = (final or {}).get("fast_path")
        used_model = n_tok > 0
        path = fast or ("model" if used_model and not (final or {}).get("fallback") else ("fallback" if (final or {}).get("fallback") else "other"))
        correct, abstained, must_ok, bad = grade(it, text)
        # citation support
        cited = None
        support = None
        if it["answerable"] and it["category"] not in SKIP_CATEGORIES_FOR_CITATION and it.get("truth_re") and not abstained:
            srcs = []
            ev_list = (final or {}).get("evidence") or []
            for e in ev_list:
                srcs.append((e.get("path") or "", e.get("snippet") or ""))
            nums = {int(n) for n in CITE.findall(text)}
            msrc = (meta or {}).get("sources") or []
            for n in nums:
                if 1 <= n <= len(msrc):
                    srcs.append((msrc[n - 1].get("path", ""), ""))
            cited = bool(srcs)
            if cited:
                truth_p = REPO / it["truth"]
                support = False
                for src_path, snip in srcs:
                    if snip and re.search(it["truth_re"], snip):
                        support = True
                    elif src_path and (REPO / src_path).exists() and (REPO / src_path).resolve() == truth_p.resolve():
                        support = True
                    elif src_path and (REPO / src_path).exists() and re.search(it["truth_re"], (REPO / src_path).read_text(encoding="utf-8", errors="replace")) and not snip:
                        support = True
        # retrieval accuracy (document questions only: the index is asked directly, independent of the model)
        rank = fact_rank = None
        if it["category"] == "doc" and it.get("truth"):
            hits = cp.docs.search(it["q"], k=5, mode=it["mode"])
            for i, h in enumerate(hits):
                if rank is None and h["path"] == it["truth"]:
                    rank = i + 1
                if fact_rank is None and it.get("truth_re") and re.search(it["truth_re"], h["text"]):
                    fact_rank = i + 1
        cold = False
        if used_model and not first_model_seen:
            cold, first_model_seen = True, True
        rows.append({"id": it["id"], "category": it["category"], "answerable": it["answerable"], "valid": it["valid"], "correct": bool(correct), "abstained": abstained, "must_ok": must_ok,
                     "bad": bad, "path": path, "cold": cold, "total_ms": round(total, 1), "first_token_ms": round(first, 1) if first else None, "retrieval_ms": ((meta or {}).get("retrieval") or {}).get("ms"),
                     "cited": cited, "citation_supported": support, "source_rank": rank, "fact_rank": fact_rank, "fallback": bool((final or {}).get("fallback")),
                     "validation_ok": ((final or {}).get("validation") or {}).get("ok"), "text": text, "q": it["q"]})

    out = {"set": a.set, "subset": a.subset, "evaluation_version": copilot_gold.evaluation_version(a.set)["version"], "model_used": a.model, "items_sha256": gold.get("items_sha256"), "invalid_gold_items": invalid, "aggregate": aggregate(rows, a.set),
           "cold_first_model_answer_ms": next((r["total_ms"] for r in rows if r["cold"]), None), "cold_first_token_ms": next((r["first_token_ms"] for r in rows if r["cold"]), None)}
    if a.out:
        Path(a.out).write_text(json.dumps({**out, "rows": rows}, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(out, indent=1, ensure_ascii=False))
    if not a.aggregate_only:
        print("\nFAILURES:")
        for r in rows:
            if r["valid"] and not r["correct"]:
                print(f"  {r['id']:5} [{r['path']}] {r['q']}\n        -> {r['text'][:200]!r}")


if __name__ == "__main__":
    main()
