"""Recording provenance: classify every recorded session, keep an audit manifest, and decide logically (never by moving or deleting files) which sessions
may feed production history, physical learning, diagnostic evaluation and research benchmarking.

Why this exists. The session recorder is a process-wide singleton that writes to ``./sessions`` (relative to where the backend or the tests were started).
Until the test suite was isolated, test runs and review scripts wrote "physical" and "simulation" recordings next to real bench recordings. The recorder
also never stored which device produced a session: ``config_snapshot`` is empty in every recording made before this module existed.

Classes (a session gets exactly one):
  VERIFIED_PHYSICAL          provenance block present: origin ``physical_device``, a device id, a completed handshake, Unix-time rows only. Only this class may
                             feed physical history, learning, evaluation and benchmarking.
  PHYSICAL_UNVERIFIED        labelled physical and structurally plausible (Unix timestamps throughout), but nothing records which device produced it. Real bench
                             recordings made before provenance was stored are here. Never treated as verified physical data.
  TEST_GENERATED_PHYSICAL    labelled physical but written by a test run: rows stamped in seconds since start (the recorder writes Unix time for real frames),
                             alone or mixed with Unix-time rows.
  SIMULATION                 labelled simulation (simulated data; never physical evidence).
  DEVELOPMENT_RUN            named in the development log as created by the assistant while building or reviewing (screenshots, benchmarks, test runs).
  UNKNOWN                    anything else: missing or unreadable files, unrecognised mode.

Exclusion is logical: the manifest lists, per session, the uses it is excluded from. Original files are never changed (a SHA-256 per file is stored, and
``audit()`` reports any later change).
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

CLASSES = ("VERIFIED_PHYSICAL", "PHYSICAL_UNVERIFIED", "TEST_GENERATED_PHYSICAL", "SIMULATION", "DEVELOPMENT_RUN", "UNKNOWN")
USES = ("history", "physical_learning", "diagnostic_evaluation", "benchmarking")
ALLOWED = {
    "VERIFIED_PHYSICAL": {"history": True, "physical_learning": True, "diagnostic_evaluation": True, "benchmarking": True},
    "PHYSICAL_UNVERIFIED": {"history": True, "physical_learning": False, "diagnostic_evaluation": False, "benchmarking": False},
    "TEST_GENERATED_PHYSICAL": {u: False for u in USES},
    "SIMULATION": {"history": True, "physical_learning": False, "diagnostic_evaluation": False, "benchmarking": False},
    "DEVELOPMENT_RUN": {u: False for u in USES},
    "UNKNOWN": {u: False for u in USES},
}
ABSOLUTE_TIME = 1e9                 # Unix seconds; a value below this is "seconds since start"

# Sessions the assistant created while developing and reviewing (28 Nov 2026; listed by name in the development report).
DEVELOPMENT_RUNS = {
    "20261128_131557_physical": "test-suite run before recorder isolation (fixture data labelled physical)",
    "20261128_131919_simulation": "test-suite run before recorder isolation",
    "20261128_164651_simulation": "test-suite run before recorder isolation",
    "20261128_164704_simulation": "test-suite run before recorder isolation",
    "20261128_164716_simulation": "test-suite run before recorder isolation",
    "20261128_165805_simulation": "test-suite run before recorder isolation",
    "20261128_165822_simulation": "test-suite run before recorder isolation",
    "20261128_171730_simulation": "review backend: simulation started by a screenshot/benchmark script",
    "20261128_171910_simulation": "review backend: simulation started by a screenshot/benchmark script",
    "20261128_172021_simulation": "review backend: simulation started by a screenshot/benchmark script",
    "20261128_172235_simulation": "review backend: simulation started by a screenshot/benchmark script",
    "20261128_172418_simulation": "review backend: simulation started by a screenshot/benchmark script",
    "20261128_172624_simulation": "review backend: simulation started by a screenshot/benchmark script",
}


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


def _times(readings: Path) -> Dict[str, Any]:
    """Time-base facts about readings.csv: rows on each clock, first and last Unix time."""
    absolute = relative = 0
    first = last = None
    try:
        with open(readings, newline="", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                try:
                    t = float(row.get("time_s"))
                except (TypeError, ValueError):
                    continue
                if t >= ABSOLUTE_TIME:
                    absolute += 1
                    first = t if first is None else first
                    last = t
                else:
                    relative += 1
    except (OSError, csv.Error, UnicodeDecodeError):
        return {"readable": False, "absolute_rows": 0, "relative_rows": 0, "first_unix": None, "last_unix": None}
    return {"readable": True, "absolute_rows": absolute, "relative_rows": relative, "first_unix": first, "last_unix": last}


def classify_session(d: Path) -> Dict[str, Any]:
    """Classification with its evidence for one session directory. Pure: reads files, changes nothing."""
    meta_p, rd = d / "session.json", d / "readings.csv"
    files = {p.name: {"sha256": _sha256(p), "bytes": p.stat().st_size} for p in sorted(d.iterdir()) if p.is_file()}
    meta: Dict[str, Any] = {}
    try:
        meta = json.loads(meta_p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    label = str(meta.get("mode") or ("PHYSICAL" if d.name.endswith("_physical") else "SIMULATION" if d.name.endswith("_simulation") else "")).upper()
    t = _times(rd) if rd.is_file() else {"readable": False, "absolute_rows": 0, "relative_rows": 0}
    prov = meta.get("provenance") if isinstance(meta.get("provenance"), dict) else None
    ev: List[str] = [f"labelled {label or 'no mode'} (session.json / folder name)",
                     f"{t['absolute_rows']} rows on Unix time, {t['relative_rows']} rows in seconds since start"]
    if prov:
        ev.append(f"provenance block: origin={prov.get('origin')}, device={prov.get('device_id')}, firmware={prov.get('firmware')}, transport={prov.get('transport')}")
    else:
        ev.append("no provenance block (device identity was not recorded before this audit existed)")
    if d.name in DEVELOPMENT_RUNS:
        cls, why = "DEVELOPMENT_RUN", f"development log: {DEVELOPMENT_RUNS[d.name]}"
    elif not meta or not t.get("readable") or label not in ("PHYSICAL", "SIMULATION"):
        cls, why = "UNKNOWN", "session.json or readings.csv missing or unreadable, or the mode is not recognised"
    elif t["absolute_rows"] + t["relative_rows"] == 0:
        cls, why = "UNKNOWN", "the recording contains no readings, so its origin cannot be assessed"
    elif label == "SIMULATION":
        cls, why = "SIMULATION", "labelled simulation"
    elif t["relative_rows"] > 0:
        cls, why = "TEST_GENERATED_PHYSICAL", f"{t['relative_rows']} rows are stamped in seconds since start; real device frames are stamped with Unix time, so this recording was written by a test or fixture"
    elif prov and prov.get("origin") == "physical_device" and prov.get("device_id") and prov.get("handshake") and t["absolute_rows"] > 0:
        cls, why = "VERIFIED_PHYSICAL", "provenance block records a handshaken physical device and every row is on Unix time"
    else:
        cls, why = "PHYSICAL_UNVERIFIED", "labelled physical with plausible Unix timestamps, but nothing records which device produced it"
    return {"session": d.name, "path": str(d), "class": cls, "reason": why, "evidence": ev, "label": label, "meta": {k: meta.get(k) for k in ("started_at_unix", "stopped_at_unix", "sample_count", "duration_s", "trigger")},
            "time_base": t, "files": files, "allowed": dict(ALLOWED[cls]), "excluded_from": [u for u, ok in ALLOWED[cls].items() if not ok]}


class RecordingAudit:
    """Audit manifest for one or more recording folders. The manifest is a JSON file outside the recordings (backend/data)."""

    def __init__(self, manifest: Optional[Path], dirs: Iterable[Path], wall=time.time):
        self.manifest = Path(manifest) if manifest else None
        self.dirs = [Path(d) for d in dirs]
        self.wall = wall
        self._cache: Dict[str, Dict[str, Any]] = {}

    def _scan(self) -> Dict[str, Dict[str, Any]]:
        out: Dict[str, Dict[str, Any]] = {}
        for base in self.dirs:
            if not base.is_dir():
                continue
            for d in sorted(base.iterdir()):
                if d.is_dir() and ((d / "session.json").exists() or (d / "readings.csv").exists()):
                    out[str(d.resolve())] = classify_session(d)
        return out

    def build(self) -> Dict[str, Any]:
        entries = list(self._scan().values())
        counts: Dict[str, int] = {c: 0 for c in CLASSES}
        for e in entries:
            counts[e["class"]] += 1
        return {"version": 1, "generated_at": self.wall(), "folders": [str(d) for d in self.dirs], "counts": counts, "uses": list(USES), "sessions": entries,
                "note": "Exclusion is logical only: no recording was moved, renamed or deleted. Unknown and unverified origin is never treated as verified physical data."}

    def write(self) -> Dict[str, Any]:
        m = self.build()
        if self.manifest is not None:
            self.manifest.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=self.manifest.name + ".", dir=str(self.manifest.parent))
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(m, fh, indent=1, default=str)
            os.replace(tmp, self.manifest)
        return m

    def load(self) -> Optional[Dict[str, Any]]:
        if self.manifest is None or not self.manifest.exists():
            return None
        try:
            return json.loads(self.manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def changed_since_manifest(self) -> List[str]:
        """Sessions whose files differ from the manifest (hash or file set), or that are missing: evidence that a recording was modified."""
        m = self.load()
        if not m:
            return []
        bad = []
        for e in m["sessions"]:
            d = Path(e["path"])
            if not d.is_dir():
                bad.append(f"{e['session']}: folder missing")
                continue
            for name, info in e["files"].items():
                p = d / name
                if not p.is_file() or _sha256(p) != info["sha256"]:
                    bad.append(f"{e['session']}/{name}: changed or missing")
        return bad

    def lookup(self, session_dir: Path) -> Dict[str, Any]:
        """Classification of one session: from the manifest when it lists it with unchanged files, else classified now (a new recording)."""
        key = str(Path(session_dir).resolve())
        if key in self._cache:
            return self._cache[key]
        m = self.load()
        got = next((e for e in (m or {}).get("sessions", []) if str(Path(e["path"]).resolve()) == key), None)
        if got is None:
            got = classify_session(Path(session_dir))
        self._cache[key] = got
        return got

    def allowed(self, session_dir: Path, use: str) -> bool:
        return bool(self.lookup(session_dir)["allowed"].get(use))


if __name__ == "__main__":                                       # python -m torqva.intelligence.recordings [--write]
    import sys
    here = Path(__file__).resolve().parents[2]
    audit = RecordingAudit(here / "data" / "recording_manifest.json", [here / "sessions", here.parent / "sessions"])
    if "--write" in sys.argv:
        m = audit.write()
        print(f"manifest written to {audit.manifest}")
    else:
        m = audit.build()
    print(json.dumps(m["counts"], indent=1))
    bad = audit.changed_since_manifest()
    print(f"{len(bad)} recorded file(s) changed since the manifest" if audit.manifest and audit.manifest.exists() else "no manifest yet")
