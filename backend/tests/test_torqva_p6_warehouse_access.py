"""Datasets, SQL and HTTP access of the data platform."""
import hashlib
import json
import time

import numpy as np
import pyarrow.parquet as pq
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from warehouse_fixtures import T0, row, steady, write_recording
from torqva.access.auth import TokenAuth
from torqva.api.warehouse_routes import create_warehouse_router
from torqva.simulation import datasets as ds
from torqva.simulation import feature_contract as fc
from torqva.warehouse import analytics as A
from torqva.warehouse.datasets import ContentHash, DatasetError, split_groups
from torqva.warehouse.platform import Warehouse

SPEC = dict(n_experiments=6, duration_s=60, base_seed=7, extra_features=True)


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    """One synthetic dataset, one clean and one contaminated recording, processed once."""
    base = tmp_path_factory.mktemp("p6")
    man = ds.generate_dataset(ds.DatasetSpec(**SPEC), base / "sim")
    write_recording(base / "rec", "20261201_000000_physical", steady(60), events=[["0.1", "2026-12-01T00:00:00+00:00", "SECRET_TAG", "INFO", "tag 04:A1:B2 of Alice"]])
    write_recording(base / "rec", "20261201_000001_physical", steady(20) + [row(5.0, rpm=9999.0)])
    write_recording(base / "rec", "20261201_000002_physical", steady(40, dt=0.1))
    w = Warehouse(base / "wh", recordings=lambda: [base / "rec"], sim_datasets=lambda: base / "sim")
    assert w.update()["status"] == "SUCCEEDED"
    yield w, man, base
    w.close()


def q(w, sql, **k):
    return w.analytics.query(sql, **k)["rows"]


# ---------------------------------------------------------------- synthetic data and features
def test_a_synthetic_dataset_arrives_complete_with_its_own_units_and_labels_apart(world):
    w, man, base = world
    src_rows = list(ds.read_telemetry(base / "sim" / man["id"]))
    got = q(w, "SELECT experiment_id, elapsed_s, rpm, current_a, vib_1x_g, duty_pct FROM telemetry WHERE source_kind = 'synthetic' ORDER BY source_id, row_no", limit=5000)
    assert len(got) == len(src_rows)
    for g, s in zip(got, src_rows):
        ok = s["valid"]
        assert g == [s["experiment_id"], float(s["t"]), *((None if v is None else float(v)) if ok else None for v in (s["rpm"], s["current"], s["v1x"], s["duty"]))]
    n = q(w, "SELECT count(*), sum(fault_active::INT) FROM fault_labels")[0]
    lab = list(ds.read_labels(base / "sim" / man["id"]))
    assert n == [len(lab), sum(bool(x["fault_active"]) for x in lab)]
    cols = {c["name"] for t in w.tables()["tables"] if t["name"] in ("telemetry", "telemetry_windows", "session_summary") for c in t["columns"]}
    assert not cols & {"fault_active", "fault_kinds", "hypothesis", "true_rpm", "class", "scenario"}


def test_features_equal_the_existing_feature_cache(world, tmp_path):
    w, man, base = world
    m = w.export({"name": "feat", "kind": "features", "sources": [f"sim:{man['id']}"]})
    cache = fc.load_feature_cache(fc.build_feature_cache(base / "sim" / man["id"], tmp_path / "cache"))
    z = np.load(fc.cache_path(tmp_path / "cache", man["content_hash"]))
    assert cache is not None and m["features"]["contract_hash"] == fc.contract_hash() and m["features"]["extras_present"] is True
    t = pq.read_table(w.root / "datasets" / "feat" / "v1" / "data.parquet")
    names = [f"f_{n}" for n in fc.DERIVED_NAMES]
    for e in man["experiments"]:
        part = t.filter(np.asarray(t.column("experiment_id").to_pylist()) == e["experiment_id"])
        X = np.column_stack([part.column(n).to_numpy(zero_copy_only=False).astype(np.float32) for n in names])
        np.testing.assert_array_equal(X, z[f"{e['experiment_id']}/X"])
        assert set(part.column("split").to_pylist()) == {e["split"]}
    assert not {c.removeprefix("f_") for c in t.column_names if c.startswith("f_")} & set(fc.FORBIDDEN_MODEL_INPUTS)
    assert (w.root / "datasets" / "feat" / "v1" / "labels.parquet").is_file()


def test_features_are_not_made_from_another_sample_rate(world):
    with pytest.raises(DatasetError, match="one row per second"):
        world[0].export({"name": "fast", "kind": "features", "sources": ["rec:20261201_000002_physical"]})


def test_a_guarded_dataset_is_never_read(tmp_path):
    man = ds.generate_dataset(ds.DatasetSpec(n_experiments=5, duration_s=60), tmp_path / "sim")
    (tmp_path / "sim" / man["id"] / ds.GUARD_MARKER).write_text("{}", encoding="utf-8")
    w = Warehouse(tmp_path / "wh", sim_datasets=lambda: tmp_path / "sim")
    assert w.update()["sources_done"] == 0
    from torqva.warehouse import sources as src
    with pytest.raises(src.SourceError, match="held-out"):
        src.synthetic(tmp_path / "sim" / man["id"])
    w.close()


# ---------------------------------------------------------------- versions
def test_the_same_input_gives_the_same_version_on_another_warehouse_too(world, tmp_path):
    w, man, base = world
    spec = {"name": "tel", "sources": ["rec:20261201_000000_physical"]}
    a = w.export(spec)
    assert (a["version"], a["reproduced"]) == (1, False)
    b = w.export(spec)
    assert (b["version"], b["reproduced"], b["content_hash"]) == (1, True, a["content_hash"])
    other = Warehouse(tmp_path / "wh2", recordings=lambda: [base / "rec"])
    other.update()
    c = other.export(spec)
    assert c["content_hash"] == a["content_hash"] and c["spec_hash"] == a["spec_hash"]
    other.close()
    d = w.export({**spec, "split": {"fractions": [0.5, 0.25, 0.25], "seed": 3}})
    assert d["version"] == 2 and {v["version"] for v in w.pipe.catalog.all("SELECT version FROM datasets WHERE name='tel'")} == {1, 2}
    e = w.export({**spec, "name": "tel_csv", "format": "csv"})
    assert e["content_hash"] == a["content_hash"]                       # the content, not the file format


def test_a_changed_file_of_a_version_is_found(world):
    from torqva.warehouse.datasets import Builder
    w, _, _ = world
    m = w.export({"name": "check", "kind": "sessions", "sources": ["rec:20261201_000000_physical"]})
    b = Builder(w.pipe)
    assert b.verify("check", m["version"]) == []
    with open(b.folder("check", m["version"]) / "data.parquet", "ab") as fh:
        fh.write(b"x")
    assert b.verify("check", m["version"]) == ["data.parquet: content differs from the manifest"]


def test_the_content_hash_sees_one_bit_and_not_the_batches():
    import pyarrow as pa
    t = pa.table({"a": pa.array([1.0, None, 3.0]), "s": ["x", None, "z"], "run_id": ["r"] * 3})

    def h(t, size):
        c = ContentHash()
        for b in t.to_batches(max_chunksize=size):
            c.add(b)
        return c.hexdigest()
    assert h(t, 1) == h(t, 3) == h(t.set_column(2, "run_id", pa.array(["other"] * 3)), 2)
    assert h(t, 3) != h(t.set_column(0, "a", pa.array([1.0, None, np.nextafter(3.0, 4)])), 3) and h(t, 3) != h(t.set_column(0, "a", pa.array([1.0, 0.0, 3.0])), 3)


def test_splits_keep_experiments_whole_and_depend_only_on_the_seed():
    g = [f"rec:{i}" for i in range(50)]
    a = split_groups(g, [0.6, 0.2, 0.2], 1)
    assert a == split_groups(list(reversed(g)), [0.6, 0.2, 0.2], 1) != split_groups(g, [0.6, 0.2, 0.2], 2)
    assert [len(a[k]) for k in ("train", "val", "test")] == [30, 10, 10] and sorted(sum(a.values(), [])) == sorted(g)


@pytest.mark.parametrize("spec,why", [({"sources": ["rec:20261201_000001_physical"]}, "excluded by the recording audit"), ({"sources": ["rec:nope"]}, "not in the warehouse"),
                                      ({"sources": ["MIX"]}, "never mixed"), ({"sources": []}, "list of source ids"), ({"sources": ["x"], "name": "../x"}, "name must"),
                                      ({"sources": ["x"], "kind": "magic"}, "kind must"), ({"sources": ["x"], "split": {"fractions": [1, 1, 1]}}, "add up"), ({"sources": ["x"], "path": "C:/"}, "unknown fields")])
def test_a_dataset_that_must_not_exist_is_refused(world, spec, why):
    w, man, _ = world
    if spec["sources"] == ["MIX"]:
        spec = {**spec, "sources": ["rec:20261201_000000_physical", f"sim:{man['id']}"]}
    with pytest.raises(DatasetError, match=why):
        w.export({"name": "bad", **spec})


# ---------------------------------------------------------------- SQL
def test_the_query_library_runs(world):
    for e in A.EXAMPLES:
        if e["id"] in ("model_performance", "edge_by_model"):                # nothing of that kind in this small world: the table does not exist yet
            with pytest.raises(A.QueryRefused, match="not available"):
                q(world[0], e["sql"])
        else:
            q(world[0], e["sql"])


def test_sql_results_match_plain_python(world):
    w, man, base = world
    rows = [r for r in ds.read_telemetry(base / "sim" / man["id"]) if r["valid"]]
    by = {}
    for r in rows:
        if r["current"] is not None:
            by.setdefault(r["experiment_id"], []).append(float(r["current"]))
    got = dict(q(w, "SELECT experiment_id, avg(current_a) FROM telemetry WHERE source_kind='synthetic' GROUP BY 1"))
    assert got == pytest.approx({k: sum(v) / len(v) for k, v in by.items()})
    classes = {}
    for e in man["experiments"]:
        classes[e["class"]] = classes.get(e["class"], 0) + 1
    assert dict(q(w, "SELECT class, count(*) FROM scenarios JOIN session_summary USING (source_id, experiment_id) GROUP BY 1")) == classes


def test_contaminated_recordings_are_hidden_unless_asked_for(world):
    w, _, _ = world
    s = "SELECT count(*) FROM telemetry WHERE source_id = 'rec:20261201_000001_physical'"
    r = w.analytics.query(s)
    assert r["rows"] == [[0]] and r["excluded_sources_hidden"] == 1
    assert q(w, s, include_excluded=True) == [[20]]
    assert q(w, "SELECT excluded, origin_class FROM sessions WHERE source_id = 'rec:20261201_000001_physical'") == [[True, "TEST_GENERATED_PHYSICAL"]]


@pytest.mark.parametrize("sql", [
    "SELECT * FROM read_parquet('C:/x.parquet')", "SELECT * FROM read_csv('C:/x.csv')", "SELECT * FROM read_text('C:/Windows/win.ini')", "SELECT * FROM glob('*')", "SELECT * FROM 'C:/x.csv'",
    "SELECT * FROM read_csv('http://127.0.0.1:1/x')", "COPY telemetry TO 'x.csv'", "COPY (SELECT 1) TO 'x.csv'", "EXPORT DATABASE 'x'", "ATTACH 'x.db'", "INSTALL httpfs", "LOAD httpfs", "SET threads=9",
    "RESET threads", "PRAGMA version", "CALL pragma_version()", "CREATE TABLE x AS SELECT 1", "DROP VIEW telemetry", "DELETE FROM sessions", "UPDATE sessions SET mode='x'", "INSERT INTO sessions SELECT * FROM sessions",
    "SELECT 1; SELECT 2", "SELECT 1; DROP TABLE sessions", "EXPLAIN SELECT 1", "DESCRIBE telemetry", "SHOW TABLES", "SELECT * FROM (DESCRIBE telemetry)", "SELECT * FROM duckdb_views()", "SELECT * FROM duckdb_views",
    "SELECT * FROM pg_catalog.pg_tables", "SELECT * FROM information_schema.tables", "SELECT * FROM system.main.duckdb_views", "WITH duckdb_views AS (SELECT 1) SELECT * FROM duckdb_views",
    "SELECT (WITH duckdb_views AS (SELECT 1 a) SELECT a FROM duckdb_views), v.sql FROM duckdb_views v", "SELECT * FROM hidden_sources", "SELECT current_setting('temp_directory')", "SELECT getenv('PATH')",
    "SELECT * FROM query('SELECT 1')", "SELECT * FROM query_table('telemetry')", "SELECT * FROM telemetry WHERE rpm IN (SELECT size FROM read_blob('C:/Windows/*'))", "SELECT filename FROM telemetry", "", "  ", "SELEC 1",
    "SELECT " + "1," * 6000 + "1", "PREPARE p AS SELECT 1", "BEGIN", "VACUUM", "SELECT * FROM duckdb_secrets()", "SELECT * FROM bronze.telemetry", "SELECT * FROM sources"])
def test_sql_that_reaches_outside_or_changes_anything_is_refused(world, sql):
    with pytest.raises(A.QueryRefused) as e:
        q(world[0], sql)
    assert str(world[2]) not in str(e.value) and world[2].as_posix() not in str(e.value)


def test_the_engine_refuses_even_when_the_first_barrier_is_gone(world, monkeypatch, tmp_path):
    """The parse check and the engine's own lock are independent."""
    w = world[0]
    monkeypatch.setattr(A, "validate", lambda con, sql, names: sql)
    monkeypatch.setattr(A.Analytics, "isolated", False)              # the replaced check exists only in this process, so the query runs here
    out = (tmp_path / "x.csv").as_posix()
    outside = (tmp_path / "secret.csv")
    outside.write_text("a\n1\n", encoding="utf-8")
    for s in (f"COPY sessions TO '{out}'", f"SELECT * FROM read_csv('{outside.as_posix()}')", "INSTALL httpfs", "SET threads=9", "SET enable_external_access=true", f"ATTACH '{out}'",
              f"COPY sessions TO '{w.pipe.store.paths('silver.telemetry')[0]}'"):
        with pytest.raises(A.QueryRefused):
            q(w, s)
    assert not (tmp_path / "x.csv").exists() and w.pipe.store.verify() == []


def test_raw_text_and_tag_ids_are_not_reachable(world):
    w, _, _ = world
    everything = json.dumps([q(w, f"SELECT * FROM {t['name']}", include_excluded=True, limit=5000) for t in w.tables()["tables"]])
    assert "SECRET_TAG" in everything and "04:A1:B2" not in everything and "Alice" not in everything


def test_time_rows_and_size_are_limited(world):
    w = world[0]
    t = time.monotonic()
    with pytest.raises(A.QueryRefused, match="stopped after"):
        q(w, "SELECT count(*) FROM range(1000000) a, range(1000000) b WHERE a.range * b.range % 7 = 1", timeout_s=0.5)
    assert time.monotonic() - t < 10
    r = w.analytics.query("SELECT range FROM range(100)", limit=10)
    assert (r["row_count"], r["truncated"]) == (10, "rows")
    r = w.analytics.query("SELECT repeat('x', 5000000) FROM range(10)")
    assert r["truncated"] == "size" and r["row_count"] < 3
    with pytest.raises(A.QueryRefused):
        q(w, "SELECT list(range) FROM range(300000000)", timeout_s=5)


def test_special_values_have_a_json_form(world):
    r = q(world[0], "SELECT 'nan'::DOUBLE, 'inf'::DOUBLE, NULL, 2::HUGEINT ** 70, 1.5::DECIMAL(4,1), TIMESTAMP '2026-12-01', [1, NULL], {'a': 1}, 'ab'::BLOB")[0]
    json.dumps(r, allow_nan=False)
    assert r[:3] == ["nan", "inf", None] and r[4:] == [1.5, "2026-12-01T00:00:00Z", [1, None], {"a": 1}, "6162"]


# ---------------------------------------------------------------- HTTP
@pytest.fixture
def api(tmp_path, monkeypatch):
    from torqva.service import SimulationService
    write_recording(tmp_path / "rec", "20261201_000000_physical", steady(30))
    monkeypatch.setenv("TORQVA_WAREHOUSE_DIR", str(tmp_path / "wh"))
    s = SimulationService()
    s.warehouse._recordings = lambda: [tmp_path / "rec"]
    app = FastAPI()
    app.include_router(create_warehouse_router(s, TokenAuth([{"sha256": hashlib.sha256(t.encode()).hexdigest(), "user": t, "role": r} for t, r in (("v", "viewer"), ("o", "operator"), ("a", "admin"))])))
    c = TestClient(app)

    def call(method, path, token="o", **k):
        return c.request(method, "/api/torqva/warehouse" + path, headers={"Authorization": f"Bearer {token}"}, **k)
    yield s, call, tmp_path
    s.close_warehouse()


def finish(s, r):
    assert r.status_code == 200, r.text
    j = s.jobs.wait(r.json()["job_id"], 60)
    assert j["status"] == "DONE" and j["provenance"] == "PIPELINE", j
    return j["result"]


def test_the_whole_way_over_http(api):
    s, call, base = api
    o = call("GET", "/overview", "v").json()
    assert o["exists"] is False and o["backlog"]["new"] == 1 and not (base / "wh").exists()                  # looking creates nothing
    assert call("POST", "/query", "v", json={"sql": "SELECT 1"}).status_code == 409
    assert finish(s, call("POST", "/jobs", json={}))["rows_in"] == 30
    o = call("GET", "/overview", "v").json()
    assert o["totals"]["accepted"] == 30 and o["backlog"]["new"] == 0 and o["quality"]["PASS"] == 1
    assert call("POST", "/query", "v", json={"sql": "SELECT count(*) FROM telemetry"}).json()["rows"] == [[30]]
    assert call("POST", "/query", "v", json={"sql": "DROP TABLE x"}).status_code == 422
    sid = "rec:20261201_000000_physical"
    assert call("GET", f"/sources/{sid}/quality", "v").json()["status"] == "PASS" and len(call("GET", f"/sources/{sid}/lineage", "v").json()["steps"]) == 4
    m = finish(s, call("POST", "/datasets", json={"name": "web", "sources": [sid]}))
    f = call("GET", "/datasets/web/1/data", "v")
    assert hashlib.sha256(f.content).hexdigest() == m["files"]["data"]["sha256"] and f.headers["x-torqva-mode"] == "PHYSICAL"
    assert call("GET", "/datasets/web/1/labels", "v").status_code == 404 and call("GET", "/datasets/web/9/data", "v").status_code == 404
    assert [j["kind"] for j in call("GET", "/jobs", "v").json()["jobs"]] == ["warehouse_dataset", "warehouse"]
    assert call("POST", f"/sources/{sid}/forget", "o").status_code == 403 and call("POST", f"/sources/{sid}/forget", "a").status_code == 200
    assert call("GET", "/overview", "v").json()["backlog"]["new"] == 1 and (base / "rec" / sid[4:] / "readings.csv").is_file()


@pytest.mark.parametrize("method,path,body,code", [("POST", "/jobs", {"action": "drop"}, 422), ("POST", "/jobs", {"sources": ["../../x"]}, 422), ("GET", "/sources/..%2Fx/quality", None, 404),
                                                   ("POST", "/datasets", {"name": "../x", "sources": ["rec:a"]}, 422), ("POST", "/query", {"sql": "x" * 10001}, 422), ("GET", "/runs/none", None, 404),
                                                   ("POST", "/jobs/none/cancel", None, 404), ("POST", "/query", {"sql": "SELECT 1", "path": "x"}, 422)])
def test_wrong_requests_are_refused(api, method, path, body, code):
    assert api[1](method, path, **({"json": body} if body is not None else {})).status_code == code


def test_the_live_switch_is_off_by_default_and_needs_an_operator(api):
    s, call, _ = api
    assert call("GET", "/overview", "v").json()["live"]["on"] is False and call("POST", "/live", "v", json={"on": True}).status_code == 403
    assert call("POST", "/live", json={"on": True}).json()["on"] is True and call("POST", "/live", json={"on": False}).json()["on"] is False


def test_simulation_jobs_do_not_list_pipeline_jobs_as_simulated(api):
    from torqva.simulation.jobs import KINDS, SIM_KINDS, WAREHOUSE_KINDS
    assert set(KINDS) == set(SIM_KINDS) | set(WAREHOUSE_KINDS) and not set(SIM_KINDS) & set(WAREHOUSE_KINDS)


def test_the_command_line(tmp_path, capsys):
    from torqva.warehouse.__main__ import main
    write_recording(tmp_path / "rec", "20261201_000000_physical", [row(T0 + i, vib=0.02 + 0.001 * (i % 5)) for i in range(40)])
    root = ["--root", str(tmp_path / "d")]
    assert main([*root, "status"]) == 1
    assert main([*root, "generate", "--experiments", "5", "--seconds", "60"]) == 0
    assert main([*root, "update", "--recordings", str(tmp_path / "rec")]) == 0
    capsys.readouterr()
    assert main([*root, "sql", "SELECT mode, count(*) AS n FROM telemetry GROUP BY 1 ORDER BY 1"]) == 0
    assert capsys.readouterr().out.split()[:4] == ["mode", "n", "PHYSICAL", "40"]
    assert main([*root, "verify"]) == 0 and main([*root, "tables"]) == 0 and main([*root, "lineage", "rec:20261201_000000_physical"]) == 0
    assert main([*root, "export", "one", "--sources", "rec:20261201_000000_physical"]) == 0 and main([*root, "sql", "DROP TABLE x"]) == 2
