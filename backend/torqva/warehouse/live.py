"""The live recording as a stream into the raw table.

The recorder's file is the buffer: this feed only reads it, at its own pace, so a slow disk or a stopped feed can delay analysis but never a recording, telemetry or a command. Each step
reads at most LIVE_CHUNK bytes of complete lines and commits them together with the file position, so a restart continues without a gap or a repeat. What the user sees is processed by the
same validation as a batch, over the whole recording so far, and marked PROVISIONAL. When the recording is closed it is ingested once more from the closed file with its checksum, which
replaces the provisional rows: the final result does not depend on how the stream was cut.
"""
from __future__ import annotations

import json
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from torqva.warehouse import schema as S
from torqva.warehouse import sources as src
from torqva.warehouse import transforms as T
from torqva.warehouse.pipeline import LIVE_CHUNK, RAW_VERSION, Pipeline, rejected_batch

REFRESH_S = 30.0                                  # validated and analytical rows of a live recording are at most about this old
REFRESH_SHARE = 20.0                              # and take at most 1/20 of the time, however long the recording gets


class LiveFeed:
    """Follows one recording folder. Not thread-safe; one owner calls `step`."""

    def __init__(self, pipe: Pipeline, folder: Path):
        self.pipe, self.dir = pipe, Path(folder)
        self.source_id = f"rec:{self.dir.name}"
        self.path = self.dir / "readings.csv"
        self.rows = self.chunks = 0
        self.last_commit: Optional[float] = None
        self._refreshed, self._cost = 0.0, 0.0
        self._reader: Optional[src.RawReader] = None
        st = pipe.catalog.state("live").get(self.source_id)
        self.offset, self._next = (int(x) for x in st["input_fp"].split(":")) if st else (0, 0)
        self._raw_rows = st["rows"] if st else 0
        self._run = f"live-{datetime.now(timezone.utc):%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:6]}"
        self._started = False

    def _source(self, header: list) -> src.Source:
        meta = json.loads((self.dir / "session.json").read_text(encoding="utf-8"))
        mode = str(meta.get("mode") or "").upper()
        if mode not in ("PHYSICAL", "SIMULATION"):
            raise src.SourceError(f"{self.dir.name}: the operating mode is not recorded")
        prov = meta.get("provenance") if isinstance(meta.get("provenance"), dict) else {}
        # Whether a physical recording is usable is decided by the audit after it is closed; until then it is hidden from the default analysis.
        return src.Source(self.source_id, src.RECORDING, mode, self.dir.name, src._month(meta.get("started_at_unix"), self.dir.name), self.dir, {"telemetry": self.path}, content_sha="", bytes=self.offset, meta={
            "session_id": meta.get("session_id") or self.dir.name, "started_at_unix": meta.get("started_at_unix"), "device_id": prov.get("device_id"), "firmware": prov.get("firmware"),
            "origin_class": "SIMULATION" if mode == "SIMULATION" else "PHYSICAL_UNVERIFIED", "origin_reason": "still recording", "qualification": "PROVISIONAL", "excluded": mode == "PHYSICAL",
            "provenance_recorded": bool(prov), "finalized": False, "checksums_match": None, "headers": {"telemetry": header}})

    @property
    def lag_bytes(self) -> int:
        try:
            return max(0, self.path.stat().st_size - self.offset)
        except OSError:
            return 0

    def step(self) -> int:
        """Take what is new, at most one chunk. Returns the number of rows committed."""
        if not self.path.is_file() or not self.lag_bytes:
            return 0
        if self._reader is None:
            self._reader = src.RawReader(self.path)
            self._reader.next_row = self._next
        rd = self._reader
        if not rd.header:
            self._reader = None
            return 0
        S.resolve(rd.header)
        rd.rejected.clear()
        table, end = rd.tail(self.offset, LIVE_CHUNK)
        if end == self.offset or (table is None and not rd.rejected):
            return 0
        with self.pipe.catalog.writer():
            if not self._started:
                self.pipe.catalog.start_run(self._run, "live", {"source_id": self.source_id}, "live", f"{RAW_VERSION} {T.SILVER_VERSION} {T.GOLD_VERSION}", S.SCHEMA_VERSION)
                self._started = True
                self.pipe.live_runs.add(self._run)
            source = self._source(rd.header)
            part, files, n = (source.mode, source.month), [], 0
            fresh = self.offset == 0
            try:
                if table is not None:
                    with self.pipe.store.writer("bronze.telemetry", part) as w:
                        for b in table.to_batches():
                            w.write(self.pipe._tag(b, self.source_id, time.time()))
                            n += b.num_rows
                    files += w.files
                if rd.rejected:
                    with self.pipe.store.writer("bronze.rejected", part) as w:
                        w.write(rejected_batch([{"source_id": self.source_id, "part": "telemetry", "row_no": a, "cells_expected": e, "cells_found": f, "raw": t} for a, e, f, t in rd.rejected]))
                    files += w.files
                total = self._raw_rows + n + len(rd.rejected)

                def also(db: Any) -> None:
                    source.content_sha = f"live:{end}"
                    self.pipe.catalog.put_source(db, {**source.row(), "bytes": end})
                    self.pipe.catalog.put_state(db, self.source_id, "live", f"{end}:{rd.next_row}", RAW_VERSION, self._run, total)
                    self.pipe.catalog.put_state(db, self.source_id, "bronze", f"live:{end}", RAW_VERSION, self._run, total)
                    self.pipe.catalog.add_counts(db, self._run, rows_in=n + len(rd.rejected))
                if fresh:                                                 # rows of an earlier attempt without a position are replaced, not added to
                    self.pipe._swap(self._run, "bronze", files, {self.source_id}, ["bronze.telemetry", "bronze.rejected"], also)
                else:
                    self.pipe.store.commit(files, [], self._run, also)
            except BaseException:
                self.pipe._drop(files)
                self._reader = None                                       # the position in memory may be ahead of the committed one
                raise
        self.offset, self._next, self._raw_rows = end, rd.next_row, total
        self.rows += n
        self.chunks += 1
        self.last_commit = time.time()
        return n

    def refresh(self, *, force: bool = False) -> bool:
        """Bring the validated and analytical rows up to the raw ones, not more often than REFRESH_S."""
        now = time.monotonic()
        if self.chunks == 0 or (not force and now - self._refreshed < max(REFRESH_S, REFRESH_SHARE * self._cost)):
            return False
        with self.pipe.catalog.writer():
            with self.pipe.catalog.tx() as db:                            # the counts of a live run describe the recording so far, not the sum of its refreshes
                db.execute("UPDATE runs SET rows_out=0, rows_rejected=0, rows_duplicate=0 WHERE run_id=?", (self._run,))
            ids = {self.source_id}
            self.pipe._silver(self._run, ids, False, lambda: False, lambda f: None)
            self.pipe._gold(self._run, ids, False, lambda: False, lambda f: None)
            self.pipe.store.compact(self._run)
            self.pipe.store.vacuum()
        self._refreshed = time.monotonic()
        self._cost = self._refreshed - now
        return True

    def close(self) -> None:
        """The stream ended. The owner then ingests the closed file."""
        if self._started:
            self.pipe.catalog.finish_run(self._run, "SUCCEEDED", None, {"chunks": self.chunks, "rows": self.rows})
            self.pipe.live_runs.discard(self._run)
            self._started = False

    def status(self) -> Dict[str, Any]:
        return {"source_id": self.source_id, "rows": self._raw_rows, "chunks": self.chunks, "lag_bytes": self.lag_bytes, "last_commit": self.last_commit}
