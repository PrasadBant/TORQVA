import hashlib
import io
import json
import zipfile
from pathlib import Path
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from torqva.api.recording_routes import create_recording_router
from torqva.api.routes import create_router
from torqva.access.auth import TokenAuth
from torqva.telemetry.recording import SessionRecorder, READINGS_HEADER, EVENTS_HEADER
from torqva.models.schemas import Role
from torqva.service import SimulationService


@pytest.fixture
def temp_recorder(tmp_path):
    rec = SessionRecorder(base_dir=tmp_path / "sessions")
    return rec


def test_session_lifecycle_and_csv_formatting(temp_recorder, tmp_path):
    # Start session
    sid = temp_recorder.start_session("PHYSICAL", config={"max_rpm": 3000}, trigger="test")
    assert temp_recorder.is_active()
    assert sid.endswith("_physical")

    # Record normal reading (a physical session takes Unix-stamped device rows only; rows on the simulator clock are rejected)
    temp_recorder.record_reading({
        "t": 1_800_000_001.0,
        "rpm": 1500.5,
        "rpm_valid": True,
        "current": 1.25,
        "current_valid": True,
        "voltage": 24.1,
        "voltage_valid": True,
        "power": 30.125,
        "housing": 45.2,
        "duty": 50.0,
    })

    # Record reading with invalid / missing values (must be blank, never 0)
    temp_recorder.record_reading({
        "t": 1_800_000_002.0,
        "rpm": None,
        "rpm_valid": False,
        "current": 1.5,
        "current_valid": True,
        "voltage": 24.0,
        "voltage_valid": True,
        "power": None,
        "housing": None,
        "housing_valid": False,
        "duty": 50.0,
    })

    # Record event
    temp_recorder.record_event("TEST_EVENT", "WARN", "Warning detail test")

    # Stop session
    meta = temp_recorder.stop_session()
    assert not temp_recorder.is_active()
    assert meta["sample_count"] == 2
    assert meta["event_count"] >= 2  # start, test_event, stop
    assert "checksums" in meta
    assert len(meta["checksums"]["readings_sha256"]) == 64
    assert len(meta["checksums"]["events_sha256"]) == 64

    # Verify readings.csv file content
    session_dir = temp_recorder.base_dir / sid
    readings_file = session_dir / "readings.csv"
    assert readings_file.is_file()
    lines = readings_file.read_text(encoding="utf-8").strip().splitlines()
    assert lines[0] == ",".join(READINGS_HEADER)
    # Row 1: valid rpm
    row1 = lines[1].split(",")
    assert row1[0] == "1800000001.000"
    assert row1[1] == "1500.5"
    assert row1[2] == "1"
    # Row 2: invalid rpm must be empty string, not "0"
    row2 = lines[2].split(",")
    assert row2[0] == "1800000002.000"
    assert row2[1] == ""
    assert row2[2] == "0"

    # Verify session summary
    summary = temp_recorder.get_session_summary(sid)
    assert summary["session_id"] == sid
    assert summary["peak_rpm"] == 1500.5
    assert summary["peak_current_a"] == 1.5
    assert summary["max_temp_c"] == 45.2
    assert summary["sample_count"] == 2
    assert 0 <= summary["data_quality_pct"] <= 100


def test_auto_start_on_drive_command(temp_recorder):
    assert not temp_recorder.is_active()

    # Zero duty should not auto-start
    temp_recorder.notify_drive_command("PHYSICAL", "START", {"duty_pct": 0})
    assert not temp_recorder.is_active()

    # Non-zero duty triggers auto-start
    temp_recorder.notify_drive_command("PHYSICAL", "START", {"duty_pct": 25})
    assert temp_recorder.is_active()
    sid = temp_recorder.active_session_id
    assert sid.endswith("_physical")
    temp_recorder.notify_drive_command("PHYSICAL", "SET_PWM", {"duty_pct": 35})
    temp_recorder.notify_drive_command("PHYSICAL", "STOP", {})
    temp_recorder.record_reading({"t": 1.0, "rpm": 1200, "setpoint": 1500, "current": 0.1, "voltage": 12.0, "duty": 25})
    assert "setpoint[rpm]" in READINGS_HEADER

    temp_recorder.stop_session()
    assert not temp_recorder.is_active()


def test_zip_export(temp_recorder):
    sid = temp_recorder.start_session("SIMULATION")
    temp_recorder.record_reading({"t": 0.5, "rpm": 1200, "current": 1.0, "voltage": 24.0, "duty": 40})
    temp_recorder.stop_session()

    zip_bytes = temp_recorder.export_session_zip(sid)
    assert zip_bytes is not None

    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as z:
        names = z.namelist()
        assert "readings.csv" in names
        assert "events.csv" in names
        assert "session.json" in names
        assert "checksums.sha256" in names

        chk = z.read("checksums.sha256").decode("utf-8")
        assert "readings.csv" in chk
        assert "events.csv" in chk


def test_recording_api_endpoints(tmp_path, monkeypatch):
    from torqva.telemetry.recording import recorder
    monkeypatch.setattr(recorder, "base_dir", tmp_path / "sessions")
    if recorder.is_active():
        recorder.stop_session()

    h = hashlib.sha256(b"tok-rec").hexdigest()
    auth = TokenAuth([{"sha256": h, "user": "op", "role": "operator"}])

    app = FastAPI()
    svc = SimulationService()
    app.include_router(create_recording_router(svc, recorder, auth))        # as main.py mounts them: the recording routes live in their own router
    app.include_router(create_router(svc, auth))
    client = TestClient(app)
    headers = {"Authorization": "Bearer tok-rec"}

    # Status when idle
    r = client.get("/api/torqva/recording/status", headers=headers)
    assert r.status_code == 200
    assert r.json()["active"] is False

    # Start manual
    r = client.post("/api/torqva/recording/start?mode=PHYSICAL", headers=headers)
    assert r.status_code == 200
    sid = r.json()["session_id"]
    assert sid is not None

    # Status when active
    r = client.get("/api/torqva/recording/status", headers=headers)
    assert r.status_code == 200
    assert r.json()["active"] is True
    assert r.json()["session_id"] == sid

    # Stop
    r = client.post("/api/torqva/recording/stop", headers=headers)
    assert r.status_code == 200

    # List sessions
    r = client.get("/api/torqva/recording/sessions", headers=headers)
    assert r.status_code == 200
    sessions = r.json()
    assert len(sessions) >= 1
    assert any(s["session_id"] == sid for s in sessions)

    # Get single session & summary
    r = client.get(f"/api/torqva/recording/sessions/{sid}", headers=headers)
    assert r.status_code == 200
    assert r.json()["session_id"] == sid

    r = client.get(f"/api/torqva/recording/sessions/{sid}/summary", headers=headers)
    assert r.status_code == 200
    assert "data_quality_pct" in r.json()

    # Export ZIP
    r = client.get(f"/api/torqva/recording/sessions/{sid}/export", headers=headers)
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/zip"
    assert len(r.content) > 100

    # Report HTML
    r = client.get(f"/api/torqva/recording/sessions/{sid}/report", headers=headers)
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    assert "TORQVA Session Report" in r.text
    assert sid in r.text
    assert "Started: " in r.text and "Stopped: " in r.text                       # the recorded start and stop times are shown

    # Limits Panel API (Feature 1)
    r = client.get("/api/torqva/limits", headers=headers)
    assert r.status_code == 200
    limits_data = r.json()
    assert "duty" in limits_data["limits"]
    assert "rpm" in limits_data["limits"]
    assert "current" in limits_data["limits"]

    # Update limit
    r = client.put("/api/torqva/limits", json={"key": "rpm", "value": 2500, "enabled": True}, headers=headers)
    assert r.status_code == 200
    assert r.json()["limit"]["value"] == 2500

    # Reset limits
    r = client.post("/api/torqva/limits/reset", headers=headers)
    assert r.status_code == 200
    assert r.json()["limits"]["rpm"]["value"] == 3000.0


def test_import_zip_with_edge_sidecar_and_acoustic_detail_recording(tmp_path):
    import io
    import zipfile
    from torqva.telemetry.recording import SessionRecorder
    from torqva.telemetry.recording_workspace import RecordingWorkspace

    rec = SessionRecorder(base_dir=tmp_path / "sessions")
    ws = RecordingWorkspace(rec)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("edge.csv", "t,edge_anomaly_score\n1800000000.0,0.42\n")
        z.writestr(
            "readings.csv",
            "time_s,rpm[rpm],rpm_valid,current[A],current_valid,voltage[V],voltage_valid,housing_temp[C],housing_temp_valid\n"
            "1800000000.0,1500,1,1.1,1,24.0,1,33.0,1\n",
        )
        z.writestr("events.csv", "time_s,timestamp_iso,event_type,level,details\n0.0,2026-12-01T00:00:00Z,TEST,INFO,ok\n")

    res = ws.import_upload(buf.getvalue(), "bundle.zip", mode="PHYSICAL", operator="tester")
    assert res["ok"] is True
    entry = res["session"]
    assert entry["classification"] == "PHYSICAL_UNVERIFIED"
    assert entry["has_edge"] is True
    assert entry["edge_rows"] == 1
    assert len(entry["checksums"]["edge_sha256"]) == 64

    # Verify SessionRecorder records CSV v2 audio detail columns from DeviceModel.audio dict
    rec.provenance_provider = lambda _m: {"origin": "physical_device", "device_id": "RIG-1", "handshake": True}
    sid = rec.start_session("PHYSICAL")
    rec.record_reading({
        "t": 1800000001.0,
        "rpm": {"value": 1500.0, "valid": True},
        "sound_valid": True,
        "sound_dbfs": {"value": -41.2, "valid": True},
        "audio": {"peak": 0.085, "crest_factor": 4.2, "band_low_pct": 40.0, "band_mid_pct": 45.0, "band_high_pct": 15.0, "clipping": False, "quality": 1},
    })
    rec.stop_session()
    rows_out = rec.get_session_rows(sid)
    cols = rows_out["columns"]
    row0 = rows_out["rows"][0]
    assert row0[cols.index("sound_peak")] == pytest.approx(0.085)
    assert row0[cols.index("sound_band_low[%]")] == pytest.approx(40.0)
    assert row0[cols.index("sound_quality")] == 1.0


def test_drive_started_recording_finalizes_after_sustained_idle_but_manual_does_not(temp_recorder):
    import time
    temp_recorder.IDLE_AUTOSTOP_S = 10.0
    t0 = 1_796_000_000.0
    temp_recorder.notify_drive_command("PHYSICAL", "START", {"duty_pct": 25})
    assert temp_recorder.is_active()
    temp_recorder.record_reading({"t": t0, "rpm": {"value": 900.0}, "duty": {"value": 25.0}})
    temp_recorder.record_reading({"t": t0 + 1, "rpm": {"value": 0.0}, "duty": {"value": 0.0}})
    temp_recorder.record_reading({"t": t0 + 5, "rpm": None, "duty": None})                  # unknown drive state is never idle
    temp_recorder.record_reading({"t": t0 + 9, "rpm": {"value": 0.0}, "duty": {"value": 0.0}})
    assert temp_recorder.is_active()
    temp_recorder.record_reading({"t": t0 + 12, "rpm": {"value": 0.0}, "duty": {"value": 0.0}})
    for _ in range(100):
        if not temp_recorder.is_active():
            break
        time.sleep(0.05)
    assert not temp_recorder.is_active()
    meta = json.loads((temp_recorder.base_dir / sorted(p.name for p in temp_recorder.base_dir.iterdir())[-1] / "session.json").read_text(encoding="utf-8"))
    assert meta["stopped_at_unix"] is not None and meta["checksums"]["readings_sha256"]
    temp_recorder.start_session("PHYSICAL", trigger="manual")
    for i in range(5):
        temp_recorder.record_reading({"t": t0 + 100 + i * 10, "rpm": {"value": 0.0}, "duty": {"value": 0.0}})
    assert temp_recorder.is_active()
    temp_recorder.stop_session()


def test_a_slow_dataset_import_does_not_stall_other_requests(tmp_path, monkeypatch):
    """The import route is ``async``; unzipping and validating an archive is synchronous work. It must run off the event loop, or every other request (and the live
    socket) waits for it. A deliberately slow import runs while a cheap request is answered repeatedly: the cheap request must not wait for the import."""
    import asyncio
    import time
    import httpx
    from torqva.telemetry.recording import recorder
    from torqva.telemetry import recording_workspace

    monkeypatch.setattr(recorder, "base_dir", tmp_path / "sessions")
    SLOW_S = 0.6
    monkeypatch.setattr(recording_workspace.RecordingWorkspace, "import_upload", lambda self, *a, **k: (time.sleep(SLOW_S), {"session_id": "x"})[1])
    h = hashlib.sha256(b"tok-rec").hexdigest()
    auth = TokenAuth([{"sha256": h, "user": "op", "role": "operator"}])
    app = FastAPI()
    app.include_router(create_recording_router(SimulationService(), recorder, auth))
    headers = {"Authorization": "Bearer tok-rec"}

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            slow = asyncio.create_task(c.post("/api/torqva/recording/import", headers=headers, files={"file": ("a.zip", b"PK", "application/zip")}))
            await asyncio.sleep(0.1)                                           # the import is now running
            waits = []
            while not slow.done():
                t0 = time.perf_counter()
                r = await c.get("/api/torqva/recording/status", headers=headers)
                waits.append(time.perf_counter() - t0)
                assert r.status_code == 200
                await asyncio.sleep(0.02)
            await slow
            return waits

    waits = asyncio.run(scenario())
    assert len(waits) >= 5, "the cheap requests must have been answered while the import was running"
    assert max(waits) < SLOW_S / 2, f"a cheap request waited {max(waits):.2f}s behind the import: the event loop was blocked"


def test_exports_are_complete_valid_files_with_the_right_headers(tmp_path, monkeypatch):
    """CSV, JSON and ZIP of one recorded session hold the same, COMPLETE data (the JSON used to keep only every Nth row), with the right type and file name."""
    from torqva.telemetry.recording import recorder
    monkeypatch.setattr(recorder, "base_dir", tmp_path / "sessions")
    if recorder.is_active():
        recorder.stop_session()
    auth = TokenAuth([{"sha256": hashlib.sha256(b"tok-exp").hexdigest(), "user": "op", "role": "viewer"}])
    app = FastAPI()
    app.include_router(create_recording_router(SimulationService(), recorder, auth))
    client = TestClient(app)
    h = {"Authorization": "Bearer tok-exp"}

    sid = recorder.start_session("PHYSICAL", trigger="test")
    n = 2500                                                              # more than the 2000 points a replay keeps
    for i in range(n):
        recorder.record_reading({"t": 1_800_000_000.0 + i * 0.1, "rpm": 1500.0 + i, "rpm_valid": True, "current": 1.25, "current_valid": True,
                                 "voltage": 24.0, "voltage_valid": True, "housing": 40.0, "duty": 50.0})
    recorder.stop_session()

    r = client.get(f"/api/torqva/recording/sessions/{sid}/export?format=csv", headers=h)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert r.headers["content-disposition"] == f'attachment; filename="torqva_session_{sid}_readings.csv"'
    lines = r.text.strip().splitlines()
    assert lines[0].startswith("time_s,") and len(lines) - 1 == n

    r = client.get(f"/api/torqva/recording/sessions/{sid}/export?format=json", headers=h)
    assert r.status_code == 200 and r.headers["content-type"] == "application/json"
    assert r.headers["content-disposition"] == f'attachment; filename="torqva_session_{sid}.json"'
    doc = json.loads(r.content)                                           # valid JSON (no NaN, no truncation)
    t = doc["telemetry"]
    assert doc["session_id"] == sid and {"meta", "quality", "annotations"} <= set(doc)
    assert len(t["rows"]) == t["samples_total"] == n and t["thinned_every"] == 1
    col = {c: i for i, c in enumerate(t["columns"])}
    assert t["rows"][0][col["time_s"]] == 0.0 and t["rows"][-1][col["rpm[rpm]"]] == 1500.0 + n - 1
    assert t["rows"][-1][col["time_s"]] == pytest.approx((n - 1) * 0.1, abs=0.01)          # wall-clock stamps are rebased to seconds from the first reading, as in the replay
    assert t["t0"] == 1_800_000_000.0

    r = client.get(f"/api/torqva/recording/sessions/{sid}/export", headers=h)
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    assert r.headers["content-disposition"] == f'attachment; filename="torqva_session_{sid}.zip"'
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        assert z.testzip() is None and {"readings.csv", "session.json", "checksums.sha256"} <= set(z.namelist())
        assert len(z.read("readings.csv").decode("utf-8").strip().splitlines()) - 1 == n

    assert client.get("/api/torqva/recording/sessions/20200101_000000_physical/export?format=json", headers=h).status_code == 404
    assert client.get("/api/torqva/recording/sessions/..%2F..%2Fetc/export?format=csv", headers=h).status_code in (400, 404)
    assert client.get(f"/api/torqva/recording/sessions/{sid}/export?format=json").status_code in (401, 403)       # the export is not public
