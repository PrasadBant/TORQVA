"""Phase 2 benchmark harness: the split guard and access log, the candidate interface, the extended metrics, and equivalence with the legacy evaluation.
SIMULATED data only. Everything is written under tmp_path."""
import json

import numpy as np
import pytest

from torqva.analysis import sim_evaluation as se
from torqva.simulation import datasets as ds
from torqva.simulation import experiments as ex

SPEC = {"n_experiments": 24, "duration_s": 120, "base_seed": 777, "speed_range": [800.0, 1500.0], "recovery_fraction": 0.4,
        "noise_profiles": {"nominal": 1.0, "noisy": 2.0}}


@pytest.fixture(scope="module")
def made(tmp_path_factory):
    root = tmp_path_factory.mktemp("p2_harness")
    man = ds.generate_dataset(ds.DatasetSpec.from_dict(SPEC), root)
    return root / man["dataset_id"], man


class _Threshold(se.Candidate):
    """A trivial candidate: flags a window whose vib_rms is above a constant. It records the keys it was given."""
    name = "threshold"

    def __init__(self):
        self.keys = set()

    def detect(self, rows):
        flags, scores = [], []
        for r in rows:
            self.keys |= set(r)
            v = r.get("vib_rms")
            flags.append(None if v is None else bool(v > 0.03))
            scores.append(v)
        return flags, scores, None


def test_guarded_split_is_refused_before_any_file_is_read(made, tmp_path, monkeypatch):
    d, _ = made
    log = tmp_path / "access.jsonl"

    def boom(*a, **k):
        raise AssertionError("telemetry was read")
    monkeypatch.setattr(ds, "read_telemetry", boom)
    with pytest.raises(se.SplitAccessError):
        se.run_candidate(_Threshold(), d, score_role="test", access_log=log)
    with pytest.raises(se.SplitAccessError):
        se.run_candidate(_Threshold(), d, score_role="test", final=False, purpose="x", access_log=log)
    assert not log.exists() or log.read_text() == ""
    for bad in ("test", "ood"):                         # a guarded role can never be a fit, select or calibrate role
        with pytest.raises(se.SplitAccessError):
            se.run_candidate(_Threshold(), d, score_role="val", fit_role=bad, access_log=log)
        with pytest.raises(se.SplitAccessError):
            se.run_candidate(_Threshold(), d, score_role="val", select_role=bad, access_log=log)
        with pytest.raises(se.SplitAccessError):
            se.run_candidate(_Threshold(), d, score_role="val", calibrate_role=bad, access_log=log)
    with pytest.raises(se.SplitAccessError):
        se.load_split(d, "test")


def test_final_access_needs_a_purpose_is_logged_and_is_allowed_once(made, tmp_path):
    d, man = made
    log = tmp_path / "access.jsonl"
    with pytest.raises(se.SplitAccessError):
        se.run_candidate(_Threshold(), d, score_role="test", final=True, access_log=log)           # no purpose
    c = _Threshold()
    r = se.run_candidate(c, d, score_role="test", final=True, purpose="unit test", access_log=log)
    assert r["final"] is True and r["score_role"] == "test" and r["n_experiments"] == len(man["splits"]["test"])
    entries = se.read_access_log(log)
    assert len(entries) == 1 and entries[0]["role"] == "test" and entries[0]["candidate"] == "threshold" and entries[0]["repeat"] is False
    with pytest.raises(se.SplitAccessError):                                                          # a second look is refused
        se.run_candidate(_Threshold(), d, score_role="test", final=True, purpose="again", access_log=log)
    assert len(se.read_access_log(log)) == 1
    se.run_candidate(_Threshold(), d, score_role="test", final=True, purpose="explicit repeat", access_log=log, allow_repeat=True)
    assert [e["repeat"] for e in se.read_access_log(log)] == [False, True]


def test_unguarded_roles_leave_no_log_entry_and_flag_selection_reuse(made, tmp_path):
    d, _ = made
    log = tmp_path / "access.jsonl"
    r = se.run_candidate(_Threshold(), d, score_role="val", access_log=log)
    assert not log.exists()
    assert r["selection_split_used_for_scoring"] is True and r["final"] is False
    r2 = se.run_candidate(_Threshold(), d, score_role="val", select_role=None, access_log=log)
    assert r2["selection_split_used_for_scoring"] is False


def test_candidate_sees_telemetry_columns_only(made):
    d, _ = made
    c = _Threshold()
    se.run_candidate(c, d, score_role="val")
    assert c.keys <= {"experiment_id"} | set(ex.FEATURE_COLUMNS)
    forbidden = {"fault_active", "fault_kinds", "hypothesis", "fault_level_max", "active_faults", "true_rpm", "split", "class", "noise_scale", "seed"}
    assert not (c.keys & forbidden)


def test_suite_roles_come_from_the_manifest_and_check_the_content_hash(made, tmp_path):
    d, man = made
    suite = {"suite_id": "unit-suite", "roles": {"train": {"dir": d.name, "content_hash": man["content_hash"], "split": "train"},
                                                   "val": {"dir": d.name, "content_hash": man["content_hash"], "split": "val"},
                                                   "test": {"dir": d.name, "content_hash": man["content_hash"], "split": "test"},
                                                   "ood": {"dir": d.name, "content_hash": "0" * 64, "split": None}}}
    sp = d.parent / "suite_manifest.json"
    sp.write_text(json.dumps(suite), encoding="utf-8")
    assert se.load_split(sp, "val").ids == man["splits"]["val"]
    with pytest.raises(se.SplitAccessError):
        se.load_split(sp, "ood")
    with pytest.raises(ds.DatasetProvenanceError):                     # wrong hash: refused (the access is logged first, so use a log under tmp_path)
        se.load_split(sp, "ood", final=True, purpose="hash check", access_log=tmp_path / "a.jsonl")
    with pytest.raises(KeyError):
        se.load_split(sp, "cal")


def test_existing_models_through_the_harness_match_the_legacy_evaluation(made):
    d, _ = made
    legacy = se.evaluate_dataset(d, "engine_fitted", split="val")
    new = se.run_candidate(se.ExistingModelsCandidate("engine_fitted"), d, score_role="val")
    for k in ("window_level", "per_fault_kind_window_recall", "event_level", "detection_latency_s", "classification", "recovery"):
        assert json.loads(json.dumps(legacy[k], default=str)) == json.loads(json.dumps(new[k], default=str)), k
    assert json.dumps(legacy["forecast"], sort_keys=True) == json.dumps(new["forecast"], sort_keys=True)
    e = new["extended"]
    assert e["events"]["n"] == new["event_level"]["events"] and e["events"]["detected"] == new["event_level"]["detected"]
    assert e["window_recall"]["scored_only"]["value"] == new["window_level"]["recall"]


def test_thermal_modes_and_feature_drop_are_switchable(made):
    d, man = made
    mm = dict(man)
    for mode in ("off", "engine", "engine_const", "fit_minb"):
        det, tt, hm, info = se.fit_from_dataset(d, mm, thermal=mode)
        assert info["thermal_mode"] == mode
        assert tt.fitted == (mode != "off") or mode == "fit_minb"
    det, tt, hm, info = se.fit_from_dataset(d, mm, thermal="engine_const")
    assert tt.b == pytest.approx(1.0 / (3.8 * 55.0)) and tt.a == pytest.approx(0.65 / 55.0)
    det, tt, hm, info = se.fit_from_dataset(d, mm, thermal="engine")
    assert tt.b == pytest.approx(1.0 / (3.8 * 55.0)) and tt.a > 0.65 / 55.0          # a is fitted: friction heating makes it several times Ra / C_th
    with pytest.raises(ValueError):
        se.fit_from_dataset(d, mm, thermal="nope")
    from torqva.simulation.sim import FEATURES, Window
    w = Window(t=1, rpm=1000, setpoint=1000, driven=True, duty=30, voltage=10, current=1, power=10, housing=30, ambient=22, vib_rms=0.03, v1x=0.02,
               v2x=0.01, v3x=0.01, vhf=0.01)
    before = w.features().copy()
    with se.feature_dropped(("vhf",)):
        x = w.features()
        assert x[FEATURES.index("vhf")] == 0.0 and x[FEATURES.index("vib_rms")] == before[FEATURES.index("vib_rms")]
    assert np.array_equal(w.features(), before)                                   # restored


# ----------------------------------------------------------------------------- metrics on constructed inputs
def _phase1(flags, t=None):
    t = t or [float(i) for i in range(len(flags))]
    return {"e": {"t": t, "flags": flags, "episodes": se.episodes_from_flags(flags), "decisions": [None] * len(se.episodes_from_flags(flags))}}


def _labels(n, onset, end, kind="rotor_imbalance"):
    rows = []
    for i in range(n):
        act = onset <= i <= end
        rows.append({"experiment_id": "e", "t": float(i), "active_faults": json.dumps([{"id": "F1", "kind": kind, "level": 0.5}] if act else [])})
    return rows


def test_event_with_zero_scored_windows_is_not_assessable_and_both_recalls_are_reported():
    flags = [False] * 20 + [None] * 40 + [False] * 40
    scn = {"e": {"initial": {"noise_scale": 1.0, "load_torque_nm": 0.0}, "stages": [{"at_s": 0.0, "command": "SET_SPEED", "rpm": 1000}],
                 "faults": [{"kind": "rotor_imbalance", "severity": 0.6}]}}
    r = se.score_extended(_phase1(flags), _labels(100, 20, 59), {"e": "rotor_imbalance"}, scn)
    assert r["events"]["n"] == 1 and r["events"]["assessable"] == 0 and r["events"]["not_assessable"] == 1
    assert r["events"]["recall_all_events"]["value"] == 0.0 and r["events"]["recall_assessable"]["value"] is None
    assert r["window_recall"]["scored_only"]["n"] == 0 and r["window_recall"]["unscored_as_miss"]["n"] == 40
    assert r["per_severity"]["0.55-0.75"]["events"] == 1


def test_partially_scored_event_recall_accountings_differ():
    flags = [False] * 20 + [True] * 20 + [None] * 20 + [False] * 40
    scn = {"e": {"initial": {"noise_scale": 1.0, "load_torque_nm": 0.0}, "stages": [{"at_s": 0.0, "command": "SET_SPEED", "rpm": 1000}],
                 "faults": [{"kind": "rotor_imbalance", "severity": 0.4}]}}
    r = se.score_extended(_phase1(flags), _labels(100, 20, 59), {"e": "rotor_imbalance"}, scn)
    assert r["events"]["detected"] == 1 and r["events"]["assessable"] == 1
    assert r["window_recall"]["scored_only"]["value"] == 1.0 and r["window_recall"]["unscored_as_miss"]["value"] == pytest.approx(0.5)


def test_healthy_transient_fpr_counts_only_fault_free_windows_after_a_stage():
    flags = [True] * 5 + [False] * 15 + [None] * 5 + [False] * 75
    scn = {"e": {"initial": {"noise_scale": 1.0, "load_torque_nm": 0.0}, "stages": [{"at_s": 0.0, "command": "SET_SPEED", "rpm": 1000}], "faults": []}}
    r = se.score_extended(_phase1(flags), _labels(100, 1000, 1000), {"e": "healthy"}, scn)["healthy_transient"]
    assert r["transient_windows"] == 21 and r["scored"] == 20 and r["unscored"] == 1          # t = 0..20 are within 20 s of the start stage
    assert r["fpr_scored"]["k"] == 5 and r["fpr_scored"]["n"] == 20
    assert r["fpr_steady_healthy"]["k"] == 0


def test_wilson_matches_known_values_and_ece_is_zero_when_calibrated():
    lo, hi = se.wilson(16, 35)
    assert lo == pytest.approx(0.305, abs=0.002) and hi == pytest.approx(0.618, abs=0.002)        # the interval quoted in AI_BASELINE.md
    assert se.wilson(0, 0) is None
    rng = np.random.RandomState(0)
    p = rng.uniform(0.5, 1.0, 20000)
    c = rng.uniform(size=p.size) < p
    assert se.ece(p, c)["ece"] < 0.02
    assert se.ece(p, np.ones(p.size, bool))["ece"] > 0.1
    assert se.ece([], []) is None


def test_block_conformal_covers_heldout_blocks_at_the_target_level():
    rng = np.random.RandomState(1)

    def blocks(n_blocks):
        out = {}
        for b in range(n_blocks):
            scale = rng.uniform(0.5, 2.0)                     # blocks differ: an experiment-level scale (windows of one experiment are not exchangeable)
            out[f"b{b}"] = np.abs(rng.normal(0, scale, (40, 3)))
        return out
    cal, test = blocks(60), blocks(400)
    hw = se.conformal_block_halfwidth(cal, alpha=0.1)
    assert hw.shape == (3,) and np.all(hw > 0)
    cover = np.mean([np.mean(b <= hw) for b in test.values()])
    assert cover >= 0.88                                      # at the nominal 0.90 level, up to sampling error of 400 blocks
    with pytest.raises(ValueError):
        se.conformal_block_halfwidth({})


def test_forecast_horizon_scoring_reports_bias_and_coverage_per_bin():
    H = 30
    o = {"experiment_id": "e", "t": 40.0, "status": "ok"}
    for s in se.SIGNALS:
        y = np.linspace(0, 3, H)
        o[s] = {"y": y.tolist(), "mean": (y + 0.5).tolist(), "lo": (y - 0.2).tolist(), "hi": (y + 1.0).tolist(), "persistence": np.zeros(H).tolist()}
    r = se.score_forecast_horizons([o])
    b = r["signals"]["rpm"]["1-5"]
    assert b["bias"] == pytest.approx(0.5) and b["mae"] == pytest.approx(0.5) and b["coverage"] == 1.0 and b["mean_width"] == pytest.approx(1.2)


def test_candidate_gets_blind_rows_and_a_split_exposes_only_its_own_experiments(made):
    d, man = made
    seen = {}

    class Spy(se.Candidate):
        name = "spy"

        def detect(self, rows):
            seen.setdefault("keys", set()).update(*[set(r) for r in rows])
            seen.setdefault("t0", []).append(rows[0]["t"])
            return [None] * len(rows), [None] * len(rows), None
    se.run_candidate(Spy(), d, score_role="val")
    assert "experiment_id" not in seen["keys"]
    assert min(seen["t0"]) >= 1000.0                      # t is offset: the absolute time of a window is not what the candidate sees
    tr = se.load_split(d, "train")
    assert set(tr.manifest["splits"]["train"]) == set(tr.ids) and not tr.manifest["splits"]["test"]
    assert set(tr.classes) == set(tr.ids) and len(tr.manifest["experiments"]) == len(tr.ids)


def test_marked_directory_is_guarded_whatever_the_role_name_and_the_low_level_readers_refuse(made, tmp_path):
    import shutil
    d, man = made
    frozen = tmp_path / "frozen" / d.name
    shutil.copytree(d, frozen)
    (frozen / ds.GUARD_MARKER).write_text("{}", encoding="utf-8")
    log = tmp_path / "a.jsonl"
    with pytest.raises(se.SplitAccessError):
        se.load_split(frozen, "train")                                        # reached under an innocent role name
    with pytest.raises(se.SplitAccessError):
        se.run_candidate(_Threshold(), frozen, score_role="train", access_log=log)
    with pytest.raises(ds.GuardedDatasetError):
        list(ds.read_telemetry(frozen))
    with pytest.raises(ds.GuardedDatasetError):
        list(ds.read_labels(frozen))
    with pytest.raises(ds.GuardedDatasetError):
        se.fit_from_dataset(frozen, man)
    with pytest.raises(ds.GuardedDatasetError):
        se.evaluate_dataset(frozen, "engine_fitted", split="val")
    from torqva.simulation import feature_contract as fc
    with pytest.raises(ds.GuardedDatasetError):
        fc.build_feature_cache(frozen, tmp_path / "cache")
    assert not log.exists()
    sp = se.load_split(frozen, "train", final=True, purpose="unit test", access_log=log)   # the logged final path opens it
    assert next(iter(sp.rows().values()))
    assert se.read_access_log(log)[0]["role"] == "train"
    assert se.is_guarded_role("ood_motor") and se.is_guarded_role("test") and not se.is_guarded_role("val")


def test_default_access_log_sits_next_to_the_suite_and_is_never_a_machine_path(made, tmp_path, monkeypatch):
    d, man = made
    monkeypatch.delenv(se.ACCESS_LOG_ENV, raising=False)
    assert se.access_log_path(None, d) == d.resolve().parent / "ACCESS_LOG.jsonl"
    with pytest.raises(ValueError):
        se.access_log_path(None, None)
    monkeypatch.setenv(se.ACCESS_LOG_ENV, str(tmp_path / "env.jsonl"))
    assert se.access_log_path(None, d) == tmp_path / "env.jsonl"


# ----------------------------------------------------------------------------- Stage 2 additions: one FPR definition, elapsed-time bins, feature usage, bootstrap
def test_fpr_all_healthy_counts_unscored_as_no_alarm_and_bins_by_elapsed_time():
    flags = [True] * 5 + [False] * 15 + [None] * 5 + [False] * 35 + [True] * 10 + [False] * 30         # 100 healthy windows, 5 s of it unscored
    scn = {"e": {"initial": {}, "stages": [{"at_s": 0.0, "command": "SET_SPEED", "rpm": 1000}], "faults": []}}
    r = se.score_fpr_definitions(_phase1(flags), _labels(100, 1000, 1000), scn)
    a = r["fpr_all_healthy"]
    assert a["healthy_windows"] == 100 and a["k"] == 15 and a["n"] == 100 and a["unscored"] == 5      # unscored in the denominator, never an alarm
    assert r["fpr_scored_healthy"]["n"] == 95 and r["fpr_scored_healthy"]["k"] == 15
    assert r["fpr_healthy_transient"]["k"] == 5 and r["fpr_healthy_transient"]["n"] == 20
    assert r["fpr_steady"]["k"] == 10
    b = r["fpr_by_elapsed_time"]
    assert list(b) == ["0-60s", "60-120s"] and b["0-60s"]["k"] == 5 and b["60-120s"]["k"] == 10
    assert r["per_experiment_healthy"]["e"] == [15, 80, 5]


def test_feature_usage_flags_sim_only_unverified_and_forbidden_columns():
    class C(se.Candidate):
        name = "c"
        feature_columns = ("vib_rms", "adxl_kurt", "vhf", "t")
    u = se.feature_usage(C())
    assert u["uses_sim_only_features"] is True and u["sim_only_columns"] == ["adxl_kurt"]
    assert u["physical_unverified_columns"] == ["vhf"] and u["forbidden_columns"] == ["t"]
    assert se.feature_usage(se.Candidate())["uses_sim_only_features"] is None                          # undeclared is not clean
    ex_ = se.feature_usage(se.ExistingModelsCandidate("as_deployed"))
    assert ex_["uses_sim_only_features"] is False and "vhf" in ex_["physical_unverified_columns"]


def test_run_candidate_reports_fpr_definitions_bootstrap_with_a_fixed_seed(made):
    d, _ = made
    r1 = se.run_candidate(_Threshold(), d, score_role="val")
    r2 = se.run_candidate(_Threshold(), d, score_role="val")
    assert r1["fpr_definitions"]["fpr_all_healthy"]["n"] >= r1["fpr_definitions"]["fpr_scored_healthy"]["n"]
    bs = r1["bootstrap"]
    assert bs["seed"] == se.BOOTSTRAP_SEED and bs["n_clusters"] == r1["n_experiments"]
    assert bs == r2["bootstrap"]                                                                       # fixed seed: identical
    lo, hi = bs["fpr_all_healthy"]["ci95"]
    assert lo <= bs["fpr_all_healthy"]["value"] <= hi
    assert r1["feature_usage"]["declared"] is False
    ex_r = se.run_candidate(se.ExistingModelsCandidate("engine_fitted", forecast=False), d, score_role="val")
    assert ex_r["bootstrap"]["event_recall_all_events"]["value"] == pytest.approx(ex_r["extended"]["events"]["recall_all_events"]["value"])
    mf = ex_r["extended"]["classification_extended"]["macro_f1"]
    if mf is not None:
        assert ex_r["bootstrap"]["macro_f1"]["value"] == pytest.approx(mf)


def test_run_candidates_fits_once_and_opens_each_guarded_role_once_for_all_candidates(made, tmp_path):
    d, _ = made
    log = tmp_path / "a.jsonl"
    a, b = _Threshold(), _Threshold()
    b.name = "threshold2"
    out = se.run_candidates([a, b], d, score_roles=["test"], final=True, purpose="unit", access_log=log)
    assert set(out["results"]["test"]) == {"threshold", "threshold2"}
    lines = se.read_access_log(log)
    assert len(lines) == 1 and lines[0]["role"] == "test" and lines[0]["repeat"] is False             # one opening serves both candidates
    with pytest.raises(se.SplitAccessError):
        se.run_candidates([a], d, score_roles=["test"], final=True, purpose="unit", access_log=log)  # a second opening is refused
    with pytest.raises(se.SplitAccessError):
        se.run_candidates([a], d, score_roles=["test"], final=False, access_log=log)
    with pytest.raises(ValueError):
        se.run_candidates([a, _Threshold()], d, score_roles=["val"])


def test_dry_run_role_map_scores_val_in_place_of_guarded_roles_without_opening_them(made, tmp_path, monkeypatch):
    d, _ = made
    log = tmp_path / "dry.jsonl"
    out = se.run_candidates([_Threshold()], d, score_roles=["test", "ood"], role_map={"test": "val", "ood": "val"}, access_log=log)
    assert set(out["results"]) == {"test", "ood"}
    assert all(r["threshold"]["score_role"] == "val" and r["threshold"]["requested_role"] in ("test", "ood") for r in out["results"].values())
    assert not log.exists() or log.read_text() == ""


# ----------------------------------------------------------------------------- Stage 3 additions: paired forecast CIs, non-single events, raw outputs
def _origin(eid, err_model, err_pers, t=10.0):
    y = np.linspace(1.0, 2.0, se.FORECAST_H)
    o = {"experiment_id": eid, "t": t, "status": "ok"}
    for s_ in se.SIGNALS:
        o[s_] = {"y": y, "mean": y + err_model, "lo": y - 1, "hi": y + 1, "persistence": y + err_pers}
    return o


def test_forecast_paired_reports_model_minus_persistence_with_a_cluster_interval():
    origins = [_origin(f"e{i}", 0.1, 0.5) for i in range(6)] + [_origin(f"e{i}", -0.1, 0.4, t=20.0) for i in range(6)]
    r = se.score_forecast_paired(origins, n_boot=200)
    c = r["signals"]["housing"]["all"]
    assert c["mae_model"] == pytest.approx(0.1) and c["mae_persistence"] == pytest.approx(0.45, abs=0.06)
    assert c["mae_diff"]["value"] < 0 and c["mae_diff"]["ci95"][1] < 0 and c["rmse_diff"]["ci95"][1] < 0
    assert set(r["signals"]["rpm"]) == {"1-5", "6-10", "11-20", "21-30", "all"}
    assert se.score_forecast_paired([])["signals"] == {}
    assert se.score_forecast_paired(origins, n_boot=200) == r                                         # fixed seed


def test_non_single_events_are_scored_and_their_diagnosis_outcomes_counted():
    mk = lambda hy, un, det, d: {"hyps": hy, "unmapped": un, "single": len(hy) == 1 and not un, "detected": det, "assessable": True,  # noqa: E731
                                 "decision": d, "outcome": ("missed" if not det else str((d or {}).get("label", "not_decided")))}
    ev = [mk(["a", "b"], [], True, {"decided": True, "label": "unknown", "top": "a"}), mk(["a", "b"], [], True, {"decided": True, "label": "confident", "top": "a"}),
          mk(["a"], ["sensor_frozen"], False, None), mk(["a"], [], True, {"decided": True, "label": "confident", "top": "a"})]
    r = se._non_single_summary(ev)
    assert r["multi_hypothesis"]["events"] == 2 and r["multi_hypothesis"]["outcomes"] == {"unknown": 1, "confident": 1} and r["multi_hypothesis"]["abstained_or_unknown"] == 1
    assert r["unmapped_kind_only"]["events"] == 1 and r["unmapped_kind_only"]["detected"] == 0
    assert r["all_non_single"]["events"] == 3 and r["all_non_single"]["recall_all_events"]["k"] == 2


def test_raw_outputs_allow_an_offline_recount_of_the_flags_and_truth():
    flags = [False] * 5 + [None] * 2 + [True] * 6
    p1 = _phase1(flags)
    p1["e"]["scores"] = [0.5] * 13
    raw = se.raw_outputs(p1, [_origin("e", 0.1, 0.2)], _labels(13, 5, 12), {"e": "rotor_imbalance"})
    e = raw["experiments"]["e"]
    assert e["flags"].count(None) == 2 and e["flags"].count(1) == 6 and sum(e["obs"]) == 8 and len(e["t"]) == 13
    assert json.loads(json.dumps(raw))["classes"] == {"e": "rotor_imbalance"} and len(raw["forecast_origins"]) == 1


def test_run_candidates_keep_raw_and_multiple_breakdown_tags(made):
    d, _ = made
    out = se.run_candidates([_Threshold()], d, score_roles=["val"], keep_raw=True)
    r = out["results"]["val"]["threshold"]
    assert set(r["raw"]["experiments"]) == set(se.load_split(d, "val").ids)
    bd = r["extended"]["breakdowns"]
    assert any(k.startswith("ambient_bin_c=") for k in bd) and any(k.startswith("load_bin_nm=") for k in bd) and any(k.startswith("simultaneous_faults=") for k in bd)
    assert "non_single_events" in r["extended"] and "outcome" in (r["extended"]["event_rows"][0] if r["extended"]["event_rows"] else {"outcome": 1})
    assert "raw" not in se.run_candidates([_Threshold()], d, score_roles=["val"])["results"]["val"]["threshold"]
