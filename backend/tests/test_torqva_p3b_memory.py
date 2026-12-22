"""Phase 3b: histories that grew for as long as the backend ran are bounded, what is still referenced stays available, and an unknown slope is not an error."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent))

from test_torqva_recovery_engine import _make_diag
from torqva.intelligence import investigation as INV, recovery as REC

IV = {"intervention_id": "IV-1", "execution_state": "CONFIRMED", "execution_provenance": "SIMULATED", "category": "thermal"}


def _record(n):
    return {"recovery_id": f"REC6-SIM-{n:04d}", "intervention_id": f"IV-{n}", "verdict": "RECOVERED", "evidence_digest": f"d{n}"}


def _recovery_with(tmp_path, n):
    made = _make_diag(tmp_path)
    diag = next(x for x in (made if isinstance(made, tuple) else (made,)) if hasattr(x, "recovery"))
    eng = diag.recovery
    st = eng._modes["SIMULATION"]
    for i in range(1, n + 1):
        rec = _record(i)
        st.records.append(rec)
        del st.records[:-REC.MAX_RECORDS_PER_MODE]           # what evaluate() does
        eng._build_p7_handover("SIMULATION", st, rec, {}, {})
    return eng, st


def test_handovers_leave_with_their_record_and_every_remaining_record_keeps_its_own(tmp_path):
    n = REC.MAX_RECORDS_PER_MODE + 25
    eng, st = _recovery_with(tmp_path, n)
    assert len(st.handovers_p7) == REC.MAX_RECORDS_PER_MODE
    assert set(st.handovers_p7) == {r["recovery_id"] for r in st.records}
    for r in st.records:
        assert eng.page7_handover("SIMULATION", r["recovery_id"])["recovery_id"] == r["recovery_id"]


def test_a_removed_or_unknown_record_is_not_found_and_never_answered_with_the_current_one(tmp_path):
    eng, _ = _recovery_with(tmp_path, REC.MAX_RECORDS_PER_MODE + 1)
    for rid in ("REC6-SIM-0001", "REC6-SIM-9999"):
        with pytest.raises(REC.RecoveryError) as e:
            eng.page7_handover("SIMULATION", rid)
        assert e.value.status == 404
    assert isinstance(eng.page7_handover("SIMULATION"), dict)            # without an id: the current one, as before


def test_snapshots_are_bounded_but_the_evidence_of_every_intervention_stays():
    st = INV._ModeInvStore()
    for i in range(1, 401):
        ivs = ["IV-OLD"] if i in (3, 5) else [f"IV-{i}"] if i % 100 == 0 else []
        st.handover_snapshots[f"HO-SIM-{i:04d}"] = {"snapshot_id": f"HO-SIM-{i:04d}", "frozen_at": float(i), "related_intervention_ids": ivs}
        st.trim_handover_snapshots()
    left = list(st.handover_snapshots)
    assert left[-INV.MAX_HANDOVER_SNAPSHOTS:] == [f"HO-SIM-{i:04d}" for i in range(401 - INV.MAX_HANDOVER_SNAPSHOTS, 401)]
    assert left[:-INV.MAX_HANDOVER_SNAPSHOTS] == ["HO-SIM-0005", "HO-SIM-0100", "HO-SIM-0200", "HO-SIM-0300"]      # latest per intervention, in order


def test_a_new_snapshot_trims_the_store(tmp_path, monkeypatch):
    made = _make_diag(tmp_path)
    diag = next(x for x in (made if isinstance(made, tuple) else (made,)) if hasattr(x, "investigation"))
    st = diag.investigation._modes["SIMULATION"]
    for i in range(200):
        st.handover_snapshots[f"OLD-{i}"] = {"snapshot_digest": f"x{i}", "related_intervention_ids": []}
    diag.investigation.page6_handover("SIMULATION", freeze=True)
    assert len(st.handover_snapshots) == INV.MAX_HANDOVER_SNAPSHOTS


@pytest.mark.parametrize("delta,slope,worse", [(0.2, None, False), (4.0, None, False), (4.0, 0.5, True), (0.2, 0.9, True)])
def test_an_unknown_temperature_slope_is_no_evidence_and_never_an_error(tmp_path, delta, slope, worse):
    """A window of fewer than 4 samples has no slope (None). GET /recovery/state answered 500 when that met a housing temperature row (60-minute endurance run)."""
    made = _make_diag(tmp_path)
    eng = next(x for x in (made if isinstance(made, tuple) else (made,)) if hasattr(x, "recovery")).recovery
    row = {"signal": "housing", "label": "Housing", "unit": "C", "abs_delta_median": delta, "before": {"median": 30.0, "n": 20}, "after": {"median": 30.0 + delta, "n": 3, "slope_per_min": slope}}
    crit = [{"mandatory": True, "status": "FAILED", "rationale": "x", "target_measurement": "housing"}]
    verdict = eng._determine_verdict("SIMULATION", True, IV, {"classification": "COMPARABLE", "reasons": [], "motor_stopped": False}, crit, {}, [row], 5.0, 3.0,
                                     {"anom": {}}, inv_snap={}, n_sessions=1)[0]
    assert (verdict == "DETERIORATED") is worse
