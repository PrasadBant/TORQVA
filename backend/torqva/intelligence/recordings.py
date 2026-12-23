"""Recording provenance: classify every recorded session, keep an audit manifest, and decide logically (never by moving or deleting files) which sessions
may feed production history, physical learning, diagnostic evaluation and research benchmarking.

Why this exists. The session recorder is a process-wide singleton that writes to ``./sessions`` (relative to where the backend or the tests were started).
Until the test suite was isolated, test runs and review scripts wrote "physical" and "simulation" recordings next to real bench recordings. The recorder
also never stored which device produced a session: ``config_snapshot`` is empty in every recording made before this module existed.

Classes (a session gets exactly one):
  VERIFIED_PHYSICAL          provenance block present: origin ``physical_device``, a device id, a completed handshake, verified identity (expected-device match
                             or an authenticated key session for that device id, see ``identity_evidence``), finalized matching checksums, firmware/config/
                             calibration/supply context, Unix-time rows only, Hall qualified. Only this class may
                             feed physical history, learning, evaluation and benchmarking.
  PHYSICAL_UNVERIFIED        labelled physical and structurally plausible (Unix timestamps throughout), but nothing records which device produced it. Real bench
                             recordings made before provenance was stored are here. Never treated as verified physical data.
  TEST_GENERATED_PHYSICAL    labelled physical but written by a test run: rows stamped in seconds since start (the recorder writes Unix time for real frames),
                             alone or mixed with Unix-time rows.
  SIMULATION                 labelled simulation, all rows on the simulator's clock (simulated data; never physical evidence).
  DEVELOPMENT_RUN            named in the development log as created by the assistant while building or reviewing (screenshots, benchmarks, test runs).
  UNKNOWN                    anything else: missing or unreadable files, unrecognised mode, or a simulation recording with rows stamped in Unix time. The simulator stamps
                             seconds since its start, so those rows came from another source; which one was not recorded, so they are not called physical either.

Exclusion is logical: the manifest lists, per session, the uses it is excluded from. Original files are never changed (a SHA-256 per file is stored, and
``audit()`` reports any later change).
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from torqva import storage_paths
from torqva.intelligence.snapshots import write_json_atomic

INDEX_VERSION = 7                   # v7: a simulation recording with device-clock rows is UNKNOWN and excluded. v6: authenticated-key-session identity evidence, generic mixed/non-monotonic time-base contamination, lifecycle
_REPO_ROOT = Path(__file__).resolve().parents[3]
_STAT_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="rec_stat")
_TRACKED_FILES = frozenset(("session.json", "readings.csv", "events.csv", "edge.csv"))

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

# Pre-fix RIG-1 bench sessions from 2026-12-01 recorded before the 41 us timer-integrator Hall filter (20:36:52Z):
# independent ADXL345 vib_dom_freq evidence proves Hall RPM readings were 2.3x-2.7x inflated by 20 kHz PWM/noise spikes.
# Preserved intact on disk for auditability; logically excluded from RPM calibration, healthy-reference learning, and training.
INFLATED_HALL_SESSIONS = {
    "20261129_204345_physical": "pre-fix Hall edge ISR: saturated 23,990 rpm noise accepted at 10.5 V / 0.23 A",
    "20261129_235104_physical": "pre-fix Hall edge ISR: saturated 23,082 rpm noise accepted at 7.6 V / 0.17 A",
    "20261130_000223_physical": "pre-fix Hall edge ISR: saturated 23,868 rpm noise accepted at 6.1 V / 0.12 A",
    "20261130_004335_physical": "pre-fix Hall edge ISR: saturated 24,000 rpm noise accepted at 12.2 V / 0.07 A",
    "20261201_153926_physical": "pre-fix Hall edge ISR (unshielded PWM noise before 41 us integrator)",
    "20261201_164416_physical": "pre-fix Hall edge ISR (unshielded PWM noise before 41 us integrator)",
    "20261201_165412_physical": "pre-fix Hall edge ISR (unshielded PWM noise before 41 us integrator)",
    "20261201_170459_physical": "pre-fix Hall edge ISR: Hall 5226 rpm vs ADXL345 vib 37.4 Hz (~2244 rpm, 2.33x inflation)",
    "20261201_171736_physical": "pre-fix Hall edge ISR: Hall 4166 rpm vs ADXL345 vib 29.9 Hz (~1794 rpm, 2.32x inflation)",
    "20261201_172532_physical": "pre-fix Hall edge ISR: Hall 2966 rpm vs ADXL345 vib 21.4 Hz (~1284 rpm, 2.31x inflation)",
    "20261201_173215_physical": "pre-fix Hall edge ISR: Hall 3133 rpm vs ADXL345 vib 19.9 Hz (~1194 rpm, 2.62x inflation)",
    "20261201_181019_physical": "pre-fix Hall edge ISR: Hall 5498 rpm vs ADXL345 vib 34.4 Hz (~2064 rpm, 2.66x inflation)",
}


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


def _csv_facts(readings: Path) -> Tuple[Dict[str, Any], List[str]]:
    """Single-pass time-base facts, CSV header, and empirical Hall-vs-vibration ratio from readings.csv."""
    absolute = relative = 0
    backwards = 0                    # Unix-time rows whose time is earlier than the previous Unix-time row (rows interleaved or appended out of order)
    prev_abs: Optional[float] = None
    first = last = None
    header: List[str] = []
    ratios: List[float] = []
    inflated_high_rpm_rows = 0
    try:
        with open(readings, newline="", encoding="utf-8") as fh:
            reader = csv.DictReader(fh)
            header = list(reader.fieldnames or [])
            for row in reader:
                try:
                    t = float(row.get("time_s"))
                except (TypeError, ValueError):
                    continue
                if t >= ABSOLUTE_TIME:
                    absolute += 1
                    if prev_abs is not None and t < prev_abs - 1e-3:
                        backwards += 1
                    prev_abs = t
                    first = t if first is None else first
                    last = t
                else:
                    relative += 1
                if row.get("rpm_valid") == "1":
                    try:
                        du = float(row.get("duty[%]") or 0.0)
                        rp = float(row.get("rpm[rpm]") or 0.0)
                        if du >= 10.0 and rp > 6500.0:
                            inflated_high_rpm_rows += 1
                        vf = float(row.get("vib_dom_freq[Hz]") or 0.0)
                        if du >= 20.0 and rp >= 1000.0 and vf >= 12.0:
                            ratios.append(rp / (vf * 60.0))
                    except (TypeError, ValueError):
                        pass
    except (OSError, csv.Error, UnicodeDecodeError):
        return {"readable": False, "absolute_rows": 0, "relative_rows": 0, "backwards_steps": 0, "first_unix": None, "last_unix": None, "hall_vib_ratio": None, "hall_vib_samples": 0, "inflated_high_rpm_rows": 0}, []
    ratio_med = round(statistics.median(ratios), 3) if len(ratios) >= 20 else None
    return {"readable": True, "absolute_rows": absolute, "relative_rows": relative, "backwards_steps": backwards, "first_unix": first, "last_unix": last,
            "hall_vib_ratio": ratio_med, "hall_vib_samples": len(ratios), "inflated_high_rpm_rows": inflated_high_rpm_rows}, header



def _channel_info(header: Sequence[str], meta: Dict[str, Any]) -> Dict[str, Any]:
    """Channel presence and CSV schema version inferred from the header and provenance metadata."""
    hdr = set(header)
    has_vib_fifo = "vib_rms[g]" in hdr and bool({"vib_fs[Hz]", "vib_peak[g]", "vib_crest", "vib_dom_freq[Hz]", "vib_o1[g]"} & hdr)
    has_acoustic = bool({"sound_dbfs[dBFS]", "sound_rms", "sound_dom_freq[Hz]", "sound_centroid[Hz]", "sound_valid"} & hdr)
    if not hdr:
        schema = "unknown"
    elif meta.get("feature_schema") == "torqva-csv-v2" or has_acoustic or has_vib_fifo or "accel_mag[g]" in hdr or "dyn_accel[g]" in hdr:
        schema = "csv_v2"
    elif "time_s" in hdr:
        schema = "csv_v1"
    else:
        schema = "unknown"
    return {"has_vib_fifo": has_vib_fifo, "has_acoustic": has_acoustic, "schema": schema}


def dir_file_stats(d: Path | str) -> Dict[str, List[int]]:
    """Fast stat snapshot {filename: [mtime_ns, size]} for core session files in a directory."""
    stats: Dict[str, List[int]] = {}
    try:
        with os.scandir(d) as it:
            for entry in it:
                if entry.name not in _TRACKED_FILES:
                    continue
                try:
                    if entry.is_file(follow_symlinks=False):
                        st = entry.stat(follow_symlinks=False)
                        stats[entry.name] = [st.st_mtime_ns, st.st_size]
                except OSError:
                    continue
    except OSError:
        return {}
    return stats


def batch_dir_file_stats(paths: Sequence[str]) -> List[Dict[str, List[int]]]:
    """Stat many session directories in parallel so Windows NTFS metadata checks stay <35ms."""
    if len(paths) < 24:
        return [dir_file_stats(p) for p in paths]
    return list(_STAT_POOL.map(dir_file_stats, paths, chunksize=32))


def _is_under(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def load_recording_index(path: Path) -> Dict[str, Any]:
    """Load the incremental recording index JSON if valid and matching INDEX_VERSION."""
    if not path.is_file():
        return {"version": INDEX_VERSION, "entries": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("version") == INDEX_VERSION and isinstance(data.get("entries"), dict):
            return data
    except (OSError, ValueError):
        pass
    return {"version": INDEX_VERSION, "entries": {}}


def identity_evidence(prov: Optional[Dict[str, Any]], build_ok: bool) -> Tuple[bool, Optional[str]]:
    """Whether the recording proves which device produced it, and on what basis.

    Accepted evidence (recorded at session start, never inferred afterwards):
      expected_device_id_match   the link reported identity "verified" (device id equals the configured expected device)
      authenticated_key_session  an HMAC challenge-response session was active with the per-device key from the key store, for the same device id
                                 the provenance names, and the firmware ELF/source fingerprints are recorded
    A reported "mismatch" is never accepted. An "unverified" identity without a recorded authenticated session is not accepted.
    """
    if not prov:
        return False, None
    ident = str(prov.get("identity") or "").lower()
    if ident == "mismatch":
        return False, None
    if ident == "verified":
        return True, "expected_device_id_match"
    sess = prov.get("session") if isinstance(prov.get("session"), dict) else {}
    dev = prov.get("device_id")
    if (sess.get("authenticated") is True and sess.get("key_provisioned") is True and sess.get("sid")
            and dev and dev not in ("UNPROVISIONED",) and sess.get("device_id") == dev and build_ok):
        return True, "authenticated_key_session"
    return False, None


def own_clock_rows(mode: str, rows: Sequence[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], int]:
    """The rows of a recording that can belong to its mode, and how many cannot. The simulator stamps seconds since its start; a device row is stamped in Unix time. A physical
    recording without any Unix-time row (an old import or a fixture) is returned whole, as its classification already says what it is."""
    unix = [r for r in rows if r["t"] >= ABSOLUTE_TIME]
    rel = [r for r in rows if r["t"] < ABSOLUTE_TIME]
    own = rel if mode == "SIMULATION" or not unix else unix
    return own, len(rows) - len(own)


def classify_session(d: Path) -> Dict[str, Any]:
    """Classification with its evidence for one session directory. Pure: reads files, changes nothing."""
    meta_p, rd = d / "session.json", d / "readings.csv"
    files = {p.name: {"sha256": _sha256(p), "bytes": p.stat().st_size} for p in sorted(d.iterdir()) if p.is_file() and p.suffix != ".tmp"}     # a .tmp is a save in progress, not part of the recording
    meta: Dict[str, Any] = {}
    try:
        meta = json.loads(meta_p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    label = str(meta.get("mode") or ("PHYSICAL" if d.name.endswith("_physical") else "SIMULATION" if d.name.endswith("_simulation") else "")).upper()
    t, header = _csv_facts(rd) if rd.is_file() else ({"readable": False, "absolute_rows": 0, "relative_rows": 0}, [])
    channels = _channel_info(header, meta)
    prov = meta.get("provenance") if isinstance(meta.get("provenance"), dict) else None
    cfg = meta.get("config_snapshot") if isinstance(meta.get("config_snapshot"), dict) else {}
    build = cfg.get("device_build") if isinstance(cfg.get("device_build"), dict) else {}
    runtime_cfg = cfg.get("runtime_config") if isinstance(cfg.get("runtime_config"), dict) else {}
    checksums = meta.get("checksums") if isinstance(meta.get("checksums"), dict) else {}
    finalized = bool(meta.get("stopped_at_unix")) and bool(checksums.get("readings_sha256")) and bool(checksums.get("events_sha256"))
    edge_present = "edge.csv" in files or bool(checksums.get("edge_sha256"))
    edge_ok = (not edge_present) or (bool(checksums.get("edge_sha256")) and checksums.get("edge_sha256") == (files.get("edge.csv") or {}).get("sha256"))
    checksum_ok = (
        finalized
        and checksums.get("readings_sha256") == (files.get("readings.csv") or {}).get("sha256")
        and checksums.get("events_sha256") == (files.get("events.csv") or {}).get("sha256")
        and edge_ok
    )
    build_ok = bool(build.get("elf") and build.get("src"))
    identity_ok, identity_basis = identity_evidence(prov, build_ok)
    config_ok = bool(runtime_cfg.get("confirmed")) and int(runtime_cfg.get("device_version") or 0) > 0
    supply_ok = cfg.get("supply_profile") in ("12V", "20V")
    calibration_ok = bool(cfg.get("calibration_id"))
    dataset_reasons = []
    if not identity_ok:
        dataset_reasons.append("device identity was not verified (no expected-device match and no authenticated key session recorded for this device id)")
    if not checksum_ok:
        dataset_reasons.append("session is active/incomplete or finalized checksums do not match")
    if int(t.get("backwards_steps") or 0) > 0:
        dataset_reasons.append(f"timestamps go backwards {t['backwards_steps']} time(s): rows were interleaved or appended out of order")
    if not build_ok:
        dataset_reasons.append("firmware ELF/source fingerprints are missing")
    if not config_ok:
        dataset_reasons.append("effective device configuration version was not confirmed")
    if not supply_ok:
        dataset_reasons.append("12 V/20 V supply profile is missing")
    if not calibration_ok:
        dataset_reasons.append("calibration identity is missing")
    dataset_context_ok = not dataset_reasons
    n_rows = int(t.get("absolute_rows") or 0) + int(t.get("relative_rows") or 0)
    # FINALIZED: stopped with checksums. UNFINALIZED_WITH_DATA: still recording, or abandoned (the backend stopped without finalizing); its rows are kept
    # for history but it can never be learning data, because nothing proves the files stopped changing. EMPTY: no readings.
    lifecycle = "EMPTY" if n_rows == 0 else ("FINALIZED" if finalized else "UNFINALIZED_WITH_DATA")
    is_imported = bool(meta.get("imported")) or bool(prov and str(prov.get("origin") or "").lower() == "imported")
    ev: List[str] = [f"labelled {label or 'no mode'} (session.json / folder name)",
                     f"{t['absolute_rows']} rows on Unix time, {t['relative_rows']} rows in seconds since start"]
    if is_imported:
        ev.append("imported dataset: cryptographic physical device provenance is absent/unverified")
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
    elif label == "SIMULATION" and t["absolute_rows"] > 0:
        cls, why = "UNKNOWN", (f"contaminated: {t['absolute_rows']} of {n_rows} rows are stamped in Unix time, but the simulator stamps seconds since its start, so they came from another source "
                               "that was not recorded; the original file is preserved but the session is excluded from every use")
    elif label == "SIMULATION":
        cls, why = "SIMULATION", "imported simulation dataset" if is_imported else "labelled simulation"
    elif is_imported:
        # Imported datasets can never be promoted to VERIFIED_PHYSICAL without verified hardware provenance.
        if t["relative_rows"] > 0 and t["absolute_rows"] == 0:
            cls, why = "PHYSICAL_UNVERIFIED", "imported dataset with relative timestamps and no verified hardware provenance"
        else:
            cls, why = "PHYSICAL_UNVERIFIED", "imported dataset without verified cryptographic device provenance (never treated as VERIFIED_PHYSICAL)"
    elif t["relative_rows"] > 0 and t["absolute_rows"] > 0:
        cls, why = "TEST_GENERATED_PHYSICAL", (f"contaminated: {t['relative_rows']} rows stamped in seconds since start are mixed with {t['absolute_rows']} Unix-time rows "
                                               "(a simulator or test writer appended into this recording); the original file is preserved but the session is excluded from every use")
    elif t["relative_rows"] > 0:
        cls, why = "TEST_GENERATED_PHYSICAL", f"{t['relative_rows']} rows are stamped in seconds since start; real device frames are stamped with Unix time, so this recording was written by a test or fixture"
    elif prov and prov.get("origin") == "physical_device" and prov.get("device_id") and prov.get("handshake") and t["absolute_rows"] > 0:
        hv_ratio = t.get("hall_vib_ratio")
        hi_rows = int(t.get("inflated_high_rpm_rows") or 0)
        if d.name in INFLATED_HALL_SESSIONS:
            cls = "PHYSICAL_UNVERIFIED"
            why = f"unqualified for RPM calibration/learning: {INFLATED_HALL_SESSIONS[d.name]}"
            ev.append(f"Hall sensor qualification: {why}")
        elif hv_ratio is not None and hv_ratio >= 1.75:
            cls = "PHYSICAL_UNVERIFIED"
            why = f"unqualified for RPM calibration/learning: Hall RPM is {hv_ratio:.2f}x higher than ADXL345 vibration fundamental across {t.get('hall_vib_samples', 0)} driven rows"
            ev.append(f"Hall sensor qualification: {why}")
        elif hi_rows >= 5:
            cls = "PHYSICAL_UNVERIFIED"
            why = f"unqualified for RPM calibration/learning: {hi_rows} driven rows exceed plausible 6500 RPM envelope (pre-fix Hall noise spikes)"
            ev.append(f"Hall sensor qualification: {why}")
        elif not dataset_context_ok:
            cls, why = "PHYSICAL_UNVERIFIED", "physical origin is plausible but dataset qualification failed: " + "; ".join(dataset_reasons)
        else:
            cls, why = "VERIFIED_PHYSICAL", "verified device identity, immutable checksums, firmware/configuration/calibration context and Unix-time rows are present"
    else:
        cls, why = "PHYSICAL_UNVERIFIED", "labelled physical with plausible Unix timestamps, but nothing records which device produced it"
    hall_qualified = cls == "VERIFIED_PHYSICAL"
    if hall_qualified:
        qual_flag = "QUALIFIED"
    elif d.name in INFLATED_HALL_SESSIONS or (t.get("hall_vib_ratio") is not None and t["hall_vib_ratio"] >= 1.75) or int(t.get("inflated_high_rpm_rows") or 0) >= 5:
        qual_flag = "UNQUALIFIED_INFLATED_HALL"
    elif (t.get("relative_rows") or 0) > 0 and (t.get("absolute_rows") or 0) > 0:
        qual_flag = "UNQUALIFIED_CONTAMINATED_MIXED_TIME_BASE"
    elif label == "SIMULATION" and (t.get("absolute_rows") or 0) > 0:
        qual_flag = "UNQUALIFIED_CONTAMINATED_FOREIGN_CLOCK"
    else:
        qual_flag = f"UNQUALIFIED_{cls}"
    origin = "imported" if is_imported else ((prov or {}).get("origin") or ("simulation" if label == "SIMULATION" else "unknown"))
    return {"session": d.name, "path": str(d), "class": cls, "reason": why, "evidence": ev, "label": label,
            "imported": is_imported, "origin": origin, "hall_qualified": hall_qualified, "qualification_flag": qual_flag,
            "meta": {k: meta.get(k) for k in ("started_at_unix", "stopped_at_unix", "sample_count", "duration_s", "trigger")},
            "dataset_qualification": {"eligible_context": dataset_context_ok, "finalized": finalized, "checksums_match": checksum_ok, "lifecycle": lifecycle,
                                      "identity_verified": identity_ok, "identity_basis": identity_basis, "firmware_fingerprints": build_ok, "configuration_confirmed": config_ok,
                                      "supply_profile": cfg.get("supply_profile"), "calibration_id": cfg.get("calibration_id"), "reasons": dataset_reasons},
            "time_base": t, "channels": channels, "files": files, "allowed": dict(ALLOWED[cls]), "excluded_from": [u for u, ok in ALLOWED[cls].items() if not ok]}


def _scan_session_file_stats(item: Tuple[str, Tuple[str, ...]]) -> Optional[Dict[str, Optional[Tuple[int, int]]]]:
    """Stat every manifest-listed file in one session directory using a single os.scandir pass."""
    d, names = item
    try:
        with os.scandir(d) as it:
            found = {e.name: e for e in it}
    except OSError:
        return None
    out: Dict[str, Optional[Tuple[int, int]]] = {}
    for name in names:
        entry = found.get(name)
        if entry is None:
            out[name] = None
            continue
        try:
            if entry.is_file():
                st = entry.stat(follow_symlinks=False)
                out[name] = (st.st_size, st.st_mtime_ns)
            else:
                out[name] = None
        except OSError:
            out[name] = None
    return out


def _hash_file_entry(item: Tuple[str, int, int]) -> Tuple[str, int, int, Optional[str]]:
    fpath, size, mtime_ns = item
    try:
        return (fpath, size, mtime_ns, _sha256(Path(fpath)))
    except OSError:
        return (fpath, size, mtime_ns, None)


class RecordingAudit:
    """Audit manifest for one or more recording folders. The manifest is a JSON file outside the recordings (backend/data)."""

    def __init__(self, manifest: Optional[Path], dirs: Iterable[Path], wall=time.time, index_path: Optional[Path] = None):
        self.manifest = Path(manifest) if manifest else None
        self.dirs = [Path(d) for d in dirs]
        self.wall = wall
        self._cache: Dict[str, Dict[str, Any]] = {}
        self._cache_stats: Dict[str, Dict[str, List[int]]] = {}
        self._manifest_cache: Optional[Tuple[Tuple[int, int], Dict[str, Any], Dict[str, Dict[str, Any]]]] = None
        self._hash_memo: Dict[str, Tuple[int, int, str]] = {}
        self._changed_cache: Optional[Tuple[float, Tuple[int, int], List[Optional[Dict[str, Optional[Tuple[int, int]]]]], List[str]]] = None
        if index_path is not None:
            self.index_path: Optional[Path] = Path(index_path)
        elif any(_is_under(d, _REPO_ROOT) for d in self.dirs):
            self.index_path = storage_paths.recording_metadata_store("recording_index.json")
        else:
            self.index_path = None
        self._index_data: Optional[Dict[str, Any]] = None
        self._index_mtime_ns: Optional[int] = None

    def _get_index(self) -> Dict[str, Any]:
        if self.index_path is None:
            if self._index_data is None:
                self._index_data = {"version": INDEX_VERSION, "entries": {}}
            return self._index_data
        try:
            st_ns = self.index_path.stat().st_mtime_ns
        except OSError:
            st_ns = None
        if self._index_data is None or self._index_mtime_ns != st_ns:
            self._index_data = load_recording_index(self.index_path)
            self._index_mtime_ns = st_ns
        return self._index_data

    def _save_index(self, data: Dict[str, Any]) -> None:
        self._index_data = data
        if self.index_path is None:
            return
        if write_json_atomic(self.index_path, data, prefix="recording_index."):
            try:
                self._index_mtime_ns = self.index_path.stat().st_mtime_ns
            except OSError:
                self._index_mtime_ns = None

    def _scan(self) -> Dict[str, Dict[str, Any]]:
        out: Dict[str, Dict[str, Any]] = {}
        idx = self._get_index()
        entries = idx.setdefault("entries", {})
        dirty = False

        all_items: List[Tuple[str, os.DirEntry]] = []
        for base in self.dirs:
            if not base.is_dir():
                continue
            try:
                base_res = str(base.resolve())
                subdirs = sorted(
                    (e for e in os.scandir(base) if e.is_dir()),
                    key=lambda e: e.name,
                )
                for entry in subdirs:
                    all_items.append((base_res, entry))
            except OSError:
                continue

        stats_list = batch_dir_file_stats([entry.path for _, entry in all_items])
        for (base_res, entry), stats in zip(all_items, stats_list):
            if "session.json" not in stats and "readings.csv" not in stats:
                continue
            key = os.path.join(base_res, entry.name)
            cached = entries.get(key)
            if isinstance(cached, dict) and cached.get("stats") == stats and isinstance(cached.get("audit"), dict):
                audit_entry = cached["audit"]
            else:
                audit_entry = classify_session(Path(entry.path))
                prev = cached if isinstance(cached, dict) else {}
                # Clear stale workspace summary when underlying files changed.
                updated = {"stats": stats, "audit": audit_entry}
                if prev.get("stats") == stats and "workspace" in prev:
                    updated["workspace"] = prev["workspace"]
                entries[key] = updated
                dirty = True
            out[key] = audit_entry
            norm_key = os.path.normcase(key)
            self._cache[norm_key] = audit_entry
            self._cache_stats[norm_key] = stats

        if dirty:
            self._save_index(idx)
        return out

    def build(self) -> Dict[str, Any]:
        entries = list(self._scan().values())
        counts: Dict[str, int] = {c: 0 for c in CLASSES}
        for e in entries:
            counts[e["class"]] += 1
        return {"version": 1, "rule_version": INDEX_VERSION, "generated_at": self.wall(), "folders": [str(d) for d in self.dirs], "counts": counts, "uses": list(USES), "sessions": entries,
                "note": "Exclusion is logical only: no recording was moved, renamed or deleted. Unknown and unverified origin is never treated as verified physical data."}

    def write(self) -> Dict[str, Any]:
        m = self.build()
        if self.manifest is not None:
            write_json_atomic(self.manifest, m, prefix=self.manifest.name + ".", indent=1)
            self._manifest_cache = None
            self._changed_cache = None
            self._load_manifest()
        return m

    def _load_manifest(self) -> Tuple[Optional[Dict[str, Any]], Dict[str, Dict[str, Any]]]:
        if self.manifest is None:
            self._manifest_cache = None
            return None, {}
        try:
            st = self.manifest.stat()
            sig = (st.st_mtime_ns, st.st_size)
        except OSError:
            self._manifest_cache = None
            return None, {}
        cached = self._manifest_cache
        if cached is not None and cached[0] == sig:
            return cached[1], cached[2]
        try:
            data = json.loads(self.manifest.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                self._manifest_cache = None
                return None, {}
        except (OSError, ValueError):
            self._manifest_cache = None
            return None, {}
        idx_map: Dict[str, Dict[str, Any]] = {}
        for e in data.get("sessions", []):
            if isinstance(e, dict) and e.get("path"):
                idx_map[os.path.normcase(os.path.realpath(e["path"]))] = e
        self._manifest_cache = (sig, data, idx_map)
        return data, idx_map

    def load(self) -> Optional[Dict[str, Any]]:
        return self._load_manifest()[0]

    def manifest_stale(self) -> bool:
        """True when the stored manifest was written under different classification rules (its per-class counts are then not current)."""
        m = self.load()
        return bool(m) and m.get("rule_version") != INDEX_VERSION

    def changed_since_manifest(self) -> List[str]:
        """Sessions whose files differ from the manifest (hash or file set), or that are missing: evidence that a recording was modified."""
        m, _ = self._load_manifest()
        if not m:
            return []
        sessions = m.get("sessions", [])
        manifest_sig = self._manifest_cache[0] if self._manifest_cache is not None else (0, 0)
        items = [(e["path"], tuple(e["files"].keys())) for e in sessions]
        if len(items) >= 24:
            stats_list = list(_STAT_POOL.map(_scan_session_file_stats, items, chunksize=16))
        else:
            stats_list = [_scan_session_file_stats(it) for it in items]

        now_mono = time.monotonic()
        if self._changed_cache is not None:
            c_at, c_msig, c_stats, c_bad = self._changed_cache
            if c_msig == manifest_sig and (now_mono - c_at) < 5.0 and c_stats == stats_list:
                return list(c_bad)

        to_hash: List[Tuple[str, int, int]] = []
        for e, f_stats in zip(sessions, stats_list):
            if f_stats is None:
                continue
            d_str = e["path"]
            for name in e["files"]:
                st_pair = f_stats.get(name)
                if st_pair is None:
                    continue
                fpath = os.path.join(d_str, name)
                memo = self._hash_memo.get(fpath)
                if memo is None or memo[0] != st_pair[0] or memo[1] != st_pair[1]:
                    to_hash.append((fpath, st_pair[0], st_pair[1]))

        if len(to_hash) >= 8:
            hashed = list(_STAT_POOL.map(_hash_file_entry, to_hash, chunksize=8))
        else:
            hashed = [_hash_file_entry(item) for item in to_hash]
        for fpath, sz, mtime_ns, digest in hashed:
            if digest is not None:
                self._hash_memo[fpath] = (sz, mtime_ns, digest)

        bad: List[str] = []
        for e, f_stats in zip(sessions, stats_list):
            if f_stats is None:
                bad.append(f"{e['session']}: folder missing")
                continue
            d_str = e["path"]
            for name, info in e["files"].items():
                st_pair = f_stats.get(name)
                if st_pair is None:
                    bad.append(f"{e['session']}/{name}: changed or missing")
                    continue
                memo = self._hash_memo.get(os.path.join(d_str, name))
                if memo is None or memo[0] != st_pair[0] or memo[1] != st_pair[1] or memo[2] != info["sha256"]:
                    was_final = bool((e.get("dataset_qualification") or {}).get("finalized")) or bool((e.get("meta") or {}).get("stopped_at_unix"))
                    bad.append(f"{e['session']}/{name}: changed or missing" + ("" if was_final else " (the session was unfinalized when the manifest was written)"))

        self._changed_cache = (now_mono, manifest_sig, stats_list, list(bad))
        return bad

    def lookup(self, session_dir: Path) -> Dict[str, Any]:
        """Classification of one session: from the manifest when it lists it with unchanged files, else incremental index / classify_session."""
        p = Path(session_dir)
        norm_key = os.path.normcase(os.path.realpath(p))
        stats = dir_file_stats(p) if p.is_dir() else {}
        if norm_key in self._cache and self._cache_stats.get(norm_key) == stats:
            return self._cache[norm_key]
        self._cache.pop(norm_key, None)
        self._cache_stats.pop(norm_key, None)
        got = None
        if p.is_dir():
            key = str(p.resolve())
            idx = self._get_index()
            entries = idx.get("entries", {})
            cached = entries.get(key)
            if isinstance(cached, dict) and cached.get("stats") == stats and isinstance(cached.get("audit"), dict):
                got = cached["audit"]
            else:
                got = classify_session(p)
                entries[key] = {"stats": stats, "audit": got}
                self._save_index(idx)
        elif got is None:
            got = classify_session(p)
        self._cache[norm_key] = got
        self._cache_stats[norm_key] = stats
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
