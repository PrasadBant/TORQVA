"""Latency work of Phase 3b: every shortcut returns exactly what the original computation returns, and new data is computed afresh."""
import copy
import io
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from torqva.analysis import workbench as wb
from torqva.analysis.diagnostics import DiagnosticsModel
from torqva.analysis.hypotheses import HYPS, Posterior
from torqva.intelligence import investigation as inv
from torqva.intelligence.incidents import IncidentRegistry
from torqva.intelligence.snapshots import clone, write_json_atomic
from torqva.models.schemas import Hypothesis
from torqva.service import SimulationService


def posterior(a="imbalance", b="looseness", pa=0.5, ood=False):
    probs = {h: 0.0 for h in HYPS}
    probs[Hypothesis(a)], probs[Hypothesis(b)] = pa, 1.0 - pa
    return Posterior(probs, 15, ood)


@pytest.fixture(scope="module")
def svc():
    return SimulationService()


def start(svc, fault=None):
    svc.start(fault, 0.6, None, 4, 1500, 5)


def both_plans(o):
    return wb.plan(o, inv.info_gain_memo(o.dm), o.hm), wb.plan(o, o.dm, o.hm)


def assert_same_plan(svc):
    o = svc.orch
    for _ in range(2):                                   # the second pass is answered from the memo
        fast, plain = both_plans(o)
        assert json.dumps(fast, sort_keys=True, default=str) == json.dumps(plain, sort_keys=True, default=str)


def test_plan_is_identical_for_empty_running_faulted_and_reset_runs(svc):
    start(svc)
    assert_same_plan(svc)                                # nothing measured yet
    svc.step(20)
    assert_same_plan(svc)                                # running
    start(svc, "imbalance")
    svc.step(60)
    assert_same_plan(svc)                                # fault injected
    keep = svc.orch.post
    try:
        for post in (posterior(), posterior(pa=0.8), posterior(ood=True)):
            svc.orch.post = post
            assert_same_plan(svc)
    finally:
        svc.orch.post = keep
    svc.clock_command("reset")
    assert_same_plan(svc)                                # after reset


def test_empty_run_has_no_plan_to_cache():
    s = SimulationService()
    assert s.orch is None
    assert s.diagnostics.investigation._discrimination_plan("SIMULATION", [], {}) == []


def test_new_posterior_and_new_model_are_computed_afresh(svc, monkeypatch):
    start(svc)
    dm = svc.orch.dm
    test = next(iter(dm.models))
    inv._gain_memo.clear()
    calls = []
    real = DiagnosticsModel.expected_info_gain
    monkeypatch.setattr(DiagnosticsModel, "expected_info_gain", lambda self, *a, **k: calls.append(1) or real(self, *a, **k))
    memo = inv.info_gain_memo(dm)
    assert memo.expected_info_gain(posterior(), test) == real(dm, posterior(), test)
    memo.expected_info_gain(posterior(), test)
    assert len(calls) == 1
    for changed in (posterior(pa=0.7), posterior(ood=True), posterior("imbalance", HYPS[-1].value)):
        assert memo.expected_info_gain(changed, test) == real(dm, changed, test)
    assert len(calls) == 4
    refit = copy.deepcopy(dm)                             # another model: same version number, other signature objects
    for h in refit.models[test].mu:
        refit.models[test].mu[h] = refit.models[test].mu[h] * 1.5
    assert inv.info_gain_memo(refit).expected_info_gain(posterior(), test) == real(refit, posterior(), test)
    assert len(calls) == 5
    monkeypatch.setattr(dm, "version", dm.version + 1)
    memo.expected_info_gain(posterior(), test)
    assert len(calls) == 6
    for i in range(1, 80):
        memo.expected_info_gain(posterior(pa=i / 100), test, n_mc=1)
    assert len(inv._gain_memo) <= inv._GAIN_MEMO_SIZE


@pytest.mark.parametrize("indent", [None, 2])
def test_store_text_is_what_json_dump_wrote(tmp_path, indent):
    data = {"a": [1.5, float("nan"), -0.0, None, True, "µ °C \u2028"], "b": {"c": (1, 2), "p": Path("x")}, "d": {}, "e": 10**20}
    old = io.StringIO()
    json.dump(data, old, indent=indent, separators=None if indent else (",", ":"), default=str)
    assert write_json_atomic(tmp_path / "s.json", data, indent=indent)
    assert (tmp_path / "s.json").read_text(encoding="utf-8") == old.getvalue()


def test_incident_list_is_complete_private_and_shows_new_data():
    reg = IncidentRegistry()

    def signal(sig, summary):
        reg.signal("SIMULATION", sig, session="S1", severity="warn", state="DETECTED", title="t " + sig, summary=summary,
                   evidence={"kind": "k", "source": "SIMULATED", "key": summary, "summary": summary, "data": {"n": [1]}}, links={"l": sig})

    assert reg.list("SIMULATION") == []
    signal("a", "one")
    rows = reg.list("SIMULATION")
    stored = next(iter(reg._inc.values()))
    want = {k: copy.deepcopy(v) for k, v in stored.items() if k not in ("evidence", "events", "notes") and not k.startswith("_")}
    want.update(n_evidence=len(stored["evidence"]), n_events=len(stored["events"]), n_notes=len(stored["notes"]))
    assert rows == [want]
    rows[0]["links"]["l"] = "changed by a caller"
    assert reg.list("SIMULATION")[0]["links"]["l"] == "a"
    signal("b", "two")
    assert len(reg.list("SIMULATION")) == 2


def test_clone_of_a_real_recovery_payload_is_the_deepcopy_of_it(svc):
    start(svc, "imbalance")
    svc.step(60)
    payload = svc.diagnostics.recovery.evaluate("SIMULATION", force=True)
    fast, plain = clone(payload), copy.deepcopy(payload)
    assert json.dumps(fast, default=str) == json.dumps(plain, default=str)
    assert fast is not payload
