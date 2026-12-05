"""Copilot latency, cold / warm / end to end, for the questions that actually reach the language model (live diagnostics).

The evaluation sets (copilot_eval.py) are answered mostly without the model, so they say little about model latency. This probe asks a fixed list of live-state questions:
  * in process, through Copilot.chat (the generator the API streams from): time to first token and total time;
  * through the real HTTP route with FastAPI's TestClient (auth, JSON, the streamed body parsed line by line): the end-to-end time a browser's request would see.
The model is unloaded first so the first answer is a true cold start. SIMULATION mode, simulated measurements: this measures speed, not answer quality.
usage: python scripts/development/copilot_latency.py [--backend DIR] [--model-name NAME] [--repeats 3] [--simulate] [--out FILE]
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
QUESTIONS = ["Why is the vibration changing?", "Is the motor condition normal right now?", "What should I check next?", "Explain the current housing temperature trend.",
             "Is anything wrong with the supply voltage?", "Summarise the present state of the rig."]


def p95(xs):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(0.95 * (len(xs) - 1))))] if xs else None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--backend", default=str(REPO / "backend"))
    ap.add_argument("--model-name", default=None)
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--simulate", action="store_true", help="start a simulated imbalance scenario first (in the in-process service and in the app's own service)")
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    os.environ["PYTEST_CURRENT_TEST"] = "copilot_latency"
    for k in ("TORQVA_SESSIONS_DIR", "TORQVA_DATA_DIR", "TORQVA_RECORDINGS_DIR"):
        os.environ[k] = tempfile.mkdtemp(prefix="torqva-coplat-")
    os.environ.setdefault("TORQVA_TOKENS", json.dumps([{"sha256": __import__("hashlib").sha256(b"latency-probe").hexdigest(), "user": "probe", "role": "viewer"}]))
    sys.path.insert(0, a.backend)
    sys.path.insert(0, str(Path(a.backend)))
    from torqva.service import SimulationService                              # noqa: E402

    svc = SimulationService()
    cp = svc.copilot
    cp.docs.root = REPO
    cp.docs.build()
    sys.path.insert(0, str(REPO / "scripts" / "development"))
    from copilot_eval import unload                                           # noqa: E402
    st = cp.manager.resolve(None, a.model_name) if cp.real_client else {}
    model = st.get("model") or a.model_name
    if not model:
        print(json.dumps({"error": "no local model available"}))
        return 1
    if a.simulate:                                                            # a running simulated scenario, so the live questions have measurements to be about
        svc.start("imbalance", 0.8, None, 42, setpoint_rpm=1800, inject_after_s=15)
        time.sleep(25)
    unload(model)
    time.sleep(2)
    rows = []
    for rep in range(a.repeats):
        for q in QUESTIONS:
            t0 = time.perf_counter()
            first = None
            final = None
            for ev in cp.chat(mode="SIMULATION", page="overview", question=q, include=["measurements", "findings", "documents"], use_model=True, model=a.model_name):
                if ev.get("type") == "token" and first is None:
                    first = (time.perf_counter() - t0) * 1000
                elif ev.get("type") == "final":
                    final = ev
            rows.append({"stage": "in_process", "cold": not rows, "q": q, "first_token_ms": round(first, 1) if first else None, "total_ms": round((time.perf_counter() - t0) * 1000, 1),
                         "path": (final or {}).get("fast_path") or ("fallback" if (final or {}).get("fallback") else "model"), "fallback": bool((final or {}).get("fallback")), "reason": ((final or {}).get("reason") or "")[:200]})
    try:
        from fastapi.testclient import TestClient                             # noqa: E402
        import main as app_main                                               # noqa: E402
        if a.simulate:
            app_main._torqva_service.start("imbalance", 0.8, None, 42, setpoint_rpm=1800, inject_after_s=15)
            time.sleep(25)
        client = TestClient(app_main.app)
        hdr = {"Authorization": "Bearer latency-probe"}
        for rep in range(a.repeats):
            for q in QUESTIONS:
                t0 = time.perf_counter()
                r = client.post("/api/torqva/copilot/chat", json={"mode": "SIMULATION", "question": q, "page": "overview", "use_model": True}, headers=hdr)
                lines = [json.loads(x) for x in r.text.splitlines() if x.strip()]
                fin = [e for e in lines if e.get("type") == "final"]
                rows.append({"stage": "http_end_to_end", "q": q, "status": r.status_code, "total_ms": round((time.perf_counter() - t0) * 1000, 1), "path": (fin[-1].get("fast_path") if fin else None) or ("fallback" if fin and fin[-1].get("fallback") else "model")})
    except Exception as e:                                                    # noqa: BLE001
        rows.append({"stage": "http_end_to_end", "error": repr(e)[:300]})

    def summ(stage, warm_only):
        xs = [r["total_ms"] for r in rows if r.get("stage") == stage and "total_ms" in r and not (warm_only and r.get("cold")) and r.get("path") == "model"]
        ft = [r["first_token_ms"] for r in rows if r.get("stage") == stage and r.get("first_token_ms") and not (warm_only and r.get("cold")) and r.get("path") == "model"]
        return {"n": len(xs), "total_median_ms": round(statistics.median(xs), 1) if xs else None, "total_p95_ms": round(p95(xs), 1) if xs else None,
                "first_token_median_ms": round(statistics.median(ft), 1) if ft else None}

    out = {"model": model, "repeats": a.repeats, "questions": len(QUESTIONS), "cold_first_answer": next((r for r in rows if r.get("cold")), None),
           "in_process_warm": summ("in_process", True), "http_end_to_end": summ("http_end_to_end", False),
           "paths": {p: sum(1 for r in rows if r.get("path") == p) for p in {r.get("path") for r in rows}},
           "note": "Only answers that came from the model are counted in the medians; fallbacks (the validator rejecting the model text, or the slot being busy) are listed under 'paths'. SIMULATION data, speed only."}
    if a.out:
        Path(a.out).write_text(json.dumps({**out, "rows": rows}, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(out, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
