"""Edge AI: future physical-learning workflow, bounded capture, and isolation from the control, safety and telemetry paths. Software only."""
from __future__ import annotations

import json
import re
import sys
import threading
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from torqva.device import wire_protocol as WP
from torqva.edge_ai import lifecycle as L
from torqva.edge_ai import schema as S
from torqva.edge_ai import synth
from torqva.edge_ai.capture import MAX_WINDOWS, CaptureError, CaptureStore
from torqva.telemetry.device_state import DeviceModel

BACKEND = Path(__file__).resolve().parents[1]


# ------------------------------------------------------------------------------------------------------------------------------ capture
class _Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_capture_is_off_by_default_and_rejects_everything_until_enabled(tmp_path):
    cs = CaptureStore(tmp_path)
    w = synth.make_session(1, "healthy", n_windows=3).words[0]
    assert cs.status() == {"enabled": False}
    assert cs.add_window(w, 1500.0) is False
    assert cs.disable_and_save() is None and list(tmp_path.iterdir()) == []


def test_capture_needs_operator_experiment_and_a_bounded_duration(tmp_path):
    cs = CaptureStore(tmp_path)
    for args in (("", "exp1", 30), ("olga", "bad id!", 30), ("olga", "exp1", 0), ("olga", "exp1", 99999)):
        with pytest.raises(CaptureError):
            cs.enable(*args)


def test_capture_expires_on_its_own_and_is_bounded(tmp_path):
    clk = _Clock()
    cs = CaptureStore(tmp_path, clock=clk)
    w = synth.make_session(1, "healthy", n_windows=3).words[0]
    cs.enable("olga", "exp1", 10)
    assert cs.add_window(w, 1500.0)
    clk.t += 11
    assert cs.add_window(w, 1500.0) is False and cs.status()["enabled"] is False
    cs2 = CaptureStore(tmp_path / "b", clock=clk)
    cs2.enable("olga", "exp2", 100)
    accepted = sum(cs2.add_window(w, 1500.0) for _ in range(MAX_WINDOWS + 50))
    assert accepted == MAX_WINDOWS
    assert cs2.add_window(w[:100], 1500.0) is False                       # a malformed window is never stored


def test_a_finished_capture_is_unverified_checksummed_and_never_overwritten(tmp_path):
    clk = _Clock()
    cs = CaptureStore(tmp_path, clock=clk)
    cs.enable("olga", "exp1", 30, {"microphone_placement": "housing, 5 cm"})
    s = synth.make_session(2, "healthy", n_windows=5)
    for i in range(5):
        cs.add_window(s.words[i], s.rpm[i])
    m = cs.disable_and_save("ran smoothly")
    assert m["qualification"] == "unverified" and m["origin"] == "physical_capture" and m["windows"] == 5 and len(m["sha256"]) == 64
    assert L.qualify_session(m) == "unverified_physical"                  # capture alone never makes data trusted
    cs.enable("olga", "exp1", 30)
    cs.add_window(s.words[0], 1500.0)
    with pytest.raises(FileExistsError):
        cs.disable_and_save()


# ------------------------------------------------------------------------------------------------------------------------------ qualification
def test_synthetic_and_simulated_data_can_never_become_physical_categories():
    assert L.qualify_session({"origin": "synthetic"}, {"condition": "healthy", "operator_confirmed": True, "sensors_ok": True, "driven_at_speed": True}) == "synthetic"
    assert L.qualify_session({"origin": "simulation"}, {"condition": "healthy", "operator_confirmed": True, "sensors_ok": True, "driven_at_speed": True}) == "simulation"
    assert L.qualify_session({"origin": "physical_capture", "synthetic": True}) == "synthetic"
    assert L.qualify_session({"origin": "something_else"}) == "rejected"
    assert L.qualify_session({"origin": "physical_capture"}) == "rejected"             # no checksum or operator


def test_verified_categories_need_explicit_operator_evidence():
    meta = {"origin": "physical_capture", "sha256": "a" * 64, "operator": "olga"}
    assert L.qualify_session(meta) == "unverified_physical"
    ok = {"condition": "healthy", "operator_confirmed": True, "sensors_ok": True, "driven_at_speed": True}
    assert L.qualify_session(meta, ok) == "verified_healthy"
    assert L.qualify_session(meta, {**ok, "sensors_ok": False}) == "unverified_physical"
    assert L.qualify_session(meta, {"condition": "fault", "operator_confirmed": True}) == "unverified_physical"
    assert L.qualify_session(meta, {"condition": "fault", "operator_confirmed": True, "independent_confirmation": True}) == "confirmed_fault"


def test_readiness_reports_exactly_what_is_missing_and_never_mentions_motor_operation():
    none = L.readiness([])
    assert none["ready"] is False and len(none["missing"]) == 3 and none["independent_of_motor_operation"] is True
    sess = [{"category": "verified_healthy", "windows": 400, "rpm_mean": r} for r in (600, 1200, 1800, 2400) * 6]
    assert L.readiness(sess)["ready"] is True
    assert L.readiness([{**s, "category": "unverified_physical"} for s in sess])["ready"] is False
    assert L.readiness([{"category": "synthetic", "windows": 10 ** 6, "rpm_mean": 1500}] * 50)["ready"] is False


# ------------------------------------------------------------------------------------------------------------------------------ champion / challenger / ledger
def _m(auroc, fpr, rec):
    return {"auroc": auroc, "false_positive_rate": fpr, "recall": rec}


def test_champion_challenger_recommends_but_never_deploys():
    better = L.compare_champion_challenger(_m(0.90, 0.010, 0.70), _m(0.95, 0.010, 0.75))
    assert better["recommend_promotion"] is True and better["auto_deploy"] is False and "human" in better["next_step"]
    assert L.compare_champion_challenger(_m(0.90, 0.010, 0.70), _m(0.91, 0.010, 0.75))["recommend_promotion"] is False        # inside the margin
    assert L.compare_champion_challenger(_m(0.90, 0.010, 0.70), _m(0.97, 0.050, 0.90))["recommend_promotion"] is False        # more false alarms
    assert L.compare_champion_challenger(_m(0.90, 0.010, 0.70), _m(0.97, 0.010, 0.60))["recommend_promotion"] is False        # lower recall
    assert not any(hasattr(L, n) for n in ("deploy", "activate", "flash", "ota_push"))


def test_ledger_is_append_only_needs_a_named_human_and_finds_the_rollback_target(tmp_path):
    led = L.ModelLedger(tmp_path / "ledger.json")
    led.append("candidate", "ea-0.2.0", "pipeline")
    with pytest.raises(ValueError):
        led.append("deployed", "ea-0.2.0", "")
    with pytest.raises(ValueError):
        led.append("auto_deploy", "ea-0.2.0", "x")
    led.append("deployed", "ea-0.1.0", "olga")
    assert led.rollback_target() is None
    led.append("deployed", "ea-0.2.0", "olga")
    assert led.rollback_target() == "ea-0.1.0"
    assert [e["kind"] for e in led.events()] == ["candidate", "deployed", "deployed"]


def test_acoustic_drift_detects_a_real_shift_and_ignores_noise():
    rng = np.random.default_rng(0)
    mean, std = np.full(S.N_BANDS, -60.0), np.full(S.N_BANDS, 2.0)
    same = mean + rng.normal(0, 2.0, (80, S.N_BANDS))
    assert L.acoustic_drift(mean.tolist(), std.tolist(), same)["drifted"] is False
    moved = same.copy()
    moved[:, 5] += 12.0
    d = L.acoustic_drift(mean.tolist(), std.tolist(), moved)
    assert d["drifted"] is True and int(np.argmax(np.abs(d["band_z"]))) == 5
    assert L.acoustic_drift(mean.tolist(), std.tolist(), same[:5])["available"] is False


# ------------------------------------------------------------------------------------------------------------------------------ isolation
def _fast(seq, ts, rpm):
    return json.dumps({"t": "fast", "seq": seq, "ts": ts, "rpm": rpm, "sp": 1500.0, "duty": 30.0, "v": 12.0, "i": 1.1, "p": 13.2, "q": 63})


def _edge(seq, ts, st=4):
    return json.dumps({"t": "edge", "seq": seq, "ts": ts, "ok": 1, "st": st, "q": 0, "sev": 3, "bin": 2, "sc": 9.0, "mse": 2.0, "th": 0.2, "rpm": 1500.0,
                       "fus": 400, "ius": 90, "mx": 600, "drop": 0, "n": 5, "wts": ts, "mv": "ea-0.1.0", "fv": "edge_feat_v1"})


def _feed(with_edge: bool):
    m = DeviceModel()
    seq = 1
    for i in range(30):
        m.ingest(WP.parse_frame(_fast(seq, 100 * i, 1480.0 + i)), now=10.0 + i * 0.1, wall=1.0e9 + i * 0.1)
        seq += 1
        if with_edge and i % 3 == 0:
            m.ingest(WP.parse_frame(_edge(seq, 100 * i)), now=10.0 + i * 0.1, wall=1.0e9 + i * 0.1)
            seq += 1
    return m, m.snapshot(10.0 + 30 * 0.1)


def test_edge_frames_do_not_change_any_other_telemetry_value_or_cause_sequence_gaps():
    a, sa = _feed(False)
    b, sb = _feed(True)
    for key in ("rpm", "current", "voltage", "power"):
        va, vb = (sa["values"].get(key) or {}).get("value"), (sb["values"].get(key) or {}).get("value")
        assert va == vb, key
    assert b.counters["gaps"] == a.counters["gaps"] == 0 and b.counters["duplicates"] == 0
    assert sa["edge"] is None and sb["edge"]["state_code"] == 4


def test_a_malformed_edge_frame_is_rejected_without_touching_state():
    m, before = _feed(False)
    with pytest.raises(WP.FrameError):
        WP.parse_frame('{"t":"edge","seq":999,"ts":1,"ok":1}')
    assert m.snapshot(13.0)["values"].get("rpm") == before["values"].get("rpm")


ALLOWED = {"torqva/edge_ai", "torqva/api/edge_ai_routes.py", "torqva/intelligence/diagnostics.py", "torqva/intelligence/copilot", "main.py"}


def test_no_motor_control_safety_command_or_access_code_depends_on_edge_ai():
    offenders = []
    for sub in ("control", "safety", "access", "device", "telemetry", "simulation", "analysis", "models"):
        for p in (BACKEND / "torqva" / sub).rglob("*.py"):
            txt = p.read_text(encoding="utf-8", errors="replace")
            # A code dependency is an import of the Edge AI package or use of its classes. A firmware build-profile NAME that contains "edge_ai"
            # (device/firmware/compiler.py VALID_PROFILES) is a string, not a dependency.
            if re.search(r"^\s*(from|import)\s+torqva\.(edge_ai|api\.edge_ai_routes)\b", txt, re.M) or "EdgeAi" in txt or "edge_ai." in txt:
                offenders.append(str(p.relative_to(BACKEND)))
    assert offenders == [], f"control/safety/device code must not depend on Edge AI: {offenders}"


def test_the_edge_ai_package_cannot_reach_a_motor_command():
    banned = ("torqva.control", "torqva.safety", "bridge.send", "send_command", "ManualControl", "serial_bridge", "motor_command")
    for p in (BACKEND / "torqva" / "edge_ai").glob("*.py"):
        txt = p.read_text(encoding="utf-8")
        for b in banned:
            assert b not in txt, f"{p.name} references {b}"


def test_concurrent_edge_inference_does_not_disturb_a_running_simulation():
    from torqva.service import SimulationService
    from torqva.edge_ai.service import EdgeAiService

    def run(load: bool):
        svc = SimulationService()
        svc.start(None, 0.0, None, 11, 1500.0, 0)
        stop = threading.Event()
        edge = EdgeAiService(svc)
        errs = []

        def hammer():
            while not stop.is_set():
                try:
                    edge.run_scenario("imbalance_like", 20)
                    edge.overview("SIMULATION")
                except Exception as e:                                      # pragma: no cover
                    errs.append(e)
        ts = [threading.Thread(target=hammer, daemon=True) for _ in range(3)] if load else []
        for t in ts:
            t.start()
        svc.step(40)
        stop.set()
        for t in ts:
            t.join(timeout=10)
        w = svc.state()["last_window"]
        return (round(w["rpm"], 6), round(w["current"], 6), round(w["housing"], 6)), errs

    quiet, e0 = run(False)
    loaded, e1 = run(True)
    assert quiet == loaded and not e0 and not e1


# ------------------------------------------------------------------------------------------------------------------------------ recording compatibility
def _session(tmp_path, with_edge):
    import csv
    import zipfile
    from torqva.telemetry.recording import READINGS_HEADER, SessionRecorder
    rec = SessionRecorder(tmp_path)
    sid = rec.start_session("PHYSICAL", {}, trigger="manual")
    rec.record_reading({"t": 1.0, "rpm": {"value": 1500.0, "valid": True}})
    if with_edge:
        rec.record_edge({"t": rec.start_wall + 1.0, "state": "ANOMALY", "score": 3.1234, "threshold": 0.3, "severity": 2, "quality": "OK", "rpm": 1500.0,
                         "model_version": "ea-0.1.0", "execution_source": "esp32s3"})
        rec.record_edge({"t": rec.start_wall + 2.0, "state": "UNAVAILABLE", "score": None, "threshold": None, "severity": None, "quality": "CLIPPED", "rpm": None,
                         "model_version": "ea-0.1.0", "execution_source": "esp32s3"})
    meta = rec.stop_session()
    d = rec.resolve_session_dir(sid)
    return rec, sid, d, meta, READINGS_HEADER, csv, zipfile


def test_edge_data_goes_to_an_optional_sidecar_and_the_existing_recording_format_is_untouched(tmp_path):
    rec, sid, d, meta, header, csv, zipfile = _session(tmp_path, True)
    assert list(csv.reader(open(d / "readings.csv", encoding="utf-8")))[0] == header          # the existing column set is unchanged
    rows = list(csv.reader(open(d / "edge.csv", encoding="utf-8")))
    assert rows[0] == rec.EDGE_HEADER and rows[1][1] == "ANOMALY" and rows[1][2] == "3.1234" and rows[1][8] == "esp32s3"
    assert rows[2][2] == "" and rows[2][3] == "" and rows[2][5] == "CLIPPED"               # no value is blank, never a fabricated zero
    assert len(meta["checksums"]["edge_sha256"]) == 64 and "readings_sha256" in meta["checksums"]
    z = zipfile.ZipFile(__import__("io").BytesIO(rec.export_session_zip(sid)))
    assert "edge.csv" in z.namelist() and "readings.csv" in z.namelist()


def test_a_session_without_edge_frames_is_byte_for_byte_the_old_format(tmp_path):
    rec, sid, d, meta, header, csv, zipfile = _session(tmp_path, False)
    assert not (d / "edge.csv").exists() and "edge_sha256" not in meta["checksums"]
    assert set(meta["checksums"]) == {"readings_sha256", "events_sha256"}


def test_record_edge_is_inert_without_an_active_session_and_never_raises(tmp_path):
    from torqva.telemetry.recording import SessionRecorder
    rec = SessionRecorder(tmp_path)
    rec.record_edge({"t": 1.0, "state": "NORMAL", "score": 0.5})
    assert list(tmp_path.iterdir()) == []
