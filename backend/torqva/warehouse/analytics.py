"""Read-only SQL over the analytical tables.

Three barriers: (1) the statement is parsed first: one SELECT, only the tables below, no table functions that reach outside; (2) DuckDB runs with external access off, only the live
Parquet files allowed, no extensions and a locked configuration; (3) memory, threads, time, rows, spill and parallel queries are limited. The connection is new for every query and in
memory. Barrier 2 alone keeps a query away from every other file and from the settings, but NOT from the warehouse's own files: DuckDB still lets it write to an allowed Parquet file
and inside its temp folder, so "only SELECT" (barrier 1) is what protects those. DuckDB's memory limit does not bound one very long string or list, so every query runs in a
separate process with a hard memory limit (query_worker.py). The raw tables are not offered: raw event text holds RFID tag ids and names.
"""
from __future__ import annotations

import datetime as dt
import json
import math
import re
import threading
import time
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Set, Tuple

from torqva.warehouse import schema as S
from torqva.warehouse import transforms as T
from torqva.warehouse.pipeline import Pipeline, connect, file_list, scan
from torqva.warehouse.query_worker import LIMIT_MB, WorkerDied, Workers

MAX_SQL = 10_000
MAX_ROWS = 5_000
MAX_BYTES = 8 << 20
TIMEOUT_S = 20.0
MEMORY, THREADS, PARALLEL, SPILL = "512MB", 2, 2, "2GB"

FILE_TABLES: Dict[str, Tuple[str, str]] = {
    "telemetry": ("silver.telemetry", "Validated measurements, one row per reading"),
    "events": ("silver.events", "Recorded events (commands, session start and stop)"),
    "edge_results": ("silver.edge", "Results the device's Edge AI reported"),
    "fault_labels": ("silver.labels", "Ground truth of synthetic datasets. Never a model input"),
    "rejected_rows": ("silver.rejected", "Rows that were not accepted, with the reason"),
    "model_metrics": ("silver.model_metrics", "Stored evaluation results, one row per metric, with the data they were measured on"),
    "session_summary": ("gold.session_summary", T.GOLD["gold.session_summary"][0]),
    "telemetry_windows": ("gold.telemetry_windows", T.GOLD["gold.telemetry_windows"][0]),
    "speed_bands": ("gold.speed_bands", T.GOLD["gold.speed_bands"][0]),
    "event_summary": ("gold.event_summary", T.GOLD_EVENTS[0]),
}
DIM_TABLES = {
    "sessions": "Every source: recordings, synthetic datasets and evaluations, with mode, origin and quality",
    "devices": "Devices named in the provenance of recordings",
    "signals": "Every measured signal: unit, sensor, kind and sensor limits",
    "scenarios": "Experiments of synthetic datasets: fault class, split, seed",
    "dataset_versions": "Exported dataset versions",
    "pipeline_runs": "Runs of the pipeline",
}
TABLE_FUNCTIONS = {"range", "generate_series", "unnest"}
BLOCKED_FUNCTIONS = {"current_setting", "getenv", "getvariable", "current_query", "query", "query_table", "nextval", "currval", "pg_get_viewdef", "pg_get_constraintdef", "sleep_ms",
                     "write_log", "parse_duckdb_log_message", "current_database", "current_schemas", "current_user", "current_role", "session_user", "user",
                     # these plan or run SQL that is only a string here, so nothing above would see it: the plan folds current_setting() and lists file paths
                     "json_serialize_plan", "json_execute_serialized_sql"}
_INTERNAL = {"hidden_sources", "incoming"}
_SYSTEM = re.compile(r"^(duckdb_|pg_|sqlite_|pragma_|information_schema)", re.I)


class QueryRefused(ValueError):
    """The statement is not allowed or not valid; the text says why. `reason` is set when the statement check refused it (a code for the security log, never the text)."""

    def __init__(self, text: str, reason: str = ""):
        super().__init__(text)
        self.reason = reason


class QueryBusy(RuntimeError):
    """Too many queries at the same time."""


EXAMPLES: List[Dict[str, str]] = [
    {"id": "rpm_by_session", "title": "Average speed by session", "sql": "SELECT source_id, mode, origin_class, qualification, rpm_mean_running, running_s\nFROM session_summary\nWHERE running_s > 0\nORDER BY rpm_mean_running DESC\nLIMIT 100"},
    {"id": "max_temperature", "title": "Highest motor temperature", "sql": "SELECT mode, source_id, housing_max_c, housing_rise_c, housing_trend_c_per_min\nFROM session_summary\nWHERE housing_max_c IS NOT NULL\nQUALIFY row_number() OVER (PARTITION BY mode ORDER BY housing_max_c DESC) <= 20\nORDER BY mode, housing_max_c DESC"},
    {"id": "current_by_speed", "title": "Average current by speed range", "sql": "SELECT mode, band_from_rpm, sum(rows) AS rows, sum(current_mean_a * rows) / sum(rows) FILTER (WHERE current_mean_a IS NOT NULL) AS current_mean_a,\n       sum(power_mean_w * rows) / sum(rows) FILTER (WHERE power_mean_w IS NOT NULL) AS power_mean_w\nFROM speed_bands\nWHERE qualification <> 'UNQUALIFIED_INFLATED_HALL'\nGROUP BY mode, band_from_rpm\nORDER BY mode, band_from_rpm"},
    {"id": "energy", "title": "Energy by session or experiment", "sql": "SELECT source_id, experiment_id, mode, qualification, energy_wh, energy_observed_s, running_s,\n       energy_wh / nullif(energy_observed_s / 3600, 0) AS mean_power_w\nFROM session_summary\nWHERE energy_wh > 0\nORDER BY energy_wh DESC\nLIMIT 100"},
    {"id": "vibration_trend", "title": "Vibration trend in the longest runs", "sql": "WITH longest AS (\n  SELECT source_id, experiment_id FROM session_summary WHERE mode = 'PHYSICAL' ORDER BY running_s DESC LIMIT 5)\nSELECT w.source_id, floor(w.elapsed_from_s / 60) AS minute, avg(w.vib_rms_g_mean) AS vib_rms_g, avg(w.rpm_mean) AS rpm\nFROM telemetry_windows w JOIN longest l ON l.source_id = w.source_id AND l.experiment_id IS NOT DISTINCT FROM w.experiment_id\nGROUP BY ALL ORDER BY w.source_id, minute"},
    {"id": "event_frequency", "title": "Events per type", "sql": "SELECT mode, event_type, action, sum(events) AS events, count(DISTINCT source_id) AS sessions\nFROM event_summary\nGROUP BY ALL ORDER BY events DESC"},
    {"id": "healthy_vs_faulty", "title": "Healthy and faulty experiments", "sql": "SELECT c.class, count(*) AS experiments, avg(s.current_mean_a) AS current_a, avg(s.vib_rms_mean_running_g) AS vib_rms_g, avg(s.housing_rise_c) AS housing_rise_c\nFROM session_summary s JOIN scenarios c USING (source_id, experiment_id)\nGROUP BY c.class ORDER BY c.class"},
    {"id": "missing_sensors", "title": "Missing readings by sensor", "sql": "SELECT mode, count(*) AS rows, 1 - count(rpm) / count(*) AS rpm_missing, 1 - count(current_a) / count(*) AS current_missing,\n       1 - count(housing_c) / count(*) AS housing_missing, 1 - count(vib_rms_g) / count(*) AS vibration_missing, 1 - count(sound_dbfs) / count(*) AS sound_missing\nFROM telemetry GROUP BY mode"},
    {"id": "rejected", "title": "Rejected rows by reason", "sql": "SELECT mode, part, reason, count(*) AS rows, count(DISTINCT source_id) AS sources\nFROM rejected_rows GROUP BY ALL ORDER BY rows DESC"},
    {"id": "model_performance", "title": "Evaluation results by engine and definition", "sql": "SELECT suite, data_scope, engine, definition_digest, evaluation_id, metric, value\nFROM model_metrics\nWHERE metric IN ('pass_rate.value', 'accuracy.value', 'micro.f1', 'exact_match.value', 'top1_in_truth.value')\nORDER BY suite, metric, evaluation_id"},
    {"id": "edge_by_model", "title": "Edge AI results by model version", "sql": "SELECT model_version, state, count(*) AS results, avg(score) AS mean_score\nFROM edge_results GROUP BY ALL ORDER BY results DESC"},
    {"id": "compare_experiments", "title": "Change between neighbouring sessions", "sql": "SELECT source_id, started_at, rpm_mean_running, current_mean_a,\n       current_mean_a - lag(current_mean_a) OVER (ORDER BY started_at) AS current_change_a\nFROM session_summary\nWHERE mode = 'PHYSICAL' AND running_s > 30 AND started_at >= TIMESTAMP '2026-12-01'\nORDER BY started_at"},
]


# ------------------------------------------------------------------------------------------------ validation
def validate(con: Any, sql: str, tables: Set[str]) -> str:
    """The statement, if it is one SELECT over `tables`. Works on DuckDB's own parse tree, so comments, quoting and spelling cannot hide anything."""
    import duckdb
    if not isinstance(sql, str) or not sql.strip():
        raise QueryRefused("the query is empty")
    if len(sql) > MAX_SQL:
        raise QueryRefused(f"the query is longer than {MAX_SQL} characters", "too_long")
    try:
        found = con.extract_statements(sql)
    except duckdb.Error as e:
        raise QueryRefused(str(e).split("\n\n")[0][:400]) from e
    if len(found) != 1:
        raise QueryRefused("exactly one statement is allowed", "statement_count")
    if found[0].type != duckdb.StatementType.SELECT:
        raise QueryRefused("only SELECT is allowed", "not_select")
    text = found[0].query
    tree = json.loads(con.execute("SELECT json_serialize_sql(?::VARCHAR)", [text]).fetchone()[0])
    if tree.get("error"):
        raise QueryRefused(f"only SELECT is allowed ({str(tree.get('error_message'))[:200]})", "not_select")
    ctes: Set[str] = set()
    nodes: List[Any] = [tree]
    flat: List[Dict[str, Any]] = []
    while nodes:
        n = nodes.pop()
        if isinstance(n, list):
            nodes += n
        elif isinstance(n, dict):
            flat.append(n)
            if isinstance(n.get("cte_map"), dict):
                ctes |= {str(e.get("key", "")).lower() for e in n["cte_map"].get("map") or []}
            if n.get("type") == "RECURSIVE_CTE_NODE":
                ctes.add(str(n.get("cte_name", "")).lower())
            nodes += n.values()
    # A CTE name counts for the whole statement here (no scoping), so a name in a sub-query must not be one that means something outside it: an internal table, or a file name.
    if any(_SYSTEM.match(c) or c in _INTERNAL or set(c) & set("./\\:") for c in ctes):
        raise QueryRefused("this name is reserved", "reserved_name")
    for n in flat:
        kind = n.get("type")
        if kind == "BASE_TABLE":
            name = str(n.get("table_name", "")).lower()
            if n.get("catalog_name") or n.get("schema_name") or (name not in tables and name not in ctes):
                raise QueryRefused(f"table {n.get('table_name')!r} is not available; use one of: {', '.join(sorted(tables))}", "table")
        elif kind == "TABLE_FUNCTION":
            fn = str((n.get("function") or {}).get("function_name", "")).lower()
            if fn not in TABLE_FUNCTIONS:
                raise QueryRefused(f"table function {fn!r} is not allowed", "table_function")
        elif kind in ("SHOW_REF", "COLUMN_DATA", "BOUND_TABLE_REF", "DELIM_GET"):
            raise QueryRefused("only SELECT over the listed tables is allowed", "reference")
        if n.get("class") == "FUNCTION":
            fn = str(n.get("function_name", "")).lower()
            if fn in BLOCKED_FUNCTIONS:
                raise QueryRefused(f"function {n['function_name']!r} is not allowed", "function")
    return text


def plain(v: Any) -> Any:
    """A value as JSON. Not-a-number and infinity have no JSON form and become text, not a number or an empty cell."""
    if isinstance(v, float):
        return v if math.isfinite(v) else str(v)
    if isinstance(v, dt.datetime):
        return v.isoformat() + ("Z" if v.tzinfo is None else "")
    if isinstance(v, (dt.date, dt.time, dt.timedelta)):
        return str(v)
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, int) and not isinstance(v, bool) and abs(v) > 2 ** 53:
        return str(v)
    if isinstance(v, (list, tuple)):
        return [plain(x) for x in v]
    if isinstance(v, dict):
        return {str(k): plain(x) for k, x in v.items()}
    if isinstance(v, (bytes, bytearray)):
        return v.hex()
    return v if v is None or isinstance(v, (bool, int, str)) else str(v)


# ------------------------------------------------------------------------------------------------ the engine
def open_engine(root: str, files: Dict[str, List[str]], hidden: List[str], dims: Dict[str, bytes]) -> Tuple[Any, Set[str]]:
    """A new in-memory DuckDB with the tables of a query, closed to everything else."""
    import pyarrow as pa
    con = connect(Path(root), None, memory=MEMORY, threads=THREADS, spill=SPILL)
    try:
        con.execute("CREATE TEMP TABLE hidden_sources (source_id VARCHAR)")
        if hidden:
            con.execute(f"INSERT INTO hidden_sources SELECT unnest([{', '.join(T.lit(x) for x in hidden)}])")
        con.execute("SET python_enable_replacements=false")
        names, allowed = set(), []
        for name, paths in files.items():
            allowed += paths
            con.execute(f"CREATE VIEW {name} AS SELECT * FROM {scan(paths)} WHERE source_id NOT IN (SELECT source_id FROM hidden_sources)")
            names.add(name)
        for name, table in dims.items():
            con.register("incoming", pa.ipc.open_stream(table).read_all())
            con.execute(f"CREATE TABLE {name} AS SELECT * FROM incoming")
            con.unregister("incoming")
            names.add(name)
        con.execute(f"SET allowed_paths={file_list(allowed)}")
        con.execute("SET enable_external_access=false")
        con.execute("SET lock_configuration=true")
        return con, names
    except BaseException:
        con.close()
        raise


def _clean(e: Exception, root: str) -> str:
    text = str(e)
    for r in {str(Path(root)), Path(root).as_posix()}:
        text = text.replace(r, "<warehouse>")
    return text[:600]


def execute(sql: str, limit: int, timeout_s: float, tables: Dict[str, Any]) -> Dict[str, Any]:
    """One query, from the check of the statement to its rows. Runs in the query process."""
    import duckdb
    con, names = open_engine(**tables)
    late, done = threading.Event(), threading.Event()

    def watch() -> None:
        if done.wait(timeout_s):
            return
        late.set()
        while not done.is_set():                            # an interrupt between two statements is lost, so it is repeated until the query is over
            con.interrupt()
            done.wait(0.1)

    timer = threading.Thread(target=watch, daemon=True)
    try:
        timer.start()                                             # the check parses and binds on the same connection, so it is inside the time limit
        text = validate(con, sql, names)
        if late.is_set():
            raise QueryRefused(f"stopped after {timeout_s:g} s; narrow the time range or aggregate first")
        t0 = time.perf_counter()
        cur = con.execute(text)
        cols = [{"name": d[0], "type": str(d[1])} for d in cur.description]
        rows: List[List[Any]] = []
        size, cut = 0, None
        while cut is None:
            got = cur.fetchone()                                  # one at a time: a cell can be as large as the memory limit, and is only seen after it was fetched
            if got is None:
                break
            if late.is_set():
                raise QueryRefused(f"stopped after {timeout_s:g} s; narrow the time range or aggregate first")
            r = [plain(v) for v in got]
            size += sum(len(v) if isinstance(v, str) else 16 if not isinstance(v, (list, dict)) else len(json.dumps(v)) for v in r)
            if len(rows) >= limit or size > MAX_BYTES:
                cut = "rows" if len(rows) >= limit else "size"
                break
            rows.append(r)
        return {"columns": cols, "rows": rows, "row_count": len(rows), "truncated": cut, "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1), "limit": limit,
                "excluded_sources_hidden": len(tables["hidden"])}
    except duckdb.InterruptException as e:
        raise QueryRefused(f"stopped after {timeout_s:g} s; narrow the time range or aggregate first") from e
    except duckdb.OutOfMemoryException as e:
        raise QueryRefused(f"the query needs more than its memory limit ({MEMORY})") from e
    except duckdb.Error as e:
        if late.is_set():
            raise QueryRefused(f"stopped after {timeout_s:g} s") from e
        raise QueryRefused(_clean(e, tables["root"])) from e
    except QueryRefused:
        raise
    except (OverflowError, ValueError, RecursionError, MemoryError) as e:       # a value Python cannot hold (a huge interval) is the query's fault, not a server error
        raise QueryRefused(f"the result cannot be returned ({type(e).__name__})") from e
    finally:
        done.set()
        if timer.ident is not None:
            timer.join()
        con.close()


# ------------------------------------------------------------------------------------------------ queries
class Analytics:
    isolated = True                                                  # False only in tests that replace a barrier inside this process

    def __init__(self, pipe: Pipeline):
        self.pipe = pipe
        self._slots = threading.BoundedSemaphore(PARALLEL)
        self.workers = Workers()

    def _dims(self) -> Dict[str, Any]:
        import pyarrow as pa
        s, ts, f, i, b = pa.string(), pa.timestamp("us"), pa.float64(), pa.int64(), pa.bool_()
        from torqva.warehouse.pipeline import utc
        cat = self.pipe.catalog
        srcs = cat.sources()
        q = {r["source_id"]: json.loads(r["result"]) for r in cat.all("SELECT source_id, result FROM quality")}
        sessions, devices, scenarios = [], {}, []
        for r in srcs:
            m, g = r["meta"], q.get(r["source_id"], {})
            sessions.append({"source_id": r["source_id"], "kind": r["kind"], "mode": r["mode"], "name": r["name"], "session_id": m.get("session_id"), "device_id": m.get("device_id"), "firmware": m.get("firmware"),
                             "started_at": utc(m.get("started_at_unix")), "stopped_at": utc(m.get("stopped_at_unix")), "origin_class": m.get("origin_class"), "qualification": m.get("qualification"),
                             "excluded": bool(m.get("excluded")), "provenance_recorded": bool(m.get("provenance_recorded")), "quality_status": g.get("status"), "quality_score": g.get("score"),
                             "rows_accepted": g.get("accepted"), "rows_rejected": g.get("rejected"), "content_sha256": r["content_sha"], "bytes": r["bytes"], "ingested_at": utc(r["updated"])})
            if m.get("device_id"):
                d = devices.setdefault(m["device_id"], {"device_id": m["device_id"], "sessions": 0, "first_seen": None, "last_seen": None})
                t = utc(m.get("started_at_unix"))
                d["sessions"] += 1
                if t:
                    d["first_seen"], d["last_seen"] = min(d["first_seen"] or t, t), max(d["last_seen"] or t, t)
            for e in m.get("experiments") or []:
                scenarios.append({"source_id": r["source_id"], **{k: None if e.get(k) is None else str(e[k]) for k in ("experiment_id", "class", "split", "noise_profile", "scenario_id", "profile", "secondary_class")},
                                  "seed": e.get("seed")})
        mk = lambda rows, sch: pa.Table.from_pylist(rows, schema=pa.schema(sch))              # noqa: E731
        ds = [json.loads(r["manifest"]) for r in cat.all("SELECT manifest FROM datasets")]
        return {
            "sessions": mk(sessions, [(n, s) for n in ("source_id", "kind", "mode", "name", "session_id", "device_id", "firmware")] + [("started_at", ts), ("stopped_at", ts), ("origin_class", s), ("qualification", s),
                           ("excluded", b), ("provenance_recorded", b), ("quality_status", s), ("quality_score", f), ("rows_accepted", i), ("rows_rejected", i), ("content_sha256", s), ("bytes", i), ("ingested_at", ts)]),
            "devices": mk(list(devices.values()), [("device_id", s), ("sessions", i), ("first_seen", ts), ("last_seen", ts)]),
            "signals": mk(S.describe(), [("name", s), ("unit", s), ("kind", s), ("sensor", s), ("low", f), ("high", f), ("source_names", pa.list_(s))]),
            "scenarios": mk(scenarios, [(n, s) for n in ("source_id", "experiment_id", "class", "split", "noise_profile", "scenario_id", "profile", "secondary_class")] + [("seed", i)]),
            "dataset_versions": mk([{"name": d["name"], "version": d["version"], "kind": d["kind"], "mode": d["mode"], "records": d["records"], "content_hash": d["content_hash"], "spec_hash": d["spec_hash"],
                                     "schema_version": d["schema_version"], "created_at": utc(d["created_at"])} for d in ds],
                                   [("name", s), ("version", i), ("kind", s), ("mode", s), ("records", i), ("content_hash", s), ("spec_hash", s), ("schema_version", s), ("created_at", ts)]),
            "pipeline_runs": mk([{**{k: r[k] for k in ("run_id", "kind", "status", "duration_s", "transform_version", "rows_in", "rows_out", "rows_rejected", "rows_duplicate", "sources_done", "sources_skipped", "sources_failed")},
                                  "started_at": utc(r["started"])} for r in cat.runs(500)],
                                [("run_id", s), ("kind", s), ("status", s), ("started_at", ts), ("duration_s", f), ("transform_version", s)] + [(n, i) for n in ("rows_in", "rows_out", "rows_rejected", "rows_duplicate", "sources_done", "sources_skipped", "sources_failed")]),
        }

    def _inputs(self, include_excluded: bool) -> Dict[str, Any]:
        """What open_engine() needs, as plain values that can be sent to the query process."""
        import pyarrow as pa
        self.pipe.store.check_writable(Path(self.pipe.root) / "tmp")
        dims = {}
        for name, table in self._dims().items():
            sink = pa.BufferOutputStream()
            with pa.ipc.new_stream(sink, table.schema) as w:
                w.write_table(table)
            dims[name] = sink.getvalue().to_pybytes()
        files = {name: self.pipe.store.paths(table) for name, (table, _) in FILE_TABLES.items()}
        return {"root": str(self.pipe.root), "files": {n: p for n, p in files.items() if p}, "dims": dims,
                "hidden": [] if include_excluded else [r["source_id"] for r in self.pipe.catalog.sources() if r["meta"].get("excluded")]}

    def query(self, sql: str, *, limit: int = 1000, include_excluded: bool = False, timeout_s: float = TIMEOUT_S) -> Dict[str, Any]:
        limit = max(1, min(int(limit), MAX_ROWS))
        if not self._slots.acquire(timeout=2.0):
            raise QueryBusy("two queries are already running; try again in a moment")
        try:
            request = {"sql": sql, "limit": limit, "timeout_s": timeout_s, "tables": self._inputs(include_excluded)}
            if not self.isolated:
                return execute(**request)
            try:
                answer = self.workers.ask(request, timeout_s)
            except WorkerDied as e:
                raise QueryRefused(f"stopped after {timeout_s:g} s; narrow the time range or aggregate first" if e.late else
                                   f"the query needs more than its memory limit ({LIMIT_MB} MB)", "time" if e.late else "memory") from e
            if "refused" in answer:
                raise QueryRefused(answer["refused"], answer["reason"])
            return answer["result"]
        finally:
            self._slots.release()

    def close(self) -> None:
        self.workers.close()

    def tables(self) -> List[Dict[str, Any]]:
        """The tables a query can use, with their columns."""
        con, names = open_engine(**self._inputs(True))
        try:
            live = {n: self.pipe.store.live(t) for n, (t, _) in FILE_TABLES.items()}
            out = []
            for n in [*DIM_TABLES, *FILE_TABLES]:
                if n not in names:
                    continue
                about = DIM_TABLES.get(n) or FILE_TABLES[n][1]
                files = live.get(n)
                out.append({"name": n, "layer": "dimension" if n in DIM_TABLES else FILE_TABLES[n][0].split(".")[0], "about": about,
                            "rows": con.execute(f"SELECT count(*) FROM {n}").fetchone()[0] if files is None else sum(f["rows"] for f in files), "files": len(files) if files is not None else None,
                            "bytes": sum(f["bytes"] for f in files) if files is not None else None,
                            "columns": [{"name": r[0], "type": r[1], "unit": S.BY_NAME[r[0]].unit if r[0] in S.BY_NAME else None} for r in con.execute(f"DESCRIBE {n}").fetchall()]})
            return out
        finally:
            con.close()
