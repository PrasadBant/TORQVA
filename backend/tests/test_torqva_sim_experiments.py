"""Scenario schema, templates, Timeline / apply_stage, and (when the engine is present) the headless runner. Tests write nothing outside tmp_path."""
import copy
import json
import threading

import pytest

from torqva.simulation import experiments as ex
from torqva.simulation.simdevice import SimDevice
from torqva.simulation.sim import MotorSim

CONTRACT_TEMPLATES = ["healthy_baseline", "speed_sweep", "load_variation", "startup_shutdown", "rotor_imbalance", "bearing_degradation",
                      "increasing_friction", "thermal_response", "sensor_failure", "communication_failure", "progressive_degradation",
                      "multiple_faults", "recovery_evaluation"]


def base(**kw):
    d = {"schema": ex.SCHEMA, "seed": 1, "duration_s": 120, "stages": [{"at_s": 0, "command": "SET_SPEED", "rpm": 1500}]}
    d.update(kw)
    return d


# ----------------------------------------------------------------------------- validation
def test_defaults_filled_and_input_not_mutated():
    d = base()
    before = copy.deepcopy(d)
    n = ex.validate_scenario(d)
    assert d == before
    assert n["initial"] == {"supply_v": 12.0, "ambient_c": 22.0, "load_torque_nm": 0.0, "noise_scale": 1.0, "mount": "z_up", "ramp_pct_per_s": 300.0}   # physics-2.1.0: the default follows the deployed firmware (main.cpp: 300 %/s); it was 30 %/s (torqva_limits.h) before
    assert n["comms"] == {"latency_s": 0.0, "loss_rate": 0.0} and n["engine"] == "bench_12v" and n["faults"] == []


@pytest.mark.parametrize("patch, needle", [
    ({"duration_s": 21601}, "duration_s"), ({"duration_s": 0}, "duration_s"), ({"duration_s": 10.5}, "whole number"),
    ({"seed": -1}, "seed"), ({"seed": 2 ** 32}, "seed"), ({"seed": True}, "seed"),
    ({"initial": {"supply_v": 5.9}}, "supply_v"), ({"initial": {"supply_v": 26.1}}, "supply_v"),
    ({"initial": {"ambient_c": -10.5}}, "ambient_c"), ({"initial": {"ambient_c": 80.5}}, "ambient_c"),
    ({"initial": {"load_torque_nm": 1.01}}, "load_torque_nm"), ({"initial": {"mount": "sideways"}}, "mount"),
    ({"stages": [{"at_s": 0, "command": "SET_SPEED", "rpm": 3001}]}, "rpm"),
    ({"stages": [{"at_s": 0, "command": "SET_SPEED", "rpm": -1}]}, "rpm"),
    ({"stages": [{"at_s": 0, "command": "SET_PWM", "duty_pct": 101}]}, "duty_pct"),
    ({"stages": [{"at_s": 0, "command": "START", "duty_pct": 0}]}, "START needs a duty"),
    ({"stages": [{"at_s": 0, "command": "SET_SPEED"}]}, "rpm"), ({"stages": [{"at_s": 0, "command": "SPIN", "rpm": 1}]}, "command"),
    ({"stages": [{"at_s": 5, "command": "STOP"}, {"at_s": 2, "command": "STOP"}]}, "sorted"),
    ({"stages": [{"at_s": 500, "command": "STOP"}]}, "at_s"), ({"stages": [{"at_s": 1}]}, "at least one"),
    ({"stages": [{"at_s": 0, "command": "STOP", "rpm": 5}]}, "not used"),
    ({"faults": [{"kind": "gremlins", "severity": 0.5}]}, "unknown fault kind"),
    ({"faults": [{"kind": "rotor_imbalance", "severity": 0}]}, "severity"), ({"faults": [{"kind": "rotor_imbalance", "severity": 1.5}]}, "severity"),
    ({"faults": [{"kind": "sensor_drift", "severity": 0.5}]}, "needs a sensor"),
    ({"faults": [{"kind": "rotor_imbalance", "severity": 0.5, "sensor": "hall"}]}, "only sensor faults"),
    ({"faults": [{"kind": "rotor_imbalance", "severity": 0.5, "start_s": 999}]}, "start_s"),
    ({"faults": [{"kind": "rotor_imbalance", "severity": 0.5, "params": {"x": "a"}}]}, "params"),
    ({"comms": {"loss_rate": 1.5}}, "loss_rate"), ({"bogus": 1}, "unknown field"), ({"engine": "compat_24v"}, "engine"), ({"schema": "x/2"}, "schema"),
])
def test_rejects_with_meaningful_message(patch, needle):
    with pytest.raises(ex.ScenarioError) as e:
        ex.validate_scenario(base(**patch))
    assert any(needle in m for m in e.value.errors), e.value.errors
    assert isinstance(e.value, ValueError)


def test_collects_every_error_and_rejects_non_objects():
    with pytest.raises(ex.ScenarioError) as e:
        ex.validate_scenario(base(seed=-5, duration_s=99999, faults=[{"kind": "x", "severity": 2}]))
    assert len(e.value.errors) >= 4
    for bad in (None, [], "scenario", 3):
        with pytest.raises(ex.ScenarioError):
            ex.validate_scenario(bad)


def test_limits_accept_the_boundaries():
    ex.validate_scenario(base(duration_s=21600, seed=2 ** 32 - 1, initial={"supply_v": 6, "ambient_c": -10, "load_torque_nm": 1.0},
                              stages=[{"at_s": 0, "command": "SET_SPEED", "rpm": 3000}, {"at_s": 21600, "command": "SET_PWM", "duty_pct": 100}]))


def test_fault_kind_table_matches_the_engine_catalogue():
    from torqva.simulation.faults import FAULT_KINDS
    assert set(FAULT_KINDS) == set(ex.FAULT_KIND_INFO)
    for k, meta in FAULT_KINDS.items():
        hyp = meta["hypothesis"]
        assert ex.kind_layer(k) == meta["layer"], k
        assert ex.kind_hypothesis(k) == (hyp.value if hyp is not None else None), k


# ----------------------------------------------------------------------------- templates
def test_thirteen_templates_complete_and_valid():
    assert list(ex.TEMPLATES) == CONTRACT_TEMPLATES
    for name, t in ex.TEMPLATES.items():
        n = ex.validate_scenario(t)
        assert n["template"] == name and len(n["description"]) > 40 and n["stages"], name
        assert n["duration_s"] <= 21600


def test_template_semantics():
    T = ex.TEMPLATES
    assert not T["healthy_baseline"]["faults"]
    rec = T["recovery_evaluation"]["faults"][0]
    assert rec["duration_s"] and rec["start_s"] + rec["duration_s"] < T["recovery_evaluation"]["duration_s"] - 60      # removed mid-run
    assert {f["kind"] for f in T["communication_failure"]["faults"]} <= {k for k, (layer, _) in ex.FAULT_KIND_INFO.items() if layer == "link"}
    assert all(f["ramp_s"] > 0 for f in T["progressive_degradation"]["faults"])
    iv = [(f["start_s"], f["start_s"] + (f.get("duration_s") or 1e9)) for f in T["multiple_faults"]["faults"]]
    assert sum(1 for a in iv for b in iv if a < b and a[1] > b[0] and b[1] > a[0]) >= 1 and len(iv) >= 2
    assert any("load_torque_nm" in s for s in T["load_variation"]["stages"])
    assert len({s["rpm"] for s in T["speed_sweep"]["stages"] if "rpm" in s}) >= 5
    assert any(s.get("command") == "START" for s in T["startup_shutdown"]["stages"])
    assert {f["kind"] for f in T["sensor_failure"]["faults"]} <= {"sensor_drift", "sensor_frozen", "sensor_dropout"}
    t = ex.template("speed_sweep")
    t["seed"] = 99
    assert ex.TEMPLATES["speed_sweep"]["seed"] != 99                                       # template() hands out copies


def test_scenario_hash():
    a = ex.TEMPLATES["rotor_imbalance"]
    assert ex.scenario_hash(a) == ex.scenario_hash(copy.deepcopy(a))
    renamed = dict(copy.deepcopy(a), name="other", id="x", description="y")
    assert ex.scenario_hash(renamed) == ex.scenario_hash(a)
    assert ex.scenario_hash(dict(copy.deepcopy(a), seed=a["seed"] + 1)) != ex.scenario_hash(a)
    reordered = json.loads(json.dumps(a, sort_keys=True))
    assert ex.scenario_hash(reordered) == ex.scenario_hash(a)


# ----------------------------------------------------------------------------- timeline / apply_stage on the SimDevice protocol (no engine physics needed)
class FakeSim:
    def __init__(self):
        self.t = 0.0
        self.calls = []

    def __getattr__(self, name):
        if name.startswith("set_") or name == "add_fault":
            return lambda *a: self.calls.append((name, a))
        raise AttributeError(name)


def test_timeline_install_adds_faults_once_and_apply_due_orders_stages():
    sc = base(duration_s=100, initial={"supply_v": 13.0}, comms={"latency_s": 1.0, "loss_rate": 0.2},
              stages=[{"at_s": 0, "command": "SET_SPEED", "rpm": 1000}, {"at_s": 10, "load_torque_nm": 0.1}, {"at_s": 10, "command": "STOP"},
                      {"at_s": 50, "command": "SET_SPEED", "rpm": 2000}],
              faults=[{"kind": "rotor_imbalance", "severity": 0.5, "start_s": 20}])
    tl = ex.Timeline(sc)
    sim = FakeSim()
    tl.install(sim, None)
    assert [c[1][0].kind for c in sim.calls if c[0] == "add_fault"] == ["rotor_imbalance", "comm_latency", "packet_loss"]
    assert ("set_supply_voltage", (13.0,)) in sim.calls
    sent = []
    send = lambda typ, p, p2, p3: sent.append((typ, p)) or {"status": "ACCEPTED", "reason": "OK"}
    assert [s["at_s"] for s in tl.apply_due(sim, None, send=send)] == [0]
    sim.t = 9.0
    assert tl.apply_due(sim, None, send=send) == []
    sim.t = 10.0
    applied = tl.apply_due(sim, None, send=send)
    assert [s.get("command") for s in applied] == [None, "STOP"] and ("set_load_torque", (0.1,)) in sim.calls
    assert sent == [("SET_SPEED", 1000.0), ("STOP", 0.0)]
    assert tl.apply_due(sim, None, send=send) == [] and not tl.done(sim)
    sim.t = 100.0
    assert [s["rpm"] for s in tl.apply_due(sim, None, send=send)] == [2000] and tl.done(sim)
    assert [a["status"] for a in tl.acks] == ["ACCEPTED"] * 3 and tl.acks[0]["at_s"] == 0


def test_default_sender_uses_protocol_keeps_foreign_lines_and_records_rejections():
    dev = SimDevice(MotorSim(0))
    dev.out.append('{"t":"ack","id":7,"status":"ACCEPTED","reason":"OK"}')
    send = ex.default_sender(dev)
    a1 = send("SET_SPEED", 1500.0, 0.0, 0.0)
    assert a1["status"] == "ACCEPTED" and a1["id"] == 1_000_000 and dev.sim.setpoint == 1500.0
    assert dev.out == ['{"t":"ack","id":7,"status":"ACCEPTED","reason":"OK"}']        # the foreign line is back, in order, and was not consumed
    seq_before = dev.last_seq
    a2 = send("SET_SPEED", 99999.0, 0.0, 0.0)
    assert a2["status"] == "REJECTED" and a2["reason"] == "RPM_OUT_OF_RANGE" and a2["id"] == 1_000_001
    assert dev.last_seq == seq_before + 1                                              # the seq was consumed (the device validates the range after the seq check)
    assert dev.sim.setpoint == 1500.0
    assert send("STOP")["status"] == "COMPLETED" and dev.sim.setpoint == 0.0
    assert len(dev.out) == 1


def test_apply_stage_environment_and_rejection_returned_not_raised():
    sim = FakeSim()
    acks = ex.apply_stage(sim, None, {"at_s": 3, "supply_v": 14.0, "ambient_c": 30.0, "noise_scale": 2.0, "load_torque_nm": 0.2})
    assert acks == [] and [c[0] for c in sim.calls] == ["set_supply_voltage", "set_ambient", "set_load_torque", "set_noise_scale"]
    out = ex.apply_stage(sim, None, {"at_s": 3, "command": "SET_RAMP", "ramp_up": 10, "ramp_down": 20},
                         send=lambda t, p, p2, p3: {"status": "REJECTED", "reason": "UNKNOWN_TYPE", "p": (p, p2)})
    assert out[0]["status"] == "REJECTED" and out[0]["reason"] == "UNKNOWN_TYPE" and out[0]["p"] == (10.0, 20.0) and out[0]["type"] == "SET_RAMP"


def test_set_path_and_unknown_parameter():
    sc = ex.template("speed_sweep")
    ex._set_path(sc, "initial.load_torque_nm", 0.1)
    ex._set_path(sc, "stages[1].rpm", 1111)
    assert sc["initial"]["load_torque_nm"] == 0.1 and sc["stages"][1]["rpm"] == 1111
    with pytest.raises(ex.ScenarioError):
        ex._set_path(sc, "stages[99].rpm", 1)
    with pytest.raises(ex.ScenarioError):
        ex.new_engine(0, {"not_a_param": 1.0})


# ----------------------------------------------------------------------------- the real engine
ENGINE_READY = hasattr(MotorSim, "add_fault") and hasattr(MotorSim, "ground_truth") and hasattr(MotorSim, "set_supply_voltage")
needs_engine = pytest.mark.skipif(not ENGINE_READY, reason="bench_12v engine (MotorSim.add_fault/ground_truth/set_supply_voltage) not delivered yet")


def short(name="rotor_imbalance", duration=40, **over):
    s = ex.template(name)
    s["duration_s"] = duration
    for f in s["faults"]:
        f["start_s"] = min(f["start_s"], duration * 0.4)
        f["ramp_s"] = min(f.get("ramp_s", 0.0), 5.0)
        if f.get("duration_s"):
            f["duration_s"] = min(f["duration_s"], duration * 0.3)
    s["stages"] = [st for st in s["stages"] if st["at_s"] <= duration]
    s.update(over)
    return s


@needs_engine
def test_run_scenario_rows_are_separate_and_deterministic():
    a = ex.run_scenario(short())
    b = ex.run_scenario(short())
    assert a["window_hash"] == b["window_hash"] and a["windows"] == b["windows"] and a["ground_truth"] == b["ground_truth"]
    assert a["provenance"] == "SIMULATED" and a["engine"]["engine"] == "bench_12v" and a["n_windows_expected"] == 40
    assert set(a["windows"][0]) == set(ex.FEATURE_COLUMNS) and set(a["ground_truth"][0]) == set(ex.LABEL_COLUMNS)
    assert not (set(ex.FEATURE_COLUMNS) & {"fault_active", "hypothesis", "fault_kinds", "active_faults", "true_rpm"})
    assert any(g["fault_active"] for g in a["ground_truth"]) and not a["ground_truth"][0]["fault_active"]
    assert all(c["status"] in ("ACCEPTED", "COMPLETED") for c in a["commands"])
    assert ex.run_scenario(short(seed=2))["window_hash"] != a["window_hash"]


@needs_engine
def test_run_scenario_equals_manual_timeline_loop_and_sink_streams():
    sc = short("healthy_baseline", 30)
    r = ex.run_scenario(sc)
    sim, dev, tl = ex.build_run(sc)
    rows = []
    while not tl.done(sim):
        tl.apply_due(sim, dev)
        rows += [ex.window_row(w) for w in dev.advance(1)]
    assert rows == r["windows"]
    got = []
    r2 = ex.run_scenario(sc, sink=lambda w, g: got.append((w, g)))
    assert r2["windows"] == [] and [w for w, _ in got] == r["windows"] and r2["window_hash"] == r["window_hash"]


@needs_engine
def test_run_scenario_cancel_and_progress():
    ev = threading.Event()
    calls = []

    def prog(f, m):
        calls.append(f)
        if f >= 0.3:
            ev.set()

    r = ex.run_scenario(short("healthy_baseline", 100), cancel=ev, progress=prog)
    assert r["cancelled"] and 0 < r["n_windows_expected"] < 100 and calls


@needs_engine
@pytest.mark.parametrize("name", CONTRACT_TEMPLATES)
def test_every_template_runs_on_the_engine(name):
    r = ex.run_scenario(short(name, 45))
    assert r["n_windows_delivered"] > 0 and not r["cancelled"]
    rejected = [c for c in r["commands"] if c["status"] == "REJECTED"]
    assert not rejected, rejected


@needs_engine
def test_sweep_returns_steady_state_metrics():
    out = ex.run_sweep({"base": short("healthy_baseline", 60), "parameter": "initial.load_torque_nm", "values": [0.0, 0.03], "seeds": [1, 2]})
    assert out["provenance"] == "SIMULATED" and len(out["results"]) == 2 and not out["cancelled"]
    i0, i1 = (r["metrics"]["current"]["mean"] for r in out["results"])
    assert i1 > i0                                                                  # more load, more current
    assert out["results"][0]["metrics"]["rpm"]["n"] == 2


@needs_engine
def test_bench_device_evaluates_no_thresholds_because_the_deployed_firmware_evaluates_none():
    # Changed in physics-2.1.0. This test used to pin a simulated 9.0 V under-voltage window on the bench engine (a VOLTAGE latch while the supply sagged). The deployed firmware's
    # SafetyMonitor::update() compares no threshold and always returns drive_allowed = true (firmware/lib/torqva_core/safety/safety.cpp:46-58, commit d893acc; pinned by the native
    # tests test_direct_mode_*), so the bench device mirrors that: no voltage, current, temperature or heartbeat trip. The evidence is in
    # docs/reports/simulation-engine-v2/FIRMWARE_AUDIT.md. The research mode (compat_24v) keeps its protections (test_torqva_simulation_advanced.py).
    sc = short("healthy_baseline", 40)
    sc["stages"] = [{"at_s": 0, "command": "SET_SPEED", "rpm": 2000}]
    sim, dev, tl = ex.build_run(sc)
    while not tl.done(sim):
        tl.apply_due(sim, dev)
        dev.advance(1)
    assert not dev.estop and dev.windows[-1].rpm > 1500
    sim, dev = ex.build_sim(sc, volt_min_v=9.0, heartbeat_timeout_s=2.0)             # a 9.0 V window and an armed 2 s heartbeat watchdog are both ignored by the bench device
    tl = ex.Timeline(sc)
    tl.install(sim, dev)
    for _ in range(12):
        tl.apply_due(sim, dev)
        dev.advance(1)
    assert min(w.voltage for w in dev.windows) < 9.0                                  # the bench supply did sag below the window ...
    assert not dev.estop and dev.windows[-1].rpm > 1500                               # ... and the drive kept running with no host heartbeat at all


@needs_engine
def test_every_template_runs_its_full_duration_without_a_protective_trip():
    for name in CONTRACT_TEMPLATES:
        sim, dev, tl = ex.build_run(ex.template(name))
        while not tl.done(sim):
            tl.apply_due(sim, dev)
            dev.advance(1)
            if len(dev.windows) > 2:
                del dev.windows[:-1]
        assert not dev.estop, f"{name}: protective trip {dev.estop_reason} at t={sim.t}"
        assert all(a["status"] != "REJECTED" for a in tl.acks), name
