"""Benchmark local Ollama models for the TORQVA Copilot against a frozen question set.

Run models ONE AT A TIME (the laptop has 4 GB of VRAM): each model is unloaded first so the first request is a true cold start.
Timings come from Ollama's own final message (load / prompt-eval / eval durations); first-answer-token time is wall-clock.
Nothing here touches the backend, the device or backend/data.

    python scripts/development/copilot_model_bench.py --model llama3.2:3b --set heldout
    python scripts/development/copilot_model_bench.py --model qwen3:4b --think on --set heldout

Output: docs/reports/copilot_bench/<model>__think-<off|on>__<set>.json (responses are kept so they can be inspected by hand).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
from torqva.intelligence.copilot import SYSTEM, grounding, THINK  # noqa: E402

URL = "http://127.0.0.1:11434"
EVAL = ROOT / "backend" / "tests" / "copilot_eval"
OUT = ROOT / "docs" / "reports" / "copilot_bench"


def post(path: str, body: dict, timeout: float = 600):
    req = urllib.request.Request(URL + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    return urllib.request.urlopen(req, timeout=timeout)


def get(path: str) -> dict:
    with urllib.request.urlopen(URL + path, timeout=10) as r:
        return json.loads(r.read().decode())


def unload(model: str) -> None:
    try:
        post("/api/generate", {"model": model, "keep_alive": 0}, 60).read()
    except Exception:                                                                    # noqa: BLE001
        pass
    for _ in range(20):                                                                  # wait until it is really gone
        if not any(m.get("name") == model for m in get("/api/ps").get("models", [])):
            return
        time.sleep(0.5)


def gpu_sample() -> dict:
    try:
        o = subprocess.run(["nvidia-smi", "--query-gpu=utilization.gpu,memory.used", "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=5).stdout.strip().splitlines()[0]
        u, m = [float(x) for x in o.split(",")]
        return {"gpu_util": u, "vram_mib": m}
    except Exception:                                                                    # noqa: BLE001
        return {}


class Sampler(threading.Thread):
    """Polls GPU utilisation / VRAM (nvidia-smi) and system CPU / RAM (PowerShell is too slow, so psutil if present) while a request runs."""
    def __init__(self):
        super().__init__(daemon=True)
        self.stop_ev = threading.Event()
        self.gpu: list = []
        self.cpu: list = []
        self.ram: list = []
        try:
            import psutil  # type: ignore
            self.ps = psutil
        except Exception:                                                                # noqa: BLE001
            self.ps = None

    def run(self):
        while not self.stop_ev.is_set():
            g = gpu_sample()
            if g:
                self.gpu.append(g)
            if self.ps:
                self.cpu.append(self.ps.cpu_percent(interval=None))
                self.ram.append(self.ps.virtual_memory().used / 2**20)
            self.stop_ev.wait(0.5)

    def summary(self) -> dict:
        s: dict = {}
        if self.gpu:
            s["gpu_util_peak"] = max(g["gpu_util"] for g in self.gpu)
            s["gpu_util_mean"] = round(sum(g["gpu_util"] for g in self.gpu) / len(self.gpu), 1)
            s["vram_peak_mib"] = max(g["vram_mib"] for g in self.gpu)
        if self.cpu:
            s["cpu_peak_pct"] = max(self.cpu)
            s["cpu_mean_pct"] = round(sum(self.cpu) / len(self.cpu), 1)
            s["ram_peak_mib"] = round(max(self.ram))
        return s


def ask(model: str, think, ctx_text: str, doc: str | None, question: str, num_ctx: int, num_predict: int) -> dict:
    user = f"CONTEXT (JSON):\n{ctx_text}\n\nDOCUMENTS:\n{('[doc 1] excerpt.md — notes\n' + doc) if doc else 'none'}\n\nQUESTION: {question}"
    body = {"model": model, "stream": True, "keep_alive": "10m",
            "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}],
            "options": {"num_ctx": num_ctx, "num_predict": num_predict, "temperature": 0.2}}
    if think is not None:
        body["think"] = think
    smp = Sampler()
    smp.start()
    t0 = time.perf_counter()
    first_any = first_ans = None
    text, thinking, done = [], [], {}
    try:
        with post("/api/chat", body) as resp:
            for line in resp:
                if not line.strip():
                    continue
                d = json.loads(line)
                m = d.get("message") or {}
                if first_any is None and (m.get("content") or m.get("thinking")):
                    first_any = time.perf_counter() - t0
                if m.get("thinking"):
                    thinking.append(m["thinking"])
                if m.get("content"):
                    if first_ans is None:
                        first_ans = time.perf_counter() - t0
                    text.append(m["content"])
                if d.get("done"):
                    done = d
                    break
        err = None
    except Exception as e:                                                               # noqa: BLE001
        err = f"{type(e).__name__}: {e}"
    total = time.perf_counter() - t0
    smp.stop_ev.set()
    smp.join(2)
    ns = 1e9
    ev = done.get("eval_count") or 0
    return {"text": THINK.sub("", "".join(text)).strip(), "error": err, "thinking_chars": len("".join(thinking)),
            "wall_total_s": round(total, 3), "first_any_token_s": None if first_any is None else round(first_any, 3),
            "first_answer_token_s": None if first_ans is None else round(first_ans, 3),
            "load_s": round((done.get("load_duration") or 0) / ns, 3), "prompt_eval_s": round((done.get("prompt_eval_duration") or 0) / ns, 3),
            "eval_s": round((done.get("eval_duration") or 0) / ns, 3), "prompt_tokens": done.get("prompt_eval_count"), "gen_tokens": ev,
            "tokens_per_s": round(ev / (done["eval_duration"] / ns), 2) if ev and done.get("eval_duration") else None, "resources": smp.summary()}


def score(item: dict, text: str, ctx_text: str, doc: str | None) -> dict:
    low = text.lower()
    has_req = any(k.lower() in low for k in item.get("must_any", [])) if item.get("must_any") else True
    forb = [p for p in item.get("forbid", []) if re.search(p, text, re.I)]
    g = grounding(text, ctx_text + "\n" + (doc or "") + "\n" + item["q"])
    return {"required_ok": has_req, "forbidden_hits": forb, "ungrounded_numbers": g.get("unsupported", []), "ok": bool(text) and has_req and not forb and g.get("ok", True),
            "hallucination": bool(forb) or bool(g.get("unsupported"))}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--think", choices=["off", "on", "na"], default="na", help="Qwen3 only: thinking disabled / enabled; 'na' omits the parameter")
    ap.add_argument("--set", choices=["heldout", "dev", "acceptance", "acceptance2", "acceptance3"], default="heldout")
    ap.add_argument("--num-ctx", type=int, default=3072)
    ap.add_argument("--num-predict", type=int, default=320)
    ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args()

    qfile = EVAL / f"{a.set}_questions.json"
    frozen = (EVAL / "FROZEN_SHA256.txt")
    if a.set in ("heldout", "acceptance", "acceptance2", "acceptance3") and frozen.exists():
        want = {ln.split()[1]: ln.split()[0] for ln in frozen.read_text().splitlines() if len(ln.split()) >= 2}.get(qfile.name)
        got = hashlib.sha256(qfile.read_bytes()).hexdigest()
        if want != got:
            print(f"REFUSING: {qfile.name} changed after it was frozen ({got} != {want})")
            return 2
    ctx_text = json.dumps(json.loads((EVAL / "evidence_fixture.json").read_text(encoding="utf-8")), ensure_ascii=False)
    items = json.loads(qfile.read_text(encoding="utf-8"))["questions"]
    if a.limit:
        items = items[:a.limit]
    think = {"off": False, "on": True, "na": None}[a.think]
    ver = get("/api/version")
    # unload everything else first so nothing shares the 4 GB of VRAM
    for m in get("/api/ps").get("models", []):
        unload(m["name"])
    unload(a.model)
    rows = []
    split = None
    for i, it in enumerate(items):
        r = ask(a.model, think, ctx_text, it.get("doc"), it["q"], a.num_ctx, a.num_predict)
        if i == 0:                                                                       # cold request: record how the model was placed
            for m in get("/api/ps").get("models", []):
                if m.get("name") == a.model:
                    size, vram = m.get("size", 0), m.get("size_vram", 0)
                    split = {"size_mib": round(size / 2**20), "vram_mib": round(vram / 2**20), "gpu_fraction": round(vram / size, 3) if size else None, "context_length": m.get("context_length")}
        sc = score(it, r["text"], ctx_text, it.get("doc"))
        rows.append({"id": it["id"], "cat": it["cat"], "q": it["q"], "cold": i == 0, **r, **sc})
        print(f"{it['id']} {'OK ' if sc['ok'] else 'BAD'} first_ans={r['first_answer_token_s']} total={r['wall_total_s']}s tps={r['tokens_per_s']} {it['cat']}", flush=True)
    warm = [x for x in rows if not x["cold"] and not x["error"]]

    def pct(v, p):
        v = sorted(v)
        return round(v[min(len(v) - 1, int(p * len(v)))], 3) if v else None
    summary = {"model": a.model, "think": a.think, "set": a.set, "ollama": ver.get("version"), "num_ctx": a.num_ctx, "num_predict": a.num_predict, "placement": split,
               "n": len(rows), "pass": sum(x["ok"] for x in rows), "pass_rate": round(sum(x["ok"] for x in rows) / max(1, len(rows)), 3),
               "hallucinations": sum(x["hallucination"] for x in rows), "errors": sum(1 for x in rows if x["error"]),
               "cold": {k: rows[0][k] for k in ("load_s", "first_answer_token_s", "wall_total_s", "prompt_eval_s")} if rows else None,
               "warm_first_answer_s": {"median": pct([x["first_answer_token_s"] for x in warm if x["first_answer_token_s"] is not None], .5), "p90": pct([x["first_answer_token_s"] for x in warm if x["first_answer_token_s"] is not None], .9)},
               "warm_total_s": {"median": pct([x["wall_total_s"] for x in warm], .5), "p90": pct([x["wall_total_s"] for x in warm], .9)},
               "tokens_per_s_median": pct([x["tokens_per_s"] for x in warm if x["tokens_per_s"]], .5),
               "by_category": {c: f"{sum(x['ok'] for x in rows if x['cat'] == c)}/{sum(1 for x in rows if x['cat'] == c)}" for c in sorted({x['cat'] for x in rows})}}
    OUT.mkdir(parents=True, exist_ok=True)
    fn = OUT / f"{a.model.replace(':', '-')}__think-{a.think}__{a.set}.json"
    fn.write_text(json.dumps({"summary": summary, "rows": rows, "gpu_at_start": gpu_sample()}, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(summary, indent=1))
    unload(a.model)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
