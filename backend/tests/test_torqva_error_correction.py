"""Regression tests for the error-correction pass: analysis caching quantum, snapshot copies, atomic stores, gravity-removed acceleration,
acceleration recording columns, engine-derived layer states and direct telemetry answers."""
import math
import os
import sys
from pathlib import Path

os.environ.setdefault("PYTEST_CURRENT_TEST", "x")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from torqva.intelligence.snapshots import clone, write_json_atomic  # noqa: E402
from torqva.intelligence.diagnostics import DiagnosticsService  # noqa: E402
from torqva.telemetry.device_state import dynamic_acceleration  # noqa: E402
from torqva.telemetry.recording import READINGS_HEADER  # noqa: E402
from torqva.intelligence.copilot import direct_telemetry_answer  # noqa: E402


def test_analysis_stamp_is_one_second_not_one_frame():
    s = DiagnosticsService._analysis_stamp
    assert s(1000.12) == s(1000.97) == 1000 and s(1001.0) == 1001
    assert s(None) is None and s(float("nan")) is None


def test_clone_is_independent_and_falls_back_for_unpicklable_values():
    a = {"x": [1, {"y": 2}], "t": (1, 2)}
    b = clone(a)
    b["x"][1]["y"] = 9
    assert a["x"][1]["y"] == 2 and b["t"] == (1, 2)
    c = clone({"f": (lambda: 1)})
    assert callable(c["f"])


def test_atomic_write_leaves_no_temporary_file_even_when_the_target_cannot_be_replaced(tmp_path):
    p = tmp_path / "s.json"
    assert write_json_atomic(p, {"a": 1}, prefix="t_") and p.read_text() == '{"a":1}'
    d = tmp_path / "dir_target"
    d.mkdir()
    assert write_json_atomic(d, {"a": 1}, prefix="t_", retries=1) is False          # replacing a directory fails
    assert [x.name for x in tmp_path.iterdir() if x.name.endswith(".tmp")] == []


def _samples(n, vib=0.0, gz=1.0, rate=5.0):
    return [(i / rate, vib * math.sin(2 * math.pi * 0.37 * i / rate), 0.0, gz, i * 200) for i in range(n)]


def test_dynamic_acceleration_removes_gravity_and_orientation():
    r = dynamic_acceleration(_samples(40, vib=0.1))
    assert r["available"] and abs(r["rms_g"] - 0.1 / math.sqrt(2)) < 0.01
    tilted = [(t, z, y, x, ts) for t, x, y, z, ts in _samples(40, vib=0.1)]           # a different mounting gives the same level
    assert abs(dynamic_acceleration(tilted)["rms_g"] - r["rms_g"]) < 1e-9
    assert dynamic_acceleration(_samples(40, vib=0.0))["rms_g"] < 1e-9


def test_dynamic_acceleration_refuses_thin_gappy_or_tilting_windows():
    assert not dynamic_acceleration(_samples(5))["available"]
    gappy = _samples(30)
    gappy = gappy[:20] + [(t + 1.5, x, y, z, ts) for t, x, y, z, ts in gappy[20:]]
    assert not dynamic_acceleration(gappy)["available"]
    tilt = [(i * 0.2, 0.0, 0.0, 1.0 if i < 20 else 0.8, i) for i in range(40)]
    assert "orientation" in dynamic_acceleration(tilt)["reason"]


def test_recording_header_carries_raw_acceleration_and_dynamic_level():
    for c in ("accel_x[g]", "accel_y[g]", "accel_z[g]", "accel_mag[g]", "accel_valid", "dyn_accel[g]"):
        assert c in READINGS_HEADER


class _Diag:
    def __init__(self, vals, reason=None):
        self.vals, self.reason = vals, reason

    def measurements(self, mode):
        return {"values": self.vals, "reason": self.reason}


V = {"rpm": {"label": "Shaft speed", "unit": "rpm", "value": 1200.0, "source": "MEASURED", "age_s": 0.2},
     "housing": {"label": "Housing temperature", "unit": "°C", "value": None, "source": "UNAVAILABLE", "reason": "sensor invalid"},
     "sound_dbfs": {"label": "Acoustic level", "unit": "dBFS", "value": -44.0, "source": "MEASURED"}}


def test_direct_telemetry_answers_come_from_measurements_and_never_invent():
    d = _Diag(V)
    assert "1200 rpm" in direct_telemetry_answer(d, "PHYSICAL", "What is the current RPM?")
    assert "not available" in direct_telemetry_answer(d, "PHYSICAL", "what is the motor temperature?")
    assert "microphone is reporting" in direct_telemetry_answer(d, "PHYSICAL", "is the microphone connected?")
    assert "Not reporting (1)" in direct_telemetry_answer(d, "PHYSICAL", "which sensors are available?")
    assert direct_telemetry_answer(d, "PHYSICAL", "why is the current high?") is None            # interpretation goes through the evidence + model path
    for q in ("which sensors are connected?", "list the sensors", "what sensors are working", "Which sensors are available right now?"):
        assert "Reporting now" in direct_telemetry_answer(d, "PHYSICAL", q), q
    for q in ("Which GPIO is the Hall sensor on?", "What pins does the INA219 sensor use?", "Which sensor contributes most to the anomaly?", "what wire does the Hall sensor use"):
        assert direct_telemetry_answer(d, "PHYSICAL", q) is None, q        # a question ABOUT a sensor is not a request for the list of reporting sensors
    assert "No reading" in direct_telemetry_answer(_Diag({}, "no live telemetry"), "PHYSICAL", "what is the rpm")


def test_engine_layers_use_states_not_blanket_unavailable(tmp_path):
    from torqva.intelligence.incidents import IncidentRegistry
    svc = type("S", (), {"bridge": None, "references": None})()
    d = DiagnosticsService(svc, IncidentRegistry(None))
    d.readiness = lambda mode, meas=None: [
        {"key": "detection", "state": "LIMITED", "detail": "rules running", "page": "diagnostics"},
        {"key": "prediction", "state": "LIMITED", "detail": "thermal forecasting", "page": "predictions"},
        {"key": "investigation", "state": "ANALYSIS_AVAILABLE", "detail": "ready", "page": "tests"},
        {"key": "recovery", "state": "INSUFFICIENT_EVIDENCE", "detail": "needs a recorded intervention", "page": "recovery"},
        {"key": "learning", "state": "REFERENCE_UNAVAILABLE", "detail": "x", "page": "learning"}]
    out = d._engine_layers({"values": {"rpm": {"source": "UNAVAILABLE"}, "voltage": {"source": "MEASURED"}, "current": {"source": "MEASURED"}, "housing": {"source": "MEASURED"}}})
    L = out["layers"]
    assert L["C1"]["status"] == "PARTIALLY AVAILABLE" and L["C4"]["status"] == "AVAILABLE"
    assert L["C5"]["status"] == "AWAITING INTERVENTION" and L["C6"]["status"] == "AWAITING REFERENCE"
    assert out["missing_inputs"] == ["rpm"]                                  # no simulation-only feature (vib_rms, v1x ...) is listed
    assert "vib_rms" not in str(out)


def test_recommendation_event_ids_stay_unique_after_the_event_list_is_capped():
    from types import SimpleNamespace
    from torqva.intelligence import recommendation as R
    eng = R.RecommendationEngine.__new__(R.RecommendationEngine)
    eng.wall = lambda: 1.0
    st = SimpleNamespace(events=[{"id": "REC-EV-PHY-0005"}] * 3)                  # ids already stored (even repeated ones from the old scheme)
    ids = [eng._add_event(st, "PHYSICAL", "k", "s")["id"] for _ in range(R.MAX_EVENTS_PER_MODE + 60)]
    assert len(set(ids)) == len(ids) and ids[0] == "REC-EV-PHY-0006"
