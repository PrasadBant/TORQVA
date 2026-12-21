"""The Performance Evaluation suites must never write the real continuous-intelligence store (backend/data/continuous_intelligence.json).

Found in the Phase 2 audit: one ablation arm built ContinuousIntelligenceEngine(store_path=None), which outside pytest falls back to the real store, so a
Page 8 run on a live server activated a bench model in the PHYSICAL partition. Under pytest the PYTEST_CURRENT_TEST guard hid it, so this test checks the
source: every engine the suites construct gets an explicit, non-None store path.
"""
import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "torqva" / "intelligence"


def test_every_benchmark_continuous_engine_has_an_explicit_store():
    found = 0
    for name in ("bench_suites.py", "bench_harness.py", "benchmark.py"):
        tree = ast.parse((SRC / name).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", None)) == "ContinuousIntelligenceEngine":
                found += 1
                kw = {k.arg: k.value for k in node.keywords}
                assert "store_path" in kw, f"{name}:{node.lineno} builds the engine without a store_path"
                v = kw["store_path"]
                assert not (isinstance(v, ast.Constant) and v.value is None), f"{name}:{node.lineno} passes store_path=None (falls back to backend/data)"
    assert found >= 3
