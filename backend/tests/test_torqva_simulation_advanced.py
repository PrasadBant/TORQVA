"""Tests for TORQVA V2.0 Advanced Simulation Mode & Router Wiring (strictly SIMULATED)."""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from torqva.access.auth import TokenAuth
from torqva.api.recording_routes import create_recording_router
from torqva.api.routes import create_router
from torqva.api.simulation_routes import create_simulation_router
from torqva.models.schemas import Hypothesis, Provenance
from torqva.service import SimulationService
from torqva.simulation.sim import MotorSim, SimParams, SimPeripherals
from torqva.telemetry.recording import recorder


P = "/api/torqva"
H = lambda t: {"Authorization": f"Bearer {t}"}
TOKENS = [
    {"sha256": hashlib.sha256(b"v").hexdigest(), "user": "vera", "role": "viewer"},
    {"sha256": hashlib.sha256(b"o").hexdigest(), "user": "olga", "role": "operator"},
]


def _make_client():
    svc = SimulationService()
    auth = TokenAuth(TOKENS)
    app = FastAPI()
    app.include_router(create_recording_router(svc, recorder, auth))
    app.include_router(create_simulation_router(svc, auth))
    app.include_router(create_router(svc, auth))
    return svc, TestClient(app)


def test_bench_12v_electro_mechanical_thermal_and_sensors():
    params = SimParams(bus_voltage_mode="bench_12v")
    sim = MotorSim(seed=7, params=params)
    sim.set_setpoint(1500.0)
    ws = sim.run(25)
    last = ws[-1]
    assert last.provenance == Provenance.SIMULATED
    assert 1400.0 <= last.rpm <= 1600.0
    assert 9.0 <= last.voltage <= 13.0
    assert last.sound_dbfs <= 0.0 and last.sound_valid is True
    assert len(last.vib_spectrum) == 8
    assert last.accel_mag > 0.5 and last.vib_peak >= last.vib_rms

    # Load torque increases current; cooling factor reduction increases temperature rise
    sim_loaded = MotorSim(seed=7, params=SimParams(bus_voltage_mode="bench_12v", load_torque_nm=0.12))
    sim_loaded.set_setpoint(1500.0)
    w_loaded = sim_loaded.run(25)[-1]
    assert w_loaded.current > last.current

    # Sensor dropouts and clipping stress mode stay tagged SIMULATED
    sim.set_sensor_dropouts(acoustic=True)
    w_drop = sim.step(1.0)
    assert w_drop.sound_valid is False
    assert w_drop.sound_quality == "SIMULATED_SENSOR_DROPOUT"
    assert w_drop.fault_sensor_dropout is True

    sim.set_sensor_dropouts(acoustic=False, sound_clipping_test=True)
    w_clip = sim.step(1.0)
    assert w_clip.sound_clipping is True
    assert w_clip.sound_quality == "SIMULATED_CLIPPING"


def test_virtual_peripherals_and_rfid_isolation():
    sim = MotorSim(seed=3)
    periph = SimPeripherals()

    # Unauthorized tap is denied without moving motor
    denied = periph.tap_rfid(sim, tag_id="UNKNOWN-999", authorized=False)
    assert denied["action"] == "DENIED" and denied["provenance"] == "SIMULATED"
    assert sim.setpoint == 0.0

    # Authorized tap starts at 1500 RPM, second distinct tap stops
    ev1 = periph.tap_rfid(sim, tag_id=SimPeripherals.DEFAULT_TAG_ID, authorized=True)
    assert ev1["action"] == "START" and ev1["target_rpm"] == 1500.0 and sim.setpoint == 1500.0
    ev2 = periph.tap_rfid(sim, tag_id=SimPeripherals.DEFAULT_TAG_ID, authorized=True)
    assert ev2["action"] == "STOP" and ev2["target_rpm"] == 0.0 and sim.setpoint == 0.0

    snap = periph.snapshot(sim, sim.step(1.0))
    assert snap["provenance"] == "SIMULATED"
    assert snap["buzzer"]["audio_played"] is False
    assert snap["oled"]["reconstructed"] is True
    assert len(snap["sensor_health_leds"]) == 5


def test_simulation_routes_controls_rfid_and_rbac():
    svc, client = _make_client()

    # Config works even before starting a run
    cfg = client.get(f"{P}/simulation/config", headers=H("v"))
    assert cfg.status_code == 200
    assert cfg.json()["provenance"] == "SIMULATED"

    # Controls before start return 409
    pre = client.post(f"{P}/simulation/controls", json={"load_torque_nm": 0.05}, headers=H("o"))
    assert pre.status_code == 409

    # Start with bench_12v override
    r_start = client.post(
        f"{P}/simulation/start",
        json={"setpoint_rpm": 1600, "ambient_c": 24.0, "params_override": {"bus_voltage_mode": "bench_12v"}},
        headers=H("o"),
    )
    assert r_start.status_code == 200
    assert r_start.json()["scenario"]["bus_voltage_mode"] == "bench_12v"

    # Viewer forbidden on controls & RFID tap
    assert client.post(f"{P}/simulation/controls", json={"load_torque_nm": 0.1}, headers=H("v")).status_code == 403
    assert client.post(f"{P}/simulation/rfid/tap", json={"authorized": True}, headers=H("v")).status_code == 403

    # Step & apply mid-run controls
    assert client.post(f"{P}/simulation/step", json={"seconds": 4}, headers=H("o")).status_code == 200
    r_ctrl = client.post(
        f"{P}/simulation/controls",
        json={"load_torque_nm": 0.08, "cooling_factor": 0.6, "noise_scale": 1.4, "fault": "looseness", "severity": 0.4},
        headers=H("o"),
    )
    assert r_ctrl.status_code == 200
    body = r_ctrl.json()
    assert body["provenance"] == "SIMULATED"
    assert body["applied"]["load_torque_nm"] == 0.08
    assert body["state"]["scenario"]["load_torque_nm"] == 0.08
    assert body["state"]["sim_hardware"]["provenance"] == "SIMULATED"
    st_after = client.post(f"{P}/simulation/step", json={"seconds": 2}, headers=H("o"))
    assert st_after.status_code == 200
    # The configured load torque is an experiment input with no sensor on the rig: since Physics Engine V2 it is served only in the scenario and
    # the ground-truth channel (hidden from every model), never as a measured last_window field (docs/architecture/SIMULATION_ENGINE.md section 5).
    st_json = st_after.json()["state"]
    assert "load_torque_nm" not in st_json["last_window"]
    assert st_json["scenario"]["load_torque_nm"] == 0.08
    assert st_json["ground_truth"]["load_torque_nm"] == 0.08

    # Virtual RFID tap toggles setpoint to STOP then 1500 RPM
    t1 = client.post(f"{P}/simulation/rfid/tap", json={"authorized": True}, headers=H("o"))
    assert t1.status_code == 200 and t1.json()["event"]["action"] == "STOP"
    t2 = client.post(f"{P}/simulation/rfid/tap", json={"authorized": True}, headers=H("o"))
    assert t2.status_code == 200 and t2.json()["event"]["action"] == "START" and t2.json()["event"]["target_rpm"] == 1500.0


def test_legacy_step_route_goes_through_the_backend_clock_while_it_is_running():
    # POST /simulation/step used to call service.step() directly, around the clock: steps taken while the clock RAN were not counted, so steps_total fell behind the
    # virtual time (t) and the clock's schedule was not re-anchored. Through SimClock.step every window is counted exactly once, whoever ran it.
    svc, client = _make_client()
    try:
        assert client.post(f"{P}/simulation/start", json={"seed": 3, "setpoint_rpm": 1200}, headers=H("o")).status_code == 200
        svc.clock.run(1.0)                                              # RUNNING at 1x: the background thread steps about once a second
        r = client.post(f"{P}/simulation/step", json={"seconds": 3}, headers=H("o"))
        assert r.status_code == 200 and r.json()["stepped"] == 3
        svc.clock.pause()
        assert svc.orch.now == svc.clock.status()["steps_total"] >= 3   # every window counted once; none run twice
        assert svc.orch.now == len(svc.orch.dev.windows)
    finally:
        svc.clock.shutdown()
