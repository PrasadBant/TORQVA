"""Simulation recordings that hold rows of another source. Seven real recordings of 24 November to 2 December 2026 do; the patterns here are theirs, the data is made up."""
import json

import pytest
from warehouse_fixtures import row, steady, write_recording

from torqva.intelligence import recordings as REC
from torqva.telemetry.recording import SessionRecorder
from torqva.warehouse.platform import Warehouse

SIM = [row(float(i), rpm=1800.0) for i in range(1, 41)]


@pytest.mark.parametrize("rows", [steady(5) + SIM, SIM + steady(5), steady(40)], ids=["device first", "device later", "device rows only"])
def test_a_simulation_recording_with_device_clock_rows_is_excluded_from_every_use(tmp_path, rows):
    d = write_recording(tmp_path, "20261202_000001_simulation", rows, mode="SIMULATION")
    before = {p.name: p.read_bytes() for p in d.iterdir()}
    c = REC.classify_session(d)
    assert c["class"] == "UNKNOWN" and c["reason"].startswith("contaminated") and c["label"] == "SIMULATION"
    assert c["qualification_flag"] in ("UNQUALIFIED_CONTAMINATED_MIXED_TIME_BASE", "UNQUALIFIED_CONTAMINATED_FOREIGN_CLOCK") and not any(c["allowed"].values())
    assert {p.name: p.read_bytes() for p in d.iterdir()} == before


def test_a_clean_simulation_recording_stays_usable(tmp_path):
    c = REC.classify_session(write_recording(tmp_path, "20261202_000002_simulation", SIM, mode="SIMULATION"))
    assert c["class"] == "SIMULATION" and c["allowed"]["history"]


def test_a_stored_verdict_of_the_older_rules_is_not_used(tmp_path):
    d = write_recording(tmp_path / "rec", "20261202_000003_simulation", steady(40), mode="SIMULATION")
    a = REC.RecordingAudit(tmp_path / "m.json", [tmp_path / "rec"], index_path=tmp_path / "i.json")
    a.write()
    idx = json.loads((tmp_path / "i.json").read_text(encoding="utf-8"))
    idx["version"] = 6
    for e in idx["entries"].values():
        e["audit"].update({"class": "SIMULATION", "allowed": dict(REC.ALLOWED["SIMULATION"])})
    (tmp_path / "i.json").write_text(json.dumps(idx), encoding="utf-8")
    assert REC.RecordingAudit(None, [tmp_path / "rec"], index_path=tmp_path / "i.json").build()["counts"]["UNKNOWN"] == 1
    assert REC.RecordingAudit(None, [tmp_path / "rec"], index_path=tmp_path / "i.json").lookup(d)["class"] == "UNKNOWN"


def test_the_recorder_keeps_the_simulators_clock_when_a_device_row_comes_first(tmp_path):
    """The cause of 20261202_090719: the first row, from the device, set the clock, and the simulator's own rows were refused."""
    rec = SessionRecorder(base_dir=tmp_path)
    sid = rec.start_session("SIMULATION", None)
    rec.record_reading({"t": 1_796_202_439.0, "rpm": 915.0, "rpm_valid": True})
    for k in range(3):
        rec.record_reading({"t": float(k + 1), "rpm": 1800.0, "rpm_valid": True})
    assert rec.stop_session()["rejected_foreign_rows"] == 1
    assert [x.split(",")[0] for x in (tmp_path / sid / "readings.csv").read_text(encoding="utf-8").splitlines()[1:]] == ["1.000", "2.000", "3.000"]
    assert REC.classify_session(tmp_path / sid)["class"] == "SIMULATION"


def test_learning_and_the_historical_analysis_do_not_use_the_rows(tmp_path):
    from torqva.intelligence.learning_hub import ContinuousIntelligenceEngine as Hub
    c = REC.classify_session(write_recording(tmp_path, "20261202_000004_simulation", steady(30) + SIM, mode="SIMULATION"))
    q = {"rows": 10 ** 6, "duration_s": 10 ** 6, "valid_fraction": 1.0, "driven_fraction": 1.0, "rpm_cv_pct": 0.1}
    assert not any(v["eligible"] for v in Hub._task_verdicts("SIMULATION", c, q, None).values())
    own, foreign = REC.own_clock_rows("SIMULATION", [{"t": float(r[0])} for r in steady(30) + SIM])
    assert foreign == 30 and len(own) == 40 and max(r["t"] for r in own) == 40.0
    assert REC.own_clock_rows("SIMULATION", [{"t": 1.8e9}]) == ([], 1)
    assert REC.own_clock_rows("PHYSICAL", [{"t": 1.8e9}, {"t": 1.0}, {"t": 2.0}]) == ([{"t": 1.8e9}], 2)


def test_the_tables_reject_the_rows_hide_the_recording_and_follow_a_new_verdict(tmp_path, monkeypatch):
    rec = tmp_path / "rec"
    write_recording(rec, "20261202_000005_simulation", steady(40), mode="SIMULATION")
    write_recording(rec, "20261202_000006_simulation", steady(5) + SIM, mode="SIMULATION")
    write_recording(rec, "20261202_000007_simulation", SIM, mode="SIMULATION")
    w = Warehouse(tmp_path / "wh", recordings=lambda: [rec])
    w.update()
    n = "SELECT count(*) FROM telemetry"
    assert w.analytics.query(n)["rows"] == [[40]]                             # only the clean recording
    assert w.analytics.query(n, include_excluded=True)["rows"] == [[80]]      # the simulator's rows of the mixed one, and never a device row
    assert w.quality("rec:20261202_000005_simulation")["accepted"] == 0
    with pytest.raises(ValueError):
        w.export({"name": "mixed", "kind": "telemetry", "sources": ["rec:20261202_000006_simulation"]})
    # A changed audit rule reaches the tables although no file changed.
    assert w.update()["sources_done"] == 0
    monkeypatch.setattr(REC, "INDEX_VERSION", REC.INDEX_VERSION + 1)
    assert w.update()["sources_done"] == 3
    w.close()


@pytest.mark.parametrize("rows, own", [(steady(60), 0), (steady(90) + SIM, 40)], ids=["device rows only", "mostly device rows"])
def test_the_page_analyses_never_use_the_foreign_rows(tmp_path, rows, own):
    from torqva.intelligence.diagnostics import DiagnosticsService, IncidentError, IncidentRegistry
    sid = "20261202_000008_simulation"
    write_recording(tmp_path / "rec", sid, rows, mode="SIMULATION")
    diag = DiagnosticsService(None, IncidentRegistry(None), sessions_dir=tmp_path / "rec")
    a = diag.anomaly.analyze_session("SIMULATION", sid)
    assert a["samples"] <= own and bool(a["samples"]) == bool(own) and "another source" in a["time_base_warning"] and a["classification"]["class"] == "UNKNOWN"
    p = diag.prediction.analyze_session("SIMULATION", sid)
    assert p["classification"]["class"] == "UNKNOWN" and (own or p["evaluated"] == 0)
    with pytest.raises(IncidentError):
        diag.analyze_session("SIMULATION", sid, "tester")
    assert diag.analyze_session("SIMULATION", sid, "tester", include_excluded=True)["source"] == "UNVERIFIED_RECORDING"
