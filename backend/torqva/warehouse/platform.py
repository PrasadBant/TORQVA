"""The data platform as the API and the command line use it. Nothing is read, created or processed until someone asks: opening the application costs nothing and changes nothing."""
from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from torqva.warehouse import schema as S
from torqva.warehouse import sources as src
from torqva.warehouse import transforms as T
from torqva.warehouse.analytics import EXAMPLES, Analytics
from torqva.warehouse.catalog import WriterBusy
from torqva.warehouse.datasets import Builder
from torqva.warehouse.live import LiveFeed
from torqva.warehouse.pipeline import LAYERS, RAW_VERSION, Pipeline

log = logging.getLogger(__name__)

LIVE_POLL_S = 2.0
SCAN_CACHE_S = 15.0


class Warehouse:
    def __init__(self, root: Path, *, recordings: Callable[[], Sequence[Path]] = tuple, sim_datasets: Callable[[], Optional[Path]] = lambda: None,
                 evaluations: Callable[[], Optional[Path]] = lambda: None, active: Callable[[], Optional[Path]] = lambda: None):
        self.root = Path(root)
        self._recordings, self._sim, self._evals, self._active = recordings, sim_datasets, evaluations, active
        self._mu = threading.Lock()
        self._pipe: Optional[Pipeline] = None
        self._scan: Tuple[float, Dict[str, int]] = (0.0, {})
        self._live_thread: Optional[threading.Thread] = None
        self._live_stop = threading.Event()
        self._feed: Optional[LiveFeed] = None
        self._live_error: Optional[str] = None
        self._analytics: Optional[Analytics] = None

    # ================================================================ open and close
    @property
    def exists(self) -> bool:
        return self._pipe is not None or (self.root / "catalog.db").is_file()

    @property
    def pipe(self) -> Pipeline:
        with self._mu:
            if self._pipe is None:
                self._pipe = Pipeline(self.root)
            return self._pipe

    def close(self) -> None:
        self.live(False)
        with self._mu:
            if self._analytics is not None:
                self._analytics.close()                              # ends the idle query processes
                self._analytics = None
            if self._pipe is not None:
                self._pipe.close()
                self._pipe = None

    # ================================================================ what there is to ingest
    def _candidates(self) -> Tuple[Dict[str, Tuple[str, Any]], List[Tuple[str, str]]]:
        """source id -> (kind, folder or run). A folder that is being recorded right now is left to the live feed."""
        out: Dict[str, Tuple[str, Any]] = {}
        failed: List[Tuple[str, str]] = []
        active = self._active()
        busy = active.resolve() if active else None
        for base in self._recordings():
            for d in sorted(Path(base).iterdir()) if Path(base).is_dir() else ():
                if not (d / "readings.csv").is_file() or d.resolve() == busy:
                    continue
                if f"rec:{d.name}" in out:
                    failed.append((f"rec:{d.name}", f"a second recording with the same name in {Path(base).name} is not ingested"))
                else:
                    out[f"rec:{d.name}"] = (src.RECORDING, d)
        sim = self._sim()
        if sim and Path(sim).is_dir():
            from torqva.simulation.datasets import is_guarded
            for d in sorted(Path(sim).iterdir()):
                if d.name.startswith("simds_") and (d / "manifest.json").is_file() and not is_guarded(d):
                    out[f"sim:{d.name}"] = (src.SYNTHETIC, d)
        path = self._evals()
        for r in src.evaluation_runs(path):
            out[f"eval:{r['id']}"] = (src.EVALUATION, (r, path))
        return out, failed

    @staticmethod
    def _stat(kind: str, ref: Any) -> Optional[str]:
        names = ("readings.csv", "events.csv", "edge.csv", "session.json") if kind == src.RECORDING else ("telemetry.csv", "labels.csv", "features_ext.csv", "manifest.json")
        try:
            files = [ref / n for n in names if (ref / n).is_file()]
            if kind == src.SYNTHETIC:                                     # the manifest names further files
                files = [ref / n for n in json.loads((ref / "manifest.json").read_text(encoding="utf-8"))["files"]] + [ref / "manifest.json"]
            return src.stat_key(files, src.audit_rules() if kind == src.RECORDING else "")
        except (OSError, ValueError, KeyError):
            return None

    def discover(self, only: Optional[Iterable[str]] = None) -> Tuple[List[src.Source], Set[str], List[Tuple[str, str]]]:
        """Sources to read, ids of unchanged sources, and what cannot be ingested. Contents are read only where size or modification time moved."""
        cand, failed = self._candidates()
        if only is not None:
            want = set(only)
            failed = [f for f in failed if f[0] in want] + [(i, "there is no such source") for i in sorted(want - set(cand))]
            cand = {k: v for k, v in cand.items() if k in want}
        known = {s["source_id"]: s for s in self.pipe.catalog.sources()} if self.exists else {}
        found, same = [], set()
        for sid, (kind, ref) in cand.items():
            try:
                old = known.get(sid)
                if kind == src.EVALUATION:
                    s = src.evaluation(*ref)
                    if old and old["content_sha"] == s.content_sha:
                        same.add(sid)
                    else:
                        found.append(s)
                elif old and old["meta"].get("stat") and old["meta"]["stat"] == self._stat(kind, ref):
                    same.add(sid)
                else:
                    found.append(src.recording(ref) if kind == src.RECORDING else src.synthetic(ref))
            except Exception as e:                                       # one unreadable source never stops the others
                failed.append((sid, f"{type(e).__name__}: {e}"))
        return found, same, failed

    def backlog(self) -> Dict[str, int]:
        """How many sources wait, from sizes and times only. Cached, because it looks at every folder."""
        at, v = self._scan
        if v and time.monotonic() - at < SCAN_CACHE_S:
            return v
        cand, failed = self._candidates()
        known = {s["source_id"]: s for s in self.pipe.catalog.sources()} if self.exists else {}
        silver = self.pipe.catalog.state("silver") if self.exists else {}
        new = sum(1 for k in cand if k not in known)
        changed = sum(1 for k, (kind, ref) in cand.items() if k in known and kind != src.EVALUATION and known[k]["meta"].get("stat") != self._stat(kind, ref))
        stale = sum(1 for k in cand if k in known and (silver.get(k) or {}).get("version") != T.SILVER_VERSION)
        v = {"available": len(cand), "new": new, "changed": changed, "outdated_version": stale, "gone": sum(1 for k in known if k not in cand and not self._is_live(k)), "conflicts": len(failed)}
        self._scan = (time.monotonic(), v)
        return v

    def _is_live(self, sid: str) -> bool:
        a = self._active()
        return bool(a) and sid == f"rec:{a.name}"

    # ================================================================ jobs
    def update(self, *, only: Optional[Iterable[str]] = None, reprocess: bool = False, user: str = "local", cancel: Any = None, progress: Optional[Callable[[float, str], None]] = None) -> Dict[str, Any]:
        """Ingest and process what is new. `reprocess` rebuilds the validated and analytical rows from the stored raw rows (a backfill)."""
        progress = progress or (lambda f, m="": None)
        progress(0.0, "looking for new data")
        found, same, failed = self.discover(only)
        r = self.pipe.run(found, unchanged=same, failed_sources=failed, kind="backfill" if reprocess else "update", user=user, layers=LAYERS, force=reprocess,
                          cancelled=(cancel.is_set if cancel is not None else lambda: False), progress=progress, config={"only": sorted(only) if only is not None else None})
        self._scan = (0.0, {})
        if r["status"] == "CANCELLED" and cancel is not None:
            r["cancelled"] = True
        return r

    def export(self, spec: Dict[str, Any], *, user: str = "local", cancel: Any = None, progress: Optional[Callable[[float, str], None]] = None) -> Dict[str, Any]:
        return Builder(self.pipe).build(spec, user=user, cancelled=(cancel.is_set if cancel is not None else lambda: False), progress=progress or (lambda f, m="": None))

    def forget(self, source_id: str, user: str) -> Dict[str, Any]:
        if not self.exists:
            raise KeyError(source_id)
        out = self.pipe.forget(source_id, user)
        self._scan = (0.0, {})
        return out

    # ================================================================ live
    def live(self, on: bool) -> Dict[str, Any]:
        """Follow the active recording. Off unless switched on; the switch lasts as long as the process."""
        t = self._live_thread
        if on and (t is None or not t.is_alive()):
            self._live_stop.clear()
            self._live_error = None
            self._live_thread = threading.Thread(target=self._live_loop, name="warehouse-live", daemon=True)
            self._live_thread.start()
        elif not on and t is not None:
            self._live_stop.set()
            t.join(timeout=30.0)
            self._live_thread = None
        return self.live_status()

    def _live_loop(self) -> None:
        from torqva.shared.interpreter import short_turns
        with short_turns():
            while not self._live_stop.wait(LIVE_POLL_S):
                try:
                    self.live_tick()
                    self._live_error = None
                except WriterBusy:                                       # another process works on this warehouse: the recording waits in its file
                    self._live_error = "waiting: another process is changing the warehouse"
                except Exception as e:
                    self._live_error = f"{type(e).__name__}: {e}"
                    log.warning("warehouse live feed: %s", self._live_error)
            self._end_feed()

    def live_tick(self) -> int:
        """One round: follow the active recording, or finish the one that just ended. Returns the rows taken."""
        active = self._active()
        if self._feed is not None and (active is None or active.resolve() != self._feed.dir.resolve()):
            self._end_feed()
        if active is None:
            return 0
        if self._feed is None:
            self._feed = LiveFeed(self.pipe, active)
        n = 0
        while not self._live_stop.is_set():
            got = self._feed.step()
            n += got
            if not got:
                break
        self._feed.refresh()
        return n

    def _end_feed(self) -> None:
        feed, self._feed = self._feed, None
        if feed is not None:
            feed.close()
            if not self._is_live(feed.source_id):
                self.update(only=[feed.source_id], user="live")

    def live_status(self) -> Dict[str, Any]:
        t, feed = self._live_thread, self._feed
        return {"on": bool(t and t.is_alive()), "poll_s": LIVE_POLL_S, "following": feed.status() if feed else None, "error": self._live_error}

    # ================================================================ read
    def overview(self) -> Dict[str, Any]:
        base = {"exists": self.exists, "versions": {"schema": S.SCHEMA_VERSION, "raw": RAW_VERSION, "validated": T.SILVER_VERSION, "analytical": T.GOLD_VERSION}, "backlog": self.backlog(), "live": self.live_status()}
        if not self.exists:
            return {**base, "sources": {}, "layers": [], "runs": [], "quality": {}, "last_success": None, "totals": {}}
        c = self.pipe.catalog
        layers = c.all("SELECT substr(tbl, 1, instr(tbl, '.') - 1) AS layer, count(*) AS files, sum(rows) AS rows, sum(bytes) AS bytes FROM files WHERE removed IS NULL GROUP BY 1")
        last = c.one("SELECT run_id, finished, duration_s, rows_in FROM runs WHERE status='SUCCEEDED' AND kind IN ('update','backfill') ORDER BY finished DESC LIMIT 1")
        work = c.one("SELECT rows_in, duration_s, finished FROM runs WHERE status='SUCCEEDED' AND kind='update' AND rows_in > 0 ORDER BY finished DESC LIMIT 1")
        results = [r["s"] for r in c.all("SELECT json_extract(result, '$.status') AS s FROM quality")]
        reasons: Dict[str, int] = {}
        for r in c.all("SELECT json_extract(result, '$.rejected_by_reason') AS r FROM quality"):
            for k, n in json.loads(r["r"] or "{}").items():
                reasons[k] = reasons.get(k, 0) + n
        n = c.one("SELECT count(*) AS runs, sum(status='FAILED') AS failed, sum(status='PARTIAL') AS partial, sum(status='INTERRUPTED') AS interrupted FROM runs")
        rows = c.one("SELECT sum(json_extract(result, '$.rows')) AS read, sum(json_extract(result, '$.accepted')) AS accepted, sum(json_extract(result, '$.duplicates')) AS duplicates, "
                     "sum(json_extract(result, '$.unusable_values')) AS unusable_values FROM quality")
        disk = sum(p.stat().st_size for p in self.root.rglob("*") if p.is_file())
        return {**base, "sources": {f"{r['kind']}/{r['mode']}": r["n"] for r in c.all("SELECT kind, mode, count(*) AS n FROM sources GROUP BY 1, 2")},
                "source_bytes": c.one("SELECT sum(bytes) AS b FROM sources")["b"], "excluded_sources": sum(1 for s in c.sources() if s["meta"].get("excluded")), "layers": layers, "disk_bytes": disk,
                "quality": {q: results.count(q) for q in ("PASS", "WARN", "FAIL")}, "totals": {**rows, "rejected": (rows["read"] or 0) - (rows["accepted"] or 0), "rejected_by_reason": reasons},
                "last_success": last, "last_rate_rows_s": round(work["rows_in"] / work["duration_s"]) if work and work["duration_s"] else None, "run_counts": {k: v or 0 for k, v in n.items()}, "runs": c.runs(10)}

    def sources(self) -> List[Dict[str, Any]]:
        if not self.exists:
            return []
        c = self.pipe.catalog
        q = {r["source_id"]: json.loads(r["result"]) for r in c.all("SELECT source_id, result FROM quality")}
        gold = c.state("gold")
        live = c.state("live")
        out = []
        for s in c.sources():
            m, r = s["meta"], q.get(s["source_id"])
            out.append({"source_id": s["source_id"], "kind": s["kind"], "mode": s["mode"], "bytes": s["bytes"], "updated": s["updated"], "started_at": m.get("started_at_unix"), "origin_class": m["origin_class"],
                        "origin_reason": m["origin_reason"], "qualification": m["qualification"], "excluded": bool(m["excluded"]), "live": s["source_id"] in live, "ready": s["source_id"] in gold,
                        "experiments": len(m.get("experiments") or []) or None, "quality": None if r is None else {k: r[k] for k in ("status", "score", "rows", "accepted", "rejected", "reasons")}})
        return out

    def quality(self, source_id: str) -> Dict[str, Any]:
        r = self.pipe.catalog.one("SELECT * FROM quality WHERE source_id=?", (source_id,)) if self.exists else None
        if r is None:
            raise KeyError(source_id)
        return {**json.loads(r["result"]), "source_id": source_id, "run_id": r["run_id"], "at": r["at"]}

    def schemas(self) -> Dict[str, Any]:
        """The signals, and every source header seen so far with how it maps to them."""
        out: Dict[str, Dict[str, Any]] = {}
        for s in self.pipe.catalog.sources() if self.exists else []:
            h = (s["meta"].get("headers") or {}).get("telemetry")
            if not h:
                continue
            try:
                m = S.resolve(h, s["meta"].get("units"))
                e = out.setdefault(m.fingerprint, {"fingerprint": m.fingerprint, "columns": len(h), "compatible": True, "signals": m.recorded, "absent": m.absent, "unmapped": list(m.unmapped),
                                                   "units_assumed": list(m.assumed_units), "sources": 0, "example": s["source_id"]})
            except S.SchemaError as x:
                e = out.setdefault(str(h), {"fingerprint": None, "columns": len(h), "compatible": False, "error": str(x), "sources": 0, "example": s["source_id"]})
            e["sources"] += 1
        return {"version": S.SCHEMA_VERSION, "signals": S.describe(), "headers": sorted(out.values(), key=lambda e: -e["sources"])}

    def lineage(self, source_id: str) -> Dict[str, Any]:
        """From the original files to everything made from them, as recorded. Nothing is reconstructed: a missing record is reported as missing."""
        c = self.pipe.catalog
        s = next(iter(c.sources([source_id])), None) if self.exists else None
        if s is None:
            raise KeyError(source_id)
        m = s["meta"]
        state = {r["layer"]: r for r in c.all("SELECT * FROM state WHERE source_id=?", (source_id,))}
        files = c.all("SELECT f.tbl, f.path, f.sha256, f.run_id, f.created, s.rows, f.rows AS file_rows FROM files f JOIN file_sources s USING(file_id) WHERE s.source_id=? AND f.removed IS NULL ORDER BY f.tbl, f.path", (source_id,))
        missing = [t for t, ok in (("the device or simulator that produced it is not recorded", m.get("provenance_recorded")), ("no reference checksum was taken when it was recorded", m.get("checksums_match") is not None),
                                   ("the files do not match the checksums taken at the end of the recording", m.get("checksums_match") is not False)) if not ok]
        steps = [{"step": "source", "id": source_id, "content_sha256": s["content_sha"], "files": m.get("file_sha256") or {}, "replaced": m.get("replaced") or []}]
        for layer, name in (("bronze", "raw"), ("silver", "validated"), ("gold", "analytical")):
            st = state.get(layer)
            steps.append({"step": name, "layer": layer, "version": st["version"] if st else None, "input": st["input_fp"] if st else None, "run_id": st["run_id"] if st else None, "at": st["at"] if st else None,
                          "files": [f for f in files if f["tbl"].startswith(layer + ".")]})
        used = [{"name": d["name"], "version": d["version"], "kind": d["kind"], "content_hash": d["content_hash"], "run_id": d["run_id"], "current": any(
            i["source_id"] == source_id and i["content_sha256"] == s["content_sha"] for i in d["inputs"])} for d in Builder(self.pipe).versions() if any(i["source_id"] == source_id for i in d["inputs"])]
        return {"source_id": source_id, "mode": s["mode"], "origin_class": m["origin_class"], "origin_reason": m["origin_reason"], "steps": steps, "datasets": used, "not_available": missing,
                "runs": [r for r in (c.run(i) for i in dict.fromkeys(x["run_id"] for x in state.values())) if r]}

    @property
    def analytics(self) -> Analytics:
        with_pipe = self.pipe
        if self._analytics is None or self._analytics.pipe is not with_pipe:
            if self._analytics is not None:
                self._analytics.close()
            self._analytics = Analytics(with_pipe)                       # kept, so the limit on parallel queries counts all of them
        return self._analytics

    def tables(self) -> Dict[str, Any]:
        return {"tables": self.analytics.tables() if self.exists else [], "examples": EXAMPLES}
