"""Parquet files of the analytical tables. Files are immutable: a change writes new files and swaps the list in the catalogue in one transaction.

Files are partitioned by table, operating mode and month of the source, so Physical and Simulation rows are never in one file. One file holds many sources. A reprocessed source is
replaced by rewriting only the files that contain it. Reads and writes go through record batches, so memory does not grow with the table.
"""
from __future__ import annotations

import hashlib
import logging
import os
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Sequence, Set, Tuple

from torqva import write_guard
from torqva.warehouse import schema as S
from torqva.warehouse.catalog import Catalog

ROW_GROUP = 65_536
FILE_ROWS = 1_000_000                            # a file is closed at this size
SMALL_ROWS = 100_000                             # below this a file counts as small
COMPACT_AFTER = 8                                # small files of one partition that trigger a compaction
KEEP_REMOVED_S = 600.0                           # a query that started before a swap may still read the replaced files

Partition = Tuple[str, str]                      # mode, month
log = logging.getLogger(__name__)


class DamagedFile(RuntimeError):
    """A stored file is missing or is not what was written."""


def file_sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for b in iter(lambda: fh.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


@dataclass
class NewFile:
    file_id: str
    table: str
    path: str
    rows: int = 0
    bytes: int = 0
    sha256: str = ""
    sources: Dict[str, int] = field(default_factory=dict)


class Store:
    def __init__(self, root: Path, catalog: Catalog):
        self.root, self.catalog = Path(root), catalog

    @staticmethod
    def check_writable(path: Path) -> None:
        """PyArrow and DuckDB open files below the Python level, where the write guard of the test runs cannot see them. Every write of this package asks it first."""
        if write_guard.is_protected(path):
            raise PermissionError(f"write to real data refused (warehouse): {path}")

    # ---------------------------------------------------------------- write
    @contextmanager
    def writer(self, table: str, part: Partition) -> Iterator["TableWriter"]:
        w = TableWriter(self, table, part)
        try:
            yield w
            w.close()
        except BaseException:
            w.abort()
            raise

    def live(self, table: str, sources: Optional[Set[str]] = None) -> List[Dict[str, Any]]:
        if sources is None:
            return self.catalog.all("SELECT * FROM files WHERE tbl=? AND removed IS NULL ORDER BY path", (table,))
        rows = self.catalog.all("SELECT f.*, s.source_id AS sid FROM files f JOIN file_sources s USING(file_id) WHERE f.tbl=? AND f.removed IS NULL ORDER BY f.path", (table,))
        out: Dict[str, Dict[str, Any]] = {}
        for r in rows:
            if r.pop("sid") in sources:
                out[r["file_id"]] = r
        return list(out.values())

    def paths(self, table: str, sources: Optional[Set[str]] = None) -> List[str]:
        return [(self.root / r["path"]).as_posix() for r in self.live(table, sources)]

    def problem(self, f: Dict[str, Any]) -> Optional[str]:
        """What is wrong with one file of the catalogue, or None."""
        p = self.root / f["path"]
        if not p.is_file():
            return f"{f['path']}: missing"
        return None if file_sha(p) == f["sha256"] else f"{f['path']}: content differs from its recorded checksum"

    def intact(self, tables: Iterable[str], sources: Set[str]) -> None:
        """Raise when a file that these sources need is damaged. Every step that writes new files from stored ones asks first: a copy of damaged rows would get a
        new, valid checksum, and nothing could find the damage any more."""
        for t in tables:
            for f in self.live(t, sources):
                self._refuse_damaged(f)

    def _refuse_damaged(self, f: Dict[str, Any]) -> None:
        bad = self.problem(f)
        if bad:
            raise DamagedFile(f"{bad}; nothing was built from it (see docs/deployment/BACKUP_AND_RECOVERY.md)")

    def commit(self, new: Sequence[NewFile], removed: Iterable[str], run_id: str, also: Optional[Callable[[Any], None]] = None) -> None:
        """Swap files. `also` runs in the same transaction (state, counts, quality)."""
        now = time.time()
        with self.catalog.tx() as db:
            for f in new:
                db.execute("INSERT INTO files VALUES(?,?,?,?,?,?,?,?,NULL)", (f.file_id, f.table, f.path, f.rows, f.bytes, f.sha256, run_id, now))
                db.executemany("INSERT INTO file_sources VALUES(?,?,?)", [(f.file_id, s, n) for s, n in f.sources.items()])
            db.executemany("UPDATE files SET removed=? WHERE file_id=?", [(now, i) for i in removed])
            if also is not None:
                also(db)

    def survivors(self, table: str, replaced: Set[str]) -> Tuple[List[NewFile], List[str]]:
        """The rows of other sources in the files that hold a replaced source, copied to new files; and the ids of the files that go."""
        import pyarrow.compute as pc
        import pyarrow.dataset as pads
        new: List[NewFile] = []
        gone: List[str] = []
        for f in self.live(table, replaced):
            gone.append(f["file_id"])
            others = self.catalog.all("SELECT source_id FROM file_sources WHERE file_id=?", (f["file_id"],))
            if {o["source_id"] for o in others} <= replaced:
                continue
            self._refuse_damaged(f)
            with self.writer(table, self._partition(f["path"])) as w:
                ds = pads.dataset(str(self.root / f["path"]), format="parquet")
                for b in ds.to_batches(filter=~pc.field("source_id").isin(sorted(replaced)), batch_size=ROW_GROUP, use_threads=False):
                    w.write(b)
            new += w.files
        return new, gone

    # ---------------------------------------------------------------- maintenance
    @staticmethod
    def _partition(path: str) -> Partition:
        p = Path(path).parts
        return p[-3].split("=", 1)[1], p[-2].split("=", 1)[1]

    def compact(self, run_id: str, *, force: bool = False, cancelled: Callable[[], bool] = lambda: False) -> Dict[str, int]:
        """Merge the small files of a partition into one, oldest first. Row content and order within a source do not change."""
        import pyarrow.parquet as pq
        done = {"files_before": 0, "files_after": 0, "rows": 0}
        groups: Dict[Tuple[str, Partition, str], List[Dict[str, Any]]] = {}
        for f in self.catalog.all("SELECT * FROM files WHERE removed IS NULL AND rows < ? ORDER BY created", (SMALL_ROWS,)):
            try:
                schema = pq.read_schema(self.root / f["path"])
            except (OSError, ValueError) as e:                           # missing, or a damaged footer: the rest of the partition is still merged
                log.error("warehouse: not merged, %s: %s", f["path"], type(e).__name__)
                continue
            groups.setdefault((f["tbl"], self._partition(f["path"]), str(schema)), []).append(f)      # raw tables have one schema per source header
        for (table, part, _), files in sorted(groups.items()):
            if len(files) < (2 if force else COMPACT_AFTER) or cancelled():
                continue
            damaged = [b for b in map(self.problem, files) if b]
            if damaged:
                log.error("warehouse: not merged, %s", "; ".join(damaged))      # left as they are, so that verify() still names them
                continue
            with self.writer(table, part) as w:
                for f in files:
                    for b in pq.ParquetFile(self.root / f["path"]).iter_batches(ROW_GROUP):
                        w.write(b)
            self.commit(w.files, [f["file_id"] for f in files], run_id)
            done["files_before"] += len(files)
            done["files_after"] += len(w.files)
            done["rows"] += sum(f["rows"] for f in files)
        return done

    def vacuum(self, *, keep_s: float = KEEP_REMOVED_S) -> Dict[str, int]:
        """Delete replaced files after a grace time, and files that no commit ever listed (a process that died). Only below this warehouse's own table folders."""
        n = {"replaced": 0, "orphaned": 0, "bytes": 0}
        old = time.time() - keep_s
        known = {r["path"]: r for r in self.catalog.all("SELECT * FROM files")}
        for layer in ("bronze", "silver", "gold"):
            for p in (self.root / layer).rglob("*.parquet") if (self.root / layer).is_dir() else ():
                r = known.get(p.relative_to(self.root).as_posix())
                if (r is None and p.stat().st_mtime < old) or (r is not None and r["removed"] is not None and r["removed"] < old):
                    self.check_writable(p)
                    size = p.stat().st_size
                    try:
                        p.unlink()
                    except OSError:                                    # still open in a query (Windows): the next vacuum takes it
                        continue
                    n["orphaned" if r is None else "replaced"] += 1
                    n["bytes"] += size
                    if r is not None:
                        with self.catalog.tx() as db:
                            db.execute("DELETE FROM files WHERE file_id=?", (r["file_id"],))
        return n

    def verify(self) -> List[str]:
        """Every live file against its recorded checksum."""
        return [b for b in map(self.problem, self.catalog.all("SELECT * FROM files WHERE removed IS NULL")) if b]


class TableWriter:
    """Writes record batches of one table and partition; rolls to a new file at FILE_ROWS."""

    def __init__(self, store: Store, table: str, part: Partition):
        self._store, self._table, self._part = store, table, part
        self.files: List[NewFile] = []
        self._pq: Any = None
        self._cur: Optional[NewFile] = None

    def write(self, batch: Any) -> None:
        import pyarrow as pa
        import pyarrow.compute as pc
        import pyarrow.parquet as pq
        if batch.num_rows == 0:
            return
        if not self._table.startswith("bronze."):
            batch = type(batch).from_arrays(batch.columns, schema=S.annotate(batch.schema))
        if self._pq is not None and self._cur.rows >= FILE_ROWS:
            self._finish()
        if self._pq is None:
            fid = uuid.uuid4().hex
            rel = f"{self._table.replace('.', '/')}/mode={self._part[0]}/month={self._part[1]}/{fid}.parquet"
            path = self._store.root / rel
            self._store.check_writable(path)
            path.parent.mkdir(parents=True, exist_ok=True)
            self._cur = NewFile(fid, self._table, rel)
            self._pq = pq.ParquetWriter(path, batch.schema, compression="zstd")
        t = pa.Table.from_batches([batch]) if isinstance(batch, pa.RecordBatch) else batch
        self._pq.write_table(t, row_group_size=ROW_GROUP)
        self._cur.rows += t.num_rows
        for v in pc.value_counts(t.column("source_id")).to_pylist():
            self._cur.sources[v["values"]] = self._cur.sources.get(v["values"], 0) + v["counts"]

    def _finish(self) -> None:
        if self._pq is None:
            return
        self._pq.close()
        p = self._store.root / self._cur.path
        self._cur.bytes, self._cur.sha256 = p.stat().st_size, file_sha(p)
        self.files.append(self._cur)
        self._pq = self._cur = None

    close = _finish

    def abort(self) -> None:
        cur = self._cur
        try:
            if self._pq is not None:
                self._pq.close()
        finally:
            for f in [*self.files, *([cur] if cur else [])]:
                try:
                    os.unlink(self._store.root / f.path)
                except OSError:
                    pass
            self.files, self._pq, self._cur = [], None, None
