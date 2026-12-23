"""TORQVA Dataset & Recording Workspace Helpers.

Provides fast incremental metadata indexing, non-destructive quality auditing,
crash/interruption recovery summaries, operator annotations & experiment templates,
multi-run comparison, dataset import (ZIP/CSV/JSON), and streaming export helpers.

Critical invariants:
- Never mutates existing session folder files (`readings.csv`, `events.csv`, `session.json`).
- All operator annotations, tags, templates, and recovery summaries live in
  `backend/torqva/data/recording_annotations.json` via atomic `write_json_atomic`.
- Imported datasets are always marked `imported: true` / `provenance.origin = "imported"`
  and are never classified as `VERIFIED_PHYSICAL`.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import os
import re
import shutil
import threading
import time
import zipfile
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

from torqva import storage_paths
from torqva.access.hardening import spreadsheet_safe
from torqva.intelligence.recordings import _channel_info, _is_under, _REPO_ROOT, batch_dir_file_stats, classify_session, load_recording_index
from torqva.intelligence.snapshots import load_json_store, write_json_atomic

SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_.-]+$")

MAX_IMPORT_ZIP_BYTES = 25 * 1024 * 1024
MAX_IMPORT_UNCOMPRESSED_BYTES = 50 * 1024 * 1024

EXPERIMENT_TEMPLATES: List[Dict[str, Any]] = [
    {
        "id": "healthy_baseline",
        "name": "Healthy Baseline",
        "description": "Steady-state reference run with nominal load and cooling for baseline profiling.",
        "default_tags": ["baseline", "healthy"],
        "recommended_mode": "PHYSICAL",
        "fields": [
            {"key": "target_rpm", "label": "Target RPM", "type": "number", "default": 1500},
            {"key": "load_condition", "label": "Load Condition", "type": "text", "default": "no-load"},
        ],
    },
    {
        "id": "speed_sweep",
        "name": "Speed Sweep",
        "description": "Stepped RPM ramp across operating envelope to characterize speed-dependent vibration and current.",
        "default_tags": ["speed-sweep", "characterization"],
        "recommended_mode": "PHYSICAL",
        "fields": [
            {"key": "rpm_min", "label": "Start RPM", "type": "number", "default": 600},
            {"key": "rpm_max", "label": "End RPM", "type": "number", "default": 2400},
            {"key": "step_rpm", "label": "Step Size (RPM)", "type": "number", "default": 300},
            {"key": "dwell_s", "label": "Dwell per Step (s)", "type": "number", "default": 15},
        ],
    },
    {
        "id": "load_step",
        "name": "Load Step",
        "description": "Step-load response test measuring torque current, bus voltage droop, and speed recovery.",
        "default_tags": ["load-step", "transient"],
        "recommended_mode": "PHYSICAL",
        "fields": [
            {"key": "base_rpm", "label": "Base RPM", "type": "number", "default": 1500},
            {"key": "load_level", "label": "Applied Load", "type": "text", "default": "medium"},
            {"key": "step_at_s", "label": "Step Time (s)", "type": "number", "default": 20},
        ],
    },
    {
        "id": "thermal_soak",
        "name": "Thermal Soak",
        "description": "Extended duration run monitoring housing temperature rise toward thermal equilibrium.",
        "default_tags": ["thermal-soak", "endurance"],
        "recommended_mode": "PHYSICAL",
        "fields": [
            {"key": "target_rpm", "label": "Target RPM", "type": "number", "default": 1800},
            {"key": "duration_min", "label": "Target Duration (min)", "type": "number", "default": 15},
            {"key": "cooling_state", "label": "Cooling Configuration", "type": "text", "default": "nominal"},
        ],
    },
    {
        "id": "fault_injection",
        "name": "Fault Injection",
        "description": "Controlled fault run (unbalance mass, looseness, overload, cooling restriction, or simulated fault).",
        "default_tags": ["fault-injection", "diagnostics"],
        "recommended_mode": "SIMULATION",
        "fields": [
            {
                "key": "fault_type",
                "label": "Fault Type",
                "type": "select",
                "options": ["imbalance", "looseness", "overload", "cooling_failure", "supply_voltage", "sensor_fault"],
                "default": "imbalance",
            },
            {"key": "severity", "label": "Severity (0–1)", "type": "number", "default": 0.5},
            {"key": "physical_setup", "label": "Mass / Shim / Setup Notes", "type": "text", "default": ""},
        ],
    },
    {
        "id": "rfid_control_verification",
        "name": "RFID Control Verification",
        "description": "Verify RFID operator authorization events, accepted and rejected tag presentations, and the resulting log entries.",
        "default_tags": ["rfid", "safety", "verification"],
        "recommended_mode": "PHYSICAL",
        "fields": [
            {"key": "key_uid", "label": "Expected RFID UID", "type": "text", "default": ""},
            {
                "key": "test_case",
                "label": "Authorization Case",
                "type": "select",
                "options": ["valid_operator", "unauthorized_tag", "removal_interlock", "multi_swap"],
                "default": "valid_operator",
            },
        ],
    },
]

_TEMPLATE_IDS = {t["id"] for t in EXPERIMENT_TEMPLATES}


def validate_session_id(session_id: Optional[str]) -> bool:
    return bool(session_id and SAFE_ID_RE.fullmatch(session_id) and ".." not in session_id)


def _defuse_formulas(text: str) -> str:
    """CSV that a spreadsheet will not execute: a text cell starting with = + - @ gets a leading apostrophe. Numbers are not touched, and a file without such a cell
    is returned exactly as it was. Imported files only: a recorded file is evidence and its own text never starts that way."""
    def rows() -> Iterator[List[str]]:                             # row by row: 50 MB of cells held as Python strings would be hundreds of megabytes
        return csv.reader(io.StringIO(text, newline=""))

    try:
        if not any(spreadsheet_safe(c) != c for r in rows() for c in r):
            return text
        out = io.StringIO()
        csv.writer(out, lineterminator="\r\n" if "\r\n" in text else "\n").writerows([spreadsheet_safe(c) for c in r] for r in rows())
    except csv.Error as e:
        raise ValueError(f"not a readable CSV file: {e}") from e
    return out.getvalue()


def _read_member(z: zipfile.ZipFile, info: zipfile.ZipInfo) -> str:
    """One archive member as text, never more than the size it declares (which the total limit was checked against). ZipFile.read() decompresses everything a lying
    header hides before it cuts it; bzip2 and LZMA do not honour a read limit at all."""
    if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        raise ValueError("unsupported compression inside ZIP archive")
    with z.open(info) as f:
        return f.read(info.file_size + 1).decode("utf-8", errors="replace")


def _finite_float(val: Any) -> Optional[float]:
    if val is None or val == "":
        return None
    try:
        f = float(val)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def _sha256_file(path: Path) -> str:
    if not path.is_file():
        return ""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


def _is_incomplete_meta(meta: Dict[str, Any], is_active: bool = False) -> bool:
    if is_active:
        return False
    checksums = meta.get("checksums")
    has_checksum = isinstance(checksums, dict) and bool(checksums.get("readings_sha256"))
    return meta.get("stopped_at_unix") is None or not has_checksum


def _json_safe(value: Any) -> Any:
    """NaN and infinity become None: one of them anywhere makes a whole JSON response fail."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_json_safe(v) for v in value]
    return value


def _clean_meta(data: Dict[str, Any]) -> Dict[str, Any]:
    """Session metadata comes from disk or an imported archive: a value of the wrong type is dropped, so one bad file never breaks the workspace."""
    out = _json_safe(data)
    for k in ("started_at_unix", "stopped_at_unix", "duration_s", "sample_count", "event_count"):
        if k in out:
            v = _finite_float(out[k]) if isinstance(out[k], (int, float, str)) else None
            out[k] = None if v is None else (int(v) if k.endswith("_count") else v)
    for k in ("started_at_iso", "stopped_at_iso", "mode", "session_id"):
        if k in out and not isinstance(out[k], str):
            out[k] = None
    if "config_snapshot" in out and not isinstance(out["config_snapshot"], dict):
        out["config_snapshot"] = {}
    return out


def _read_meta(session_dir: Path) -> Dict[str, Any]:
    mp = session_dir / "session.json"
    if not mp.is_file():
        return {}
    try:
        data = json.loads(mp.read_text(encoding="utf-8"))
        return _clean_meta(data) if isinstance(data, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def _scan_edge_csv(edge_path: Path) -> Dict[str, Any]:
    if not edge_path.is_file():
        return {"present": False, "rows": 0}
    rows = 0
    try:
        with open(edge_path, "r", encoding="utf-8", errors="ignore", newline="") as f:
            reader = csv.reader(f)
            header = next(reader, None) or []
            if not header:
                return {"present": True, "rows": 0}
            for row in reader:
                if row:
                    rows += 1
    except OSError:
        return {"present": False, "rows": 0}
    return {"present": True, "rows": rows}


def _scan_events_csv(events_path: Path) -> Dict[str, Any]:
    event_count = 0
    rfid_count = 0
    stall_events = 0
    if not events_path.is_file():
        return {"event_count": 0, "has_rfid": False, "rfid_event_count": 0, "stall_events": 0}
    try:
        with open(events_path, "r", encoding="utf-8", errors="ignore", newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                event_count += 1
                etype = str(row.get("event_type") or "").upper()
                details = str(row.get("details") or "").upper()
                if "RFID" in etype or "RFID" in details:
                    rfid_count += 1
                if any(tok in etype for tok in ("STALL", "DROPOUT", "DISCONNECT", "TIMEOUT", "COMM_LOST")):
                    stall_events += 1
    except (OSError, csv.Error):
        pass
    return {
        "event_count": event_count,
        "has_rfid": rfid_count > 0,
        "rfid_event_count": rfid_count,
        "stall_events": stall_events,
    }


def _scan_readings_metrics(readings_path: Path) -> Dict[str, Any]:
    """Single-pass read-only scan of readings.csv for channel presence, quality, rate, and gaps."""
    channel_specs = [
        ("rpm", ("rpm[rpm]", "rpm"), "rpm_valid"),
        ("current", ("current[A]", "current"), "current_valid"),
        ("voltage", ("voltage[V]", "voltage"), "voltage_valid"),
        ("power", ("power[W]", "power"), "power_valid"),
        ("housing_temp", ("housing_temp[C]", "housing_temp", "temp"), "housing_temp_valid"),
        ("duty", ("duty[%]", "duty"), "duty_valid"),
        ("vib", ("vib_rms[g]", "vib_rms", "accel_mag[g]"), "vib_rms_valid"),
        ("sound", ("sound_dbfs[dBFS]", "sound_dbfs", "sound_rms"), "sound_valid"),
    ]
    empty_channels = {
        name: {"present": False, "valid_count": 0, "total_rows": 0, "valid_fraction": 0.0}
        for name, _, _ in channel_specs
    }
    if not readings_path.is_file():
        return {
            "header": [],
            "total_rows": 0,
            "corrupt_rows": 0,
            "first_t": None,
            "last_t": None,
            "duration_s": 0.0,
            "estimated_sample_rate_hz": 0.0,
            "channels": empty_channels,
            "valid_fraction": 0.0,
            "quality_score": 0.0,
            "gap_count": 0,
            "invalid_cells": 0,
            "stall_dropout_count": 0,
            "has_vib": False,
            "has_audio": False,
        }

    total_rows = 0
    corrupt_rows = 0
    first_t: Optional[float] = None
    last_t: Optional[float] = None
    prev_t: Optional[float] = None
    dts: List[float] = []
    valid_counts: Dict[str, int] = {name: 0 for name, _, _ in channel_specs}
    gap_open: Dict[str, bool] = {name: False for name, _, _ in channel_specs}
    channel_gaps: Dict[str, int] = {name: 0 for name, _, _ in channel_specs}
    invalid_cells = 0
    comm_interrupt_jumps = 0
    prev_comm: Optional[int] = None
    header: List[str] = []

    try:
        with open(readings_path, "r", encoding="utf-8", errors="ignore", newline="") as f:
            reader = csv.reader(f)
            header = next(reader, None) or []
            col_idx = {col: i for i, col in enumerate(header)}
            t_idx = col_idx.get("time_s", 0 if header else -1)
            comm_idx = col_idx.get("comm_interruptions", -1)
            accel_v_idx = col_idx.get("accel_valid", -1)

            resolved: List[Tuple[str, int, int]] = []
            present_map: Dict[str, bool] = {}
            for name, val_cols, vcol in channel_specs:
                v_i = next((col_idx[c] for c in val_cols if c in col_idx), -1)
                q_i = col_idx.get(vcol, -1)
                if name == "vib" and q_i < 0 and accel_v_idx >= 0:
                    q_i = accel_v_idx
                present = v_i >= 0 or q_i >= 0
                present_map[name] = present
                if present:
                    resolved.append((name, v_i, q_i))

            core_set = {"rpm", "current", "voltage", "housing_temp"}

            for row in reader:
                if not row:
                    continue
                t_val = _finite_float(row[t_idx]) if (0 <= t_idx < len(row)) else None
                if t_val is None:
                    corrupt_rows += 1
                    continue
                total_rows += 1
                if first_t is None:
                    first_t = t_val
                last_t = t_val
                if prev_t is not None:
                    dt = t_val - prev_t
                    if dt > 0:
                        dts.append(dt)
                prev_t = t_val

                if comm_idx >= 0 and comm_idx < len(row):
                    c_val = _finite_float(row[comm_idx])
                    if c_val is not None:
                        ic = int(c_val)
                        if prev_comm is not None and ic > prev_comm:
                            comm_interrupt_jumps += (ic - prev_comm)
                        prev_comm = ic

                for name, v_i, q_i in resolved:
                    if q_i >= 0:
                        is_ok = q_i < len(row) and row[q_i] == "1"
                        if is_ok and v_i >= 0:
                            is_ok = v_i < len(row) and _finite_float(row[v_i]) is not None
                    else:
                        is_ok = v_i >= 0 and v_i < len(row) and _finite_float(row[v_i]) is not None

                    # Accept accelerometer fallback for vibration if vib_rms_valid wasn't set
                    if name == "vib" and not is_ok and accel_v_idx >= 0 and accel_v_idx < len(row):
                        is_ok = row[accel_v_idx] == "1"

                    if is_ok:
                        valid_counts[name] += 1
                        gap_open[name] = False
                    else:
                        if name in core_set:
                            invalid_cells += 1
                            if not gap_open[name]:
                                channel_gaps[name] += 1
                                gap_open[name] = True
    except (OSError, csv.Error):
        corrupt_rows += 1

    dur = round(max(0.0, last_t - first_t), 2) if (first_t is not None and last_t is not None and last_t >= first_t) else 0.0
    median_dt = 0.0
    time_gaps = 0
    if dts:
        s_dts = sorted(dts)
        median_dt = s_dts[len(s_dts) // 2]
        gap_thresh = max(1.0, median_dt * 3.0)
        time_gaps = sum(1 for dt in dts if dt > gap_thresh)

    est_hz = round(1.0 / median_dt, 2) if median_dt > 0 else (round((total_rows - 1) / dur, 2) if dur > 0 and total_rows > 1 else 0.0)

    channels_out: Dict[str, Any] = {}
    core_checked = 0
    core_valid = 0
    for name, _, _ in channel_specs:
        pres = present_map.get(name, False)
        vc = valid_counts[name]
        vf = round(vc / total_rows, 4) if (pres and total_rows > 0) else 0.0
        channels_out[name] = {
            "present": pres,
            "valid_count": vc,
            "total_rows": total_rows if pres else 0,
            "valid_fraction": vf,
        }
        if pres and name in ("rpm", "current", "voltage", "housing_temp"):
            core_checked += total_rows
            core_valid += vc

    valid_fraction = round(core_valid / core_checked, 4) if core_checked > 0 else (1.0 if total_rows > 0 else 0.0)
    quality_score = round(valid_fraction * 100.0, 1)
    total_gaps = time_gaps + sum(channel_gaps[k] for k in ("rpm", "current", "voltage", "housing_temp"))

    return {
        "header": header,
        "total_rows": total_rows,
        "corrupt_rows": corrupt_rows,
        "first_t": first_t,
        "last_t": last_t,
        "duration_s": dur,
        "estimated_sample_rate_hz": est_hz,
        "channels": channels_out,
        "valid_fraction": valid_fraction,
        "quality_score": quality_score,
        "gap_count": total_gaps,
        "time_gap_count": time_gaps,
        "invalid_cells": invalid_cells,
        "stall_dropout_count": comm_interrupt_jumps + time_gaps,
        "has_vib": channels_out["vib"]["valid_count"] > 0,
        "has_audio": channels_out["sound"]["valid_count"] > 0,
    }


def analyze_session_quality(
    session_dir: Path,
    meta: Optional[Dict[str, Any]] = None,
    audit_entry: Optional[Dict[str, Any]] = None,
    is_active: bool = False,
) -> Dict[str, Any]:
    """Full non-destructive quality & suitability audit for a single session directory."""
    meta = meta if meta is not None else _read_meta(session_dir)
    audit = audit_entry if audit_entry is not None else classify_session(session_dir)
    rm = _scan_readings_metrics(session_dir / "readings.csv")
    ev = _scan_events_csv(session_dir / "events.csv")
    edge = _scan_edge_csv(session_dir / "edge.csv")

    incomplete = _is_incomplete_meta(meta, is_active=is_active)
    channels = dict(rm["channels"])
    channels["rfid"] = {
        "present": ev["has_rfid"],
        "valid_count": ev["rfid_event_count"],
        "total_rows": ev["event_count"],
        "valid_fraction": round(ev["rfid_event_count"] / ev["event_count"], 4) if ev["event_count"] > 0 else 0.0,
    }

    cls = audit.get("class", "UNKNOWN")
    is_imported = bool(audit.get("imported"))
    rows = rm["total_rows"]
    q_pct = rm["quality_score"]

    notes: List[str] = []
    if rows == 0:
        notes.append("No valid telemetry rows recorded.")
    if incomplete:
        notes.append("Session shutdown metadata or checksums missing (interrupted/incomplete — non-destructive recovery available).")
    if cls == "VERIFIED_PHYSICAL":
        notes.append("Verified physical device provenance; eligible for history, learning, and evaluation when quality gates pass.")
    elif is_imported:
        notes.append("Imported dataset without verified cryptographic device provenance (never treated as VERIFIED_PHYSICAL).")
    elif cls == "PHYSICAL_UNVERIFIED":
        notes.append("Unverified physical recording; suitable for history and replay, excluded from physical model training.")
    elif cls == "SIMULATION":
        notes.append("Simulated recording (SIMULATED); never physical evidence.")
    elif cls in ("TEST_GENERATED_PHYSICAL", "DEVELOPMENT_RUN"):
        notes.append(f"Excluded from production history ({cls}).")
    elif str(audit.get("reason") or "").startswith("contaminated"):
        notes.append(f"Excluded from every use: {audit['reason']}.")
    else:
        notes.append("Unrecognized or incomplete session provenance.")

    if q_pct < 80.0 and rows > 0:
        notes.append(f"Low core sensor validity ({q_pct}%).")
    if rm["stall_dropout_count"] + ev["stall_events"] > 0:
        notes.append(f"{rm['stall_dropout_count'] + ev['stall_events']} telemetry dropout/stall interval(s) detected.")

    return {
        "session_id": meta.get("session_id") or session_dir.name,
        "classification": cls,
        "imported": is_imported,
        "origin": audit.get("origin", "unknown"),
        "schema": (audit.get("channels") or {}).get("schema", "unknown"),
        "channels": channels,
        "total_rows": rows,
        "corrupt_rows": rm["corrupt_rows"],
        "event_count": ev["event_count"],
        "duration_s": rm["duration_s"] or float(meta.get("duration_s") or 0.0),
        "valid_fraction": rm["valid_fraction"],
        "quality_score": q_pct,
        "estimated_sample_rate_hz": rm["estimated_sample_rate_hz"],
        "missing_nan_gaps": rm["gap_count"],
        "invalid_cells": rm["invalid_cells"],
        "stall_dropout_count": rm["stall_dropout_count"] + ev["stall_events"],
        "incomplete": incomplete,
        "has_vib": rm["has_vib"],
        "has_audio": rm["has_audio"],
        "has_rfid": ev["has_rfid"],
        "has_edge": edge["present"],
        "edge_rows": edge["rows"],
        "suitability_summary": " ".join(notes),
    }


def _build_workspace_entry(session_dir: Path, audit_entry: Dict[str, Any]) -> Dict[str, Any]:
    """Build compact indexable workspace metadata for one session directory."""
    meta = _read_meta(session_dir)
    rm = _scan_readings_metrics(session_dir / "readings.csv")
    ev = _scan_events_csv(session_dir / "events.csv")
    edge = _scan_edge_csv(session_dir / "edge.csv")
    edge = _scan_edge_csv(session_dir / "edge.csv")

    sid = str(meta.get("session_id") or session_dir.name)
    mode = str(meta.get("mode") or audit_entry.get("label") or "UNKNOWN").upper()
    meta_samples = int(meta.get("sample_count") or 0)
    readings_count = rm["total_rows"] if rm["total_rows"] > 0 else meta_samples
    sample_count = meta_samples if meta_samples > 0 else rm["total_rows"]
    duration_s = float(meta.get("duration_s") or 0.0)
    if duration_s <= 0.0 and rm["duration_s"] > 0.0:
        duration_s = rm["duration_s"]

    incomplete = _is_incomplete_meta(meta, is_active=False)
    started_unix = meta.get("started_at_unix")
    if started_unix is None and rm["first_t"] is not None and rm["first_t"] > 1e9:
        started_unix = rm["first_t"]

    return {
        "session_id": sid,
        "dir_name": session_dir.name,
        "path": str(session_dir),
        "mode": mode,
        "started_at_iso": meta.get("started_at_iso"),
        "started_at_unix": started_unix,
        "stopped_at_iso": meta.get("stopped_at_iso"),
        "stopped_at_unix": meta.get("stopped_at_unix"),
        "trigger": meta.get("trigger"),
        "provenance": meta.get("provenance"),
        "config_snapshot": meta.get("config_snapshot") if isinstance(meta.get("config_snapshot"), dict) else {},
        "feature_schema": meta.get("feature_schema") or (audit_entry.get("channels") or {}).get("schema"),
        "checksums": meta.get("checksums") if isinstance(meta.get("checksums"), dict) else {},
        "sample_count": sample_count,
        "readings_count": readings_count,
        "event_count": max(int(meta.get("event_count") or 0), ev["event_count"]),
        "duration_s": round(duration_s, 2),
        "incomplete": incomplete,
        "classification": audit_entry.get("class", "UNKNOWN"),
        "classification_reason": audit_entry.get("reason", ""),
        "imported": bool(audit_entry.get("imported")),
        "origin": audit_entry.get("origin", "unknown"),
        "allowed": audit_entry.get("allowed", {}),
        "has_audio": rm["has_audio"],
        "has_vib": rm["has_vib"],
        "has_rfid": ev["has_rfid"],
        "has_edge": edge["present"],
        "edge_rows": edge["rows"],
        "quality": {
            "valid_fraction": rm["valid_fraction"],
            "quality_score": rm["quality_score"],
            "estimated_sample_rate_hz": rm["estimated_sample_rate_hz"],
            "missing_nan_gaps": rm["gap_count"],
            "stall_dropout_count": rm["stall_dropout_count"] + ev["stall_events"],
            "channels": {
                k: v["present"] for k, v in rm["channels"].items()
            } | {"rfid": ev["has_rfid"]},
        },
    }


class RecordingWorkspace:
    """Fast indexed workspace for browsing, annotating, recovering, comparing, importing, and exporting recordings."""

    def __init__(
        self,
        recorder: Any,
        index_path: Optional[Path] = None,
        annotations_path: Optional[Path] = None,
    ) -> None:
        self.recorder = recorder
        self._lock = threading.RLock()
        self._explicit_index = Path(index_path) if index_path else None
        self._explicit_annotations = Path(annotations_path) if annotations_path else None
        self._index_cache: Optional[Dict[str, Any]] = None
        self._index_mtime_ns: Optional[int] = None
        self._ann_cache: Optional[Dict[str, Any]] = None
        self._ann_mtime_ns: Optional[int] = None
        self._warm_key: Any = None
        self._warm_at: float = 0.0
        self._warm_list: Optional[List[Dict[str, Any]]] = None

    def _dirs(self) -> List[Path]:
        if hasattr(self.recorder, "all_dirs"):
            return list(self.recorder.all_dirs())
        return [Path(self.recorder.base_dir)]

    def _write_dir(self) -> Path:
        return self.recorder.write_dir() if hasattr(self.recorder, "write_dir") else Path(self.recorder.base_dir)

    def _is_repo_workspace(self) -> bool:
        return any(_is_under(d, _REPO_ROOT) for d in self._dirs())

    def _index_path(self) -> Path:
        if self._explicit_index is not None:
            return self._explicit_index
        if self._is_repo_workspace():
            return storage_paths.recording_metadata_store("recording_index.json")
        return Path(self.recorder.base_dir).parent / ".torqva_recording_index.json"

    def _annotations_path(self) -> Path:
        if self._explicit_annotations is not None:
            return self._explicit_annotations
        if self._is_repo_workspace():
            return storage_paths.recording_metadata_store("recording_annotations.json")
        return Path(self.recorder.base_dir).parent / ".torqva_recording_annotations.json"

    def _load_index(self) -> Dict[str, Any]:
        p = self._index_path()
        try:
            st_ns = p.stat().st_mtime_ns
        except OSError:
            st_ns = None
        if self._index_cache is None or self._index_mtime_ns != st_ns:
            self._index_cache = load_recording_index(p)
            self._index_mtime_ns = st_ns
        return self._index_cache

    def _save_index(self, data: Dict[str, Any]) -> None:
        self._index_cache = data
        p = self._index_path()
        if write_json_atomic(p, data, prefix="recording_index."):
            try:
                self._index_mtime_ns = p.stat().st_mtime_ns
            except OSError:
                self._index_mtime_ns = None

    def _load_annotations(self) -> Dict[str, Dict[str, Any]]:
        p = self._annotations_path()
        try:
            st_ns = p.stat().st_mtime_ns
        except OSError:
            st_ns = None
        if self._ann_cache is None or self._ann_mtime_ns != st_ns:
            loaded: Dict[str, Dict[str, Any]] = {}

            def apply(raw: Dict[str, Any]) -> None:
                entries = raw.get("sessions") if isinstance(raw.get("sessions"), dict) else raw
                loaded.update({k: v for k, v in entries.items() if isinstance(v, dict)})

            # the operator's only copy: a damaged file is kept aside, a locked one is never written over (snapshots.load_json_store)
            problem = load_json_store(p, apply)
            self._ann_cache = loaded
            self._ann_mtime_ns = None if problem and p.exists() else st_ns        # unreadable for now: try again on the next use
        return self._ann_cache

    def _save_annotations(self, data: Dict[str, Dict[str, Any]]) -> None:
        self._ann_cache = data
        self._warm_list = None
        p = self._annotations_path()
        if write_json_atomic(p, data, prefix="recording_annotations.", indent=2):
            try:
                self._ann_mtime_ns = p.stat().st_mtime_ns
            except OSError:
                self._ann_mtime_ns = None
            return
        self._ann_cache = None                                 # show what is stored, not what could not be stored
        raise OSError("the change could not be saved (disk full, read-only or in use); the stored annotations are unchanged")

    def list_indexed_sessions(self, force_refresh: bool = False) -> List[Dict[str, Any]]:
        """Return all sessions across indexed directories using incremental stat checks (<20ms warm)."""
        with self._lock:
            dirs = self._dirs()
            active_sid = getattr(self.recorder, "active_session_id", None)
            annotations = self._load_annotations()
            base_mtimes: List[Tuple[str, int]] = []
            for base in dirs:
                try:
                    st = base.stat()
                    base_mtimes.append((str(base), st.st_mtime_ns))
                except OSError:
                    pass
            warm_key = (tuple(base_mtimes), self._ann_mtime_ns, active_sid)
            now_m = time.monotonic()
            if (
                not force_refresh
                and self._warm_list is not None
                and self._warm_key == warm_key
                and (now_m - self._warm_at) < 2.0
            ):
                out = [dict(item) for item in self._warm_list]
                if active_sid:                       # the warm list is reused while recording; only the active entry's live counters are refreshed
                    start_wall = getattr(self.recorder, "start_wall", None) or time.time()
                    live_cnt = int(getattr(self.recorder, "sample_count", 0))
                    for ws in out:
                        if ws.get("session_id") == active_sid or ws.get("id") == active_sid:
                            ws.update({"active": True, "incomplete": False, "sample_count": live_cnt, "readings_count": live_cnt,
                                       "event_count": int(getattr(self.recorder, "event_count", 0)),
                                       "duration_s": round(max(0.0, time.time() - start_wall), 1)})
                return out

            dir_entries: List[Tuple[str, List[os.DirEntry]]] = []
            for base in dirs:
                if not base.is_dir():
                    continue
                try:
                    base_res = str(base.resolve())
                    subdirs = sorted(
                        (e for e in os.scandir(base) if e.is_dir()),
                        key=lambda e: e.name,
                        reverse=True,
                    )
                    dir_entries.append((base_res, subdirs))
                except OSError:
                    continue

            idx = self._load_index()
            entries = idx.setdefault("entries", {})
            dirty = False
            skipped = False
            seen_ids: set[str] = set()
            results: List[Dict[str, Any]] = []

            flat_items = [(base_res, entry) for base_res, subdirs in dir_entries for entry in subdirs]
            stats_list = batch_dir_file_stats([entry.path for _, entry in flat_items])

            for (base_res, entry), stats in zip(flat_items, stats_list):
                if "session.json" not in stats and "readings.csv" not in stats:
                    continue
                key = os.path.join(base_res, entry.name)
                cached = entries.get(key)
                is_active = bool(active_sid and entry.name == active_sid)

                if (
                    not force_refresh
                    and not is_active
                    and isinstance(cached, dict)
                    and cached.get("stats") == stats
                    and isinstance(cached.get("audit"), dict)
                    and isinstance(cached.get("workspace"), dict)
                ):
                    ws = dict(cached["workspace"])
                else:
                    d_path = Path(entry.path)
                    try:
                        audit_entry = (
                            cached["audit"]
                            if (not force_refresh and not is_active and isinstance(cached, dict) and cached.get("stats") == stats and isinstance(cached.get("audit"), dict))
                            else classify_session(d_path)
                        )
                        ws = _build_workspace_entry(d_path, audit_entry)
                    except OSError:                            # a file replaced or locked while being read (a save or another import in progress)
                        skipped = True                         # this session is read again on the next request; the others are listed now
                        continue
                    if not is_active:
                        entries[key] = {"stats": stats, "audit": audit_entry, "workspace": ws}
                        dirty = True

                sid = str(ws.get("session_id") or entry.name)
                if sid in seen_ids:
                    continue
                seen_ids.add(sid)

                if is_active:
                    start_wall = getattr(self.recorder, "start_wall", None) or time.time()
                    live_cnt = int(getattr(self.recorder, "sample_count", 0))
                    ws["active"] = True
                    ws["incomplete"] = False
                    ws["sample_count"] = live_cnt
                    ws["readings_count"] = live_cnt
                    ws["event_count"] = int(getattr(self.recorder, "event_count", 0))
                    ws["duration_s"] = round(max(0.0, time.time() - start_wall), 1)
                else:
                    ws["active"] = False

                ann = annotations.get(sid) or {}
                rec_info = ann.get("recovery") if isinstance(ann.get("recovery"), dict) else None
                recovered = bool(ann.get("recovered") or (rec_info and rec_info.get("recovered")))
                if recovered and rec_info:
                    rc = int(rec_info.get("recovered_sample_count") or 0)
                    if ws.get("readings_count", 0) == 0 and rc > 0:
                        ws["readings_count"] = rc
                        ws["sample_count"] = rc
                ws["recovered"] = recovered
                ws["recovery"] = rec_info
                ws["annotations"] = {
                    "notes": ann.get("notes", ""),
                    "tags": list(ann.get("tags") or []),
                    "experiment_template": ann.get("experiment_template"),
                    "experiment_params": ann.get("experiment_params") or {},
                    "fault_label": ann.get("fault_label") or "",
                    "severity_label": ann.get("severity_label") or "",
                    "suitability_notes": ann.get("suitability_notes") or "",
                    "updated_at_iso": ann.get("updated_at_iso"),
                    "updated_by": ann.get("updated_by"),
                }
                results.append(ws)

            if dirty:
                self._save_index(idx)

            results.sort(key=lambda s: (float(s.get("started_at_unix") or 0.0), str(s.get("session_id") or "")), reverse=True)
            if active_sid is None and not skipped:
                self._warm_key = warm_key
                self._warm_at = time.monotonic()
                self._warm_list = [dict(item) for item in results]
            return results

    def get_templates(self) -> List[Dict[str, Any]]:
        return [dict(t) for t in EXPERIMENT_TEMPLATES]

    def resolve_session_dir(self, session_id: str) -> Optional[Path]:
        if not validate_session_id(session_id):
            return None
        if hasattr(self.recorder, "resolve_session_dir"):
            return self.recorder.resolve_session_dir(session_id)
        for base in self._dirs():
            cand = base / session_id
            if cand.is_dir():
                return cand
        return None

    def get_session_quality(self, session_id: str) -> Optional[Dict[str, Any]]:
        d = self.resolve_session_dir(session_id)
        if d is None:
            return None
        is_active = getattr(self.recorder, "active_session_id", None) == session_id
        if is_active:
            if getattr(self.recorder, "_readings_file", None):
                self.recorder._readings_file.flush()
            if getattr(self.recorder, "_events_file", None):
                self.recorder._events_file.flush()
        with self._lock:
            ann = self._load_annotations().get(session_id) or {}
        q = analyze_session_quality(d, is_active=is_active)
        rec = ann.get("recovery") if isinstance(ann.get("recovery"), dict) else None
        q["recovered"] = bool(ann.get("recovered") or (rec and rec.get("recovered")))
        q["recovery"] = rec
        return q

    def annotate_session(self, session_id: str, payload: Dict[str, Any], operator: str = "operator") -> Dict[str, Any]:
        d = self.resolve_session_dir(session_id)
        if d is None:
            raise FileNotFoundError(f"Session {session_id} not found")
        with self._lock:
            anns = self._load_annotations()
            cur = dict(anns.get(session_id) or {})

            if "notes" in payload and payload["notes"] is not None:
                cur["notes"] = str(payload["notes"])[:4000]
            if "tags" in payload and payload["tags"] is not None:
                raw_tags = payload["tags"]
                if isinstance(raw_tags, str):
                    raw_tags = [t.strip() for t in raw_tags.split(",")]
                clean_tags: List[str] = []
                for t in raw_tags[:24]:
                    ts = str(t).strip()[:40]
                    if ts and ts not in clean_tags:
                        clean_tags.append(ts)
                cur["tags"] = clean_tags
            if "experiment_template" in payload:
                tpl = payload["experiment_template"]
                if tpl is not None and tpl != "" and tpl not in _TEMPLATE_IDS:
                    raise ValueError(f"Unknown experiment template: {tpl}")
                cur["experiment_template"] = tpl or None
            if "experiment_params" in payload and payload["experiment_params"] is not None:
                if not isinstance(payload["experiment_params"], dict) or len(payload["experiment_params"]) > 40:
                    raise ValueError("experiment_params must be a dictionary with at most 40 keys")
                cur["experiment_params"] = dict(payload["experiment_params"])
            if "fault_label" in payload and payload["fault_label"] is not None:
                cur["fault_label"] = str(payload["fault_label"]).strip()[:80]
            if "severity_label" in payload and payload["severity_label"] is not None:
                cur["severity_label"] = str(payload["severity_label"]).strip()[:40]
            if "suitability_notes" in payload and payload["suitability_notes"] is not None:
                cur["suitability_notes"] = str(payload["suitability_notes"]).strip()[:1000]

            cur["updated_at_iso"] = datetime.now(timezone.utc).isoformat()
            cur["updated_by"] = operator
            anns[session_id] = cur
            self._save_annotations(anns)
            return {"ok": True, "session_id": session_id, "annotations": cur}

    def recover_session(self, session_id: str, operator: str = "operator") -> Dict[str, Any]:
        """Non-destructively inspect an incomplete session and persist recovery summary in annotations store."""
        d = self.resolve_session_dir(session_id)
        if d is None:
            raise FileNotFoundError(f"Session {session_id} not found")

        meta = _read_meta(d)
        q = analyze_session_quality(d, meta=meta, is_active=(getattr(self.recorder, "active_session_id", None) == session_id))
        readings_sha = _sha256_file(d / "readings.csv")
        events_sha = _sha256_file(d / "events.csv")
        session_sha = _sha256_file(d / "session.json")
        edge_path = d / "edge.csv"
        edge_sha = _sha256_file(edge_path) if edge_path.is_file() else ""

        checksums: Dict[str, str] = {
            "readings_sha256": readings_sha,
            "events_sha256": events_sha,
            "session_sha256": session_sha,
        }
        if edge_sha:
            checksums["edge_sha256"] = edge_sha

        recovery = {
            "recovered": True,
            "recovered_sample_count": q["total_rows"],
            "recovered_event_count": q["event_count"],
            "recovered_edge_count": q.get("edge_rows", 0),
            "skipped_corrupt_rows": q["corrupt_rows"],
            "recovered_duration_s": q["duration_s"],
            "quality_score": q["quality_score"],
            "valid_fraction": q["valid_fraction"],
            "estimated_sample_rate_hz": q["estimated_sample_rate_hz"],
            "checksums": checksums,
            "recovered_at_iso": datetime.now(timezone.utc).isoformat(),
            "recovered_at_unix": time.time(),
            "recovered_by": operator,
            "non_destructive": True,
            "note": "Original session files on disk were not modified; recovery summary stored in recording_annotations.json.",
        }

        with self._lock:
            anns = self._load_annotations()
            cur = dict(anns.get(session_id) or {})
            cur["recovered"] = True
            cur["recovered_sample_count"] = q["total_rows"]
            cur["recovery"] = recovery
            anns[session_id] = cur
            self._save_annotations(anns)

        return {"ok": True, "session_id": session_id, "recovery": recovery, "quality": q}

    def query_workspace(
        self,
        *,
        q: str = "",
        mode: str = "",
        classification: str = "",
        origin: str = "",
        fault: str = "",
        tag: str = "",
        template: str = "",
        has_audio: Optional[bool] = None,
        has_vib: Optional[bool] = None,
        has_rfid: Optional[bool] = None,
        incomplete: Optional[bool] = None,
        quality_min: Optional[float] = None,
        sort_by: str = "started_at_unix",
        sort_dir: str = "desc",
        page: int = 1,
        page_size: int = 25,
    ) -> Dict[str, Any]:
        all_sessions = self.list_indexed_sessions()

        # Build aggregate facets over all indexed sessions
        modes: Dict[str, int] = {}
        classifications: Dict[str, int] = {}
        tags_facet: Dict[str, int] = {}
        templates_facet: Dict[str, int] = {}
        incomplete_count = 0
        recovered_count = 0
        imported_count = 0
        total_points = 0
        ch_counts = {"has_vib": 0, "has_audio": 0, "has_rfid": 0}

        for s in all_sessions:
            m = str(s.get("mode") or "UNKNOWN")
            modes[m] = modes.get(m, 0) + 1
            c = str(s.get("classification") or "UNKNOWN")
            classifications[c] = classifications.get(c, 0) + 1
            if s.get("imported"):
                imported_count += 1
                classifications["IMPORTED"] = classifications.get("IMPORTED", 0) + 1
            if s.get("incomplete"):
                incomplete_count += 1
            if s.get("recovered"):
                recovered_count += 1
            total_points += int(s.get("readings_count") or 0)
            if s.get("has_vib"):
                ch_counts["has_vib"] += 1
            if s.get("has_audio"):
                ch_counts["has_audio"] += 1
            if s.get("has_rfid"):
                ch_counts["has_rfid"] += 1
            ann = s.get("annotations") or {}
            for tg in ann.get("tags") or []:
                tags_facet[tg] = tags_facet.get(tg, 0) + 1
            tpl = ann.get("experiment_template")
            if tpl:
                templates_facet[tpl] = templates_facet.get(tpl, 0) + 1

        # Apply filters
        q_l = q.strip().lower()
        mode_u = mode.strip().upper()
        cls_u = classification.strip().upper()
        origin_l = origin.strip().lower()
        fault_l = fault.strip().lower()
        tag_l = tag.strip().lower()
        tpl_l = template.strip().lower()

        filtered: List[Dict[str, Any]] = []
        for s in all_sessions:
            ann = s.get("annotations") or {}
            if mode_u and str(s.get("mode") or "").upper() != mode_u:
                continue
            if cls_u:
                if cls_u == "IMPORTED":
                    if not s.get("imported"):
                        continue
                elif str(s.get("classification") or "").upper() != cls_u:
                    continue
            if origin_l and str(s.get("origin") or "").lower() != origin_l:
                continue
            if fault_l:
                cfg_fault = str((s.get("config_snapshot") or {}).get("fault") or "").lower()
                ann_fault = str(ann.get("fault_label") or "").lower()
                param_fault = str((ann.get("experiment_params") or {}).get("fault_type") or "").lower()
                if fault_l not in cfg_fault and fault_l not in ann_fault and fault_l not in param_fault:
                    continue
            if tag_l:
                if not any(tag_l == str(t).lower() for t in (ann.get("tags") or [])):
                    continue
            if tpl_l and str(ann.get("experiment_template") or "").lower() != tpl_l:
                continue
            if has_audio is not None and bool(s.get("has_audio")) != has_audio:
                continue
            if has_vib is not None and bool(s.get("has_vib")) != has_vib:
                continue
            if has_rfid is not None and bool(s.get("has_rfid")) != has_rfid:
                continue
            if incomplete is not None and bool(s.get("incomplete")) != incomplete:
                continue
            if quality_min is not None:
                q_score = float((s.get("quality") or {}).get("quality_score") or 0.0)
                if q_score < float(quality_min):
                    continue
            if q_l:
                haystack = " ".join([
                    str(s.get("session_id") or ""),
                    str(s.get("mode") or ""),
                    str(s.get("classification") or ""),
                    str(s.get("origin") or ""),
                    str(s.get("trigger") or ""),
                    str(ann.get("notes") or ""),
                    str(ann.get("fault_label") or ""),
                    str(ann.get("experiment_template") or ""),
                    " ".join(ann.get("tags") or []),
                ]).lower()
                if q_l not in haystack:
                    continue
            filtered.append(s)

        # Sorting
        reverse = str(sort_dir or "desc").lower() != "asc"
        if sort_by == "duration_s":
            filtered.sort(key=lambda s: float(s.get("duration_s") or 0.0), reverse=reverse)
        elif sort_by == "sample_count":
            filtered.sort(key=lambda s: int(s.get("readings_count") or 0), reverse=reverse)
        elif sort_by == "quality_score":
            filtered.sort(key=lambda s: float((s.get("quality") or {}).get("quality_score") or 0.0), reverse=reverse)
        else:
            filtered.sort(key=lambda s: (float(s.get("started_at_unix") or 0.0), str(s.get("session_id") or "")), reverse=reverse)

        # Pagination
        page_size = max(1, min(int(page_size), 100))
        total_filtered = len(filtered)
        total_pages = max(1, (total_filtered + page_size - 1) // page_size)
        page = max(1, min(int(page), total_pages))
        start = (page - 1) * page_size
        page_items = filtered[start:start + page_size]

        return {
            "sessions": page_items,
            "page": page,
            "page_size": page_size,
            "total": total_filtered,
            "total_pages": total_pages,
            "facets": {
                "total_sessions": len(all_sessions),
                "filtered_total": total_filtered,
                "total_points": total_points,
                "incomplete_count": incomplete_count,
                "recovered_count": recovered_count,
                "imported_count": imported_count,
                "modes": modes,
                "classifications": classifications,
                "tags": tags_facet,
                "templates": templates_facet,
                "channels": ch_counts,
                "indexed_dirs": [str(d) for d in self._dirs()],
            },
        }

    def compare_sessions(self, session_ids: Sequence[str], max_points: int = 180) -> Dict[str, Any]:
        if len(session_ids) < 2 or len(session_ids) > 4:
            raise ValueError("Between 2 and 4 session_ids are required for comparison")
        max_points = max(20, min(int(max_points), 500))

        runs: List[Dict[str, Any]] = []
        with self._lock:
            anns = self._load_annotations()

        for sid in session_ids:
            d = self.resolve_session_dir(sid)
            if d is None:
                raise FileNotFoundError(f"Session {sid} not found")
            meta = _read_meta(d)
            audit = classify_session(d)
            ev = _scan_events_csv(d / "events.csv")

            rp = d / "readings.csv"
            raw_points: List[Dict[str, Optional[float]]] = []
            rpm_vals: List[float] = []
            cur_vals: List[float] = []
            tmp_vals: List[float] = []
            pwr_vals: List[float] = []
            vib_vals: List[float] = []
            vib_peaks: List[float] = []
            snd_vals: List[float] = []
            t0: Optional[float] = None
            last_t: Optional[float] = None
            core_ok = 0
            core_tot = 0

            if rp.is_file():
                with open(rp, "r", encoding="utf-8", errors="ignore", newline="") as f:
                    rd = csv.DictReader(f)
                    for row in rd:
                        t_v = _finite_float(row.get("time_s"))
                        if t_v is None:
                            continue
                        if t0 is None:
                            t0 = t_v
                        last_t = t_v
                        t_rel = round(t_v - t0, 3)

                        def _pick(col: str, alt: str, vcol: Optional[str]) -> Optional[float]:
                            nonlocal core_ok, core_tot
                            has_v = vcol is not None and vcol in row
                            ok = (row.get(vcol) == "1") if has_v else True
                            val = _finite_float(row.get(col) if col in row else row.get(alt))
                            if vcol in ("rpm_valid", "current_valid", "voltage_valid", "housing_temp_valid"):
                                core_tot += 1
                                if ok and val is not None:
                                    core_ok += 1
                            return val if ok else None

                        rpm = _pick("rpm[rpm]", "rpm", "rpm_valid")
                        cur = _pick("current[A]", "current", "current_valid")
                        _ = _pick("voltage[V]", "voltage", "voltage_valid")
                        tmp = _pick("housing_temp[C]", "housing_temp", "housing_temp_valid")
                        pwr = _pick("power[W]", "power", "power_valid")
                        vib = _pick("vib_rms[g]", "vib_rms", "vib_rms_valid")
                        vp = _finite_float(row.get("vib_peak[g]")) if (row.get("vib_rms_valid", "1") == "1") else None
                        snd = _pick("sound_dbfs[dBFS]", "sound_dbfs", "sound_valid")

                        if rpm is not None:
                            rpm_vals.append(rpm)
                        if cur is not None:
                            cur_vals.append(cur)
                        if tmp is not None:
                            tmp_vals.append(tmp)
                        if pwr is not None:
                            pwr_vals.append(pwr)
                        if vib is not None:
                            vib_vals.append(vib)
                        if vp is not None:
                            vib_peaks.append(vp)
                        if snd is not None:
                            snd_vals.append(snd)

                        raw_points.append({
                            "t_s": t_rel,
                            "rpm": rpm,
                            "current": cur,
                            "housing_temp": tmp,
                            "vib_rms": vib,
                            "sound_dbfs": snd,
                        })

            step = max(1, -(-len(raw_points) // max_points))
            thinned = raw_points[::step]
            if raw_points and thinned and thinned[-1] is not raw_points[-1] and len(thinned) < max_points:
                thinned.append(raw_points[-1])

            dur = round(max(0.0, (last_t - t0)), 2) if (t0 is not None and last_t is not None and last_t >= t0) else float(meta.get("duration_s") or 0.0)
            avg = lambda xs: round(sum(xs) / len(xs), 3) if xs else None
            mx = lambda xs: round(max(xs), 3) if xs else None
            valid_frac = round(core_ok / core_tot, 4) if core_tot > 0 else (1.0 if raw_points else 0.0)

            stats = {
                "duration_s": dur,
                "sample_count": len(raw_points),
                "event_count": ev["event_count"],
                "rpm_avg": round(sum(rpm_vals) / len(rpm_vals), 1) if rpm_vals else None,
                "rpm_max": round(max(rpm_vals), 1) if rpm_vals else None,
                "temp_max": round(max(tmp_vals), 2) if tmp_vals else None,
                "current_avg": avg(cur_vals),
                "current_max": mx(cur_vals),
                "power_avg": avg(pwr_vals),
                "vib_rms_avg": round(sum(vib_vals) / len(vib_vals), 4) if vib_vals else None,
                "vib_peak": round(max(vib_peaks), 4) if vib_peaks else (round(max(vib_vals), 4) if vib_vals else None),
                "sound_dbfs_avg": round(sum(snd_vals) / len(snd_vals), 2) if snd_vals else None,
                "sound_dbfs_max": round(max(snd_vals), 2) if snd_vals else None,
                "quality_score": round(valid_frac * 100.0, 1),
            }
            ann = anns.get(sid) or {}
            runs.append({
                "session_id": sid,
                "mode": str(meta.get("mode") or audit.get("label") or "UNKNOWN"),
                "classification": audit.get("class", "UNKNOWN"),
                "imported": bool(audit.get("imported")),
                "notes": ann.get("notes", ""),
                "tags": list(ann.get("tags") or []),
                "stats": stats,
                "series": thinned,
            })

        base_stats = runs[0]["stats"]
        for r in runs:
            deltas: Dict[str, Optional[float]] = {}
            for k, val in r["stats"].items():
                bval = base_stats.get(k)
                if val is not None and bval is not None:
                    deltas[k] = round(val - bval, 3)
                else:
                    deltas[k] = None
            r["deltas_vs_baseline"] = deltas

        # Build aligned multi-run time grid for overlay charts
        max_dur = max((r["stats"]["duration_s"] for r in runs), default=0.0)
        grid_n = min(max_points, max((len(r["series"]) for r in runs), default=0))
        aligned_series: List[Dict[str, Any]] = []
        if grid_n > 0:
            idxs = [0 for _ in runs]
            for gi in range(grid_n):
                t_grid = round((max_dur * gi / max(1, grid_n - 1)) if max_dur > 0 else float(gi), 3)
                row_obj: Dict[str, Any] = {"t_s": t_grid}
                for ri, run in enumerate(runs):
                    pts = run["series"]
                    if not pts or t_grid > (run["stats"]["duration_s"] + 1.0):
                        continue
                    idx_p = idxs[ri]
                    while idx_p + 1 < len(pts) and abs((pts[idx_p + 1]["t_s"] or 0.0) - t_grid) <= abs((pts[idx_p]["t_s"] or 0.0) - t_grid):
                        idx_p += 1
                    idxs[ri] = idx_p
                    pt = pts[idx_p]
                    row_obj[f"s{ri}_rpm"] = pt["rpm"]
                    row_obj[f"s{ri}_current"] = pt["current"]
                    row_obj[f"s{ri}_temp"] = pt["housing_temp"]
                    row_obj[f"s{ri}_vib"] = pt["vib_rms"]
                aligned_series.append(row_obj)

        return {
            "baseline_session_id": runs[0]["session_id"],
            "sessions": runs,
            "aligned_series": aligned_series,
        }

    def _validate_readings_csv(self, csv_text: str) -> Tuple[List[str], int, Optional[float], Optional[float]]:
        try:
            return self._parse_readings_csv(csv_text)
        except csv.Error as e:
            raise ValueError(f"readings.csv is not a readable CSV file: {e}") from e

    def _parse_readings_csv(self, csv_text: str) -> Tuple[List[str], int, Optional[float], Optional[float]]:
        if not csv_text or not csv_text.strip():
            raise ValueError("readings.csv is empty")
        rd = csv.reader(io.StringIO(csv_text))
        header = next(rd, None)
        if not header:
            raise ValueError("readings.csv is missing a header row")
        hdr_set = set(header)
        if "time_s" not in hdr_set or ("rpm[rpm]" not in hdr_set and "rpm" not in hdr_set):
            raise ValueError("readings.csv must include 'time_s' and 'rpm' (or 'rpm[rpm]') columns")
        t_idx = header.index("time_s")
        row_count = 0
        first_t: Optional[float] = None
        last_t: Optional[float] = None
        for row in rd:
            if not row:
                continue
            t_v = _finite_float(row[t_idx]) if t_idx < len(row) else None
            if t_v is not None:
                row_count += 1
                if first_t is None:
                    first_t = t_v
                last_t = t_v
        if row_count == 0:
            raise ValueError("readings.csv contains no valid telemetry rows with numeric time_s")
        return header, row_count, first_t, last_t

    def _allocate_import_id(self, name_hint: str, mode: str) -> str:
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        slug = re.sub(r"[^A-Za-z0-9_-]+", "_", name_hint or "imported").strip("_")[:32] or "imported"
        mode_l = re.sub(r"[^a-z]+", "", (mode or "physical").lower()) or "physical"
        base_id = f"{ts}_imp_{slug}_{mode_l}"
        cand = base_id
        n = 1
        while True:
            try:
                (self._write_dir() / cand).mkdir(parents=True)          # creating it reserves it: two imports in the same second never share one
                return cand
            except FileExistsError:
                n += 1
                cand = f"{base_id}_{n}"

    def _finalize_import(
        self,
        *,
        readings_text: str,
        events_text: Optional[str],
        edge_text: Optional[str] = None,
        name: str,
        mode: str,
        notes: str,
        tags: Optional[Sequence[str]] = None,
        experiment_template: Optional[str] = None,
        source_meta: Optional[Dict[str, Any]] = None,
        operator: str = "operator",
    ) -> Dict[str, Any]:
        header, row_count, first_t, last_t = self._validate_readings_csv(readings_text)
        mode_u = str(mode or "PHYSICAL").upper()
        if mode_u not in ("PHYSICAL", "SIMULATION"):
            mode_u = "PHYSICAL"

        sid = self._allocate_import_id(name, mode_u)
        target_dir = self._write_dir() / sid
        try:
            meta = self._write_import(target_dir, sid, readings_text=readings_text, events_text=events_text, edge_text=edge_text, name=name, mode_u=mode_u,
                                      header=header, row_count=row_count, first_t=first_t, last_t=last_t, source_meta=source_meta, operator=operator)
            if not write_json_atomic(target_dir / "session.json", meta, prefix="session."):
                raise OSError(f"the imported session could not be saved ({sid})")
        except BaseException:
            shutil.rmtree(target_dir, ignore_errors=True)             # this directory was created by this import: a failed one leaves nothing
            raise

        clean_tags = list(tags or [])
        if "imported" not in [t.lower() for t in clean_tags]:
            clean_tags.append("imported")
        if notes or clean_tags or experiment_template:
            self.annotate_session(
                sid,
                {
                    "notes": notes or "",
                    "tags": clean_tags,
                    "experiment_template": experiment_template,
                },
                operator=operator,
            )

        sessions = self.list_indexed_sessions(force_refresh=True)
        entry = next((s for s in sessions if s["session_id"] == sid), None)
        return {"ok": True, "session_id": sid, "session": entry}

    def _write_import(self, target_dir: Path, sid: str, *, readings_text: str, events_text: Optional[str], edge_text: Optional[str], name: str, mode_u: str,
                      header: List[str], row_count: int, first_t: Optional[float], last_t: Optional[float], source_meta: Optional[Dict[str, Any]],
                      operator: str) -> Dict[str, Any]:
        """The data files of one import into its reserved directory; returns the session.json content, which the caller writes last."""

        readings_text = _defuse_formulas(readings_text)                  # before the checksums: they describe the stored copy
        events_text = _defuse_formulas(events_text) if events_text else events_text
        edge_text = _defuse_formulas(edge_text) if edge_text else edge_text

        readings_path = target_dir / "readings.csv"
        readings_path.write_text(readings_text, encoding="utf-8", newline="")

        events_path = target_dir / "events.csv"
        if events_text and events_text.strip():
            events_path.write_text(events_text, encoding="utf-8", newline="")
            ev_count = max(0, len(events_text.strip().splitlines()) - 1)
        else:
            made = io.StringIO()                                        # the name is the uploader's text: quoted, so it cannot add cells or rows
            csv.writer(made, lineterminator="\n").writerows([["time_s", "timestamp_iso", "event_type", "level", "details"],
                                                            ["0.000", datetime.now(timezone.utc).isoformat(), "DATASET_IMPORTED", "INFO", f"Imported dataset ({name})"]])
            events_path.write_text(made.getvalue(), encoding="utf-8")
            ev_count = 1

        checksums = {
            "readings_sha256": _sha256_file(readings_path),
            "events_sha256": _sha256_file(events_path),
        }
        if edge_text and edge_text.strip():
            edge_path = target_dir / "edge.csv"
            edge_path.write_text(edge_text, encoding="utf-8", newline="")
            checksums["edge_sha256"] = _sha256_file(edge_path)

        now_iso = datetime.now(timezone.utc).isoformat()
        now_unix = time.time()
        dur = round(max(0.0, last_t - first_t), 2) if (first_t is not None and last_t is not None and last_t >= first_t) else 0.0
        channels = _channel_info(header, source_meta or {})

        meta = {
            "session_id": sid,
            "mode": mode_u,
            "started_at_iso": (source_meta or {}).get("started_at_iso") or now_iso,
            "started_at_unix": (source_meta or {}).get("started_at_unix") or (first_t if first_t and first_t > 1e9 else now_unix),
            "stopped_at_iso": (source_meta or {}).get("stopped_at_iso") or now_iso,
            "stopped_at_unix": (source_meta or {}).get("stopped_at_unix") or now_unix,
            "trigger": "import",
            "imported": True,
            "provenance": {
                "origin": "imported",
                "device_id": None,
                "firmware": None,
                "transport": "import",
                "handshake": False,
                "imported_from": name,
                "imported_by": operator,
                "imported_at_iso": now_iso,
            },
            "config_snapshot": (source_meta or {}).get("config_snapshot") or {},
            "feature_schema": "torqva-csv-v2" if channels["schema"] == "csv_v2" else "torqva-csv-v1",
            "sample_count": row_count,
            "event_count": ev_count,
            "duration_s": dur,
            "checksums": checksums,
        }
        return meta

    def import_upload(
        self,
        raw_bytes: bytes,
        filename: str,
        *,
        name: str = "",
        mode: str = "PHYSICAL",
        notes: str = "",
        tags: Optional[Sequence[str]] = None,
        experiment_template: Optional[str] = None,
        operator: str = "operator",
    ) -> Dict[str, Any]:
        if not raw_bytes:
            raise ValueError("Uploaded file is empty")
        if len(raw_bytes) > MAX_IMPORT_ZIP_BYTES:
            raise ValueError("Uploaded file exceeds 25 MB limit")

        fname_l = (filename or "").lower()
        is_zip = fname_l.endswith(".zip") or raw_bytes[:2] == b"PK"

        readings_text: Optional[str] = None
        events_text: Optional[str] = None
        edge_text: Optional[str] = None
        source_meta: Optional[Dict[str, Any]] = None

        if is_zip:
            try:
                with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as z:
                    total_uncomp = 0
                    members = z.infolist()
                    for info in members:
                        if info.is_dir():
                            continue
                        if ".." in info.filename or info.filename.startswith("/") or info.filename.startswith("\\"):
                            raise ValueError("Unsafe path inside ZIP archive")
                        total_uncomp += info.file_size
                        if total_uncomp > MAX_IMPORT_UNCOMPRESSED_BYTES:
                            raise ValueError("Uncompressed ZIP content exceeds 50 MB limit")

                    by_base = {Path(info.filename).name.lower(): info for info in members if not info.is_dir()}
                    if "readings.csv" in by_base:
                        readings_text = _read_member(z, by_base["readings.csv"])
                    else:
                        csv_cands = [
                            info for info in members
                            if not info.is_dir()
                            and info.filename.lower().endswith(".csv")
                            and Path(info.filename).name.lower() not in ("events.csv", "edge.csv")
                            and "events" not in info.filename.lower()
                            and "edge" not in info.filename.lower()
                        ]
                        if csv_cands:
                            readings_text = _read_member(z, csv_cands[0])

                    if "events.csv" in by_base:
                        events_text = _read_member(z, by_base["events.csv"])
                    if "edge.csv" in by_base:
                        edge_text = _read_member(z, by_base["edge.csv"])
                    if "session.json" in by_base:
                        try:
                            parsed = json.loads(_read_member(z, by_base["session.json"]))
                            if isinstance(parsed, dict):
                                source_meta = _clean_meta(parsed)
                        except (ValueError, RecursionError):
                            source_meta = None
            except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError) as exc:    # damaged, encrypted or unsupported member
                raise ValueError(f"Invalid ZIP archive: {exc}") from exc
        else:
            readings_text = raw_bytes.decode("utf-8", errors="replace")

        if not readings_text:
            raise ValueError("Archive does not contain a readings.csv file")

        resolved_mode = mode or ((source_meta or {}).get("mode") if source_meta else "PHYSICAL") or "PHYSICAL"
        resolved_name = name or Path(filename or "imported").stem
        return self._finalize_import(
            readings_text=readings_text,
            events_text=events_text,
            edge_text=edge_text,
            name=resolved_name,
            mode=resolved_mode,
            notes=notes,
            tags=tags,
            experiment_template=experiment_template,
            source_meta=source_meta,
            operator=operator,
        )

    def import_json_payload(self, payload: Dict[str, Any], operator: str = "operator") -> Dict[str, Any]:
        readings_csv = str(payload.get("readings_csv") or "")
        events_csv = payload.get("events_csv")
        edge_csv = payload.get("edge_csv")
        return self._finalize_import(
            readings_text=readings_csv,
            events_text=str(events_csv) if events_csv is not None else None,
            edge_text=str(edge_csv) if edge_csv is not None else None,
            name=str(payload.get("name") or "imported_json"),
            mode=str(payload.get("mode") or "PHYSICAL"),
            notes=str(payload.get("notes") or ""),
            tags=payload.get("tags"),
            experiment_template=payload.get("experiment_template"),
            source_meta=None,
            operator=operator,
        )

    def stream_session_json(self, session_id: str) -> Optional[Iterator[bytes]]:
        """The JSON export of one session: metadata, quality, annotations and the COMPLETE telemetry (every recorded row and event), streamed in chunks."""
        d = self.resolve_session_dir(session_id)
        if d is None:
            return None
        telemetry = self.recorder.stream_session_json_telemetry(session_id)
        if telemetry is None:
            return None
        meta = _read_meta(d)
        quality = self.get_session_quality(session_id)
        with self._lock:
            ann = self._load_annotations().get(session_id) or {}
        head = json.dumps({"session_id": session_id, "meta": meta, "quality": quality, "annotations": ann}, separators=(",", ":"), allow_nan=False, default=str)

        def _gen() -> Iterator[bytes]:
            yield (head[:-1] + ',"telemetry":').encode("utf-8")
            for chunk in telemetry:
                yield chunk.encode("utf-8")
            yield b"}"

        return _gen()
