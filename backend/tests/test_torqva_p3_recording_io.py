"""Phase 3 reliability of recording import and export: a bad or interrupted import leaves nothing behind and never breaks the workspace, two imports never share a
directory, and exports conserve every row of large, empty, interrupted and incomplete sessions. All storage is temporary; no real session is read or written."""
from __future__ import annotations

import csv
import io
import json
import threading
import traceback
import zipfile
from pathlib import Path

import pytest

from torqva.telemetry import recording_workspace as W
from torqva.telemetry.recording import SessionRecorder

HEADER = "time_s,rpm[rpm],current[A],vibration[g]\n"
GOOD = HEADER + "".join(f"{i}.000,{1500 + i},0.6,\n" for i in range(5))


@pytest.fixture
def ws(tmp_path):
    rec = SessionRecorder(base_dir=tmp_path / "sessions")
    (tmp_path / "sessions").mkdir()
    return W.RecordingWorkspace(rec, index_path=tmp_path / "index.json", annotations_path=tmp_path / "ann.json")


def _dirs(ws):
    return sorted(p.name for p in ws._write_dir().iterdir())


def _zip(files, **kw):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", **kw) as z:
        for n, v in files.items():
            z.writestr(n, v)
    return buf.getvalue()


# ------------------------------------------------------------------ import
@pytest.mark.parametrize("meta", [
    '{"started_at_unix": "yesterday"}', '{"started_at_unix": NaN, "stopped_at_unix": Infinity}', '{"started_at_iso": 5, "config_snapshot": {"gain": NaN}}',
    '{"started_at_unix": [1], "stopped_at_unix": {"a": 1}, "config_snapshot": 3}',
])
def test_an_archive_with_hostile_metadata_never_breaks_the_workspace_or_its_export(ws, meta):
    first = ws.import_upload(GOOD.encode(), "a.csv", name="a")["session_id"]
    sid = ws.import_upload(_zip({"readings.csv": GOOD, "session.json": meta}), "b.zip", name="b")["session_id"]
    listed = ws.list_indexed_sessions(force_refresh=True)
    assert {first, sid} <= {s["session_id"] for s in listed}
    json.dumps(ws.query_workspace(), allow_nan=False)                       # what the HTTP response does
    doc = json.loads(b"".join(ws.stream_session_json(sid)))
    assert doc["telemetry"]["samples_total"] == 5


@pytest.mark.parametrize("bad", ['{"sample_count": "many"}', '{"duration_s": [3]}', '{"event_count": "x", "started_at_unix": "noon"}'])
def test_one_damaged_session_file_never_hides_the_other_sessions(ws, bad):
    good = ws.import_upload(GOOD.encode(), "a.csv", name="a")["session_id"]
    d = ws._write_dir() / "20260101_000000_damaged_simulation"
    d.mkdir()
    (d / "session.json").write_text(bad, encoding="utf-8")
    (d / "readings.csv").write_text(GOOD, encoding="utf-8")
    listed = {s["session_id"] for s in ws.list_indexed_sessions(force_refresh=True)}
    assert good in listed and d.name in listed


def test_a_full_disk_during_import_leaves_no_partial_session(ws, monkeypatch):
    real = Path.write_text

    def full(self, *a, **k):
        if self.name == "events.csv":
            raise OSError(28, "No space left on device")
        return real(self, *a, **k)
    monkeypatch.setattr(Path, "write_text", full)
    with pytest.raises(OSError):
        ws.import_upload(GOOD.encode(), "a.csv", name="a")
    assert _dirs(ws) == []


def test_an_import_whose_session_file_cannot_be_saved_is_reported_and_removed(ws, monkeypatch):
    real = W.write_json_atomic
    monkeypatch.setattr(W, "write_json_atomic", lambda p, *a, **k: False if Path(p).name == "session.json" else real(p, *a, **k))
    with pytest.raises(OSError):
        ws.import_upload(GOOD.encode(), "a.csv", name="a")
    assert _dirs(ws) == []


def test_two_imports_with_the_same_name_at_once_never_share_a_directory(ws, monkeypatch):
    gate = threading.Barrier(2)
    real = ws._allocate_import_id

    def together(*a, **k):
        sid = real(*a, **k)
        try:
            gate.wait(3)
        except threading.BrokenBarrierError:
            pass
        return sid
    monkeypatch.setattr(ws, "_allocate_import_id", together)
    out, errors = [], []

    def one(rows):
        try:
            out.append((ws.import_upload((HEADER + "".join(f"{i}.0,1500,0.6,\n" for i in range(rows))).encode(), "same.csv", name="same")["session_id"], rows))
        except Exception:                                                       # noqa: BLE001
            errors.append(traceback.format_exc())
    th = [threading.Thread(target=one, args=(n,)) for n in (3, 7)]
    for t in th:
        t.start()
    for t in th:
        t.join(30)
    assert errors == [] and len({sid for sid, _ in out}) == 2, (errors, out)
    for sid, rows in out:
        assert len((ws._write_dir() / sid / "readings.csv").read_text(encoding="utf-8").splitlines()) == rows + 1


def _corrupt_deflate():
    raw = bytearray(_zip({"readings.csv": GOOD * 20}, compression=zipfile.ZIP_DEFLATED))
    start = 30 + len("readings.csv")
    raw[start:start + 8] = b"\xff" * 8
    return bytes(raw)


def _patched(method_or_flag):
    raw = bytearray(_zip({"readings.csv": GOOD}))
    central = raw.index(b"PK\x01\x02")
    offset, value = (8, b"\x01\x00") if method_or_flag == "encrypted" else (10, b"\x63\x00")
    raw[central + offset:central + offset + 2] = value
    raw[offset - 2:offset] = value                                             # the same field in the local header
    return bytes(raw)


@pytest.mark.parametrize("payload", ["corrupt", "encrypted", "method", "huge_field", "empty", "header_only", "no_time", "not_a_zip"])
def test_invalid_import_data_is_a_validation_error_and_writes_nothing(ws, payload):
    raw = {"corrupt": _corrupt_deflate, "encrypted": lambda: _patched("encrypted"), "method": lambda: _patched("method"),
           "huge_field": lambda: (HEADER + '1.0,1500,"' + "x" * 200_000 + '",\n').encode(), "empty": lambda: b"",
           "header_only": lambda: HEADER.encode(), "no_time": lambda: b"a,b\n1,2\n", "not_a_zip": lambda: b"PK\x03\x04garbage"}[payload]()
    with pytest.raises(ValueError):
        ws.import_upload(raw, "x.zip" if raw[:2] == b"PK" else "x.csv", name="x")
    assert _dirs(ws) == []


# ------------------------------------------------------------------ export
def _session(ws, sid, text, meta=None):
    d = ws._write_dir() / sid
    d.mkdir()
    (d / "readings.csv").write_bytes(text.encode())
    if meta is not None:
        (d / "session.json").write_text(json.dumps(meta), encoding="utf-8")
    return sid


def _exports(ws, sid):
    rec = ws.recorder
    csv_bytes = b"".join(rec.stream_session_csv(sid))
    doc = json.loads(b"".join(ws.stream_session_json(sid)))["telemetry"]
    with zipfile.ZipFile(io.BytesIO(b"".join(rec.stream_session_zip(sid)))) as z:
        assert z.testzip() is None
        zipped = z.read("readings.csv")
    return csv_bytes, doc, zipped


def test_a_large_session_is_exported_in_full_and_in_order_twice_in_parallel_and_releases_its_files(ws):
    n = 100_000
    text = HEADER + "".join(f"{i}.000,1500,0.6,0.1\n" for i in range(n))
    sid = _session(ws, "20260101_000001_simulation", text, {"mode": "SIMULATION"})
    out, errors = [], []

    def one():
        try:
            out.append(_exports(ws, sid))
        except Exception as e:                                                  # noqa: BLE001
            errors.append(repr(e))
    th = [threading.Thread(target=one) for _ in range(2)]
    for t in th:
        t.start()
    for t in th:
        t.join(120)
    assert errors == [] and len(out) == 2
    for csv_bytes, doc, zipped in out:
        assert csv_bytes == zipped == text.encode()
        times = [r[0] for r in doc["rows"]]
        assert doc["samples_total"] == len(times) == n and times == sorted(times)
    half = ws.recorder.stream_session_csv(sid)                                  # a client that goes away mid-download
    next(half)
    half.close()
    (ws._write_dir() / sid / "readings.csv").unlink()                           # Windows refuses this while a handle is open


@pytest.mark.parametrize("name,text,rows", [
    ("empty", HEADER, 0),
    ("interrupted", GOOD, 5),
    ("truncated", GOOD + "5.000,15", 6),
    ("missing_sensor", HEADER + "0.000,1500,,\n1.000,,,\n", 2),
])
def test_incomplete_sessions_export_every_recorded_row_and_never_invent_a_value(ws, name, text, rows):
    sid = _session(ws, f"20260101_000002_{name}_simulation", text, {"mode": "SIMULATION", "stopped_at_unix": None})
    csv_bytes, doc, zipped = _exports(ws, sid)
    assert csv_bytes == zipped == text.encode() and doc["samples_total"] == len(doc["rows"]) == rows
    source = [r for r in csv.reader(io.StringIO(text))][1:]
    for got, raw in zip(doc["rows"], source):
        for value, cell in zip(got, raw):
            assert value is None if cell == "" else value == pytest.approx(float(cell))


def test_a_session_being_saved_at_that_moment_never_fails_the_listing(ws, monkeypatch):
    """Concurrent imports found this: the classifier reads every file of a directory, including another writer's temporary file."""
    busy = ws.import_upload(GOOD.encode(), "a.csv", name="busy")["session_id"]
    other = ws.import_upload(GOOD.encode(), "b.csv", name="other")["session_id"]
    real = W.classify_session

    def locked(d):
        if Path(d).name == busy:
            raise PermissionError(13, "Permission denied")
        return real(d)
    monkeypatch.setattr(W, "classify_session", locked)
    assert [s["session_id"] for s in ws.list_indexed_sessions(force_refresh=True)] == [other]
    monkeypatch.setattr(W, "classify_session", real)
    assert {s["session_id"] for s in ws.list_indexed_sessions()} == {busy, other}


# ------------------------------------------------------------------ the operator's annotations
def _annotated(ws):
    sid = ws.import_upload(GOOD.encode(), "a.csv", name="a")["session_id"]
    ws.annotate_session(sid, {"notes": "bearing replaced before this run"})
    ws._ann_cache = None                                                        # a new backend process
    return sid


def test_a_damaged_annotations_file_is_kept_aside_not_overwritten_by_the_next_save(ws, tmp_path):
    sid = _annotated(ws)
    path = tmp_path / "ann.json"
    damaged = path.read_bytes()[:-9]
    path.write_bytes(damaged)
    ws.annotate_session(sid, {"notes": "new note"})
    assert (tmp_path / "ann.corrupt").read_bytes() == damaged


def test_an_annotations_file_that_is_locked_is_never_replaced_and_is_read_again_later(ws, tmp_path, monkeypatch):
    sid = _annotated(ws)
    path = tmp_path / "ann.json"
    original, real = path.read_bytes(), Path.read_text

    def locked(self, *a, **k):
        if self.name == "ann.json":
            raise PermissionError(13, "Permission denied")
        return real(self, *a, **k)
    monkeypatch.setattr(Path, "read_text", locked)
    with pytest.raises(OSError, match="could not be saved"):                     # the operator is told; it is not reported as saved
        ws.annotate_session(sid, {"notes": "typed while the file was locked"})
    assert path.read_bytes() == original
    monkeypatch.undo()
    assert ws._load_annotations()[sid]["notes"] == "bearing replaced before this run"


def test_a_note_that_could_not_be_saved_is_refused_and_never_shown_as_stored(ws, monkeypatch):
    from torqva.telemetry import recording_workspace as rw
    sid = _annotated(ws)
    monkeypatch.setattr(rw, "write_json_atomic", lambda *a, **k: False)
    with pytest.raises(OSError, match="could not be saved"):
        ws.annotate_session(sid, {"notes": "lost"})
    assert ws._load_annotations()[sid]["notes"] == "bearing replaced before this run"


def test_a_temporary_file_of_a_save_in_progress_is_not_part_of_a_recording(ws):
    from torqva.intelligence.recordings import classify_session
    sid = _annotated(ws)
    d = ws.resolve_session_dir(sid)
    before = classify_session(d)
    (d / "session.x1.tmp").write_text("{", encoding="utf-8")
    assert classify_session(d) == before
