"""Phase 2 dataset extensions (additive DatasetSpec fields) and the feature contract v2. SIMULATED data only; everything is written under tmp_path."""
import collections
import json

import numpy as np
import pytest

from torqva.simulation import datasets as ds
from torqva.simulation import experiments as ex
from torqva.simulation import feature_contract as fc

BASE = {"n_experiments": 48, "duration_s": 120, "base_seed": 9001, "speed_range": [800.0, 1500.0], "recovery_fraction": 0.3,
        "noise_profiles": {"quiet": 0.6, "nominal": 1.0, "noisy": 2.0}}
RICH = {**BASE, "stratify_conditions": True, "engine_param_ranges": {"ra_ohm": [0.9, 1.1], "viscous_b": [0.8, 1.3], "r_th_c_per_w": [0.85, 1.15]},
        "n_motor_configs": 4, "operating_profiles": {"steady": 0.4, "speed_steps": 0.2, "stop_restart": 0.2, "load_steps": 0.2}, "intermittent_fraction": 0.25,
        "simultaneous_fraction": 0.25, "progressive_fraction": 0.25, "disturbance_fraction": 0.25, "onset_range": [0.15, 0.55], "extra_features": True,
        "split_fractions": [0.5, 0.15, 0.2, 0.15]}


def test_default_spec_does_not_serialise_any_additive_field():
    d = ds.DatasetSpec().to_dict()
    assert not (set(d) & set(ds._ADDITIVE_DEFAULTS))
    assert ds.DatasetSpec.from_dict(d).to_dict() == d
    legacy = ds.DatasetSpec.from_dict({"n_experiments": 200, "duration_s": 300, "base_seed": 4242, "recovery_fraction": 0.4, "noise_profiles": {"nominal": 1.0, "noisy": 2.0}})
    assert legacy.spec_hash().startswith("7b5d3133e6cb121f")                         # the recorded Baseline 1 / 2 spec hash


def test_additive_spec_round_trips_and_changes_the_hash():
    s = ds.DatasetSpec.from_dict(RICH)
    assert ds.DatasetSpec.from_dict(s.to_dict()).spec_hash() == s.spec_hash()
    assert s.spec_hash() != ds.DatasetSpec.from_dict(BASE).spec_hash()
    assert ds.DatasetSpec.from_dict({**BASE, "ramp_pct_per_s": 30.0}).spec_hash() != ds.DatasetSpec.from_dict(BASE).spec_hash()


@pytest.mark.parametrize("bad", [
    {"operating_profiles": {"nonsense": 1.0}}, {"engine_param_ranges": {"ra_ohm": [0.9, 1.1]}}, {"n_motor_configs": 3},
    {"engine_param_ranges": {"ra_ohm": [0.1, 1.1]}, "n_motor_configs": 2}, {"engine_param_ranges": {"load_torque_nm": [0.9, 1.1]}, "n_motor_configs": 2},
    {"intermittent_fraction": 1.5}, {"simultaneous_fraction": 0.5, "fault_classes": ["rotor_imbalance"]}, {"ramp_pct_per_s": 0.0}, {"onset_range": [0.5, 0.2]},
    {"split_fractions": [0.5, 0.2, 0.2, 0.2]}, {"split_fractions": [0.5, 0.5]}])
def test_additive_validation_rejects_bad_input(bad):
    with pytest.raises(ex.ScenarioError):
        ds.DatasetSpec.from_dict({**BASE, **bad})


def test_stratified_conditions_are_balanced_within_every_class():
    plan = ds.plan_experiments(ds.DatasetSpec.from_dict({**RICH, "n_experiments": 160}))
    by = collections.defaultdict(list)
    for p in plan:
        by[p["class"]].append(p)
    assert len(by) == 8
    for attr in ("noise_profile", "profile", "motor_config"):
        shares = {c: collections.Counter(p[attr] for p in ps) for c, ps in by.items()}
        for v in set().union(*shares.values()):
            counts = [shares[c][v] for c in by]
            assert max(counts) - min(counts) <= 1, (attr, v, counts)               # every class gets the same mix to within one experiment
    faulty = [p for p in plan if p["class"] != "healthy"]
    assert sum(p["secondary_class"] is not None for p in faulty) == pytest.approx(0.25 * len(faulty), abs=7)
    assert sum(1 for p in plan if "disturbance" in p) == pytest.approx(0.25 * len(plan), abs=8)
    inter = [p for p in faulty if p["scenario"]["faults"][0].get("intermittent_period_s")]
    assert len(inter) == pytest.approx(0.25 * len(faulty), abs=7)
    assert all(p["scenario"]["faults"][0]["start_s"] <= 0.55 * 120 for p in faulty)


def test_unstratified_legacy_mix_is_what_the_old_planner_did():
    a = ds.plan_experiments(ds.DatasetSpec.from_dict(BASE))
    b = ds.plan_experiments(ds.DatasetSpec.from_dict({**BASE, "ramp_pct_per_s": 30.0}))
    for x, y in zip(a, b):                                                           # the ramp twin changes only the ramp
        assert x["scenario"]["initial"]["ramp_pct_per_s"] != y["scenario"]["initial"]["ramp_pct_per_s"]
        x2, y2 = json.loads(json.dumps(x["scenario"])), json.loads(json.dumps(y["scenario"]))
        x2["initial"].pop("ramp_pct_per_s"); y2["initial"].pop("ramp_pct_per_s")
        assert x2 == y2 and x["split"] == y["split"] and x["scenario"]["seed"] == y["scenario"]["seed"]
    assert all("profile" not in p for p in a)                                        # no additive keys leak into a legacy plan


def test_motor_configurations_follow_config_seed_not_base_seed():
    s1 = ds.DatasetSpec.from_dict({**RICH, "config_seed": 5})
    s2 = ds.DatasetSpec.from_dict({**RICH, "config_seed": 6, "base_seed": 9001})
    c1, c2 = ds._motor_configs(s1), ds._motor_configs(s2)
    assert len(c1) == 4 and c1 != c2
    assert all(0.9 * 0.65 - 1e-6 <= c["ra_ohm"] <= 1.1 * 0.65 + 1e-6 for c in c1)
    assert ds._motor_configs(s1) == c1                                               # deterministic


def test_four_way_split_has_a_calibration_split_and_stays_disjoint():
    plan = ds.plan_experiments(ds.DatasetSpec.from_dict({**BASE, "n_experiments": 80, "split_fractions": [0.5, 0.2, 0.15, 0.15]}))
    sp = collections.defaultdict(list)
    for p in plan:
        sp[p["split"]].append(p["experiment_id"])
    assert set(sp) == {"train", "val", "test", "cal"}
    ds.assert_disjoint_splits(sp)
    for c in {p["class"] for p in plan}:
        assert {p["split"] for p in plan if p["class"] == c} == {"train", "val", "test", "cal"}


@pytest.fixture(scope="module")
def rich_dataset(tmp_path_factory):
    root = tmp_path_factory.mktemp("p2_rich")
    spec = ds.DatasetSpec.from_dict({**RICH, "n_experiments": 24, "duration_s": 90, "split_fractions": [0.6, 0.2, 0.2]})
    man = ds.generate_dataset(spec, root)
    return root / man["dataset_id"], man, spec, root


def test_rich_dataset_is_reproducible_verifiable_and_records_conditions(rich_dataset, tmp_path):
    d, man, spec, _ = rich_dataset
    ds.load_manifest(d, verify=True)
    assert man["files"]["features_ext.csv"]["rows"] == man["quality"]["expected_windows"] == 24 * 90          # one extras row per virtual second, delivered or not
    again = ds.generate_dataset(spec, tmp_path)
    assert again["content_hash"] == man["content_hash"]
    e0 = man["experiments"][0]
    assert {"profile", "motor_config", "engine_params"} <= set(e0)
    assert any(e["engine_params"] for e in man["experiments"])
    assert not (set(man["feature_columns"]) & set(fc.FORBIDDEN_MODEL_INPUTS) - {"t"})


def test_engine_parameters_of_a_configuration_reach_the_engine(rich_dataset):
    d, man, spec, _ = rich_dataset
    sc = json.loads((d / "scenarios.json").read_text(encoding="utf-8"))
    e = next(x for x in man["experiments"] if x["engine_params"])
    plain = ex.run_scenario(sc[e["experiment_id"]])
    tuned = ex.run_scenario(sc[e["experiment_id"]], params=e["engine_params"])
    assert plain["window_hash"] != tuned["window_hash"]                              # the configuration changes the data
    assert tuned["window_hash"] == e["window_hash"]                                  # and the stored dataset used it


def test_extras_rows_cover_every_second_and_cache_round_trips(rich_dataset, tmp_path):
    d, man, spec, _ = rich_dataset
    ext = list(ds.read_csv(d / "features_ext.csv"))
    assert len(ext) == man["quality"]["expected_windows"] >= man["quality"]["telemetry_rows"]
    assert set(ext[0]) == {"experiment_id"} | set(fc.EXTRA_COLUMNS)
    p = fc.build_feature_cache(d, tmp_path)
    c = fc.load_feature_cache(p, expect_hash=man["content_hash"])
    assert c["names"] == list(fc.DERIVED_NAMES) and len(c["exp"]) == 24
    X = c["exp"]["exp_00000"]["X"]
    assert X.shape[1] == len(fc.DERIVED_NAMES)
    assert np.isfinite(X[:, c["names"].index("adxl_kurt")]).mean() > 0.9
    with pytest.raises(ValueError):
        fc.load_feature_cache(p, expect_hash="0" * 64)
    assert fc.build_feature_cache(d, tmp_path) == p                                  # reused, keyed by content hash + schema version
    assert fc.FEATURE_SCHEMA_VERSION in p.name and man["content_hash"][:16] in p.name


def test_features_are_causal_and_never_use_time_or_labels(rich_dataset):
    d, man, spec, _ = rich_dataset
    rows = [r for r in ds.read_telemetry(d) if r["experiment_id"] == "exp_00003"]
    ext = [r for r in ds.read_csv(d / "features_ext.csv") if r["experiment_id"] == "exp_00003"]
    X, valid = fc.compute_features(rows, ext)
    k = 50
    rows2 = [dict(r) for r in rows]
    for r in rows2[k + 1:]:
        for key in ("vib_rms", "current", "housing", "rpm", "duty"):
            if r.get(key) is not None:
                r[key] = r[key] * 3.0 + 1.0
    X2, _ = fc.compute_features(rows2, ext)
    assert np.allclose(X[:k + 1], X2[:k + 1], equal_nan=True)                       # rows <= k are unaffected by anything after k
    for bad in fc.FORBIDDEN_MODEL_INPUTS:
        assert bad not in fc.DERIVED_NAMES
    # shifting the absolute time of every row changes nothing (t is a join key only)
    shifted = [{**r, "t": r["t"] + 1000.0} for r in rows]
    ext_s = [{**r, "t": r["t"] + 1000.0} for r in ext]
    X3, _ = fc.compute_features(shifted, ext_s)
    assert np.allclose(X, X3, equal_nan=True)


def test_invalid_windows_give_nan_features_not_zeros():
    rows = [{"t": float(i), "rpm": 1000.0, "setpoint": 1000.0, "driven": True, "duty": 30.0, "voltage": 10.0, "current": 0.5, "power": 5.0, "housing": 25.0,
             "ambient": 22.0, "vib_rms": 0.03, "v1x": 0.02, "v2x": 0.01, "v3x": 0.01, "vhf": 0.01, "valid": i != 5, "vib_crest": 3.0, "vib_dom_freq": 16.0,
             "sound_dbfs": -40.0, "sound_valid": True} for i in range(12)]
    X, valid = fc.compute_features(rows)
    ix = fc.DERIVED_NAMES.index
    assert not valid[5] and np.isnan(X[5, ix("current")]) and np.isnan(X[5, ix("vib_rms")]) and X[5, ix("age_valid_s")] == 1.0
    assert X[6, ix("age_valid_s")] == 0.0 and X[4, ix("age_valid_s")] == 0.0
    assert X[4, ix("i_per_krpm")] == pytest.approx(0.5)


def test_contract_table_flags_sim_only_features_and_covers_every_derived_name():
    defs = {f.name: f for f in fc.FEATURES}
    covered = set(defs) | {f"vband{i}" for i in range(8)}
    assert set(fc.DERIVED_NAMES) <= covered
    for n in fc.SIM_ONLY:
        assert (defs.get(n) or defs["vband0..vband7"]).sim_only
    assert {"adxl_kurt", "ina_i_std", "audio_kurt"} <= set(fc.SIM_ONLY)
    assert not (set(fc.SIM_ONLY) & set(fc.PHYSICAL_PATH)) and set(fc.SIM_ONLY) | set(fc.PHYSICAL_PATH) == set(fc.DERIVED_NAMES)
    assert fc.contract_hash() == fc.contract_hash()
