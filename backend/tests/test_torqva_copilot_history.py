"""Copilot historical-recording intelligence: resolution, comparability limits, mode separation, clarification. No model, no device."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from torqva.intelligence import copilot as C  # noqa: E402
from torqva.intelligence.diagnostics import DiagnosticsService  # noqa: E402
from torqva.intelligence.incidents import IncidentRegistry  # noqa: E402

HEAD = "time_s,rpm[rpm],rpm_valid,current[A],current_valid,voltage[V],voltage_valid,power[W],power_valid,housing_temp[C],housing_temp_valid,ambient_temp[C],ambient_temp_valid,duty[%],duty_valid,vib_rms[g],vib_rms_valid\n"


class Svc:
    bridge = None
    orch = None
    running = False


def make(base: Path, sid: str, mode: str, rpm: float, vib: float, n: int = 60, temp: float = 40.0):
    d = base / sid
    d.mkdir(parents=True)
    d.joinpath("session.json").write_text(json.dumps({"session_id": sid, "mode": mode, "started_at_unix": 1.8e9, "stopped_at_unix": 1.8e9 + n, "duration_s": n, "sample_count": n}), encoding="utf-8")
    t0 = 0.0 if mode == "SIMULATION" else 1.8e9                              # the simulator stamps seconds since its start
    rows = [f"{t0 + i},{rpm},1,2.0,1,12.0,1,24.0,1,{temp + i * 0.01},1,,0,40,1,{vib},1" for i in range(n)]
    d.joinpath("readings.csv").write_text(HEAD + "\n".join(rows) + "\n", encoding="utf-8")
    d.joinpath("events.csv").write_text("time_s,kind\n", encoding="utf-8")


@pytest.fixture()
def diag(tmp_path):
    base = tmp_path / "s"
    base.mkdir()
    make(base, "20260101_100000_simulation", "SIMULATION", 1500, 0.30)
    make(base, "20260101_110000_simulation", "SIMULATION", 1500, 0.42)
    make(base, "20260101_120000_simulation", "SIMULATION", 800, 0.50)
    make(base, "20260101_130000_physical", "PHYSICAL", 1500, 0.10)
    return DiagnosticsService(Svc(), IncidentRegistry(None), sessions_dir=base)


def run(diag, q, mode="SIMULATION", selection=None):
    ev = list(C.Copilot(diag, ROOT).chat(mode=mode, page="overview", question=q, include=["measurements"], use_model=False, selection=selection))
    return [e for e in ev if e["type"] == "final"][-1]


def test_two_named_recordings_are_compared_deterministically(diag):
    f = run(diag, "Compare 20260101_100000_simulation and 20260101_110000_simulation")
    assert f["fast_path"] == "historical_comparison" and "vib_rms (g) | 0.300 | 0.420 | 0.120 | +40.0 %" in f["text"]
    assert "SIMULATED" in f["text"] and "diagnosed fault" in f["text"]


def test_different_operating_speed_is_reported_as_a_limit(diag):
    f = run(diag, "compare 20260101_110000_simulation with 20260101_120000_simulation")
    assert "mean speed differs" in f["text"] and "operating point" in f["text"]


def test_ambiguous_reference_asks_instead_of_guessing(diag):
    f = run(diag, "Compare this with the previous recording")
    assert f["fast_path"] == "historical_clarification" and "Which recordings" in f["text"] and "20260101_130000_physical" not in f["text"]


def test_selected_recording_plus_previous_uses_the_next_older_one_in_the_same_mode(diag):
    f = run(diag, "Compare this with the previous recording", selection={"session": "20260101_120000_simulation"})
    assert f["fast_path"] == "historical_comparison" and "20260101_110000_simulation" in f["text"] and "physical" not in f["text"].lower().replace("physical measurements", "")


def test_physical_recording_is_never_pulled_into_a_simulation_question(diag):
    f = run(diag, "Compare 20260101_100000_simulation and 20260101_130000_physical")
    assert "can't find 20260101_130000_physical" in f["text"] and "simulation recordings" in f["text"]


def test_no_recordings_and_unknown_ids_say_so(tmp_path):
    empty = DiagnosticsService(Svc(), IncidentRegistry(None), sessions_dir=tmp_path / "none")
    assert "nothing to compare" in run(empty, "compare the last two recordings")["text"]


def test_non_comparison_question_about_recordings_is_not_hijacked(diag):
    f = run(diag, "What is a recording session?")
    assert f.get("fast_path") not in ("historical_comparison", "historical_clarification")


def test_leaked_reasoning_is_detected():
    assert C.LEAK.search("We are given a CONTEXT (JSON) and no DOCUMENTS. The question:")
    assert C.LEAK.search("Okay, so the user wants the temperature")
    assert not C.LEAK.search("**Answer** The temperature is 58.4 C.")
