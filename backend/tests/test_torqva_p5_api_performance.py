"""Phase 5 API performance: less work for the same answer. Each shortcut is compared with the computation it replaces, and new data is seen at once."""
import collections
import copy
import json
import math
import pickle
import random
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from torqva.intelligence import anomaly as an
from torqva.intelligence import measurements as ms
from torqva.intelligence import prediction as pr
from torqva.intelligence import recovery as rec
from torqva.intelligence.snapshots import Frozen, clone
from torqva.service import SimulationService

SIGNALS = ("rpm", "current", "voltage", "housing", "power", "vib_rms")


def pairwise_reference(rows, sigs, min_pairs):
    """The correlation matrix as it was computed before: every ordered pair on its own, straight from the rows."""
    matrix, counts = [], []
    for i, si in enumerate(sigs):
        vals, cnts = [], []
        for j, sj in enumerate(sigs):
            if i == j:
                n = sum(1 for r in rows if an._fin(r.get(si)))
                vals.append(1.0 if n >= 2 else None)
                cnts.append(n)
                continue
            pairs = [(float(r[si]), float(r[sj])) for r in rows if an._fin(r.get(si)) and an._fin(r.get(sj))]
            cnts.append(len(pairs))
            if len(pairs) < min_pairs:
                vals.append(None)
                continue
            xs, ys = np.array([p[0] for p in pairs]), np.array([p[1] for p in pairs])
            if float(np.std(xs)) <= 1e-9 or float(np.std(ys)) <= 1e-9:
                vals.append(None)
                continue
            r = float(np.corrcoef(xs, ys)[0, 1])
            vals.append(round(r, 3) if math.isfinite(r) else None)
        matrix.append(vals)
        counts.append(cnts)
    return matrix, counts


@pytest.mark.parametrize("seed", range(40))
def test_correlation_matrix_is_the_pairwise_one_with_each_pair_computed_once(seed, monkeypatch):
    rnd = random.Random(seed)
    n = rnd.choice((0, 1, 5, 6, 17, 120))

    def value(k):
        roll = rnd.random()
        if roll < 0.12:
            return rnd.choice((None, float("nan"), float("inf"), True, "x"))
        if k == 2:
            return 12.0                                   # a constant signal has no correlation
        return 1e4 + rnd.gauss(0, 1) * 10 ** rnd.randrange(-3, 3)

    rows = [{s: value(k) for k, s in enumerate(SIGNALS)} for _ in range(n)]
    sigs = [s for s in SIGNALS if any(an._fin(r.get(s)) for r in rows)]
    want = pairwise_reference(rows, sigs, 6)
    calls = []
    real = np.corrcoef
    monkeypatch.setattr(an.np, "corrcoef", lambda *a, **k: calls.append(1) or real(*a, **k))
    got = an._correlation_matrix(rows, SIGNALS)
    assert (got["matrix"], got["counts"]) == want
    assert len(calls) <= len(sigs) * (len(sigs) - 1) // 2


def test_frozen_result_thaws_to_what_clone_returns_and_stays_private():
    row = {"a": 1.5, "t": (1, 2)}
    data = {"rows": [row, row], "x": np.float64(2.5), "q": collections.deque([1], maxlen=3)}
    f = Frozen(data)
    one, two = f.thaw(), f.thaw()
    assert pickle.dumps(one) == pickle.dumps(clone(data))
    assert one["rows"][0] is one["rows"][1] and one["rows"][0] is not two["rows"][0]
    one["rows"][0]["a"] = 9
    row["a"] = 7                                          # neither a reader nor the original reaches the stored result
    assert f.thaw()["rows"][0]["a"] == two["rows"][0]["a"] == 1.5
    unpicklable = Frozen({"f": (lambda: 1), "l": [1]})
    got = unpicklable.thaw()
    got["l"].append(2)
    assert unpicklable.thaw()["l"] == [1]


@pytest.fixture(scope="module")
def svc():
    s = SimulationService()
    s.start(None, 0.6, None, 4, 1500, 5)
    s.step(40)
    return s


def test_cached_engine_states_are_private_copies_and_follow_new_windows_runs_and_records(monkeypatch):
    svc = SimulationService()
    svc.start(None, 0.6, None, 4, 1500, 5)
    svc.step(40)
    d = svc.diagnostics
    engines = (d.anomaly, d.prediction, d.recommendation, d.investigation, d.recovery)
    for e in engines:
        monkeypatch.setattr(e, "wall", lambda: 1_800_000_000.0)          # a fixed clock: any difference below is in the content

    def read():
        out = {}
        for e in engines:
            e.state("SIMULATION")
            one = e.state("SIMULATION")
            text = json.dumps(one, default=str)
            one.clear()                                                  # a caller cannot reach the cached result
            two = e.state("SIMULATION")
            assert json.dumps(two, default=str) == text
            out[type(e).__name__] = two
        return out

    first = read()
    svc.step(5)                                                          # a new window of the same run
    later = read()
    assert all(later[k] != first[k] for k in first)
    assert {v["session_id"] for v in later.values()} == {v["session_id"] for v in first.values()}
    svc.start("imbalance", 0.6, None, 9, 1500, 5)                        # a new run
    svc.step(40)
    fresh = read()
    assert all(fresh[k]["session_id"] != later[k]["session_id"] for k in fresh)
    d.recommendation.record_intervention("SIMULATION", "tester", category="mechanical_inspection", action_description="Checked the coupling",
                                         intended_result="less vibration", planned_only=False)     # a changed state at the same simulated time
    changed = read()
    for k in ("RecommendationEngine", "RecoveryVerificationEngine"):
        assert changed[k] != fresh[k]


def forecast(issue_t, horizons=(2, 4, 6, 8)):
    ts = [issue_t + h for h in horizons]
    return {"forecast_id": f"F{issue_t}", "signal": "housing", "session_id": None, "issue_t": issue_t, "target_ts": ts,
            "central": [40.0] * len(ts), "lo": [39.0] * len(ts), "hi": [41.0] * len(ts), "baseline_value": 40.0, "dt_est_s": 1.0,
            "verified_rows": [], "verification_status": "verification_pending", "mae": None, "rmse": None, "bias": None,
            "persistence_mae": None, "covered_fraction": None}


def sample(t, value):
    return {"sim_t": float(t), "values": {"housing": {"value": value, "source": an.M.SIMULATED}}}


def test_forecasts_are_verified_once_per_observation_and_again_for_every_new_one(svc, monkeypatch):
    engine = svc.diagnostics.prediction
    st = pr._ModePredState()
    st.forecasts.append(forecast(100.0))
    means = []
    real = np.mean
    monkeypatch.setattr(pr.np, "mean", lambda *a, **k: means.append(1) or real(*a, **k))

    def verify(t, value):
        del means[:]
        return engine._verify_pending_forecasts("SIMULATION", st, sample(t, value), {})

    assert verify(102, 40.5) is True and means
    first = copy.deepcopy(list(st.forecasts))
    assert first[0]["mae"] == 0.5 and first[0]["verification_status"] == "partially_verified"
    assert verify(102, 40.5) is False and not means and list(st.forecasts) == first        # the same observation: nothing to do
    assert verify(102.2, 40.5) is False and not means and list(st.forecasts) == first      # nothing new matured: the figures are not recomputed
    assert verify(104, 41.5) is True and means                                             # a new window is verified at once
    assert st.forecasts[0]["mae"] == 1.0 and [r["observed"] for r in st.forecasts[0]["verified_rows"]] == [40.5, 41.5]
    st.forecasts.append(forecast(102.0))                                                   # a new forecast, the same observation
    assert verify(104, 41.5) is True and st.forecasts[1]["mae"] == 1.5
    st.forecasts.clear()
    st.forecasts.extend([forecast(100.0), forecast(102.0)])                                # a restored or refilled list of the same length
    assert verify(104, 41.5) is True and st.forecasts[0]["verified_rows"]
    assert verify(106, 90.0) is True and st.forecasts[0]["mae"] > 10                       # another value at a new time


# ------------------------------------------------------------------------------------------- the connected rig's history, read once a second or more


def rows_reference(hist, acc, vib, audio):
    """RecoveryVerificationEngine._window_rows("PHYSICAL") as it was computed before: every value checked wherever it was used."""
    fin = rec._fin
    acc_map, vib_map, aud_map = {}, {}, {}
    for ts, mag in acc:
        if fin(ts) and fin(mag):
            acc_map.setdefault(int(ts), []).append(float(mag))
    for source, target, keys in ((vib, vib_map, ("vib_rms", "vib_o1")), (audio, aud_map, ("sound_dbfs", "sound_dom_freq"))):
        for h in source:
            t = h.get("t") if isinstance(h, dict) else None
            if not fin(t):
                continue
            bucket = target.setdefault(int(t), {})
            for k in keys:
                if fin(h.get(k)):
                    bucket[k] = float(h[k])
    rows = []
    for r in hist:
        ts = r.get("t") if fin(r.get("t")) else (r.get("received_unix") if fin(r.get("received_unix")) else None)
        if ts is None:
            continue
        cur, volt = r.get("current"), r.get("voltage")
        pwr = r.get("power") if fin(r.get("power")) else ((float(cur) * float(volt)) if fin(cur) and fin(volt) else None)
        av = r.get("accel_variability")
        if av is None:
            pts = acc_map.get(int(ts), [])
            if len(pts) >= 3:
                m = sum(pts) / len(pts)
                av = math.sqrt(sum((x - m) ** 2 for x in pts) / len(pts))
        vb, ab = vib_map.get(int(ts)) or {}, aud_map.get(int(ts)) or {}
        joined = {k: (r.get(k) if fin(r.get(k)) else other.get(k)) for k, other in (("vib_rms", vb), ("vib_o1", vb), ("sound_dbfs", ab), ("sound_dom_freq", ab))}
        plain = {k: (r.get(k) if fin(r.get(k)) else None) for k in ("rpm", "housing", "duty", "setpoint")}
        rows.append({"t": float(ts), "rpm": plain["rpm"], "current": cur if fin(cur) else None, "voltage": volt if fin(volt) else None,
                     "housing": plain["housing"], "power": pwr, "duty": plain["duty"], "setpoint": plain["setpoint"],
                     "vib_rms": float(joined["vib_rms"]) if fin(joined["vib_rms"]) else None,
                     "vib_o1": float(joined["vib_o1"]) if fin(joined["vib_o1"]) else None, "accel_variability": av if fin(av) else None,
                     "sound_dbfs": float(joined["sound_dbfs"]) if fin(joined["sound_dbfs"]) else None,
                     "sound_dom_freq": float(joined["sound_dom_freq"]) if fin(joined["sound_dom_freq"]) else None,
                     "valid": any(fin(r.get(k)) for k in ("rpm", "current", "voltage", "housing"))})
    return rows


def random_history(rnd):
    def value():
        roll = rnd.random()
        if roll < 0.2:
            return rnd.choice((None, float("nan"), float("inf"), True, False, "12"))
        if roll < 0.3:
            return rnd.choice((0, 12, 2**70, np.float64(11.5), np.float32(3.5)))
        return rnd.choice((0.0, -0.0, 30.0, 7.9, 8.0, 26.0)) if roll < 0.45 else rnd.uniform(-5.0, 2000.0)

    def stamp(k):
        roll = rnd.random()
        if roll < 0.08:
            return rnd.choice((None, float("nan"), True))
        return 1000.0 + k * 0.4 - (rnd.uniform(0, 30) if roll > 0.9 else 0)          # some entries arrive late

    def entry(k, keys):
        d = {x: value() for x in keys if rnd.random() < 0.8}
        d["t"] = stamp(k)
        return d

    n = rnd.choice((0, 1, 5, 200, 400))
    hist = [entry(k, rec._ROW_FIELDS + ("accel_variability", "received_unix")) for k in range(n)]
    acc = [(stamp(k / 4), value()) for k in range(n * 4)]
    vib = [entry(k * 2, ("vib_rms", "vib_o1")) for k in range(n // 2)] + ["not a row"]
    audio = [entry(k, ("sound_dbfs", "sound_dom_freq")) for k in range(n)]
    return hist, acc, vib, audio


@pytest.mark.parametrize("seed", range(30))
def test_physical_history_rows_are_unchanged_and_a_tail_is_the_end_of_the_full_list(seed):
    hist, acc, vib, audio = random_history(random.Random(seed))
    model = SimpleNamespace(vib_history=collections.deque(vib), audio_history=collections.deque(audio))
    engine = SimpleNamespace(diag=SimpleNamespace(_history=lambda: (list(hist), list(acc)), _bridge=lambda: SimpleNamespace(model=model)))

    def rows(tail=None):
        return rec.RecoveryVerificationEngine._window_rows(engine, "PHYSICAL", tail)

    want = rows_reference(hist, acc, vib, audio)
    assert repr(rows()) == repr(want)                                  # repr: the same values of the same types, row for row
    for tail in (1, 60, 120, 10_000):
        assert repr(rows(tail)) == repr(want[-tail:])
    if hist and want:                                                  # a late sample changes an old row, and is seen at once
        second = int(want[-1]["t"])
        model.vib_history.append({"t": second + 0.5, "vib_rms": 9.25, "vib_o1": 8.5})
        audio.append({"t": second + 0.5, "sound_dbfs": -3.0, "sound_dom_freq": 77.0})
        model.audio_history.append(audio[-1])
        vib.append(model.vib_history[-1])
        assert repr(rows(120)) == repr(rows_reference(hist, acc, vib, audio)[-120:])


@pytest.mark.parametrize("seed", range(30))
def test_recent_bus_voltages_give_the_median_of_the_last_sixty(seed):
    hist = random_history(random.Random(seed))[0] + ["not a row"]
    want = [float(r["voltage"]) for r in hist if isinstance(r, dict) and ms._finite(r.get("voltage")) and 8.0 <= float(r["voltage"]) < 26.0][-60:]
    for source in (hist, collections.deque(hist)):
        got = ms._recent_bus_voltages(source)
        assert got[::-1] == want and ms._median(got) == ms._median(want)
