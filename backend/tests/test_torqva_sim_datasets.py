"""Dataset generation, isolation, reproducibility, splits, export and the job manager. Uses the compat stand-in engine (tests/sim_fake_engine.py) so
the file formats and logic are tested fast; the real engine is exercised in test_torqva_sim_experiments.py. Tests write only to tmp_path."""
import csv
import hashlib
import io
import json
import threading
import time
import zipfile
from pathlib import Path

import pytest
from sim_fake_engine import fake_engine

from torqva.simulation import datasets as ds
from torqva.simulation import experiments as ex
from torqva.simulation import jobs
from torqva.simulation.jobs import Cancelled, JobManager

LABEL_LEAK_NAMES = {"fault_active", "hypothesis", "fault_kinds", "fault_level_max", "active_faults", "true_rpm", "n_active_faults", "step", "split",
                    "severity", "class", "load_torque_nm", "fault_sensor_dropout"}


def small_spec(**kw):
    d = dict(n_experiments=12, duration_s=90, fault_classes=("rotor_imbalance", "mechanical_looseness", "bearing_degradation"), base_seed=7,
             severity_range=(0.5, 0.9), recovery_fraction=0.5)
    d.update(kw)
    return ds.DatasetSpec.from_dict(d)


@pytest.fixture(scope="module")
def made(tmp_path_factory):
    root = tmp_path_factory.mktemp("sim_datasets")
    with fake_engine():
        m = ds.generate_dataset(small_spec(), root)
    return root, m


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


# ----------------------------------------------------------------------------- spec
def test_spec_validation_and_roundtrip():
    s = small_spec()
    assert ds.DatasetSpec.from_dict(s.to_dict()).spec_hash() == s.spec_hash()
    for bad in ({"n_experiments": 0}, {"speed_range": (2000, 1000)}, {"fault_classes": ("nope",)}, {"split_fractions": (0.5, 0.2, 0.2)},
                {"duration_s": 10}, {"seeds": (1, 2)}, {"noise_profiles": {}}, {"class_distribution": {"zzz": 1}}, {"recovery_fraction": 2}, {"bogus": 1}):
        with pytest.raises(ValueError):
            ds.DatasetSpec.from_dict({**small_spec().to_dict(), **bad})
    with pytest.raises(ValueError):
        ds.DatasetSpec.from_dict("x")


def test_plan_is_deterministic_stratified_and_disjoint():
    spec = small_spec(n_experiments=40, class_distribution={"healthy": 2, "rotor_imbalance": 1, "mechanical_looseness": 1, "bearing_degradation": 1})
    a, b = ds.plan_experiments(spec), ds.plan_experiments(spec)
    assert [(p["experiment_id"], p["class"], p["split"], p["scenario"]["seed"]) for p in a] == [(p["experiment_id"], p["class"], p["split"], p["scenario"]["seed"]) for p in b]
    counts = {}
    for p in a:
        counts[p["class"]] = counts.get(p["class"], 0) + 1
    assert counts["healthy"] == 16 and sum(counts.values()) == 40
    by_split = {s: {p["experiment_id"] for p in a if p["split"] == s} for s in ds.SPLITS}
    ds.assert_disjoint_splits(by_split)
    assert sum(len(v) for v in by_split.values()) == 40
    for cls in counts:                                                                 # every class reaches val and test
        assert {p["split"] for p in a if p["class"] == cls} == set(ds.SPLITS)
    assert len({p["scenario"]["seed"] for p in a}) == 40
    with pytest.raises(AssertionError):
        ds.assert_disjoint_splits({"train": ["a", "b"], "test": ["b"]})


def test_explicit_seeds_and_recovery_faults():
    spec = small_spec(n_experiments=6, seeds=(11, 12, 13, 14, 15, 16), recovery_fraction=1.0)
    plan = ds.plan_experiments(spec)
    assert [p["scenario"]["seed"] for p in plan] == [11, 12, 13, 14, 15, 16]
    faulty = [p for p in plan if p["class"] != "healthy"]
    assert faulty and all(p["scenario"]["faults"][0]["duration_s"] for p in faulty)


# ----------------------------------------------------------------------------- generation
def test_files_manifest_and_provenance(made):
    root, m = made
    d = root / m["dataset_id"]
    assert m["id"] == m["dataset_id"] and m["provenance"] == "SIMULATED" and m["origin"] == "simulation" and m["generator"].endswith("generate_dataset")
    for k in ("engine", "spec", "seeds", "units", "sampling", "label_definitions", "experiments", "quality", "files", "splits", "content_hash", "wall_clock"):
        assert k in m, k
    assert m["engine"]["engine"] == "bench_12v" and m["engine"]["param_hash"] and "engine_version" in m["engine"]
    assert set(m["files"]) == set(ds.DATA_FILES) and all(m["files"][n]["sha256"] == sha(d / n) for n in ds.DATA_FILES)
    assert len(m["seeds"]) == 12 and m["units"]["housing"] == "degC" and m["sampling"]["window_hz"] == 1.0
    assert all(e["virtual_time_s"] == [0.0, 90.0] and e["scenario_hash"] for e in m["experiments"])
    q = m["quality"]
    assert q["telemetry_rows"] == 12 * 90 == m["files"]["telemetry.csv"]["rows"] and q["label_rows"] == m["files"]["labels.csv"]["rows"] == 12 * 90
    assert q["invalid_rows"] == 0 and q["missing_windows"] == 0 and "missing_cells_per_sensor" in q
    assert ds.load_manifest(d)["content_hash"] == m["content_hash"]
    assert [x["id"] for x in ds.list_datasets(root)] == [m["id"]]
    assert not [p for p in root.iterdir() if p.name.startswith(".tmp")]


def test_telemetry_has_features_only_and_labels_live_in_a_separate_file(made):
    root, m = made
    d = root / m["dataset_id"]
    head_t = next(csv.reader(open(d / "telemetry.csv", encoding="utf-8")))
    head_l = next(csv.reader(open(d / "labels.csv", encoding="utf-8")))
    assert head_t == ["experiment_id"] + list(ex.FEATURE_COLUMNS)
    assert not (set(head_t) & LABEL_LEAK_NAMES)
    assert head_l == ["experiment_id"] + list(ex.LABEL_COLUMNS)
    assert any(r["fault_active"] for r in ds.read_labels(d)) and not all(r["fault_active"] for r in ds.read_labels(d))
    tel = list(ds.read_telemetry(d))
    assert tel[0]["experiment_id"] == "exp_00000" and isinstance(tel[0]["rpm"], float)
    scen = json.loads((d / "scenarios.json").read_text())
    assert set(scen) == {e["experiment_id"] for e in m["experiments"]}          # fault schedules live on the label side


def test_splits_are_by_experiment_and_cover_everything(made):
    root, m = made
    d = root / m["dataset_id"]
    sp = json.loads((d / "splits.json").read_text())
    ds.assert_disjoint_splits(sp)
    assert sorted(sum(sp.values(), [])) == sorted(e["experiment_id"] for e in m["experiments"]) and sp == m["splits"] and m["split_unit"] == "experiment"
    tel_ids = {}
    for r in ds.read_telemetry(d):
        tel_ids.setdefault(r["experiment_id"], 0)
        tel_ids[r["experiment_id"]] += 1
    assert set(tel_ids) == set(sum(sp.values(), []))
    for s, ids in sp.items():
        assert ids, s


def test_reproducible_byte_identical_data_files(made, tmp_path):
    root, m1 = made
    with fake_engine():
        time.sleep(0.01)
        m2 = ds.generate_dataset(small_spec(), tmp_path)
    assert m1["dataset_id"] == m2["dataset_id"] and m1["content_hash"] == m2["content_hash"]
    for n in ds.DATA_FILES:
        assert sha(root / m1["dataset_id"] / n) == sha(tmp_path / m2["dataset_id"] / n), n
    strip = lambda m: {k: v for k, v in m.items() if k != "wall_clock"}
    assert strip(m1) == strip(m2)
    with fake_engine():
        m3 = ds.generate_dataset(small_spec(base_seed=8), tmp_path)
    assert m3["dataset_id"] != m1["dataset_id"] and m3["files"]["telemetry.csv"]["sha256"] != m1["files"]["telemetry.csv"]["sha256"]


def test_existing_dataset_not_overwritten_without_flag(made):
    root, m = made
    with fake_engine(), pytest.raises(FileExistsError):
        ds.generate_dataset(small_spec(), root)


def test_cancellation_leaves_nothing_behind(tmp_path):
    ev = threading.Event()

    def prog(f, msg):
        if f >= 0.2:
            ev.set()
    with fake_engine(), pytest.raises(Cancelled):
        ds.generate_dataset(small_spec(n_experiments=20), tmp_path, cancel=ev, progress=prog)
    assert list(tmp_path.iterdir()) == []
    ev2 = threading.Event()
    ev2.set()
    with fake_engine(), pytest.raises(Cancelled):
        ds.generate_dataset(small_spec(), tmp_path, cancel=ev2)
    assert list(tmp_path.iterdir()) == []


# ----------------------------------------------------------------------------- the physical/simulated mixing guard
def test_refuses_directories_holding_physical_recordings(tmp_path):
    for marker in ("readings.csv", "session.json"):
        d = tmp_path / marker.replace(".", "_")
        d.mkdir()
        (d / marker).write_text("t,rpm\n")
        with fake_engine(), pytest.raises(ds.DatasetProvenanceError):
            ds.generate_dataset(small_spec(), d)
    sessions = tmp_path / "sessions"
    (sessions / "20260101_120000").mkdir(parents=True)
    (sessions / "20260101_120000" / "readings.csv").write_text("t,rpm\n")
    with fake_engine(), pytest.raises(ds.DatasetProvenanceError):
        ds.generate_dataset(small_spec(), sessions)                              # a child session folder is enough
    rec = tmp_path / "recordings"
    rec.mkdir()
    with fake_engine(), pytest.raises(ds.DatasetProvenanceError):
        ds.generate_dataset(small_spec(), rec / "sim", forbidden=[rec])           # inside the caller-declared recordings dir
    with fake_engine(), pytest.raises(ds.DatasetProvenanceError):
        ds.generate_dataset(small_spec(), tmp_path, forbidden=[rec])              # a parent of it
    assert not (rec / "sim").exists()


def test_load_checks_provenance_and_integrity(made, tmp_path):
    root, m = made
    import shutil
    d = tmp_path / "copy"
    shutil.copytree(root / m["dataset_id"], d)
    ds.load_manifest(d)
    mf = json.loads((d / "manifest.json").read_text())
    for bad in ({"provenance": "MEASURED"}, {"origin": "recording"}, {"schema": "other/1"}):
        (d / "manifest.json").write_text(json.dumps({**mf, **bad}))
        with pytest.raises(ds.DatasetProvenanceError):
            ds.load_manifest(d)
    (d / "manifest.json").write_text(json.dumps(mf))
    (d / "telemetry.csv").write_text((d / "telemetry.csv").read_text().replace("exp_00000", "exp_00001", 1))
    with pytest.raises(ds.DatasetProvenanceError):
        ds.load_manifest(d)
    assert ds.load_manifest(d, verify=False)["provenance"] == "SIMULATED"
    with pytest.raises(ds.DatasetProvenanceError):
        ds.load_manifest(tmp_path)                                                # a folder without a manifest is not a dataset


# ----------------------------------------------------------------------------- export
def test_export_csv_json_zip(made):
    root, m = made
    did = m["dataset_id"]
    data, mt, name = ds.export_dataset(root, did, "csv")
    assert mt == "text/csv" and name.endswith("_telemetry.csv") and data.decode().startswith("experiment_id,t,rpm")
    lab, _, lname = ds.export_dataset(root, did, "csv", part="labels")
    assert b"fault_active" in lab and b"fault_active" not in data and lname.endswith("_labels.csv")
    js, mt, name = ds.export_dataset(root, did, "json")
    doc = json.loads(js)
    assert mt == "application/json" and set(doc) == {"manifest", "telemetry", "labels", "scenarios", "splits"} and len(doc["telemetry"]) == 12 * 90
    assert all("fault_active" not in r for r in doc["telemetry"][:5])
    zb, mt, name = ds.export_dataset(root, did, "zip")
    assert mt == "application/zip" and name == f"{did}.zip"
    with zipfile.ZipFile(io.BytesIO(zb)) as z:
        assert z.testzip() is None
        names = set(z.namelist())
        assert names == set(ds.DATA_FILES) | {"manifest.json", "checksums.sha256"}
        for line in z.read("checksums.sha256").decode().strip().splitlines():
            h, n = line.split("  ")
            assert hashlib.sha256(z.read(n)).hexdigest() == h
    assert ds.export_dataset(root, did, "zip")[0] == zb                           # deterministic archive
    with pytest.raises(KeyError):
        ds.export_dataset(root, "simds_000000000000", "csv")
    for bad in ("../x", "simds_zz", "", None):
        with pytest.raises(KeyError):
            ds.export_dataset(root, bad, "csv")
    with pytest.raises(ValueError):
        ds.export_dataset(root, did, "xlsx")
    with pytest.raises(ValueError):
        ds.export_dataset(root, did, "csv", part="other")


# ----------------------------------------------------------------------------- jobs
def wait_status(jm, jid, want, timeout=5):
    end = time.time() + timeout
    while time.time() < end:
        if jm.get(jid)["status"] in want:
            return jm.get(jid)
        time.sleep(0.01)
    raise AssertionError(jm.get(jid))


def test_job_done_progress_and_result():
    jm = JobManager()

    def fn(cancel, progress):
        progress(0.5, "half")
        return {"answer": 42}
    jid = jm.submit("sweep", fn, {"x": 1})
    j = jm.wait(jid, 5)
    assert j["status"] == jobs.DONE and j["result"] == {"answer": 42} and j["progress"] == 1.0 and j["spec"] == {"x": 1} and j["provenance"] == "SIMULATED"
    assert j["created"] <= j["started"] <= j["finished"]
    assert "result" not in jm.list()[0] and jm.get("nope") is None
    jm.shutdown()


def test_a_finished_job_is_never_observed_without_its_finish_time():
    """Race found in the Phase 2 final regression (failed once under load): the worker set DONE in one locked section and `finished` in a later one, so
    wait() could return a DONE job with finished=None. Terminal status and finish time are now set together; a poller must never see one without the other."""
    import threading
    jm = JobManager()
    bad, stop = [], threading.Event()
    ids = []                                                          # the queue holds at most 20: submit in rounds

    def poll():
        while not stop.is_set():
            for jid in list(ids):
                j = jm.get(jid)
                if j and j["status"] in jobs.FINISHED and j["finished"] is None:
                    bad.append(jid)
    t = threading.Thread(target=poll, daemon=True)
    t.start()
    for r in range(4):
        batch = [jm.submit("sweep", lambda cancel, progress: {"ok": 1}, {"r": r, "i": i}) for i in range(15)]
        ids.extend(batch)
        for jid in batch:
            j = jm.wait(jid, 10)
            assert j["status"] == jobs.DONE and j["finished"] is not None and j["created"] <= j["started"] <= j["finished"]
    stop.set()
    t.join(5)
    jm.shutdown()
    assert bad == []


def test_job_failure_is_contained_and_worker_survives():
    jm = JobManager()
    bad = jm.submit("dataset", lambda cancel, progress: 1 / 0, {})
    assert jm.wait(bad, 5)["status"] == jobs.FAILED and "ZeroDivisionError" in jm.get(bad)["error"]
    ok = jm.submit("dataset", lambda cancel, progress: {"ok": True}, {})
    assert jm.wait(ok, 5)["status"] == jobs.DONE
    with pytest.raises(ValueError):
        jm.submit("bogus", lambda cancel, progress: None, {})
    jm.shutdown()


def test_cancel_running_and_queued():
    jm = JobManager(workers=1)
    started = threading.Event()

    def long(cancel, progress):
        started.set()
        while not cancel.is_set():
            time.sleep(0.005)
        raise Cancelled()
    a = jm.submit("sweep", long, {})
    b = jm.submit("sweep", lambda cancel, progress: {"never": True}, {})
    assert started.wait(5)
    assert jm.cancel(b) and jm.get(b)["status"] == jobs.CANCELLED           # queued: cancelled at once, never starts
    assert jm.cancel(a)
    assert wait_status(jm, a, (jobs.CANCELLED,))["status"] == jobs.CANCELLED
    assert not jm.cancel(a) and not jm.cancel("missing")
    assert jm.get(b)["started"] is None
    jm.shutdown()


def test_dataset_job_cancels_between_experiments(tmp_path):
    jm = JobManager()
    with fake_engine():
        jid = jm.submit("dataset", lambda cancel, progress: ds.generate_dataset(small_spec(n_experiments=60, duration_s=300), tmp_path, cancel=cancel,
                                                                                  progress=progress), {})
        wait_status(jm, jid, (jobs.RUNNING,))
        time.sleep(0.05)
        jm.cancel(jid)
        j = wait_status(jm, jid, (jobs.CANCELLED, jobs.DONE))
    assert j["status"] == jobs.CANCELLED and not list(tmp_path.iterdir())
    jm.shutdown()


def test_history_and_queue_are_bounded():
    jm = JobManager(history=5, max_queued=3)
    ids = [jm.submit("sweep", lambda cancel, progress: {"i": 1}, {}) for _ in range(3)]
    for i in ids:
        jm.wait(i, 5)
    for _ in range(12):
        jm.wait(jm.submit("sweep", lambda cancel, progress: {}, {}), 5)
    assert len(jm.list()) <= 5
    gate = threading.Event()
    jm2 = JobManager(workers=1, max_queued=2)
    jm2.submit("sweep", lambda cancel, progress: gate.wait(5), {})
    time.sleep(0.05)
    jm2.submit("sweep", lambda cancel, progress: None, {})
    jm2.submit("sweep", lambda cancel, progress: None, {})
    with pytest.raises(jobs.JobQueueFull):
        jm2.submit("sweep", lambda cancel, progress: None, {})
    gate.set()
    jm.shutdown(); jm2.shutdown()
