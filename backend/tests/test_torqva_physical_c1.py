import math
from torqva.analysis.physical_adapter import (
    PhysicalWindow,
    measured_c1_gaps,
    measured_c1_window,
    compute_physical_diagnostics,
)


def test_measured_c1_window_and_gaps():
    # 1. Complete physical window with measured signals (no vibration RMS)
    w = PhysicalWindow(
        t_unix=100.0,
        values={
            "rpm": 1200.0,
            "voltage": 24.0,
            "current": 1.5,
            "power": 36.0,
            "housing": 35.0,
            "ambient": 22.0,
        },
        valid={
            "rpm": True,
            "voltage": True,
            "current": True,
            "power": True,
            "housing": True,
            "ambient": True,
        },
    )
    gaps = measured_c1_gaps(w)
    assert gaps == []
    win = measured_c1_window(w)
    assert win is not None
    assert win["rpm"] == 1200.0
    assert win["current"] == 1.5
    assert win["power"] == 36.0
    assert "vib_rms" not in win  # No vibration RMS needed!

    # 2. If a measured signal is invalid/missing -> gap reported, window None (UNAVAILABLE)
    w_bad = PhysicalWindow(
        t_unix=100.0,
        values={"rpm": 1200.0, "voltage": None, "current": 1.5, "power": None, "housing": 35.0},
        valid={"rpm": True, "voltage": False, "current": True, "power": False, "housing": True},
    )
    assert "voltage" in measured_c1_gaps(w_bad)
    assert measured_c1_window(w_bad) is None


def test_physical_diagnostics_report_measurements_but_never_a_score_ranking_prediction_or_recommendation():
    # Rewritten (Page 1 completion): the earlier assertions (status ACTIVE, score < 1.0, anomalous True/False) tested a hand-written heuristic that
    # substituted defaults for missing readings and fixed "normal" bands; no model has been validated on physical data from this motor.
    snapshot = {"values": {"rpm": {"value": 1200.0, "valid": True}, "voltage": {"value": 24.0, "valid": True},
                           "current": {"value": 2.2, "valid": True}, "housing": {"value": 60.0, "valid": True}}}
    diag = compute_physical_diagnostics(snapshot)
    assert diag["honest"] is True and diag["c1"]["status"] == "MODEL_VALIDATION_REQUIRED"
    assert diag["c1"]["score"] is None and diag["c1"]["anomalous"] is None and diag["c1"]["hypotheses"] == []
    assert diag["c2"]["available"] is False and diag["c2"]["candidates"] == []
    assert diag["c3"]["actionable"] is False and diag["c3"]["recommended_action"] is None
    feats = {f["feature"]: f for f in diag["c1"]["features"]}
    assert feats["current"]["value"] == 2.2 and feats["current"]["source"] == "MEASURED"


def test_missing_physical_readings_are_never_replaced_by_default_values():
    diag = compute_physical_diagnostics({"values": {"rpm": {"value": None, "valid": False}}})
    feats = {f["feature"]: f for f in diag["c1"]["features"]}
    assert all(feats[k]["value"] is None and feats[k]["source"] == "UNAVAILABLE" for k in ("rpm", "current", "voltage", "housing", "acceleration"))
