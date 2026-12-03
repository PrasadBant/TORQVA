"""End-to-end Copilot latency through the HTTP API (what a user waits for), on varied pages and routes. Run against an ISOLATED backend, never the operator's :8000.

    python scripts/development/copilot_api_latency.py --base http://127.0.0.1:8012 --token torqva-local-dev-token
Measures per request: time to the first streamed byte, time to the first visible answer token, total time, plus the backend's own breakdown (timing_ms).
The first model request after unloading is the COLD start. GPU/CPU/RAM are sampled during the run (psutil, nvidia-smi); nothing is estimated.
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


def call(base, token, path, body=None, method="POST"):
    req = urllib.request.Request(base + "/api/torqva" + path, data=None if body is None else json.dumps(body).encode(), method=method,
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    return urllib.request.urlopen(req, timeout=300)


def chat(base, token, q, page, mode, **kw):
    t0 = time.perf_counter()
    first_byte = first_tok = None
    final = meta = None
    with call(base, token, "/copilot/chat", {"mode": mode, "page": page, "question": q, **kw}) as r:
        for line in r:
            if first_byte is None:
                first_byte = time.perf_counter() - t0
            if not line.strip():
                continue
            ev = json.loads(line)
            if ev["type"] == "token" and first_tok is None:
                first_tok = time.perf_counter() - t0
            elif ev["type"] == "meta":
                meta = ev
            elif ev["type"] == "final":
                final = ev
    total = time.perf_counter() - t0
    return {"q": q, "page": page, "mode": mode, "first_byte_s": round(first_byte or 0, 3), "first_token_s": None if first_tok is None else round(first_tok, 3), "total_s": round(total, 3),
            "path": (final or {}).get("fast_path") or ("model" if first_tok is not None else "fallback"), "fallback": (final or {}).get("fallback"),
            "backend_ms": (final or {}).get("timing_ms"), "prepare_ms": (meta or {}).get("prepare_ms"), "model": (meta or {}).get("model")}


class Sampler(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.stop = threading.Event()
        self.rows = []

    def run(self):
        import psutil
        while not self.stop.is_set():
            r = {"cpu": psutil.cpu_percent(interval=None), "ram_mb": psutil.virtual_memory().used / 2**20}
            try:
                o = subprocess.run(["nvidia-smi", "--query-gpu=utilization.gpu,memory.used", "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=4).stdout.split("\n")[0]
                r["gpu"], r["vram_mb"] = [float(x) for x in o.split(",")]
            except Exception:                                                                    # noqa: BLE001
                pass
            self.rows.append(r)
            self.stop.wait(0.5)

    def summary(self):
        g = lambda k: [r[k] for r in self.rows if k in r]                                       # noqa: E731
        return {k: {"mean": round(statistics.mean(v), 1), "peak": round(max(v), 1)} for k, v in (("cpu_pct", g("cpu")), ("ram_used_mb", g("ram_mb")), ("gpu_util_pct", g("gpu")), ("vram_used_mb", g("vram_mb"))) if v}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8012")
    ap.add_argument("--token", default="torqva-local-dev-token")
    ap.add_argument("--model", default="llama3.2:3b")
    a = ap.parse_args()
    base, tok = a.base, a.token
    # unload so the first model request is a true cold start
    body = json.dumps({"model": a.model, "prompt": "", "keep_alive": 0}).encode()
    urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:11434/api/generate", data=body, headers={"Content-Type": "application/json"}), timeout=60).read()
    time.sleep(2)
    out = {"direct": [], "model_cold": None, "model_warm": []}
    smp = Sampler()
    smp.start()
    for q, page, mode in (("What is the motor speed?", "live", "SIMULATION"), ("Is the ESP32 connected?", "device", "PHYSICAL"), ("Calculate the electrical power", "live", "SIMULATION"),
                          ("What is the motor efficiency?", "live", "PHYSICAL"), ("Set the speed to 2000 rpm", "overview", "PHYSICAL"), ("Explain this graph", "live", "PHYSICAL")):
        for _ in range(5):
            out["direct"].append(chat(base, tok, q, page, mode))
    pages = [("overview", "What is the overall condition, and what is missing?"), ("diagnostics", "Why is the anomaly detector in this state?"), ("predictions", "Explain the forecast status and its limits."),
             ("interventions", "Why is the top recommendation ranked first?"), ("tests", "Which hypothesis has the strongest evidence?"), ("recovery", "What is the recovery verdict and why?"),
             ("learning", "What evidence qualified for learning?"), ("evaluation", "What do these benchmark results cover?")]
    out["model_cold"] = chat(base, tok, *reversed(pages[0]), "SIMULATION") if False else chat(base, tok, pages[0][1], pages[0][0], "SIMULATION")
    for mode in ("SIMULATION", "PHYSICAL"):
        for page, q in pages:
            out["model_warm"].append(chat(base, tok, q, page, mode))
    smp.stop.set()
    smp.join(3)

    def stats(rows, key):
        v = sorted(r[key] for r in rows if r.get(key) is not None)
        return {"n": len(v), "median": v[len(v) // 2], "p90": v[min(len(v) - 1, int(0.9 * len(v)))], "max": v[-1]} if v else None
    mw = [r for r in out["model_warm"] if r["path"] == "model"]
    summary = {"direct_and_deterministic_total_s": stats(out["direct"], "total_s"), "direct_backend_ms": stats([{"v": (r["backend_ms"] or {}).get("total")} for r in out["direct"]], "v"),
               "model_cold_total_s": out["model_cold"]["total_s"], "model_cold_first_token_s": out["model_cold"]["first_token_s"],
               "model_warm_first_token_s": stats(mw, "first_token_s"), "model_warm_total_s": stats(out["model_warm"], "total_s"), "model_answers": len(mw), "evidence_fallbacks": sum(1 for r in out["model_warm"] if r["path"] != "model"),
               "prepare_ms": stats(out["model_warm"], "prepare_ms"), "resources_during_run": smp.summary(), "model": a.model}
    out["summary"] = summary
    (ROOT / "docs" / "reports" / "copilot_bench" / "api_latency.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
    print(json.dumps(summary, indent=1))
    for r in out["model_warm"]:
        print(r["mode"][:4], r["page"], r["path"], "first_tok", r["first_token_s"], "total", r["total_s"], "backend", r["backend_ms"])


if __name__ == "__main__":
    main()
