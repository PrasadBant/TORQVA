"""Scenario schema `torqva.sim.scenario/1`, templates, the shared `Timeline`, and the headless scenario runner (bench_12v engine).

Everything produced here is provenance SIMULATED. Nothing here opens a port, constructs SimulationService or imports torqva.device:
the runner builds a MotorSim and a SimDevice directly (docs/architecture/SIMULATION_ENGINE.md section 9).

`apply_stage` is the ONE function that applies a scenario stage and `Timeline` is the ONE scheduler. The headless runner and the live
SimulationService both use them, and commands go through the SimDevice JSON-line protocol (through an injectable `send`) so the firmware
validation rules mirrored there apply identically in both.
"""
from __future__ import annotations

import copy
import dataclasses
import hashlib
import json
import math
import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np

from torqva.simulation.sim import FIRMWARE_RAMP_PCT_PER_S

SCHEMA = "torqva.sim.scenario/1"
RUN_SCHEMA = "torqva.sim.run/1"
ENGINE = "bench_12v"
PROVENANCE = "SIMULATED"

MAX_DURATION_S = 6 * 3600.0
RPM_RANGE = (0.0, 3000.0)
DUTY_RANGE = (0.0, 100.0)
LOAD_RANGE = (0.0, 1.0)
AMBIENT_RANGE = (-10.0, 80.0)
SUPPLY_RANGE = (6.0, 26.0)
SEED_MAX = 2 ** 32 - 1
NOISE_RANGE = (0.0, 10.0)
RAMP_RANGE = (0.1, 1000.0)
MAX_STAGES = 2000
MAX_FAULTS = 64
SENSORS = ("hall", "ina219", "adxl345", "ds18b20", "inmp441")
COMMANDS = ("START", "SET_PWM", "SET_SPEED", "SET_RAMP", "STOP")

# Fault catalogue of the contract (section 4): kind -> (layer, mapped Hypothesis value or None). The engine's own FAULT_KINDS is authoritative
# for validation when it can be imported (see fault_kinds()); a test asserts both agree.
FAULT_KIND_INFO: Dict[str, Tuple[str, Optional[str]]] = {
    "rotor_imbalance": ("plant", "imbalance"),
    "mechanical_looseness": ("plant", "looseness"),
    "bearing_degradation": ("plant", None),
    "excess_friction": ("plant", "overload"),
    "mechanical_overload": ("plant", "overload"),
    "shaft_misalignment": ("plant", None),
    "thermal_degradation": ("plant", None),
    "cooling_degradation": ("plant", "cooling_failure"),
    "supply_fluctuation": ("plant", "supply_voltage"),
    "sensor_drift": ("sensor", "sensor_fault"),
    "sensor_frozen": ("sensor", "sensor_fault"),
    "sensor_dropout": ("sensor", "sensor_fault"),
    "telemetry_corruption": ("link", None),
    "comm_latency": ("link", None),
    "packet_loss": ("link", None),
    "device_disconnect": ("link", None),
}
SENSOR_KINDS = tuple(k for k, (layer, _) in FAULT_KIND_INFO.items() if layer == "sensor")


def fault_kinds() -> Tuple[str, ...]:
    """Fault kinds the engine accepts (the engine's FAULT_KINDS when importable, else the contract table)."""
    try:
        from torqva.simulation.faults import FAULT_KINDS          # type: ignore
        return tuple(FAULT_KINDS)
    except ImportError:
        return tuple(FAULT_KIND_INFO)


def kind_layer(kind: str) -> str:
    return FAULT_KIND_INFO.get(kind, ("plant", None))[0]


def kind_hypothesis(kind: str) -> Optional[str]:
    return FAULT_KIND_INFO.get(kind, ("plant", None))[1]


class ScenarioError(ValueError):
    """A scenario failed validation. `.errors` lists every problem found (path: message)."""

    def __init__(self, errors: List[str]):
        self.errors = list(errors)
        super().__init__("invalid scenario: " + "; ".join(self.errors))


# --------------------------------------------------------------------------------------------- validation
def _is_num(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


class _V:
    def __init__(self) -> None:
        self.errors: List[str] = []

    def err(self, path: str, msg: str) -> None:
        self.errors.append(f"{path}: {msg}")

    def num(self, d: Dict[str, Any], key: str, path: str, lo: Optional[float], hi: Optional[float], default: Any = None,
            *, required: bool = False, lo_open: bool = False) -> Any:
        if key not in d or d[key] is None:
            if required:
                self.err(f"{path}.{key}", "is required")
            return default
        v = d[key]
        if not _is_num(v):
            self.err(f"{path}.{key}", f"must be a finite number, got {v!r}")
            return default
        if lo is not None and (v < lo or (lo_open and v <= lo)):
            self.err(f"{path}.{key}", f"must be {'>' if lo_open else '>='} {lo}, got {v}")
        if hi is not None and v > hi:
            self.err(f"{path}.{key}", f"must be <= {hi}, got {v}")
        return float(v)

    def unknown(self, d: Dict[str, Any], allowed: Tuple[str, ...], path: str) -> None:
        for k in d:
            if k not in allowed:
                self.err(f"{path}.{k}" if path else k, f"unknown field (allowed: {', '.join(allowed)})")


_TOP = ("schema", "id", "name", "description", "template", "engine", "seed", "duration_s", "initial", "stages", "faults", "comms")
_INITIAL = ("supply_v", "ambient_c", "load_torque_nm", "noise_scale", "mount", "ramp_pct_per_s")
_STAGE = ("at_s", "command", "duty_pct", "rpm", "ramp_up", "ramp_down", "load_torque_nm", "ambient_c", "supply_v", "noise_scale")
_FAULT = ("kind", "severity", "start_s", "duration_s", "ramp_s", "intermittent_period_s", "intermittent_duty", "sensor", "params",
          "clears_below_rpm")
_MOUNT_RE = re.compile(r"^[xyz]_(up|down)$")
INITIAL_DEFAULTS = {"supply_v": 12.0, "ambient_c": 22.0, "load_torque_nm": 0.0, "noise_scale": 1.0, "mount": "z_up", "ramp_pct_per_s": FIRMWARE_RAMP_PCT_PER_S}


def validate_scenario(d: Any) -> Dict[str, Any]:
    """Strict validation. Returns a normalised deep copy (defaults filled) or raises ScenarioError listing every problem."""
    v = _V()
    if not isinstance(d, dict):
        raise ScenarioError([f"scenario must be an object, got {type(d).__name__}"])
    v.unknown(d, _TOP, "")
    out: Dict[str, Any] = {"schema": SCHEMA}
    if d.get("schema", SCHEMA) != SCHEMA:
        v.err("schema", f"must be {SCHEMA!r}, got {d.get('schema')!r}")
    for key, limit in (("id", 120), ("name", 160), ("description", 4000)):
        val = d.get(key, "")
        if val is None:
            val = ""
        if not isinstance(val, str):
            v.err(key, "must be a string")
            val = ""
        elif len(val) > limit:
            v.err(key, f"too long ({len(val)} > {limit} characters)")
        out[key] = val
    tpl = d.get("template")
    if tpl is not None and tpl not in TEMPLATES:
        v.err("template", f"unknown template {tpl!r} (known: {', '.join(TEMPLATES)})")
    out["template"] = tpl
    if d.get("engine", ENGINE) != ENGINE:
        v.err("engine", f"only {ENGINE!r} is supported for scenarios, got {d.get('engine')!r}")
    out["engine"] = ENGINE
    seed = d.get("seed", 1)
    if isinstance(seed, bool) or not isinstance(seed, int) or not (0 <= seed <= SEED_MAX):
        v.err("seed", f"must be an integer in 0..{SEED_MAX}, got {seed!r}")
        seed = 1
    out["seed"] = seed
    dur = v.num(d, "duration_s", "", 1.0, MAX_DURATION_S, required=True)
    if dur is not None and dur != int(dur):
        v.err("duration_s", f"must be a whole number of 1 s windows, got {dur}")
    out["duration_s"] = int(dur) if dur is not None else 0
    duration = out["duration_s"]

    ini = d.get("initial", {})
    if ini is None:
        ini = {}
    if not isinstance(ini, dict):
        v.err("initial", "must be an object")
        ini = {}
    v.unknown(ini, _INITIAL, "initial")
    o_ini: Dict[str, Any] = {}
    o_ini["supply_v"] = v.num(ini, "supply_v", "initial", *SUPPLY_RANGE, default=INITIAL_DEFAULTS["supply_v"])
    o_ini["ambient_c"] = v.num(ini, "ambient_c", "initial", *AMBIENT_RANGE, default=INITIAL_DEFAULTS["ambient_c"])
    o_ini["load_torque_nm"] = v.num(ini, "load_torque_nm", "initial", *LOAD_RANGE, default=0.0)
    o_ini["noise_scale"] = v.num(ini, "noise_scale", "initial", *NOISE_RANGE, default=1.0)
    o_ini["ramp_pct_per_s"] = v.num(ini, "ramp_pct_per_s", "initial", *RAMP_RANGE, default=INITIAL_DEFAULTS["ramp_pct_per_s"])
    mount = ini.get("mount", INITIAL_DEFAULTS["mount"])
    if not isinstance(mount, str) or not _MOUNT_RE.match(mount):
        v.err("initial.mount", f"must look like 'z_up' (axis x|y|z, then up|down), got {mount!r}")
        mount = INITIAL_DEFAULTS["mount"]
    o_ini["mount"] = mount
    out["initial"] = o_ini

    stages = d.get("stages", [])
    if stages is None:
        stages = []
    o_stages: List[Dict[str, Any]] = []
    if not isinstance(stages, list):
        v.err("stages", "must be a list")
        stages = []
    if len(stages) > MAX_STAGES:
        v.err("stages", f"too many stages ({len(stages)} > {MAX_STAGES})")
        stages = stages[:MAX_STAGES]
    last_at = -1.0
    for i, st in enumerate(stages):
        p = f"stages[{i}]"
        if not isinstance(st, dict):
            v.err(p, "must be an object")
            continue
        v.unknown(st, _STAGE, p)
        at = v.num(st, "at_s", p, 0.0, float(duration) if duration else None, required=True)
        if at is not None:
            if at < last_at:
                v.err(f"{p}.at_s", f"stages must be sorted by at_s ({at} comes after {last_at})")
            last_at = max(last_at, at)
        o: Dict[str, Any] = {"at_s": at if at is not None else 0.0}
        cmd = st.get("command")
        if cmd is not None:
            if cmd not in COMMANDS:
                v.err(f"{p}.command", f"must be one of {', '.join(COMMANDS)}, got {cmd!r}")
            else:
                o["command"] = cmd
                if cmd in ("START", "SET_PWM"):
                    duty = v.num(st, "duty_pct", p, DUTY_RANGE[0], DUTY_RANGE[1], required=True)
                    if cmd == "START" and duty is not None and duty <= 0:
                        v.err(f"{p}.duty_pct", "START needs a duty above 0 (use STOP to stop)")
                    o["duty_pct"] = duty
                elif cmd == "SET_SPEED":
                    o["rpm"] = v.num(st, "rpm", p, RPM_RANGE[0], RPM_RANGE[1], required=True)
                elif cmd == "SET_RAMP":
                    up = v.num(st, "ramp_up", p, RAMP_RANGE[0], RAMP_RANGE[1], required=True)
                    dn = v.num(st, "ramp_down", p, RAMP_RANGE[0], RAMP_RANGE[1], default=up)
                    o["ramp_up"], o["ramp_down"] = up, dn
                if cmd not in ("START", "SET_PWM") and "duty_pct" in st:
                    v.err(f"{p}.duty_pct", f"not used by {cmd}")
                if cmd != "SET_SPEED" and "rpm" in st:
                    v.err(f"{p}.rpm", f"not used by {cmd}")
                if cmd != "SET_RAMP" and ("ramp_up" in st or "ramp_down" in st):
                    v.err(f"{p}.ramp_up", f"ramp_up/ramp_down are only used by SET_RAMP, not {cmd}")
        else:
            for k in ("duty_pct", "rpm", "ramp_up", "ramp_down"):
                if k in st:
                    v.err(f"{p}.{k}", "needs a `command`")
        for key, rng in (("load_torque_nm", LOAD_RANGE), ("ambient_c", AMBIENT_RANGE), ("supply_v", SUPPLY_RANGE), ("noise_scale", NOISE_RANGE)):
            if key in st and st[key] is not None:
                o[key] = v.num(st, key, p, *rng)
        if len(o) == 1:
            v.err(p, "a stage must set at least one of command, load_torque_nm, ambient_c, supply_v, noise_scale")
        o_stages.append(o)
    out["stages"] = o_stages

    faults = d.get("faults", [])
    if faults is None:
        faults = []
    o_faults: List[Dict[str, Any]] = []
    if not isinstance(faults, list):
        v.err("faults", "must be a list")
        faults = []
    if len(faults) > MAX_FAULTS:
        v.err("faults", f"too many faults ({len(faults)} > {MAX_FAULTS})")
        faults = faults[:MAX_FAULTS]
    kinds = fault_kinds()
    for i, f in enumerate(faults):
        p = f"faults[{i}]"
        if not isinstance(f, dict):
            v.err(p, "must be an object")
            continue
        v.unknown(f, _FAULT, p)
        kind = f.get("kind")
        if kind not in kinds:
            v.err(f"{p}.kind", f"unknown fault kind {kind!r} (known: {', '.join(kinds)})")
        o = {"kind": kind}
        o["severity"] = v.num(f, "severity", p, 0.0, 1.0, required=True, lo_open=True)
        o["start_s"] = v.num(f, "start_s", p, 0.0, float(duration) if duration else None, default=0.0)
        o["duration_s"] = v.num(f, "duration_s", p, 0.0, MAX_DURATION_S, lo_open=True)
        o["ramp_s"] = v.num(f, "ramp_s", p, 0.0, MAX_DURATION_S, default=0.0)
        o["intermittent_period_s"] = v.num(f, "intermittent_period_s", p, 0.0, MAX_DURATION_S, lo_open=True)
        o["intermittent_duty"] = v.num(f, "intermittent_duty", p, 0.0, 1.0, default=0.5, lo_open=True)
        o["clears_below_rpm"] = v.num(f, "clears_below_rpm", p, RPM_RANGE[0], RPM_RANGE[1])
        sensor = f.get("sensor")
        if kind in SENSOR_KINDS:
            if sensor not in SENSORS:
                v.err(f"{p}.sensor", f"{kind} needs a sensor, one of {', '.join(SENSORS)}; got {sensor!r}")
        elif sensor is not None:
            v.err(f"{p}.sensor", f"only sensor faults take a sensor ({', '.join(SENSOR_KINDS)})")
        o["sensor"] = sensor
        params = f.get("params", {})
        if params is None:
            params = {}
        if not isinstance(params, dict) or not all(isinstance(k, str) and _is_num(x) for k, x in params.items()):
            v.err(f"{p}.params", "must be an object of finite numbers")
            params = {}
        o["params"] = {k: float(x) for k, x in sorted(params.items())}
        o_faults.append(o)
    out["faults"] = o_faults

    comms = d.get("comms", {})
    if comms is None:
        comms = {}
    if not isinstance(comms, dict):
        v.err("comms", "must be an object")
        comms = {}
    v.unknown(comms, ("latency_s", "loss_rate"), "comms")
    out["comms"] = {"latency_s": v.num(comms, "latency_s", "comms", 0.0, 60.0, default=0.0),
                    "loss_rate": v.num(comms, "loss_rate", "comms", 0.0, 1.0, default=0.0)}
    if v.errors:
        raise ScenarioError(v.errors)
    return out


def scenario_hash(d: Dict[str, Any]) -> str:
    """Hash of the simulation-relevant content (id, name, description and template are labels and do not change the run)."""
    n = validate_scenario(d)
    for k in ("id", "name", "description", "template"):
        n.pop(k, None)
    return hashlib.sha256(json.dumps(n, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------------------------- templates
def _tpl(name: str, description: str, duration_s: int, *, seed: int = 1, initial: Optional[dict] = None, stages: Optional[list] = None,
         faults: Optional[list] = None, comms: Optional[dict] = None) -> Dict[str, Any]:
    return {"schema": SCHEMA, "id": f"tpl_{name}", "name": name.replace("_", " ").capitalize(), "description": description, "template": name,
            "engine": ENGINE, "seed": seed, "duration_s": duration_s, "initial": initial or {}, "stages": stages or [], "faults": faults or [],
            "comms": comms or {"latency_s": 0.0, "loss_rate": 0.0}}


def _speed(at: float, rpm: float) -> dict:
    return {"at_s": at, "command": "SET_SPEED", "rpm": rpm}


def _stop(at: float) -> dict:
    return {"at_s": at, "command": "STOP"}


TEMPLATES: Dict[str, Dict[str, Any]] = {t["template"]: t for t in [
    _tpl("healthy_baseline", "Healthy motor at a steady 1500 rpm for 5 minutes, no faults. The reference for false-alarm rates.", 300,
         stages=[_speed(0, 1500), _stop(285)]),
    _tpl("speed_sweep", "Closed-loop speed steps from 500 to 2500 rpm and back, 60 s per step, no faults. Exercises the operating-point baselines.", 660,
         stages=[_speed(0, 500), _speed(60, 1000), _speed(120, 1500), _speed(180, 2000), _speed(240, 2500), _speed(300, 2000),
                 _speed(360, 1500), _speed(420, 1000), _speed(480, 500), _stop(600)]),
    _tpl("load_variation", "Steady 1200 rpm while the shaft load steps 0, 0.01, 0.02, 0.03 N*m and back. Current and duty rise with load, no fault is present. "
         "The loads are small because the 12 V bench supply sags hard under current.", 540,
         stages=[_speed(0, 1200), {"at_s": 90, "load_torque_nm": 0.01}, {"at_s": 180, "load_torque_nm": 0.02}, {"at_s": 270, "load_torque_nm": 0.03},
                 {"at_s": 360, "load_torque_nm": 0.01}, {"at_s": 450, "load_torque_nm": 0.0}, _stop(520)]),
    _tpl("startup_shutdown", "Open-loop START at 30 % duty, stop and coast, then a closed-loop restart to 1800 rpm and a final stop. Transients, no faults.", 300,
         stages=[{"at_s": 5, "command": "START", "duty_pct": 30}, _stop(60), _speed(120, 1800), _stop(240)]),
    _tpl("rotor_imbalance", "Rotor imbalance rising to 0.6 over 30 s starting at 120 s, at 1800 rpm. Raises the 1x vibration.", 420, seed=11,
         stages=[_speed(0, 1800)], faults=[{"kind": "rotor_imbalance", "severity": 0.6, "start_s": 120, "ramp_s": 30}]),
    _tpl("bearing_degradation", "Bearing wear rising slowly to 0.5 over 200 s from 150 s: more friction, defect impulses and broadband vibration.", 600, seed=12,
         stages=[_speed(0, 1200)], faults=[{"kind": "bearing_degradation", "severity": 0.5, "start_s": 150, "ramp_s": 200}]),
    _tpl("increasing_friction", "Excess friction (mapped to the overload hypothesis) ramping to 0.35 over 400 s from 100 s. Current and duty rise at constant speed.", 600,
         seed=13, stages=[_speed(0, 1200)], faults=[{"kind": "excess_friction", "severity": 0.35, "start_s": 100, "ramp_s": 400}]),
    _tpl("thermal_response", "1200 rpm under 0.02 N*m with the cooling degrading to 0.5 over 300 s from 300 s: the housing temperature climbs faster.", 900, seed=14,
         stages=[_speed(0, 1200), {"at_s": 0, "load_torque_nm": 0.02}],
         faults=[{"kind": "cooling_degradation", "severity": 0.5, "start_s": 300, "ramp_s": 300}]),
    _tpl("sensor_failure", "The ADXL345 returns no valid reading for 60 s from 150 s, then the DS18B20 drifts from 250 s. Sensor faults, the motor itself is healthy.", 420,
         seed=15, stages=[_speed(0, 1500)],
         faults=[{"kind": "sensor_dropout", "severity": 1.0, "start_s": 150, "duration_s": 60, "sensor": "adxl345"},
                 {"kind": "sensor_drift", "severity": 0.6, "start_s": 250, "ramp_s": 60, "sensor": "ds18b20", "params": {"drift_per_s": 0.02}}]),
    _tpl("communication_failure", "Link faults only: 40 % packet loss from 100 s for 60 s, 2 s latency from 200 s for 60 s, a 20 s disconnect at 300 s. "
         "The motor and sensors are healthy; the telemetry that arrives is late or missing.", 360, seed=16, stages=[_speed(0, 1500)],
         faults=[{"kind": "packet_loss", "severity": 0.5, "start_s": 100, "duration_s": 60, "params": {"loss_rate": 0.4}},
                 {"kind": "comm_latency", "severity": 0.5, "start_s": 200, "duration_s": 60, "params": {"latency_s": 2.0}},
                 {"kind": "device_disconnect", "severity": 1.0, "start_s": 300, "duration_s": 20}]),
    _tpl("progressive_degradation", "Two slow degradations: bearing wear (0.4 over 700 s from 100 s) and winding resistance rising (0.3 over 600 s from 200 s).", 900,
         seed=17, stages=[_speed(0, 1200)],
         faults=[{"kind": "bearing_degradation", "severity": 0.4, "start_s": 100, "ramp_s": 700},
                 {"kind": "thermal_degradation", "severity": 0.3, "start_s": 200, "ramp_s": 600}]),
    _tpl("multiple_faults", "Three overlapping faults at 1800 rpm: imbalance from 120 s, looseness from 180 s, supply sag from 240 s for 120 s.", 600, seed=18,
         stages=[_speed(0, 1800)],
         faults=[{"kind": "rotor_imbalance", "severity": 0.5, "start_s": 120, "ramp_s": 20},
                 {"kind": "mechanical_looseness", "severity": 0.4, "start_s": 180, "ramp_s": 20},
                 {"kind": "supply_fluctuation", "severity": 0.5, "start_s": 240, "duration_s": 120}]),
    _tpl("recovery_evaluation", "Excess friction 0.7 from 150 s that is removed at 300 s (fault duration 150 s): does the monitoring return to normal afterwards?", 600,
         seed=19, stages=[_speed(0, 1500)], faults=[{"kind": "excess_friction", "severity": 0.7, "start_s": 150, "ramp_s": 10, "duration_s": 150}]),
]}
TEMPLATE_NAMES = tuple(TEMPLATES)


def template(name: str) -> Dict[str, Any]:
    if name not in TEMPLATES:
        raise KeyError(f"unknown template {name!r}")
    return copy.deepcopy(TEMPLATES[name])


# --------------------------------------------------------------------------------------------- engine construction
def _engine_meta(sim: Any) -> Dict[str, Any]:
    """Engine version and parameter hash. Uses the engine's own helpers when they exist, else hashes the SimParams dataclass."""
    from torqva.simulation import sim as simmod
    meta: Dict[str, Any] = {"engine": ENGINE,
                            "engine_version": getattr(simmod, "ENGINE_VERSION", None) or getattr(sim, "ENGINE_VERSION", None) or "unversioned"}
    ph = None
    for src, name in ((sim, "param_hash"), (sim, "params_hash"), (simmod, "param_hash"), (simmod, "params_hash")):
        fn = getattr(src, name, None)
        if callable(fn):
            try:
                ph = fn() if src is sim else fn(sim.p)
                break
            except TypeError:
                continue
    if ph is None:
        try:
            ph = hashlib.sha256(json.dumps(dataclasses.asdict(sim.p), sort_keys=True, default=str).encode("utf-8")).hexdigest()
        except Exception:
            ph = ""
    meta["param_hash"] = ph
    meta["physics_dt_s"] = getattr(sim.p, "physics_dt_s", None)
    meta["calibrated_to_physical_rig"] = False
    return meta


def new_engine(seed: int = 0, params: Optional[Dict[str, float]] = None) -> Any:
    """A bare bench_12v MotorSim (no scenario applied). `params` overrides SimParams fields (used by parameter sweeps)."""
    from torqva.simulation.sim import MotorSim, SimParams
    p = SimParams(bus_voltage_mode=ENGINE)
    for k, v in (params or {}).items():
        if not hasattr(p, k):
            raise ScenarioError([f"params.{k}: unknown engine parameter"])
        setattr(p, k, v)
    return MotorSim(seed, p)


def engine_info() -> Dict[str, Any]:
    return _engine_meta(new_engine(0))


def _link_faults_from_comms(comms: Dict[str, float]) -> List[Dict[str, Any]]:
    out = []
    if comms.get("latency_s", 0.0) > 0:
        out.append({"kind": "comm_latency", "severity": 1.0, "start_s": 0.0, "params": {"latency_s": comms["latency_s"]}})
    if comms.get("loss_rate", 0.0) > 0:
        out.append({"kind": "packet_loss", "severity": 1.0, "start_s": 0.0, "params": {"loss_rate": comms["loss_rate"]}})
    return out


def _fault_spec(f: Dict[str, Any]) -> Any:
    from torqva.simulation.faults import FaultSpec               # type: ignore
    kw = {k: f[k] for k in ("kind", "severity", "start_s", "duration_s", "ramp_s", "intermittent_period_s", "intermittent_duty", "sensor", "clears_below_rpm")
          if f.get(k) is not None}
    kw["params"] = dict(f.get("params") or {})
    return FaultSpec(**kw)


def build_sim(d: Dict[str, Any], *, params: Optional[Dict[str, float]] = None, heartbeat_timeout_s: float = 1e12,
              volt_min_v: Optional[float] = None) -> Tuple[Any, Any]:
    """Construct the seeded bench_12v MotorSim and its SimDevice for a scenario. Nothing from the scenario is applied yet: call
    `Timeline(d).install(sim, dev)` (or use build_run). The default heartbeat watchdog is disabled: a headless run has no host link to lose.
    `volt_min_v` overrides the simulated device's voltage window, which only the 24 V research mode evaluates (the bench device evaluates none)."""
    from torqva.simulation.simdevice import SimDevice
    sc = validate_scenario(d)
    sim = new_engine(sc["seed"], params)
    dev = SimDevice(sim, heartbeat_timeout_s=heartbeat_timeout_s) if volt_min_v is None else SimDevice(sim, heartbeat_timeout_s=heartbeat_timeout_s, volt_min_v=volt_min_v)
    return sim, dev


def build_run(d: Dict[str, Any], *, params: Optional[Dict[str, float]] = None) -> Tuple[Any, Any, "Timeline"]:
    """build_sim + a Timeline already installed. Returns (sim, dev, timeline)."""
    sim, dev = build_sim(d, params=params)
    tl = Timeline(d)
    tl.install(sim, dev)
    return sim, dev, tl


# --------------------------------------------------------------------------------------------- command sending (shared with the live service)
_CMD_ID0 = 1_000_000
Sender = Callable[[str, float, float, float], Dict[str, Any]]


def default_sender(dev: Any) -> Sender:
    """Headless sender: builds the JSON line (key=dev.key, ttl 5000, age 0, seq=dev.last_seq+1, ids from a counter starting at 1_000_000),
    calls dev.send_line and collects ONLY the acks carrying its own id from dev.poll_lines(); every other line is put back on dev.out."""

    def send(typ: str, p: float = 0.0, p2: float = 0.0, p3: float = 0.0) -> Dict[str, Any]:
        cid = dev.__dict__.get("_scn_cmd_id", _CMD_ID0)
        dev.__dict__["_scn_cmd_id"] = cid + 1
        before = dev.poll_lines()                                 # lines that were already queued must survive untouched
        dev.send_line(json.dumps({"id": cid, "type": typ, "k": dev.key, "seq": dev.last_seq + 1, "ttl": 5000, "age": 0, "p": p, "p2": p2, "p3": p3},
                                 separators=(",", ":")))
        ack: Dict[str, Any] = {"id": cid, "type": typ, "status": "NO_ACK", "reason": ""}
        others: List[str] = list(before)
        for raw in dev.poll_lines():
            try:
                rec = json.loads(raw)
            except ValueError:
                others.append(raw)
                continue
            if rec.get("t") == "ack" and rec.get("id") == cid:
                ack.update(status=rec.get("status"), reason=rec.get("reason"))
            else:
                others.append(raw)
        dev.out = others + dev.out
        return ack

    return send


def apply_stage(sim: Any, dev: Any, stage: Dict[str, Any], *, send: Optional[Sender] = None) -> List[Dict[str, Any]]:
    """Apply one scenario stage. Environment inputs (load, ambient, supply, noise) are set on the plant; the command goes through the device
    protocol via `send` (default: default_sender(dev)). Returns the ack records of the commands sent (empty when the stage has no command).
    A REJECTED ack is returned with its reason, never raised."""
    if "supply_v" in stage:
        sim.set_supply_voltage(float(stage["supply_v"]))
    if "ambient_c" in stage:
        sim.set_ambient(float(stage["ambient_c"]))
    if "load_torque_nm" in stage:
        sim.set_load_torque(float(stage["load_torque_nm"]))
    if "noise_scale" in stage:
        sim.set_noise_scale(float(stage["noise_scale"]))
    cmd = stage.get("command")
    if cmd is None:
        return []
    send = send or default_sender(dev)
    if cmd == "STOP":
        ack = send("STOP", 0.0, 0.0, 0.0)
    elif cmd == "SET_SPEED":
        ack = send("SET_SPEED", float(stage["rpm"]), 0.0, 0.0)
    elif cmd in ("START", "SET_PWM"):
        ack = send(cmd, float(stage["duty_pct"]), 0.0, 0.0)
    elif cmd == "SET_RAMP":
        up = float(stage["ramp_up"])
        ack = send("SET_RAMP", up, float(stage.get("ramp_down", up)), 0.0)
    else:
        raise ScenarioError([f"stage.command: unknown command {cmd!r}"])
    ack = dict(ack)
    ack.setdefault("type", cmd)
    ack["at_s"] = stage.get("at_s")
    return [ack]


class Timeline:
    """The single scheduler of a scenario. `install` once at load; `apply_due` immediately BEFORE each 1 s window is stepped."""

    def __init__(self, scenario: Dict[str, Any]):
        self.scenario = validate_scenario(scenario)
        self._stages: List[Dict[str, Any]] = list(self.scenario["stages"])
        self._next = 0
        self.warnings: List[str] = []
        self.acks: List[Dict[str, Any]] = []

    @property
    def duration_s(self) -> int:
        return self.scenario["duration_s"]

    def install(self, sim: Any, dev: Any, *, send: Optional[Sender] = None) -> None:
        """Apply `initial`, add every FaultSpec (with its absolute start time) to the sim's schedule once, and add the `comms` link faults.
        Stage cursor resets to the first stage."""
        sc = self.scenario
        ini = sc["initial"]
        sim.set_supply_voltage(ini["supply_v"])
        sim.set_ambient(ini["ambient_c"])
        sim.set_load_torque(ini["load_torque_nm"])
        sim.set_noise_scale(ini["noise_scale"])
        sim.set_ramp(ini["ramp_pct_per_s"], ini["ramp_pct_per_s"])
        set_mount = getattr(sim, "set_mount", None)
        if callable(set_mount):
            set_mount(ini["mount"])
        elif ini["mount"] != INITIAL_DEFAULTS["mount"]:
            self.warnings.append(f"engine has no set_mount(): mount {ini['mount']!r} not applied")
        for f in sc["faults"] + _link_faults_from_comms(sc["comms"]):
            sim.add_fault(_fault_spec(f))
        self._next = 0

    def apply_due(self, sim: Any, dev: Any, *, send: Optional[Sender] = None) -> List[Dict[str, Any]]:
        """Apply, in order, every not-yet-applied stage with at_s <= sim.t. Returns the applied stages (each stage dict gains an `acks` list)."""
        applied: List[Dict[str, Any]] = []
        t = float(sim.t)
        while self._next < len(self._stages) and self._stages[self._next]["at_s"] <= t + 1e-9:
            st = self._stages[self._next]
            self._next += 1
            acks = apply_stage(sim, dev, st, send=send)
            self.acks.extend(acks)
            applied.append({**st, "acks": acks})
        return applied

    def done(self, sim: Any) -> bool:
        return float(sim.t) >= self.duration_s - 1e-9


# --------------------------------------------------------------------------------------------- rows
FEATURE_COLUMNS = ("t", "rpm", "setpoint", "driven", "duty", "voltage", "current", "power", "housing", "ambient", "vib_rms", "v1x", "v2x", "v3x", "vhf",
                   "valid", "vib_crest", "vib_dom_freq", "sound_dbfs", "sound_valid")
LABEL_COLUMNS = ("t", "step", "true_rpm", "fault_active", "n_active_faults", "fault_kinds", "hypothesis", "fault_level_max", "active_faults")
SENSOR_OF_COLUMN = {"rpm": "hall", "setpoint": "host", "driven": "host", "duty": "firmware", "voltage": "ina219", "current": "ina219", "power": "ina219",
                    "housing": "ds18b20", "ambient": "ds18b20", "vib_rms": "adxl345", "v1x": "adxl345", "v2x": "adxl345", "v3x": "adxl345",
                    "vhf": "adxl345", "vib_crest": "adxl345", "vib_dom_freq": "adxl345", "sound_dbfs": "inmp441", "sound_valid": "inmp441",
                    "valid": "host", "t": "host"}
_BOOL_COLUMNS = ("driven", "valid", "sound_valid")


def _clean(x: Any, nd: int = 6) -> Any:
    if isinstance(x, bool) or x is None:
        return x
    if isinstance(x, int):
        return x
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    return round(f, nd) if math.isfinite(f) else None


def window_row(w: Any) -> Dict[str, Any]:
    """Feature row of a Window (features only: no fault, hypothesis, severity or load, nothing derived from ground truth)."""
    row: Dict[str, Any] = {}
    for c in FEATURE_COLUMNS:
        val = getattr(w, c, None)
        row[c] = bool(val) if c in _BOOL_COLUMNS and val is not None else _clean(val)
    return row


def _gt_hypothesis(gt: Dict[str, Any], faults: List[Dict[str, Any]]) -> str:
    for key in ("hypothesis", "dominant_hypothesis", "label"):
        val = gt.get(key)
        if val:
            return str(getattr(val, "value", val))
    best, lvl = "", 0.0
    for f in faults:
        hyp = f.get("hypothesis") or kind_hypothesis(str(f.get("kind")))
        if hyp and float(f.get("level", 0.0) or 0.0) > lvl:
            best, lvl = str(getattr(hyp, "value", hyp)), float(f.get("level", 0.0))
    return best


def ground_truth_row(gt: Dict[str, Any], t: float, step: int) -> Dict[str, Any]:
    """Flatten MotorSim.ground_truth() into a fixed-column label row (stored apart from the feature rows)."""
    faults = []
    for f in gt.get("active_faults") or []:
        f = dict(f) if isinstance(f, dict) else dataclasses.asdict(f)
        if f.get("hypothesis") is not None:
            f["hypothesis"] = str(getattr(f["hypothesis"], "value", f["hypothesis"]))
        faults.append({k: (_clean(v) if isinstance(v, float) else v) for k, v in f.items()})
    true_rpm = gt.get("true_rpm", gt.get("rpm"))
    return {"t": _clean(gt.get("t", t)), "step": step, "true_rpm": _clean(true_rpm), "fault_active": bool(faults),
            "n_active_faults": len(faults), "fault_kinds": ";".join(str(f.get("kind")) for f in faults),
            "hypothesis": _gt_hypothesis(gt, faults),
            "fault_level_max": _clean(max((float(f.get("level", 0.0) or 0.0) for f in faults), default=0.0)),
            "active_faults": json.dumps(faults, sort_keys=True, separators=(",", ":"))}


# --------------------------------------------------------------------------------------------- runner
def run_scenario(d: Dict[str, Any], *, cancel: Optional[threading.Event] = None, progress: Optional[Callable[[float, str], None]] = None,
                 keep_samples: bool = False, sink: Optional[Callable[[Optional[Dict[str, Any]], Optional[Dict[str, Any]]], None]] = None,
                 params: Optional[Dict[str, float]] = None,
                 step_hook: Optional[Callable[[Any, Any, int], None]] = None) -> Dict[str, Any]:
    """Run a scenario headless (as fast as the engine allows) on bench_12v, driven by the shared Timeline.

    Returns {"windows": [feature rows], "ground_truth": [label rows], ...}; feature and label rows are separate lists and never merged.
    `sink(window_row_or_None, gt_row)` is called per virtual second and, when given, rows are NOT accumulated (bounded memory for long runs);
    window_row is None for a second in which no window was delivered (link faults).
    `cancel` is checked every window; a cancelled run returns what it has with `cancelled: True`.
    `keep_samples` collects sim.samples() per step (large; off by default). Stage acks (rejections included) are in `commands`.
    `step_hook(sim, window, step)` (optional, additive) is called once per virtual second AFTER the step, whether or not a window was delivered, with the
    window the engine generated for that second; it is how the dataset generator computes features that need the raw sensor streams (sim.samples()).
    """
    sim, dev, tl = build_run(d, params=params)
    sc = tl.scenario
    n_steps = tl.duration_s
    windows: List[Dict[str, Any]] = []
    gts: List[Dict[str, Any]] = []
    samples: List[Dict[str, Any]] = []
    h = hashlib.sha256()
    delivered = steps = 0
    cancelled = False
    t0 = time.perf_counter()
    report_every = max(1, n_steps // 100)
    while not tl.done(sim):
        if cancel is not None and cancel.is_set():
            cancelled = True
            break
        tl.apply_due(sim, dev)
        new = dev.advance(1)
        steps += 1
        if len(dev.windows) > 2:
            del dev.windows[:-1]                                   # bounded retention: the device only needs the latest window
        gt = sim.ground_truth()
        grow = ground_truth_row(gt, float(sim.t), steps)
        if step_hook is not None:
            step_hook(sim, dev.windows[-1], steps)
        if keep_samples:
            samples.append({"step": steps, "samples": sim.samples()})
        if not new:
            if sink is not None:
                sink(None, grow)
            else:
                gts.append(grow)
        else:
            for i, w in enumerate(new):
                row = window_row(w)
                h.update(json.dumps(row, sort_keys=True, separators=(",", ":")).encode("utf-8"))
                delivered += 1
                if sink is not None:
                    sink(row, grow if i == 0 else None)           # one label row per virtual second
                else:
                    windows.append(row)
            if sink is None:
                gts.append(grow)
        if progress is not None and steps % report_every == 0:
            progress(steps / n_steps, f"t={steps}/{n_steps} s")
    wall = time.perf_counter() - t0
    return {
        "schema": RUN_SCHEMA, "provenance": PROVENANCE, "origin": "simulation",
        "scenario_id": sc["id"], "scenario_hash": scenario_hash(sc), "seed": sc["seed"], "duration_s": n_steps, "virtual_s": steps,
        "cancelled": cancelled, "engine": _engine_meta(sim), "warnings": list(tl.warnings),
        "windows": windows, "ground_truth": gts, "commands": list(tl.acks), "samples": samples if keep_samples else None,
        "n_windows_expected": steps, "n_windows_delivered": delivered, "window_hash": h.hexdigest(),
        "timing": {"wall_s": round(wall, 4), "virtual_s": steps, "acceleration": round(steps / wall, 1) if wall > 0 else None},
    }


# --------------------------------------------------------------------------------------------- parameter sweep
SWEEP_METRICS = ("rpm", "current", "power", "temperature", "efficiency")
_PATH_TOKEN = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)|\[(\d+)\]")


def _set_path(root: Dict[str, Any], path: str, value: Any) -> None:
    toks = [(m.group(1), m.group(2)) for m in _PATH_TOKEN.finditer(path)]
    if not toks:
        raise ScenarioError([f"parameter: cannot parse {path!r}"])
    cur: Any = root
    for i, (name, idx) in enumerate(toks):
        last = i == len(toks) - 1
        if name is not None:
            if not isinstance(cur, dict):
                raise ScenarioError([f"parameter {path!r}: {name!r} is not inside an object"])
            if last:
                cur[name] = value
                return
            cur = cur.setdefault(name, {})
        else:
            j = int(idx)
            if not isinstance(cur, list) or j >= len(cur):
                raise ScenarioError([f"parameter {path!r}: index [{j}] out of range"])
            if last:
                cur[j] = value
                return
            cur = cur[j]


def _steady_metrics(rows: List[Dict[str, Any]], ra_ohm: float, tail: float = 0.3) -> Dict[str, Optional[float]]:
    """Means over the last `tail` fraction of the windows that carry a valid driven reading. efficiency is an ESTIMATE:
    1 - (I_bus/D)^2 * Ra / P_in, the copper loss only, using the engine's Ra (friction, core and supply-path losses are not subtracted)."""
    n = len(rows)
    seg = [r for r in rows[int(n * (1 - tail)):] if r.get("valid") is not False and r.get("driven")]

    def mean(key: str) -> Optional[float]:
        v = [r[key] for r in seg if r.get(key) is not None]
        return float(np.mean(v)) if v else None

    eff = []
    for r in seg:
        d, cur, pw = (r.get("duty") or 0.0) / 100.0, r.get("current"), r.get("power")
        if d > 0.02 and cur is not None and pw is not None and pw > 1e-3:
            eff.append(1.0 - ((cur / d) ** 2) * ra_ohm / pw)
    return {"rpm": mean("rpm"), "current": mean("current"), "power": mean("power"), "temperature": mean("housing"),
            "efficiency": float(np.clip(np.mean(eff), 0.0, 1.0)) if eff else None, "n_windows": len(seg)}


def run_sweep(spec: Dict[str, Any], *, cancel: Optional[threading.Event] = None, progress: Optional[Callable[[float, str], None]] = None) -> Dict[str, Any]:
    """Parameter sweep over one scenario field or engine parameter.

    spec = {"base": <scenario dict or template name>, "parameter": "initial.load_torque_nm" | "stages[0].rpm" | "faults[0].severity" | "seed" |
            "params.ra_ohm" (a SimParams field), "values": [...], "seeds": [optional list], "metrics": [optional subset of SWEEP_METRICS],
            "duration_s": optional override}
    Returns per value, per metric: mean and std over seeds of the steady-state (last 30 % of the run) means.
    """
    if not isinstance(spec, dict):
        raise ScenarioError(["sweep spec must be an object"])
    base = spec.get("base")
    base = template(base) if isinstance(base, str) else copy.deepcopy(base)
    if not isinstance(base, dict):
        raise ScenarioError(["sweep.base: scenario object or template name required"])
    parameter, values = spec.get("parameter"), spec.get("values")
    if not isinstance(parameter, str) or not isinstance(values, list) or not values or len(values) > 200:
        raise ScenarioError(["sweep: `parameter` (string) and `values` (1..200 items) are required"])
    seeds = spec.get("seeds") or [base.get("seed", 1)]
    if not isinstance(seeds, list) or not seeds or len(seeds) > 50:
        raise ScenarioError(["sweep.seeds: 1..50 integers"])
    metrics = spec.get("metrics") or list(SWEEP_METRICS)
    bad = [m for m in metrics if m not in SWEEP_METRICS]
    if bad:
        raise ScenarioError([f"sweep.metrics: unknown {bad} (known: {', '.join(SWEEP_METRICS)})"])
    if spec.get("duration_s") is not None:
        dur = spec["duration_s"]
        base["duration_s"] = dur
        if _is_num(dur):                    # a shorter run keeps only what happens inside it (validate_scenario reports anything else)
            base["stages"] = [s for s in base.get("stages", []) if not _is_num(s.get("at_s")) or s["at_s"] <= dur]
            base["faults"] = [f for f in base.get("faults", []) if not _is_num(f.get("start_s")) or f["start_s"] < dur]
    total = len(values) * len(seeds)
    results, k, cancelled = [], 0, False
    for val in values:
        per_seed = []
        for sd in seeds:
            if cancel is not None and cancel.is_set():
                cancelled = True
                break
            sc = copy.deepcopy(base)
            sc["seed"] = sd
            overrides: Dict[str, float] = {}
            if parameter.startswith("params."):
                overrides[parameter[len("params."):]] = val
            else:
                _set_path(sc, parameter, val)
            sc = validate_scenario(sc)
            run = run_scenario(sc, cancel=cancel, params=overrides)
            if run["cancelled"]:
                cancelled = True
                break
            ra = overrides.get("ra_ohm") or getattr(new_engine(0, overrides).p, "ra_ohm", 0.65)
            per_seed.append(_steady_metrics(run["windows"], float(ra)))
            k += 1
            if progress:
                progress(k / total, f"{parameter}={val} seed={sd}")
        if cancelled:
            break
        agg = {}
        for m in metrics:
            xs = [s[m] for s in per_seed if s[m] is not None]
            agg[m] = {"mean": float(np.mean(xs)) if xs else None, "std": float(np.std(xs)) if len(xs) > 1 else 0.0 if xs else None, "n": len(xs)}
        results.append({"value": val, "metrics": agg})
    return {"schema": "torqva.sim.sweep/1", "provenance": PROVENANCE, "origin": "simulation", "parameter": parameter, "values": values, "seeds": seeds,
            "metrics": metrics, "results": results, "cancelled": cancelled, "engine": engine_info(),
            "note": "efficiency is estimated from copper loss only (1 - i^2*Ra/P_in); steady state = last 30 % of each run"}
