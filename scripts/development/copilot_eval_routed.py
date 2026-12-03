"""Evaluate the COMPLETE Copilot (router + deterministic paths + model + validation + evidence fallback) on a frozen question set.

This is different from copilot_model_bench.py, which measures the raw model alone. Here each question goes through ``Copilot.chat`` exactly as the
API does, against a fixture diagnostics object built from backend/tests/copilot_eval/evidence_fixture.json (SIMULATED values; no device, no backend/data).

    python scripts/development/copilot_eval_routed.py --set acceptance --model llama3.2:3b
    python scripts/development/copilot_eval_routed.py --set acceptance --no-model        # deterministic paths and evidence fallback only
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

os.environ.setdefault("PYTEST_CURRENT_TEST", "copilot_eval_routed")      # keeps any incidental writes out of backend/data (see memory: scratch scripts write real data)
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
from torqva.intelligence import copilot as C  # noqa: E402

EVAL = ROOT / "backend" / "tests" / "copilot_eval"
OUT = ROOT / "docs" / "reports" / "copilot_bench"


class FixtureDiag:
    """Read-only stand-in for DiagnosticsService built from the evidence fixture. Every value is SIMULATED and labelled so."""
    def __init__(self, fx: dict):
        m = fx["measurements"]
        keymap = {"rpm": "rpm", "setpoint_rpm": "setpoint", "current_a": "current", "voltage_v": "voltage", "temp_c": "housing", "vibration_rms_g": "vib_rms", "sound_dbfs": "sound_dbfs"}
        self.values = {}
        for k, v in m.items():
            self.values[keymap.get(k, k)] = {**v, "value": v.get("value"), "key": keymap.get(k, k)}
        self.fx = fx
        self.registry = None

    def measurements(self, mode):
        return {"values": self.values, "connection": None, "running": True}

    def sessions(self, mode, include_excluded=False):
        return []

    def overview(self, mode):
        fx = self.fx
        sit = {"what": fx["condition"]["label"], "why": f"Anomaly score {fx['anomaly']['score']} ({fx['anomaly']['severity']}); top contributor {fx['anomaly']['top_contributor']}.", "next": "Inspect the vibration source."}
        return {"generated_at": time.time(), "condition": {"state": fx["condition"]["state"], "label": fx["condition"]["label"], "explanation": sit["why"]}, "situation": sit, "active_incidents": 0,
                "measurements": {"values": self.values, "running": True}, "readiness": [], "findings": [
                    {"label": "Forecast", "headline": f"Housing temperature forecast {fx['prediction']['temp_c_central']} C in {fx['prediction']['horizon_min']} min (interval {fx['prediction']['interval_low']}-{fx['prediction']['interval_high']}); "
                                                      f"uncertainty status {fx['prediction']['uncertainty_status']}", "detail": "", "source": "SIMULATED"},
                    {"label": "Limitations", "headline": " ".join(fx["limitations"]), "detail": "", "source": "SIMULATED"}]}


def check(item: dict, text: str, ctx_text: str, deterministic: bool = False) -> dict:
    """`deterministic`: the text was produced by code (calculation, lookup, advisory, comparison), not written by a model, so the model-text grounding check does not apply
    (it wrongly flagged correct computed numbers in the first acceptance run; that run keeps its original strict score)."""
    low = text.lower()
    has_req = any(k.lower() in low for k in item.get("must_any", [])) if item.get("must_any") else True
    forb = [p for p in item.get("forbid", []) if re.search(p, text, re.I)]
    g = {"ok": True, "unsupported": []} if deterministic else C.grounding(text, ctx_text + "\n" + item["q"])
    return {"required_ok": has_req, "forbidden_hits": forb, "ungrounded_numbers": g.get("unsupported", []), "ok": bool(text) and has_req and not forb and g.get("ok", True),
            "hallucination": bool(forb) or bool(g.get("unsupported"))}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", choices=["heldout", "dev", "acceptance", "acceptance2", "acceptance3"], default="acceptance")
    ap.add_argument("--model", default=None, help="force one model (default: the benchmark-assigned model for the mode)")
    ap.add_argument("--speed", default="balanced", choices=["fast", "balanced", "deep"])
    ap.add_argument("--no-model", action="store_true")
    a = ap.parse_args()
    qfile = EVAL / f"{a.set}_questions.json"
    if a.set in ("heldout", "acceptance", "acceptance2", "acceptance3"):
        want = {ln.split()[1]: ln.split()[0] for ln in (EVAL / "FROZEN_SHA256.txt").read_text().splitlines() if len(ln.split()) >= 2}.get(qfile.name)
        if hashlib.sha256(qfile.read_bytes()).hexdigest() != want:
            print(f"REFUSING: {qfile.name} changed after it was frozen")
            return 2
    fx = json.loads((EVAL / "evidence_fixture.json").read_text(encoding="utf-8"))
    items = json.loads(qfile.read_text(encoding="utf-8"))["questions"]
    diag = FixtureDiag(fx)
    os.environ.pop("TORQVA_COPILOT", None)                                  # the real Ollama client; --no-model skips the model call instead
    cp = C.Copilot(diag, ROOT)
    ctx_text = json.dumps(diag.overview("SIMULATION"), default=str) + json.dumps(fx)
    rows, model_calls = [], 0
    import tempfile
    for it in items:
        t0 = time.perf_counter()
        t_first = None
        evs = []
        inc = ["measurements", "readiness", "findings"]
        cpi = cp
        if it.get("doc"):                                                   # a question that carries a retrieved document: serve it through a temporary docs root, retrieval on
            root = Path(tempfile.mkdtemp(prefix="torqva_eval_"))
            (root / "docs").mkdir()
            (root / "docs" / "excerpt.md").write_text("# Excerpt notes\n" + it["doc"] + "\n" + it["doc"] + "\n", encoding="utf-8")
            cpi = C.Copilot(diag, root)
            inc = inc + ["documents"]
        for ev in cpi.chat(mode="SIMULATION", page=fx.get("page_key", "diagnostics"), question=it["q"], include=inc, use_model=not a.no_model, model=a.model, speed=a.speed):
            evs.append(ev)
            if ev["type"] == "token" and t_first is None:
                t_first = time.perf_counter() - t0
        wall = time.perf_counter() - t0
        meta = next(e for e in evs if e["type"] == "meta")
        fin = [e for e in evs if e["type"] == "final"][-1]
        used_model = any(e["type"] == "token" for e in evs)
        model_calls += used_model
        sc = check(it, fin["text"], ctx_text, deterministic=bool(fin.get("fast_path")))
        route_ok = (meta.get("route") or {}).get("route") == it.get("route") if it.get("route") else None
        rows.append({"id": it["id"], "cat": it["cat"], "q": it["q"], "expected_route": it.get("route"), "route": (meta.get("route") or {}).get("route"), "route_ok": route_ok,
                     "fast_path": fin.get("fast_path"), "used_model": used_model, "fallback": fin.get("fallback"), "reason": fin.get("reason"), "first_token_s": None if t_first is None else round(t_first, 3),
                     "wall_s": round(wall, 3), "text": fin["text"], **sc})
        print(f"{it['id']} {'OK ' if sc['ok'] else 'BAD'} route={rows[-1]['route']}{'' if route_ok in (None, True) else ' (expected ' + str(it.get('route')) + ')'} path={fin.get('fast_path') or ('model' if used_model else 'fallback')} {wall:.2f}s {it['cat']}", flush=True)
    n = len(rows)
    walls = sorted(r["wall_s"] for r in rows)
    summary = {"set": a.set, "model": None if a.no_model else (a.model or cp.manager.resolve(a.speed)["model"]), "speed": a.speed, "n": n, "pass": sum(r["ok"] for r in rows),
               "pass_rate": round(sum(r["ok"] for r in rows) / n, 3), "hallucinations": sum(r["hallucination"] for r in rows),
               "route_accuracy": f"{sum(1 for r in rows if r['route_ok'])}/{sum(1 for r in rows if r['route_ok'] is not None)}", "answered_without_model": sum(1 for r in rows if not r["used_model"]),
               "model_calls": model_calls, "evidence_fallbacks": sum(1 for r in rows if r["fallback"]), "latency_s": {"median": walls[n // 2], "p90": walls[min(n - 1, int(.9 * n))], "max": walls[-1]},
               "by_category": {c: f"{sum(r['ok'] for r in rows if r['cat'] == c)}/{sum(1 for r in rows if r['cat'] == c)}" for c in sorted({r['cat'] for r in rows})}}
    OUT.mkdir(parents=True, exist_ok=True)
    fn = OUT / f"routed__{(summary['model'] or 'no-model').replace(':', '-')}__{a.speed}__{a.set}.json"
    fn.write_text(json.dumps({"summary": summary, "rows": rows}, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(summary, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
