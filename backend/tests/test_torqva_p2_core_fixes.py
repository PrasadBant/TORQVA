"""Phase 2 core fixes (W1, W2, W3, W14 of docs/reports/ai-intelligence-v2/AUDIT_CORE.md). Each test fails on the code before the fix."""
import copy
import types

import numpy as np
import pytest

from torqva.analysis.detection import BaselineDetector
from torqva.analysis.hypotheses import HYPS, HypothesisModel
from torqva.intelligence.prediction import PredictionEngine
from torqva.research.c1_robust import AdaptiveBaselineDetector
from torqva.simulation.sim import MotorSim


def _data(sps=(1200, 1500), n=90, seed=0):
    sim = MotorSim(seed)
    out = []
    for sp in sps:
        sim.set_setpoint(sp)
        out += sim.run(n)
    return out


def test_w1_adaptive_detector_rejects_non_finite_input():
    data = _data()
    d = AdaptiveBaselineDetector()
    d.fit(data)
    w = copy.copy([x for x in data if d.steady(x)][-1])
    ok = d.score(w)
    assert ok.status in ("OK", "INTERPOLATED") and np.isfinite(ok.value)
    w.vib_rms = float("nan")
    sc = d.score(w)
    assert sc.status == "INVALID_INPUT" and sc.value is None and not sc.anomalous


def test_w1_matches_control_on_finite_data():
    data = _data()
    a, b = AdaptiveBaselineDetector(), BaselineDetector()
    a.fit(data)
    b.fit(data)
    for w in data:
        sa, sb = a.score(w), b.score(w)
        assert (sa.value, sa.threshold, sa.anomalous, sa.status) == (sb.value, sb.threshold, sb.anomalous, sb.status)


@pytest.mark.parametrize("cls", [BaselineDetector, AdaptiveBaselineDetector])
def test_w2_non_finite_window_does_not_poison_the_fit(cls):
    data = _data(sps=(1500,))
    clean = cls()
    clean.fit([w for i, w in enumerate(data) if i != 10])
    bad = copy.copy(data[10])
    bad.vib_rms = float("nan")
    poisoned = copy.copy(data)
    poisoned[10] = bad
    d = cls()
    d.fit(poisoned)
    for m in d.bins.values():
        assert np.isfinite(m.mean).all() and np.isfinite(m.threshold)
    for b, m in clean.bins.items():
        assert np.array_equal(m.mean, d.bins[b].mean) and m.threshold == d.bins[b].threshold      # identical to fitting without the bad window


def test_w14_rollback_on_empty_history_is_a_clear_error():
    hm = HypothesisModel()
    with pytest.raises(RuntimeError):
        hm.rollback()
    hm.fit({h: [np.zeros(10) + i * 0.1 for i in range(6)] for h in HYPS})
    assert hm.rollback() == 2


class _Pred:
    version = 3

    def __init__(self):
        self.posts = []

    def predict(self, post, st, action, target, H):
        self.posts.append(post)
        arr = np.ones(H)
        return types.SimpleNamespace(mean={s: arr for s in ("housing", "current", "rpm", "vib_rms")},
                                     lo={s: arr * 0.5 for s in ("housing", "current", "rpm", "vib_rms")},
                                     hi={s: arr * 1.5 for s in ("housing", "current", "rpm", "vib_rms")})


def test_w3_sim_c2_bundle_works_before_the_first_posterior():
    sim = MotorSim(0)
    sim.set_setpoint(1200)
    buf = sim.run(15)
    pred = _Pred()
    orch = types.SimpleNamespace(buf=buf, pred=pred, post=None)
    eng = PredictionEngine.__new__(PredictionEngine)
    eng.diag = types.SimpleNamespace(service=types.SimpleNamespace(orch=orch))
    out = eng._sim_c2_bundle("SIMULATION", 60)
    assert out is not None and out["available"]
    assert abs(sum(pred.posts[0].probs.values()) - 1.0) < 1e-9 and pred.posts[0].n_windows == 15


def test_w3_physical_never_reaches_the_sim_bundle():
    import inspect
    src = inspect.getsource(PredictionEngine._build_forecast_bundle)
    assert '_sim_c2_bundle(mode, horizon_s) if mode == "SIMULATION" else None' in src


# ---- ThermalTracker V2 (new class; the shipped ThermalTracker is untouched)
def _bench_seqs():
    from torqva.simulation.sim import SimParams
    seqs = []
    for seed in (1, 2):
        sim = MotorSim(seed, SimParams(bus_voltage_mode="bench_12v"))
        ws = []
        for sp in (900, 1500, 1200, 1800, 1000, 1600):
            sim.set_setpoint(sp)
            ws += sim.run(100)
        sim.stop()
        ws += sim.run(120)
        seqs.append(ws)
    return seqs


def test_thermal_v2_identifies_cooling_with_friction_term():
    from torqva.analysis.thermal_v2 import ThermalTrackerV2
    t = ThermalTrackerV2()
    assert t.fit_sequences(_bench_seqs()) and t.b > 1e-3 and t.c > 0 and t.r2 > 0.8


def test_thermal_v2_rejects_loudly():
    from torqva.analysis.thermal_v2 import ThermalFitRejected, ThermalTrackerV2
    seqs = _bench_seqs()
    t = ThermalTrackerV2(b_min=1.0)                      # impossible floor
    assert not t.fit_sequences(seqs) and "cooling_coefficient_below_floor" in t.reject_reason and not t.fitted
    with pytest.raises(ThermalFitRejected):
        ThermalTrackerV2(r2_min=0.999).fit_sequences(seqs, strict=True)
    assert not ThermalTrackerV2().fit(seqs[0][:30])      # too few windows
