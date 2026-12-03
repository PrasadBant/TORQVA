"""Digest of the acoustic levels for the intelligence pages: classical evidence stays classical, embedded only with esp32s3, no neural score."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from torqva.edge_ai import acoustic as AC
from torqva.edge_ai import registry as R
from test_torqva_edge_ai_acoustic import MODELS, NOW, snap


def _build(s):
    t = AC.AcousticTracker()
    t.observe(s, "k")
    return AC.build(s, [], t.view(), MODELS, [], None, now=NOW)


def test_summary_is_bounded_classical_and_has_no_neural_score():
    out = AC.summarize(_build(snap()))
    assert out["available"] and out["embedded"]["embedded_inference"] is False
    assert [l["id"] for l in out["levels"]] == ["L1", "L2", "L3", "L4", "L5"]
    assert "history" not in out and "spectrum" not in out and out["spectrum_available"] is False
    assert "score" not in str(out.keys()).lower()
    assert next(l for l in out["levels"] if l["id"] == "L3")["evidence"]["capture_sessions"] == 0


def test_host_simulated_edge_frames_never_count_as_embedded():
    e = {"execution_source": "host_firmware_c", "model_version": "ea-0.1.0", "stale": False, "valid": True}
    assert AC.summarize(_build(snap(edge=e)))["embedded"]["embedded_inference"] is False


def test_esp32s3_with_registered_model_counts_as_embedded():
    mv = MODELS[0]["version"]
    e = {"execution_source": "esp32s3", "model_version": mv, "feature_version": MODELS[0].get("feature_version"), "stale": False, "valid": True}
    out = AC.summarize(_build(snap(edge=e)))
    assert out["embedded"]["execution_source"] == "esp32s3"
    assert out["embedded"]["embedded_inference"] is (out["levels"][4]["status"] in ("AVAILABLE", "PARTIAL"))


def test_within_range_is_never_called_healthy():
    full = {"available": True, "levels": [], "stats": {"available": True, "state": "WITHIN_RANGE", "features": []}}
    st = AC.summarize(full)["stats"]
    assert "not a healthy finding" in st["note"]


def test_missing_input_degrades():
    assert AC.summarize(None)["available"] is False
    assert AC.summarize({"available": False, "reason": "x", "levels": None})["levels"] == []
