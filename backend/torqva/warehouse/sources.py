"""What can be ingested, read as raw text. Nothing here writes to a source or changes a value.

    rec:<session id>     a finished recording: readings.csv, events.csv, edge.csv (recorder format, any header version; CSV, JSON and ZIP uploads arrive here through the existing import)
    sim:<dataset id>     a synthetic dataset: telemetry.csv, and its ground truth (labels.csv, manifest) in separate tables
    eval:<run id>        a stored performance-evaluation run (metrics by engine and definition)

The mode of the application during an evaluation says nothing about its data (most suites run on synthetic scenarios), so an evaluation has mode MIXED and every metric its own scope.
A frozen held-out dataset is refused: only the evaluation harness may read it. The identity of a recording comes from `classify_session`, the existing authority.
"""
from __future__ import annotations

import hashlib
import io
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

from torqva.warehouse.store import file_sha

RECORDING, SYNTHETIC, EVALUATION = "recording", "synthetic", "evaluation"
CSV_BLOCK = 4 << 20                              # bytes read at a time
_SESSION_DATE = re.compile(r"^(\d{4})(\d{2})\d{2}_\d{6}")


class SourceError(ValueError):
    """The source cannot be ingested; the text says why."""


@dataclass
class Source:
    source_id: str
    kind: str
    mode: str
    name: str
    month: str
    path: Path
    parts: Dict[str, Path]
    meta: Dict[str, Any] = field(default_factory=dict)
    content_sha: str = ""
    bytes: int = 0

    def row(self) -> Dict[str, Any]:
        return {k: getattr(self, k) for k in ("source_id", "kind", "mode", "name", "month", "content_sha", "bytes", "meta")}


def _month(unix: Any, name: str) -> str:
    try:
        return datetime.fromtimestamp(float(unix), timezone.utc).strftime("%Y-%m")
    except (TypeError, ValueError, OSError, OverflowError):
        m = _SESSION_DATE.match(name)
        return f"{m.group(1)}-{m.group(2)}" if m else "unknown"


def stat_key(paths: Sequence[Path], rules: str = "") -> str:
    """Cheap change detector (size and modification time). Contents are hashed only when it moved."""
    out = []
    for p in sorted(paths):
        s = p.stat()
        out.append(f"{p.name}:{s.st_size}:{s.st_mtime_ns}")
    return hashlib.sha256("|".join([*out, rules]).encode()).hexdigest()[:16]


def audit_rules() -> str:
    """The version of the recording audit. It is part of a recording's identity here: a new verdict must reach the tables although no file changed."""
    from torqva.intelligence.recordings import INDEX_VERSION
    return f"audit/{INDEX_VERSION}"


def _content(paths: Sequence[Path], rules: str = "") -> Tuple[str, int, Dict[str, str]]:
    shas = {p.name: file_sha(p) for p in sorted(paths)}
    return hashlib.sha256((json.dumps(shas, sort_keys=True) + rules).encode()).hexdigest(), sum(p.stat().st_size for p in paths), shas


def recording(d: Path) -> Source:
    from torqva.intelligence.recordings import classify_session
    d = Path(d)
    if not (d / "readings.csv").is_file():
        raise SourceError(f"{d.name}: no readings.csv")
    parts = {k: d / f for k, f in (("telemetry", "readings.csv"), ("events", "events.csv"), ("edge", "edge.csv")) if (d / f).is_file()}
    files = [*parts.values(), *([d / "session.json"] if (d / "session.json").is_file() else [])]
    stat = stat_key(files, audit_rules())
    audit = classify_session(d)
    mode = audit["label"] if audit["label"] in ("PHYSICAL", "SIMULATION") else None
    if mode is None:
        raise SourceError(f"{d.name}: the operating mode is not recorded, so Physical and Simulation rows could not be kept apart")
    try:
        meta = json.loads((d / "session.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        meta = {}
    prov = meta.get("provenance") if isinstance(meta.get("provenance"), dict) else {}
    cfg = meta.get("config_snapshot") if isinstance(meta.get("config_snapshot"), dict) else {}
    qual = audit["dataset_qualification"]
    sha, size, shas = _content(files, audit_rules())
    return Source(f"rec:{d.name}", RECORDING, mode, d.name, _month(meta.get("started_at_unix"), d.name), d, parts, content_sha=sha, bytes=size, meta={
        "session_id": meta.get("session_id") or d.name, "started_at_unix": meta.get("started_at_unix"), "stopped_at_unix": meta.get("stopped_at_unix"), "trigger": meta.get("trigger"),
        "device_id": prov.get("device_id"), "firmware": prov.get("firmware"), "feature_schema": meta.get("feature_schema"), "seed": cfg.get("seed"), "bus_voltage_mode": cfg.get("bus_voltage_mode"),
        "origin_class": audit["class"], "origin_reason": audit["reason"], "qualification": audit["qualification_flag"], "excluded": not audit["allowed"]["history"],
        "allowed": audit["allowed"], "provenance_recorded": bool(prov), "finalized": qual["finalized"],
        "checksums_match": qual["checksums_match"] if qual["finalized"] else None, "file_sha256": shas, "stat": stat})


def synthetic(d: Path) -> Source:
    from torqva.simulation import datasets as ds
    d = Path(d)
    if ds.is_guarded(d):
        raise SourceError(f"{d.name} is a frozen held-out dataset; it is read only by the evaluation harness")
    m = ds.load_manifest(d, verify=True)
    files = [d / n for n in m["files"]] + [d / "manifest.json"]
    sha, size, shas = _content(files)
    parts = {"telemetry": d / "telemetry.csv", "labels": d / "labels.csv", **({"features_ext": d / "features_ext.csv"} if (d / "features_ext.csv").is_file() else {})}
    return Source(f"sim:{m['id']}", SYNTHETIC, "SIMULATION", m["id"], _month((m.get("wall_clock") or {}).get("generated_at_unix"), ""), d, parts, content_sha=sha, bytes=size, meta={
        "session_id": None, "started_at_unix": None, "device_id": None, "origin_class": "SIMULATION", "origin_reason": "synthetic dataset with a verified manifest", "qualification": "SIMULATED",
        "excluded": False, "provenance_recorded": True,
        "finalized": True, "checksums_match": True, "dataset_schema": m["schema"], "dataset_version": m["dataset_version"], "content_hash": m["content_hash"], "engine": m["engine"],
        "spec_hash": m["spec_hash"], "units": m["units"], "splits": m["splits"],
        "experiments": [{k: e.get(k) for k in ("experiment_id", "class", "split", "seed", "noise_profile", "scenario_id", "scenario_hash", "profile", "motor_config", "secondary_class")} for e in m["experiments"]],
        "file_sha256": shas, "stat": stat_key(files)})


def evaluation(run: Dict[str, Any], path: Path) -> Source:
    text = json.dumps(run, sort_keys=True)
    env = run.get("environment") or {}
    return Source(f"eval:{run['id']}", EVALUATION, "MIXED", str(run["id"]), _month(run.get("created_at"), ""), path, {"evaluation": path},
                  content_sha=hashlib.sha256(text.encode()).hexdigest(), bytes=len(text), meta={
        "session_id": None, "started_at_unix": run.get("started_at"), "device_id": None, "origin_class": "EVALUATION", "origin_reason": "stored performance-evaluation run; each suite states the data it used",
        "qualification": "EVALUATION", "excluded": False, "app_mode": run.get("mode"), "seed": run.get("seed"),
        "engine": env.get("engine"), "provenance_recorded": True, "finalized": run.get("status") == "COMPLETED", "checksums_match": None})


def evaluation_runs(path: Optional[Path]) -> List[Dict[str, Any]]:
    if path is None or not Path(path).is_file():
        return []
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [r for r in (d.get("runs") or []) if isinstance(r, dict) and r.get("id") and r.get("status") == "COMPLETED"]


# ------------------------------------------------------------------------------------------------ raw text
class RawReader:
    """The rows of one CSV file as text batches. `rejected` collects the lines whose number of cells does not match the header; they are never repaired.

    `row_no` is the position of the line below the header, so a row can always be found again in the original file."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.header = read_header(self.path)
        self.rejected: List[Tuple[int, int, int, str]] = []       # row_no, cells expected, cells found, text
        self.next_row = 0                                          # row_no after the last line read

    def batches(self) -> Iterator[Any]:
        if not self.header:
            return
        with open(self.path, "rb") as fh:
            yield from self._parse(fh, 0)

    def tail(self, offset: int, limit: int) -> Tuple[Optional[Any], int]:
        """Complete lines after byte `offset` (at most `limit` bytes) as one table, and the offset after them. For a file that is still being written.
        Numbering continues at `next_row`, which counts rejected lines too."""
        import pyarrow as pa
        with open(self.path, "rb") as fh:
            head = fh.readline()
            fh.seek(max(offset, len(head)))
            start = fh.tell()
            data = fh.read(limit)
        end = data.rfind(b"\n") + 1
        if not head.endswith(b"\n") or end == 0:
            return None, start
        got = list(self._parse(io.BytesIO(head + data[:end]), self.next_row))
        return (pa.Table.from_batches(got) if got else None), start + end

    def _parse(self, fh: Any, first: int) -> Iterator[Any]:
        import pyarrow as pa
        import pyarrow.csv as pc
        bad: List[int] = []

        def invalid(r: Any) -> str:
            n = first + r.number - 2                                # line 1 is the header
            bad.append(n)
            self.rejected.append((n, r.expected_columns, r.actual_columns, (r.text or "")[:2000]))
            return "skip"
        names = self.header
        try:
            rd = pc.open_csv(fh, read_options=pc.ReadOptions(use_threads=False, block_size=CSV_BLOCK), parse_options=pc.ParseOptions(ignore_empty_lines=False, invalid_row_handler=invalid),
                             convert_options=pc.ConvertOptions(column_types={n: pa.string() for n in names}, strings_can_be_null=False, quoted_strings_can_be_null=False))
            nxt, seen = first, 0
            for b in rd:
                nos = []
                while len(nos) < b.num_rows:
                    if seen < len(bad) and bad[seen] == nxt:
                        seen += 1
                    else:
                        nos.append(nxt)
                    nxt += 1
                yield pa.RecordBatch.from_arrays([pa.array(nos, pa.int64()), *b.columns], names=["row_no", *b.schema.names])
            self.next_row = nxt + len(bad) - seen                   # rejected lines at the end of the file have no batch after them
        except pa.ArrowInvalid as e:
            if "Empty CSV" in str(e):
                return
            raise SourceError(f"{self.path.name} cannot be read as CSV: {str(e)[:200]}") from e


def read_header(path: Path) -> List[str]:
    import csv
    with open(path, "r", encoding="utf-8", newline="") as fh:
        return next(csv.reader(fh), [])
