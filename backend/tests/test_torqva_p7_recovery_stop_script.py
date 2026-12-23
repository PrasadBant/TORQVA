"""The STOP contention script (scripts/development/measure_stop_contention.py) still runs against the present command path, and still fails when the path is wrong.
It had stopped working when the session renewal wait was removed, and nothing noticed."""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "development" / "measure_stop_contention.py"


def _module():
    spec = importlib.util.spec_from_file_location("measure_stop_contention", SCRIPT)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    m._load()
    return m


def test_the_script_runs_to_the_end_and_reports_every_case(tmp_path):
    out = tmp_path / "stop.json"
    r = subprocess.run([sys.executable, str(SCRIPT), "--json", str(out)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-2000:]
    res = json.loads(out.read_text(encoding="utf-8"))
    assert res["stop_with_motion_queued_behind_a_write"]["queued_motion_commands_superseded"] == 2
    assert {"stop_alone", "stop_during_a_hello_renewal", "stop_during_an_in_place_renew", "stop_with_motion_waiting_for_the_writer", "stop_when_the_link_fails"} <= set(res)


def test_a_motion_line_after_a_stop_fails_the_check():
    with pytest.raises(AssertionError, match="followed the STOP"):
        _module().check_no_motion_after_stop(["SET_SPEED", "STOP", "START"])


def test_the_queued_case_fails_when_a_stop_no_longer_supersedes(monkeypatch):
    m = _module()

    def only_count(self, cancel_diagnostic_steps=True):
        pass
    monkeypatch.setattr(m.DeviceBridge, "_supersede_pending_motion", only_count)
    monkeypatch.setattr(m, "REPEATS", 1)
    with pytest.raises(AssertionError):
        m.case_queued_behind_a_write()
