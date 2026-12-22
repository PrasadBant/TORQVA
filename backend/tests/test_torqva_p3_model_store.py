"""Phase 3 reliability of the lazy live-detector store: recovery after failure, an unusable cache directory, and memory that stays bounded however many supply
voltages scenarios ask for. The fit is a fast stand-in; cache corruption and single-fit concurrency are covered by test_torqva_p2c_model_store.py."""
from __future__ import annotations

import threading

import pytest

from torqva import sim_model_store as S
from test_torqva_p2c_model_store import _patch_fit, cache  # noqa: F401


def test_a_failed_fit_recovers_on_the_next_request_and_the_state_follows(cache, monkeypatch):  # noqa: F811
    m, calls = S.LiveFitManager(), []
    _patch_fit(monkeypatch, calls, fail=True)
    with pytest.raises(S.ModelUnavailable):
        m.get(12.0)
    assert m.status()["state"] == "failed" and not m.is_ready(12.0)
    _patch_fit(monkeypatch, calls)
    m.get(12.0)
    st = m.status()
    assert st["state"] == "ready" and st["models"][0]["error"] is None and m.is_ready(12.0) and calls == [12.0, 12.0]


def test_an_unwritable_cache_directory_costs_the_cache_never_the_model(tmp_path, monkeypatch):
    blocker = tmp_path / "not_a_directory"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setenv("TORQVA_SIM_MODEL_CACHE", str(blocker))
    calls, m = [], S.LiveFitManager()
    _patch_fit(monkeypatch, calls)
    assert m.get(12.0)[2]["supply_v"] == 12.0 and m.status()["state"] == "ready"
    m.get(12.0)
    assert calls == [12.0]


def test_a_cache_write_that_cannot_replace_the_file_leaves_no_temporary_file(cache, monkeypatch):  # noqa: F811
    calls, m = [], S.LiveFitManager()
    _patch_fit(monkeypatch, calls)

    def busy(*a, **k):
        raise PermissionError("the target is held by another process")
    monkeypatch.setattr(S.os, "replace", busy)
    m.get(12.0)
    assert m.status()["state"] == "ready" and list(cache.iterdir()) == []


def test_many_different_supplies_do_not_grow_memory_without_bound(cache, monkeypatch):  # noqa: F811
    calls, m = [], S.LiveFitManager()
    _patch_fit(monkeypatch, calls)
    for i in range(40):                                            # an operator may run a scenario at any supply from 6 to 26 V
        m.get(6.0 + i * 0.25)
    assert len(m._mem) <= 8 and len(m.status()["models"]) <= 8
    assert m.is_ready(6.0 + 39 * 0.25) and not m.is_ready(6.0)
    n = len(calls)
    m.get(6.0)                                                     # dropped from memory: loaded from the disk cache, not fitted again
    assert len(calls) == n and m.is_ready(6.0)


def test_a_fit_in_progress_is_never_dropped_to_make_room(cache, monkeypatch):  # noqa: F811
    from torqva.analysis import sim_evaluation as se
    release, started, calls = threading.Event(), threading.Event(), []
    _patch_fit(monkeypatch, calls)
    fast = se.fit_live_bench_models

    def slow_for_one(**kw):
        if kw["supply_v"] == 25.0:
            started.set()
            release.wait(20)
        return fast(**kw)
    monkeypatch.setattr(se, "fit_live_bench_models", slow_for_one)
    m = S.LiveFitManager()
    t = threading.Thread(target=m.get, args=(25.0,))
    t.start()
    assert started.wait(20)
    for i in range(12):
        m.get(6.0 + i)
    assert m.status()["state"] == "fitting"
    release.set()
    t.join(20)
    assert m.is_ready(25.0) and calls.count(25.0) == 1
