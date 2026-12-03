"""ADXL345 vibration features (device-computed from 400 Hz FIFO samples): wire frames, device model, recording, shared measurements and the motion signal choice."""
import csv
import json
import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("PYTEST_CURRENT_TEST", "x")
sys.path.insert(0, str(Path(__file__).parent.parent))

from torqva.device.wire_protocol import FrameError, parse_frame  # noqa: E402
from torqva.intelligence import measurements as M  # noqa: E402
from torqva.telemetry.device_state import Conn, DeviceModel  # noqa: E402
from torqva.telemetry.recording import READINGS_HEADER, SessionRecorder  # noqa: E402


def vib(seq, ok=1, **kw):
    f = {"t": "vib", "seq": seq, "ts": seq * 1000, "ok": ok, "q": 1 if ok else 3, "ovr": 0}
    if ok:
        f.update({"fs": 400.2, "n": 256, "rms": 0.0123, "pk": 0.046, "cf": 3.74, "f0": 25.1, "a0": 0.0118, "bl": 12.0, "bm": 80.0, "bh": 8.0})
    f.update(kw)
    return json.dumps(f)


def model_with(*lines, wall0=100.0):
    m = DeviceModel()
    m.conn = Conn.CONNECTED
    for i, ln in enumerate(lines):
        m.ingest(parse_frame(ln), 1.0 + i, wall0 + i)
    return m


def test_vib_frames_parse_and_an_invalid_window_carries_no_numbers():
    f = parse_frame(vib(1, sh=25.0, o1=0.01, o2=-1.0, o3=-1.0))
    assert f["rms"] == 0.0123 and f["o2"] == -1.0
    assert parse_frame(vib(2, ok=0))["ok"] == 0
    for bad in (vib(3, ok=0, rms=0.1), vib(3, rms=999.0), vib(3, ok=2), vib(3, fs=5.0)):
        with pytest.raises(FrameError):
            parse_frame(bad)
    s = parse_frame(json.dumps({"t": "vsp", "seq": 1, "ts": 1, "f1": 2.0, "df": 4.69, "mg": [1, 2, 3]}))
    assert s["mg"] == [1, 2, 3]
    with pytest.raises(FrameError):
        parse_frame(json.dumps({"t": "vsp", "seq": 1, "ts": 1, "f1": 2.0, "df": 4.69, "mg": [1, -2]}))


def test_snapshot_exposes_features_with_their_source_and_orders_only_when_valid():
    m = model_with(vib(0, sh=25.0, o1=0.011, o2=-1.0, o3=-1.0))
    v = m.snapshot(1.5)["values"]
    assert v["vib_rms"]["value"] == 0.0123 and v["vib_rms"]["unit"] == "g" and v["vibration"]["origin"] == "derived_on_device_from_fifo"
    assert v["vib_o1"]["value"] == 0.011
    assert v["vib_o2"]["value"] is None and not v["vib_o2"]["valid"]                 # outside the usable band: unavailable, never a number
    assert m.snapshot(1.5)["vib"]["shaft_hz"] == 25.0
    plain = model_with(vib(0)).snapshot(1.5)["values"]
    assert plain["vib_o1"]["value"] is None                                           # no valid speed: no order amplitudes at all


def test_an_invalid_window_makes_every_feature_unavailable_not_zero():
    m = model_with(vib(0), vib(1, ok=0))
    v = m.snapshot(2.5)["values"]
    assert v["vib_rms"]["value"] is None and v["vib_rms"]["valid"] is False and v["vibration"]["origin"] == "unavailable"


def test_shared_measurements_label_features_derived_from_measured_samples():
    m = model_with(vib(0, sh=25.0, o1=0.011, o2=0.002, o3=-1.0))
    snap = m.snapshot(1.5)
    out = M.normalize_physical(snap, [], [], now_unix=snap["values"]["vib_rms"]["received_unix"] + 0.5)
    assert out["vib_rms"]["source"] == M.DERIVED and out["vib_rms"]["value"] == 0.0123
    assert "raw ADXL345 samples" in out["vib_rms"]["method"]
    assert out["vib_o3"]["source"] == M.UNAVAILABLE and "band" in out["vib_o3"]["reason"]
    assert M.motion_key("PHYSICAL", out) == "vib_rms"
    assert M.motion_key("PHYSICAL", {}) == "accel_variability" and M.motion_key("SIMULATION", out) == "vib_rms"
    stale = M.normalize_physical(snap, [], [], now_unix=snap["values"]["vib_rms"]["received_unix"] + 30)
    assert stale["vib_rms"]["source"] != M.DERIVED and M.motion_key("PHYSICAL", stale) == "accel_variability"


def test_recording_writes_vibration_columns_and_never_a_stale_window(tmp_path, monkeypatch):
    from torqva.telemetry import recording as R
    for c in ("vib_rms[g]", "vib_peak[g]", "vib_crest", "vib_dom_freq[Hz]", "vib_o1[g]", "vib_fs[Hz]"):
        assert c in READINGS_HEADER
    rec = R.SessionRecorder(base_dir=tmp_path)
    from torqva.telemetry import device_state as DS
    monkeypatch.setattr(DS, "recorder", rec)
    sid = rec.start_session("PHYSICAL")
    fast = lambda seq: json.dumps({"t": "fast", "seq": seq, "ts": seq * 100, "rpm": 900.0, "sp": 900.0, "duty": 30.0, "v": 24.0, "i": 1.0, "p": 24.0, "q": 63})
    m = DeviceModel(); m.conn = Conn.CONNECTED
    m.ingest(parse_frame(vib(0, sh=15.0, o1=0.01, o2=0.0, o3=0.0)), 1.0, 100.0)
    m.ingest(parse_frame(fast(1)), 1.2, 100.2)                  # fresh window: recorded
    m.ingest(parse_frame(fast(2)), 9.0, 108.0)                  # the window is now 8 s old: blank
    rec.stop_session()
    rows = list(csv.DictReader(open(tmp_path / sid / "readings.csv", encoding="utf-8")))
    assert len(rows) == 2
    assert rows[0]["vib_rms[g]"] == "0.0123" and rows[0]["vib_peak[g]"] == "0.0460" and rows[0]["vib_fs[Hz]"] == "400.2" and rows[0]["vib_o1[g]"] == "0.0100"
    assert rows[1]["vib_rms[g]"] == "" and rows[1]["vib_peak[g]"] == "" and rows[1]["vib_fs[Hz]"] == ""
    legacy = tmp_path / "legacy.csv"                           # a v2 file without the new columns is still read by name
    legacy.write_text("time_s,rpm[rpm],rpm_valid" + chr(10) + "1.0,900,1" + chr(10), encoding="utf-8")
    assert list(csv.DictReader(open(legacy)))[0].get("vib_peak[g]") is None
