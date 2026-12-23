"""TORQVA Telemetry & Event Session Recorder.

Records live physical and simulated telemetry to disk in crash-safe CSV format.
Sessions are stored under `sessions/<date_mode>/` containing:
- readings.csv: time_s, signals with units in headers, and explicit per-value quality flags
- events.csv: timestamps, event categories, severity levels, and details
- session.json: session metadata, config snapshot, and SHA-256 checksums of CSV files.

Auto-starts on first motor drive command or via explicit operator start.
"""
from __future__ import annotations

import csv
import re
import shutil
import hashlib
import io
import json
import logging
import math
import os
import queue
import tempfile
import threading
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence

from torqva import storage_paths
from torqva.intelligence.snapshots import write_json_atomic

_REPO_ROOT = Path(__file__).resolve().parents[3]
_ABSOLUTE_TIME = 1e9          # device frames are stamped with Unix time; the simulator stamps seconds since its start


def device_config_snapshot(snap: Dict[str, Any]) -> Dict[str, Any]:
    """Recording context from a device status snapshot: firmware build fingerprints, the device-confirmed runtime configuration, supply profile
    and calibration identity. Fields the device has not reported stay empty (never guessed)."""
    build = snap.get("device_build") if isinstance(snap.get("device_build"), dict) else {}
    runtime_cfg = snap.get("config") if isinstance(snap.get("config"), dict) else {}
    supply = build.get("supply_profile") if build.get("supply_profile") in ("12V", "20V") else None
    return {
        "device_build": build,
        "runtime_config": runtime_cfg,
        "supply_profile": supply,
        "calibration_id": f"{build.get('src')}:cfg{runtime_cfg.get('device_version')}" if build.get("src") and runtime_cfg.get("confirmed") else None,
    }
_BACKEND_ROOT = Path(__file__).resolve().parents[2]


def _num(v: Any) -> Optional[float]:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _cells_to_numbers(cells: Sequence[str], width: int) -> List[Optional[float]]:
    """One recorded row as numbers: a blank, unparsable or non-finite cell is None (never a made-up value, and never a NaN that would make the JSON invalid)."""
    out: List[Optional[float]] = []
    for cell in cells[:width]:
        try:
            v = float(cell) if cell != "" else None
        except ValueError:
            v = None
        out.append(v if v is None or math.isfinite(v) else None)
    return out


_JSON_NUMBER = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?")


def _cell_json(cell: str) -> str:
    """One recorded cell as a JSON value: a plain decimal is passed through exactly as recorded; blank, unparsable or non-finite is null; anything else (exponent, leading zero) is parsed."""
    if cell == "":
        return "null"
    if _JSON_NUMBER.fullmatch(cell):
        return cell
    v = _cells_to_numbers([cell], 1)[0]
    return "null" if v is None else repr(v)


def _read_session_events(d: Path, t0: Optional[float], epoch: bool, limit: Optional[int] = None) -> List[Dict[str, Any]]:
    """The recorded events of one session directory. ``epoch``: the readings carry wall-clock stamps, so events are put on the readings' axis (seconds from ``t0``)."""
    events: List[Dict[str, Any]] = []
    ep = d / "events.csv"
    if not ep.is_file():
        return events
    with open(ep, "r", encoding="utf-8", newline="") as f:
        for i, row in enumerate(csv.DictReader(f)):
            if limit is not None and i >= limit:
                break
            et = _num(row.get("time_s"))
            if epoch:
                try:
                    et = round(datetime.fromisoformat(row.get("timestamp_iso") or "").timestamp() - t0, 3)       # events carry an ISO wall time too: put them on the readings' axis
                except ValueError:
                    pass
            if et is not None and not math.isfinite(et):
                et = None
            events.append({"time_s": et, "type": row.get("event_type"), "level": row.get("level"), "details": row.get("details")})
    return events


READINGS_HEADER = [
    "time_s",
    "rpm[rpm]",
    "rpm_valid",
    "current[A]",
    "current_valid",
    "voltage[V]",
    "voltage_valid",
    "power[W]",
    "power_valid",
    "housing_temp[C]",
    "housing_temp_valid",
    "duty[%]",
    "duty_valid",
    "vib_rms[g]",
    "vib_rms_valid",
    "score",
    "score_status",
    "sound_dbfs[dBFS]",
    "sound_rms",
    "sound_dom_freq[Hz]",
    "sound_centroid[Hz]",
    "sound_valid",
    "comm_interruptions",
    "accel_x[g]",
    "accel_y[g]",
    "accel_z[g]",
    "accel_mag[g]",
    "accel_valid",
    "dyn_accel[g]",
    "vib_peak[g]",
    "vib_crest",
    "vib_dom_freq[Hz]",
    "vib_o1[g]",
    "vib_o2[g]",
    "vib_o3[g]",
    "vib_fs[Hz]",
    "setpoint[rpm]",
    "setpoint_valid",
    # INMP441 frame detail (appended; readers use header names). Uncalibrated relative values, recorded only while the audio frame is fresh.
    "sound_peak",
    "sound_crest",
    "sound_band_low[%]",
    "sound_band_mid[%]",
    "sound_band_high[%]",
    "sound_clipping",
    "sound_quality",
]

EVENTS_HEADER = [
    "time_s",
    "timestamp_iso",
    "event_type",
    "level",
    "details",
]


log = logging.getLogger("torqva.recording")


def _sha256_file(path: Path) -> str:
    return _sha256_and_lines(path)[0]


def _sha256_and_lines(path: Path) -> tuple[str, int]:
    """Checksum and number of complete lines in one pass (a recorded row never contains a line break)."""
    if not path.is_file():
        return "", 0
    h, lines = hashlib.sha256(), 0
    with open(path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
            lines += chunk.count(b"\n")
    return h.hexdigest(), lines


class _ReadingsFileProxy:
    """Thread-safe proxy so external flush() calls drain the background writer queue before reading."""

    def __init__(self, fh, recorder: "SessionRecorder") -> None:
        self._fh = fh
        self._rec = recorder

    def flush(self) -> None:
        self._rec._drain_readings()

    def fileno(self) -> int:
        return self._fh.fileno()

    def close(self) -> None:
        self._fh.close()


class SessionRecorder:
    MAX_WRITE_QUEUE = 4096

    def __init__(self, base_dir: Path | str | None = None, extra_dirs: Optional[Sequence[Path | str]] = None) -> None:
        # An explicit directory wins; otherwise TORQVA_SESSIONS_DIR (keeps a review or test backend's recordings out of the real folder); otherwise
        # ./sessions, which is relative to the working directory.
        self._explicit_base_dir = base_dir is not None
        self._explicit_extra_dirs = [Path(d) for d in extra_dirs] if extra_dirs is not None else None
        self.base_dir = Path(base_dir if base_dir is not None else (os.environ.get("TORQVA_SESSIONS_DIR") or "sessions"))
        self._default_base_dir = None if (base_dir is not None or os.environ.get("TORQVA_SESSIONS_DIR")) else self.base_dir
        # A relocated data root is known from the start (an environment variable), so an isolated instance never even lists ./sessions: reading a real session there
        # writes into it (report.html, annotations). Without one, the folder is decided at the first write (write_dir), after main.py has registered the real root.
        if self._default_base_dir is not None and os.environ.get("TORQVA_DATA_DIR"):
            self.write_dir()
        self.active_provenance: Dict[str, Any] = {}
        self.active_trigger: Optional[str] = None
        self._idle_since: Optional[float] = None
        # Called at session start with the mode; returns the provenance block stored in session.json (device id, firmware, origin, transport, handshake).
        self.provenance_provider = None
        self.active_session_id: Optional[str] = None
        self.active_mode: Optional[str] = None
        self.active_dir: Optional[Path] = None
        self.start_wall: Optional[float] = None
        self.config_snapshot: Dict[str, Any] = {}
        self._raw_readings_file = None
        self._readings_file = None
        self._readings_writer = None
        self._events_file = None
        self._events_writer = None
        self._edge_file = None                       # optional Edge Neural AI sidecar (edge.csv): created only in a session whose device reports Edge AI frames
        self._edge_writer = None
        self.sample_count: int = 0
        self.event_count: int = 0
        self.rejected_foreign_rows: int = 0          # rows on a different clock from the session's first row (simulator rows into a device recording, or the reverse)
        self._clock_kind: Optional[str] = None
        self._last_flush_wall: float = 0.0
        self._workspace = None
        self._write_q: Optional[queue.SimpleQueue] = None
        self._write_thread: Optional[threading.Thread] = None
        self._write_io_lock = threading.Lock()
        self._writer_active = False
        # _life serializes start and stop. It is held while the writer drains (seconds on a stalled disk), so nothing on the telemetry or command path waits for
        # it: record_reading and record_event never take it, and a drive command waits at most LIFE_WAIT_S for it. _ev_mu protects the events file only.
        self._life = threading.RLock()
        self._ev_mu = threading.Lock()
        self.rows_dropped = 0                        # rows refused because the write queue was full (a disk that cannot keep up)
        self.write_errors = 0
        self.last_error: Optional[str] = None        # the most recent storage problem; cleared by the next recording that starts

    def write_dir(self) -> Path:
        """Where a new recording goes. Only the application (backend/main.py) records into its ./sessions; a script or probe that configured no storage gets a throw-away folder."""
        if self._default_base_dir is not None and self.base_dir == self._default_base_dir:
            other = storage_paths.recordings_dir()
            if other is not None:
                self.base_dir = other
        return Path(self.base_dir)

    def all_dirs(self) -> List[Path]:
        """Primary write directory plus any distinct read-only legacy/workspace session directories."""
        primary = Path(self.base_dir)
        out: List[Path] = [primary]
        seen = {str(primary.resolve())}

        candidates: List[Path] = []
        if self._explicit_extra_dirs is not None:
            candidates.extend(self._explicit_extra_dirs)
        elif not self._explicit_base_dir and not os.environ.get("TORQVA_SESSIONS_DIR"):
            repo_sessions = _REPO_ROOT / "sessions"
            backend_sessions = _BACKEND_ROOT / "sessions"
            primary_res = primary.resolve()
            if primary_res == repo_sessions.resolve():
                candidates.append(backend_sessions)
            elif primary_res == backend_sessions.resolve():
                candidates.append(repo_sessions)

        for cand in candidates:
            try:
                res = str(cand.resolve())
            except OSError:
                continue
            if res not in seen and cand.is_dir():
                seen.add(res)
                out.append(cand)
        return out

    def resolve_session_dir(self, session_id: str) -> Optional[Path]:
        """Find a session folder safely across base_dir and indexed workspace directories."""
        if not session_id or not re.fullmatch(r"[A-Za-z0-9_.-]+", session_id) or ".." in session_id:
            return None
        for d in self.all_dirs():
            cand = d / session_id
            if cand.is_dir() and ((cand / "session.json").is_file() or (cand / "readings.csv").is_file() or self.active_session_id == session_id):
                return cand
        return None

    def workspace(self):
        """Return the RecordingWorkspace helper bound to this recorder."""
        if self._workspace is None:
            from torqva.telemetry.recording_workspace import RecordingWorkspace
            self._workspace = RecordingWorkspace(self)
        return self._workspace

    def _provenance(self, mode: str) -> Dict[str, Any]:
        """Who produced this recording. Without a provider (or when it fails) the block says so; it is never filled with a guess."""
        try:
            if self.provenance_provider is not None:
                return dict(self.provenance_provider(mode))
        except Exception:                                              # noqa: BLE001 - recording must never fail because provenance could not be read
            pass
        return {"origin": "unknown", "device_id": None, "firmware": None, "transport": None, "handshake": False}

    def is_active(self) -> bool:
        return self.active_session_id is not None

    LIFE_WAIT_S = 1.0

    def _io_failed(self, what: str, e: BaseException) -> None:
        """Count a storage problem and log the first one of a recording: the recording goes on and its metadata says it is not complete."""
        self.write_errors += 1
        self.last_error = f"{what}: {e}"
        if self.write_errors == 1:
            log.error("recording %s: %s (further errors of this recording are counted, not logged)", self.active_session_id, self.last_error)

    @staticmethod
    def _new_session_dir(root: Path, stamp: str, mode: str) -> Path:
        """A folder no other recording uses. The stamp has one-second resolution, so a stop and start inside one second needs a suffix: opening the same
        folder again truncated the recording that had just been finalized."""
        root.mkdir(parents=True, exist_ok=True)
        for n in range(1, 1000):
            d = root / (f"{stamp}_{mode}" if n == 1 else f"{stamp}-{n}_{mode}")
            try:
                d.mkdir()
                return d
            except FileExistsError:
                continue
        raise OSError(f"no free recording folder for {stamp}")

    def start_session(self, mode: str, config: Optional[Dict[str, Any]] = None, trigger: str = "manual") -> str:
        """Start a new recording session. Raises OSError when it cannot be stored; the recorder is then free for the next start."""
        with self._life:
            if self.is_active():
                self.stop_session()
            session_dir = None
            try:
                now = datetime.now(timezone.utc)
                session_dir = self._new_session_dir(self.write_dir(), now.strftime("%Y%m%d_%H%M%S"), re.sub(r"[^a-z0-9]+", "-", mode.lower()) or "manual")
                return self._open_session(session_dir, now, mode, config, trigger)
            except Exception as e:
                self._stop_writer()
                self._close_files()
                self._clear_active()
                self.last_error = f"the recording could not be started: {e}"
                if session_dir is not None:
                    shutil.rmtree(session_dir, ignore_errors=True)       # created by this call and holding only headers: never a recording
                raise

    def _open_session(self, session_dir: Path, now: datetime, mode: str, config: Optional[Dict[str, Any]], trigger: str) -> str:
        session_id = session_dir.name
        self.rows_dropped = self.write_errors = 0
        self.last_error = None
        self._idle_since = None                      # an idle period of the previous recording is not part of this one
        self.active_session_id = session_id
        self.active_mode = mode.upper()
        self.active_dir = session_dir
        self.start_wall = time.time()
        self.config_snapshot = config or {}
        self.active_provenance = self._provenance(self.active_mode)
        self.active_trigger = trigger
        self.sample_count = 0
        self.event_count = 0
        self.rejected_foreign_rows = 0
        self._clock_kind = None

        # Open readings.csv (crash-safe flush on row)
        readings_path = session_dir / "readings.csv"
        self._raw_readings_file = open(readings_path, "w", newline="", encoding="utf-8")
        self._readings_writer = csv.writer(self._raw_readings_file)
        self._readings_writer.writerow(READINGS_HEADER)
        self._raw_readings_file.flush()
        os.fsync(self._raw_readings_file.fileno())
        self._readings_file = _ReadingsFileProxy(self._raw_readings_file, self)
        self._last_flush_wall = time.time()
        self._start_writer()

        # Open events.csv
        events_path = session_dir / "events.csv"
        self._events_file = open(events_path, "w", newline="", encoding="utf-8")
        self._events_writer = csv.writer(self._events_file)
        self._events_writer.writerow(EVENTS_HEADER)
        self._events_file.flush()
        os.fsync(self._events_file.fileno())

        # Write initial session.json
        meta = {
            "session_id": session_id,
            "mode": self.active_mode,
            "started_at_iso": now.isoformat(),
            "started_at_unix": self.start_wall,
            "stopped_at_iso": None,
            "stopped_at_unix": None,
            "trigger": trigger,
            "provenance": self.active_provenance,
            "config_snapshot": self.config_snapshot,
            "feature_schema": "torqva-csv-v2",
            "sample_count": 0,
            "event_count": 0,
            "duration_s": 0.0,
            "checksums": {},
        }
        if not self._save_meta(meta):
            raise OSError("session.json could not be written")

        self.record_event("SESSION_START", "INFO", f"Recording session started in {self.active_mode} mode (trigger: {trigger})")
        return session_id

    def _start_writer(self) -> None:
        q: queue.SimpleQueue = queue.SimpleQueue()
        self._write_q = q
        self._writer_active = True
        t = threading.Thread(
            target=self._writer_loop,
            args=(q, self._raw_readings_file, self._readings_writer),
            name="torqva-rec-writer",
            daemon=True,
        )
        self._write_thread = t
        t.start()

    def _drain_readings(self) -> None:
        q = self._write_q
        t = self._write_thread
        if q is not None and t is not None and t.is_alive() and threading.current_thread() is not t:
            evt = threading.Event()
            q.put(("flush", evt))
            evt.wait(timeout=10.0)
        elif self._raw_readings_file is not None:
            with self._write_io_lock:
                try:
                    self._raw_readings_file.flush()
                except OSError:
                    pass

    def _stop_writer(self) -> None:
        self._writer_active = False
        q = self._write_q
        t = self._write_thread
        if q is not None and t is not None and t.is_alive():
            evt = threading.Event()
            q.put(("stop", evt))
            if not evt.wait(timeout=10.0):
                self._io_failed("the disk did not accept the last rows within 10 s", TimeoutError("writer still busy"))
            t.join(timeout=2.0)
        self._write_q = None
        self._write_thread = None

    def _writer_loop(self, q: queue.SimpleQueue, fh, writer) -> None:
        written = 0
        last_flush_wall = time.time()
        while True:
            item = q.get()
            kind = item[0]
            if kind == "reading":
                _, t_val, reading = item
                try:
                    row = self._format_reading_row(t_val, reading)
                    with self._write_io_lock:
                        writer.writerow(row)
                        written += 1
                        now_w = time.time()
                        # Buffer disk writes: flush & fsync every 25 samples (~2.5s at 10 Hz) or every 2.0s wall clock
                        if written % 25 == 0 or (now_w - last_flush_wall) >= 2.0:
                            last_flush_wall = now_w
                            fh.flush()
                            os.fsync(fh.fileno())
                except Exception as e:                       # noqa: BLE001 - the writer outlives any row; the loss is counted and reported
                    self._io_failed("a recorded row could not be written", e)
            elif kind == "flush":
                evt = item[1]
                try:
                    with self._write_io_lock:
                        fh.flush()
                except Exception:
                    pass
                finally:
                    evt.set()
            elif kind == "stop":
                evt = item[1]
                try:
                    with self._write_io_lock:
                        fh.flush()
                except Exception as e:                       # noqa: BLE001
                    self._io_failed("the last rows could not be written", e)
                finally:
                    if evt is not None:
                        evt.set()
                return

    @staticmethod
    def _format_reading_row(t_val: float, reading: Dict[str, Any]) -> List[str]:
        t_fmt = f"{float(t_val):.3f}"

        def get_val(key: str, valid_key: Optional[str] = None) -> tuple[str, str]:
            raw = reading.get(key)
            if isinstance(raw, dict):
                val = raw.get("value")
                valid = bool(raw.get("valid", True))
            else:
                val = raw
                if valid_key and valid_key in reading:
                    valid = bool(reading[valid_key])
                else:
                    valid = val is not None

            if val is None or not valid:
                return ("", "0")
            try:
                f_val = float(val)
                if key in ("current", "power"):
                    v_str = f"{f_val:.3f}"
                elif key in ("vib_rms", "vib_peak", "vib_o1", "vib_o2", "vib_o3"):
                    v_str = f"{f_val:.4f}"
                elif key in ("voltage", "housing", "duty"):
                    v_str = f"{f_val:.2f}"
                elif key in ("rpm", "setpoint"):
                    v_str = f"{f_val:.1f}"
                else:
                    v_str = f"{f_val:.2f}"
                return (v_str, "1")
            except (ValueError, TypeError):
                return ("", "0")

        rpm_v, rpm_q = get_val("rpm", "rpm_valid")
        sp_v, sp_q = get_val("setpoint", "setpoint_valid")
        cur_v, cur_q = get_val("current", "current_valid")
        volt_v, volt_q = get_val("voltage", "voltage_valid")
        pwr_v, pwr_q = get_val("power", "power_valid")
        temp_v, temp_q = get_val("housing", "housing_valid")
        duty_v, duty_q = get_val("duty", "duty_valid")
        vib_v, vib_q = get_val("vib_rms", "vib_rms_valid")
        snd_db, snd_q = get_val("sound_dbfs", "sound_valid")
        snd_rms, _ = get_val("sound_rms", "sound_valid")
        snd_f0, _ = get_val("sound_dom_freq", "sound_valid")
        snd_fc, _ = get_val("sound_centroid", "sound_valid")
        comm_int = str(int(reading.get("comm_interruptions") or 0))
        acc = reading.get("accel") if isinstance(reading.get("accel"), dict) else None
        acc_ok = bool(acc and acc.get("valid"))
        acc_cols = [f"{float(acc[k]):.4f}" if acc_ok and acc.get(k) is not None else "" for k in ("x_g", "y_g", "z_g", "magnitude_g")] if acc else ["", "", "", ""]
        vib_cols = [get_val(k)[0] for k in ("vib_peak", "vib_crest", "vib_dom_freq", "vib_o1", "vib_o2", "vib_o3")] + [f"{float(reading['vib_fs']):.1f}" if reading.get("vib_fs") else ""]
        dyn = reading.get("dynamic_acceleration") if isinstance(reading.get("dynamic_acceleration"), dict) else None
        dyn_s = f"{float(dyn['value']):.4f}" if dyn and dyn.get("valid") and dyn.get("value") is not None else ""

        aud = reading.get("audio") if isinstance(reading.get("audio"), dict) else {}
        snd_ok = snd_q == "1" or bool(aud.get("valid"))

        def snd(key: str, audio_key: str, fmt: str) -> str:
            v = reading.get(key)
            v = v.get("value") if isinstance(v, dict) else v
            if v is None:
                v = aud.get(audio_key)
            try:
                return format(float(v), fmt) if (snd_ok and v is not None) else ""
            except (TypeError, ValueError):
                return ""
        clip = reading.get("sound_clipping", aud.get("clipping"))
        qual = reading.get("sound_quality")
        if qual is None:
            qual = aud.get("quality") if aud.get("quality") is not None else aud.get("quality_code")
        snd_cols = [snd("sound_peak", "peak", ".5f"), snd("sound_crest", "crest_factor", ".3f"), snd("sound_band_low", "band_low_pct", ".1f"),
                    snd("sound_band_mid", "band_mid_pct", ".1f"), snd("sound_band_high", "band_high_pct", ".1f"),
                    ("1" if clip else "0") if (snd_ok and clip is not None) else "", str(qual) if (snd_ok and qual is not None) else ""]

        score = reading.get("score")
        score_str = f"{float(score):.3f}" if score is not None else ""
        score_status = str(reading.get("score_status") or "")

        return [
            t_fmt,
            rpm_v, rpm_q,
            cur_v, cur_q,
            volt_v, volt_q,
            pwr_v, pwr_q,
            temp_v, temp_q,
            duty_v, duty_q,
            vib_v, vib_q,
            score_str,
            score_status,
            snd_db,
            snd_rms,
            snd_f0,
            snd_fc,
            snd_q,
            comm_int,
            *acc_cols, "1" if acc_ok else "0", dyn_s,
            *vib_cols,
            sp_v, sp_q,
            *snd_cols,
        ]

    def record_reading(self, reading: Dict[str, Any]) -> None:
        """Enqueue one telemetry row for background CSV formatting and disk write."""
        if not self.is_active() or not self._writer_active or self._write_q is None:
            return
        t = reading.get("t")
        if t is None:
            t = time.time() - (self.start_wall or time.time())
        # Defence in depth: one recording holds rows on one clock only. Device frames are Unix-stamped, the simulator stamps seconds since its start;
        # once a session has its first row, a row on the other clock comes from a different source (for example a simulation stepped while a physical
        # recording is active, the cause of the mixed 20261201_192509_physical session) and is never written.
        kind = "unix" if float(t) >= _ABSOLUTE_TIME else "relative"
        if self._clock_kind is None:
            # A simulation recording is on the simulator's clock whatever arrives first: a device row that came first used to make the simulator's own rows foreign (20261202_090719).
            self._clock_kind = "relative" if self.active_mode == "SIMULATION" else kind
        if kind != self._clock_kind:
            self.rejected_foreign_rows += 1
            if self.rejected_foreign_rows == 1:
                self.record_event("FOREIGN_ROWS_REJECTED", "WARN", f"A row stamped {float(t):.3f} is not on this {self.active_mode} session's {self._clock_kind} clock and was not recorded "
                                                                 "(rows from another source are never mixed into a recording)")
            return
        q = self._write_q
        if q.qsize() >= self.MAX_WRITE_QUEUE:
            self.rows_dropped += 1
            if self.rows_dropped == 1:
                log.error("recording %s: the disk cannot keep up; rows are being dropped (counted in session.json as rows_dropped)", self.active_session_id)
            return
        self.sample_count += 1
        q.put(("reading", float(t), dict(reading)))
        self._idle_autostop(reading, float(t))

    # A recording that a drive command started stops itself after the drive has been stopped this long, so it is finalized (checksums, stopped_at)
    # and can qualify for learning without a manual Stop. Operator-started (manual) sessions are never auto-stopped. Qualification gates are unchanged.
    IDLE_AUTOSTOP_S = 120.0

    @staticmethod
    def _scalar(v: Any) -> Optional[float]:
        if isinstance(v, dict):
            v = v.get("value")
        try:
            return None if v is None else float(v)
        except (TypeError, ValueError):
            return None

    def _idle_autostop(self, reading: Dict[str, Any], t: float) -> None:
        if self.active_trigger != "drive_command":
            return
        rpm, duty = self._scalar(reading.get("rpm")), self._scalar(reading.get("duty"))
        if rpm is None or duty is None:
            return                                           # an unknown drive state never counts as idle
        if rpm > 5.0 or duty > 0.5:
            self._idle_since = None
            return
        if getattr(self, "_idle_since", None) is None:
            self._idle_since = t
        elif t - self._idle_since >= self.IDLE_AUTOSTOP_S:
            self._idle_since = None
            threading.Thread(target=self._autostop_worker, args=(self.active_session_id,), daemon=True, name="recording-autostop").start()

    def _autostop_worker(self, sid: Optional[str]) -> None:
        if sid is not None and self.active_session_id == sid:
            self.record_event("SESSION_AUTOSTOP", "INFO", f"drive idle for {self.IDLE_AUTOSTOP_S:.0f} s; recording finalized")
            self.stop_session()

    EDGE_HEADER = ["time_s", "edge_state", "edge_score", "edge_threshold", "edge_severity", "edge_quality", "edge_rpm", "edge_model_version", "edge_execution_source"]

    def record_edge(self, row: Dict[str, Any]) -> None:
        """Append one Edge Neural AI result to the optional edge.csv sidecar.

        Additive and backward compatible: readings.csv and events.csv are untouched, the file exists only for sessions in which the device reported Edge AI,
        and a failure here never affects the recording. The score is an unfamiliarity measure (not a fault probability); blank cells mean "no value", never zero.
        """
        if not self.is_active() or self.active_dir is None:
            return
        try:
            if self._edge_writer is None:
                self._edge_file = open(self.active_dir / "edge.csv", "w", newline="", encoding="utf-8")
                self._edge_writer = csv.writer(self._edge_file)
                self._edge_writer.writerow(self.EDGE_HEADER)

            def f(k, fmt):
                v = row.get(k)
                return "" if v is None else format(float(v), fmt)
            t = float(row.get("t") or time.time()) - (self.start_wall or time.time())
            self._edge_writer.writerow([f"{t:.3f}", row.get("state") or "", f("score", ".4f"), f("threshold", ".6f"), "" if row.get("severity") is None else int(row["severity"]),
                                        row.get("quality") or "", f("rpm", ".1f"), row.get("model_version") or "", row.get("execution_source") or ""])
            self._edge_file.flush()
        except Exception:
            pass

    def record_event(self, event_type: str, level: str, details: str) -> None:
        """Write one event record to events.csv."""
        now = time.time()
        t = now - (self.start_wall or now)
        iso = datetime.now(timezone.utc).isoformat()
        with self._ev_mu:
            if not self.is_active() or self._events_writer is None:
                return
            try:
                self._events_writer.writerow([f"{t:.3f}", iso, event_type, level, details])
                self.event_count += 1
                self._events_file.flush()
                os.fsync(self._events_file.fileno())
            except (OSError, ValueError) as e:               # bookkeeping: a full disk never reaches the drive, telemetry or stop path that reports the event
                self._io_failed(f"event {event_type} could not be written", e)

    def notify_drive_command(self, mode: str, action: str, params: Dict[str, Any], config: Optional[Dict[str, Any]] = None) -> None:
        """Auto-start recording on the first non-zero drive command and log all drive transitions. Never raises for a storage problem and never waits for a
        recording that is being finalized longer than LIFE_WAIT_S: the drive command itself does not depend on being recorded."""
        if action in ("START", "SET_SPEED", "SET_PWM", "STOP"):
            duty = params.get("duty_pct", params.get("duty", 0))
            rpm = params.get("rpm", params.get("target_rpm", 0))
            try:
                f_duty = float(duty or 0)
            except (ValueError, TypeError):
                f_duty = 0.0
            try:
                f_rpm = float(rpm or 0)
            except (ValueError, TypeError):
                f_rpm = 0.0
            if self.is_active() and str(mode).upper() != (self.active_mode or ""):
                # A drive command of another mode (a simulation started during a physical recording) is not part of this recording.
                self.record_event("FOREIGN_DRIVE_COMMAND", "INFO", f"{str(mode).upper()} {action} ignored: this recording is {self.active_mode}")
                return
            if action in ("START", "SET_SPEED", "SET_PWM") and (f_duty > 0 or f_rpm > 0):
                if not self._life.acquire(timeout=self.LIFE_WAIT_S):
                    self.last_error = "a drive command was not recorded: the previous recording is still being finalized"
                    log.error(self.last_error)
                    return
                try:
                    if not self.is_active():
                        self.start_session(mode, config=config, trigger="drive_command")
                    else:
                        self._adopt_config(config)
                except OSError as e:
                    self.last_error = f"the drive command is not being recorded: {e}"
                    log.error(self.last_error)
                    return
                finally:
                    self._life.release()
                self.record_event("DRIVE_COMMAND", "COMMAND", f"Action: {action}, duty: {duty}%, rpm: {rpm}")
            elif action == "STOP" and self.is_active():
                self.record_event("DRIVE_COMMAND", "COMMAND", "Action: STOP, duty: 0%, rpm: 0")

    def _adopt_config(self, config: Optional[Dict[str, Any]]) -> None:
        """A recording started without device context (operator start before the first drive command) takes the context the first drive command
        carries, so the session can later qualify. Context already recorded is never replaced."""
        if not config or not self.is_active() or (self.config_snapshot or {}).get("device_build"):
            return
        if not isinstance(config.get("device_build"), dict) or not config["device_build"]:
            return
        self.config_snapshot = dict(config)
        try:
            meta = json.loads((self.active_dir / "session.json").read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return
        meta["config_snapshot"] = self.config_snapshot
        self._save_meta(meta)
        self.record_event("CONTEXT_RECORDED", "INFO", "device build, configuration and calibration context recorded from the first drive command")

    def stop_session(self) -> Optional[Dict[str, Any]]:
        """Stop active session and finalize SHA-256 checksums in session.json. Always ends the recording: a storage problem is reported in the result
        (``complete``, ``write_errors``, ``rows_dropped``, ``last_error``), never raised, and never leaves the recorder stuck on a session it cannot close."""
        with self._life:
            if not self.is_active():
                return None
            try:
                return self._finalize()
            finally:
                self._clear_active()

    def _close_files(self) -> None:
        for name in ("_raw_readings_file", "_events_file", "_edge_file"):
            with self._ev_mu:
                fh = getattr(self, name)
                setattr(self, name, None)
                if name == "_events_file":
                    self._events_writer = None
                elif name == "_edge_file":
                    self._edge_writer = None
            if fh is not None:
                try:
                    fh.close()                               # flushes first
                except (OSError, ValueError) as e:
                    self._io_failed("a recording file could not be closed cleanly", e)
        self._readings_file = None
        self._readings_writer = None

    def _clear_active(self) -> None:
        self.active_session_id = None
        self.active_mode = None
        self.active_dir = None
        self.start_wall = None
        self.sample_count = 0
        self.event_count = 0

    def _finalize(self) -> Dict[str, Any]:
        self.record_event("SESSION_STOP", "INFO", "Recording session stopped by operator or system")

        self._stop_writer()
        self._close_files()

        now = datetime.now(timezone.utc)
        stopped_wall = time.time()
        duration_s = max(0.0, stopped_wall - (self.start_wall or stopped_wall))

        readings_path = self.active_dir / "readings.csv"
        events_path = self.active_dir / "events.csv"

        checksums, lines = {}, 0
        try:
            checksums["readings_sha256"], lines = _sha256_and_lines(readings_path)
            checksums["events_sha256"] = _sha256_file(events_path)
            if (self.active_dir / "edge.csv").is_file():
                checksums["edge_sha256"] = _sha256_file(self.active_dir / "edge.csv")
        except OSError as e:
            self._io_failed("the recording could not be read back for its checksum", e)
        written = max(0, lines - 1)                          # what is on disk, not what was accepted: the two differ when the disk failed or could not keep up
        complete = not self.write_errors and not self.rows_dropped and written == self.sample_count

        meta = {
            "session_id": self.active_session_id,
            "mode": self.active_mode,
            "started_at_iso": datetime.fromtimestamp(self.start_wall or stopped_wall, timezone.utc).isoformat(),
            "started_at_unix": self.start_wall,
            "stopped_at_iso": now.isoformat(),
            "stopped_at_unix": stopped_wall,
            "trigger": self.active_trigger,
            "provenance": self.active_provenance,
            "config_snapshot": self.config_snapshot,
            "feature_schema": "torqva-csv-v2",
            "sample_count": written,
            "event_count": self.event_count,
            "duration_s": round(duration_s, 2),
            "rejected_foreign_rows": self.rejected_foreign_rows,
            "complete": complete,
            "rows_accepted": self.sample_count,
            "rows_dropped": self.rows_dropped,
            "write_errors": self.write_errors,
            "last_error": self.last_error,
            "checksums": checksums,
        }
        if not self._save_meta(meta):
            self._io_failed("session.json could not be finalized; the session will be listed as interrupted", OSError("write refused"))
            meta.update(complete=False, write_errors=self.write_errors, last_error=self.last_error)
        return dict(meta)

    def get_status(self) -> Dict[str, Any]:
        """Return live recording status for the UI recording dot."""
        if not self.is_active():
            return {
                "active": False,
                "session_id": None,
                "mode": None,
                "duration_s": 0.0,
                "sample_count": 0,
                "readings_count": 0,
                "event_count": 0,
                "last_error": self.last_error,
            }
        dur = time.time() - (self.start_wall or time.time())
        return {
            "active": True,
            "session_id": self.active_session_id,
            "mode": self.active_mode,
            "duration_s": round(dur, 1),
            "sample_count": self.sample_count,
            "readings_count": self.sample_count,
            "event_count": self.event_count,
            "complete": not self.write_errors and not self.rows_dropped,
            "rows_dropped": self.rows_dropped,
            "write_errors": self.write_errors,
            "last_error": self.last_error,
        }

    def queue_size(self) -> int:
        q = self._write_q
        return q.qsize() if q is not None else 0

    def list_sessions(self) -> List[Dict[str, Any]]:
        """List all completed and active sessions across indexed directories using the incremental index."""
        return self.workspace().list_indexed_sessions()

    def get_session_meta(self, session_id: str) -> Optional[Dict[str, Any]]:
        session_dir = self.resolve_session_dir(session_id)
        if session_dir is None:
            return None
        meta_path = session_dir / "session.json"
        if not meta_path.is_file():
            return None
        with open(meta_path, "r", encoding="utf-8") as f:
            return json.load(f)

    def get_session_rows(self, session_id: str, max_points: int = 600) -> Optional[Dict[str, Any]]:
        """Read-only replay data: the recorded rows (evenly thinned to at most `max_points`) and the recorded events of one session.

        Nothing is derived or filled in. `columns` is the header the session was written with (an older schema simply has fewer columns, and a
        column that is absent is absent from the result), a blank value is returned as None, and a value flagged invalid is returned as None as well.
        """
        d = self.resolve_session_dir(session_id)
        if d is None:
            return None
        rp = d / "readings.csv"
        if not rp.is_file():
            return None
        if self.active_session_id == session_id and self._readings_file:
            self._readings_file.flush()
        max_points = max(10, min(int(max_points), 5000))
        with open(rp, "r", encoding="utf-8", newline="") as f:
            rd = csv.reader(f)
            header = next(rd, None) or []
            raw = [r for r in rd if r]
        step = max(1, -(-len(raw) // max_points))
        rows: List[List[Optional[float]]] = [_cells_to_numbers(r, len(header)) for r in raw[::step]]
        # Some recordings stamp readings with the wall clock (epoch seconds) while events carry seconds since the session start. Both are returned on ONE axis,
        # seconds from the first reading, so a replay shows an event at its own moment; the original first-row time is returned as `t0`.
        t0 = rows[0][0] if rows and rows[0] and rows[0][0] is not None else None
        epoch = t0 is not None and t0 > 1e8
        if epoch:
            for r in rows:
                if r and r[0] is not None:
                    r[0] = round(r[0] - t0, 3)
        events = _read_session_events(d, t0, epoch, limit=2000)
        meta = self.get_session_meta(session_id) or {}
        return {"session": session_id, "mode": meta.get("mode"), "schema": meta.get("feature_schema"), "columns": header, "rows": rows, "samples_total": len(raw), "thinned_every": step,
                "events": events, "provenance": meta.get("provenance"), "t0": t0, "time_axis": "seconds from the first reading"}

    def stream_session_json_telemetry(self, session_id: str, rows_per_chunk: int = 500) -> Optional[Iterator[str]]:
        """The COMPLETE recorded rows and events of one session as JSON text, produced a chunk at a time (a 30 MB recording never sits in memory as Python lists).

        Same shape and the same value rules as :meth:`get_session_rows` (blank or unparsable cell -> null, epoch stamps rebased to seconds from the first reading),
        but nothing is thinned or capped: ``samples_total`` is the number of rows written and ``thinned_every`` is 1."""
        d = self.resolve_session_dir(session_id)
        if d is None:
            return None
        rp = d / "readings.csv"
        if not rp.is_file():
            return None
        if self.active_session_id == session_id and self._readings_file:
            self._readings_file.flush()
        meta = self.get_session_meta(session_id) or {}

        def dumps(value: Any) -> str:
            return json.dumps(value, separators=(",", ":"), allow_nan=False)

        def _gen() -> Iterator[str]:
            with open(rp, "r", encoding="utf-8", newline="") as f:
                rd = csv.reader(f)
                header = next(rd, None) or []
                yield f'{{"session":{dumps(session_id)},"mode":{dumps(meta.get("mode"))},"schema":{dumps(meta.get("feature_schema"))},"columns":{dumps(header)},"rows":['
                total, t0, epoch, pending, wrote = 0, None, False, [], False
                for r in rd:
                    if not r:
                        continue
                    cells = r[: len(header)]
                    first = _cells_to_numbers(cells[:1], 1)[0] if cells else None
                    if total == 0:
                        t0 = first
                        epoch = t0 is not None and t0 > 1e8
                    parts = [_cell_json(c) for c in cells]          # a recorded number is written as recorded (no float round trip), which is also much faster
                    if epoch and first is not None:
                        parts[0] = repr(round(first - t0, 3))
                    pending.append("[" + ",".join(parts) + "]")
                    total += 1
                    if len(pending) >= rows_per_chunk:
                        yield ("," if wrote else "") + ",".join(pending)
                        pending, wrote = [], True
                if pending:
                    yield ("," if wrote else "") + ",".join(pending)
            events = _read_session_events(d, t0, epoch)
            yield (f'],"samples_total":{total},"thinned_every":1,"events":{dumps(events)},"provenance":{dumps(meta.get("provenance"))},'
                   f'"t0":{dumps(t0)},"time_axis":"seconds from the first reading"}}')

        return _gen()

    def get_session_summary(self, session_id: Optional[str] = None) -> Dict[str, Any]:
        """Compute summary metrics (duration, peak rpm, peak current, max temp, data-quality %)."""
        sid = session_id or self.active_session_id
        if not sid:
            return {
                "duration_s": 0.0,
                "peak_rpm": 0.0,
                "peak_current_a": 0.0,
                "max_temp_c": 0.0,
                "data_quality_pct": None,          # no samples: there is no quality to report (never a fabricated 100%)
                "sample_count": 0,
            }

        session_dir = self.resolve_session_dir(sid)
        readings_path = (session_dir / "readings.csv") if session_dir else None
        if not readings_path or not readings_path.is_file():
            return {
                "duration_s": 0.0,
                "peak_rpm": 0.0,
                "peak_current_a": 0.0,
                "max_temp_c": 0.0,
                "data_quality_pct": None,          # no samples: there is no quality to report (never a fabricated 100%)
                "sample_count": 0,
            }

        # Flush if active
        if self.active_session_id == sid and self._readings_file:
            self._readings_file.flush()

        peak_rpm = 0.0
        peak_current = 0.0
        max_temp = 0.0
        total_fields_checked = 0
        valid_fields_count = 0
        first_t = None
        last_t = None
        count = 0

        with open(readings_path, "r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                count += 1
                try:
                    t_val = float(row.get("time_s", 0))
                    if first_t is None:
                        first_t = t_val
                    last_t = t_val
                except (ValueError, TypeError):
                    pass

                # RPM
                rpm_q = row.get("rpm_valid") == "1"
                total_fields_checked += 1
                if rpm_q:
                    valid_fields_count += 1
                    try:
                        peak_rpm = max(peak_rpm, float(row.get("rpm[rpm]", 0)))
                    except (ValueError, TypeError):
                        pass

                # Current
                cur_q = row.get("current_valid") == "1"
                total_fields_checked += 1
                if cur_q:
                    valid_fields_count += 1
                    try:
                        peak_current = max(peak_current, float(row.get("current[A]", 0)))
                    except (ValueError, TypeError):
                        pass

                # Temp
                temp_q = row.get("housing_temp_valid") == "1"
                total_fields_checked += 1
                if temp_q:
                    valid_fields_count += 1
                    try:
                        max_temp = max(max_temp, float(row.get("housing_temp[C]", 0)))
                    except (ValueError, TypeError):
                        pass

                # Voltage
                total_fields_checked += 1
                if row.get("voltage_valid") == "1":
                    valid_fields_count += 1

        dur = (last_t - first_t) if (first_t is not None and last_t is not None and last_t >= first_t) else 0.0
        quality_pct = (valid_fields_count / total_fields_checked * 100.0) if total_fields_checked > 0 else 100.0

        return {
            "session_id": sid,
            "duration_s": round(dur, 1),
            "peak_rpm": round(peak_rpm, 1),
            "peak_current_a": round(peak_current, 3),
            "max_temp_c": round(max_temp, 1),
            "data_quality_pct": round(quality_pct, 1),
            "sample_count": count,
        }

    def _prepare_zip_to_file(self, session_dir: Path, session_id: str, file_obj) -> None:
        if self.active_session_id == session_id:
            if self._readings_file:
                self._readings_file.flush()
            if self._events_file:
                self._events_file.flush()

        with zipfile.ZipFile(file_obj, "w", compression=zipfile.ZIP_DEFLATED) as z:
            for fname in ("readings.csv", "events.csv", "edge.csv", "session.json", "report.html"):
                fpath = session_dir / fname
                if fpath.is_file():
                    z.write(fpath, arcname=fname)

            checksum_lines = []
            for fname in ("readings.csv", "events.csv", "edge.csv", "session.json"):
                fpath = session_dir / fname
                if fpath.is_file():
                    checksum_lines.append(f"{_sha256_file(fpath)}  {fname}")
            z.writestr("checksums.sha256", "\n".join(checksum_lines) + "\n")

    def export_session_zip(self, session_id: str) -> Optional[bytes]:
        """Bundle readings.csv, events.csv, session.json and checksums.sha256 into a zip."""
        session_dir = self.resolve_session_dir(session_id)
        if session_dir is None or not session_dir.is_dir():
            return None

        buf = io.BytesIO()
        self._prepare_zip_to_file(session_dir, session_id, buf)
        buf.seek(0)
        return buf.getvalue()

    def stream_session_zip(self, session_id: str, chunk_size: int = 65536) -> Optional[Iterator[bytes]]:
        """Return a chunked streaming generator of the session ZIP archive (spooled above 2 MB)."""
        session_dir = self.resolve_session_dir(session_id)
        if session_dir is None or not session_dir.is_dir():
            return None

        spooled = tempfile.SpooledTemporaryFile(max_size=2 * 1024 * 1024)
        try:
            self._prepare_zip_to_file(session_dir, session_id, spooled)
            spooled.seek(0)
        except Exception:
            spooled.close()
            raise

        def _gen() -> Iterator[bytes]:
            try:
                while chunk := spooled.read(chunk_size):
                    yield chunk
            finally:
                spooled.close()

        return _gen()

    def stream_session_csv(self, session_id: str, chunk_size: int = 65536) -> Optional[Iterator[bytes]]:
        """Return a chunked streaming generator of readings.csv."""
        session_dir = self.resolve_session_dir(session_id)
        if session_dir is None:
            return None
        rp = session_dir / "readings.csv"
        if not rp.is_file():
            return None
        if self.active_session_id == session_id and self._readings_file:
            self._readings_file.flush()

        def _gen() -> Iterator[bytes]:
            with open(rp, "rb") as f:
                while chunk := f.read(chunk_size):
                    yield chunk

        return _gen()

    def _save_meta(self, meta: Dict[str, Any]) -> bool:
        if not self.active_dir:
            return False
        meta_path = self.active_dir / "session.json"
        return write_json_atomic(meta_path, meta, prefix="session.", indent=2)


# Global singleton instance
recorder = SessionRecorder()
