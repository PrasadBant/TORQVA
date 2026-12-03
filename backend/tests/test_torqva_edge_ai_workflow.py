"""Future physical-learning workflow and model-conversion verification, on isolated synthetic fixtures. No hardware, nothing promoted, nothing deployed.

    physical capture -> qualification -> features -> training -> independent validation -> INT8 -> embedded artifact -> firmware build
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from torqva.edge_ai import dataset as D
from torqva.edge_ai import lifecycle as L
from torqva.edge_ai import parity as P
from torqva.edge_ai import registry as R
from torqva.edge_ai import schema as S
from torqva.edge_ai import workflow as W

ROOT = D.ROOT
HEADER = ROOT / "firmware" / "lib" / "torqva_core" / "edge_ai" / "edge_model_data.h"
pytestmark = pytest.mark.skipif(not R.versions(), reason="no Edge AI artifact")


def _snapshot():
    """Everything the fixture workflow must NOT change."""
    files = [HEADER] + sorted((D.ARTIFACT_DIR).rglob("*"))
    return {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in files if p.is_file()} | {"versions": ",".join(R.versions())}


@pytest.fixture(scope="module")
def wf(tmp_path_factory):
    root = tmp_path_factory.mktemp("wf")
    before = _snapshot()
    ids = W.make_fixture_captures(root)
    res = W.run(root, allow_fixture=True)
    return {"root": root, "ids": ids, "res": res, "before": before, "after": _snapshot()}


# ---------------------------------------------------------------------------------------------------------------------------------- the whole workflow
def test_every_stage_runs_and_passes_on_fixtures(wf):
    names = [s["stage"] for s in wf["res"]["stages"]]
    assert names == ["qualification", "promotion_guard", "training_and_validation", "onnx_operators", "firmware_build_host"]
    assert all(s["ok"] for s in wf["res"]["stages"])
    v = next(s for s in wf["res"]["stages"] if s["stage"] == "training_and_validation")
    assert v["healthy_windows"] > 100 and v["fault_windows"] > 100 and v["auroc_int8"] > 0.8


def test_the_generated_artifact_compiles_into_the_real_firmware_and_matches_bit_for_bit(wf):
    b = next(s for s in wf["res"]["stages"] if s["stage"] == "firmware_build_host")
    assert b["vectors"] >= 400 and b["accumulators_bit_identical"] == b["vectors"] and b["max_rel_mse_diff"] < 1e-5


def test_fixtures_are_never_promoted_and_the_run_is_marked_not_deployable(wf):
    q = next(s for s in wf["res"]["stages"] if s["stage"] == "qualification")
    assert q["categories"] == {"synthetic": len(wf["ids"])}
    meta = json.loads((wf["root"] / "artifact" / "metadata.json").read_text(encoding="utf-8"))
    assert meta["fixture"] is True and meta["deployable"] is False and meta["status"]["physically_deployed"] is False
    assert wf["res"]["meta"]["deployable"] is False


def test_the_fixture_run_touches_nothing_outside_its_own_directory(wf):
    assert wf["before"] == wf["after"]                                   # registry, shipped artifacts and the firmware header are byte-identical


def test_a_fixture_run_cannot_be_started_as_a_real_run(wf, tmp_path):
    with pytest.raises(AssertionError) as e:                              # real runs need verified_healthy sessions that pass the readiness gate
        W.run(wf["root"], allow_fixture=False)
    assert "readiness" in str(e.value)


def test_sessions_are_split_by_capture_and_never_straddle_two_splits(wf):
    quals = W.qualify_all(wf["root"])
    sp = W.split_sessions(quals)
    seen = {}
    for name, ss in sp.items():
        for s in ss:
            assert s["session_id"] not in seen, f"{s['session_id']} in {seen[s['session_id']]} and {name}"
            seen[s["session_id"]] = name
    assert sp["train"] and sp["val"] and sp["calib"] and sp["test_healthy"] and sp["test_fault"]
    assert all(s["condition"] == "fault" for s in sp["test_fault"]) and all(s["condition"] == "healthy" for s in sp["train"])


def test_a_tampered_capture_is_refused_before_it_reaches_training(wf, tmp_path):
    quals = W.qualify_all(wf["root"])
    victim = dict(quals[0])
    import shutil
    d = tmp_path / "copy"
    shutil.copytree(victim["dir"], d)
    raw = bytearray((d / "windows.i32").read_bytes())
    raw[100] ^= 0xFF
    (d / "windows.i32").write_bytes(bytes(raw))
    victim["dir"] = str(d)
    with pytest.raises(ValueError, match="checksum"):
        W.table_from_sessions("t", [victim])


def test_real_captures_need_operator_evidence_and_synthetic_ones_can_never_get_it(wf):
    qs = W.qualify_all(wf["root"])
    assert not any(q["category"] in ("verified_healthy", "confirmed_fault") for q in qs)
    assert L.readiness([{**q, "category": q["category"]} for q in qs])["ready"] is False


# ---------------------------------------------------------------------------------------------------------------------------------- reproducibility of the shipped artifact
def test_the_shipped_model_reproduces_exactly_from_its_recorded_seed_and_data(tmp_path):
    r = W.reproduce("ea-0.1.0", tmp_path)
    assert r["onnx_sha256_equal"] and r["header_text_equal"] and r["header_sha256_equal"], r
    assert r["compiled_model_hash_equal"], r
    assert r["int8_weights_equal"] and r["norm_equal"] and r["thresholds_equal"], r


# ---------------------------------------------------------------------------------------------------------------------------------- schema compatibility
def _cpp(name):
    return (ROOT / "firmware" / "lib" / "torqva_core" / "edge_ai" / name).read_text(encoding="utf-8")


def test_firmware_constants_equal_the_python_schema():
    f = _cpp("edge_features.cpp")
    assert [int(v) for v in re.search(r"kBandEdges\[kBands \+ 1\] = \{([^}]*)\}", f).group(1).split(",")] == list(S.BAND_EDGES_BINS)
    assert int(re.search(r"kFirstBin = (\d+)", f).group(1)) == S.FLATNESS_FIRST_BIN and int(re.search(r"kLastBin = (\d+)", f).group(1)) == S.WINDOW // 2
    assert int(re.search(r"kClipMinSamples = (\d+)", f).group(1)) == S.CLIP_MIN_SAMPLES
    assert float(re.search(r"kClipLevel = (\d+)", f).group(1)) == S.CLIP_LEVEL and float(re.search(r"kFullScale = ([\d.]+)f", f).group(1)) == S.FULL_SCALE
    assert float(re.search(r"kSilenceRms = ([\d.e+-]+)f", f).group(1)) == S.SILENCE_RMS and float(re.search(r"kRolloff = ([\d.]+)f", f).group(1)) == S.ROLLOFF_FRACTION
    h = _cpp("edge_features.h")
    assert re.search(r"kFeatures = (\d+), kBands = (\d+), kModelInputs = (\d+)", h).groups() == (str(S.N_FEATURES), str(S.N_BANDS), str(S.MODEL_INPUTS))
    assert re.search(r"constexpr size_t kWindow = (\d+)", h).group(1) == str(S.WINDOW)
    a = _cpp("edge_ai.cpp")
    assert [float(v.rstrip("f")) for v in re.search(r"kSpeedBins\[5\] = \{([^}]*)\}", a).group(1).split(",")] == list(S.SPEED_BINS_RPM)
    assert (int(re.search(r"kPersistEnter = (\d+)", a).group(1)), int(re.search(r"kPersistExit = (\d+)", a).group(1)), float(re.search(r"kExitLevel = ([\d.]+)f", a).group(1))) \
        == (S.PERSIST_ENTER, S.PERSIST_EXIT, S.EXIT_LEVEL)
    assert float(re.search(r"kMinRunningRpm = ([\d.]+)f", a).group(1)) == S.MIN_RUNNING_RPM
    for code, name in ((0, "ST_UNAVAILABLE"), (1, "ST_NOT_RUNNING"), (2, "ST_NORMAL"), (3, "ST_SUSPECT"), (4, "ST_ANOMALY")):
        assert int(re.search(rf"{name} = (\d)", a).group(1)) == code == getattr(S, name)


def test_the_embedded_header_declares_the_registered_schema_and_architecture():
    art = R.load("ea-0.1.0")
    t = HEADER.read_text(encoding="utf-8")
    assert re.search(r'kFeatureVersion\[\] = "([^"]+)"', t).group(1) == S.FEATURE_VERSION == art.meta["feature_version"]
    assert [int(v) for v in re.search(r"kDims\[\d+\] = \{([^}]*)\}", t).group(1).split(",")] == art.meta["architecture"]["dims"] == [S.MODEL_INPUTS, 8, 3, 8, S.N_FEATURES]
    assert art.meta["schema_fingerprint"] == S.schema_fingerprint()


def test_a_model_built_for_another_feature_schema_is_refused(monkeypatch):
    monkeypatch.setattr(S, "BAND_EDGES_BINS", tuple(S.BAND_EDGES_BINS[:-1]) + (500,))
    with pytest.raises(ValueError, match="different feature schema"):
        R.load("ea-0.1.0")
    monkeypatch.undo()
    R.load("ea-0.1.0")                                                      # and loads again once the schema agrees


def test_the_embedded_runtime_supports_only_the_operators_the_model_uses():
    meta = json.loads((D.ARTIFACT_DIR / "ea-0.1.0" / "metadata.json").read_text(encoding="utf-8"))
    assert set(meta["architecture"]["operators"]) == {"Gemm", "Relu"}
    assert "onnxruntime" not in _cpp("edge_model.cpp") and "tflite" not in _cpp("edge_model.cpp").lower()          # no inference library: ONNX is an interchange format only
    assert not any(ONNX in (ROOT / "firmware" / "platformio.ini").read_text(encoding="utf-8") for ONNX in ("onnx", "tflite", "esp-dl"))


def test_physical_candidate_workflow_end_to_end_with_ledger_and_no_auto_promotion(tmp_path):
    from torqva.edge_ai import acoustic as AC
    from torqva.edge_ai import synth
    from torqva.edge_ai.capture import CaptureStore
    from torqva.edge_ai.service import EdgeAiService

    before = _snapshot()
    cap_root = tmp_path / "phys_run"
    store = CaptureStore(cap_root / "capture")
    rpms = (600.0, 1200.0, 1800.0, 2400.0)
    # 24 verified healthy sessions across 4 speed regimes (exceeds readiness minimums)
    for i in range(24):
        rpm_val = rpms[i % len(rpms)]
        s = synth.make_session(9500 + i, "healthy", 0.0, rpm_mode="steady", n_windows=130)
        store.enable("olga", f"phh{i:02d}", 60, {"rig": "RIG-1", "rpm_target": rpm_val})
        for w in s.words:
            store.add_window(w, rpm_val, None)
        m = store.disable_and_save("healthy physical run")
        cat = L.save_session_evidence(
            cap_root / "capture" / m["session_id"],
            {"condition": "healthy", "operator_confirmed": True, "sensors_ok": True, "driven_at_speed": True},
        )
        assert cat == "verified_healthy"
    # 6 confirmed fault sessions for independent validation
    for i, kind in enumerate(("imbalance", "bearing", "electrical", "misalignment", "looseness", "imbalance")):
        rpm_val = rpms[i % len(rpms)]
        s = synth.make_session(9700 + i, kind, 0.95, rpm_mode="steady", n_windows=40)
        store.enable("olga", f"phf{i:02d}", 60, {"rig": "RIG-1"})
        for w in s.words:
            store.add_window(w, rpm_val, None)
        m = store.disable_and_save("confirmed fault")
        cat = L.save_session_evidence(
            cap_root / "capture" / m["session_id"],
            {"condition": "fault", "operator_confirmed": True, "independent_confirmation": True},
        )
        assert cat == "confirmed_fault"
    # 1 unverified physical capture that MUST be excluded from training/validation
    s_unv = synth.make_session(9800, "healthy", 0.0, n_windows=20)
    store.enable("olga", "unv01", 60, {"rig": "RIG-1"})
    for w in s_unv.words:
        store.add_window(w, 1500.0, None)
    m_unv = store.disable_and_save("unverified")
    assert L.qualify_session(m_unv, {"condition": "healthy", "operator_confirmed": False}) == "unverified_physical"

    out_dir = tmp_path / "artifacts" / "ea-phys-0.1.0"
    ledger_path = tmp_path / "ledger.json"
    svc = EdgeAiService(None)
    res = svc.prepare_physical_candidate(
        "ea-phys-0.1.0",
        capture_root=cap_root,
        out_dir=out_dir,
        ledger_path=ledger_path,
        epochs=30,
        actor="olga",
    )
    assert res["available"] is True and res["deployable"] is False and res["auto_deploy"] is False
    stages = {s["stage"]: s for s in res["stages"]}
    assert stages["qualification"]["categories"]["unverified_physical"] == 1
    assert stages["readiness"]["ok"] is True
    assert stages["promotion_guard"]["usable"] == 30
    assert stages["firmware_build_host"]["ok"] is True
    assert stages["firmware_build_host"]["hash_parity"]["match"] is True
    assert res["comparison"]["auto_deploy"] is False
    assert [e["kind"] for e in L.ModelLedger(ledger_path).events()] == ["candidate", "validated", "compared"]
    assert L.ModelLedger(ledger_path).rollback_target() is None

    meta = json.loads((out_dir / "metadata.json").read_text(encoding="utf-8"))
    assert meta["fixture"] is False and meta["deployable"] is False
    assert meta["dataset"]["provenance"]["origin"] == "physical"
    assert meta["status"]["physically_calibrated"] is True and meta["status"]["physically_deployed"] is False
    assert (out_dir / "edge_model_data.h").read_bytes().count(b"\r\n") == 0
    life = {x["stage"]: x["reached"] for x in R.lifecycle(meta, False)}
    assert life["validated"] is True and life["synthetic_trained"] is False and life["physically_deployed"] is False

    facts = AC._registry_facts(tmp_path / "artifacts")
    assert AC._l4(facts)["status"] == "AVAILABLE"
    assert _snapshot() == before
