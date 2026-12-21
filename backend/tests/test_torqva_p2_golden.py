"""Phase 2 reproduction pin (SIMULATED data only). Written BEFORE any Phase 2 change to datasets.py or sim_evaluation.py, computed on the then-current code.

A small fixed spec (24 experiments x 120 s) pins (1) the dataset content hash and (2) a digest of the full evaluation result of both modes on the
test and the validation split. If a later change moves either value on purpose (a behaviour change of the generator or the evaluation), the change
must say so and the pin is updated with the evidence in the commit message; a change that was meant to be additive must leave both untouched.

The full Baseline 2 reproduction (200 x 300 s, about 3 minutes) is scripts/simulation/p2_reproduce_baseline2.py.
"""
import hashlib
import json

from torqva.analysis import sim_evaluation as se
from torqva.simulation import datasets as ds

GOLDEN_SPEC = {"n_experiments": 24, "duration_s": 120, "base_seed": 777, "speed_range": [800.0, 1500.0], "recovery_fraction": 0.4,
               "noise_profiles": {"nominal": 1.0, "noisy": 2.0}}
GOLDEN_ID = "simds_286b4fb78093"
GOLDEN_CONTENT_HASH = "da8c201dfa08258793f0cfa1da406a08835786b7febce9722a853b067ee438f3"
GOLDEN_DIGEST = {"test": "fd35e0ff6b41a0c292d7612c1aa04a9bb03e3f5a7ecc115ae686193cad3b31e7",
                 "val": "b5d3fc95ea690c413534d4aa361bff1342ee2fce9ab0414078884a1407c27255"}
BASELINE2_ID = "simds_d4fef4421254"
BASELINE2_HASH = "5ab1109d2484353e05cc53a2907ed1ac16548f4831910277ba4f181b1e02f028"
BASELINE2_SPEC = {"n_experiments": 200, "duration_s": 300, "base_seed": 4242, "recovery_fraction": 0.4, "noise_profiles": {"nominal": 1.0, "noisy": 2.0}}


def _strip(o):
    if isinstance(o, dict):
        return {k: _strip(v) for k, v in o.items() if k not in ("wall_s", "wall_clock", "generation_s")}
    if isinstance(o, list):
        return [_strip(v) for v in o]
    return o


def _digest(o) -> str:
    return hashlib.sha256(json.dumps(_strip(o), sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")).hexdigest()


def test_golden_dataset_and_evaluation_are_pinned(tmp_path):
    man = ds.generate_dataset(ds.DatasetSpec.from_dict(GOLDEN_SPEC), tmp_path)
    assert man["dataset_id"] == GOLDEN_ID
    assert man["content_hash"] == GOLDEN_CONTENT_HASH
    for split, want in GOLDEN_DIGEST.items():
        out = se.run_evaluation({"dataset_id": man["dataset_id"], "mode": "both", "split": split, "fit_budget": "small"}, datasets_dir=tmp_path)
        assert _digest(out) == want, f"evaluation result of the {split} split changed"


def test_baseline2_spec_still_plans_the_recorded_dataset_id():
    """The default spec of Baseline 2 keeps its identity (spec hash -> dataset id) when DatasetSpec grows additive fields. The id folds in the engine
    version and parameter hash, so this also fails if the engine parameters change; the full content hash is checked by p2_reproduce_baseline2.py."""
    from torqva.simulation import experiments as ex
    spec = ds.DatasetSpec.from_dict(BASELINE2_SPEC)
    engine = ex.engine_info()
    did = "simds_" + hashlib.sha256((spec.spec_hash() + "|" + str(engine["engine_version"]) + "|" + str(engine["param_hash"])).encode()).hexdigest()[:12]
    assert did == BASELINE2_ID
    assert spec.spec_hash().startswith("7b5d3133e6cb121f")
