"""Task C (Phase 2 final corrections): a Simulation run whose operating conditions are outside the live detector's fitted domain (nominal motor, zero load,
default noise, at the run's supply; ROOT_CAUSE.md section 7) is marked "outside validated domain", and in that state the incident pipeline reports insufficient
evidence and takes no corrective action on its own diagnosis. Safety stops are untouched. Inside the domain nothing changes."""
import copy

import pytest

from torqva.incident_pipeline.domain import FIT_MAX_RPM, FIT_MIN_RPM, operating_domain
from torqva.incident_pipeline.gate import GateConfig, GateInputs, TestOption, decide
from torqva.incident_pipeline.supervisor import SafetySupervisor, SupervisorContext, SupervisorLimits
from torqva.models.schemas import (ActionType, Connection, DecisionVerdict, DeviceSafetyState, GateVerdict, Hypothesis, Mode, ProposalSource, ProposedAction, Role)
from torqva.analysis.hypotheses import Posterior
from torqva.service import SimulationService


# ------------------------------------------------------------------ the domain rule itself
def test_a_nominal_zero_load_default_noise_run_inside_the_speed_range_is_validated():
    d = operating_domain(engine="bench_12v", setpoint_rpm=1200.0, supply_v=12.0, fit_supply_v=12.0,
                         stages=[{"at_s": 0, "command": "SET_SPEED", "rpm": 1000.0}, {"at_s": 50, "command": "SET_SPEED", "rpm": 1500.0}])
    assert d["validated"] is True and d["reasons"] == []


@pytest.mark.parametrize("kw,reason", [
    ({"load_torque_nm": 0.05}, "load_torque_nonzero"),
    ({"noise_scale": 2.0}, "noise_scale_not_default"),
    ({"cooling_factor": 0.5}, "cooling_factor_changed"),
    ({"params_override": {"r_th_c_per_w": 9.0}}, "motor_parameters_overridden"),
    ({"setpoint_rpm": FIT_MAX_RPM}, "setpoint_outside_fitted_speed_range"),
    ({"setpoint_rpm": FIT_MIN_RPM - 50}, "setpoint_outside_fitted_speed_range"),
    ({"supply_v": 13.4, "fit_supply_v": 12.0}, "supply_differs_from_fit"),
    ({"supply_v": 12.0, "fit_supply_v": 12.0, "stages": [{"at_s": 40, "load_torque_nm": 0.1}]}, "stage_applies_load"),
    ({"supply_v": 12.0, "fit_supply_v": 12.0, "stages": [{"at_s": 40, "noise_scale": 3.0}]}, "stage_changes_noise"),
    ({"supply_v": 12.0, "fit_supply_v": 12.0, "stages": [{"at_s": 40, "supply_v": 10.0}]}, "stage_changes_supply"),
    ({"stages": [{"at_s": 5, "command": "SET_SPEED", "rpm": 2400.0}]}, "stage_setpoint_outside_fitted_speed_range"),
])
def test_each_unsupported_condition_marks_the_run_outside_the_domain_with_its_reason(kw, reason):
    d = operating_domain(engine="bench_12v", **kw)
    assert d["validated"] is False and reason in d["reasons"] and "Outside validated domain" in d["message"]


def test_a_stopped_motor_is_not_a_speed_outside_the_range_and_the_research_baseline_is_not_gated():
    assert operating_domain(engine="bench_12v", setpoint_rpm=0.0)["validated"] is True
    assert operating_domain(engine="compat_24v", load_torque_nm=0.3, noise_scale=4.0)["validated"] is True       # the research baseline has its own benchmark


# ------------------------------------------------------------------ the gate and the supervisor
def _gi(domain_validated, **over):
    class P:                                                   # a confident, uncorroborated-free posterior
        top = Hypothesis.IMBALANCE
        top_p, margin, ood, conflict, uncorroborated, n_windows = 0.95, 0.9, False, False, False, 40

        def label(self):
            return "confident"
    base = dict(mandatory_stop=False, risk=0.1, data_ok=True, sensor_unreliable=False, posterior=P(), c2_trusted=True, best_test=TestOption("T1", 0.5, True),
                data_requests=0, max_data_requests=2, tests_run=1, max_tests=2, op_point_familiar=True, domain_validated=domain_validated)
    base.update(over)
    return GateInputs(**base)


def test_inside_the_domain_a_confident_trusted_diagnosis_acts():
    assert decide(_gi(True)).verdict == GateVerdict.ACT


def test_outside_the_domain_the_gate_reports_insufficient_evidence_instead_of_acting():
    dec = decide(_gi(False))
    assert dec.verdict == GateVerdict.ESCALATE_HUMAN and "Insufficient evidence" in dec.reason and "validated domain" in dec.reason
    assert dec.inputs["domain_validated"] is False


def test_the_safety_stop_still_wins_outside_the_domain():
    assert decide(_gi(False, mandatory_stop=True)).verdict == GateVerdict.SAFE_STOP
    assert decide(_gi(False, risk=0.9)).verdict == GateVerdict.SAFE_STOP


def _ctx():
    return SupervisorContext(mode=Mode.SIMULATION, connection=Connection.CONNECTED, device_state=DeviceSafetyState.OK,
                             telemetry_age_s=0.2, sensors_valid=True, motor_running=True, current_setpoint_rpm=1200.0)


def _reduce(source):
    return ProposedAction(action=ActionType.REDUCE_SPEED, params={"rpm": 900.0}, source=source, role=Role.OPERATOR, incident_id="I1")


def test_the_supervisor_refuses_the_pipelines_speed_reduction_outside_the_domain_but_not_a_stop_or_an_operator():
    sup = SafetySupervisor(SupervisorLimits(vib_rms_stop_g=2.0, max_rpm=3000.0))
    assert sup.check(_reduce(ProposalSource.GATE), _ctx()).verdict == DecisionVerdict.ALLOW
    sup.set_domain(False)
    d = sup.check(_reduce(ProposalSource.GATE), _ctx())
    assert d.verdict == DecisionVerdict.REJECT and d.reasons == ["outside_validated_domain_insufficient_evidence"]
    assert sup.check(_reduce(ProposalSource.PREDICTOR), _ctx()).verdict == DecisionVerdict.REJECT
    assert sup.check(_reduce(ProposalSource.HUMAN), _ctx()).verdict == DecisionVerdict.ALLOW
    assert sup.check(ProposedAction(action=ActionType.STOP, source=ProposalSource.GATE, role=Role.OPERATOR), _ctx()).verdict == DecisionVerdict.ALLOW


# ------------------------------------------------------------------ the live service (real fit, simulated plant)
def _scenario(seed, duration_s, *, initial=None, stages=None, faults=()):
    return {"schema": "torqva.sim.scenario/1", "id": f"dom{seed}", "name": "domain", "engine": "bench_12v", "seed": seed, "duration_s": duration_s,
            "initial": dict(initial or {}), "stages": stages if stages is not None else [{"at_s": 0, "command": "SET_SPEED", "rpm": 1000.0}], "faults": list(faults),
            "comms": {"latency_s": 0.0, "loss_rate": 0.0}}


@pytest.fixture(scope="module")
def svc(tmp_path_factory):
    return SimulationService(store=str(tmp_path_factory.mktemp("p2c_dom") / "s.db"))


def _run(svc, sc, hardware_like=False):
    svc.load_scenario(copy.deepcopy(sc), hardware_like_approval=hardware_like)
    while svc.orch.now < sc["duration_s"] - 1:
        svc.step(1)
    return svc.orch


def _speed_actions(o):
    return [r for r in o.log if r["kind"] == "supervisor" and r.get("action") in ("REDUCE_SPEED", "SET_SPEED") and r.get("verdict") == "ALLOW"]


FAULT = [{"kind": "rotor_imbalance", "severity": 0.8, "start_s": 40, "ramp_s": 5}]


def test_healthy_operation_is_inside_the_domain_opens_nothing_and_keeps_its_speed(svc):
    o = _run(svc, _scenario(91001, 200))
    assert svc.state()["domain"]["validated"] is True
    assert o.inc is None and not o.incidents_done and not _speed_actions(o)
    assert abs(o.buf[-1].rpm - 1000.0) < 30.0


def test_startup_and_acceleration_inside_the_range_stay_validated_and_quiet(svc):
    o = _run(svc, _scenario(91002, 260, stages=[{"at_s": 0, "command": "SET_SPEED", "rpm": 700.0}, {"at_s": 60, "command": "SET_SPEED", "rpm": 1100.0},
                                                {"at_s": 130, "command": "SET_SPEED", "rpm": 1500.0}]))
    assert svc.state()["domain"]["validated"] is True
    assert o.inc is None and not o.incidents_done, "an incident was opened by a healthy acceleration"
    assert not [a for a in _speed_actions(o) if a.get("action") == "REDUCE_SPEED"]


def test_a_load_change_marks_the_run_outside_the_domain_and_the_pipeline_takes_no_action(svc):
    o = _run(svc, _scenario(91003, 240, stages=[{"at_s": 0, "command": "SET_SPEED", "rpm": 1000.0}, {"at_s": 80, "load_torque_nm": 0.2}]))
    dom = svc.state()["domain"]
    assert dom["validated"] is False and "stage_applies_load" in dom["reasons"]
    assert not _speed_actions(o), "no corrective action outside the validated domain"
    assert o.sup.limits.domain_validated is False


def test_an_initial_load_with_a_real_fault_reports_insufficient_evidence_and_does_not_slow_the_motor(svc):
    o = _run(svc, _scenario(91004, 260, initial={"load_torque_nm": 0.1}, faults=FAULT))
    dom = svc.state()["domain"]
    assert dom["validated"] is False and dom["reasons"] == ["load_torque_nonzero"]
    assert not _speed_actions(o), "the pipeline reduced the speed outside the validated domain"
    assert o.dev.sim.setpoint == 1000.0
    gates = [r for r in o.log if r["kind"] == "gate"]
    assert all(g["verdict"] != "ACT" for g in gates)
    if gates:
        assert any("Insufficient evidence" in (g.get("reason") or "") for g in gates)


def test_the_same_fault_run_acts_inside_the_domain_and_reports_insufficient_evidence_outside_it(svc):
    """Pins the mechanism end to end on one plant: a nominal run with a rotor imbalance is acted on (measured 21 Dec: ACT at 52 s, speed cut to 700 rpm); the
    identical run with the domain flag cleared gets ESCALATE_HUMAN 'insufficient evidence' and keeps its speed."""
    sc = _scenario(91100, 200, faults=FAULT)
    inside = _run(svc, sc)
    assert svc.state()["domain"]["validated"] is True
    assert any(r["kind"] == "gate" and r["verdict"] == "ACT" for r in inside.log) and _speed_actions(inside), "control: the pipeline should act inside the domain"
    svc.load_scenario(copy.deepcopy(sc))
    svc.orch.sup.set_domain(False)
    while svc.orch.now < sc["duration_s"] - 1:
        svc.step(1)
    outside = svc.orch
    gates = [r for r in outside.log if r["kind"] == "gate"]
    assert gates and all(g["verdict"] != "ACT" for g in gates)
    assert any(g["verdict"] == "ESCALATE_HUMAN" and "Insufficient evidence" in g["reason"] for g in gates)
    assert not _speed_actions(outside) and outside.dev.sim.setpoint == 1000.0


def test_unsupported_noise_and_speed_each_gate_the_pipeline(svc):
    for seed, kw, reason in ((91005, {"initial": {"noise_scale": 3.0}}, "noise_scale_not_default"),
                             (91006, {"stages": [{"at_s": 0, "command": "SET_SPEED", "rpm": 1900.0}]}, "stage_setpoint_outside_fitted_speed_range")):
        o = _run(svc, _scenario(seed, 160, faults=FAULT, **kw))
        assert reason in svc.state()["domain"]["reasons"]
        assert not _speed_actions(o)


def test_an_operator_drive_out_of_the_fitted_speed_range_leaves_the_domain(svc):
    svc.load_scenario(_scenario(91007, 200, stages=[{"at_s": 0, "command": "SET_SPEED", "rpm": 1000.0}]))
    svc.step(5)
    assert svc.state()["domain"]["validated"] is True
    svc.drive("SET_SPEED", {"rpm": 2000.0})
    dom = svc.state()["domain"]
    assert dom["validated"] is False and "setpoint_outside_fitted_speed_range" in dom["reasons"]
    assert svc.orch.sup.limits.domain_validated is False


def test_a_reset_restores_the_runs_own_domain(svc):
    svc.load_scenario(_scenario(91008, 200, initial={"load_torque_nm": 0.1}))
    assert svc.state()["domain"]["validated"] is False
    svc.clock_command("reset")
    assert svc.state()["domain"]["validated"] is False and svc.orch.now == 0
    svc.load_scenario(_scenario(91009, 200))
    assert svc.state()["domain"]["validated"] is True


def test_missing_measurements_never_produce_an_action(svc):
    svc.load_scenario(_scenario(91010, 200))
    svc.step(40)
    svc.orch.dev.sim.set_sensor_dropouts(hall=True, ina=True)               # speed and current channels stop reporting
    svc.step(100)
    o = svc.orch
    assert not _speed_actions(o), "an action was taken on a plant whose speed and current were not measured"
    assert o.dev.sim.setpoint == 1000.0


def test_repeated_healthy_experiments_never_raise_a_false_incident_or_change_the_speed(svc):
    for seed in (91020, 91021, 91022):
        o = _run(svc, _scenario(seed, 180))
        assert svc.state()["domain"]["validated"] is True
        assert o.inc is None and not o.incidents_done and not _speed_actions(o), seed
        assert abs(o.buf[-1].rpm - 1000.0) < 30.0


def test_the_model_status_is_reported_in_the_state_payload(svc):
    st = svc.state()
    assert st["model_status"]["state"] in ("ready", "fitting", "not_initialised", "failed") and "domain" in st
    assert svc.model_status()["state"] == "ready"
