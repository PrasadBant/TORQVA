"""Edge Neural AI: feature reference, dataset integrity, model/INT8, scoring, engine labelling, registry, evidence, telemetry and API isolation.

Everything here runs without hardware. Synthetic and simulated data only; nothing is a physical result.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from torqva.access.auth import TokenAuth
from torqva.api.edge_ai_routes import create_edge_ai_router
from torqva.device import wire_protocol as WP
from torqva.edge_ai import dataset as D
from torqva.edge_ai import evidence as EV
from torqva.edge_ai import features as F
from torqva.edge_ai import model as M
from torqva.edge_ai import registry as R
from torqva.edge_ai import schema as S
from torqva.edge_ai import synth
from torqva.edge_ai.engine import HostEdgeEngine
from torqva.edge_ai.scoring import EdgeScorer, severity_of

P = "/api/torqva/edge-ai"
H = lambda t: {"Authorization": f"Bearer {t}"}
TOKENS = [{"sha256": hashlib.sha256(b"v").hexdigest(), "user": "vera", "role": "viewer"}]

pytestmark = pytest.mark.skipif(not R.versions(), reason="no Edge AI artifact (python -m torqva.edge_ai.pipeline)")


# ----------------------------------------------------------------------------------------------------------------------------------- features
def _sine(freq_hz, amp=0.05, n=S.WINDOW):
    t = np.arange(n) / S.SAMPLE_RATE_HZ
    return F.words_from_float(amp * np.sin(2 * np.pi * freq_hz * t))


def test_a_pure_tone_lands_in_the_expected_band_and_dominates_the_spectrum():
    feats, q = F.extract(_sine(1000.0))
    assert q[0] == S.Q_OK
    bands = feats[0, 8:]
    lo, hi = S.BAND_EDGES_BINS[int(np.argmax(bands))], S.BAND_EDGES_BINS[int(np.argmax(bands)) + 1]
    assert lo * S.BIN_HZ <= 1000.0 < hi * S.BIN_HZ + S.BIN_HZ
    assert abs(feats[0, 4] - 1000.0) < 40.0                                # spectral centroid of a pure tone
    assert feats[0, 5] < 0.01                                              # a tone is far from flat
    assert abs(feats[0, 0] - 20 * np.log10(0.05 / np.sqrt(2))) < 0.2       # relative dBFS of the tone's RMS


def test_silence_clipping_and_wrong_length_are_classified_not_scored():
    _, q = F.extract(np.zeros(S.WINDOW, dtype=np.int32))
    assert q[0] == S.Q_NO_SIGNAL
    loud = F.words_from_float(np.clip(3.0 * np.sin(2 * np.pi * 300 * np.arange(S.WINDOW) / S.SAMPLE_RATE_HZ), -1, 0.9999999))
    f, q = F.extract(loud)
    assert q[0] == S.Q_CLIPPED and np.isfinite(f).all()
    with pytest.raises(ValueError):
        F.extract(np.zeros(100, dtype=np.int32))


def test_dc_offset_does_not_change_the_features():
    base = 0.03 * np.sin(2 * np.pi * 700 * np.arange(S.WINDOW) / S.SAMPLE_RATE_HZ)
    a, _ = F.extract(F.words_from_float(base))
    b, _ = F.extract(F.words_from_float(base + 0.01))
    assert np.allclose(a[:, 1:], b[:, 1:], atol=5e-2, rtol=2e-2)


# ----------------------------------------------------------------------------------------------------------------------------------- datasets
def test_splits_are_disjoint_and_frozen_specs_match_the_stored_manifest():
    D.assert_no_leakage()
    stored = json.loads((D.ARTIFACT_DIR / "dataset_manifest.json").read_text(encoding="utf-8"))
    for name in D.FROZEN:
        assert stored["splits"][name]["spec_sha256"] == D.spec_hash(name), f"frozen split {name} changed after it was frozen"


def test_normaliser_is_fitted_on_training_data_only():
    tr = D.build_table("train")
    n = D.fit_normalizer(tr)
    m = tr.usable()
    assert np.allclose(n.mean, tr.feats[m].mean(axis=0))
    te = D.build_table("test_main")
    assert not np.allclose(n.mean, te.feats[te.usable()].mean(axis=0))      # the test split was not used


def test_ground_truth_never_reaches_the_model_inputs():
    tr = D.build_table("val")
    x = M.model_inputs(tr.feats[tr.usable()], tr.rpm[tr.usable()], D.fit_normalizer(D.build_table("train")))
    assert x.shape[1] == S.MODEL_INPUTS == S.N_FEATURES + 1                 # features plus speed only: no label, severity or kind column


def test_every_table_is_labelled_synthetic_or_simulated_and_never_physical():
    for name in ("train", "sim_val"):
        t = D.build_table(name)
        assert t.provenance["verified_physical"] is False
        assert t.provenance["origin"] in ("synthetic", "simulation")


def test_recording_audit_is_read_only_and_reports_no_raw_audio(tmp_path):
    sd = tmp_path / "20990101_000000_physical"
    sd.mkdir()
    (sd / "readings.csv").write_text("time_s,rpm[rpm],sound_dbfs[dBFS]\n1,1500,-40\n2,1500,-41\n", encoding="utf-8")
    (sd / "session.json").write_text(json.dumps({"mode": "PHYSICAL"}), encoding="utf-8")
    before = sorted(p.name for p in sd.iterdir())
    a = D.audit_recordings([tmp_path])
    assert a["sessions"] == 1 and a["physical"] == 1 and a["with_raw_audio"] == 0 and a["suitable_for_acoustic_training"] is False
    assert sorted(p.name for p in sd.iterdir()) == before


# ----------------------------------------------------------------------------------------------------------------------------------- model, ONNX, INT8
def test_the_deployed_architecture_uses_only_embedded_operators_and_is_tiny():
    meta = json.loads((D.ARTIFACT_DIR / "ea-0.1.0" / "metadata.json").read_text(encoding="utf-8"))
    assert set(meta["architecture"]["operators"]) <= {"Gemm", "Relu"}
    assert meta["architecture"]["parameters"] < 2000
    assert meta["architecture"]["int8_artifact_bytes"] < 4096
    assert meta["onnx"]["max_abs_diff_vs_torch"] < 1e-5


def test_int8_reference_tracks_fp32_on_healthy_data():
    art = R.load("ea-0.1.0")
    va = D.build_table("val")
    u = va.usable()
    x = M.model_inputs(va.feats[u][:1500], va.rpm[u][:1500], art.norm)
    s8 = art.int8.scores(x)
    ev = R.evaluation("ea-0.1.0")["test_main"]["quantization"]
    assert ev["spearman_rank_correlation"] > 0.95 and ev["decision_agreement"] > 0.97
    assert np.isfinite(s8).all() and (s8 > 0).all()


def test_training_is_deterministic():
    tr, va = D.build_table("train"), D.build_table("val")
    norm = D.fit_normalizer(tr)
    M.HIDDEN, M.DIMS = (8, 3, 8), (S.MODEL_INPUTS, 8, 3, 8, S.N_FEATURES)
    a, ia = M.train(tr, va, norm, seed=3, epochs=4, patience=50)
    b, ib = M.train(tr, va, norm, seed=3, epochs=4, patience=50)
    x = M.model_inputs(va.feats[va.usable()][:200], va.rpm[va.usable()][:200], norm)
    assert np.array_equal(M.fp32_scores(a, x), M.fp32_scores(b, x))
    assert ia["param_count"] == 449


def test_quantiser_rejects_graphs_with_unsupported_operators(tmp_path):
    import onnx
    from onnx import TensorProto, helper
    g = helper.make_graph([helper.make_node("Sigmoid", ["x"], ["y"])], "g", [helper.make_tensor_value_info("x", TensorProto.FLOAT, [1, 2])],
                          [helper.make_tensor_value_info("y", TensorProto.FLOAT, [1, 2])])
    p = tmp_path / "bad.onnx"
    onnx.save(helper.make_model(g), str(p))
    with pytest.raises(ValueError):
        M.onnx_layers(p)


def test_firmware_header_matches_the_registered_artifact():
    art = R.load("ea-0.1.0")
    hdr = (D.ROOT / "firmware" / "lib" / "torqva_core" / "edge_ai" / "edge_model_data.h")
    assert hdr.exists()
    assert hashlib.sha256(hdr.read_bytes()).hexdigest() == art.meta["artifacts"]["edge_model_data.h"]
    assert M.header_text(art.int8, art.norm, art.thresholds, art.version) == hdr.read_text(encoding="utf-8")


# ----------------------------------------------------------------------------------------------------------------------------------- scoring state machine
def _run(scorer, seq):
    return [scorer.update(m, r, q).state for m, r, q in seq]


def test_persistence_hysteresis_and_abstention():
    sc = EdgeScorer([1.0, 1.0, 1.0, 1.0])
    ok = S.Q_OK
    assert _run(sc, [(0.5, 1500, ok)] * 2) == [S.ST_NORMAL] * 2
    assert _run(sc, [(2.0, 1500, ok)]) == [S.ST_SUSPECT]
    assert _run(sc, [(2.0, 1500, ok)] * 3)[-1] == S.ST_ANOMALY
    assert _run(sc, [(0.1, 1500, ok)] * 5)[-1] == S.ST_ANOMALY              # needs 6 quiet windows to clear
    assert _run(sc, [(0.1, 1500, ok)])[-1] == S.ST_NORMAL
    assert _run(sc, [(2.0, 0.0, ok)]) == [S.ST_NOT_RUNNING]
    assert _run(sc, [(2.0, None, ok)]) == [S.ST_UNAVAILABLE]
    assert _run(sc, [(2.0, 1500, S.Q_CLIPPED)]) == [S.ST_UNAVAILABLE]


def test_unusable_input_resets_persistence_so_it_can_never_complete_an_anomaly():
    sc = EdgeScorer([1.0] * 4)
    _run(sc, [(2.0, 1500, S.Q_OK)] * 3)
    _run(sc, [(None, 1500, S.Q_NO_SIGNAL)])
    assert _run(sc, [(2.0, 1500, S.Q_OK)]) == [S.ST_SUSPECT]


def test_severity_bands():
    assert [severity_of(v) for v in (0.5, 1.0, 1.9, 2.0, 3.9, 4.0, 50)] == [0, 1, 1, 2, 2, 3, 3]


def test_an_anomaly_is_never_reported_as_a_fault_probability():
    r = HostEdgeEngine(R.load("ea-0.1.0")).process(synth.make_session(1, "healthy", n_windows=2).words[1], 1500.0)
    assert "probability" not in " ".join(r.keys()).lower()


# ----------------------------------------------------------------------------------------------------------------------------------- host engine labelling
def test_host_inference_is_never_labelled_as_esp32():
    eng = HostEdgeEngine(R.load("ea-0.1.0"))
    w = synth.make_session(2, "healthy", n_windows=3).words[1]
    with pytest.raises(ValueError):
        eng.process(w, 1500.0, source="esp32s3")
    assert eng.process(w, 1500.0)["edge_execution_source"] == "host_python"


def test_engine_abstains_instead_of_inventing_a_score():
    eng = HostEdgeEngine(R.load("ea-0.1.0"))
    s = synth.make_session(5, "mic_dropout", n_windows=30)
    outs = [eng.process(s.words[i], float(s.rpm[i])) for i in range(30)]
    silent = [o for o, w in zip(outs, s.words) if not np.any(w)]
    assert silent and all(o["edge_anomaly_state"] == "UNAVAILABLE" and o["edge_anomaly_score"] in (None, 0.0) for o in silent)
    assert eng.process(s.words[0], None)["edge_input_quality"] == "NO_SPEED_CONTEXT"
    assert eng.process(s.words[0], 0.0)["edge_anomaly_state"] == "NOT_RUNNING"   # a stopped motor abstains; it is not a healthy result and not a fault


def test_clipped_windows_never_become_an_anomaly():
    eng = HostEdgeEngine(R.load("ea-0.1.0"))
    s = synth.make_session(7, "clipping", n_windows=40)
    states = {eng.process(s.words[i], float(s.rpm[i]))["edge_anomaly_state"] for i in range(40) if s.nuisance[i]}
    assert states == {"UNAVAILABLE"}


def test_a_clear_fault_is_detected_and_a_healthy_session_is_not_alarmed():
    art = R.load("ea-0.1.0")
    healthy = synth.make_session(31337, "healthy", n_windows=40)
    faulty = synth.make_session(31338, "imbalance", 1.0, n_windows=40)
    for sess, expect in ((healthy, False), (faulty, True)):
        eng = HostEdgeEngine(art)
        seen = {eng.process(sess.words[i], float(sess.rpm[i]))["edge_anomaly_state"] for i in range(40)}
        assert ("ANOMALY" in seen) == expect, (sess.kind, seen)


def test_simulation_reference_is_a_separate_model_and_never_in_firmware():
    meta = R.load("ea-sim-0.1.0").meta
    assert meta["status"]["firmware_integrated"] is False and meta["dataset"]["provenance"]["origin"] == "simulation"
    assert "edge_model_data.h" not in meta["artifacts"]


# ----------------------------------------------------------------------------------------------------------------------------------- evaluation integrity
def test_evaluation_reports_exist_with_frozen_hashes_and_honest_baselines():
    ev = R.evaluation("ea-0.1.0")
    assert set(ev) == {"test_main", "test_shift"}
    for name, e in ev.items():
        assert e["frozen_spec_sha256"] == D.spec_hash(name) and e["origin"] == "synthetic"
        assert {"fixed_threshold", "regime_level_crest", "statistical_acoustic", "vibration_statistical", "neural_fp32", "neural_int8",
                "fusion_acoustic_vibration", "fusion_multisensor"} <= set(e["methods"])
    meta = json.loads((D.ARTIFACT_DIR / "ea-0.1.0" / "metadata.json").read_text(encoding="utf-8"))
    assert any("inspected once" in n for n in meta["integrity_notes"])       # the early look at test_main is disclosed, not hidden


# ----------------------------------------------------------------------------------------------------------------------------------- telemetry contract
EDGE_OK = '{"t":"edge","seq":7,"ts":1000,"ok":1,"st":4,"q":0,"sev":2,"bin":2,"sc":2.5,"mse":0.5,"th":0.2,"rpm":1500.0,"fus":400,"ius":90,"mx":600,"drop":0,"n":12,"wts":990,"mv":"ea-0.1.0","fv":"edge_feat_v1"}'
EDGE_NO = '{"t":"edge","seq":8,"ts":1500,"ok":0,"st":0,"q":2,"drop":1,"n":13,"wts":1490,"mv":"ea-0.1.0","fv":"edge_feat_v1"}'


def test_edge_frame_parses_and_rejects_malformed_input():
    f = WP.parse_frame(EDGE_OK)
    assert f["st"] == 4 and f["sc"] == 2.5 and f["mv"] == "ea-0.1.0"
    assert WP.parse_frame(EDGE_NO)["ok"] == 0
    with pytest.raises(WP.FrameError):
        WP.parse_frame(EDGE_NO.replace('"drop":1', '"drop":1,"sc":2.0'))      # numbers on an invalid frame
    with pytest.raises(WP.FrameError):
        WP.parse_frame(EDGE_OK.replace('"mv":"ea-0.1.0"', '"mv":"<script>"'))
    with pytest.raises(WP.FrameError):
        WP.parse_frame(EDGE_OK.replace('"st":4', '"st":9'))


def test_a_legacy_device_without_edge_frames_still_reports_no_edge_data():
    from torqva.telemetry.device_state import DeviceModel
    m = DeviceModel()
    assert m.snapshot(0.0)["edge"] is None


# ----------------------------------------------------------------------------------------------------------------------------------- API and isolation
class _Svc:
    """Minimal stand-in for SimulationService: no simulation and a bridge with nothing connected."""
    class bridge:
        @staticmethod
        def snapshot():
            return {"handshake": False}

        class model:
            edge_history = []

    @staticmethod
    def state():
        return {"last_window": None}


@pytest.fixture()
def client():
    app = FastAPI()
    app.include_router(create_edge_ai_router(_Svc(), TokenAuth(TOKENS)))
    return TestClient(app)


def test_api_requires_authentication_and_is_read_only(client):
    assert client.get(f"{P}/models").status_code == 401
    assert client.get(f"{P}/models", headers=H("v")).status_code == 200
    for method in ("post", "put", "delete", "patch"):
        assert getattr(client, method)(f"{P}/models", headers=H("v")).status_code in (404, 405)
    paths = {getattr(r, "path", "") for r in client.app.routes}
    assert not any(any(w in p for w in ("command", "deploy", "train", "flash", "activate")) for p in paths if p.startswith(P))


def test_the_evaluation_route_refuses_a_version_that_is_not_a_plain_artifact_name(client):
    for bad in ("D:x", "..", "a%5Cb", "%2e%2e", "x" * 65, "a b"):
        r = client.get(f"{P}/evaluation/{bad}", headers=H("v"))
        assert r.status_code in (404, 422), (bad, r.status_code)
    assert client.get(f"{P}/evaluation/D:x").status_code == 401                                   # authentication still comes first
    from torqva.edge_ai.service import DEVICE_VERSION, SIM_VERSION
    for good in (DEVICE_VERSION, SIM_VERSION):                                                    # the real artifact names must still get past the name check
        r = client.get(f"{P}/evaluation/{good}", headers=H("v"))
        assert r.status_code == 200 or "unknown model version" not in r.text, (good, r.status_code, r.text[:80])


def test_unavailable_edge_ai_degrades_to_a_reasoned_answer_not_an_error(client):
    r = client.get(f"{P}/overview", params={"mode": "PHYSICAL"}, headers=H("v"))
    assert r.status_code == 200 and r.json()["available"] is False and r.json()["execution_source"] == "unavailable"
    e = client.get(f"{P}/evidence", params={"mode": "SIMULATION"}, headers=H("v")).json()
    assert e["available"] is False and e["state"] == "UNAVAILABLE" and e["advisory"] is True


@pytest.mark.parametrize("stale,valid,word", [(True, True, "stale"), (False, False, "invalid")])
def test_stale_or_invalid_physical_edge_frame_is_never_available_or_healthy(stale, valid, word):
    from torqva.edge_ai.service import EdgeAiService

    class Svc:
        class bridge:
            @staticmethod
            def snapshot():
                return {"handshake": True, "edge": {"valid": valid, "stale": stale, "execution_source": "esp32s3", "state_code": S.ST_NORMAL,
                                                      "score": 0.2, "model_version": "ea-0.1.0"}}

            class model:
                edge_history = []

    out = EdgeAiService(Svc()).overview("PHYSICAL")
    assert out["available"] is False and word in out["reason"]
    assert out["reading"]["edge_ai_valid"] is False


def test_stopped_motor_edge_frame_says_not_running_never_healthy():
    from torqva.edge_ai.service import EdgeAiService

    class Svc:
        class bridge:
            @staticmethod
            def snapshot():
                return {"handshake": True, "edge": {"valid": False, "stale": False, "execution_source": "esp32s3", "state_code": S.ST_NOT_RUNNING,
                                                      "quality_code": 4, "score": None, "model_version": "ea-0.1.0"}}

            class model:
                edge_history = []

    out = EdgeAiService(Svc()).overview("PHYSICAL")
    assert out["available"] is False and "motor is stopped" in out["reason"] and "not a healthy result" in out["reason"]
    assert out["reading"]["edge_anomaly_state"] == "NOT_RUNNING" and out["reading"]["edge_anomaly_score"] is None
    assert out["severity_tier"] == "UNAVAILABLE"


def test_models_endpoint_never_reports_physical_deployment_without_a_device(client):
    m = client.get(f"{P}/models", headers=H("v")).json()
    assert m["available"] and m["physically_deployed_versions"] == []
    for mod in m["models"]:
        assert mod["status"]["physically_deployed"] is False
        assert next(s for s in mod["lifecycle"] if s["stage"] == "physically_deployed")["reached"] is False


def test_scenarios_run_on_host_and_are_labelled_synthetic(client):
    ids = [s["id"] for s in client.get(f"{P}/scenarios", headers=H("v")).json()["scenarios"]]
    assert len(ids) >= 9
    r = client.get(f"{P}/scenarios/imbalance_like", headers=H("v")).json()
    assert r["execution_source"] == "simulated_input" and r["origin"] == "synthetic" and len(r["series"]) == 60
    assert any(p["state"] == "ANOMALY" for p in r["series"][30:]) and all(p["state"] != "ANOMALY" for p in r["series"][:15])
    assert client.get(f"{P}/scenarios/nope", headers=H("v")).status_code == 404
    clip = client.get(f"{P}/scenarios/clipping", headers=H("v")).json()
    assert not any(p["state"] == "ANOMALY" for p in clip["series"] if p["nuisance"])


def test_edge_failure_cannot_break_the_rest_of_the_application(monkeypatch, client):
    from torqva.edge_ai import service as svc_mod

    def boom(*a, **k):
        raise RuntimeError("model file corrupt")
    monkeypatch.setattr(svc_mod.R, "versions", boom)
    r = client.get(f"{P}/models", headers=H("v"))
    assert r.status_code == 200 and r.json()["available"] is False and "corrupt" in r.json()["reason"]


def test_evidence_statements_never_confirm_a_fault_or_pass_off_abstention_as_health():
    st = EV._statement(S.ST_ANOMALY, 3.2, 2, "OK", "esp32s3")
    assert "does not identify a cause or a location" in st
    assert "not a healthy result" in EV._statement(S.ST_UNAVAILABLE, 0, 0, "CLIPPED", "esp32s3")
    assert "not a healthy result" in EV._statement(S.ST_NOT_RUNNING, 0, 0, "MOTOR_STOPPED", "esp32s3")
    assert EV.recovery_comparison(3.0, 0.0, "NOT_RUNNING", True)["verdict"] == "not_assessable"
    assert EV.recovery_comparison(3.0, 1.0, "NORMAL", False)["verdict"] == "not_comparable"
    assert EV.recovery_comparison(3.0, 1.0, "NORMAL", True)["verdict"] == "lower"


class _Reg:
    def __init__(self):
        self.calls = []

    def signal(self, *a, **k):
        self.calls.append(("signal", k["severity"], a[1]))

    def cleared(self, *a, **k):
        self.calls.append(("cleared", a[1]))


def test_only_the_real_device_can_open_an_edge_incident_and_never_above_warn():
    reg = _Reg()
    base = {"state_code": S.ST_ANOMALY, "score": 3.0, "severity": 3, "model_version": "ea-0.1.0", "rpm": 1500, "stale": False}
    assert EV.observe(reg, {**base, "execution_source": "host_firmware_c"}, "RIG-1", None) == []
    assert EV.observe(reg, {**base, "execution_source": "esp32s3", "stale": True}, "RIG-1", None) == []
    assert EV.observe(reg, {**base, "execution_source": "esp32s3"}, "RIG-1", None) == [EV.SIGNATURE]
    assert reg.calls == [("signal", "warn", EV.SIGNATURE)]
    EV.observe(reg, {**base, "execution_source": "esp32s3", "state_code": S.ST_NORMAL}, "RIG-1", None)
    assert reg.calls[-1] == ("cleared", EV.SIGNATURE)


def test_deployed_versions_and_device_view_verify_compiled_model_hash():
    from torqva.edge_ai.service import EdgeAiService

    def make_svc(model_hash):
        class Svc:
            orch = None
            class bridge:
                @staticmethod
                def snapshot():
                    return {"handshake": True, "edge": {
                        "valid": True, "stale": False, "execution_source": "esp32s3", "state_code": S.ST_NORMAL,
                        "score": 0.2, "model_version": "ea-0.1.0", "feature_version": S.FEATURE_VERSION,
                        "model_hash": model_hash, "quantization": "int8",
                    }}
                class model:
                    edge_history = []
        return EdgeAiService(Svc())

    good = make_svc("5d6b6f06276a2a35")
    assert good._deployed_versions() == ["ea-0.1.0"]
    assert good._device_view()["edge_hash_verified"] is True

    bad_npz = make_svc("4b621135a0cca7fc")
    assert bad_npz._deployed_versions() == []
    assert bad_npz._device_view()["edge_hash_verified"] is False


def test_readiness_and_ledger_endpoints_and_hybrid_evidence_context(client):
    r_ready = client.get(f"{P}/readiness", headers=H("v"))
    assert r_ready.status_code == 200 and r_ready.json()["available"] is True
    assert "ready" in r_ready.json() and r_ready.json()["independent_of_motor_operation"] is True
    r_led = client.get(f"{P}/ledger", headers=H("v"))
    assert r_led.status_code == 200 and r_led.json()["available"] is True
    assert r_led.json()["auto_deploy"] is False

    class MockEdge:
        svc = _Svc()

        @staticmethod
        def overview(mode):
            return {"available": True, "execution_source": "esp32s3", "label": "ESP32-S3", "reading": {
                "edge_state_code": S.ST_NORMAL, "edge_anomaly_score": 0.4, "edge_severity": 0,
                "edge_input_quality": "OK", "edge_model_version": "ea-0.1.0", "edge_rpm": 1500.0,
            }}

        @staticmethod
        def acoustic_summary(mode):
            return {"available": True, "stats": {"state": "WITHIN_RANGE"}, "spectrum_available": True}

    ev = EV.summary(MockEdge(), "PHYSICAL")
    assert ev["hybrid_context"]["advisory_only"] is True
    assert ev["hybrid_context"]["merged_into_physical_metrics"] is False
    assert ev["hybrid_context"]["spectrum_available"] is True
    assert ev["hybrid_context"]["classical_stats_state"] == "WITHIN_RANGE"
