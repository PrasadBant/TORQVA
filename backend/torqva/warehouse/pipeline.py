"""Moves sources through the layers: raw (bronze), validated (silver), analytical (gold).

* Incremental: a source is processed when its content or the version of a transformation changed since the last run. Running twice changes nothing.
* Restartable: each group of sources is committed on its own, for each layer, together with the state that says it was done. A run that dies continues where it stopped.
* Replacing: a changed source replaces its own rows in one transaction. It is never appended to its earlier rows, so a repeated or interrupted run cannot duplicate them.
* One implementation: batch, backfill and the live recording use the same readers and the same SQL.

Delivery: a source file can be read more than once, its rows are visible once. This holds for this process and this catalogue; it is not a claim about the telemetry link before the recorder.
"""
from __future__ import annotations

import json
import logging
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from torqva.simulation.jobs import Cancelled
from torqva.warehouse import schema as S
from torqva.warehouse import sources as src
from torqva.warehouse import transforms as T
from torqva.warehouse.catalog import Catalog
from torqva.warehouse.store import ROW_GROUP, NewFile, Store

log = logging.getLogger(__name__)

RAW_VERSION = "bronze/1"
BATCH_BYTES = 32 << 20                            # source bytes processed and committed together
BATCH_SOURCES = 60
MEMORY = "512MB"                                  # DuckDB spills to disk above this. 1 GB was measured 8 % faster on 1.8 million rows and held 420 MB more
THREADS = 4
LIVE_CHUNK = 1 << 20                              # most bytes read from a growing recording at a time
LAYERS = ("bronze", "silver", "gold")
SILVER_TABLES = {"telemetry": "silver.telemetry", "events": "silver.events", "edge": "silver.edge", "labels": "silver.labels", "evaluation": "silver.model_metrics"}
PROCESSED_TABLES = (*SILVER_TABLES.values(), "silver.rejected")
GOLD_TABLES = (*T.GOLD, "gold.event_summary")
RESERVED = {"source_id", "row_no", "ingested_at"}

Progress = Callable[[float, str], None]


def _quiet(_f: float, _m: str = "") -> None:
    pass


def connect(root: Path, store: Optional[Store], *, memory: str = MEMORY, threads: int = THREADS, spill: str = "20GB") -> Any:
    """An in-memory DuckDB with limits. It spills inside the warehouse; the default would be `.tmp` in the working directory."""
    import duckdb
    tmp = Path(root) / "tmp"
    if store is not None:                                            # the query process has no store: the backend checked the folder before it asked
        store.check_writable(tmp)
    return duckdb.connect(":memory:", config={"memory_limit": memory, "threads": threads, "temp_directory": tmp.as_posix(), "max_temp_directory_size": spill,
                                              "lambda_syntax": "DISABLE_SINGLE_ARROW", "autoinstall_known_extensions": False, "autoload_known_extensions": False})


def file_list(paths: Sequence[str]) -> str:
    return "[" + ", ".join(T.lit(p) for p in paths) + "]"


def scan(paths: Sequence[str]) -> str:
    """The rows of these files. The folder names repeat what the rows say and are not read as columns."""
    return f"read_parquet({file_list(paths)}, union_by_name=true, hive_partitioning=false)"


class Pipeline:
    def __init__(self, root: Path):
        self.root = Path(root)
        Store.check_writable(self.root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.catalog = Catalog(self.root / "catalog.db")
        self.store = Store(self.root, self.catalog)
        self.live_runs: Set[str] = set()

    def close(self) -> None:
        self.catalog.close()

    # ================================================================ one run
    def run(self, found: Iterable[src.Source], *, unchanged: Iterable[str] = (), kind: str = "update", user: str = "local", layers: Sequence[str] = LAYERS, force: bool = False, cancelled: Callable[[], bool] = lambda: False,
            progress: Progress = _quiet, failed_sources: Sequence[Tuple[str, str]] = (), config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Bring the given sources up to date in every layer. `unchanged` names sources that need no new read, only a check of their transformation versions. `force` reprocesses all of them
        although nothing changed (a backfill)."""
        with self.catalog.writer():
            self.catalog.close_interrupted(self.live_runs)
            run_id = f"{datetime.now(timezone.utc):%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:8]}"
            self.catalog.start_run(run_id, kind, {"force": force, "layers": list(layers), **(config or {})}, user, f"{RAW_VERSION} {T.SILVER_VERSION} {T.GOLD_VERSION}", S.SCHEMA_VERSION)
            status, error, out = "FAILED", None, {}
            try:
                for sid, why in failed_sources:
                    self.catalog.run_error(run_id, sid, "source", why)
                found = list(found)
                same = set(unchanged)
                ids = {s.source_id for s in found} | same
                with self.catalog.tx() as db:
                    self.catalog.add_counts(db, run_id, sources_skipped=len(same))
                if "bronze" in layers:
                    self._bronze(run_id, found, force, cancelled, lambda f: progress(0.4 * f, "raw"))
                if "silver" in layers:
                    self._silver(run_id, ids, force, cancelled, lambda f: progress(0.4 + 0.45 * f, "validate"))
                if "gold" in layers:
                    self._gold(run_id, ids, force, cancelled, lambda f: progress(0.85 + 0.1 * f, "aggregate"))
                out["compaction"] = self.store.compact(run_id, cancelled=cancelled)
                out["vacuum"] = self.store.vacuum()
                bad = self.catalog.one("SELECT count(DISTINCT source_id) n FROM run_errors WHERE run_id=?", (run_id,))["n"]
                status = "SUCCEEDED" if not bad else "PARTIAL" if bad < len(ids | {s for s, _ in failed_sources}) else "FAILED"
                error = f"{bad} source(s) failed; see the errors of this run" if bad else None
            except Cancelled:
                status, error = "CANCELLED", "cancelled; the groups finished before stay committed"
            except Exception as e:
                log.exception("warehouse run %s failed", run_id)
                error = f"{type(e).__name__}: {e}"
            finally:
                result = self.catalog.finish_run(run_id, status, error, out)
            return result

    @staticmethod
    def _groups(items: Sequence[Dict[str, Any]], key: Callable[[Dict[str, Any]], Any]) -> List[List[Dict[str, Any]]]:
        """Sources that can share a statement and a file (same key), in bounded groups."""
        out: List[List[Dict[str, Any]]] = []
        last, size = None, 0
        for s in sorted(items, key=lambda s: (json.dumps(key(s)), s["source_id"])):
            k = json.dumps(key(s))
            if k != last or size + s["bytes"] > BATCH_BYTES or len(out[-1]) >= BATCH_SOURCES:
                out.append([])
                last, size = k, 0
            out[-1].append(s)
            size += s["bytes"]
        return out

    # ================================================================ bronze
    def _bronze(self, run_id: str, found: Sequence[src.Source], force: bool, cancelled: Callable[[], bool], progress: Callable[[float], None]) -> None:
        state = self.catalog.state("bronze")
        todo, skipped = [], 0
        for s in found:
            st = state.get(s.source_id)
            if not force and st and st["input_fp"] == s.content_sha and st["version"] == RAW_VERSION:
                skipped += 1
                continue
            try:
                s.meta["headers"] = {} if s.kind == src.EVALUATION else {p: src.read_header(f) for p, f in s.parts.items()}
                todo.append({**s.row(), "source": s})
            except (OSError, UnicodeDecodeError) as e:
                self.catalog.run_error(run_id, s.source_id, "bronze", f"{type(e).__name__}: {e}")
        with self.catalog.tx() as db:
            self.catalog.add_counts(db, run_id, sources_skipped=skipped)
        groups = self._groups(todo, lambda r: (r["kind"], r["mode"], r["month"], r["meta"]["headers"]))
        for i, g in enumerate(groups):
            self._bronze_group(run_id, [r["source"] for r in g], cancelled)
            progress((i + 1) / len(groups))

    def _bronze_group(self, run_id: str, group: Sequence[src.Source], cancelled: Callable[[], bool]) -> None:
        part = (group[0].mode, group[0].month)
        new: List[NewFile] = []
        done: Dict[str, int] = {}
        rejected: List[Dict[str, Any]] = []
        try:
            for name in group[0].parts:
                with self.store.writer(f"bronze.{name}", part) as w:
                    for s in group:
                        if s.source_id in done and done[s.source_id] < 0:
                            continue
                        n, bad = 0, []
                        try:
                            for b in self._read_part(s, name, bad):
                                if cancelled():
                                    raise Cancelled()
                                w.write(b)
                                n += b.num_rows
                        except (src.SourceError, OSError, UnicodeDecodeError, S.SchemaError) as e:      # rows already written belong to a source without state: they must not become visible
                            self.catalog.run_error(run_id, s.source_id, "bronze", f"{type(e).__name__}: {e}")
                            done[s.source_id] = -1
                            continue
                        rejected += bad
                        done[s.source_id] = done.get(s.source_id, 0) + n + len(bad)
                new += w.files
            broken = {s for s, n in done.items() if n < 0}
            if broken:                                                   # rare: write the group again without the broken sources
                self._drop(new)
                rest = [s for s in group if s.source_id not in broken]
                return self._bronze_group(run_id, rest, cancelled) if rest else None
            if rejected:
                with self.store.writer("bronze.rejected", part) as w:
                    w.write(rejected_batch(rejected))
                new += w.files
            self._swap(run_id, "bronze", new, {s.source_id for s in group}, [f"bronze.{p}" for p in (*src_parts(group[0]), "rejected")],
                       lambda db: self._bronze_state(db, run_id, group, done))
        except BaseException:
            self._drop(new)
            raise

    def _bronze_state(self, db: Any, run_id: str, group: Sequence[src.Source], rows: Dict[str, int]) -> None:
        for s in group:
            old = db.execute("SELECT content_sha, meta FROM sources WHERE source_id=?", (s.source_id,)).fetchone()
            if old and old["content_sha"] != s.content_sha and not old["content_sha"].startswith("live:"):
                s.meta["replaced"] = [*json.loads(old["meta"]).get("replaced", []), {"content_sha": old["content_sha"], "until": time.time(), "run_id": run_id}][-10:]
            self.catalog.put_source(db, s.row())
            self.catalog.put_state(db, s.source_id, "bronze", s.content_sha, RAW_VERSION, run_id, rows.get(s.source_id, 0))
            db.execute("DELETE FROM state WHERE source_id=? AND layer='live'", (s.source_id,))
        self.catalog.add_counts(db, run_id, rows_in=sum(rows.values()), sources_done=len(group))

    @staticmethod
    def _tag(batch: Any, source_id: str, at: float) -> Any:
        import pyarrow as pa
        clash = RESERVED & (set(batch.schema.names) - {"row_no"})
        if clash:
            raise S.SchemaError(f"RESERVED_COLUMN: the source uses {sorted(clash)}")
        n = batch.num_rows
        return pa.RecordBatch.from_arrays([pa.array([source_id] * n, pa.string()), *batch.columns, pa.array([at] * n, pa.float64())], names=["source_id", *batch.schema.names, "ingested_at"])

    def _read_part(self, s: src.Source, name: str, bad: List[Dict[str, Any]]) -> Iterable[Any]:
        import pyarrow as pa
        at = time.time()
        if s.kind == src.EVALUATION:
            run = next((r for r in src.evaluation_runs(s.path) if str(r["id"]) == s.name), None)
            if run is None or src.evaluation(run, s.path).content_sha != s.content_sha:
                raise src.SourceError("the evaluation run changed while it was read")
            yield self._tag(pa.RecordBatch.from_pydict({"row_no": [0], "document": [json.dumps(run, sort_keys=True)]}), s.source_id, at)
            return
        rd = src.RawReader(s.parts[name])
        for b in rd.batches():
            yield self._tag(b, s.source_id, at)
        bad += [{"source_id": s.source_id, "part": name, "row_no": n, "cells_expected": e, "cells_found": f, "raw": t} for n, e, f, t in rd.rejected]
        if src.file_sha(s.parts[name]) != s.meta["file_sha256"][s.parts[name].name]:
            raise src.SourceError(f"{s.parts[name].name} changed while it was read; it is taken in the next run")

    # ================================================================ swap helpers
    def _drop(self, files: Sequence[NewFile]) -> None:
        for f in files:
            try:
                (self.root / f.path).unlink()
            except OSError:
                pass                                                     # unlisted: vacuum takes it

    def _swap(self, run_id: str, layer: str, new: List[NewFile], ids: Set[str], tables: Sequence[str], also: Callable[[Any], None]) -> None:
        """Commit new rows of `ids`, dropping their earlier rows from `tables`."""
        kept: List[NewFile] = []
        gone: List[str] = []
        try:
            for t in tables:
                k, g = self.store.survivors(t, ids)
                kept += k
                gone += g
            self.store.commit([*new, *kept], gone, run_id, also)
        except BaseException:
            self._drop(kept)
            raise

    # ================================================================ silver
    def _pending(self, layer: str, ids: Set[str], force: bool, version: str, below: str) -> List[Dict[str, Any]]:
        """Sources whose lower layer is newer than this one, with the fingerprint of that input."""
        lower, own = self.catalog.state(below), self.catalog.state(layer)
        out = []
        for s in self.catalog.sources(ids):
            b, o = lower.get(s["source_id"]), own.get(s["source_id"])
            if b is None:
                continue
            fp = f"{b['input_fp']}|{b['version']}"
            if force or o is None or o["input_fp"] != fp or o["version"] != version:
                out.append({**s, "fp": fp})
        return out

    def _silver(self, run_id: str, ids: Set[str], force: bool, cancelled: Callable[[], bool], progress: Callable[[float], None]) -> None:
        todo = self._pending("silver", ids, force, T.SILVER_VERSION, "bronze")
        groups = self._groups(todo, lambda r: (r["kind"], r["mode"], r["month"], r["meta"].get("headers"), r["meta"].get("units")))
        for i, g in enumerate(groups):
            if cancelled():
                raise Cancelled()
            try:
                self._silver_group(run_id, g, cancelled)
            except Cancelled:
                raise
            except Exception as e:                                       # one group with a wrong schema does not stop the others
                if not isinstance(e, S.SchemaError):
                    log.exception("warehouse: validation failed")
                for s in g:
                    self.catalog.run_error(run_id, s["source_id"], "silver", f"{type(e).__name__}: {e}")
            progress((i + 1) / len(groups))

    def _source_table(self, group: Sequence[Dict[str, Any]]) -> Any:
        import pyarrow as pa
        m = [s["meta"] for s in group]
        return pa.table({"source_id": pa.array([s["source_id"] for s in group], pa.string()), "mode": [s["mode"] for s in group], "kind": [s["kind"] for s in group],
                         "session_id": pa.array([x.get("session_id") for x in m], pa.string()), "device_id": pa.array([x.get("device_id") for x in m], pa.string()),
                         "started_at": pa.array([x.get("started_at_unix") for x in m], pa.float64()), "origin_class": [x["origin_class"] for x in m],
                         "qualification": [x["qualification"] for x in m], "excluded": [bool(x["excluded"]) for x in m]})

    def _copy(self, con: Any, sql: str, table: str, part: Tuple[str, str], cancelled: Callable[[], bool]) -> List[NewFile]:
        with self.store.writer(table, part) as w:
            for b in con.execute(sql).to_arrow_reader(ROW_GROUP):
                if cancelled():
                    raise Cancelled()
                w.write(b)
        return w.files

    def _silver_group(self, run_id: str, g: List[Dict[str, Any]], cancelled: Callable[[], bool]) -> None:
        ids, part, kind = {s["source_id"] for s in g}, (g[0]["mode"], g[0]["month"]), g[0]["kind"]
        idl = "(" + ", ".join(T.lit(i) for i in sorted(ids)) + ")"
        new: List[NewFile] = []
        quality: List[Dict[str, Any]] = []
        self.store.intact([f"bronze.{p}" for p in ("telemetry", "events", "edge", "labels", "evaluation", "rejected")], ids)
        con = connect(self.root, self.store)
        try:
            con.register("src", self._source_table(g))
            files = lambda t: self.store.paths(t, ids)                   # noqa: E731
            view = lambda p: con.execute(f"CREATE OR REPLACE TEMP VIEW raw AS SELECT * FROM {scan(files(f'bronze.{p}'))} WHERE source_id IN {idl}")   # noqa: E731
            malformed: Dict[Tuple[str, str], int] = {}
            rejects: List[str] = []
            if files("bronze.rejected"):
                con.execute(f"CREATE TEMP TABLE bad AS SELECT * FROM {scan(files('bronze.rejected'))} WHERE source_id IN {idl}")
                malformed = {(a, b): n for a, b, n in con.execute("SELECT source_id, part, count(*) FROM bad GROUP BY ALL").fetchall()}
                rejects.append(f"SELECT bad.source_id, bad.part, bad.row_no, src.mode, 'MALFORMED' AS reason, {T.lit(run_id)} AS run_id FROM bad JOIN src USING (source_id)")
            rows_out = dup = 0
            if kind == src.EVALUATION:
                new += self._metrics(con, run_id, part, files("bronze.evaluation"), ids)
            else:
                m = S.resolve(g[0]["meta"]["headers"]["telemetry"], g[0]["meta"].get("units"))
                have = {s["source_id"]: None for s in g}
                if files("bronze.telemetry"):
                    view("telemetry")
                    con.execute(T.work_sql(m))
                    new += self._copy(con, T.telemetry_sql(m, run_id), SILVER_TABLES["telemetry"], part, cancelled)
                    cur = con.execute(T.quality_sql(m))
                    names = [d[0] for d in cur.description]
                    have.update({r[0]: dict(zip(names, r)) for r in cur.fetchall()})
                    con.execute(f"CREATE TEMP TABLE rej AS {T.rejected_sql(run_id)}")
                    rejects.append("SELECT * FROM rej")
                for s in g:
                    c = have[s["source_id"]] or empty_counts(m)
                    r = T.quality_result(c, m, s["meta"], malformed.get((s["source_id"], "telemetry"), 0))
                    r["mapping"] = m.fingerprint
                    quality.append({"source_id": s["source_id"], **r})
                    rows_out += r["accepted"]
                    dup += r["duplicates"]
                for p, sql in (("events", T.EVENTS_SQL), ("edge", T.EDGE_SQL), ("labels", T.LABELS_SQL)):
                    if files(f"bronze.{p}"):
                        view(p)
                        new += self._copy(con, sql.format(run=T.lit(run_id)), SILVER_TABLES[p], part, cancelled)
                        if p in T.PART_REJECTS:
                            con.execute(f"CREATE TEMP TABLE rej_{p} AS {T.part_rejected_sql(p, run_id)}")
                            rejects.append(f"SELECT * FROM rej_{p}")
            n_rej = 0
            if rejects:
                fs = self._copy(con, " UNION ALL BY NAME ".join(rejects), "silver.rejected", part, cancelled)
                new += fs
                n_rej = sum(f.rows for f in fs)

            def also(db: Any) -> None:
                for q in quality:
                    db.execute("INSERT OR REPLACE INTO quality VALUES(?,?,?,?,?)", (q["source_id"], run_id, time.time(), q["score"], json.dumps(q)))
                for s in g:
                    n = next((q["accepted"] for q in quality if q["source_id"] == s["source_id"]), 0)
                    self.catalog.put_state(db, s["source_id"], "silver", s["fp"], T.SILVER_VERSION, run_id, n)
                self.catalog.add_counts(db, run_id, rows_out=rows_out, rows_rejected=n_rej, rows_duplicate=dup)
            self._swap(run_id, "silver", new, ids, PROCESSED_TABLES, also)
        except BaseException:
            self._drop(new)
            raise
        finally:
            con.close()

    def _metrics(self, con: Any, run_id: str, part: Tuple[str, str], files: List[str], ids: Set[str]) -> List[NewFile]:
        """Every number of an evaluation run as one row, with the scope of its suite: what data it was measured on."""
        import pyarrow as pa
        rows: List[Dict[str, Any]] = []
        for sid, doc in con.execute(f"SELECT source_id, document FROM {scan(files)} ORDER BY source_id").fetchall():
            if sid not in ids:
                continue
            d = json.loads(doc)
            for suite, res in sorted((d.get("results") or {}).items()):
                if not isinstance(res, dict):
                    continue
                base = {"source_id": sid, "evaluation_id": str(d["id"]), "engine": (d.get("environment") or {}).get("engine"), "suite": suite, "data_scope": res.get("scope") or "NOT_RECORDED",
                        "definition_digest": res.get("definition_digest"), "status": res.get("status"), "finished_at": utc(d.get("finished_at")), "seed": d.get("seed"), "run_id": run_id}
                for path, v in numbers(res):
                    rows.append({**base, "metric": path, "value": v})
        sch = pa.schema([("source_id", pa.string()), ("evaluation_id", pa.string()), ("engine", pa.string()), ("suite", pa.string()), ("data_scope", pa.string()), ("definition_digest", pa.string()),
                         ("status", pa.string()), ("finished_at", pa.timestamp("us")), ("seed", pa.int64()), ("metric", pa.string()), ("value", pa.float64()), ("run_id", pa.string())])
        with self.store.writer(SILVER_TABLES["evaluation"], part) as w:
            if rows:
                w.write(pa.RecordBatch.from_pylist(rows, schema=sch))
        return w.files

    # ================================================================ gold
    def _gold(self, run_id: str, ids: Set[str], force: bool, cancelled: Callable[[], bool], progress: Callable[[float], None]) -> None:
        todo = [s for s in self._pending("gold", ids, force, T.GOLD_VERSION, "silver") if s["kind"] != src.EVALUATION]
        groups = self._groups(todo, lambda r: (r["mode"], r["month"]))
        for i, g in enumerate(groups):
            if cancelled():
                raise Cancelled()
            gids = {s["source_id"] for s in g}
            idl = "(" + ", ".join(T.lit(x) for x in sorted(gids)) + ")"
            part = (g[0]["mode"], g[0]["month"])
            new: List[NewFile] = []
            con = connect(self.root, self.store, threads=1)               # several threads add floats in a changing order: the last digits, and every hash over them, would differ per run
            try:
                self.store.intact(("silver.telemetry", "silver.events"), gids)
                tel, ev = self.store.paths("silver.telemetry", gids), self.store.paths("silver.events", gids)
                if tel:
                    con.execute(f"CREATE TEMP VIEW silver AS SELECT * FROM {scan(tel)} WHERE source_id IN {idl}")
                    for t, (_, sql) in T.GOLD.items():
                        new += self._copy(con, f"SELECT *, {T.lit(run_id)} AS run_id FROM ({sql}) ORDER BY ALL", t, part, cancelled)
                if ev:
                    con.execute(f"CREATE TEMP VIEW events AS SELECT * FROM {scan(ev)} WHERE source_id IN {idl}")
                    new += self._copy(con, f"SELECT *, {T.lit(run_id)} AS run_id FROM ({T.GOLD_EVENTS[1]}) ORDER BY ALL", "gold.event_summary", part, cancelled)
                rows = {s: n for f in new if f.table == "gold.session_summary" for s, n in f.sources.items()}
                self._swap(run_id, "gold", new, gids, GOLD_TABLES,
                           lambda db: [self.catalog.put_state(db, s["source_id"], "gold", s["fp"], T.GOLD_VERSION, run_id, rows.get(s["source_id"], 0)) for s in g])
            except BaseException:
                self._drop(new)
                raise
            finally:
                con.close()
            progress((i + 1) / len(groups))

    # ================================================================ removal
    def forget(self, source_id: str, user: str) -> Dict[str, Any]:
        """Remove one source from every layer. The source itself is not touched; exported dataset versions stay."""
        with self.catalog.writer():
            if self.catalog.one("SELECT 1 FROM sources WHERE source_id=?", (source_id,)) is None:
                raise KeyError(source_id)
            run_id = f"{datetime.now(timezone.utc):%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:8]}"
            self.catalog.start_run(run_id, "forget", {"source_id": source_id}, user, "", S.SCHEMA_VERSION)
            tables = [r["tbl"] for r in self.catalog.all("SELECT DISTINCT f.tbl FROM files f JOIN file_sources s USING(file_id) WHERE f.removed IS NULL AND s.source_id=?", (source_id,))]

            def also(db: Any) -> None:
                for t in ("state", "quality", "sources"):
                    db.execute(f"DELETE FROM {t} WHERE source_id=?", (source_id,))
            try:
                self._swap(run_id, "", [], {source_id}, tables, also)
            except Exception as e:
                self.catalog.finish_run(run_id, "FAILED", f"{type(e).__name__}: {e}")
                raise
            return self.catalog.finish_run(run_id, "SUCCEEDED")


def rejected_batch(rows: Sequence[Dict[str, Any]]) -> Any:
    import pyarrow as pa
    return pa.RecordBatch.from_pylist(list(rows), schema=pa.schema([("source_id", pa.string()), ("part", pa.string()), ("row_no", pa.int64()), ("cells_expected", pa.int64()), ("cells_found", pa.int64()),
                                                                    ("raw", pa.string())]))


def src_parts(s: src.Source) -> List[str]:
    return ["telemetry", "events", "edge"] if s.kind == src.RECORDING else ["telemetry", "labels", "features_ext"] if s.kind == src.SYNTHETIC else ["evaluation"]


def empty_counts(m: S.Mapping) -> Dict[str, Any]:
    keys = ("rows", "accepted", "r_missing_time", "r_invalid_time", "r_foreign_clock", "r_duplicate", "bad_cells", "frozen_cells", "marked_invalid_cells", "out_of_order", "time_collisions", "gaps",
            "gap_s", "covered_s", "good", "partial", "suspect", "vi_rows", "vi_off")
    return {**{k: 0 for k in keys}, **{f"c_{n}": 0 for n in m.recorded}}


def utc(unix: Any) -> Optional[datetime]:
    try:
        return datetime.fromtimestamp(float(unix), timezone.utc).replace(tzinfo=None)
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def numbers(d: Dict[str, Any], prefix: str = "") -> Iterable[Tuple[str, float]]:
    """The numeric leaves of a result document. Lists (cases, per-scenario tables) stay in the raw document."""
    for k, v in d.items():
        if isinstance(v, bool):
            yield prefix + k, float(v)
        elif isinstance(v, (int, float)):
            yield prefix + k, float(v)
        elif isinstance(v, dict):
            yield from numbers(v, f"{prefix}{k}.")
