"""Focused unit tests for shared physical evidence, recording schema metadata, reference summaries, and incident learning metadata."""
import hashlib
import json
import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("PYTEST_CURRENT_TEST", "x")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from torqva.intelligence import measurements as M  # noqa: E402
from torqva.intelligence import physical_pages as PP  # noqa: E402
from torqva.intelligence.incidents import IncidentError, IncidentRegistry  # noqa: E402
from torqva.intelligence.recordings import ALLOWED, CLASSES, RecordingAudit, classify_session  # noqa: E402
from torqva.intelligence.references import ReferenceRegistry, eligibility, summarize  # noqa: E402
from torqva.telemetry.recording import READINGS_HEADER  # noqa: E402


def _reading_val(value, *, valid=True, stale=False, at=1_800_000_000.0):
    return {"value": value, "valid": valid, "stale": stale, "origin": "device_measurement", "received_unix": at}


def test_measurements_audio_clipping_preserves_sources_and_surfaces_vib_metadata():
    t0 = 1_800_000_000.0
    snap = {
        "last_rx_unix": t0,
        "values": {
            "rpm": _reading_val(1500.0, at=t0),
            "current": _reading_val(1.2, at=t0),
            "voltage": _reading_val(24.0, at=t0),
            "housing": _reading_val(35.0, at=t0),
            "sound_dbfs": _reading_val(-0.2, at=t0),
            "sound_rms": _reading_val(0.95, at=t0),
            "sound_dom_freq": _reading_val(300.0, at=t0),
            "sound_centroid": _reading_val(640.0, at=t0),
            "sound_crest": _reading_val(1.4, at=t0),
            "vib_rms": _reading_val(0.025, at=t0),
            "vib_o1": _reading_val(0.015, at=t0),
        },
        "audio": {"valid": True, "clipping": True, "cal_status": "UNCCALIBRATED_DBFS"},
        "vib": {"valid": True, "quality": 1, "fs_hz": 400.2, "overruns": 2, "samples": 512},
    }

    out = M.normalize_physical(snap, [], [], now_unix=t0 + 0.5)
    for k in ("sound_dbfs", "sound_rms"):
        assert out[k]["source"] == M.MEASURED
        assert out[k]["clipping"] is True
        assert "Uncalibrated" in out[k]["note"]
        assert "clipping" in out[k]["note"].lower()
    assert "clipping" not in out["sound_dom_freq"]

    assert out["vib_rms"]["source"] == M.DERIVED
    assert out["vib_rms"]["fs_hz"] == 400.2
    assert out["vib_rms"]["overruns"] == 2
    assert out["vib_rms"]["samples"] == 512
    assert "overrun" in out["vib_rms"]["note"].lower()
    assert M.motion_key("PHYSICAL", out) == "vib_rms"
    assert M.motion_key("SIMULATION", {}) == "vib_rms"

    # STALE acoustic reading still reports STALE with clipping limitation
    stale_out = M.normalize_physical(snap, [], [], now_unix=t0 + M.SLOW_STALE_S + 2.0)
    assert stale_out["sound_dbfs"]["source"] == M.STALE
    assert stale_out["sound_dbfs"]["clipping"] is True
    assert "clipping" in stale_out["sound_dbfs"]["note"].lower()
    assert stale_out["vib_rms"]["source"] == M.STALE
    assert M.motion_key("PHYSICAL", stale_out) == "accel_variability"

    # UNAVAILABLE acoustic reading keeps value=None and UNAVAILABLE source even when clipping flag is set
    snap_bad = {
        **snap,
        "values": {**snap["values"], "sound_dbfs": _reading_val(None, valid=False, at=t0)},
        "audio": {"valid": False, "clipping": True},
    }
    unavail_out = M.normalize_physical(snap_bad, [], [], now_unix=t0 + 0.5)
    assert unavail_out["sound_dbfs"]["source"] == M.UNAVAILABLE
    assert unavail_out["sound_dbfs"]["value"] is None
    assert unavail_out["sound_dbfs"]["clipping"] is True


def _write_session(base: Path, name: str, header: str, rows: list[str], extra_meta: dict | None = None) -> Path:
    d = base / name
    d.mkdir(parents=True)
    (d / "readings.csv").write_text(header + "".join(rows), encoding="utf-8")
    (d / "events.csv").write_text("time_s,timestamp_iso,event_type,level,details\n", encoding="utf-8")
    meta = {
        "session_id": name,
        "mode": "PHYSICAL",
        "started_at_unix": 1.8e9,
        "stopped_at_unix": 1.8e9 + 5.0,
        "sample_count": len(rows),
        "duration_s": 5.0,
        "provenance": {"origin": "physical_device", "device_id": "RIG-1", "firmware": "3.3.0", "transport": "usb", "handshake": True, "identity": "verified"},
        "config_snapshot": {"device_build": {"elf": "0123456789abcdef", "src": "0123456789ab"},
                            "runtime_config": {"confirmed": True, "device_version": 12}, "supply_profile": "12V", "calibration_id": "fixture:cfg12"},
        "checksums": {"readings_sha256": hashlib.sha256((d / "readings.csv").read_bytes()).hexdigest(),
                      "events_sha256": hashlib.sha256((d / "events.csv").read_bytes()).hexdigest()},
    }
    if extra_meta:
        meta.update(extra_meta)
    (d / "session.json").write_text(json.dumps(meta), encoding="utf-8")
    return d


def test_recordings_channel_metadata_and_atomic_manifest(tmp_path):
    assert CLASSES == ("VERIFIED_PHYSICAL", "PHYSICAL_UNVERIFIED", "TEST_GENERATED_PHYSICAL", "SIMULATION", "DEVELOPMENT_RUN", "UNKNOWN")
    assert ALLOWED["PHYSICAL_UNVERIFIED"] == {"history": True, "physical_learning": False, "diagnostic_evaluation": False, "benchmarking": False}

    v2_hdr = ",".join(READINGS_HEADER) + "\n"
    v2_row = ",".join(["1800000001.0", "1500.0", "1"] + [""] * (len(READINGS_HEADER) - 3)) + "\n"
    d_v2 = _write_session(tmp_path, "20261202_000001_physical", v2_hdr, [v2_row], {"feature_schema": "torqva-csv-v2"})

    v1_hdr = "time_s,rpm[rpm],rpm_valid,current[A],current_valid,voltage[V],voltage_valid,housing_temp[C],housing_temp_valid\n"
    v1_row = "1800000001.0,1500.0,1,1.1,1,24.0,1,32.0,1\n"
    d_v1 = _write_session(tmp_path, "20261202_000002_physical", v1_hdr, [v1_row])

    d_unk = tmp_path / "20261202_000003_physical"
    d_unk.mkdir()
    (d_unk / "session.json").write_text(json.dumps({"mode": "PHYSICAL"}), encoding="utf-8")

    c_v2 = classify_session(d_v2)
    assert c_v2["class"] == "VERIFIED_PHYSICAL"
    assert c_v2["channels"] == {"has_vib_fifo": True, "has_acoustic": True, "schema": "csv_v2"}

    c_v1 = classify_session(d_v1)
    assert c_v1["class"] == "VERIFIED_PHYSICAL"
    assert c_v1["channels"] == {"has_vib_fifo": False, "has_acoustic": False, "schema": "csv_v1"}

    c_unk = classify_session(d_unk)
    assert c_unk["class"] == "UNKNOWN"
    assert c_unk["channels"] == {"has_vib_fifo": False, "has_acoustic": False, "schema": "unknown"}

    manifest_path = tmp_path / "audit" / "manifest.json"
    audit = RecordingAudit(manifest_path, [tmp_path])
    m = audit.write()
    assert manifest_path.is_file()
    assert m["counts"]["VERIFIED_PHYSICAL"] == 2
    assert not [p for p in manifest_path.parent.iterdir() if p.name.endswith(".tmp")]


def test_active_unverified_session_is_ineligible_and_lookup_cache_tracks_file_growth(tmp_path):
    header = "time_s,rpm[rpm],rpm_valid\n"
    d = _write_session(tmp_path, "20261202_000010_physical", header, ["1800000001,1200,1\n"])
    meta = json.loads((d / "session.json").read_text(encoding="utf-8"))
    meta["stopped_at_unix"] = None
    meta["checksums"] = {}
    meta["provenance"]["identity"] = "unverified"
    (d / "session.json").write_text(json.dumps(meta), encoding="utf-8")
    audit = RecordingAudit(None, [tmp_path])
    first = audit.lookup(d)
    assert first["class"] == "PHYSICAL_UNVERIFIED" and not first["allowed"]["physical_learning"]
    before = first["files"]["readings.csv"]["bytes"]
    with (d / "readings.csv").open("a", encoding="utf-8") as fh:
        fh.write("1800000002,1210,1\n")
    second = audit.lookup(d)
    assert second["files"]["readings.csv"]["bytes"] > before


def test_references_v1_eligibility_and_optional_channel_summaries(tmp_path):
    t0 = 1_800_000_000.0
    v1_rows = [
        {"t": t0 + i * 0.2, "rpm": 1500.0, "current": 1.1, "voltage": 24.0, "housing": 32.0, "duty": 45.0}
        for i in range(220)
    ]
    elig = eligibility(v1_rows, physical=True, device_id="RIG-1", incident_active=False, trip_reported="OK",
                       gates={"min_measured_fraction": 0.95, "min_duration_s": 30.0, "min_samples": 200, "max_rpm_cv_pct": 5.0})
    assert elig["eligible"] is True

    s_v1 = summarize(v1_rows)
    assert set(s_v1) == {"rpm", "current", "voltage", "housing", "power", "operating_point"}

    v2_rows = [
        {**r, "vib_rms": 0.02 + 0.001 * (i % 2), "sound_dbfs": -34.0, "sound_dom_freq": 250.0}
        for i, r in enumerate(v1_rows)
    ]
    s_v2 = summarize(v2_rows)
    assert s_v2["vib_rms"]["n"] == 220 and s_v2["vib_rms"]["mean"] == pytest.approx(0.0205)
    assert s_v2["sound_dbfs"]["mean"] == pytest.approx(-34.0)
    assert s_v2["sound_dom_freq"]["mean"] == pytest.approx(250.0)

    ref_path = tmp_path / "refs.json"
    reg = ReferenceRegistry(ref_path)
    cand = reg.capture(v2_rows, by="tester", physical=True, device_id="RIG-1", incident_active=False, trip_reported="OK")
    assert cand["state"] == "CANDIDATE_PREPARED"
    assert cand["summary"]["vib_rms"]["n"] == 220
    assert ref_path.is_file()
    assert not [p for p in ref_path.parent.iterdir() if p.name.endswith(".tmp")]


def test_physical_pages_evaluation_motion_and_acoustic_summary():
    class FakeDiag:
        def measurements(self, mode):
            assert mode == "PHYSICAL"
            return {
                "handshake": True,
                "telemetry_fresh": True,
                "device_id": "RIG-1",
                "connection": "CONNECTED",
                "counters": {"frames": 10, "duplicates": 0, "gaps": 0, "missing": 0, "malformed": 0, "restarts": 0},
                "values": {
                    "acceleration": {"value": 1.0, "source": M.MEASURED},
                    "accel_variability": {"value": 0.01, "source": M.DERIVED},
                    "vib_rms": {"value": 0.022, "source": M.DERIVED},
                    "vib_o1": {"value": 0.014, "source": M.DERIVED},
                    "sound_dbfs": {"value": -32.5, "source": M.MEASURED},
                    "speed_stability": {"value": 0.2, "source": M.DERIVED},
                    "energy": {"value": 120.0, "source": M.DERIVED},
                    "heating_rate": {"value": 0.5, "source": M.DERIVED},
                },
            }

        def _history(self):
            rows = [
                {"t": 100.0 + i, "rpm": 1500.0, "current": 1.2, "voltage": 24.0, "power": 28.8, "housing": 34.0,
                 "duty": 40.0, "vib_rms": 0.02 + 0.002 * i, "sound_dbfs": -33.0 + 0.5 * i, "sound_dom_freq": 240.0 + 10.0 * i}
                for i in range(4)
            ]
            return rows, {}

        def _workflow_runs(self, mode):
            return []

    ev = PP.evaluation(FakeDiag())
    assert ev["motion"]["motion_key"] == "vib_rms"
    assert ev["motion"]["vibration_rms"]["value"] == 0.022
    assert ev["motion"]["vib_o1"]["value"] == 0.014
    assert ev["motion"]["vib_rms_stats"]["n"] == 4
    assert ev["acoustic"]["sound_dbfs"]["n"] == 4
    assert ev["acoustic"]["sound_dbfs"]["mean"] == pytest.approx(-32.25)
    assert ev["acoustic"]["sound_dom_freq"]["mean"] == pytest.approx(255.0)
    assert ev["acoustic"]["latest"]["value"] == -32.5
    assert ev["acoustic"]["cal_status"] == "UNCALIBRATED_DBFS"
    assert ev["detector"]["status"] == "NOT_AVAILABLE"
    assert ev["benchmark"]["status"] == "NOT_AVAILABLE"


def test_incident_registry_summary_for_learning_is_mode_isolated_and_lightweight():
    t = [100.0]
    reg = IncidentRegistry(None, wall=lambda: t[0])
    p1 = reg.signal("PHYSICAL", "SIG_A", title="A", summary="s", severity="warn", evidence={"summary": "ev1"}, device_id="RIG-1")
    reg.signal("SIMULATION", "SIG_B", title="B", summary="s", severity="warn", evidence={"summary": "sim_ev"})
    t[0] = 110.0
    reg.set_state("PHYSICAL", p1["id"], "RECOVERED", "verified recovery", by="tester", evidence={"summary": "after window"})

    phys_sum = reg.summary_for_learning("PHYSICAL")
    assert phys_sum["mode"] == "PHYSICAL"
    assert phys_sum["total_incidents"] == 1
    assert phys_sum["learning_eligible_count"] == 1
    assert phys_sum["learning_eligible_ids"] == [p1["id"]]
    item = phys_sum["incidents"][0]
    assert item["learning"]["eligible"] is True
    assert "evidence" not in item and "events" not in item and "notes" not in item

    sim_sum = reg.summary_for_learning("SIMULATION")
    assert sim_sum["total_incidents"] == 1
    assert sim_sum["learning_eligible_count"] == 0

    with pytest.raises(IncidentError):
        reg.summary_for_learning("INVALID")


def test_references_reject_synthetic_and_inflated_hall_and_edge_checksums(tmp_path):
    t0 = 1_800_000_000.0
    gates = {"min_measured_fraction": 0.95, "min_duration_s": 30.0, "min_samples": 200, "max_rpm_cv_pct": 5.0}
    good = [
        {"t": t0 + i * 0.2, "rpm": 1500.0, "current": 1.1, "voltage": 24.0, "housing": 32.0, "duty": 45.0, "vib_dom_freq": 25.0}
        for i in range(220)
    ]
    assert eligibility(good, physical=True, device_id="RIG-1", incident_active=False, trip_reported="OK", gates=gates)["eligible"] is True

    sim_tagged = [{**good[0], "origin": "device_firmware_simulation"}, *good[1:]]
    e_sim = eligibility(sim_tagged, physical=True, device_id="RIG-1", incident_active=False, trip_reported="OK", gates=gates)
    assert e_sim["eligible"] is False
    assert any(c["id"] == "E2" and not c["passed"] for c in e_sim["checks"])

    inflated_hall = [{**r, "rpm": 7200.0, "vib_dom_freq": 25.0} for r in good]
    e_hall = eligibility(inflated_hall, physical=True, device_id="RIG-1", incident_active=False, trip_reported="OK", gates=gates)
    assert e_hall["eligible"] is False
    assert any(c["id"] == "E1" and not c["passed"] for c in e_hall["checks"])

    # edge.csv integrity in classify_session
    from torqva.intelligence.recordings import classify_session

    sdir = tmp_path / "20261202_100000_physical"
    sdir.mkdir()
    (sdir / "readings.csv").write_text("time_s,rpm[rpm],rpm_valid\n1800000000,1500,1\n", encoding="utf-8")
    (sdir / "events.csv").write_text("time_s,timestamp_iso,event_type,level,details\n", encoding="utf-8")
    (sdir / "edge.csv").write_text("t,score\n1800000000,0.4\n", encoding="utf-8")
    import json
    (sdir / "session.json").write_text(
        json.dumps({
            "session_id": sdir.name,
            "mode": "PHYSICAL",
            "stopped_at_unix": 1800000010.0,
            "provenance": {"origin": "physical_device", "device_id": "RIG-1", "handshake": True, "identity": "verified"},
            "config_snapshot": {
                "device_build": {"elf": "e1", "src": "s1"},
                "runtime_config": {"confirmed": True, "device_version": 1},
                "supply_profile": "24V" if False else "20V",
                "calibration_id": "cal1",
            },
            "checksums": {
                "readings_sha256": hashlib.sha256((sdir / "readings.csv").read_bytes()).hexdigest(),
                "events_sha256": hashlib.sha256((sdir / "events.csv").read_bytes()).hexdigest(),
                "edge_sha256": hashlib.sha256((sdir / "edge.csv").read_bytes()).hexdigest(),
            },
        }),
        encoding="utf-8",
    )
    assert classify_session(sdir)["dataset_qualification"]["checksums_match"] is True
    (sdir / "edge.csv").write_text("t,score\n1800000000,9.9\n", encoding="utf-8")
    assert classify_session(sdir)["dataset_qualification"]["checksums_match"] is False
