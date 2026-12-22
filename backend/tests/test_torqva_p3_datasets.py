"""Phase 3 reliability of stored simulated datasets: a damaged or half-written directory never breaks the listing and is never served as a dataset, and an
interrupted or failed generation leaves nothing that reads as one. All storage is temporary."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from torqva.simulation import datasets as ds

SPEC = {"n_experiments": 3, "duration_s": 60}


def _spec():
    return ds.DatasetSpec.from_dict(SPEC).validate()


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    root = tmp_path_factory.mktemp("ds")
    return root, ds.generate_dataset(_spec(), root)


def _copy(built, tmp_path):
    root, m = built
    out = tmp_path / "root"
    shutil.copytree(root, out)
    return out, m["id"]


@pytest.mark.parametrize("damage", ["not_an_object", "no_quality", "truncated", "wrong_types"])
def test_one_damaged_manifest_never_hides_the_other_datasets(built, tmp_path, damage):
    root, did = _copy(built, tmp_path)
    bad = root / "simds_000000000000"
    shutil.copytree(root / did, bad)
    m = json.loads((bad / "manifest.json").read_text(encoding="utf-8"))
    m["id"] = m["dataset_id"] = bad.name
    text = {"not_an_object": "[1, 2]", "no_quality": json.dumps({k: v for k, v in m.items() if k != "quality"}),
            "truncated": json.dumps(m)[:200], "wrong_types": json.dumps({**m, "splits": 5})}[damage]
    (bad / "manifest.json").write_text(text, encoding="utf-8")
    assert [d["id"] for d in ds.list_datasets(root)] == [did]
    with pytest.raises((ds.DatasetProvenanceError, ValueError)):
        ds.export_dataset(root, bad.name, "zip")


def test_a_dataset_with_a_missing_data_file_is_refused_as_invalid_not_a_server_error(built, tmp_path):
    root, did = _copy(built, tmp_path)
    (root / did / "telemetry.csv").unlink()
    with pytest.raises(ds.DatasetProvenanceError):
        ds.export_dataset(root, did, "csv")


def test_a_leftover_work_directory_is_not_listed_as_a_dataset(built, tmp_path):
    """A process killed after the manifest was written but before the rename leaves a complete-looking `.tmp_` directory."""
    root, did = _copy(built, tmp_path)
    shutil.copytree(root / did, root / f".tmp_{did}_1234_5678")
    assert [d["id"] for d in ds.list_datasets(root)] == [did]


def test_a_full_disk_during_generation_leaves_nothing_behind(tmp_path, monkeypatch):
    def full(*a, **k):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(ds, "_sha256_file", full)
    with pytest.raises(OSError):
        ds.generate_dataset(_spec(), tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_a_killed_generation_leaves_only_a_work_directory_that_is_never_a_dataset(tmp_path):
    code = ("import sys,time\nfrom torqva.simulation import datasets as ds\n"
            "ds._sha256_file = lambda p: time.sleep(120)\n"                    # stop just before the manifest: the longest window a kill can hit
            f"ds.generate_dataset(ds.DatasetSpec.from_dict({_spec().to_dict()!r}), sys.argv[1])\n")
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1])}
    p = subprocess.Popen([sys.executable, "-c", code, str(tmp_path)], env=env)
    try:
        deadline = time.time() + 90
        while time.time() < deadline and not list(tmp_path.glob(".tmp_*/splits.json")):
            assert p.poll() is None
            time.sleep(0.2)
        assert list(tmp_path.glob(".tmp_*/splits.json"))
    finally:
        p.kill()
        p.wait(30)
    assert ds.list_datasets(tmp_path) == []
    m = ds.generate_dataset(_spec(), tmp_path)                                   # the leftover does not block the same dataset
    assert [d["id"] for d in ds.list_datasets(tmp_path)] == [m["id"]]
