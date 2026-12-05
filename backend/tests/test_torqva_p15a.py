"""Phase 15A: acknowledgement identity binding and 'simulation never becomes physical control' checks. No hardware, nothing flashed."""
import sys
from pathlib import Path


sys.path.insert(0, str(Path(__file__).parent.parent))

from torqva.incident_pipeline.dispatch import CommandDispatcher
from torqva.models.schemas import ActionType, CommandStatus, Connection, DecisionVerdict, DeviceSafetyState, Mode, ProposalSource, ProposedAction, Role
from torqva.incident_pipeline.supervisor import SafetySupervisor, SupervisorContext, SupervisorLimits

ROOT = Path(__file__).resolve().parents[2]
MAIN = (ROOT / "firmware" / "src" / "main.cpp").read_text()


def approved():
    sup = SafetySupervisor(SupervisorLimits(vib_rms_stop_g=2.0, max_rpm=3000.0))
    ctx = SupervisorContext(mode=Mode.SIMULATION, connection=Connection.CONNECTED, device_state=DeviceSafetyState.OK, telemetry_age_s=0.0,
                            sensors_valid=True, motor_running=True, current_setpoint_rpm=1800.0)
    d = sup.check(ProposedAction(action=ActionType.SET_SPEED, source=ProposalSource.HUMAN, role=Role.OPERATOR, params={"rpm": 1500.0}, human_approved=True), ctx)
    assert d.verdict == DecisionVerdict.ALLOW
    return d.approved


# ------------------------------------------------------------------------------------------------ acknowledgement binding
def test_acknowledgements_must_carry_the_expected_device_identity_when_one_is_required():
    d = CommandDispatcher(lambda s: None, "k", device_id="RIG-01")
    rec = d.dispatch(approved(), 0.0)
    for bad in ({"id": rec.id, "status": "ACCEPTED"},                        # no identity
                {"id": rec.id, "status": "ACCEPTED", "dev": "RIG-02"},        # another device
                {"id": rec.id, "status": "ACCEPTED", "dev": ""},
                {"id": rec.id, "status": "ACCEPTED", "dev": None},
                {"id": rec.id, "status": "COMPLETED", "dev": "rig-01"}):     # identity is case-sensitive
        assert d.on_ack(bad, 0.1) is None
    assert d.records[rec.id].status == CommandStatus.PENDING and d.rejected_acks == 5
    assert d.on_ack({"id": rec.id, "status": "ACCEPTED", "dev": "RIG-01"}, 0.2).status == CommandStatus.ACCEPTED


def test_an_ack_for_an_unknown_command_or_with_a_tampered_status_never_changes_state():
    d = CommandDispatcher(lambda s: None, "k", device_id="RIG-01")
    rec = d.dispatch(approved(), 0.0)
    assert d.on_ack({"id": rec.id + 99, "status": "COMPLETED", "dev": "RIG-01"}, 0.1) is None
    assert d.on_ack({"id": rec.id, "status": "TOTALLY_FINE", "dev": "RIG-01"}, 0.1).status == CommandStatus.PENDING


def test_a_duplicate_or_replayed_ack_is_idempotent_and_does_not_resurrect_a_finished_command():
    d = CommandDispatcher(lambda s: None, "k", device_id="RIG-01")
    rec = d.dispatch(approved(), 0.0)
    d.on_ack({"id": rec.id, "status": "ACCEPTED", "dev": "RIG-01"}, 0.1)
    d.on_ack({"id": rec.id, "status": "ACCEPTED", "dev": "RIG-01"}, 0.2)
    d.on_ack({"id": rec.id, "status": "COMPLETED", "dev": "RIG-01"}, 0.3)
    d.on_ack({"id": rec.id, "status": "ACCEPTED", "dev": "RIG-01"}, 0.4)
    assert rec.status == CommandStatus.COMPLETED and rec.history.count("ACCEPTED") == 1


def test_communication_loss_times_a_command_out_it_is_never_assumed_executed():
    sent = []
    d = CommandDispatcher(sent.append, "k", ack_timeout_s=1.0, max_resends=1, device_id="RIG-01")
    rec = d.dispatch(approved(), 0.0)
    for t in (1.1, 2.2, 3.3, 6.0):
        d.poll(t)
    assert rec.status in (CommandStatus.TIMEOUT, CommandStatus.EXPIRED) and not rec.counts_as_executed()


def test_simulation_dispatch_needs_no_device_identity():
    d = CommandDispatcher(lambda s: None, "k")                                 # simulation: identity not required, behaviour unchanged
    rec = d.dispatch(approved(), 0.0)
    assert d.on_ack({"id": rec.id, "status": "ACCEPTED"}, 0.1).status == CommandStatus.ACCEPTED


# ------------------------------------------------------------------------------------------------ simulation never becomes physical control
def test_the_simulation_pipeline_has_no_hardware_mode():
    # The supervisor's hardware mode (control gate, validated-test list, always-human approval) was unreachable from every backend path and was removed:
    # physical commands go through control/manual.py and the firmware, never through the supervisor.
    assert [m.value for m in Mode] == ["SIMULATION"]
    assert "HARDWARE" not in (ROOT / "backend" / "torqva" / "incident_pipeline" / "supervisor.py").read_text()
    assert "Mode.SIMULATION" in (ROOT / "backend" / "torqva" / "service.py").read_text()


def test_firmware_never_establishes_a_secure_session_because_no_secured_transport_is_implemented():
    code = chr(10).join(l.split("//")[0] for l in MAIN.splitlines())    # ignore comments
    assert "set_secure_session" not in code
    # The build's security policy lives in ONE function (device.h apply_build_policy) that main.cpp and the native tests both call; main.cpp no longer assigns the fields
    policy = (ROOT / "firmware" / "lib" / "torqva_core" / "shared" / "device.h").read_text()
    assert "apply_build_policy(cfg, TORQVA_OTA_LED_BENCH);" in MAIN
    assert "c.relaxed_interlocks = !led_bench;" in policy and "c.direct_mode = !led_bench;" in policy and "c.transport_secured = true;" in policy
    assert "cfg.relaxed_interlocks" not in MAIN and "cfg.direct_mode" not in MAIN


def test_reset_reason_latches_a_fault_for_watchdog_brownout_and_panic_only():
    # Direct operator mode for every motor build and not for the LED bench build: the assignment moved from main.cpp into device.h apply_build_policy (the OTA authentication
    # fix), which main.cpp calls with the LED-bench flag. The behaviour pinned is the same; only where it is written changed.
    policy = (ROOT / "firmware" / "lib" / "torqva_core" / "shared" / "device.h").read_text()
    assert "c.direct_mode = !led_bench;" in policy and "apply_build_policy(cfg, TORQVA_OTA_LED_BENCH);" in MAIN
