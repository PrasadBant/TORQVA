"""Imported recordings and studio paths: formulas, forged rows, traversal and the security log."""
import csv
import hashlib
import io
import json
import struct
import tracemalloc
import zipfile

import pytest

from torqva.access import security_log
from torqva.device.firmware.studio import StudioError, safe_rel_path
from torqva.telemetry import recording_workspace as rw
from torqva.telemetry.recording import SessionRecorder

READINGS = "time_s,rpm,note\n0.0,-12.5,=HYPERLINK(\"http://x.invalid\")\n0.1,+3,@SUM(A1)\n0.2,-inf,plain\n"


def cells(path):
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.reader(f))


@pytest.fixture()
def ws(tmp_path):
    rec = SessionRecorder(base_dir=tmp_path / "sessions")
    return rw.RecordingWorkspace(rec, index_path=tmp_path / "index.json", annotations_path=tmp_path / "ann.json")


def folder(ws, result):
    return ws.resolve_session_dir(result["session_id"])


def test_imported_formulas_are_stored_as_text_and_numbers_stay_numbers(ws):
    events = "time_s,timestamp_iso,event_type,level,details\n0,x,=cmd|' /C calc'!A0,INFO,-1+2\n"
    got = ws.import_json_payload({"readings_csv": READINGS, "events_csv": events, "name": "a"})
    d = folder(ws, got)
    r = cells(d / "readings.csv")
    assert [x[1] for x in r[1:]] == ["-12.5", "+3", "-inf"]
    assert [x[2] for x in r[1:]] == ["'=HYPERLINK(\"http://x.invalid\")", "'@SUM(A1)", "plain"]
    assert cells(d / "events.csv")[1][2:] == ["'=cmd|' /C calc'!A0", "INFO", "'-1+2"]
    meta = json.loads((d / "session.json").read_text(encoding="utf-8"))
    assert meta["checksums"]["readings_sha256"] == hashlib.sha256((d / "readings.csv").read_bytes()).hexdigest()


def test_a_file_without_formulas_is_stored_byte_for_byte_and_imports_again(ws):
    text = "time_s,rpm\r\n0.0,-5\r\n0.1,6\r\n"
    d = folder(ws, ws.import_json_payload({"readings_csv": text, "name": "b"}))
    assert (d / "readings.csv").read_bytes() == text.encode()
    safe = folder(ws, ws.import_json_payload({"readings_csv": READINGS, "name": "c"}))
    again = folder(ws, ws.import_json_payload({"readings_csv": (safe / "readings.csv").read_text(encoding="utf-8"), "name": "d"}))
    assert cells(again / "readings.csv") == cells(safe / "readings.csv")


def test_the_import_name_cannot_add_rows_to_the_events_file(ws):
    d = folder(ws, ws.import_json_payload({"readings_csv": "time_s,rpm\n0,1\n", "name": "x)\n0,x,FORGED,INFO,row"}))
    r = cells(d / "events.csv")
    assert len(r) == 2 and r[1][2] == "DATASET_IMPORTED"


def test_archive_names_are_never_used_as_paths(ws, tmp_path):
    for bad in ("../readings.csv", "/readings.csv", "a/../../readings.csv"):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr(bad, "time_s,rpm\n0,1\n")
        with pytest.raises(ValueError, match="Unsafe path"):
            ws.import_upload(buf.getvalue(), "a.zip")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("C:evil/readings.csv", "time_s,rpm\n0,1\n")
    d = folder(ws, ws.import_upload(buf.getvalue(), "..\\..\\CON.zip"))
    assert d.parent == tmp_path / "sessions" and not (tmp_path / "evil").exists()


@pytest.mark.parametrize("bad", ["../x.h", "/etc/x.h", "D:x.h", "src/a.h:stream", "\\\\host\\share\\x.h", "src/.env", "src//x.h", ""])
def test_the_studio_refuses_and_records_an_unsafe_path(bad):
    before = security_log.LOG.snapshot(0)["totals"].get("file_refused", 0)
    with pytest.raises(StudioError):
        safe_rel_path(bad)
    assert security_log.LOG.snapshot(0)["totals"]["file_refused"] == before + 1


def test_a_refused_import_is_recorded(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from torqva.access.auth import TokenAuth
    from torqva.api.recording_routes import create_recording_router

    class Store:
        def audit(self, *a, **k):
            pass

    class Service:
        store = Store()
    token = "o" * 40
    auth = TokenAuth([{"sha256": hashlib.sha256(token.encode()).hexdigest(), "user": "p7-op", "role": "operator"}])
    app = FastAPI()
    app.include_router(create_recording_router(Service(), SessionRecorder(base_dir=tmp_path / "s"), auth))
    before = security_log.LOG.snapshot(0)["totals"].get("file_refused", 0)
    r = TestClient(app).post("/api/torqva/recording/import", json={"name": "n", "readings_csv": "no,header\n1,2\n"}, headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 422
    assert security_log.LOG.snapshot(0)["totals"]["file_refused"] == before + 1


def lying_archive(real_mb):
    """readings.csv that declares 100 bytes and decompresses to real_mb megabytes."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        with z.open("readings.csv", "w") as f:
            f.write(b"time_s,rpm\n0,1\n")
            for _ in range(real_mb):
                f.write(b"\n" * (1 << 20))
    return buf.getvalue().replace(struct.pack("<I", 15 + real_mb * (1 << 20)), struct.pack("<I", 100))


def test_an_archive_that_lies_about_its_size_is_not_decompressed_past_it(ws):
    raw = lying_archive(200)
    tracemalloc.start()
    try:
        with pytest.raises(ValueError):
            ws.import_upload(raw, "a.zip")
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 20 << 20


def test_a_compression_that_cannot_be_bounded_is_refused(ws):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_BZIP2) as z:
        z.writestr("readings.csv", "time_s,rpm\n0,1\n")
    with pytest.raises(ValueError, match="unsupported compression"):
        ws.import_upload(buf.getvalue(), "a.zip")


def test_the_update_provisioning_file_with_the_wifi_password_is_owner_only(tmp_path, monkeypatch):
    import getpass
    import runpy
    import sys
    from pathlib import Path

    from torqva.access.file_acl import is_owner_only

    ca = tmp_path / "ca.pem"
    ca.write_text("-----BEGIN CERTIFICATE-----\nnot-a-real-one\n-----END CERTIFICATE-----\n", encoding="ascii")
    script = Path(__file__).resolve().parents[2] / "scripts" / "setup" / "provision_ota.py"
    monkeypatch.setattr(getpass, "getpass", lambda *_a: "canary-password")
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(sys, "argv", [str(script), "--ssid", "TEST-NET", "--base-url", "https://ota.bench.lan", "--ca", str(ca), "--out-dir", str(tmp_path / "out")])
    with pytest.raises(SystemExit) as done:
        runpy.run_path(str(script), run_name="__main__")
    made = tmp_path / "out" / "nvs_torqva_ota.csv"
    assert done.value.code == 0 and "canary-password" in made.read_text(encoding="utf-8") and is_owner_only(made)
