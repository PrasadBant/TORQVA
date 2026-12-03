"""Edge AI progressive availability (/edge-ai/acoustic): live acoustic monitoring is usable without a neural model, and every neural level
needs its own real evidence. No hardware, no serial port, no network: snapshots are fixtures shaped like DeviceModel.snapshot()."""
from __future__ import annotations

import hashlib
import math
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from torqva.access.auth import TokenAuth
from torqva.api.edge_ai_routes import create_edge_ai_router
from torqva.edge_ai import acoustic as AC
from torqva.edge_ai import registry as R
from torqva.edge_ai import schema as S
from torqva.edge_ai.capture import CaptureStore

NOW = 1_800_000_000.0


def audio(**over):
    a = {"valid": True, "quality": 1, "clipping": False, "rms": 0.00516, "dbfs": -45.75, "peak": 0.0268, "crest_factor": 5.2, "dominant_hz": 249.1,
         "spectral_centroid_hz": 492.3, "band_low_pct": 45.8, "band_mid_pct": 52.7, "band_high_pct": 1.5, "received_unix": NOW - 0.2, "device_ts_ms": 1000, "stale": False}
    a.update(over)
    return a


def snap(rpm=0.0, edge=None, **aud):
    return {"handshake": True, "origin": "physical_device", "firmware": "3.3.0", "identity": "unverified", "device_id": "RIG-1",
            "audio": audio(**aud) if aud.get("_none") is None else None, "edge": edge,
            "values": {"rpm": {"value": rpm, "valid": True, "stale": False}, "sound_dbfs": {"value": -45.75, "valid": True, "stale": False, "origin": "device_measurement"}}}


MODELS = AC.registry_facts(R.ARTIFACT_DIR)


def lv(out, i):
    return next(x for x in out["levels"] if x["id"] == i)


def test_live_acoustic_is_available_without_any_neural_model_and_no_spectrum_is_invented():
    t = AC.AcousticTracker()
    s = snap()
    t.observe(s, "k")
    out = AC.build(s, [{"t": NOW, "sound_dbfs": -45.7, "sound_rms": 0.005, "sound_dom_freq": 249.0, "sound_centroid": 490.0}], t.view(), MODELS, [], None, now=NOW)
    assert out["available"] is True and out["origin"] == "PHYSICAL_DEVICE"
    assert out["latest"]["dbfs"] == -45.75 and out["latest"]["quality"] == "OK"
    assert lv(out, "L1")["status"] == "AVAILABLE"
    assert lv(out, "L2")["status"] == "PARTIAL"
    assert out["spectrum"] is None and out["spectrogram"] is None
    assert "band features only" in out["spectrum_reason"] and "3.3.0" in out["spectrum_reason"]
    assert lv(out, "L3")["status"] == "NOT_READY" and lv(out, "L3")["missing"]
    assert lv(out, "L4")["status"] == "NOT_AVAILABLE" and "synthetic" in lv(out, "L4")["reason"]
    assert lv(out, "L5")["status"] == "NOT_AVAILABLE" and "status.edge is null" in lv(out, "L5")["reason"]
    stages = {p["stage"]: p["status"] for p in out["pipeline"]}
    assert stages["Acoustic spectrum array (device)"] == "MISSING"
    assert stages["On-device neural inference (edge frames)"] == "NOT_DEPLOYED"
    assert stages["INMP441 microphone and I2S capture (device)"] == "WORKING"


@pytest.mark.parametrize("s,expect", [
    ({"handshake": False}, "no device is connected"),
    ({**snap(), "audio": None}, "no microphone summary"),
    (snap(stale=True), "stale"),
    (snap(valid=False, quality=2, dbfs=None), "invalid (quality NO_DATA)"),
])
def test_l1_is_not_available_with_a_precise_reason(s, expect):
    out = AC.build(s, [], {}, MODELS, [], None, now=NOW)
    assert out["available"] is False and lv(out, "L1")["status"] == "NOT_AVAILABLE"
    assert expect in lv(out, "L1")["reason"] and expect in out["reason"]
    assert lv(out, "L2")["status"] == "NOT_AVAILABLE"


def test_clipping_is_reported_partial_and_statistics_abstain():
    t = AC.AcousticTracker()
    s = snap(rpm=1800.0, clipping=True, quality=4)
    t.observe(s, "k")
    out = AC.build(s, [], t.view(), MODELS, [], None, now=NOW)
    assert lv(out, "L1")["status"] == "PARTIAL" and "CLIPPED" in lv(out, "L1")["reason"]
    assert out["stats"]["available"] is False


def _rows(n, rpm, dbfs=-40.0, **over):
    return [{"t": NOW + i, "valid": True, "quality": "OK", "clipping": False, "dbfs": dbfs + (i % 3) * 0.1, "rms": 0.01, "peak": 0.05, "crest_factor": 4.0 + (i % 2) * 0.05,
             "dominant_hz": 300.0 + (i % 4), "spectral_centroid_hz": 800.0 + (i % 5), "band_low_pct": 50.0, "band_mid_pct": 40.0, "band_high_pct": 10.0 + (i % 3) * 0.2,
             "rpm": rpm, **over} for i in range(n)]


def test_statistics_abstain_on_idle_sound_and_a_short_baseline():
    r = AC.robust_change(_rows(50, 0.0), _rows(1, 0.0)[0])
    assert r["available"] is False and "below running speed" in r["reason"]
    r = AC.robust_change(_rows(10, 1800.0), _rows(1, 1800.0)[0])
    assert r["available"] is False and "needs at least" in r["reason"]
    r = AC.robust_change(_rows(50, 1800.0), {**_rows(1, 1800.0)[0], "rpm": None})
    assert r["available"] is False and "speed context" in r["reason"]


def test_statistics_are_speed_conditioned_and_flag_a_change():
    base = _rows(40, 1800.0) + _rows(40, 600.0, dbfs=-20.0)          # a different speed regime must not enter the baseline
    same = {**_rows(1, 1800.0)[0]}
    r = AC.robust_change(base + [same], same)
    assert r["available"] and r["state"] == "WITHIN_RANGE" and r["baseline_rows"] == 40 and r["speed_regime"] == S.speed_bin(1800.0)
    loud = {**same, "dbfs": -25.0}
    r = AC.robust_change(base + [loud], loud)
    assert r["state"] == "CHANGED" and next(f for f in r["features"] if f["key"] == "dbfs")["z"] > AC.STATS_Z_LIMIT
    assert all(math.isfinite(f["z"]) for f in r["features"])


def test_a_device_spectrum_is_used_only_when_present_and_well_formed():
    assert AC.parse_spectrum({"db": [1.0, 2.0, float("nan"), 3.0], "f1": 0, "df": 10}) is None
    assert AC.parse_spectrum({"db": [1.0] * (AC.SPECTRUM_BINS_MAX + 1), "f1": 0, "df": 10}) is None
    assert AC.parse_spectrum({"db": [1.0] * 8, "f1": 0, "df": 0}) is None
    assert AC.parse_spectrum({"band_low_pct": 40, "band_mid_pct": 50, "band_high_pct": 10}) is None
    t = AC.AcousticTracker()
    for k in range(3):
        s = snap(device_ts_ms=1000 + k)
        s["audio"]["spectrum"] = {"db": [-60.0 + i + k for i in range(32)], "f1": 0.0, "df": 250.0, "ts": k, "received_unix": NOW}
        t.observe(s, "k")
    out = AC.build(s, [], t.view(), MODELS, [], None, now=NOW)
    assert out["spectrum"]["df"] == 250.0 and len(out["spectrum"]["db"]) == 32 and out["spectrum_reason"] is None
    assert len(out["spectrogram"]["rows"]) == 3
    assert {p["stage"]: p["status"] for p in out["pipeline"]}["Acoustic spectrum array (device)"] == "WORKING"


def test_tracker_is_bounded_deduplicated_and_reset_per_device_session():
    t = AC.AcousticTracker(maxlen=5, spectra=2)
    for k in range(20):
        t.observe(snap(device_ts_ms=k), "a")
        t.observe(snap(device_ts_ms=k), "a")                          # the same frame polled twice is stored once
    assert len(t.view()["rows"]) == 5
    t.observe(snap(device_ts_ms=99), "b")
    assert len(t.view()["rows"]) == 1


def _edge(**over):
    e = {"valid": True, "state_code": 2, "model_version": "ea-0.1.0", "feature_version": "edge_feat_v1", "score": 0.4, "threshold": 1.0, "inference_us": 900,
         "feature_us": 2100, "execution_source": "esp32s3", "stale": False}
    e.update(over)
    return e


def test_l5_needs_a_fresh_esp32_frame_with_a_registered_model_identity():
    assert lv(AC.build(snap(edge=_edge(execution_source="host_firmware_c")), [], {}, MODELS, [], None, now=NOW), "L5")["status"] == "NOT_AVAILABLE"
    assert lv(AC.build(snap(edge=_edge(stale=True)), [], {}, MODELS, [], None, now=NOW), "L5")["status"] == "NOT_AVAILABLE"
    r = lv(AC.build(snap(edge=_edge(model_version="ea-9.9.9")), [], {}, MODELS, [], None, now=NOW), "L5")
    assert r["status"] == "NOT_AVAILABLE" and "not a registered artifact" in r["reason"]
    r = lv(AC.build(snap(edge=_edge(feature_version="edge_feat_v9")), [], {}, MODELS, [], None, now=NOW), "L5")
    assert r["status"] == "NOT_AVAILABLE" and "feature version mismatch" in r["reason"]
    r = lv(AC.build(snap(edge=_edge(model_hash="deadbeef")), [], {}, MODELS, [], None, now=NOW), "L5")
    assert r["status"] == "NOT_AVAILABLE" and "hash" in r["reason"]
    # a registered synthetic model running on the board is reported, but never as physically validated
    r = lv(AC.build(snap(edge=_edge(quantization="int8", ram_bytes=22888)), [], {}, MODELS, [], None, now=NOW), "L5")
    assert r["status"] == "PARTIAL" and "synthetic-trained" in r["reason"] and "no model hash" in r["reason"]
    assert r["evidence"]["quantization"] == "int8" and r["evidence"]["ram_bytes"] == 22888 and r["evidence"]["inference_ms"] == 0.9
    npz_h = next(m["int8_sha256"] for m in MODELS if m["version"] == "ea-0.1.0")
    r = lv(AC.build(snap(edge=_edge(model_hash=npz_h[:16])), [], {}, MODELS, [], None, now=NOW), "L5")
    assert r["status"] == "NOT_AVAILABLE" and "hash" in r["reason"]        # .npz archive hash must never match firmware compiled hash
    h = next(m["compiled_model_hash"] for m in MODELS if m["version"] == "ea-0.1.0")
    r = lv(AC.build(snap(edge=_edge(model_hash=h[:16])), [], {}, MODELS, [], None, now=NOW), "L5")
    assert r["evidence"]["hash_verified"] is True and r["status"] == "PARTIAL"        # still synthetic-trained


def test_l4_only_with_a_physical_evaluation_and_l3_excludes_synthetic_captures():
    phys = [{"version": "ea-1.0.0", "training_origin": "physical", "evaluation_origins": ["physical"], "feature_version": "edge_feat_v1"}]
    assert lv(AC.build(snap(), [], {}, phys, [], None, now=NOW), "L4")["status"] == "AVAILABLE"
    half = [{"version": "ea-1.0.0", "training_origin": "physical", "evaluation_origins": ["synthetic"]}]
    assert lv(AC.build(snap(), [], {}, half, [], None, now=NOW), "L4")["status"] == "NOT_AVAILABLE"
    caps = [{"category": "synthetic", "windows": 500, "rpm_mean": 1800.0}] * 30 + [{"category": "verified_healthy", "windows": 100, "rpm_mean": 1800.0}]
    l3 = lv(AC.build(snap(), [], {}, MODELS, caps, {"with_raw_audio": 0, "acoustic_summary_physical": 18}, now=NOW), "L3")
    assert l3["status"] == "NOT_READY" and l3["evidence"]["verified_healthy_sessions"] == 1 and l3["evidence"]["excluded_sessions"] == 30
    assert any("1 Hz summaries" in m for m in l3["missing"])


def test_simulation_mode_is_labelled_simulated_and_never_reaches_neural_levels():
    out = AC.build(None, [], {}, MODELS, [], None, "SIMULATION", sim_window={"sound_valid": True, "sound_dbfs": -40.0, "sound_rms": 0.01, "sound_crest": 3.0,
                                                                                 "sound_dom_freq": 300.0, "sound_centroid": 900.0, "rpm": 1800.0})
    assert out["origin"] == "SIMULATED" and lv(out, "L1")["status"] == "AVAILABLE" and "SIMULATED" in lv(out, "L1")["reason"]
    assert lv(out, "L5")["status"] == "NOT_AVAILABLE"
    assert AC.build(None, [], {}, MODELS, [], None, "SIMULATION", sim_window=None)["available"] is False


# ---------------------------------------------------------------------------------------------------------------------------------------- API
class _Model:
    audio_history = [{"t": NOW, "sound_dbfs": -45.7, "sound_rms": 0.005, "sound_dom_freq": 249.0, "sound_centroid": 490.0}]
    edge_history = []


class _Bridge:
    model = _Model
    capture_sink = None

    @staticmethod
    def snapshot():
        return snap()


class _Svc:
    bridge = _Bridge

    @staticmethod
    def state():
        return {"last_window": None}


TOKENS = [{"sha256": hashlib.sha256(b"v").hexdigest(), "user": "vera", "role": "viewer"}]


def test_acoustic_route_needs_a_viewer_and_never_runs_the_recording_audit_on_the_request(tmp_path, monkeypatch):
    import torqva.edge_ai.service as svc_mod
    monkeypatch.setattr(svc_mod, "CaptureStore", lambda: CaptureStore(tmp_path))
    calls = []
    monkeypatch.setattr(svc_mod.D, "audit_recordings", lambda: calls.append(1) or {"with_raw_audio": 0})
    monkeypatch.setattr(svc_mod, "_spawn", lambda target: calls.append("bg"))
    app = FastAPI()
    app.include_router(create_edge_ai_router(_Svc, TokenAuth(TOKENS)))
    c = TestClient(app)
    assert c.get("/api/torqva/edge-ai/acoustic").status_code == 401
    r = c.get("/api/torqva/edge-ai/acoustic?n=5", headers={"Authorization": "Bearer v"}).json()
    assert r["available"] is True and [x["id"] for x in r["levels"]] == ["L1", "L2", "L3", "L4", "L5"]
    assert r["history"]["n"] == 1 and len(r["detail"]["rows"]) == 1
    assert calls == ["bg"]                                           # scheduled in the background, not run inline
    assert lv(r, "L3")["evidence"]["recording_audit"].startswith("not yet computed")
    assert c.get("/api/torqva/edge-ai/acoustic?n=0", headers={"Authorization": "Bearer v"}).status_code == 422
    sim = c.get("/api/torqva/edge-ai/acoustic?mode=SIMULATION", headers={"Authorization": "Bearer v"}).json()
    assert sim["available"] is False and sim["reason"] == "no simulation is running"


def test_inmp441_dropout_and_clipping_degrade_to_warnings_and_auto_restore():
    """Unavailable or clipped microphone streams never crash or block and auto-restore when valid frames resume."""
    down = AC.build(snap(valid=False, quality=1, clipping=False, stale=False, received_unix=NOW - 0.2),
                    [], {}, MODELS, [], None, now=NOW)
    assert down["available"] is False and lv(down, "L1")["status"] == "NOT_AVAILABLE" and "invalid" in down["reason"]
    assert lv(down, "L2")["status"] == "NOT_AVAILABLE"

    clipped = AC.build(snap(valid=True, quality=2, clipping=True, rms=0.99, dbfs=-0.1,
                            dominant_hz=500.0, spectral_centroid_hz=1200.0, stale=False, received_unix=NOW - 0.2),
                       [], {}, MODELS, [], None, now=NOW)
    assert lv(clipped, "L1")["status"] == "PARTIAL"
    assert "clipping" in lv(clipped, "L1")["reason"]

    restored = AC.build(snap(), [], {}, MODELS, [], None, now=NOW)
    assert lv(restored, "L1")["status"] == "AVAILABLE"
    assert lv(restored, "L2")["status"] == "PARTIAL"  # valid frequencies live again without speed-conditioned baseline


def test_end_to_end_asp_and_edge_wire_frames_flow_into_l1_l2_l5_and_hybrid_context():
    import json
    from torqva.device import wire_protocol as WP
    from torqva.telemetry.device_state import Conn, DeviceModel

    dm = DeviceModel()
    dm.conn = Conn.CONNECTED
    reg_hash = next(m["compiled_model_hash"] for m in MODELS if m["version"] == "ea-0.1.0")[:16]
    seq = 1
    dm.ingest(WP.parse_frame(json.dumps({
        "t": "status", "seq": seq, "ts": 100, "fw": "3.3.0-edge", "wiring": "V12", "limits_v": 12,
        "state": "OK", "reason": "NONE", "mode": "HW", "drive": "CLOSED_LOOP", "ctl": 1, "hb_age": 10,
        "test": 0, "proto": 1, "dev": "RIG-1", "blk": "", "fm": 0, "cfg": 12, "es": 0,
    })), now=10.0, wall=NOW - 20.0)
    seq += 1
    tracker = AC.AcousticTracker()
    for i in range(35):
        ts = 1000 + i * 500
        t_now = 10.0 + i * 0.5
        t_wall = NOW - 17.5 + i * 0.5
        dm.ingest(WP.parse_frame(json.dumps({
            "t": "fast", "seq": seq, "ts": ts, "rpm": 1800.0, "sp": 1800.0, "duty": 42.0,
            "v": 12.0, "i": 1.1, "p": 13.2, "q": 31,
        })), now=t_now, wall=t_wall)
        seq += 1
        dbfs = -45.0 + (i % 3) * 0.1 if i < 34 else -22.0
        dm.ingest(WP.parse_frame(json.dumps({
            "t": "audio", "seq": seq, "ts": ts, "ok": 1, "rms": 0.0056, "dbfs": dbfs,
            "pk": 0.028, "cf": 5.0, "f0": 300.0, "fc": 700.0, "bl": 45.0, "bm": 45.0, "bh": 10.0,
            "clip": 0, "q": 1, "cal": 0,
        })), now=t_now, wall=t_wall)
        seq += 1
        if i in (10, 20, 34):
            asp_line = json.dumps({
                "t": "asp", "seq": seq, "ts": ts, "f1": 62.5, "df": 187.5, "fs": 16000, "nfft": 1024,
                "db": [-60 + (15 if b == 1 else 0) + (i % 2) for b in range(40)],
            })
            assert len(asp_line) <= 320 <= WP.MAX_LINE
            dm.ingest(WP.parse_frame(asp_line), now=t_now, wall=t_wall)
            seq += 1
        if i == 34:
            dm.ingest(WP.parse_frame(json.dumps({
                "t": "edm", "seq": seq, "ts": ts, "ml": 1, "mv": "ea-0.1.0", "fv": "edge_feat_v1",
                "mh": reg_hash, "qz": "int8", "fb": 1024, "rb": 18800, "ab": 128,
                "fus": 2100, "ius": 900, "mx": 3100, "n": 40,
            })), now=t_now, wall=t_wall)
            seq += 1
            dm.ingest(WP.parse_frame(json.dumps({
                "t": "edge", "seq": seq, "ts": ts, "ok": 1, "st": 2, "q": 0, "sev": 0, "bin": 2,
                "sc": 0.45, "mse": 0.12, "th": 0.27, "rpm": 1800.0, "fus": 2100, "ius": 900, "mx": 3100,
                "drop": 0, "n": 40, "wts": ts, "mv": "ea-0.1.0", "fv": "edge_feat_v1",
            })), now=t_now, wall=t_wall)
            seq += 1
        snap_i = dm.snapshot(t_now)
        tracker.observe(snap_i, session_key=("RIG-1", "3.3.0-edge", True))

    final_snap = dm.snapshot(10.0 + 34 * 0.5)
    out = AC.build(final_snap, list(dm.audio_history), tracker.view(), MODELS, [], None, now=NOW - 0.5)
    assert lv(out, "L1")["status"] == "AVAILABLE"
    assert lv(out, "L2")["status"] == "AVAILABLE"
    assert out["spectrum"] is not None and len(out["spectrum"]["db"]) == 40
    assert out["spectrogram"] is not None and len(out["spectrogram"]["rows"]) == 3
    assert {p["stage"]: p["status"] for p in out["pipeline"]}["Acoustic spectrum array (device)"] == "WORKING"
    assert out["stats"]["state"] == "CHANGED"
    assert out["operating_classification"]["tier"] in ("WARNING", "CRITICAL")
    assert lv(out, "L5")["status"] == "PARTIAL"
    assert lv(out, "L5")["evidence"]["hash_verified"] is True
    assert lv(out, "L5")["evidence"]["max_total_ms"] == 3.1
    assert out["hybrid_context"]["merged_into_physical_metrics"] is False
    assert final_snap["values"]["rpm"]["value"] == 1800.0
    assert final_snap["values"]["current"]["value"] == 1.1
