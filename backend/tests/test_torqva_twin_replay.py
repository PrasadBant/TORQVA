"""Digital Twin replay data: the read-only rows endpoint of the recorder (old and new schemas, blanks, invalid flags, thinning, id safety), its route (viewer role,
404, no write), and the Copilot's read-only component selection."""
from __future__ import annotations

import csv
import hashlib
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from torqva.access.auth import TokenAuth  # noqa: E402
from torqva.api.recording_routes import create_recording_router  # noqa: E402
from torqva.api.routes import create_router, install_error_handlers  # noqa: E402
from torqva.intelligence import copilot as C  # noqa: E402
from torqva.service import SimulationService  # noqa: E402
from torqva.telemetry.recording import SessionRecorder  # noqa: E402
from test_torqva_copilot_router import FakeDiag  # noqa: E402

VIEW = "tw-viewer-token"
P = "/api/torqva"


@pytest.fixture()
def rec(tmp_path):
    r = SessionRecorder(base_dir=tmp_path / "sessions")
    sid = r.start_session("PHYSICAL", trigger="test")
    for k in range(30):
        r.record_reading({"t": float(k), "rpm": 1000.0 + k, "rpm_valid": True, "current": 1.2, "current_valid": True, "voltage": 24.0, "voltage_valid": True,
                          "housing": 30.0, "housing_valid": True, "duty": 40.0, "duty_valid": True})
    r.record_reading({"t": 30.0, "rpm": None, "rpm_valid": False, "current": 1.2, "current_valid": True, "voltage": 24.0, "voltage_valid": True})
    r.record_event("RFID_LOCAL_ACTION", "INFO", "TAP act=START rsn=ok tag=abc123")
    r.stop_session()
    return r, sid


def test_rows_return_the_recorded_values_blanks_as_none_and_the_header_it_was_written_with(rec):
    r, sid = rec
    d = r.get_session_rows(sid, 600)
    assert d["columns"][0] == "time_s" and "rpm[rpm]" in d["columns"] and d["samples_total"] == 31 and d["thinned_every"] == 1
    i = d["columns"].index("rpm[rpm]")
    assert d["rows"][5][i] == 1005.0 and d["rows"][-1][i] is None                       # the invalid row's value is None, never 0
    assert d["rows"][-1][d["columns"].index("rpm_valid")] == 0.0
    assert any(e["type"] == "RFID_LOCAL_ACTION" and "act=START" in e["details"] for e in d["events"])
    assert d["mode"] == "PHYSICAL" and d["schema"] == "torqva-csv-v2"


def test_rows_are_thinned_evenly_and_an_older_schema_simply_has_fewer_columns(rec, tmp_path):
    r, sid = rec
    d = r.get_session_rows(sid, 10)
    assert len(d["rows"]) <= 11 and d["thinned_every"] == 4 and d["rows"][0][0] == 0.0
    old = tmp_path / "sessions" / "20200101_000000_physical"
    old.mkdir()
    with open(old / "readings.csv", "w", newline="", encoding="utf-8") as f:                 # a v1 file: no microphone, no vibration columns
        w = csv.writer(f)
        w.writerow(["time_s", "rpm[rpm]", "rpm_valid"])
        w.writerow(["0.0", "100.0", "1"])
    (old / "session.json").write_text('{"session_id": "20200101_000000_physical", "mode": "PHYSICAL", "feature_schema": "torqva-csv-v1"}', encoding="utf-8")
    o = r.get_session_rows("20200101_000000_physical")
    assert o["columns"] == ["time_s", "rpm[rpm]", "rpm_valid"] and o["rows"] == [[0.0, 100.0, 1.0]] and o["schema"] == "torqva-csv-v1"


@pytest.mark.parametrize("bad", ["../secrets", "..", "a/b", "a\\b", "", "x" * 3 + "/../.."])
def test_session_ids_cannot_leave_the_recordings_folder(rec, bad):
    assert rec[0].get_session_rows(bad) is None


def test_rows_route_is_read_only_for_a_viewer_and_404s_an_unknown_session(rec):
    r, sid = rec
    service = SimulationService()
    app = FastAPI()
    auth = TokenAuth([{"sha256": hashlib.sha256(VIEW.encode()).hexdigest(), "user": "vw", "role": "viewer"}])
    app.include_router(create_recording_router(service, r, auth))                  # the recorder is injected, as main.py mounts the recording router
    app.include_router(create_router(service, auth))
    install_error_handlers(app)
    c = TestClient(app)
    H = {"Authorization": f"Bearer {VIEW}"}
    ok = c.get(f"{P}/recording/sessions/{sid}/rows?max_points=50", headers=H)
    assert ok.status_code == 200 and ok.json()["samples_total"] == 31
    assert c.get(f"{P}/recording/sessions/nope_physical/rows", headers=H).status_code == 404
    assert c.get(f"{P}/recording/sessions/{sid}/rows").status_code in (401, 403)             # authentication is unchanged
    assert c.post(f"{P}/recording/sessions/{sid}/rows", headers=H).status_code in (404, 405)   # there is no write on this resource
    if service.bridge.autoconnect is not None:
        service.bridge.autoconnect.stop()


def test_copilot_receives_a_selected_twin_component_as_read_only_context():
    class D(FakeDiag):
        def overview(self, mode):
            return {"generated_at": 1.0, "condition": {"state": "NORMAL_OBSERVED", "label": "ok"}, "situation": {"what": "x", "why": "y", "next": "z"}, "active_incidents": 0,
                    "measurements": {"values": {}}, "readiness": [], "findings": []}
    sel = {"kind": "twin_component", "id": "mic", "label": "Microphone", "summary": "Relative sound level -42.1 dBFS; no clipping", "detail": "INMP441 I2S microphone (uncalibrated dBFS)", "source": "Digital Twin", "ignored": "x"}
    ctx, chips = C.build_context(D(), "PHYSICAL", "twin", ["measurements", "evidence"], None, None, sel)
    assert ctx["selected_item"]["kind"] == "twin_component" and ctx["selected_item"]["id"] == "mic" and "ignored" not in ctx["selected_item"]
    assert any(c["label"].startswith("Selected: Microphone") for c in chips)
    assert ctx["page"] == "Digital Twin"


def test_epoch_stamped_readings_and_session_relative_events_share_one_axis(tmp_path):
    """Real v2 recordings stamp readings with the wall clock and events with seconds since the start: replay needs both on one axis."""
    import time
    r = SessionRecorder(base_dir=tmp_path / "s")
    sid = r.start_session("PHYSICAL", trigger="test")
    base = time.time()
    for k in range(5):
        r.record_reading({"t": base + k, "rpm": {"value": 100.0 + k, "valid": True}})
    r.record_event("RFID_LOCAL_ACTION", "INFO", "TAP act=START rsn=ok tag=abc")
    r.stop_session()
    d = r.get_session_rows(sid)
    assert d["t0"] == pytest.approx(base, abs=0.01) and [row[0] for row in d["rows"]] == [0.0, 1.0, 2.0, 3.0, 4.0]
    ev = [e for e in d["events"] if e["type"] == "RFID_LOCAL_ACTION"][0]
    assert -1.0 < ev["time_s"] < 3.0                                                  # on the readings' axis (seconds from the first reading), not an absolute or session-start value
