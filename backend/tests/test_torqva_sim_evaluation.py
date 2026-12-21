"""Evaluation framework: metric maths on synthetic inputs, the two-phase no-leakage rule, split use, and an end-to-end run on a small dataset
(compat stand-in engine, see tests/sim_fake_engine.py). Tests write only to tmp_path."""
import json

import numpy as np
import pytest
from sim_fake_engine import StubPredictor, fake_engine

from torqva.analysis import sim_evaluation as se
from torqva.simulation import datasets as ds
from torqva.simulation import experiments as ex
from torqva.simulation.jobs import Cancelled
from torqva.simulation.sim import Window


# ----------------------------------------------------------------------------- pure maths
def test_prf_counts_and_empty_denominators():
    r = se.prf(8, 2, 4, 86)
    assert r["precision"] == pytest.approx(0.8) and r["recall"] == pytest.approx(8 / 12) and r["fpr"] == pytest.approx(2 / 88) and r["fnr"] == pytest.approx(4 / 12)
    assert r["f1"] == pytest.approx(2 * 0.8 * (8 / 12) / (0.8 + 8 / 12))
    z = se.prf(0, 0, 0, 5)
    assert z["precision"] is None and z["recall"] is None and z["f1"] is None and z["fpr"] == 0.0 and z["fnr"] is None
    assert se.prf(0, 3, 2, 0)["f1"] == 0.0


def test_first_confirmed_matches_the_existing_confirm_rule():
    from torqva.analysis.evaluation import _first_run
    cases = [[False] * 3 + [True] * 6 + [False], [True, True, False, True, True, True, True, True], [True] * 4, [], [None, True, True, True, True, True]]
    for flags in cases:
        old = _first_run([bool(f) for f in flags], 5)
        new = se.first_confirmed(flags, 5)
        assert (old is None and new is None) or new == old + 4


def test_episodes_confirm_clear_and_unscored_windows():
    f = [False] * 5 + [True] * 7 + [None] * 3 + [True] + [False] * 10 + [False] * 5 + [True] * 5
    eps = se.episodes_from_flags(f, 5, 10)
    assert len(eps) == 2
    e = eps[0]
    assert (e.start, e.confirm, e.last_flag) == (5, 9, 15) and e.normal == 15 + 10
    assert eps[1].start == 5 + 7 + 3 + 1 + 15 and eps[1].normal is None
    assert se.episodes_from_flags([True, True, True, True, False, True, True, True, True]) == []          # a gap breaks the confirming run
    assert se.episodes_from_flags([True] * 5 + [None] * 30, 5, 10)[0].normal is None                      # unscored windows never clear an alarm


def test_regression_metrics():
    y = np.array([1.0, 2.0, 3.0, np.nan])
    m = se.regression_metrics(y, np.array([1.0, 2.0, 5.0, 9.0]), np.array([0.0, 1.0, 4.0, 0.0]), np.array([2.0, 3.0, 6.0, 1.0]))
    assert m["n"] == 3 and m["mae"] == pytest.approx(2 / 3) and m["rmse"] == pytest.approx(np.sqrt(4 / 3)) and m["coverage"] == pytest.approx(2 / 3)
    assert se.regression_metrics(np.array([np.nan]), np.array([1.0]))["mae"] is None


def test_row_to_window_missing_values_become_nan_not_zero():
    w = se.row_to_window({"t": 1.0, "rpm": None, "setpoint": 1500.0, "driven": 1, "valid": 0, "voltage": 12.0, "current": 1.0})
    assert isinstance(w, Window) and np.isnan(w.rpm) and w.valid is False and w.driven is True


# ----------------------------------------------------------------------------- scoring against hand-made ground truth
def label_rows(eid, n, faults):
    """faults: list of (kind, t_start, t_end)."""
    rows = []
    for t in range(n):
        act = [{"id": "f", "kind": k, "level": 1.0} for k, a, b in faults if a <= t < b]
        rows.append({"experiment_id": eid, "t": float(t), "active_faults": json.dumps(act)})
    return rows


def phase1_for(n, flag_ranges, decision=None):
    flags = [None] * 5 + [any(a <= t < b for a, b in flag_ranges) for t in range(5, n)]
    eps = se.episodes_from_flags(flags)
    return {"t": [float(t) for t in range(n)], "flags": flags, "episodes": eps, "decisions": [decision for _ in eps]}


def test_detection_latency_confusion_recovery_and_false_alarms():
    n = 400
    conf_dec = {"decided": True, "n_z": 15, "top": "imbalance", "top_p": 0.95, "label": "confident", "ranked": ["imbalance", "looseness"]}
    amb_dec = {**conf_dec, "label": "ambiguous", "top": "looseness"}
    p1 = {
        "a": phase1_for(n, [(130, 220)], conf_dec),                    # fault 100..200: confirmed at 134 -> latency 34; clears 10 windows after 220
        "b": phase1_for(n, [(120, 300)], amb_dec),                     # fault 100..300 (looseness) -> abstain
        "c": phase1_for(n, [], conf_dec),                              # fault never detected -> missed
        "d": phase1_for(n, [(40, 60)], conf_dec),                      # healthy experiment with a false alarm
    }
    labels = (label_rows("a", n, [("rotor_imbalance", 100, 200)]) + label_rows("b", n, [("mechanical_looseness", 100, 300)]) +
              label_rows("c", n, [("rotor_imbalance", 100, 200)]) + label_rows("d", n, []))
    r = se.score_detection(p1, labels, {"a": "rotor_imbalance", "b": "mechanical_looseness", "c": "rotor_imbalance", "d": "healthy"})
    ev = r["event_level"]
    assert ev["events"] == 3 and ev["detected"] == 2 and ev["missed"] == 1 and ev["event_recall"] == pytest.approx(2 / 3)
    assert ev["false_alarm_episodes"] == 1 and ev["true_alarm_episodes"] == 2 and ev["alarm_episode_precision"] == pytest.approx(2 / 3)
    lat = r["detection_latency_s"]
    assert lat["n"] == 2 and lat["median"] == pytest.approx(29.0) and lat["mean"] == pytest.approx(29.0)         # (134 - 100) and (124 - 100)
    c = r["classification"]
    names = c["confusion"]["truth"]
    cols = c["confusion"]["columns"]
    m = np.array(c["confusion"]["matrix"])
    assert m[names.index("imbalance"), names.index("imbalance")] == 1                  # a: confident and right
    assert m[names.index("imbalance"), cols.index("missed")] == 1                       # c
    assert m[names.index("looseness"), cols.index("abstain")] == 1                      # b: abstention is counted apart from errors
    assert m[:, :len(names)].sum() == 1 and c["accuracy_when_confident"] == 1.0 and c["abstained"] == 1 and c["missed_detection"] == 1
    w = r["window_level"]
    assert w["tp"] + w["fn"] == 400 and w["unscored_fault_windows"] == 0
    assert w["fp"] == 20 + 10 and w["fpr"] is not None                       # d: 40..59; a: 210..219 (200..209 is the grace period)
    rec = r["recovery"]
    assert rec["eligible_runs"] == 2 and rec["returned_to_normal"] == 2 and rec["time_to_normal_s"]["median"] == pytest.approx(20.0)   # a: 229-199, b: 309-299


def test_unmapped_kind_is_detection_only_and_link_faults_are_excluded():
    n = 300
    dec = {"decided": True, "n_z": 15, "top": "overload", "top_p": 0.9, "label": "confident", "ranked": ["overload", "imbalance"]}
    p1 = {"u": phase1_for(n, [(130, 200)], dec), "l": phase1_for(n, [(100, 150)], dec)}
    labels = label_rows("u", n, [("bearing_degradation", 100, 250)]) + label_rows("l", n, [("packet_loss", 90, 160)])
    r = se.score_detection(p1, labels, {"u": "bearing_degradation", "l": "packet_loss"})
    assert r["event_level"]["events"] == 1 and r["event_level"]["detected"] == 1                                   # only the bearing fault is an event
    assert r["event_level"]["detection_only_unmapped_kinds"] == {"events": 1, "detected": 1}
    assert r["classification"]["events_scored"] == 0 and r["classification"]["unmapped_kinds_assigned_hypothesis"] == {"bearing_degradation": {"overload": 1}}
    assert r["event_level"]["false_alarm_episodes"] == 0 and r["event_level"]["episodes_during_link_faults_only"] == 1
    assert r["window_level"]["excluded_link_fault_windows"] > 0


def test_forecast_scoring_groups_by_fault_at_origin():
    def origin(eid, t, err):
        return {"experiment_id": eid, "t": t, **{s: {"y": [1.0 + err] * 3, "mean": [1.0] * 3, "lo": [0.5] * 3, "hi": [1.5] * 3, "persistence": [1.0] * 3}
                                                 for s in se.SIGNALS}}
    labels = label_rows("a", 100, [("rotor_imbalance", 50, 100)])
    out = se.score_forecast([origin("a", 40.0, 0.0), origin("a", 60.0, 1.0)], labels, False)
    g = out["groups"]
    assert g["all"]["origins"] == 2 and g["healthy_origin"]["origins"] == 1 and g["faulty_origin"]["origins"] == 1
    assert g["healthy_origin"]["rpm"]["model"]["mae"] == 0.0 and g["faulty_origin"]["rpm"]["model"]["mae"] == pytest.approx(1.0)
    assert g["healthy_origin"]["rpm"]["model"]["coverage"] == 1.0 and g["faulty_origin"]["rpm"]["model"]["coverage"] == 0.0
    assert out["intervals_calibrated"] is False


# ----------------------------------------------------------------------------- model fitting
def test_fit_engine_models_fast_path_is_deterministic_and_reports_what_it_fitted():
    with fake_engine():
        a = se.fit_engine_models(seed=5, hypotheses=False)
        b = se.fit_engine_models(seed=5, hypotheses=False)
        c = se.fit_engine_models(seed=6, hypotheses=False)
    det_a, tt_a, hm_a, info = a
    assert hm_a is None and not info["hypotheses_fitted"] and info["thermal_tracker_fitted"] and info["engine"] == "bench_12v"
    assert info["healthy"]["seconds_simulated"] == 120 * (len(info["healthy"]["speeds_rpm"]) + info["healthy"]["coast_segments"]) and info["fitted_on"].startswith("simulation only")
    assert sorted(det_a.bins) == sorted(b[0].bins)
    for k in det_a.bins:
        assert np.array_equal(det_a.bins[k].mean, b[0].bins[k].mean) and det_a.bins[k].threshold == b[0].bins[k].threshold
    assert (tt_a.a, tt_a.b) == (b[1].a, b[1].b)
    assert any(not np.array_equal(det_a.bins[k].mean, c[0].bins[k].mean) for k in det_a.bins if k in c[0].bins)


def test_fit_engine_models_with_hypotheses_and_cancel():
    import threading
    with fake_engine():
        det, tt, hm, info = se.fit_engine_models(seed=1, budget="small")
        assert hm is not None and info["hypotheses_fitted"] and info["hypothesis_runs"]["seconds_simulated"] > 0 and info["wall_s"] > 0
        assert len(hm.mu) >= 4 and set(info["hypothesis_runs"]["z_samples"]) >= {"imbalance", "overload"}
        ev = threading.Event()
        ev.set()
        with pytest.raises(Cancelled):
            se.fit_engine_models(seed=1, cancel=ev)
        with pytest.raises(ValueError):
            se.fit_engine_models(budget="huge")


def test_fit_with_seeds_uses_only_the_given_seeds(monkeypatch):
    seen = []
    import sim_fake_engine as fk
    monkeypatch.setattr(ex, "new_engine", lambda seed=0, params=None: seen.append(seed) or fk.fake_new_engine(seed))
    se.fit_engine_models(seeds=[101, 202, 303], hypotheses=True)
    assert seen and set(seen) <= {101, 202, 303}


# ----------------------------------------------------------------------------- end to end
@pytest.fixture(scope="module")
def world(tmp_path_factory):
    root = tmp_path_factory.mktemp("sim_eval")
    spec = ds.DatasetSpec.from_dict(dict(n_experiments=15, duration_s=200, base_seed=21, severity_range=(0.6, 0.95), speed_range=(1000, 2000),
                                         fault_classes=("rotor_imbalance", "mechanical_looseness", "excess_friction", "bearing_degradation"),
                                         recovery_fraction=0.5))
    with fake_engine():
        man = ds.generate_dataset(spec, root)
        det, tt, hm, info = se.fit_engine_models(seeds=[e["seed"] for e in man["experiments"] if e["split"] == "train"], budget="small")
    return root, man, {"det": det, "tt": tt, "hm": hm, "pred": StubPredictor(), "info": info}


def test_end_to_end_both_modes_labelled_and_computed(world):
    root, man, models = world
    with fake_engine():
        out = se.run_evaluation({"dataset_id": man["dataset_id"], "mode": "both"}, datasets_dir=root, models={"as_deployed": models, "engine_fitted": models})
    assert out["label"] == "SIMULATION PERFORMANCE — not physical validation" and out["provenance"] == "SIMULATED"
    assert set(out["results"]) == {"as_deployed", "engine_fitted"} and set(out["comparison"]) == {"as_deployed", "engine_fitted"}
    r = out["results"]["as_deployed"]
    assert r["label"] == out["label"] and r["engine"]["engine"] == "bench_12v" and r["dataset_id"] == man["dataset_id"] and r["split"] == "test"
    assert r["n_experiments"] == len(man["splits"]["test"]) and sum(r["n_experiments_by_class"].values()) == r["n_experiments"]
    w = r["window_level"]
    assert w["tp"] + w["fn"] + w["fp"] + w["tn"] == w["scored_windows"] - w["excluded_link_fault_windows"] - w["excluded_grace_windows"]
    assert 0 <= w["fpr"] <= 1 and w["precision"] is not None
    assert r["event_level"]["events"] == r["event_level"]["detected"] + r["event_level"]["missed"] > 0
    assert r["forecast"]["groups"]["all"]["origins"] > 0 and r["forecast"]["groups"]["all"]["rpm"]["model"]["n"] > 0
    json.dumps(out)                                                                  # fully serialisable


def test_models_never_see_labels_and_labels_are_read_after_every_model_call(world, monkeypatch):
    root, man, models = world
    log = []
    det = models["det"]

    class SpyDet:
        def __getattr__(self, n):
            return getattr(det, n)

        def score(self, w):
            assert isinstance(w, Window)
            log.append(("score", type(w).__name__))
            return det.score(w)

    class SpyHm:
        def __getattr__(self, n):
            return getattr(models["hm"], n)

        def posterior(self, zs, *a, **k):
            assert all(isinstance(z, np.ndarray) and z.shape == (10,) for z in zs)          # signed feature z-scores, nothing else
            log.append(("posterior", len(zs)))
            return models["hm"].posterior(zs, *a, **k)

    pred = StubPredictor()
    orig_pred = pred.predict

    def spy_predict(post, st, action, target_rpm=0.0, H=120):
        assert type(post).__name__ == "Posterior" and type(st).__name__ == "StateSummary" and action == "CONTINUE_MONITORING"
        log.append(("predict", H))
        return orig_pred(post, st, action, target_rpm, H)
    pred.predict = spy_predict
    orig_labels = ds.read_labels
    monkeypatch.setattr(ds, "read_labels", lambda p: (log.append(("labels", 0)) or orig_labels(p)))
    with fake_engine():
        se.evaluate_dataset(root / man["dataset_id"], "as_deployed", models={**models, "det": SpyDet(), "hm": SpyHm(), "pred": pred})
    kinds = [k for k, _ in log]
    assert "labels" in kinds and "score" in kinds and "posterior" in kinds and "predict" in kinds
    assert kinds.index("labels") > max(i for i, k in enumerate(kinds) if k in ("score", "posterior", "predict"))
    assert {k for k in kinds} == {"score", "posterior", "predict", "labels"}


def test_phase_one_inputs_are_telemetry_rows_only(world):
    root, man, models = world
    d = root / man["dataset_id"]
    rows = group_first(ds.read_telemetry(d), man["splits"]["test"][:2])
    for rs in rows.values():
        assert not (set(rs[0]) & {"fault_active", "hypothesis", "fault_kinds", "active_faults", "true_rpm", "step"})
    p1 = se.run_models(rows, models["det"], models["tt"], models["hm"])
    assert set(p1) == set(rows) and all(len(p1[e]["flags"]) == len(rows[e]) for e in rows)
    assert not any(set(v) & {"fault_active", "truth", "hypothesis"} for v in p1.values())


def group_first(it, ids):
    return se.group_rows(list(it), ids)


def test_engine_fitted_fresh_runs_use_only_train_split_seeds(world, monkeypatch):
    root, man, models = world
    train = {e["seed"] for e in man["experiments"] if e["split"] == "train"}
    held_out = {e["seed"] for e in man["experiments"] if e["split"] != "train"}
    seen = []
    import sim_fake_engine as fk
    monkeypatch.setattr(ex, "new_engine", lambda seed=0, params=None: seen.append(seed) or fk.fake_new_engine(seed))
    monkeypatch.setattr(se, "deployed_models", lambda: {"pred": StubPredictor()})
    res = se.evaluate_dataset(root / man["dataset_id"], "engine_fitted", fit_source="fresh_runs")
    assert seen and set(seen) <= train and not (set(seen) & held_out)
    assert res["mode"] == "engine_fitted" and res["fit"]["hypotheses_fitted"] and res["fit"]["train_split_seeds_available"] == len(train)
    assert res["fit"]["fit_source"] == "fresh_runs" and res["forecast"]["intervals_calibrated"] is True        # re-calibrated on the validation split


def test_engine_fitted_dataset_fit_never_reads_test_rows_and_reports_what_it_used(world, monkeypatch):
    root, man, models = world
    d = root / man["dataset_id"]
    asked = []
    orig = se.group_rows
    monkeypatch.setattr(se, "group_rows", lambda rows, ids: asked.append(set(ids)) or orig(rows, ids))
    monkeypatch.setattr(se, "deployed_models", lambda: {"pred": StubPredictor()})
    with fake_engine():
        det, tt, hm, info = se.fit_from_dataset(d, man)
    test_ids, used = set(man["splits"]["test"]), set().union(*asked)
    assert used and not (used & test_ids) and used == set(man["splits"]["train"]) | set(man["splits"]["val"])
    assert info["fit_source"] == "train split of the dataset" and info["healthy_windows"] > 200 and info["train_experiments"] == len(man["splits"]["train"])
    assert info["hypothesis_train_events"] > 0 and hm.mu and det.bins
    res = se.evaluate_dataset(d, "engine_fitted")
    assert res["fit"]["fit_source"] == "dataset" and res["split"] == "test"
    with pytest.raises(ValueError):
        se.evaluate_dataset(d, "engine_fitted", fit_source="somewhere")


def test_run_evaluation_can_generate_its_dataset_and_validates_spec(tmp_path):
    with fake_engine():
        models = {}
        det, tt, hm, info = se.fit_engine_models(seed=2, budget="small")
        m = {"det": det, "tt": tt, "hm": hm, "pred": StubPredictor(), "info": info}
        out = se.run_evaluation({"mode": "as_deployed", "dataset": dict(n_experiments=6, duration_s=120, base_seed=3,
                                                                       fault_classes=("rotor_imbalance",), severity_range=(0.7, 0.9))},
                                datasets_dir=tmp_path, models={"as_deployed": m})
    assert list(out["results"]) == ["as_deployed"] and "comparison" not in out and (tmp_path / out["dataset_id"] / "manifest.json").is_file()
    with pytest.raises(ValueError):
        se.run_evaluation({"mode": "sideways", "dataset_id": "x"}, datasets_dir=tmp_path)
    with pytest.raises(ValueError):
        se.run_evaluation({"mode": "both"}, datasets_dir=tmp_path)
    with pytest.raises(KeyError):
        se.run_evaluation({"mode": "both", "dataset_id": "simds_000000000000"}, datasets_dir=tmp_path)


def test_evaluation_rejects_a_tampered_or_non_simulated_dataset(world, tmp_path):
    root, man, models = world
    import shutil
    d = tmp_path / "x"
    shutil.copytree(root / man["dataset_id"], d)
    mf = json.loads((d / "manifest.json").read_text())
    (d / "manifest.json").write_text(json.dumps({**mf, "provenance": "MEASURED"}))
    with pytest.raises(ds.DatasetProvenanceError):
        se.evaluate_dataset(d, "as_deployed", models=models)


# ----------------------------------------------------------------------------- the real bench_12v engine (no stand-in)
def test_fit_engine_models_on_the_real_engine_fast_path_is_quick_and_deterministic():
    import time
    t0 = time.perf_counter()
    det, tt, hm, info = se.fit_engine_models(seed=4, hypotheses=False)
    wall = time.perf_counter() - t0
    det2, tt2, _, _ = se.fit_engine_models(seed=4, hypotheses=False)
    assert hm is None and info["engine"] == "bench_12v" and info["thermal_tracker_fitted"] and det.bins
    assert wall < 8.0, f"fast path took {wall:.1f} s (integrator budget: ~5 s, measured about 1.6 s)"
    assert sorted(det.bins) == sorted(det2.bins) and all(np.array_equal(det.bins[k].mean, det2.bins[k].mean) for k in det.bins) and (tt.a, tt.b) == (tt2.a, tt2.b)


def test_fit_engine_models_on_the_real_engine_with_hypotheses():
    det, tt, hm, info = se.fit_engine_models(seed=4, budget="small")
    assert hm is not None and not info["hypotheses_without_enough_samples"] and info["wall_s"] < 40
    assert all(v >= 5 for v in info["hypothesis_runs"]["z_samples"].values())
