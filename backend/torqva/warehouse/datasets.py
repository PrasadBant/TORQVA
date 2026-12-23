"""Versioned dataset exports: a folder with the data, the labels in a separate file, and a manifest that says exactly what it was made from.

A version is never changed. Building the same specification from the same input returns the existing version; anything else becomes the next version. The content hash covers the values in
a fixed order and nothing that differs between two builds (run ids, times, file bytes), so two machines can compare it.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Tuple

import numpy as np

from torqva.simulation.jobs import Cancelled
from torqva.warehouse import schema as S
from torqva.warehouse import transforms as T
from torqva.warehouse.pipeline import Pipeline, connect, scan
from torqva.warehouse.store import ROW_GROUP, Store, file_sha

MANIFEST_SCHEMA = "torqva.dataset/1"
KINDS = {"telemetry": "validated rows", "features": "model features through the feature contract", "sessions": "one summary row per recording or experiment"}
FORMATS = ("parquet", "csv")
NAME = re.compile(r"^[a-z][a-z0-9_-]{1,47}$")
SPLITS = ("train", "val", "test")
RATE_TOLERANCE = 0.1                             # the feature contract counts rows as seconds
_VOLATILE = ("run_id", "ingested_at")
KEYS = ("source_id", "experiment_id", "row_no", "elapsed_s", "split")


class DatasetError(ValueError):
    """The specification cannot be built; the text says why."""


# ------------------------------------------------------------------------------------------------ content hash
class ContentHash:
    """Column by column over all rows, independent of how the rows arrive in batches."""

    def __init__(self) -> None:
        self._h: Dict[str, Tuple[Any, Any]] = {}
        self.rows = 0

    def add(self, batch: Any) -> None:
        import pyarrow as pa
        import pyarrow.compute as pc
        self.rows += batch.num_rows
        for name, col in zip(batch.schema.names, batch.columns):
            if name in _VOLATILE:
                continue
            values, nulls = self._h.setdefault(name, (hashlib.sha256(str(col.type).encode()), hashlib.sha256()))
            nulls.update(np.asarray(pc.is_null(col).to_numpy(zero_copy_only=False), dtype=np.uint8).tobytes())
            if pa.types.is_floating(col.type):
                values.update((np.asarray(pc.fill_null(col, 0.0).to_numpy(zero_copy_only=False), dtype="<f8") + 0.0).tobytes())     # + 0.0: one zero, not two
            elif pa.types.is_boolean(col.type):
                values.update(np.asarray(pc.fill_null(col, False).to_numpy(zero_copy_only=False), dtype=np.uint8).tobytes())
            elif pa.types.is_integer(col.type):
                values.update(np.asarray(pc.fill_null(col, 0).to_numpy(zero_copy_only=False), dtype="<i8").tobytes())
            elif pa.types.is_timestamp(col.type):
                values.update(np.asarray(pc.fill_null(col.cast(pa.int64()), 0).to_numpy(zero_copy_only=False), dtype="<i8").tobytes())
            else:
                values.update("".join(json.dumps(v) + "\n" for v in col.to_pylist()).encode())

    def hexdigest(self) -> str:
        return hashlib.sha256(json.dumps([[n, v.hexdigest(), z.hexdigest()] for n, (v, z) in sorted(self._h.items())]).encode()).hexdigest()


# ------------------------------------------------------------------------------------------------ specification
def normalise(spec: Dict[str, Any]) -> Dict[str, Any]:
    known = {"name", "kind", "sources", "format", "split", "description"}
    extra = set(spec) - known
    if extra:
        raise DatasetError(f"unknown fields: {', '.join(sorted(extra))}")
    name, kind, fmt = str(spec.get("name") or ""), spec.get("kind", "telemetry"), spec.get("format", "parquet")
    if not NAME.match(name):
        raise DatasetError("the name must be 2 to 48 lower-case letters, digits, '-' or '_', and start with a letter")
    if kind not in KINDS:
        raise DatasetError(f"kind must be one of {', '.join(KINDS)}")
    if fmt not in FORMATS:
        raise DatasetError(f"format must be one of {', '.join(FORMATS)}")
    ids = spec.get("sources")
    if not isinstance(ids, (list, tuple)) or not ids or not all(isinstance(i, str) for i in ids):
        raise DatasetError("sources must be a list of source ids")
    sp = spec.get("split") or {"fractions": [0.6, 0.2, 0.2], "seed": 0}
    try:
        fr, seed = [float(x) for x in sp["fractions"]], int(sp.get("seed", 0))
    except (KeyError, TypeError, ValueError) as e:
        raise DatasetError("split needs fractions (train, val, test) and a seed") from e
    if len(fr) != 3 or min(fr) < 0 or abs(sum(fr) - 1.0) > 1e-9:
        raise DatasetError("split fractions are train, val, test and must add up to 1")
    return {"name": name, "kind": kind, "format": fmt, "sources": sorted(set(ids)), "split": {"fractions": fr, "seed": seed}, "description": str(spec.get("description") or "")[:500]}


def split_groups(groups: Sequence[str], fractions: Sequence[float], seed: int) -> Dict[str, List[str]]:
    """Whole experiments per split, in an order that depends only on the seed and the ids. Rows of one experiment are never in two splits."""
    order = sorted(groups, key=lambda g: hashlib.sha256(f"{seed}|{g}".encode()).hexdigest())
    n = len(order)
    a = round(n * fractions[0])
    b = min(n, a + round(n * fractions[1]))
    return {"train": sorted(order[:a]), "val": sorted(order[a:b]), "test": sorted(order[b:])}


def group_id(source_id: str, experiment_id: Optional[str]) -> str:
    return f"{source_id}/{experiment_id}" if experiment_id else source_id


# ------------------------------------------------------------------------------------------------ build
class Builder:
    def __init__(self, pipe: Pipeline):
        self.pipe, self.catalog, self.store = pipe, pipe.catalog, pipe.store
        self.dir = pipe.root / "datasets"

    def build(self, spec: Dict[str, Any], *, user: str = "local", cancelled: Callable[[], bool] = lambda: False, progress: Callable[[float, str], None] = lambda f, m: None) -> Dict[str, Any]:
        spec = normalise(spec)
        rows = self._check(spec)
        spec_hash = hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()
        with self.catalog.writer():
            run_id = f"{datetime.now(timezone.utc):%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:8]}"
            self.catalog.start_run(run_id, "dataset", spec, user, f"{T.SILVER_VERSION} {T.GOLD_VERSION}", S.SCHEMA_VERSION)
            tmp = self.dir / f".tmp_{run_id}"
            try:
                Store.check_writable(tmp)
                tmp.mkdir(parents=True)
                m = self._write(spec, rows, tmp, cancelled, progress)
                m.update(schema=MANIFEST_SCHEMA, name=spec["name"], kind=spec["kind"], spec=spec, spec_hash=spec_hash)
                same = next((v for v in self.versions(spec["name"]) if v["content_hash"] == m["content_hash"] and v["spec_hash"] == spec_hash), None)
                if same is not None:
                    shutil.rmtree(tmp)
                    self.catalog.finish_run(run_id, "SUCCEEDED", None, {"dataset": spec["name"], "version": same["version"], "reproduced": True})
                    return {**same, "reproduced": True}
                m["version"] = 1 + max([v["version"] for v in self.versions(spec["name"])], default=0)
                m["created_at"], m["run_id"] = time.time(), run_id
                (tmp / "manifest.json").write_text(json.dumps(m, indent=1, sort_keys=True), encoding="utf-8")
                final = self.dir / spec["name"] / f"v{m['version']}"
                if final.exists():                                       # a crash between the rename and the commit below: not listed, so not a version
                    shutil.rmtree(final)
                final.parent.mkdir(parents=True, exist_ok=True)
                tmp.rename(final)
                with self.catalog.tx() as db:
                    db.execute("INSERT INTO datasets VALUES(?,?,?,?,?,?)", (spec["name"], m["version"], m["content_hash"], run_id, m["created_at"], json.dumps(m, sort_keys=True)))
                    self.catalog.add_counts(db, run_id, rows_out=m["records"], sources_done=len(rows))
                self.catalog.finish_run(run_id, "SUCCEEDED", None, {"dataset": spec["name"], "version": m["version"], "reproduced": False})
                return {**m, "reproduced": False}
            except BaseException as e:
                shutil.rmtree(tmp, ignore_errors=True)
                self.catalog.finish_run(run_id, "CANCELLED" if isinstance(e, Cancelled) else "FAILED", f"{type(e).__name__}: {e}")
                raise

    def _check(self, spec: Dict[str, Any]) -> List[Dict[str, Any]]:
        rows = self.catalog.sources(spec["sources"])
        missing = set(spec["sources"]) - {r["source_id"] for r in rows}
        if missing:
            raise DatasetError(f"not in the warehouse: {', '.join(sorted(missing)[:5])}")
        modes = {r["mode"] for r in rows}
        if len(modes) > 1 or "MIXED" in modes:
            raise DatasetError("a dataset holds recordings or experiments of one mode; Physical and Simulation are never mixed")
        out = [r["source_id"] for r in rows if r["meta"].get("excluded")]
        if out:
            raise DatasetError(f"excluded by the recording audit (contaminated, a development run or of unknown origin): {', '.join(out[:5])}")
        silver, gold = self.catalog.state("silver"), self.catalog.state("gold")
        behind = [r["source_id"] for r in rows if (silver.get(r["source_id"]) or {}).get("version") != T.SILVER_VERSION or (gold.get(r["source_id"]) or {}).get("version") != T.GOLD_VERSION
                  or r["source_id"] in self.catalog.state("live")]
        if behind:
            raise DatasetError(f"not fully processed yet, run the pipeline first: {', '.join(behind[:5])}")
        return rows

    # ---------------------------------------------------------------- data
    def _write(self, spec: Dict[str, Any], sources: List[Dict[str, Any]], out: Path, cancelled: Callable[[], bool], progress: Callable[[float, str], None]) -> Dict[str, Any]:
        import pyarrow as pa
        ids = {s["source_id"] for s in sources}
        where = "WHERE source_id IN (" + ", ".join(T.lit(i) for i in sorted(ids)) + ")"
        con = connect(self.pipe.root, self.store)
        try:
            table = "gold.session_summary" if spec["kind"] == "sessions" else "silver.telemetry"
            self.store.intact([table, "silver.labels", *(["bronze.features_ext"] if spec["kind"] == "features" else [])], ids)
            paths = self.store.paths(table, ids)
            if not paths:
                raise DatasetError("the chosen sources have no usable rows")
            con.execute(f"CREATE TEMP VIEW data AS SELECT * FROM {scan(paths)} {where}")
            groups = [group_id(a, b) for a, b in con.execute("SELECT DISTINCT source_id, experiment_id FROM data ORDER BY ALL").fetchall()]
            splits, origin = self._splits(spec, sources, groups)
            con.register("split_of", pa.table({"gid": pa.array([g for v in splits.values() for g in v], pa.string()), "split": pa.array([k for k, v in splits.items() for _ in v], pa.string())}))
            gid = "source_id || coalesce('/' || experiment_id, '')"
            progress(0.1, "write")
            if spec["kind"] == "features":
                batches, extra = self._features(con, ids, where, cancelled)
            else:
                order = "source_id, experiment_id" + ("" if spec["kind"] == "sessions" else ", elapsed_s, row_no")
                batches = con.execute(f"SELECT d.* EXCLUDE (run_id{'' if spec['kind'] == 'sessions' else ', ingested_at'}), s.split FROM data d JOIN split_of s ON s.gid = {gid} ORDER BY {order}").to_arrow_reader(ROW_GROUP)
                extra = {}
            h, files = ContentHash(), {}
            files["data"] = self._file(out, "data", spec["format"], batches, h, cancelled)
            progress(0.8, "labels")
            label_hash = None
            labels = self.store.paths("silver.labels", ids)
            if labels and spec["kind"] != "sessions":
                lh = ContentHash()
                files["labels"] = self._file(out, "labels", spec["format"], con.execute(
                    f"SELECT * EXCLUDE (run_id) FROM {scan(labels)} {where} ORDER BY source_id, row_no").to_arrow_reader(ROW_GROUP), lh, cancelled)
                label_hash = lh.hexdigest()
        finally:
            con.close()
        if h.rows == 0:
            raise DatasetError("the chosen sources have no usable rows")
        quality = {r["source_id"]: json.loads(r["result"]) for r in self.catalog.all("SELECT source_id, result FROM quality") if r["source_id"] in ids}
        return {"mode": sources[0]["mode"], "records": h.rows, "content_hash": hashlib.sha256(f"{h.hexdigest()}|{label_hash}".encode()).hexdigest(), "files": files,
                "schema_version": S.SCHEMA_VERSION, "transform_versions": {"silver": T.SILVER_VERSION, "gold": T.GOLD_VERSION}, "units": {s.name: s.unit for s in S.SIGNALS},
                "key_columns": list(KEYS), "splits": splits, "split_origin": origin,
                "labels": "separate file; the data file holds no ground truth" if label_hash else "none", **extra,
                "quality": {"status": {q: sum(1 for x in quality.values() if x["status"] == q) for q in ("PASS", "WARN", "FAIL")}, "lowest_score": min((q["score"] for q in quality.values()), default=None)},
                "inputs": [{"source_id": s["source_id"], "kind": s["kind"], "content_sha256": s["content_sha"], "origin_class": s["meta"]["origin_class"], "qualification": s["meta"]["qualification"],
                            "seed": s["meta"].get("seed"), "engine": s["meta"].get("engine"), "quality_status": (quality.get(s["source_id"]) or {}).get("status")} for s in sources]}

    def _splits(self, spec: Dict[str, Any], sources: List[Dict[str, Any]], groups: List[str]) -> Tuple[Dict[str, List[str]], str]:
        from torqva.simulation.datasets import assert_disjoint_splits
        given = {group_id(s["source_id"], e): name for s in sources for name, ids in (s["meta"].get("splits") or {}).items() for e in ids}
        if given and all(g in given for g in groups):                    # a synthetic dataset has its own experiment-level splits: kept, so nothing moves from test to train
            splits: Dict[str, List[str]] = {n: [] for n in SPLITS}
            for g in groups:
                splits.setdefault(given[g], []).append(g)
            origin = "the splits of the synthetic dataset"
        elif given:
            raise DatasetError("some experiments have a split of their own and some do not; build separate datasets")
        else:
            splits, origin = split_groups(groups, spec["split"]["fractions"], spec["split"]["seed"]), "whole recordings, by seeded hash"
        assert_disjoint_splits(splits)
        return splits, origin

    def _features(self, con: Any, ids: Any, where: str, cancelled: Callable[[], bool]) -> Tuple[Iterator[Any], Dict[str, Any]]:
        from torqva.simulation import feature_contract as fc
        slow = con.execute("""SELECT source_id FROM (SELECT source_id, median(dt) AS m FROM (SELECT source_id, elapsed_s - lag(elapsed_s) OVER (PARTITION BY source_id, experiment_id ORDER BY elapsed_s, row_no) AS dt
                           FROM data) GROUP BY source_id) WHERE m IS NULL OR abs(m - 1) > ? ORDER BY source_id""", [RATE_TOLERANCE]).fetchall()
        if slow:
            raise DatasetError(f"the feature contract is defined for one row per second; these sources have another rate and are not resampled: {', '.join(r[0] for r in slow[:5])}")
        extras = self.store.paths("bronze.features_ext", ids)
        if extras:
            con.execute(f"CREATE TEMP VIEW ext AS SELECT * FROM {scan(extras)} {where}")
        return self._feature_batches(con, bool(extras), cancelled), {
            "features": {"contract": fc.FEATURE_SCHEMA_VERSION, "contract_hash": fc.contract_hash(), "names": list(fc.DERIVED_NAMES), "extras_present": bool(extras),
                         "driven": "as recorded by the synthetic dataset; for a recording: set point or duty above zero"}}

    def _feature_batches(self, con: Any, extras: bool, cancelled: Callable[[], bool]) -> Iterator[Any]:
        import pyarrow as pa
        from torqva.simulation import feature_contract as fc
        col = {"t": "elapsed_s", "rpm": "rpm", "setpoint": "setpoint_rpm", "duty": "duty_pct", "voltage": "voltage_v", "current": "current_a", "power": "power_w", "housing": "housing_c",
               "ambient": "ambient_c", "vib_rms": "vib_rms_g", "v1x": "vib_1x_g", "v2x": "vib_2x_g", "v3x": "vib_3x_g", "vhf": "vib_hf_g", "vib_crest": "vib_crest",
               "vib_dom_freq": "vib_dom_hz", "sound_dbfs": "sound_dbfs"}
        sel = ", ".join(f"{v} AS {k}" for k, v in col.items())
        for gid, split, sid, exp in con.execute("SELECT DISTINCT s.gid, s.split, d.source_id, d.experiment_id FROM data d JOIN split_of s ON s.gid = d.source_id || coalesce('/' || d.experiment_id, '') ORDER BY 3, 4").fetchall():
            if cancelled():
                raise Cancelled()
            t = con.execute(f"""SELECT row_no, {sel}, coalesce(window_valid, true) AS valid, coalesce(driven, setpoint_rpm > 0 OR duty_pct > 0, false) AS driven, sound_dbfs IS NOT NULL AS sound_valid
                                FROM data WHERE source_id = ? AND experiment_id IS NOT DISTINCT FROM ? ORDER BY elapsed_s, row_no""", [sid, exp]).to_arrow_table()
            ext = None
            if extras:
                ext = [{k: (float(v) if v not in ("", None) else None) for k, v in r.items() if k not in ("source_id", "row_no", "ingested_at", "experiment_id")}
                       for r in con.execute("SELECT * FROM ext WHERE source_id = ? AND experiment_id IS NOT DISTINCT FROM ? ORDER BY row_no", [sid, exp]).to_arrow_table().to_pylist()]
            X, valid = fc.compute_features(t.to_pylist(), ext)
            n = len(valid)
            yield pa.RecordBatch.from_arrays([pa.array([sid] * n), pa.array([exp] * n, pa.string()), t.column("row_no").combine_chunks(), t.column("t").combine_chunks(), pa.array([split] * n), pa.array(valid),
                                              *(pa.array(X[:, i], pa.float64(), from_pandas=True) for i in range(X.shape[1]))],
                                             names=["source_id", "experiment_id", "row_no", "elapsed_s", "split", "window_valid", *(f"f_{x}" for x in fc.DERIVED_NAMES)])

    @staticmethod
    def _file(out: Path, stem: str, fmt: str, batches: Any, h: ContentHash, cancelled: Callable[[], bool]) -> Dict[str, Any]:
        import pyarrow as pa
        import pyarrow.csv as pc
        import pyarrow.parquet as pq
        path = out / f"{stem}.{fmt}"
        Store.check_writable(path)
        w: Any = None
        try:
            for b in batches:
                if cancelled():
                    raise Cancelled()
                h.add(b)
                b = pa.RecordBatch.from_arrays(b.columns, schema=S.annotate(b.schema))
                if fmt == "csv":                                         # CSV has no lists: flags become text
                    b = pa.RecordBatch.from_arrays([pa.array([";".join(v) for v in c.to_pylist()]) if pa.types.is_list(c.type) else c for c in b.columns], names=b.schema.names)
                if w is None:
                    w = pq.ParquetWriter(path, b.schema, compression="zstd") if fmt == "parquet" else pc.CSVWriter(path, b.schema)
                w.write_batch(b)
        finally:
            if w is not None:
                w.close()
        if w is None:
            raise DatasetError(f"no rows for {stem}")
        return {"name": path.name, "rows": h.rows, "bytes": path.stat().st_size, "sha256": file_sha(path)}

    # ---------------------------------------------------------------- read
    def versions(self, name: Optional[str] = None) -> List[Dict[str, Any]]:
        q = "SELECT manifest FROM datasets" + (" WHERE name=?" if name else "") + " ORDER BY name, version DESC"
        return [json.loads(r["manifest"]) for r in self.catalog.all(q, (name,) if name else ())]

    def folder(self, name: str, version: int) -> Path:
        if self.catalog.one("SELECT 1 FROM datasets WHERE name=? AND version=?", (name, version)) is None:
            raise KeyError(f"{name} v{version}")
        return self.dir / name / f"v{int(version)}"

    def verify(self, name: str, version: int) -> List[str]:
        """The files of a version against its manifest."""
        d = self.folder(name, version)
        m = next(v for v in self.versions(name) if v["version"] == version)
        return [f"{f['name']}: {'missing' if not (d / f['name']).is_file() else 'content differs from the manifest'}" for f in m["files"].values()
                if not (d / f["name"]).is_file() or file_sha(d / f["name"]) != f["sha256"]]
