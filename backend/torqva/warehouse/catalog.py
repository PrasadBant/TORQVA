"""What the platform knows about its own data, in one SQLite file: sources, Parquet files, pipeline runs, quality results and dataset versions.

The list of live files is the commit point. A Parquet file exists for readers only once it is listed here, and the change of a table (new files in, replaced files out, state of the
sources, counts of the run) is one transaction. A process that dies before the commit leaves an unlisted file, which `store.vacuum` removes.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Sequence

CATALOG_VERSION = 1
RUN_HISTORY = 500                                # finished runs kept for display; a run that produced live data is always kept

_DDL = """
CREATE TABLE IF NOT EXISTS sources(source_id TEXT PRIMARY KEY, kind TEXT NOT NULL, mode TEXT NOT NULL CHECK(mode IN ('PHYSICAL','SIMULATION','MIXED')), name TEXT NOT NULL, month TEXT NOT NULL,
  content_sha TEXT NOT NULL, bytes INTEGER NOT NULL, meta TEXT NOT NULL, first_seen REAL NOT NULL, updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS files(file_id TEXT PRIMARY KEY, tbl TEXT NOT NULL, path TEXT NOT NULL UNIQUE, rows INTEGER NOT NULL, bytes INTEGER NOT NULL, sha256 TEXT NOT NULL,
  run_id TEXT NOT NULL, created REAL NOT NULL, removed REAL);
CREATE INDEX IF NOT EXISTS files_live ON files(tbl, removed);
CREATE TABLE IF NOT EXISTS file_sources(file_id TEXT NOT NULL REFERENCES files(file_id) ON DELETE CASCADE, source_id TEXT NOT NULL, rows INTEGER NOT NULL, PRIMARY KEY(file_id, source_id));
CREATE INDEX IF NOT EXISTS file_sources_source ON file_sources(source_id);
CREATE TABLE IF NOT EXISTS state(source_id TEXT NOT NULL, layer TEXT NOT NULL, input_fp TEXT NOT NULL, version TEXT NOT NULL, run_id TEXT NOT NULL, rows INTEGER NOT NULL, at REAL NOT NULL,
  PRIMARY KEY(source_id, layer));
CREATE TABLE IF NOT EXISTS runs(run_id TEXT PRIMARY KEY, kind TEXT NOT NULL, status TEXT NOT NULL, started REAL NOT NULL, finished REAL, duration_s REAL, transform_version TEXT, schema_version TEXT,
  config TEXT NOT NULL, rows_in INTEGER DEFAULT 0, rows_out INTEGER DEFAULT 0, rows_rejected INTEGER DEFAULT 0, rows_duplicate INTEGER DEFAULT 0, sources_done INTEGER DEFAULT 0,
  sources_skipped INTEGER DEFAULT 0, sources_failed INTEGER DEFAULT 0, error TEXT, user TEXT, output TEXT);
CREATE TABLE IF NOT EXISTS run_errors(run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE, source_id TEXT, layer TEXT, error TEXT NOT NULL, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS quality(source_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, at REAL NOT NULL, score REAL, result TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS datasets(name TEXT NOT NULL, version INTEGER NOT NULL, content_hash TEXT NOT NULL, run_id TEXT NOT NULL, created REAL NOT NULL, manifest TEXT NOT NULL, PRIMARY KEY(name, version));
"""


class CatalogError(RuntimeError):
    pass


class WriterBusy(CatalogError):
    """Another process is changing this warehouse."""


class Catalog:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._mu = threading.RLock()                                   # one connection, used by request threads and the pipeline thread
        self._db = sqlite3.connect(str(self.path), check_same_thread=False, timeout=30.0, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.execute("PRAGMA journal_mode=WAL")
        v = self._db.execute("PRAGMA user_version").fetchone()[0]
        if v not in (0, CATALOG_VERSION):
            self._db.close()
            raise CatalogError(f"catalogue version {v} was written by another version of TORQVA (this one knows {CATALOG_VERSION}); it is not opened")
        self._db.executescript(_DDL)
        self._db.execute(f"PRAGMA user_version={CATALOG_VERSION}")
        self._writer = sqlite3.connect(str(self.path.with_name("writer.lock")), check_same_thread=False, timeout=0.0, isolation_level=None)
        self._writer_mu = threading.RLock()
        self._writer_depth = 0

    def close(self, wait_s: float = 10.0) -> None:
        """Waits a moment for a run that is ending; one that does not end is found as INTERRUPTED at the next start."""
        got = self._writer_mu.acquire(timeout=wait_s)
        try:
            with self._mu:
                self._db.close()
                self._writer.close()
        finally:
            if got:
                self._writer_mu.release()

    # ---------------------------------------------------------------- transactions
    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        with self._mu:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield self._db
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    @contextmanager
    def writer(self) -> Iterator[None]:
        """One writer at a time, in this process (a lock) and between processes (an SQLite lock that the operating system releases when a process dies)."""
        with self._writer_mu:
            if self._writer_depth == 0:
                try:
                    self._writer.execute("BEGIN EXCLUSIVE")
                except sqlite3.OperationalError as e:
                    raise WriterBusy("another process is changing this warehouse; try again when it has finished") from e
            self._writer_depth += 1
            try:
                yield
            finally:
                self._writer_depth -= 1
                if self._writer_depth == 0:
                    self._writer.execute("ROLLBACK")

    def all(self, sql: str, args: Sequence[Any] = ()) -> List[Dict[str, Any]]:
        with self._mu:
            return [dict(r) for r in self._db.execute(sql, args).fetchall()]

    def one(self, sql: str, args: Sequence[Any] = ()) -> Optional[Dict[str, Any]]:
        with self._mu:
            r = self._db.execute(sql, args).fetchone()
            return dict(r) if r else None

    # ---------------------------------------------------------------- sources
    @staticmethod
    def put_source(db: sqlite3.Connection, s: Dict[str, Any]) -> None:
        now = time.time()
        db.execute("INSERT INTO sources VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(source_id) DO UPDATE SET content_sha=excluded.content_sha, bytes=excluded.bytes, meta=excluded.meta, updated=excluded.updated",
                   (s["source_id"], s["kind"], s["mode"], s["name"], s["month"], s["content_sha"], s["bytes"], json.dumps(s["meta"], sort_keys=True), now, now))

    def sources(self, ids: Optional[Iterable[str]] = None) -> List[Dict[str, Any]]:
        rows = self.all("SELECT * FROM sources ORDER BY source_id")
        if ids is not None:
            want = set(ids)
            rows = [r for r in rows if r["source_id"] in want]
        for r in rows:
            r["meta"] = json.loads(r["meta"])
        return rows

    def state(self, layer: str) -> Dict[str, Dict[str, Any]]:
        return {r["source_id"]: r for r in self.all("SELECT * FROM state WHERE layer=?", (layer,))}

    @staticmethod
    def put_state(db: sqlite3.Connection, source_id: str, layer: str, input_fp: str, version: str, run_id: str, rows: int) -> None:
        db.execute("INSERT OR REPLACE INTO state VALUES(?,?,?,?,?,?,?)", (source_id, layer, input_fp, version, run_id, rows, time.time()))

    # ---------------------------------------------------------------- runs
    def start_run(self, run_id: str, kind: str, config: Dict[str, Any], user: str, transform_version: str, schema_version: str) -> None:
        with self.tx() as db:
            db.execute("INSERT INTO runs(run_id,kind,status,started,transform_version,schema_version,config,user) VALUES(?,?,?,?,?,?,?,?)",
                       (run_id, kind, "RUNNING", time.time(), transform_version, schema_version, json.dumps(config, sort_keys=True), user))

    def add_counts(self, db: sqlite3.Connection, run_id: str, **n: int) -> None:
        db.execute(f"UPDATE runs SET {', '.join(f'{k}={k}+?' for k in n)} WHERE run_id=?", (*n.values(), run_id))          # the names are keyword arguments of this module's callers

    def run_error(self, run_id: str, source_id: Optional[str], layer: str, error: str) -> None:
        with self.tx() as db:
            db.execute("INSERT INTO run_errors VALUES(?,?,?,?,?)", (run_id, source_id, layer, error[:600], time.time()))
            db.execute("UPDATE runs SET sources_failed=sources_failed+1 WHERE run_id=?", (run_id,))

    def finish_run(self, run_id: str, status: str, error: Optional[str] = None, output: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        with self.tx() as db:
            db.execute("UPDATE runs SET status=?, error=?, finished=?, duration_s=?-started, output=? WHERE run_id=?",
                       (status, (error or "")[:600] or None, time.time(), time.time(), json.dumps(output) if output is not None else None, run_id))
            db.execute("""DELETE FROM runs WHERE run_id IN (SELECT run_id FROM runs WHERE finished IS NOT NULL ORDER BY started DESC LIMIT -1 OFFSET ?)
                          AND run_id NOT IN (SELECT run_id FROM files) AND run_id NOT IN (SELECT run_id FROM state) AND run_id NOT IN (SELECT run_id FROM datasets)""", (RUN_HISTORY,))
        return self.run(run_id) or {}

    def close_interrupted(self, running: Iterable[str] = ()) -> int:
        """Runs of a process that died. Called when this process holds the writer lock, so only its own live feed (`running`) can still be at work."""
        with self.tx() as db:
            keep = list(running)
            return db.execute("UPDATE runs SET status='INTERRUPTED', finished=?, error='the process ended before the run finished; committed sources are kept, the next run continues' "
                              f"WHERE status='RUNNING' AND run_id NOT IN ({','.join('?' * len(keep))})", (time.time(), *keep)).rowcount

    @staticmethod
    def _run(r: Dict[str, Any]) -> Dict[str, Any]:
        r["config"] = json.loads(r["config"])
        r["output"] = json.loads(r["output"]) if r["output"] else None
        return r

    def run(self, run_id: str) -> Optional[Dict[str, Any]]:
        r = self.one("SELECT * FROM runs WHERE run_id=?", (run_id,))
        if r is None:
            return None
        return {**self._run(r), "errors": self.all("SELECT source_id, layer, error, at FROM run_errors WHERE run_id=? ORDER BY at LIMIT 200", (run_id,))}

    def runs(self, limit: int = 50) -> List[Dict[str, Any]]:
        return [self._run(r) for r in self.all("SELECT * FROM runs ORDER BY started DESC LIMIT ?", (limit,))]
