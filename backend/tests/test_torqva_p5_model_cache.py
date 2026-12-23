"""Phase 5: the research model set goes through the versioned model cache. A loaded set equals a fresh build in every number, each service owns its copy, and a
change of the code, the engine, numpy or the variant refits. The two fits here are real and uncached on every run."""
import sys
from pathlib import Path

import numpy as np
import pytest

from torqva import sim_model_store as S
from torqva.analysis import sim_evaluation as se
from torqva.analysis.evaluation import build_models


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setenv("TORQVA_SIM_MODEL_CACHE", str(tmp_path / "cache"))
    return tmp_path / "cache"


def flat(o, path="", stack=()):
    """Every value below `o` as (path, exact text): floats by repr, arrays by their bytes."""
    if o is None or isinstance(o, (bool, int, float, str, np.generic)):
        return [(path, repr(o))]
    if isinstance(o, np.ndarray):
        return [(path, f"{o.dtype}{o.shape}{o.tobytes().hex()}")]
    if any(x is o for x in stack):
        return [(path, "cycle")]
    stack = (*stack, o)
    if isinstance(o, dict):
        items = [(str(getattr(k, "value", k)), v) for k, v in o.items()]
    elif isinstance(o, (list, tuple)):
        items = [(str(i), v) for i, v in enumerate(o)]
    else:
        items = [("<" + type(o).__name__ + ">" + k, v) for k, v in {**{s: getattr(o, s, None) for s in getattr(type(o), "__slots__", ())}, **getattr(o, "__dict__", {})}.items()]
    return [x for k, v in items for x in flat(v, f"{path}/{k}", stack)]


@pytest.mark.xdist_group("uncached_research_fit")
def test_a_loaded_research_set_equals_a_fresh_uncached_build_in_every_number(cache, tmp_path, monkeypatch):
    built = build_models("noise_aware")
    monkeypatch.setenv("TORQVA_SIM_MODEL_CACHE", str(tmp_path / "child"))
    monkeypatch.setenv("TORQVA_SIM_FIT_PROCESSES", "2")
    assert S.prefit("noise_aware") == ["research"] and S.prefit("noise_aware") == []
    child, src = S.ResearchSetStore().get("noise_aware", lambda v: pytest.fail("the child process filled the cache"))
    assert src == "cache" and flat(child) == flat(built)
    monkeypatch.setenv("TORQVA_SIM_MODEL_CACHE", str(cache))
    calls = []
    a, src_a = S.ResearchSetStore().get("noise_aware", lambda v: calls.append(v) or built)
    b, src_b = S.ResearchSetStore().get("noise_aware", lambda v: pytest.fail("a valid entry must not be rebuilt"))      # a new process: empty memory, same disk
    assert (src_a, src_b, calls) == ("fit", "cache", ["noise_aware"]) and len(list(cache.glob("research_set_*.bin"))) == 1
    want = flat(built)
    assert len(want) > 300 and flat(a) == want and flat(b) == want


@pytest.mark.xdist_group("uncached_live_fit")
def test_the_cached_and_the_child_process_live_detectors_equal_a_fresh_uncached_fit(tmp_path, monkeypatch):
    det, tt, info = se.fit_live_bench_models(supply_v=12.0)
    drop = lambda d: {k: v for k, v in d.items() if k != "wall_s"}
    same = lambda got: flat(det) == flat(got[0]) and flat(tt) == flat(got[1]) and drop(info) == drop(got[2])
    assert same(S.LiveFitManager().get(12.0))                      # the entry every other test uses
    monkeypatch.setenv("TORQVA_SIM_MODEL_CACHE", str(tmp_path))
    monkeypatch.setenv("TORQVA_SIM_FIT_PROCESSES", "3")
    assert S.prefit(None, (12.0,)) == ["live"]
    m = S.LiveFitManager()
    assert same(m.get(12.0)) and m.status()["models"][0]["source"] == "cache"


def test_a_child_process_that_cannot_start_leaves_the_fit_to_the_caller(cache, monkeypatch):
    monkeypatch.setenv("TORQVA_SIM_FIT_PROCESSES", "2")

    def refuse(*a, **k):
        raise OSError("no more processes")
    monkeypatch.setattr(S.subprocess, "Popen", refuse)
    assert S.prefit("noise_aware") == ["research"] and not cache.exists()
    assert S.ResearchSetStore().get("noise_aware", _small)[1] == "fit"
    monkeypatch.setenv("TORQVA_SIM_FIT_PROCESSES", "0")
    assert S.prefit("noise_aware", (12.0,)) == []


def _small(variant):
    from torqva.analysis.detection import ThermalTracker
    from torqva.analysis.diagnostics import DiagnosticsModel
    from torqva.analysis.hypotheses import HypothesisModel
    from torqva.analysis.prediction import InterventionPredictor
    from torqva.research.c1_robust import AdaptiveBaselineDetector
    return AdaptiveBaselineDetector(), ThermalTracker(), HypothesisModel(), DiagnosticsModel(), InterventionPredictor(), {"variant": variant}


def test_every_caller_owns_its_copy(cache):
    s = S.ResearchSetStore()
    a, _ = s.get("noise_aware", _small)
    b, src = s.get("noise_aware", _small)
    assert src == "memory" and all(x is not y for x, y in zip(a, b))
    a[3].version = 99                                              # the diagnostics model is handed to a run without a copy
    assert b[3].version != 99 and s.get("noise_aware", _small)[0][3].version != 99


@pytest.mark.parametrize("what", ["code", "engine", "feature_contract", "numpy", "variant", "damaged"])
def test_any_change_of_the_key_or_a_damaged_file_rebuilds(cache, monkeypatch, what):
    calls = []
    build = lambda v: calls.append(v) or _small(v)
    S.ResearchSetStore().get("noise_aware", build)
    variant = "noise_aware"
    if what == "code":
        monkeypatch.setattr(S, "research_code_hash", lambda: "different-source")
    elif what == "variant":
        variant = "control"
    elif what == "damaged":
        f = next(cache.glob("research_set_*.bin"))
        f.write_bytes(f.read_bytes()[:-3] + b"xyz")
    else:
        real = S._versions()
        monkeypatch.setattr(S, "_versions", lambda: {**real, what: "changed"})
    assert S.ResearchSetStore().get(variant, build)[1] == "fit" and len(calls) == 2


def test_a_failed_or_malformed_build_leaves_no_entry(cache):
    def boom(v):
        raise RuntimeError("boom")
    s = S.ResearchSetStore()
    with pytest.raises(RuntimeError):
        s.get("noise_aware", boom)
    with pytest.raises(S.ModelUnavailable):
        s.get("noise_aware", lambda v: (1, 2))
    assert not list(cache.glob("*")) and s.get("noise_aware", _small)[1] == "fit"


def test_the_live_fit_key_covers_every_source_file_the_fit_executes():
    """physics.py was missing from the key until Phase 5: a change of the engine's integration would have loaded detectors fitted on the old one."""
    root, seen = Path(S.__file__).resolve().parent, set()

    def prof(frame, event, arg):
        if event == "call":
            seen.add(frame.f_code.co_filename)
    sys.setprofile(prof)
    try:
        se.fit_live_bench_models(supply_v=12.0, speeds=(1050.0,), duration_s=90)
    finally:
        sys.setprofile(None)
    rel = {Path(f).resolve().relative_to(root).as_posix() for f in seen if str(root) in str(Path(f).resolve())}
    assert "simulation/physics.py" in rel
    assert rel - set(S._FIT_SOURCES) - {"shared/interpreter.py"} == set()
