"""Unit & integration tests for TORQVA v12 hardware features: INMP441 acoustic frames, RC522 RFID events,
0-3000 RPM operating range, schema-v2 recording + v1 backward compatibility, and compiler profiles.
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from torqva.device.firmware.builder import ENVIRONMENTS as VALID_PROFILES  # noqa: E402     (the build environments the Firmware Manager offers; the Docker sketch compiler's table was removed)
from torqva.device.wire_protocol import FrameError, parse_frame  # noqa: E402
from torqva.intelligence import measurements as M  # noqa: E402
from torqva.intelligence.anomaly import _classify_regime  # noqa: E402
from torqva.intelligence.bench_harness import Rig  # noqa: E402
from torqva.safety.operating_policy import (  # noqa: E402
    HALL_NOISE_FLOOR_RPM,
    HARDWARE_INVENTORY_V12,
    NOMINAL_RPM_MAX,
    NOMINAL_RPM_MIN,
    OVERSPEED_PROTECT_RPM,
    OVERSPEED_WARN_RPM,
)
from torqva.telemetry.device_state import Conn, DeviceModel  # noqa: E402
from torqva.telemetry.recording import READINGS_HEADER, SessionRecorder  # noqa: E402


def _line(obj: dict) -> bytes:
    return json.dumps(obj).encode("utf-8")


def test_wire_protocol_accepts_audio_hw_and_rfid_frames():
    a = parse_frame(_line({
        "t": "audio", "seq": 10, "ts": 1200, "ok": 1, "q": 3, "rms": 0.042, "dbfs": -27.5,
        "pk": 0.11, "cf": 2.6, "f0": 320.0, "fc": 640.0,
        "bl": 42.0, "bm": 48.0, "bh": 10.0, "clip": 0, "cal": 0,
    }))
    assert a["t"] == "audio" and a["dbfs"] == -27.5

    with pytest.raises(FrameError):
        parse_frame(_line({"t": "audio", "seq": 11, "ts": 1300, "ok": 1, "rms": -1.0, "dbfs": 15.0}))

    hw = parse_frame(_line({
        "t": "hw", "seq": 12, "ts": 1400, "sens": [1, 1, 1, 1, 1], "rfid": 2, "wifi": 1, "caps": 31, "rpm_nom": 3000,
    }))
    assert hw["t"] == "hw" and hw["rpm_nom"] == 3000.0

    rf = parse_frame(_line({
        "t": "rfid", "seq": 13, "ts": 1500, "ev": "TAP", "rdr": 1, "auth": 1,
        "tag": "a1b2c3d4", "act": "STOP", "rsn": "ALLOWED_STOP",
    }))
    assert rf["t"] == "rfid" and rf["act"] == "STOP"


def test_operating_policy_and_compiler_profiles_support_v12_and_3000_rpm():
    assert NOMINAL_RPM_MIN == 0.0 and NOMINAL_RPM_MAX == 3000.0
    assert OVERSPEED_WARN_RPM == 3150.0 and OVERSPEED_PROTECT_RPM == 3600.0
    assert HALL_NOISE_FLOOR_RPM >= 20000.0
    assert HARDWARE_INVENTORY_V12["board"] == "ESP32-S3 N16R8"
    assert HARDWARE_INVENTORY_V12["operating_range"]["nominal_max_rpm"] == 3000.0
    assert "esp32s3_uart_wireless" in VALID_PROFILES
    assert "esp32s3_uart_wireless_edge_ai" in VALID_PROFILES
    assert "esp32s3_uart" in VALID_PROFILES

    assert _classify_regime(700.0, 30.0, None, True)["regime_key"] == "low_speed"
    assert _classify_regime(1500.0, 50.0, None, True)["regime_key"] == "mid_speed"
    assert _classify_regime(2850.0, 80.0, None, True)["regime_key"] == "high_speed"
    assert _classify_regime(3250.0, 95.0, None, True)["regime_key"] == "overspeed"


def test_device_state_acoustic_freshness_history_and_hw_rfid_tracking():
    st = DeviceModel()
    st.conn = Conn.CONNECTED
    t0 = 1_800_000_000.0
    st.ingest(parse_frame(_line({
        "t": "status", "seq": 1, "ts": 450, "fw": "3.3.0", "wiring": "W2-V12-CH343-UNVERIFIED",
        "limits_v": 1, "state": "OK", "reason": "NONE", "mode": "HW", "drive": "PWM",
        "ctl": 1, "hb_age": 10, "test": 0, "proto": 1, "dev": "TORQVA-01", "blk": "", "fm": 0,
    })), now=t0, wall=t0)
    st.ingest(parse_frame(_line({
        "t": "audio", "seq": 2, "ts": 500, "ok": 1, "q": 3, "rms": 0.03, "dbfs": -30.5,
        "pk": 0.08, "cf": 2.4, "f0": 240.0, "fc": 510.0, "bl": 40.0, "bm": 45.0, "bh": 15.0, "clip": 0,
    })), now=t0, wall=t0)
    st.ingest(parse_frame(_line({
        "t": "hw", "seq": 3, "ts": 510, "sens": [1, 1, 1, 1, 1], "rfid": 1, "wifi": 1, "caps": 31, "rpm_nom": 3000,
    })), now=t0, wall=t0)
    st.ingest(parse_frame(_line({
        "t": "rfid", "seq": 4, "ts": 520, "ev": "TAP", "rdr": 1, "auth": 0,
        "tag": "99aabbcc", "act": "START", "rsn": "DENIED_INTERLOCK",
    })), now=t0, wall=t0)
    st.ingest(parse_frame(_line({
        "t": "fast", "seq": 5, "ts": 550, "rpm": 2400.0, "sp": 2400.0, "duty": 70.0,
        "v": 24.0, "i": 1.35, "p": 32.4, "q": 23,
    })), now=t0, wall=t0)

    assert len(st.history) == 1
    assert st.history[-1]["sound_dbfs"] == -30.5
    assert st.history[-1]["sound_dom_freq"] == 240.0
    snap = st.snapshot(now=t0 + 1.0)
    assert snap["values"]["sound_dbfs"]["value"] == -30.5 and snap["values"]["sound_dbfs"]["valid"] is True
    assert snap["audio"]["valid"] is True and snap["sensor_status"]["microphone"] == "valid"
    assert snap["rfid"]["health"] == 1 and len(snap["rfid"]["events"]) == 1
    assert snap["sensor_health_leds"] == [1, 1, 1, 1, 1]

    # Acoustic channel goes stale after >5 s without audio frame rather than reporting 0
    snap_stale = st.snapshot(now=t0 + 6.5)
    assert snap_stale["values"]["sound_dbfs"]["stale"] is True
    assert snap_stale["sensor_status"]["microphone"] == "stale"


def test_recording_schema_v2_and_v1_backward_compat(tmp_path):
    rec = SessionRecorder(base_dir=tmp_path)
    sid = rec.start_session("PHYSICAL", config={"firmware": "3.3.0"}, trigger="test")
    assert sid
    rec.record_reading({
        "t": 1_800_000_010.0,
        "rpm": {"value": 2400.0, "valid": True},
        "current": {"value": 1.4, "valid": True},
        "voltage": {"value": 24.0, "valid": True},
        "power": {"value": 33.6, "valid": True},
        "housing": {"value": 34.0, "valid": True},
        "sound_dbfs": {"value": -31.2, "valid": True},
        "sound_rms": {"value": 0.027, "valid": True},
        "sound_dom_freq": {"value": 250.0, "valid": True},
        "sound_centroid": {"value": 490.0, "valid": True},
        "sound_valid": True,
        "comm_interruptions": 0,
    })
    rec.stop_session()
    assert "sound_dbfs[dBFS]" in READINGS_HEADER
    csv_txt = (tmp_path / sid / "readings.csv").read_text(encoding="utf-8")
    assert "-31.2" in csv_txt and "250" in csv_txt

    # Legacy v1 CSV without acoustic columns still parses cleanly via AnomalyEngine
    rig = Rig(tmp_path / "legacy_v1_rig")
    v1_dir = tmp_path / "sess_v1"
    v1_dir.mkdir()
    (v1_dir / "readings.csv").write_text(
        "time_s,rpm[rpm],current[A],voltage[V],power[W],housing_temp[C]\n1800000000,1800,1.1,24.0,26.4,32.0\n",
        encoding="utf-8",
    )
    rows = rig.diag.anomaly._read_csv_rows(v1_dir / "readings.csv")
    assert len(rows) == 1 and rows[0]["rpm"] == 1800.0

    # New v2 CSV created above also parses cleanly via _read_csv_rows
    v2_rows = rig.diag.anomaly._read_csv_rows(tmp_path / sid / "readings.csv")
    assert len(v2_rows) == 1 and v2_rows[0]["sound_dbfs"] == -31.2
    shutil.rmtree(v1_dir, ignore_errors=True)


def test_measurements_acoustic_normalization_and_ambient_noise_not_fault(tmp_path):
    rig = Rig(tmp_path / "ac_norm")
    for idx in range(12):
        rig.push(steps=1, rpm=1800.0, cur=1.05, accel=0.02, jitter=(0.4 if idx % 2 == 0 else -0.4), observe=False)
        db = -46.0 + (0.3 if idx % 2 == 0 else -0.3)
        hz = 180.0 + (3.0 if idx % 2 == 0 else -3.0)
        rig.svc.bridge.values["sound_dbfs"] = {"value": db, "valid": True, "stale": False, "origin": "device_measurement", "received_unix": rig.clock()}
        rig.svc.bridge.values["sound_dom_freq"] = {"value": hz, "valid": True, "stale": False, "origin": "device_measurement", "received_unix": rig.clock()}
        rig.svc.bridge.model.history[-1].update({"sound_dbfs": db, "sound_dom_freq": hz})
        rig.diag.observe("PHYSICAL")

    # Inject loud ambient sound ONLY with steady motor electrical/mechanical readings
    for idx in range(6):
        rig.push(steps=1, rpm=1800.0, cur=1.05, accel=0.02, jitter=(0.4 if idx % 2 == 0 else -0.4), observe=False)
        db = -18.0 + (0.3 if idx % 2 == 0 else -0.3)
        hz = 520.0 + (3.0 if idx % 2 == 0 else -3.0)
        rig.svc.bridge.values["sound_dbfs"] = {"value": db, "valid": True, "stale": False, "origin": "device_measurement", "received_unix": rig.clock()}
        rig.svc.bridge.values["sound_dom_freq"] = {"value": hz, "valid": True, "stale": False, "origin": "device_measurement", "received_unix": rig.clock()}
        rig.svc.bridge.model.history[-1].update({"sound_dbfs": db, "sound_dom_freq": hz})
        rig.diag.observe("PHYSICAL")

    meas = rig.diag.measurements("PHYSICAL")
    assert meas["values"]["sound_dbfs"]["source"] == M.MEASURED
    assert "Uncalibrated" in meas["values"]["sound_dbfs"]["note"]
    an = rig.diag.anomaly.state("PHYSICAL")
    assert not any(a.get("severity") in ("warn", "crit") for a in (an.get("anomalies") or []))
