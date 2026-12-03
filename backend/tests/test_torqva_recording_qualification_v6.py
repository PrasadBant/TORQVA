"""Recording qualification v6 (SYNTHETIC FIXTURES in tmp_path only; no real recording is read or written).

- a new physical session recorded with the CURRENT live status shape (identity "unverified", authenticated key session, firmware fingerprint) can become
  VERIFIED_PHYSICAL when every evidence criterion is met, and never without the authenticated session for the same device id;
- mixed-clock contamination and out-of-order rows are detected generically;
- unfinalized sessions with data are labelled and never learning-eligible; a changed session is re-classified automatically;
- the recorder never mixes rows or drive commands of another mode into a recording, and adopts device context on the first drive command;
- the simulation service never writes simulator rows into a physical recording, and records the authenticated session in provenance.
"""
from __future__ import annotations

import hashlib
import json
import random
from pathlib import Path

import pytest

from torqva.intelligence.recordings import RecordingAudit, classify_session, identity_evidence
from torqva.telemetry.recording import SessionRecorder, device_config_snapshot

LIVE_PROV = {"origin": "physical_device", "device_id": "RIG-1", "firmware": "3.3.0", "transport": "usb", "handshake": True, "identity": "unverified",
             "session": {"authenticated": True, "key_provisioned": True, "sid": "5a246c175e991a46", "device_id": "RIG-1"}}
LIVE_SNAPSHOT = {"device_build": {"t": "cfgx", "elf": "80535b8345171848", "src": "a5ac8101bf53", "vprof": 12, "supply_profile": "12V"},
                 "config": {"approved_version": 12, "device_version": 12, "confirmed": True}}


def _record(base: Path, prov, ctx, n=400, rpm=1500.0, finalize=True, rnd_seed=7) -> Path:
    rec = SessionRecorder(base_dir=base)
    rec.provenance_provider = lambda m: json.loads(json.dumps(prov))
    sid = rec.start_session("PHYSICAL", ctx, trigger="operator")
    rnd = random.Random(rnd_seed)
    t0 = 1_800_200_000.0
    for i in range(n):
        r = rpm + rnd.gauss(0, 6.0)
        rec.record_reading({"t": t0 + i * 0.1, "rpm": r, "rpm_valid": True, "current": 0.6 + rnd.gauss(0, 0.01), "current_valid": True,
                            "voltage": 12.1, "voltage_valid": True, "power": 7.3, "power_valid": True, "housing": 26.0, "housing_valid": True,
                            "ambient": None, "ambient_valid": False, "duty": 45.0, "duty_valid": True,
                            "vib_rms": 0.05, "vib_rms_valid": True, "vib_dom_freq": r / 60.0, "vib_fs": 400.0,
                            "sound_dbfs": -40.0, "sound_dom_freq": 200.0, "sound_valid": True})
    if finalize:
        rec.stop_session()
    else:
        rec._drain_readings()
    return base / sid


def test_live_status_shape_session_becomes_verified_when_evidence_is_complete(tmp_path):
    ctx = device_config_snapshot(LIVE_SNAPSHOT)
    assert ctx["calibration_id"] == "a5ac8101bf53:cfg12" and ctx["supply_profile"] == "12V"
    c = classify_session(_record(tmp_path / "a", LIVE_PROV, ctx))
    assert c["class"] == "VERIFIED_PHYSICAL", c["reason"]
    dq = c["dataset_qualification"]
    assert dq["identity_verified"] and dq["identity_basis"] == "authenticated_key_session" and dq["lifecycle"] == "FINALIZED" and dq["reasons"] == []
    assert c["allowed"]["physical_learning"] and c["hall_qualified"]


@pytest.mark.parametrize("mutate, reason_part", [
    (lambda p: p.pop("session"), "identity was not verified"),                                              # no authenticated session recorded
    (lambda p: p["session"].update(device_id="RIG-2"), "identity was not verified"),                       # session for another device id
    (lambda p: p["session"].update(authenticated=False, sid=None), "identity was not verified"),           # key present, session not established
    (lambda p: p["session"].update(key_provisioned=False), "identity was not verified"),
    (lambda p: p.update(identity="mismatch"), "identity was not verified"),                                 # a mismatch always wins
])
def test_identity_needs_an_authenticated_session_for_the_same_device(tmp_path, mutate, reason_part):
    prov = json.loads(json.dumps(LIVE_PROV))
    mutate(prov)
    c = classify_session(_record(tmp_path / "b", prov, device_config_snapshot(LIVE_SNAPSHOT)))
    assert c["class"] == "PHYSICAL_UNVERIFIED" and not c["allowed"]["physical_learning"]
    assert any(reason_part in r for r in c["dataset_qualification"]["reasons"])


def test_firmware_fingerprint_and_finalization_are_still_required(tmp_path):
    no_build = classify_session(_record(tmp_path / "c", LIVE_PROV, device_config_snapshot({"config": LIVE_SNAPSHOT["config"]})))
    assert no_build["class"] == "PHYSICAL_UNVERIFIED" and not no_build["dataset_qualification"]["identity_verified"]
    assert identity_evidence(LIVE_PROV, build_ok=False) == (False, None)
    open_s = classify_session(_record(tmp_path / "d", LIVE_PROV, device_config_snapshot(LIVE_SNAPSHOT), finalize=False))
    assert open_s["class"] == "PHYSICAL_UNVERIFIED" and open_s["dataset_qualification"]["lifecycle"] == "UNFINALIZED_WITH_DATA"


def test_mixed_clock_and_backwards_rows_are_flagged_without_touching_files(tmp_path):
    d = _record(tmp_path / "e", LIVE_PROV, device_config_snapshot(LIVE_SNAPSHOT))
    before = {p.name: p.read_bytes() for p in d.iterdir()}
    lines = (d / "readings.csv").read_text(encoding="utf-8").splitlines()
    # Copy into a second folder with 5 simulator-clock rows interleaved (the live 20261201_192509 pattern).
    d2 = tmp_path / "e2" / d.name
    d2.mkdir(parents=True)
    mixed = lines[:100] + [",".join(["%.3f" % (k + 1.0)] + ln.split(",")[1:]) for k, ln in enumerate(lines[100:105])] + lines[100:]
    (d2 / "readings.csv").write_text("\n".join(mixed) + "\n", encoding="utf-8")
    for n in ("events.csv", "session.json"):
        (d2 / n).write_bytes((d / n).read_bytes())
    c = classify_session(d2)
    assert c["class"] == "TEST_GENERATED_PHYSICAL" and "contaminated" in c["reason"] and c["qualification_flag"] == "UNQUALIFIED_CONTAMINATED_MIXED_TIME_BASE"
    assert not any(c["allowed"].values())
    # Unix-time rows out of order (appended twice) are a dataset failure even with all other evidence present.
    d3 = tmp_path / "e3" / d.name
    d3.mkdir(parents=True)
    (d3 / "readings.csv").write_text("\n".join(lines + lines[1:50]) + "\n", encoding="utf-8")
    for n in ("events.csv", "session.json"):
        (d3 / n).write_bytes((d / n).read_bytes())
    c3 = classify_session(d3)
    assert c3["class"] == "PHYSICAL_UNVERIFIED" and c3["time_base"]["backwards_steps"] == 1
    assert {p.name: p.read_bytes() for p in d.iterdir()} == before


def test_a_changed_session_is_reclassified_automatically_and_counts_are_current(tmp_path):
    base = tmp_path / "f"
    d = _record(base, LIVE_PROV, device_config_snapshot(LIVE_SNAPSHOT))
    audit = RecordingAudit(tmp_path / "manifest.json", [base], index_path=tmp_path / "index.json")
    m = audit.write()
    assert m["counts"]["VERIFIED_PHYSICAL"] == 1 and m["rule_version"] and not audit.manifest_stale()
    assert audit.lookup(d)["class"] == "VERIFIED_PHYSICAL"
    with open(d / "readings.csv", "a", encoding="utf-8") as fh:          # a later write into a finalized session (fixture copy in tmp_path)
        fh.write("1.000,1500,1,0.6,1,24.0,1,14.4,1,26,1,,0,45,1,,0,,\n")
    assert audit.lookup(d)["class"] == "TEST_GENERATED_PHYSICAL"          # stale qualification invalidated by the file-stat key
    assert audit.build()["counts"]["VERIFIED_PHYSICAL"] == 0
    assert audit.changed_since_manifest() == [f"{d.name}/readings.csv: changed or missing"]
    raw = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    raw["rule_version"] = 1
    (tmp_path / "manifest.json").write_text(json.dumps(raw), encoding="utf-8")
    assert audit.manifest_stale()


def test_recorder_rejects_rows_and_drive_commands_of_another_mode(tmp_path):
    rec = SessionRecorder(base_dir=tmp_path / "g")
    sid = rec.start_session("PHYSICAL", None, trigger="operator_manual")
    rec.record_reading({"t": 1_800_300_000.0, "rpm": 1500.0, "rpm_valid": True})
    for k in range(5):
        rec.record_reading({"t": float(k + 1), "rpm": 1800.0, "rpm_valid": True, "ambient": 22.0, "ambient_valid": True})
    rec.notify_drive_command("SIMULATION", "SET_SPEED", {"target_rpm": 1800}, config={"fault": None})
    # Operator-started recording without context adopts it from the first physical drive command.
    rec.notify_drive_command("PHYSICAL", "SET_SPEED", {"rpm": 1500}, config=device_config_snapshot(LIVE_SNAPSHOT))
    meta = rec.stop_session()
    assert meta["rejected_foreign_rows"] == 5 and meta["config_snapshot"]["calibration_id"] == "a5ac8101bf53:cfg12"
    d = tmp_path / "g" / sid
    t = [ln.split(",")[0] for ln in (d / "readings.csv").read_text(encoding="utf-8").splitlines()[1:]]
    assert t == ["1800300000.000"]
    ev = (d / "events.csv").read_text(encoding="utf-8")
    assert "FOREIGN_ROWS_REJECTED" in ev and "FOREIGN_DRIVE_COMMAND" in ev and "CONTEXT_RECORDED" in ev
    rec2 = SessionRecorder(base_dir=tmp_path / "h")
    rec2.start_session("SIMULATION", None)
    rec2.record_reading({"t": 1.0, "rpm": 1.0, "rpm_valid": True})
    rec2.record_reading({"t": 1_800_300_000.0, "rpm": 1.0, "rpm_valid": True})          # a device row into a simulation recording
    assert rec2.stop_session()["rejected_foreign_rows"] == 1


def test_simulation_service_never_writes_into_a_physical_recording_and_records_the_key_session(tmp_path, monkeypatch):
    from torqva import service as S
    rec = SessionRecorder(base_dir=tmp_path / "i")
    monkeypatch.setattr(S, "recorder", rec)
    svc = S.SimulationService()
    rec.provenance_provider = svc._recording_provenance

    class _Bridge:
        _auth = {"state": "active", "dev": "RIG-1", "sid": "abc"}

        def snapshot(self):
            return {"origin": "physical_device", "device_id": "RIG-1", "firmware": "3.3.0", "handshake": True, "identity": "unverified",
                    "transport": {"kind": "usb"}, "session": {"state": "active", "active": True, "key_provisioned": True, "sid": "abc"}}
    real_bridge = svc.bridge
    svc.bridge = _Bridge()
    try:
        sid = rec.start_session("PHYSICAL", device_config_snapshot(LIVE_SNAPSHOT), trigger="operator")
        assert rec.active_provenance["session"] == {"authenticated": True, "key_provisioned": True, "sid": "abc", "device_id": "RIG-1"}
        svc.start(None, 0.0, None, 1, 1500.0, 999)
        svc.step(5)
        meta = rec.stop_session()
    finally:
        svc.bridge = real_bridge
        svc.running = False
    assert meta["rejected_foreign_rows"] == 0                       # step() did not even offer simulator rows to the physical session
    assert (tmp_path / "i" / sid / "readings.csv").read_text(encoding="utf-8").count("\n") == 1
    sim_sid = rec.start_session("SIMULATION", None)
    svc.step(3)
    assert rec.stop_session()["sample_count"] == 3
    assert sim_sid != sid


def test_overview_reports_only_recently_observed_conditions_as_present():
    from torqva.intelligence.diagnostics import CONDITION_FRESH_S, DiagnosticsService
    from torqva.intelligence.incidents import IncidentRegistry

    class _Clock:
        t = 1_800_000_000.0

        def __call__(self):
            return self.t

    class _Svc:
        bridge = None
        orch = None
        running = False

    clock = _Clock()
    reg = IncidentRegistry(None, wall=clock)
    diag = DiagnosticsService(_Svc(), reg, wall=clock)
    reg.signal("PHYSICAL", "ANOMALY_X", title="Statistical deviation in motor current", summary="s", severity="crit", evidence={"kind": "x", "summary": "a"})
    incs = reg.list("PHYSICAL")
    meas = {"handshake": True, "telemetry_fresh": True, "values": {"rpm": {}}}
    assert diag._condition("PHYSICAL", meas, incs, incs, [])["state"] == "ABNORMAL_BEHAVIOR_DETECTED"
    clock.t += CONDITION_FRESH_S + 1.0                     # motor stopped: the driven check has not re-observed or cleared it since
    incs = reg.list("PHYSICAL")
    cond = diag._condition("PHYSICAL", meas, incs, incs, [])
    assert cond["state"] == "INVESTIGATION_ONGOING" and "not been re-checked" in cond["explanation"]
    assert reg.list("PHYSICAL")[0]["open"] and reg.list("PHYSICAL")[0]["condition_active"]     # nothing was cleared or resolved
