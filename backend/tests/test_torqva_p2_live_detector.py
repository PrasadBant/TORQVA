"""The LIVE simulation service's bench_12v detector, on the path a Scenario Studio / Simulation Manual Control run uses (load_scenario + step).

Phase 2 found (docs/reports/ai-intelligence-v2/ROOT_CAUSE.md) that the detector the service fitted (a bare engine at its 13.4 V nominal, one 720 s run at four
speeds) scored every window of a HEALTHY 12.0 V scenario run 16-30x over threshold: the simulated incident pipeline opened an incident within a minute and,
with Simulation's default auto-approval, slowed a healthy motor from 1500 to 737 rpm. Nothing pinned this path (the golden test covers dataset fits only).
These tests pin both sides: a healthy plant is left alone, and a genuine fault is still caught.
"""
import pytest

from torqva.service import SimulationService


def _scenario(seed, rpm, duration_s, faults=()):
    return {"schema": "torqva.sim.scenario/1", "id": f"live{seed}", "name": "live detector", "engine": "bench_12v", "seed": seed, "duration_s": duration_s,
            "initial": {}, "stages": [{"at_s": 0, "command": "SET_SPEED", "rpm": rpm}], "faults": list(faults), "comms": {"latency_s": 0.0, "loss_rate": 0.0}}


def _run(svc, sc):
    svc.load_scenario(sc, hardware_like_approval=False)          # Simulation's default: the pipeline may act on its own
    while svc.orch.now < sc["duration_s"] - 1:
        svc.step(1)
    return svc.orch


@pytest.fixture(scope="module")
def svc(tmp_path_factory):
    return SimulationService(store=str(tmp_path_factory.mktemp("live_det") / "s.db"))


@pytest.mark.parametrize("seed,rpm", [(80001, 1000), (80002, 1500)])
def test_a_healthy_scenario_run_opens_no_incident_and_keeps_its_speed(svc, seed, rpm):
    o = _run(svc, _scenario(seed, rpm, 300))
    scored = [s for s in o.scores if s.value is not None and s.threshold]
    flagged = sum(1 for s in scored if s.anomalous)
    assert len(scored) > 200
    assert flagged / len(scored) < 0.02, f"{flagged}/{len(scored)} healthy windows flagged at {rpm} rpm"
    assert o.inc is None and not o.incidents_done, "an incident was opened on a healthy plant"
    assert abs(o.buf[-1].rpm - rpm) < 0.03 * rpm, "the pipeline changed a healthy motor's speed"


def test_a_genuine_fault_is_still_flagged_soon_after_onset(svc):
    o = _run(svc, _scenario(80003, 1500, 260, [{"kind": "rotor_imbalance", "severity": 0.6, "start_s": 200, "ramp_s": 10}]))
    first = next((w.t for w, s in zip(o.buf, o.scores) if w.t >= 200 and s.value is not None and s.threshold and s.anomalous), None)
    assert first is not None and first - 200 <= 15, f"rotor imbalance first flagged at {first}"


def test_the_live_detector_is_fitted_at_the_runs_supply(svc):
    info12 = svc._models_for("bench_12v", supply_v=12.0)[5]["detector_fit"]
    assert info12["supply_v"] == 12.0 and info12["fit_source"].startswith("healthy scenario runs")
    assert svc._models_for("bench_12v")[5]["detector_fit"]["supply_v"] == 13.4       # start(): the bare engine's nominal
