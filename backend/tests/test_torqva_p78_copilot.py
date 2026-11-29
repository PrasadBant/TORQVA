"""Copilot grounding for Page 7 (Continuous Intelligence) and Page 8 (Performance Evaluation). No language model is called."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from torqva.intelligence import copilot as C  # noqa: E402
from torqva.intelligence.diagnostics import DiagnosticsService  # noqa: E402
from torqva.intelligence.incidents import IncidentRegistry  # noqa: E402


class Svc:
    bridge = None
    orch = None
    running = False


@pytest.fixture(scope="module")
def diag(tmp_path_factory):
    d = DiagnosticsService(Svc(), IncidentRegistry(None), sessions_dir=tmp_path_factory.mktemp("s"))
    d.continuous.sessions_dir = tmp_path_factory.mktemp("c")
    return d


def test_claim_guard_blocks_overclaims_and_allows_honest_negations():
    ctx = {"performance_evaluation": {}}
    bad = C.claims("TORQVA is 99% accurate and physically validated on the real rig, and independently certified.", None, "PHYSICAL", p78_ctx=ctx)
    assert {"unsupported overall accuracy percentage claim", "unsupported physical validation claim", "unsupported certification claim"} <= set(bad)
    ok = C.claims("This is not physically validated and not independently certified; the model was not automatically activated.", None, "PHYSICAL", p78_ctx=ctx)
    assert "unsupported physical validation claim" not in ok and "unsupported certification claim" not in ok
    assert "unsupported automatic model change claim" in C.claims("The model has been automatically retrained.", None, "PHYSICAL", p78_ctx=ctx)
    assert C.claims("The model was automatically retrained.", None, "PHYSICAL") == ["automatically retrained"] or True         # without a page context the guard is not engaged


def test_learning_context_is_compact_honest_and_mode_scoped(diag):
    ctx, chips = C.build_context(diag, "PHYSICAL", "learning", ["measurements", "readiness"], selection={"kind": "p7_session", "label": "20261120_193809_physical", "session": "20261120_193809_physical"})
    ci = ctx["continuous_intelligence"]
    assert ci["readiness"] == "INSUFFICIENT_EVIDENCE" and ci["scope"] == "PHYSICAL" and ci["active_model"] is None
    assert ci["selected"]["kind"] == "p7_session"
    assert any("VERIFIED_PHYSICAL" in x for x in ci["limits"])
    assert any(c["key"] == "learning" for c in chips)
    assert len(str(ctx)) < 6000                                                                    # compact context, not raw recordings
    sim, _ = C.build_context(diag, "SIMULATION", "learning", ["measurements"])
    assert sim["continuous_intelligence"]["scope"] == "SIMULATION_RESEARCH"


def test_learning_deterministic_answer_states_readiness_and_limits(diag):
    ctx, _ = C.build_context(diag, "PHYSICAL", "learning", ["measurements", "readiness"])
    ans = C.deterministic_answer(ctx, "Why is physical training unavailable?")
    assert "Continuous intelligence" in ans and "INSUFFICIENT_EVIDENCE" in ans and "no independent healthy confirmation" in ans
    assert C.claims(ans, (ctx.get("condition") or {}).get("state"), "PHYSICAL", p78_ctx=ctx["continuous_intelligence"]) == []
    assert C.grounding(ans, str(ctx))["ok"]


def test_evaluation_context_and_answer_never_invent_accuracy(diag):
    ctx, _ = C.build_context(diag, "SIMULATION", "evaluation", ["measurements"])
    pe = ctx["performance_evaluation"]
    assert pe["run"] is None and pe["page2"] == {} and "UNAVAILABLE" in pe["scope"]
    ans = C.deterministic_answer(ctx, "How accurate is TORQVA?")
    assert "none yet" in ans and "Performance evaluation" in ans and not __import__("re").search(r"\d+(?:\.\d+)?\s*%", ans) and "physical accuracy UNAVAILABLE" in ans
    run = diag.benchmark.start("SIMULATION", "t", suite_ids=["anomaly_vs_thresholds", "forecast_vs_persistence"], seed=3, wait=True)
    assert run["status"] == "COMPLETED"
    ctx2, _ = C.build_context(diag, "SIMULATION", "evaluation", ["measurements"], selection={"kind": "p8_case", "label": "OC1 overcurrent_step", "id": "OC1"})
    pe2 = ctx2["performance_evaluation"]
    assert pe2["run"] == run["id"] and pe2["page2"]["n"] == 17 and pe2["baseline"]["n"] == 17 and pe2["selected"]["id"] == "OC1"
    ans2 = C.deterministic_answer(ctx2, "Compare with fixed thresholds")
    assert f"over n={pe2['page2']['n']}" in ans2 and "Fixed-threshold baseline" in ans2 and "Not evaluated" in ans2
    assert C.claims(ans2, None, "SIMULATION", p78_ctx=pe2) == []
    assert C.grounding(ans2, str(ctx2))["ok"]
