"""W3 guard: the PHYSICAL /prediction/state payload of the real PredictionEngine is byte-identical before and after the Phase 2 change to `_sim_c2_bundle`.
The digest below was computed on the code BEFORE the W3 fix (git stash of the four Phase 2 files) and re-checked after it under pytest (the same isolated store); both gave the same value."""
import hashlib
import json

from test_torqva_prediction_engine import Clock, DiagnosticsService, FakeService, IncidentRegistry, SimulationService  # noqa: F401

PHYSICAL_PAYLOAD_SHA256 = "d0435c484c298a29714914c00818b4be7b39ab387e4728cdbd44c4d8725d568f"


def _payload():
    clock = Clock()
    svc = FakeService(clock)
    SimulationService()
    diag = DiagnosticsService(svc, IncidentRegistry(None, wall=clock), wall=clock)
    svc.bridge.push_series(45, step_s=1.0, rpm=1500.0, duty=60.0, cur=2.8, housing_fn=lambda i, s: 43.5 + 0.14 * s)
    diag.observe("PHYSICAL")
    st = diag.prediction.generate("PHYSICAL", horizon_s=120)
    def scrub(o):          # forecast ids come from a process-wide counter: not part of the payload's content
        if isinstance(o, dict):
            return {k: scrub(v) for k, v in o.items() if k != "forecast_id"}
        if isinstance(o, list):
            return [scrub(v) for v in o]
        return o
    return json.dumps({"forecasts": scrub(st["forecasts"]), "summary": scrub(st.get("summary")), "mode": st.get("mode")}, sort_keys=True, default=str)


def test_physical_prediction_payload_is_unchanged():
    s = _payload()
    assert "sim-c2" not in s and "CONFORMAL_CALIBRATED_SIM" not in s
    assert hashlib.sha256(s.encode()).hexdigest() == PHYSICAL_PAYLOAD_SHA256
