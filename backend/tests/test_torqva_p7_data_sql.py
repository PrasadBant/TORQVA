"""SQL refusals found by the Phase 7 review, and what barrier 2 does and does not hold on its own."""
import hashlib
import json
import subprocess
import sys
import threading
import time

import pytest

from warehouse_fixtures import steady, write_recording
from torqva.access import security_log
from torqva.warehouse import analytics as A
from torqva.warehouse import query_worker as W
from torqva.warehouse.platform import Warehouse


@pytest.fixture(scope="module")
def wh(tmp_path_factory):
    base = tmp_path_factory.mktemp("p7sql")
    write_recording(base / "rec", "20261201_000000_physical", steady(30))
    w = Warehouse(base / "wh", recordings=lambda: [base / "rec"], sim_datasets=lambda: base / "sim")
    assert w.update()["status"] == "SUCCEEDED"
    yield w
    w.close()


def run(w, sql, **k):
    return w.analytics.query(sql, **k)["rows"]


@pytest.mark.parametrize("sql,reason", [
    # planned from a string: the plan folds current_setting() and lists absolute file paths
    ("SELECT json_serialize_plan('SELECT current_setting(''temp_directory'')', optimize:=true)", "function"),
    ("SELECT json_serialize_plan('SELECT * FROM telemetry')", "function"),
    # a CTE in a sub-query used to make the same name acceptable everywhere
    ("SELECT (WITH hidden_sources AS (SELECT 1 a) SELECT a FROM hidden_sources), h.* FROM hidden_sources h", "reserved_name"),
    ('SELECT (WITH "x.parquet" AS (SELECT 1 a) SELECT a FROM "x.parquet"), * FROM "x.parquet"', "reserved_name"),
])
def test_refused_by_the_statement_check(wh, sql, reason):
    with pytest.raises(A.QueryRefused) as e:
        run(wh, sql)
    assert e.value.reason == reason
    assert wh.pipe.root.as_posix() not in str(e.value)


def test_ordinary_lengths_formats_and_table_functions_still_work(wh):
    assert run(wh, "SELECT repeat('-', 3), len(range(5)), lpad('7', 3, '0'), printf('%.2f %5d', 1.5, 7), format('{:>6.1f}', 2.0)") == [["---", 5, "007", "1.50     7", "   2.0"]]
    assert run(wh, "SELECT length(repeat('ab', length(kind))) = 2 * length(kind) FROM sessions") == [[True]]          # a length may come from a column
    assert run(wh, "SELECT count(*) FROM range((SELECT count(*) FROM sessions) * 20000000)", timeout_s=20)[0][0] == 20000000


def test_a_value_python_cannot_hold_is_a_refusal_not_a_server_error(wh):
    with pytest.raises(A.QueryRefused):
        run(wh, "SELECT INTERVAL 100000000 YEAR")


def test_a_query_may_not_spill_without_bound(wh):
    assert A.SPILL == "2GB"
    con, _ = A.open_engine(**wh.analytics._inputs(False))
    try:
        got = con.execute("SELECT current_setting('max_temp_directory_size')").fetchone()[0]
    finally:
        con.close()
    assert got.startswith("1.8 GiB") or got.startswith("2")


def test_barrier_two_alone_keeps_other_files_out(wh, monkeypatch, tmp_path):
    monkeypatch.setattr(A, "validate", lambda con, sql, names: sql)
    monkeypatch.setattr(A.Analytics, "isolated", False)
    other = tmp_path / "other.csv"
    other.write_text("a\ncanary\n", encoding="utf-8")
    catalog = (wh.pipe.root / "catalog.db").as_posix()
    for s in (f"SELECT * FROM read_csv('{other.as_posix()}')", f"SELECT content FROM read_text('{catalog}')", f"SELECT content FROM read_text('{wh.pipe.root.as_posix()}/tmp/../catalog.db')",
              "SET enable_external_access=true", "SET allowed_paths=['C:/x']"):
        with pytest.raises(A.QueryRefused):
            run(wh, s)


def test_the_route_logs_the_kind_of_a_refusal_and_not_the_query(wh):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from torqva.access.auth import TokenAuth
    from torqva.api.warehouse_routes import create_warehouse_router

    class Service:
        warehouse = wh
    token = "v" * 40
    auth = TokenAuth([{"sha256": hashlib.sha256(token.encode()).hexdigest(), "user": "p7-viewer", "role": "viewer"}])
    app = FastAPI()
    app.include_router(create_warehouse_router(Service(), auth))
    before = security_log.LOG.snapshot(0)["totals"].get("query_refused", 0)
    r = TestClient(app).post("/api/torqva/warehouse/query", json={"sql": "DROP TABLE marker_in_the_sql"}, headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 422
    snap = security_log.LOG.snapshot()
    assert snap["totals"]["query_refused"] == before + 1
    assert "marker_in_the_sql" not in json.dumps(snap)


@pytest.mark.parametrize("sql", [
    "SELECT length(repeat('x', 3000000000))",
    "SELECT len(range(400000000))",
    "SELECT length(repeat(repeat('x', 1000000), 3000))",
    "SELECT length(format('{:>1000000000}', 1))",
    "SELECT length(a || a || a || a || a || a) FROM (SELECT repeat('x', 400000000) a)",
    "SELECT max(length(a.x || b.x)) FROM (SELECT repeat('x', 300000000) x) a, (SELECT repeat('y', 300000000) x) b",
])
def test_a_query_that_asks_for_gigabytes_cannot_take_them_from_the_backend(wh, sql):
    """The query may be refused or, where the engine is frugal, answered. The backend's own memory must not grow, and the next query must work."""
    psutil = pytest.importorskip("psutil")
    me, peak, over = psutil.Process(), [0], threading.Event()
    before = me.memory_info().rss

    def sample():
        while not over.wait(0.01):
            peak[0] = max(peak[0], me.memory_info().rss)
    t = threading.Thread(target=sample)
    t.start()
    try:
        try:
            run(wh, sql)
        except A.QueryRefused as e:
            assert "memory" in str(e) or "stopped after" in str(e)
    finally:
        over.set(); t.join()
    assert peak[0] - before < 100 << 20
    assert run(wh, "SELECT 1") == [[1]]


def child(wh):
    return wh.analytics.workers._idle[-1].p


def test_the_query_process_really_has_its_limit(wh):
    """The limit itself, without DuckDB: the same call in a fresh process, then an allocation above and one below it."""
    code = ("from torqva.warehouse.query_worker import limit_memory\nlimit_memory(256)\nx = bytearray(100 << 20)\nprint('small ok', flush=True)\n"
            "try:\n    y = bytearray(400 << 20)\nexcept MemoryError:\n    print('large refused')\n")
    out = subprocess.run([sys.executable, "-c", code], env=W._environment(), capture_output=True, text=True, timeout=60)
    assert out.stdout.split("\n")[:2] == ["small ok", "large refused"], out.stderr


def test_a_child_is_reused_and_gets_no_setting_or_credential(wh, monkeypatch):
    monkeypatch.setenv("TORQVA_TOKENS", "canary"); monkeypatch.setenv("SOME_API_KEY", "canary"); monkeypatch.setenv("TORQVA_OTA_SIGNING_PASSPHRASE_FILE", "canary")
    assert "canary" not in W._environment().values()
    run(wh, "SELECT 1"); first = child(wh).pid
    run(wh, "SELECT 2"); assert child(wh).pid == first


def test_a_dead_or_stuck_child_is_a_refusal_and_is_replaced(wh, monkeypatch):
    run(wh, "SELECT 1"); child(wh).kill(); child(wh).wait(10)
    assert run(wh, "SELECT 3") == [[3]]                                        # died while idle: nobody notices
    monkeypatch.setattr(W, "GRACE_S", -19.5)                                   # the parent's own deadline, for a child that ignores the time limit
    t0 = time.monotonic()
    with pytest.raises(A.QueryRefused, match="stopped after") as e:
        run(wh, "SELECT count(*) FROM range(1000000) a, range(1000000) b WHERE a.range * b.range % 7 = 1", timeout_s=20)
    assert e.value.reason == "time" and time.monotonic() - t0 < 10
    monkeypatch.undo()
    assert run(wh, "SELECT 4") == [[4]]


def test_closing_the_warehouse_ends_the_children(tmp_path):
    write_recording(tmp_path / "rec", "20261201_000000_physical", steady(30))
    w = Warehouse(tmp_path / "wh", recordings=lambda: [tmp_path / "rec"], sim_datasets=lambda: tmp_path / "sim")
    assert w.update()["status"] == "SUCCEEDED"
    run(w, "SELECT 1"); p = child(w)
    assert p.poll() is None
    w.close()
    assert p.poll() is not None


def test_the_time_limit_holds_when_the_interrupt_falls_between_two_steps(wh, monkeypatch):
    real = A.validate

    def slow(con, sql, names):
        text = real(con, sql, names)
        time.sleep(0.4)                       # the limit passes while nothing is running on the connection
        return text
    monkeypatch.setattr(A, "validate", slow)
    monkeypatch.setattr(A.Analytics, "isolated", False)
    t0 = time.monotonic()
    with pytest.raises(A.QueryRefused, match="stopped after"):
        run(wh, "SELECT count(*) FROM range(100000) a, range(100000) b WHERE a.range * b.range % 7 = 1", timeout_s=0.2)
    assert time.monotonic() - t0 < 10
