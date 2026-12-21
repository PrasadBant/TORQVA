"""Phase 2 corrections, anomaly detection: one stated authority per operating context, and Layer B (the statistical layer) stays because PHYSICAL mode has no other detector.

The audit behind this file (docs/reports/ai-intelligence-v2): the page's statistical layer is part of `AnomalyEngine`, which is the only anomaly detector of PHYSICAL mode (the C1
detector and the hypothesis stack do not run on physical telemetry). In SIMULATION the page's multivariate score is C1's and Layer B reuses C1's z-scores where C1 has a bin. The
engine therefore reports which detector a result came from; it does not change any finding, threshold or score.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from torqva.intelligence.anomaly import AnomalyEngine            # noqa: E402

SRC = (ROOT / "backend/torqva/intelligence/anomaly.py").read_text(encoding="utf-8")
PAGE = (ROOT / "frontend/src/pages/diagnostics/AnomalyDetectionPage.jsx").read_text(encoding="utf-8")


def test_physical_mode_names_the_engine_as_its_only_detector():
    a = AnomalyEngine._authority("PHYSICAL", {"rpm": {"z_basis": "regime_rolling"}, "current": {"z_basis": "rolling_window"}}, {"available": False}, online=True)
    assert a["detector"] == "page2_layers_a_to_d" and a["mode"] == "PHYSICAL"
    assert "only anomaly detector" in a["explanation"]
    assert a["layer_b_bases"] == {"regime_rolling": 1, "rolling_window": 1}


def test_simulation_mode_with_a_c1_score_says_the_statistical_layer_is_not_independent_of_it():
    a = AnomalyEngine._authority("SIMULATION", {"rpm": {"z_basis": "simulation_c1_bin"}}, {"available": True}, online=True)
    assert a["detector"] == "simulation_c1_with_layers_a_to_d" and a["multivariate_source"] == "simulation_c1"
    assert "not independent" in a["explanation"]
    none = AnomalyEngine._authority("SIMULATION", {}, {"available": False}, online=True)
    assert none["detector"] == "page2_layers_a_to_d" and none["multivariate_source"] is None


def test_the_offline_payload_also_carries_the_authority():
    a = AnomalyEngine._authority("PHYSICAL", {}, {}, online=False)
    assert a["online"] is False and a["layer_b_bases"] == {}
    assert SRC.count('"authority": self._authority(') == 2, "both the online and the offline payload"


def test_the_user_facing_text_names_no_internal_stage_codes():
    for mode, mv in (("PHYSICAL", {"available": True}), ("SIMULATION", {"available": True}), ("SIMULATION", {})):
        text = AnomalyEngine._authority(mode, {}, mv, online=True)["explanation"]
        assert not re.search(r"\bC[1-6]\b", text), text


def test_layer_b_is_still_part_of_the_engine_and_runs_in_both_modes():
    assert "def _layer_b_stats(" in SRC
    assert "stat_signals, b_findings = self._layer_b_stats(mode, st, vals" in SRC, "the statistical layer is called for every mode, with no mode gate around the call"
    assert "Layer B (Statistical)" in SRC


def test_the_page_draws_the_backends_detector_result_and_computes_none_of_its_own():
    assert "data-testid=\"an2-authority\"" in PAGE and "state.authority" in PAGE
    for banned in ("function robustZ", "const robustZ", "mahalanobis(", "function cusum", "const ewma", "medianAbsoluteDeviation"):
        assert banned not in PAGE, banned
