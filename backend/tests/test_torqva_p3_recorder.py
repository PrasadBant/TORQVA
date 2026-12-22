"""Phase 3 reliability: a recording never overwrites another one, never gets stuck, never hides lost rows, and never disturbs the drive or telemetry path that feeds it."""
import errno
import json
import threading
import time

import pytest

from torqva.telemetry import recording as R


@pytest.fixture
def rec(tmp_path):
    r = R.SessionRecorder(base_dir=tmp_path / "sessions")
    yield r
    r.stop_session()


def row(t, rpm=1000.0):
    return {"t": float(t), "rpm": rpm, "current": 0.5, "voltage": 12.0, "duty": 40.0}


def rows_on_disk(d):
    return len((d / "readings.csv").read_text(encoding="utf-8").splitlines()) - 1


def test_a_recording_started_in_the_same_second_never_overwrites_the_previous_one(rec):
    ids = []
    for k in range(4):                                       # stop and start again at once: four recordings inside one or two seconds
        ids.append(rec.start_session("SIMULATION"))
        for i in range(5 + k):
            rec.record_reading(row(i))
        rec.stop_session()
    assert len(set(ids)) == 4
    for k, sid in enumerate(ids):
        d = rec.base_dir / sid
        meta = json.loads((d / "session.json").read_text(encoding="utf-8"))
        assert rows_on_disk(d) == meta["sample_count"] == 5 + k
        assert meta["checksums"]["readings_sha256"] == R._sha256_file(d / "readings.csv")


class FullDisk:
    """A file whose writes fail like a full disk once `full` is set (nothing on the real disk is filled)."""

    def __init__(self, fh, state):
        self._fh, self._state = fh, state

    def write(self, s):
        if self._state["full"]:
            raise OSError(errno.ENOSPC, "No space left on device")
        return self._fh.write(s)

    def flush(self):
        if self._state["full"]:
            raise OSError(errno.ENOSPC, "No space left on device")
        self._fh.flush()

    def __getattr__(self, k):
        return getattr(self._fh, k)


def full_disk(monkeypatch):
    state = {"full": False}
    real = open
    monkeypatch.setattr(R, "open", lambda p, mode="r", *a, **k: FullDisk(real(p, mode, *a, **k), state) if "w" in mode else real(p, mode, *a, **k), raising=False)
    return state


def test_a_full_disk_never_leaves_the_recorder_stuck_and_the_loss_is_reported(rec, monkeypatch):
    state = full_disk(monkeypatch)
    sid = rec.start_session("SIMULATION")
    for i in range(10):
        rec.record_reading(row(i))
    rec._drain_readings()
    state["full"] = True
    for i in range(10, 40):
        rec.record_reading(row(i))
    rec.record_event("NOTE", "INFO", "must not raise into the caller")
    out = rec.stop_session()                                 # must return, not raise
    assert not rec.is_active()
    assert out["session_id"] == sid and out["complete"] is False and out["write_errors"] > 0
    assert out["sample_count"] == rows_on_disk(rec.base_dir / sid) == 10          # what is on disk, never what was only accepted
    assert "space" in out["last_error"].lower()
    state["full"] = False
    again = rec.start_session("SIMULATION")
    rec.record_reading(row(1))
    ok = rec.stop_session()
    assert again != sid and ok["complete"] is True and ok["sample_count"] == 1


def test_a_failed_start_reports_the_error_and_leaves_the_recorder_free(rec, monkeypatch):
    real = open

    def broken(p, mode="r", *a, **k):
        if "events.csv" in str(p):
            raise PermissionError(13, "Access is denied")
        return real(p, mode, *a, **k)

    monkeypatch.setattr(R, "open", broken, raising=False)
    with pytest.raises(OSError):
        rec.start_session("SIMULATION")
    assert not rec.is_active() and rec.get_status()["active"] is False
    assert [d for d in rec.base_dir.iterdir()] == []        # no half-made session is listed later as an interrupted recording
    monkeypatch.undo()
    assert rec.start_session("SIMULATION") and rec.is_active()


def test_rows_dropped_by_a_stalled_disk_are_counted_and_shown(rec):
    rec.MAX_WRITE_QUEUE = 20
    rec.start_session("SIMULATION")
    with rec._write_io_lock:                                 # the disk stalls: the writer thread waits
        for i in range(60):
            rec.record_reading(row(i))
        live = rec.get_status()
    out = rec.stop_session()
    assert live["rows_dropped"] >= 39 and live["complete"] is False
    assert out["rows_dropped"] == live["rows_dropped"] and out["sample_count"] + out["rows_dropped"] == 60 and out["complete"] is False


def test_an_idle_timer_of_an_earlier_recording_never_ends_the_next_one(rec):
    rec.notify_drive_command("PHYSICAL", "START", {"duty_pct": 20})
    rec.record_reading(row(1.7e9, rpm=0.0) | {"duty": 0.0})  # idle since here
    rec.stop_session()
    rec.notify_drive_command("PHYSICAL", "START", {"duty_pct": 20})
    sid = rec.active_session_id
    rec.record_reading(row(1.7e9 + 600, rpm=0.0) | {"duty": 0.0})           # the first row, before the motor has spun up
    time.sleep(0.4)
    assert rec.active_session_id == sid


def test_a_recording_failure_never_reaches_the_simulated_drive(rec, monkeypatch):
    monkeypatch.setattr(rec, "start_session", lambda *a, **k: (_ for _ in ()).throw(OSError(errno.ENOSPC, "No space left on device")))
    rec.notify_drive_command("SIMULATION", "SET_SPEED", {"target_rpm": 900})
    assert "space" in rec.get_status()["last_error"].lower()


def test_concurrent_starts_and_stops_leave_only_complete_recordings(rec):
    errors, halt = [], threading.Event()

    def feed():
        i = 0
        while not halt.is_set():
            i += 1
            try:
                rec.record_reading(row(i))
                rec.record_event("NOTE", "INFO", "x")
            except Exception as e:                           # noqa: BLE001
                errors.append(repr(e))
            time.sleep(0.001)

    def toggle():
        for _ in range(8):
            try:
                rec.start_session("SIMULATION")
                time.sleep(0.01)
                rec.stop_session()
            except Exception as e:                           # noqa: BLE001
                errors.append(repr(e))

    ts = [threading.Thread(target=toggle) for _ in range(4)] + [threading.Thread(target=feed) for _ in range(2)]
    for t in ts:
        t.start()
    for t in ts[:4]:
        t.join(60)
    halt.set()
    for t in ts[4:]:
        t.join(10)
    rec.stop_session()
    assert errors == []
    metas = [json.loads((d / "session.json").read_text(encoding="utf-8")) for d in rec.base_dir.iterdir()]
    assert len(metas) == 32
    for m in metas:
        d = rec.base_dir / m["session_id"]
        assert m["stopped_at_unix"] and m["sample_count"] == rows_on_disk(d) and m["checksums"]["readings_sha256"] == R._sha256_file(d / "readings.csv")
        assert m["checksums"]["events_sha256"] == R._sha256_file(d / "events.csv")


def test_a_stop_command_is_not_delayed_by_a_recording_that_is_being_finalized(rec):
    rec.notify_drive_command("PHYSICAL", "START", {"duty_pct": 20})
    with rec._write_io_lock:                                 # the disk hangs while the recording is stopped
        t = threading.Thread(target=rec.stop_session)
        t.start()
        time.sleep(0.2)
        t0 = time.perf_counter()
        rec.notify_drive_command("PHYSICAL", "STOP", {})
        rec.record_reading(row(1.7e9))
        took = time.perf_counter() - t0
    t.join(15)
    assert took < 0.5 and not rec.is_active()
