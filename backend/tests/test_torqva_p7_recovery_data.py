"""Recovery from damaged data, for the paths the older tests did not cover: a recording cut off in the middle of a line, a recording altered after it was
closed, lost or damaged warehouse files (the documented repair commands), and a damaged warehouse catalogue. All storage is temporary.
The procedures are in docs/deployment/BACKUP_AND_RECOVERY.md."""
import sqlite3
from pathlib import Path

import pytest

from torqva.intelligence.recordings import classify_session
from torqva.telemetry import recording_workspace as W
from torqva.telemetry.recording import SessionRecorder
from torqva.warehouse.platform import Warehouse
from torqva.warehouse.store import DamagedFile
from warehouse_fixtures import steady, write_recording


def _bytes(d):
    return {p.name: p.read_bytes() for p in d.iterdir()}


@pytest.fixture
def sessions(tmp_path):
    d = tmp_path / "sessions"
    d.mkdir()
    return d


@pytest.fixture
def workspace(tmp_path, sessions):
    return W.RecordingWorkspace(SessionRecorder(base_dir=sessions), index_path=tmp_path / "index.json", annotations_path=tmp_path / "ann.json")


def test_a_recording_without_a_stop_and_with_a_cut_off_line_is_recovered_without_touching_it(workspace, sessions):
    d = write_recording(sessions, "20261201_000090_physical", steady(20), close=False, raw_lines=["1796000020.0,15"])
    before = _bytes(d)
    out = workspace.recover_session(d.name)
    # the cut-off line has a readable time, so it is counted as a sample; its channels carry no validity flag and are therefore invalid, never a value of 15 rpm
    assert out["recovery"]["recovered_sample_count"] == 21 and out["quality"]["invalid_cells"] > 0
    assert _bytes(d) == before                                     # the summary goes to the annotations store, never into the session
    assert classify_session(d)["dataset_qualification"]["checksums_match"] is False


def test_a_recording_altered_after_it_was_closed_is_not_accepted_as_dataset_evidence(sessions):
    d = write_recording(sessions, "20261201_000091_physical", steady(20))
    assert classify_session(d)["dataset_qualification"]["checksums_match"] is True
    text = (d / "readings.csv").read_bytes()
    (d / "readings.csv").write_bytes(text.replace(b"1500.0", b"1501.0", 1))
    c = classify_session(d)
    assert c["dataset_qualification"]["checksums_match"] is False and any("checksums do not match" in r for r in c["dataset_qualification"]["reasons"])


def _damage(path, how):
    if how == "delete":
        path.unlink()
    else:
        b = bytearray(path.read_bytes())
        b[len(b) // 2] ^= 1
        path.write_bytes(bytes(b))


@pytest.fixture
def warehouse(tmp_path, sessions):
    write_recording(sessions, "20261201_000092_physical", steady(20))
    w = Warehouse(tmp_path / "warehouse", recordings=lambda: [sessions])
    assert w.update()["status"] == "SUCCEEDED"
    yield w
    w.close()


@pytest.mark.parametrize("how", ["delete", "flip"])
@pytest.mark.parametrize("table", ["silver.telemetry", "gold.session_summary"])
def test_a_lost_or_damaged_processed_file_is_rebuilt_from_the_raw_rows(warehouse, table, how):
    _damage(Path(warehouse.pipe.store.paths(table)[0]), how)
    assert warehouse.pipe.store.verify()
    assert warehouse.update(reprocess=True)["status"] == "SUCCEEDED"
    assert warehouse.pipe.store.verify() == []


@pytest.mark.parametrize("how", ["delete", "flip"])
def test_a_lost_or_damaged_raw_file_is_repaired_by_building_the_warehouse_again(tmp_path, sessions, how):
    """Recordings of one mode and month share a raw file, so forgetting one of them cannot repair it. The documented repair is to move the folder aside."""
    for i in range(3):
        write_recording(sessions, f"20261201_00009{i + 4}_physical", steady(20, cur=0.5 + i))
    root = tmp_path / "warehouse"
    w = Warehouse(root, recordings=lambda: [sessions])
    w.update()
    assert len(w.pipe.store.paths("bronze.telemetry")) == 1
    _damage(Path(w.pipe.store.paths("bronze.telemetry")[0]), how)
    found = w.pipe.store.verify()
    assert len(found) == 1
    # Nothing is built from damaged rows, and no step may hide the damage by copying them into a file with a new checksum.
    assert w.update(reprocess=True)["status"] == "FAILED"
    with pytest.raises(DamagedFile):
        w.forget("rec:20261201_000094_physical", "test")
    assert w.pipe.catalog.runs(1)[0]["status"] == "FAILED"
    assert w.pipe.store.compact("run", force=True) is not None and w.pipe.store.verify() == found
    w.close()
    root.rename(tmp_path / "warehouse.damaged")
    w = Warehouse(root, recordings=lambda: [sessions])
    try:
        assert w.update()["status"] == "SUCCEEDED" and w.pipe.store.verify() == []
    finally:
        w.close()


def test_a_damaged_catalogue_is_reported_and_left_as_it_is(tmp_path, sessions):
    root = tmp_path / "warehouse"
    write_recording(sessions, "20261201_000093_physical", steady(20))
    w = Warehouse(root, recordings=lambda: [sessions])
    w.update()
    w.close()
    for extra in root.glob("catalog.db-*"):
        extra.unlink()
    damaged = b"not a database" * 300
    (root / "catalog.db").write_bytes(damaged)
    w = Warehouse(root, recordings=lambda: [sessions])
    try:
        with pytest.raises(sqlite3.DatabaseError):
            w.update()
    finally:
        w.close()
    assert (root / "catalog.db").read_bytes() == damaged


def test_a_merge_leaves_damaged_small_files_alone(tmp_path):
    root = tmp_path / "rec"
    w = Warehouse(tmp_path / "warehouse", recordings=lambda: [root])
    try:
        for i in range(3):                                            # one run each: three small files of one partition
            write_recording(root, f"20261201_00010{i}_physical", steady(20, cur=0.5 + i))
            assert w.update()["status"] == "SUCCEEDED"
        paths = w.pipe.store.paths("bronze.telemetry")
        assert len(paths) == 3
        _damage(Path(paths[1]), "flip")
        found = w.pipe.store.verify()
        w.pipe.store.compact("run", force=True)
        assert w.pipe.store.verify() == found and set(paths) <= set(w.pipe.store.paths("bronze.telemetry"))
        assert len(w.pipe.store.paths("silver.telemetry")) == 1       # an undamaged partition is still merged
    finally:
        w.close()


def test_a_dataset_version_is_not_exported_from_a_damaged_file(warehouse):
    from torqva.warehouse.datasets import Builder
    _damage(Path(warehouse.pipe.store.paths("silver.telemetry")[0]), "flip")
    with pytest.raises(DamagedFile):
        warehouse.pipe.store.intact(["silver.telemetry"], {s["source_id"] for s in warehouse.pipe.catalog.sources()})
    b = Builder(warehouse.pipe)
    with pytest.raises(DamagedFile):
        b.build({"name": "damaged", "kind": "telemetry", "sources": [s["source_id"] for s in warehouse.pipe.catalog.sources()], "format": "parquet"}, user="test")
    assert b.versions() == []
