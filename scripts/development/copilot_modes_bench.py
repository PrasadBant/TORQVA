"""End-to-end comparison of the Fast / Balanced / Deep Analysis modes through the HTTP API (isolated backend only).

    python scripts/development/copilot_modes_bench.py --base http://127.0.0.1:8012 --repeats 2
Modes are INTERLEAVED per question (and rotated each round) so GPU throttling or warm-up drift cannot favour one mode. Per request it records first-token and total latency,
Ollama's prompt/generated token counts and tokens/s, answer length, answer structure (sections present), citation count, whether the answer survived validation (vs evidence fallback),
and whether the prompt was TRUNCATED (prompt tokens reported by Ollama are less than the same request's prompt in the roomiest mode). GPU/CPU/VRAM are sampled per mode.
Answers are saved for human reading: engineering-reasoning quality is judged by reading, not by a script.
"""
from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PAGES = [("overview", "What is the overall condition, and what is missing?"), ("diagnostics", "Why is the anomaly detector in this state?"), ("predictions", "Explain the forecast status and its limits."),
         ("interventions", "Why is the top recommendation ranked first?"), ("learning", "What evidence qualified for learning?"), ("evaluation", "What do these benchmark results cover?"),
         ("workflow", "Summarise the diagnostic state and what to check next."), ("tests", "Which hypothesis has the strongest evidence and what is missing?")]
SECTIONS = ("**Answer**", "**Evidence**", "**Explanation**", "**Limitations**", "**Next steps**")


def call(base, tok, path, body=None):
    req = urllib.request.Request(base + "/api/torqva" + path, data=None if body is None else json.dumps(body).encode(), headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"}, method="GET" if body is None else "POST")
    return urllib.request.urlopen(req, timeout=300)


class Sampler(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.stop, self.rows, self.on = threading.Event(), [], False

    def run(self):
        import psutil
        while not self.stop.is_set():
            if self.on:
                r = {"cpu": psutil.cpu_percent(interval=None)}
                try:
                    o = subprocess.run(["nvidia-smi", "--query-gpu=utilization.gpu,memory.used,temperature.gpu", "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=4).stdout.split("\n")[0]
                    r["gpu"], r["vram"], r["temp"] = [float(x) for x in o.split(",")]
                except Exception:                                                              # noqa: BLE001
                    pass
                self.rows.append(r)
            self.stop.wait(1.0)


def one(base, tok, speed, page, q):
    t0 = time.perf_counter()
    first = None
    text, fin, meta = [], None, None
    with call(base, tok, "/copilot/chat", {"mode": "SIMULATION", "page": page, "question": q, "speed": speed}) as r:
        for ln in r:
            if not ln.strip():
                continue
            e = json.loads(ln)
            if e["type"] == "token" and first is None:
                first = time.perf_counter() - t0
            elif e["type"] == "meta":
                meta = e
            elif e["type"] == "final":
                fin = e
    total = time.perf_counter() - t0
    run = (json.load(call(base, tok, "/copilot/models")).get("last_run") or {})
    t = (fin or {}).get("text", "")
    return {"speed": speed, "page": page, "first_token_s": None if first is None else round(first, 3), "total_s": round(total, 3), "path": (fin or {}).get("fast_path") or ("fallback" if (fin or {}).get("fallback") else "model"),
            "prompt_tokens": run.get("prompt_tokens"), "gen_tokens": run.get("gen_tokens"), "tps": run.get("tokens_per_s"), "chars": len(t), "sections": sum(1 for s in SECTIONS if s in t), "citations": t.count("[doc "),
            "validated": not (fin or {}).get("fallback"), "text": t}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8012")
    ap.add_argument("--token", default="torqva-local-dev-token")
    ap.add_argument("--repeats", type=int, default=2)
    a = ap.parse_args()
    modes = ["fast", "balanced", "deep"]
    one(a.base, a.token, "balanced", "overview", "warm up")                                    # model resident, caches warm
    smp = Sampler()
    smp.start()
    rows = {m: [] for m in modes}
    per_mode_res = {m: [] for m in modes}
    switch = {m: [] for m in modes}                                                            # the first request after changing mode (a reload shows up here)
    for rnd in range(a.repeats):
        order = modes[rnd % 3:] + modes[:rnd % 3]
        if rnd % 2:
            order = order[::-1]                                                              # rotate and reverse the block order so thermal drift is spread over the modes
        for m in order:
            switch[m].append(one(a.base, a.token, m, "overview", "Give a one-line status.")["first_token_s"])
            for page, q in PAGES:
                smp.rows.clear()
                smp.on = True
                r = one(a.base, a.token, m, page, q)
                smp.on = False
                rows[m].append(r)
                per_mode_res[m] += list(smp.rows)
                time.sleep(1.0)
    smp.stop.set()
    big = {(r["page"], j // len(PAGES)): r for j, r in enumerate(rows["deep"])}                # the roomiest mode's prompt size for the same page and round
    summary = {}
    for m in modes:
        rs = [r for r in rows[m] if r["path"] in ("model", "fallback") and r["prompt_tokens"]]
        trunc = 0
        for j, r in enumerate(rows[m]):
            d = rows["deep"][j]
            if r["prompt_tokens"] and d["prompt_tokens"] and r["prompt_tokens"] < d["prompt_tokens"] - 20:
                trunc += 1
        g = lambda k: [x[k] for x in per_mode_res[m] if k in x]                                    # noqa: E731
        med = lambda k, rr=rows[m]: statistics.median([x[k] for x in rr if x.get(k) is not None]) if [x for x in rr if x.get(k) is not None] else None   # noqa: E731
        summary[m] = {"n": len(rows[m]), "first_token_s_median": med("first_token_s"), "total_s_median": med("total_s"), "total_s_max": max(x["total_s"] for x in rows[m]), "prompt_tokens_median": med("prompt_tokens"),
                      "gen_tokens_median": med("gen_tokens"), "tps_median": med("tps"), "chars_median": med("chars"), "sections_median": med("sections"), "citations_total": sum(x["citations"] for x in rows[m]),
                      "validated_rate": round(sum(1 for x in rows[m] if x["validated"]) / len(rows[m]), 3), "truncated_prompts_vs_deep": trunc,
                      "gpu_util_mean": round(statistics.mean(g("gpu")), 1) if g("gpu") else None, "vram_peak_mb": max(g("vram")) if g("vram") else None, "cpu_mean": round(statistics.mean(g("cpu")), 1) if g("cpu") else None,
                      "gpu_temp_peak_c": max(g("temp")) if g("temp") else None, "first_token_after_switching_to_this_mode_s": switch[m]}
    out = {"summary": summary, "rows": rows}
    (ROOT / "docs" / "reports" / "copilot_bench" / "modes_bench.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
