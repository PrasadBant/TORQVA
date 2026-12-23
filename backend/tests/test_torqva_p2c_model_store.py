"""Task A (Phase 2 final corrections): nothing is fitted at boot; the live detector is fitted lazily, once per key, cached on disk under a versioned key, and its
state is reported. The fit itself is replaced by a fast stand-in (a real, unfitted AdaptiveBaselineDetector and ThermalTracker) except in one real small fit."""
import ast
import hashlib
import json
import pickle
import threading
import time
from pathlib import Path

import pytest

from torqva import sim_model_store as S
from torqva.analysis.detection import ThermalTracker
from torqva.research.c1_robust import AdaptiveBaselineDetector

ROOT = Path(__file__).resolve().parents[2]


def _fake_fit_factory(calls, delay=0.0, fail=False):
    def fake(*, supply_v=12.0, speeds=(), seeds=(), duration_s=0, thermal="fit"):
        calls.append(supply_v)
        if delay:
            time.sleep(delay)
        if fail:
            raise RuntimeError("boom")
        return AdaptiveBaselineDetector(), ThermalTracker(), {"supply_v": float(supply_v), "fitted_on": "simulation only (stand-in)", "fit_source": "healthy scenario runs"}
    return fake


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setenv("TORQVA_SIM_MODEL_CACHE", str(tmp_path / "cache"))
    return tmp_path / "cache"


def _patch_fit(monkeypatch, calls, **kw):
    from torqva.analysis import sim_evaluation as se
    monkeypatch.setattr(se, "fit_live_bench_models", _fake_fit_factory(calls, **kw))


def test_a_fresh_manager_reports_not_initialised_and_fits_nothing():
    m = S.LiveFitManager()
    st = m.status()
    assert st["state"] == "not_initialised" and st["models"] == []


def test_second_process_loads_the_cache_instead_of_fitting(cache, monkeypatch):
    calls = []
    _patch_fit(monkeypatch, calls)
    a = S.LiveFitManager()
    a.get(12.0)
    assert calls == [12.0]
    assert a.status()["models"][0]["source"] == "fit" and list(cache.glob("live_fit_*.bin"))
    b = S.LiveFitManager()                               # a new process: empty memory, same disk
    det, tt, info = b.get(12.0)
    assert calls == [12.0], "the cached model must not be refitted"
    assert b.status()["state"] == "ready" and b.status()["models"][0]["source"] == "cache" and info["supply_v"] == 12.0


@pytest.mark.parametrize("what", ["code", "engine", "feature_contract"])
def test_any_change_of_the_key_invalidates_the_cache(cache, monkeypatch, what):
    calls = []
    _patch_fit(monkeypatch, calls)
    S.LiveFitManager().get(12.0)
    if what == "code":
        monkeypatch.setattr(S, "fit_code_hash", lambda: "a-different-fitting-source")
    else:
        real = S._versions()
        monkeypatch.setattr(S, "_versions", lambda: {**real, ("engine" if what == "engine" else "feature_contract"): "changed"})
    S.LiveFitManager().get(12.0)
    assert calls == [12.0, 12.0], f"a changed {what} must refit"


def test_a_different_supply_or_fit_configuration_is_a_different_model(cache, monkeypatch):
    calls = []
    _patch_fit(monkeypatch, calls)
    m = S.LiveFitManager()
    m.get(12.0)
    m.get(13.4)
    m.get(12.0, seeds=(0, 1))
    m.get(12.0, duration_s=300)
    m.get(12.0, thermal="off")
    assert len(calls) == 5 and len(m.status()["models"]) == 5


def test_a_corrupt_or_foreign_cache_file_is_refitted_never_used(cache, monkeypatch):
    calls = []
    _patch_fit(monkeypatch, calls)
    S.LiveFitManager().get(12.0)
    f = next(cache.glob("live_fit_*.bin"))
    good = f.read_bytes()
    head, _, payload = good.partition(b"\n")
    cases = {"truncated": good[:-20], "flipped": head + b"\n" + payload[:-3] + bytes([payload[-3] ^ 0xFF]) + payload[-2:], "garbage_header": b"not json\n" + payload, "empty": b""}

    class Evil:
        def __reduce__(self):
            return (__import__("os").system, ("echo pwned",))
    evil = pickle.dumps(Evil(), protocol=4)
    h = json.loads(head)
    h["payload_sha256"], h["payload_bytes"] = hashlib.sha256(evil).hexdigest(), len(evil)
    cases["valid_hash_forbidden_class"] = json.dumps(h, sort_keys=True).encode() + b"\n" + evil
    for name, blob in cases.items():
        f.write_bytes(blob)
        before = len(calls)
        S.LiveFitManager().get(12.0)
        assert len(calls) == before + 1, f"{name}: a damaged cache entry must be refitted"
        assert S.read_cache(f, S.fit_key(12.0, *_default_cfg())) is not None, f"{name}: the refit must rewrite a valid entry"


def _default_cfg():
    from torqva.analysis import sim_evaluation as se
    return se.LIVE_FIT_SPEEDS_RPM, se.LIVE_FIT_SEEDS, se.LIVE_FIT_DURATION_S, "fit"


def test_concurrent_first_requests_train_once(cache, monkeypatch):
    calls = []
    _patch_fit(monkeypatch, calls, delay=0.4)
    m = S.LiveFitManager()
    out = []
    ts = [threading.Thread(target=lambda: out.append(m.get(12.0))) for _ in range(6)]
    [t.start() for t in ts]
    time.sleep(0.15)
    assert m.status()["state"] == "fitting"
    [t.join() for t in ts]
    assert calls == [12.0] and len(out) == 6 and all(o is out[0] for o in out)


def test_a_failed_fit_is_reported_and_never_replaced(cache, monkeypatch):
    calls = []
    _patch_fit(monkeypatch, calls, fail=True)
    m = S.LiveFitManager()
    with pytest.raises(S.ModelUnavailable):
        m.get(12.0)
    st = m.status()
    assert st["state"] == "failed" and "boom" in st["models"][0]["error"]
    assert not list(cache.glob("live_fit_*.bin")), "a failed fit leaves no cache entry"


def test_no_cache_directory_means_a_memory_cache_only(monkeypatch):
    monkeypatch.delenv("TORQVA_SIM_MODEL_CACHE", raising=False)
    monkeypatch.delenv("TORQVA_DATA_DIR", raising=False)
    from torqva import storage_paths
    monkeypatch.setattr(storage_paths, "_app_data_dir", None)
    assert S.cache_dir() is None
    calls = []
    _patch_fit(monkeypatch, calls)
    m = S.LiveFitManager()
    m.get(12.0)
    m.get(12.0)
    assert calls == [12.0]


def test_one_real_small_fit_round_trips_through_the_cache_and_scores_identically(cache):
    """A real (not stand-in) fit: small configuration, then a second manager loads it from disk; both detectors score a window identically."""
    from torqva.analysis import sim_evaluation as se
    cfg = dict(speeds=(1050.0,), seeds=(0,), duration_s=90)
    a = S.LiveFitManager()
    det_a, tt_a, info_a = a.get(12.0, **cfg)
    b = S.LiveFitManager()
    det_b, tt_b, info_b = b.get(12.0, **cfg)
    assert b.status()["models"][0]["source"] == "cache"
    assert det_a.coverage() == det_b.coverage() and info_a == info_b and (tt_a.a, tt_a.b) == (tt_b.a, tt_b.b)


def test_nothing_is_fitted_at_boot_main_has_no_warm_up_and_the_service_fits_nothing_on_construction(monkeypatch, tmp_path):
    src = (ROOT / "backend" / "main.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    lifespan = next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "lifespan")
    called = {n.func.attr for n in ast.walk(lifespan) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
    assert not ({"warm_up", "warm_models", "_ensure_models", "_models_for"} & called), called
    import torqva.service as svc_mod
    fresh = S.LiveFitManager()
    monkeypatch.setattr(svc_mod, "_LIVE_FITS", fresh)
    svc = svc_mod.SimulationService(store=str(tmp_path / "s.db"))
    time.sleep(0.2)
    assert fresh.status()["state"] == "not_initialised" and svc._models is None
    assert svc.model_status()["state"] == "not_initialised" and svc.model_status()["physical_mode_fits_models"] is False


def test_a_start_with_no_model_reports_unavailable_and_runs_no_pipeline(cache, monkeypatch, tmp_path):
    import torqva.service as svc_mod
    fresh = S.LiveFitManager()
    monkeypatch.setattr(svc_mod, "_LIVE_FITS", fresh)
    from torqva.analysis import sim_evaluation as se
    monkeypatch.setattr(se, "fit_live_bench_models", _fake_fit_factory([], fail=True))
    monkeypatch.setattr(svc_mod.SimulationService, "_ensure_models", lambda self: (None, None, None, None, None, None))
    svc = svc_mod.SimulationService(store=str(tmp_path / "s.db"))
    sc = {"schema": "torqva.sim.scenario/1", "id": "x", "name": "x", "engine": "bench_12v", "seed": 1, "duration_s": 30, "initial": {},
          "stages": [{"at_s": 0, "command": "SET_SPEED", "rpm": 1000}], "faults": [], "comms": {"latency_s": 0.0, "loss_rate": 0.0}}
    with pytest.raises(S.ModelUnavailable):
        svc.load_scenario(sc)
    assert svc.orch is None and not svc.running, "no run and no incident pipeline without its model"
    assert fresh.status()["state"] == "failed"
    assert svc.model_status()["state"] in ("failed", "not_initialised")


def test_warm_request_is_idempotent_and_reports_progress(cache, monkeypatch, tmp_path):
    import torqva.service as svc_mod
    fresh = S.LiveFitManager()
    monkeypatch.setattr(svc_mod, "_LIVE_FITS", fresh)
    calls = []
    _patch_fit(monkeypatch, calls, delay=0.3)
    monkeypatch.setattr(svc_mod.SimulationService, "_ensure_models", lambda self: (None, None, None, None, None, None))
    svc = svc_mod.SimulationService(store=str(tmp_path / "s.db"))
    first = svc.warm_models()
    second = svc.warm_models()
    assert first["started"] is True and second["started"] is False
    svc._warm_thread.join(10)
    assert sorted(calls) == [12.0, 13.4]
    assert fresh.status()["state"] == "ready"
