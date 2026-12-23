"""SimulationService: owns a simulated motor + the TORQVA orchestrator for the API. SIMULATION mode only.

Every datum served from here is provenance SIMULATED; the API adds that tag and the UI must show the banner.
"""
from __future__ import annotations

import copy
from collections import deque
from dataclasses import asdict, fields as _dc_fields, replace
import json
import logging
import os
import re
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from torqva.analysis.attestation import AttestationService
from torqva.device.serial_bridge import DeviceBridge
from torqva.analysis.evaluation import build_models
from torqva.analysis.pipeline import Orchestrator, PipelineConfig
from torqva.telemetry.recording import recorder
from torqva.models.schemas import Hypothesis, Mode, Role
from torqva.simulation.scenarios import SCENARIO_PRESETS, build_sim_params
from torqva.simulation.clock import SimClock
from torqva.simulation.sim import MotorSim, SimParams, SimPeripherals, Window
from torqva.simulation.simdevice import SimDevice
from torqva.shared.store import Store
from torqva.incident_pipeline.supervisor import SafetySupervisor, SupervisorLimits
from torqva.incident_pipeline.domain import operating_domain, speed_outside_fit
from torqva.sim_model_store import LIVE as _LIVE_FITS, RESEARCH as _RESEARCH, ModelUnavailable, prefit as _prefit
from torqva import storage_paths

DEFAULT_LIMITS = SupervisorLimits(vib_rms_stop_g=2.0, max_rpm=3000.0)
_NOT_MEASURED = frozenset({"load_torque_nm", "vib_spectrum", "provenance"})     # Window fields that are not served as measurements


def _plain(o: Any) -> Any:
    """numpy arrays and scalars to plain JSON values (the sensor sample buffers are numpy)."""
    import numpy as np
    if isinstance(o, dict):
        return {str(k): _plain(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_plain(v) for v in o]
    if isinstance(o, np.ndarray):
        return np.round(o.astype(float), 6).tolist() if o.dtype.kind == "f" else o.tolist()
    if isinstance(o, np.generic):
        return o.item()
    return o


def _engine_version() -> Optional[str]:
    from torqva.simulation import sim as _sim_module
    return getattr(_sim_module, "ENGINE_VERSION", None)

from torqva.analysis import lab as _lab


# The supervisor's mandatory-stop rules (incident_pipeline/supervisor.py) are a policy of the SIMULATED incident pipeline: the deployed firmware evaluates
# no threshold (docs/reports/simulation-engine-v2/FIRMWARE_AUDIT.md), and current and temperature keep DEFAULT_LIMITS. The 12 V bench needs its own
# voltage floor because the 24 V default (20 V) would stop every bench run. No evidence-based floor exists yet:
#   - the operator-approved window the device reports (vmin 8.5 V) is stored and reported by the firmware, never evaluated;
#   - used here it would stop every simulated start: the model's start-up sag is deeper than the recorded one (FIRMWARE_AUDIT.md section 5), and the
#     lowest driven window across the 13 templates is 6.62 V (measured 21 Dec 2026, physics-2.1.0, ramp 300 %/s);
#   - history: git HEAD used 9.0 V; Phase 1 lowered it to 6.0 V citing the voltage-compensation minimum (ClosedLoopConfig.v_comp_min_v), which is
#     NOT an undervoltage protection, so that justification is withdrawn. 6.0 V is kept only because 9.0 V or 8.5 V would stop every start of this
#     model (a model artefact, not rig behaviour). Known limit: an EXTENDED 100 % start from rest dips to 5.05 V, which stops the run if an incident is
#     open at that moment (with none open, nothing happens). OWNER DECISION, open.
# The live bench_12v detector fit is deterministic for a supply voltage and every Orchestrator deep-copies the models it is given, so one fit per supply is
# shared by every SimulationService in the process. Nothing is fitted at boot: sim_model_store.LIVE fits (or loads from its versioned on-disk cache) on the first
# Simulation need, under a per-key lock, and reports its state (not_initialised / fitting / ready / failed).


BENCH_SUPERVISOR_VOLT_MIN_V = 6.0


def _bench_supervisor_limits(lim):
    return replace(lim, volt_min_v=BENCH_SUPERVISOR_VOLT_MIN_V, volt_max_v=25.5)


class SimulationService:
    def __init__(self, store: Optional[Union[Store, str, Path]] = None, c2_variant: Optional[str] = None):
        self.c2_variant = c2_variant or os.environ.get("TORQVA_C2_VARIANT", "noise_aware")      # default: "noise_aware" (better calibrated conformal intervals under noise and shift)
        if isinstance(store, (str, Path)):
            self.store = Store(str(store))
        else:
            self.store = store or Store()
        self.attestation = AttestationService(self.store)
        self._models = None
        self.orch: Optional[Orchestrator] = None
        self.scenario: Dict[str, Any] = {}
        self.running = False
        self._n = 0
        self.bridge = DeviceBridge(expected_device_id=os.environ.get("TORQVA_EXPECTED_DEVICE_ID") or None)   # USB serial bridge: never connects by itself
        self.bridge.store = self.store
        recorder.provenance_provider = self._recording_provenance
        self.bridge.load_persisted_commands()
        from torqva.access.device_keys import KeyStore
        from torqva.safety.device_config import OperatingConfigManager
        # Persistence is decided by the composition root alone (torqva/storage_paths.py): a service built outside backend/main.py (a probe, a benchmark, a
        # test) gets throw-away files and writes nothing under backend/data.
        _app = storage_paths.app_data_dir()
        _scratch: List[Path] = []

        def _state_file(env_name: str, filename: str, scratch_ok: bool = True) -> Optional[str]:
            if os.environ.get(env_name):
                return os.environ[env_name]
            if _app is not None:
                return str(_app / filename)
            if not scratch_ok:
                return None
            if not _scratch:
                _scratch.append(storage_paths.scratch_dir("torqva-service-"))
            return str(_scratch[0] / filename)

        self.bridge.keystore = KeyStore(_state_file("TORQVA_DEVICE_KEYS_FILE", "device_keys.json"))
        self.bridge.operating_config = OperatingConfigManager(_state_file("TORQVA_DEVICE_CONFIG_FILE", "device_config.json"), auto_init=(_app is not None))
        from torqva.device.autoconnect import AutoConnector
        self.bridge.autoconnect = AutoConnector(self.bridge, os.environ.get("TORQVA_DEVICE_PORT") or None, scan=os.environ.get("TORQVA_AUTOCONNECT", "1") != "0")
        if os.environ.get("TORQVA_AUTOCONNECT", "1") != "0":
            self.bridge.autoconnect.start()                       # a TORQVA connection is attempted whenever a USB-serial board appears
        from torqva.device.network_switch import NetworkSwitcher
        from torqva.device.provisioning import JobHistory, WifiProvisioner, default_secrets_dir
        _history = JobHistory(Path(_state_file("TORQVA_PROVISIONING_HISTORY", "wifi_provisioning_history.json")))
        # The address the board dials: the same resolver the launcher uses for the HTTPS gateway (torqva/device/lan_address.py), so the two cannot differ.
        from torqva.device.lan_address import LanAddress
        from torqva.device.laptop_follow import LaptopFollower
        from torqva.device.laptop_wifi import LaptopWifi
        self.laptop_wifi = LaptopWifi(work_dir=Path(default_secrets_dir()) / "tmp")
        self.lan_address = LanAddress(default_secrets_dir(), wifi=self.laptop_wifi)
        # Keeps the gateway certificate and the mDNS name torqva-gw.local on this computer's CURRENT address, so a new DHCP lease does not strand the board (gateway_beacon.py).
        self.gateway_beacon = None
        if os.environ.get("TORQVA_DEVICE_LINK", "0") == "1" and "PYTEST_CURRENT_TEST" not in os.environ:
            from torqva.device.gateway_beacon import GatewayBeacon
            self.gateway_beacon = GatewayBeacon(self.lan_address.ip, default_secrets_dir()).start()
        self.provisioner = WifiProvisioner(self.bridge, secrets_dir=default_secrets_dir(), gateway_port=int(os.environ.get("TORQVA_GATEWAY_PORT", "8443")), history=_history,
                                           lan_ip=self.lan_address.ip, lan_info=self.lan_address.public)
        # Coordinated switching: this computer's Wi-Fi follows the board to its new network (Windows only; elsewhere the follower declines and the operator moves the computer).
        self.laptop_follower = LaptopFollower(self.laptop_wifi, default_secrets_dir(), self.provisioner.gateway_port, on_commit=self._laptop_committed,
                                              preferred_adapter=self.lan_address.adapter)
        self.network_switcher = NetworkSwitcher(self.provisioner, follower=self.laptop_follower)
        # Hardware Manager state: the registry's memory (last good evidence, change history, wiring inspections), host-side calibration and saved network names.
        # Under pytest nothing is written unless a test names a file.
        from torqva.device.calibration import CalibrationStore
        from torqva.device.hardware_watch import HardwareWatch
        from torqva.device.saved_networks import SavedNetworks
        self.hardware_watch = HardwareWatch(_state_file("TORQVA_HARDWARE_FILE", "hardware_state.json", scratch_ok=False), publish=self.bridge.hub.publish)
        self.calibration = CalibrationStore(_state_file("TORQVA_CALIBRATION_FILE", "hardware_calibration.json", scratch_ok=False))
        self.saved_networks = SavedNetworks(_state_file("TORQVA_NETWORKS_FILE", "saved_networks.json", scratch_ok=False), default_secrets_dir())
        # Shared intelligence foundation (read-only with respect to the device): incident registry, Diagnostic Workflow coordinator and Copilot.
        from torqva.intelligence.copilot import Copilot
        from torqva.intelligence.diagnostics import DiagnosticsService
        from torqva.intelligence.incidents import IncidentRegistry
        _inc_path = _state_file("TORQVA_INCIDENTS_FILE", "diagnostic_incidents.json", scratch_ok=False)
        from torqva.intelligence.references import ReferenceRegistry
        _ref_path = _state_file("TORQVA_REFERENCES_FILE", "physical_references.json", scratch_ok=False)
        self.references = ReferenceRegistry(Path(_ref_path) if _ref_path else None)          # physical healthy references (intelligence/references.py)
        self.diagnostics = DiagnosticsService(self, IncidentRegistry(Path(_inc_path) if _inc_path else None))
        self.copilot = Copilot(self.diagnostics, Path(__file__).resolve().parents[2])
        self.diagnostics.copilot_status = self.copilot.status
        self.bridge.analysis_provider = self.diagnostics.physical_layers      # device status carries the specialist engines' layer summary
        # Serialises every state change and every read of the live orchestrator (HTTP handlers run in a thread pool). The lock is taken per simulated
        # second inside step(), never for a whole multi-second step, so a STOP is never queued behind a long run.
        self.lock = threading.RLock()
        self._models_lock = threading.Lock()   # separate from `lock`: a model build (~2 s) never delays a STOP or a state read
        # Physics Engine V2 (docs/architecture/SIMULATION_ENGINE.md): the central virtual clock, the loaded scenario timeline, the ground-truth
        # channel (kept apart from every model input) and the background experiment jobs. All of it is SIMULATED and never reaches the bridge.
        self.clock = SimClock(self.step, pass_generation=True)
        self.timeline = None
        self.scenario_spec: Optional[Dict[str, Any]] = None
        self._gt: deque = deque(maxlen=3600)                 # ground-truth rows of the live run (hidden from AI), bounded
        self._samples: Optional[Dict[str, Any]] = None       # high-rate sensor samples of the most recent window only
        self._drive_log: deque = deque(maxlen=50)
        self._cmd_id = 1_000_000                            # operator-drive / stage command ids: never collide with the dispatcher's ids
        self._domain: Optional[Dict[str, Any]] = None        # validated-domain verdict of the loaded run (incident_pipeline/domain.py)
        self._jobs = None
        self._warehouse = None
        self._warehouse_dir = _state_file("TORQVA_WAREHOUSE_DIR", "warehouse", scratch_ok=False)      # None: a throw-away folder, created on first use
        _sd = _state_file("TORQVA_SIM_DATASETS_DIR", "sim_datasets", scratch_ok=False)
        self._sim_datasets_dir: Optional[Path] = Path(_sd) if _sd else None            # no data root: a temporary directory, created on first use

    @property
    def sim_datasets_dir(self) -> Path:
        """Synthetic datasets live apart from physical recordings (never backend/data/recordings)."""
        if self._sim_datasets_dir is None:
            self._sim_datasets_dir = Path(tempfile.mkdtemp(prefix="torqva-sim-datasets-"))
        return self._sim_datasets_dir

    def _laptop_committed(self, address: str) -> None:
        """A coordinated switch was committed: this computer's address on the board's new network is now the one the device-facing URLs use."""
        self.provisioner.pin_lan_ip(address)
        fw = getattr(self, "firmware", None)
        if fw is not None and re.match(r"^https://\d{1,3}(\.\d{1,3}){3}(:\d+)?$", fw.base_url or ""):        # only a base URL that was an address (not a proxy host name)
            fw.base_url = f"https://{address}:{self.provisioner.gateway_port}"

    def _recording_provenance(self, mode: str) -> Dict[str, Any]:
        """Provenance block for a new recording: the connected device (physical) or the simulator, as the shared device status reports it."""
        if str(mode).upper() == "SIMULATION":
            return {"origin": "simulator", "device_id": None, "firmware": None, "transport": None, "handshake": False}
        snap = self.bridge.snapshot()
        sess = snap.get("session") if isinstance(snap.get("session"), dict) else {}
        active = bool(sess.get("active"))
        auth = getattr(self.bridge, "_auth", None) or {}         # no public accessor exposes the device id the HMAC session was established with
        return {"origin": snap.get("origin") or "none", "device_id": snap.get("device_id"), "firmware": snap.get("firmware"),
                "transport": (snap.get("transport") or {}).get("kind"), "handshake": bool(snap.get("handshake")), "identity": snap.get("identity"),
                # Authenticated key session at recording start: the cryptographic identity evidence recordings.identity_evidence() accepts.
                "session": {"authenticated": active, "key_provisioned": bool(sess.get("key_provisioned")), "sid": sess.get("sid") if active else None,
                            "device_id": auth.get("dev") if active else None}}

    def _ensure_models(self):
        with self._models_lock:                # concurrent first requests build the models once, not once each
            if self._models is None:
                t0 = time.time()
                self._research_status = {"state": "fitting", "started_at": t0, "error": None}
                try:
                    self._models, source = _RESEARCH.get(self.c2_variant, build_models)       # this service's own copy; built only when no valid cache entry exists
                except Exception as e:         # noqa: BLE001 - reported, never replaced by another model
                    self._research_status = {"state": "failed", "error": f"{type(e).__name__}: {e}"[:300], "finished_at": time.time()}
                    raise ModelUnavailable(f"the research model set could not be built: {type(e).__name__}: {e}") from e
                self._research_status = {"state": "ready", "source": source, "elapsed_s": round(time.time() - t0, 2), "finished_at": time.time(), "c2_variant": self.c2_variant}
            return self._models

    def _models_for(self, mode: str, supply_v: Optional[float] = None):
        """The model set for a run on `mode`. compat_24v: the research models (build_models). bench_12v (Physics Engine V2): the baseline detector and
        thermal tracker are fitted on the physics engine's own healthy runs (their design: a per-operating-point healthy reference); the hypothesis,
        diagnostics and intervention models are the research set, applied in z-space and labelled as transferred (the Engineering Lab evaluation
        measures how well that transfer holds; nothing here claims it does). Raises ModelUnavailable when a model cannot be initialised: no other model is
        substituted and the caller must not start a run."""
        key = round(float(supply_v if supply_v is not None else SimParams().nominal_voltage_v), 3)
        if self._models is None:
            self._research_status = {"state": "fitting", "started_at": time.time(), "error": None}
        _prefit(self.c2_variant if self._models is None else None, (key,) if mode == "bench_12v" else ())
        det, tt, hm, dm, pred, sizes = self._ensure_models()
        if mode != "bench_12v":
            return det, tt, hm, dm, pred, {"engine": mode, "detector_fitted_on": "compat_24v", "hypotheses_fitted_on": "compat_24v"}
        # The detector is fitted on healthy SCENARIO runs at the supply the run uses (a scenario's initial supply_v; start() runs the bare engine at its
        # nominal). Phase 2 found (docs/reports/ai-intelligence-v2/ROOT_CAUSE.md) the earlier fit (bare engine at 13.4 V, one 720 s run) scoring healthy
        # 12.0 V scenario runs 16-30x over threshold, so the simulated incident pipeline opened incidents and slowed a healthy motor.
        bdet, btt, info = _LIVE_FITS.get(key)
        return bdet, btt, hm, dm, pred, {"engine": mode, "detector_fitted_on": "bench_12v", "detector_fit": info,
                                          "hypotheses_fitted_on": "compat_24v (transferred in z-space; see the Engineering Lab evaluation)"}

    def model_status(self) -> Dict[str, Any]:
        """Accurate state of the simulation models: not_initialised / fitting / ready / failed, per model, with version, supply, cache hit or fit, and the
        error. Read-only; never starts a fit. `domain` is the validated-domain verdict of the current run (None when no run is loaded)."""
        live = _LIVE_FITS.status()
        research = dict(getattr(self, "_research_status", None) or {"state": "not_initialised"})
        states = (live["state"], research["state"])
        state = "failed" if "failed" in states else ("fitting" if "fitting" in states else ("ready" if states == ("ready", "ready") else "not_initialised"))
        return {"state": state, "research_set": research, "live_detector": live, "domain": getattr(self, "_domain", None),
                "physical_mode_fits_models": False}

    def warm_models(self) -> Dict[str, Any]:
        """An explicit warm request (the operator opened the Simulation workspace): build the research set and fit or load the live detectors in the
        background so the first start does not wait. Idempotent; a second request while one runs starts nothing. Touches no device."""
        def _fit_all() -> None:
            from torqva.simulation.experiments import INITIAL_DEFAULTS
            supplies = (INITIAL_DEFAULTS["supply_v"], SimParams().nominal_voltage_v)          # scenario runs, then start(): the bare engine's nominal supply
            self._research_status = {"state": "fitting", "started_at": time.time(), "error": None} if self._models is None else self._research_status
            _prefit(self.c2_variant if self._models is None else None, supplies[:1])          # what the first scenario needs comes first
            _prefit(None, supplies[1:])
            try:
                self._ensure_models()
            except ModelUnavailable:
                return
            for sv in supplies:
                try:
                    _LIVE_FITS.get(round(float(sv), 3))
                except ModelUnavailable:
                    return
        with self._models_lock:
            t = getattr(self, "_warm_thread", None)
            started = t is None or not t.is_alive()
            if started:
                self._warm_thread = threading.Thread(target=_fit_all, name="torqva-model-warm", daemon=True)
                self._warm_thread.start()
        return {"started": started, **self.model_status()}

    # ---------------- lifecycle ----------------
    def start(self, fault: Optional[str], severity: float, clears_below_rpm: Optional[float], seed: int,
              setpoint_rpm: float, inject_after_s: int, hardware_like_approval: bool = False,
              ambient_c: Optional[float] = None, load_torque_nm: float = 0.0,
              cooling_factor: Optional[float] = None, noise_scale: float = 1.0,
              params_override: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        mode = str((params_override or {}).get("bus_voltage_mode") or SimParams().bus_voltage_mode)
        det, tt, hm, dm, pred, model_info = self._models_for(mode)
        with self.lock:
            # the clock's Reset replays exactly this start: set under the lock, so two overlapping starts cannot leave one running and the other remembered
            self._start_args = ((fault, severity, clears_below_rpm, seed, setpoint_rpm, inject_after_s, hardware_like_approval),
                                {"ambient_c": ambient_c, "load_torque_nm": load_torque_nm, "cooling_factor": cooling_factor, "noise_scale": noise_scale,
                                 "params_override": copy.deepcopy(params_override)})
            sc = self._start_locked(
                det, tt, hm, dm, pred, fault, severity, clears_below_rpm, seed, setpoint_rpm,
                inject_after_s, hardware_like_approval, ambient_c=ambient_c, load_torque_nm=load_torque_nm,
                cooling_factor=cooling_factor, noise_scale=noise_scale, params_override=params_override,
            )
            self._model_info = model_info
            self.timeline, self.scenario_spec = None, None
            self._reset_run_channels()
            self.clock.attach()
            return sc

    def _reset_run_channels(self) -> None:
        self._gt.clear()
        self._samples = None
        self._drive_log.clear()

    # ---------------- Physics Engine V2: scenarios, clock, operator drive, faults, ground truth ----------------
    def load_scenario(self, spec: Dict[str, Any], hardware_like_approval: bool = False) -> Dict[str, Any]:
        """Load a validated scenario (torqva.sim.scenario/1) into the live run. Virtual time restarts at 0 with the clock paused; stages and fault
        onsets are applied at their exact virtual times by the same Timeline the headless runner uses."""
        from torqva.simulation.experiments import Timeline, build_sim, validate_scenario
        sc = validate_scenario(spec)
        det, tt, hm, dm, pred, model_info = self._models_for(sc.get("engine", "bench_12v"), supply_v=(sc.get("initial") or {}).get("supply_v"))
        self._start_args = None
        with self.lock:
            self._n += 1
            sim, dev = build_sim(sc, heartbeat_timeout_s=2.0)      # the live run has a host link, so the device watchdog is armed
            lim = DEFAULT_LIMITS
            if sim.p.bus_voltage_mode == "bench_12v":
                lim = _bench_supervisor_limits(lim)
            if hardware_like_approval:
                lim = replace(lim, auto_approve_in_simulation=False)
            ini = sc.get("initial") or {}
            dom = operating_domain(engine=sim.p.bus_voltage_mode, load_torque_nm=ini.get("load_torque_nm", 0.0), noise_scale=ini.get("noise_scale", 1.0),
                                   supply_v=ini.get("supply_v"), fit_supply_v=ini.get("supply_v"), stages=sc.get("stages") or ())
            self._domain = dom
            lim = replace(lim, domain_validated=dom["validated"])
            self.orch = Orchestrator(dev, copy.deepcopy(det), copy.deepcopy(tt), copy.deepcopy(hm), dm, copy.deepcopy(pred),
                                     SafetySupervisor(lim), self.store, PipelineConfig(), mode=Mode.SIMULATION, role=Role.OPERATOR,
                                     session=f"S{self._n}")
            self.timeline = Timeline(sc)
            self.timeline.install(sim, dev, send=self._send_sim_command)
            self.scenario_spec = sc
            self._model_info = model_info
            self.scenario = {"scenario_id": sc.get("id"), "name": sc.get("name"), "template": sc.get("template"), "seed": sc.get("seed"),
                             "duration_s": sc.get("duration_s"), "bus_voltage_mode": sim.p.bus_voltage_mode, "fault": None, "severity": 0.0,
                             "clears_below_rpm": None, "inject_after_s": 0, "human_approval_required": hardware_like_approval,
                             "ambient_c": sim.ambient_c, "load_torque_nm": sim.load_torque_nm, "cooling_factor": sim.cooling_factor,
                             "noise_scale": sim.noise_scale, "setpoint_rpm": sim.setpoint}
            self._injected = True
            self.running = True
            self._reset_run_channels()
            self.clock.attach()
            recorder.notify_drive_command("SIMULATION", "SCENARIO", {"scenario": sc.get("id")}, config=self.scenario)
            return {"scenario": sc, "state": self._state_locked()}

    def _send_sim_command(self, fw_type: str, p: float = 0.0, p2: float = 0.0, p3: float = 0.0) -> Dict[str, Any]:
        """Send one line to the SIMULATED device through its firmware-mirroring validator and return its final ack. The sequence number comes from
        the orchestrator dispatcher's counter (the device rejects any seq at or below the last accepted one); acks of other commands are kept."""
        with self.lock:
            if self.orch is None:
                raise RuntimeError("no simulation running")
            dev = self.orch.dev
            seq = self.orch.disp.reserve_seq(getattr(dev, "last_seq", 0))
            self._cmd_id += 1
            cid = self._cmd_id
            dev.send_line(json.dumps({"id": cid, "type": fw_type, "p": float(p), "p2": float(p2), "p3": float(p3), "ttl": 5000, "age": 0,
                                      "seq": seq, "k": dev.key}, separators=(",", ":")))
            mine, others = [], []
            for line in dev.poll_lines():
                try:
                    m = json.loads(line)
                except ValueError:
                    m = None
                if isinstance(m, dict) and m.get("t") == "ack" and m.get("id") == cid:
                    mine.append(m)
                else:
                    others.append(line)                       # another command's ack or telemetry: left for the orchestrator's next step
            dev.out = others + dev.out
            if not mine:
                return {"id": cid, "type": fw_type, "status": "NO_ACK", "reason": "no acknowledgement from the simulated device (link fault active?)"}
            final = dict(mine[-1])
            final["type"] = fw_type
            final["history"] = [m.get("status") for m in mine]
            return final

    DRIVE_COMMANDS = ("START", "SET_PWM", "SET_SPEED", "SET_RAMP", "SET_OPMODE", "STOP")

    def drive(self, command: str, params: Dict[str, Any], user: str = "operator") -> Dict[str, Any]:
        """Operator drive of the SIMULATED motor (the simulation counterpart of direct manual control). Backend validation is the same numeric
        validation the physical path uses; the simulated device then applies the firmware's own rules. Never reaches the bridge."""
        from torqva.control.commands import validate_motion_parameters
        cmd = str(command).upper()
        if cmd not in self.DRIVE_COMMANDS:
            raise ValueError(f"unknown command '{command}'")
        err = None if cmd == "STOP" else validate_motion_parameters(cmd, params)
        if err:
            raise ValueError(err)
        p = p2 = 0.0
        if cmd in ("START", "SET_PWM"):
            p = float(params["duty_pct"])
        elif cmd == "SET_SPEED":
            p = float(params["rpm"])
        elif cmd == "SET_RAMP":
            p, p2 = float(params["ramp_up"]), float(params["ramp_down"])
        elif cmd == "SET_OPMODE":
            p = 1.0 if params.get("mode") == "EXTENDED" else 0.0
        with self.lock:
            ack = self._send_sim_command(cmd, p, p2)
            sim = self.orch.dev.sim
            if ack.get("status") in ("ACCEPTED", "COMPLETED"):
                self.scenario["setpoint_rpm"] = sim.setpoint
                if sim.p.bus_voltage_mode == "bench_12v" and speed_outside_fit(sim.setpoint) and (self._domain is None or self._domain.get("validated")):       # an operator drive left the fitted speed range
                    self._domain = operating_domain(engine=sim.p.bus_voltage_mode, setpoint_rpm=sim.setpoint)
                    self.orch.sup.set_domain(False)
            rec = {"t": self.orch.now, "command": cmd, "params": dict(params), "user": user, "status": ack.get("status"), "reason": ack.get("reason"),
                   "provenance": "SIMULATED"}
            self._drive_log.append(rec)
            recorder.notify_drive_command("SIMULATION", cmd, dict(params), config=self.scenario)
            return {"ack": ack, "record": rec, "drive": self._drive_state(sim)}

    @staticmethod
    def _drive_state(sim) -> Optional[Dict[str, Any]]:
        fn = getattr(sim, "drive_state", None)
        return fn() if callable(fn) else None

    def add_fault(self, spec: Dict[str, Any]) -> Dict[str, Any]:
        from torqva.simulation.faults import FaultSpec
        with self.lock:
            if self.orch is None:
                raise RuntimeError("no simulation running")
            sim = self.orch.dev.sim
            if sim.p.bus_voltage_mode != "bench_12v":
                raise ValueError("scheduled faults need the physics engine (bench_12v); the research baseline uses the single-fault controls")
            fs = FaultSpec.from_dict(spec) if hasattr(FaultSpec, "from_dict") else FaultSpec(**spec)
            fid = sim.add_fault(fs)
            if recorder.is_active():
                recorder.record_event("SIMULATION_FAULT", "INFO", f"SIMULATED fault scheduled: {fs.kind} severity={fs.severity} start={fs.start_s}")
            return {"id": fid, "faults": self._faults_locked()}

    def remove_fault(self, fid: str) -> Dict[str, Any]:
        with self.lock:
            if self.orch is None:
                raise RuntimeError("no simulation running")
            sim = self.orch.dev.sim
            if not hasattr(sim, "remove_fault"):
                raise ValueError("scheduled faults need the physics engine (bench_12v)")
            ok = sim.remove_fault(fid)
            if ok is False:
                raise KeyError(fid)
            return {"removed": fid, "faults": self._faults_locked()}

    def faults(self) -> List[Dict[str, Any]]:
        with self.lock:
            return self._faults_locked()

    def _faults_locked(self) -> List[Dict[str, Any]]:
        if self.orch is None:
            return []
        sim = self.orch.dev.sim
        sched = getattr(sim, "faults", None)
        if sched is None or sim.p.bus_voltage_mode != "bench_12v":
            return []
        out = []
        for d in sched.to_list():
            d = dict(d)
            spec = next((s for s in getattr(sched, "specs", []) if getattr(s, "id", None) == d.get("id")), None)
            if spec is not None:
                d["level"] = spec.level(sim.t)
            out.append(d)
        return out

    def ground_truth(self, last: int = 1) -> List[Dict[str, Any]]:
        with self.lock:
            return list(self._gt)[-max(1, min(int(last), len(self._gt) or 1)):]

    def samples(self, sensor: Optional[str] = None) -> Dict[str, Any]:
        with self.lock:
            s = self._samples or {}
            return _plain({sensor: s.get(sensor)} if sensor else dict(s))

    def clock_command(self, action: str, rate: Optional[float] = None, steps: int = 1) -> Dict[str, Any]:
        a = str(action).lower()
        if a == "run":
            if self.orch is None:
                raise RuntimeError("no simulation running")
            self.clock.run(rate)
        elif a == "pause":
            self.clock.pause()
        elif a == "rate":
            self.clock.set_rate(float(rate if rate is not None else 1.0))
        elif a == "step":
            if self.orch is None:
                raise RuntimeError("no simulation running")
            self.clock.pause()
            self.clock.step(max(1, min(int(steps), 600)))
        elif a == "reset":
            self.clock.pause()
            if self.scenario_spec is not None:
                self.load_scenario(self.scenario_spec, bool(self.scenario.get("human_approval_required")))
            elif getattr(self, "_start_args", None):
                a, kw = self._start_args
                self.start(*a, **kw)
            else:
                raise RuntimeError("no simulation to reset")
        else:
            raise ValueError("action must be run, pause, rate, step or reset")
        return self.clock_status()

    def engine_info(self) -> Dict[str, Any]:
        """What the Physics Engine V2 is: equations, every parameter with its provenance label, the fault and sensor catalogues and the templates."""
        from torqva.simulation import faults as _faults, sensors as _sensors, sim as _sim_module
        from torqva.simulation.experiments import TEMPLATES
        assumptions = SimParams.assumptions()
        params = [{"name": k, **v} for k, v in (assumptions.get("parameters") or {}).items()]
        faults = [{"kind": k, **{kk: (vv.value if hasattr(vv, "value") else vv) for kk, vv in v.items()}} for k, v in _faults.FAULT_KINDS.items()]
        sensor_text = {"hall": "A3144 Hall: pulse times from shaft-angle crossings, firmware-style RPM, jitter, missed pulses",
                       "ina219": "INA219: bus voltage and current at its conversion interval, LSB quantisation, noise, invalid readings",
                       "adxl345": "ADXL345: 800 Hz 3-axis samples (gravity, orders, bearing impulses, noise), 4 mg/LSB, clipping, dropout",
                       "ds18b20": "DS18B20: first-order lag, 750 ms conversion, 0.0625 degC resolution, missing readings",
                       "inmp441": "INMP441: synthetic audio summarised as uncalibrated dBFS features (never dB SPL)"}
        return {
            "version": getattr(_sim_module, "ENGINE_VERSION", None),
            "modes": {"bench_12v": "Physics engine (12 V bench): DC-motor ODEs, fixed-step exact discretisation, sampled virtual sensors",
                      "compat_24v": "Research baseline (24 V kinematic): the original model the C1-C6 studies were run on; frozen"},
            "equations": [
                {"name": "electrical", "text": "L di/dt = D*V_bus - R_a(T)*i - K_e*w"},
                {"name": "supply", "text": "V_bus = V_s - R_path*I_bus,  I_bus = D*i"},
                {"name": "mechanical", "text": "J dw/dt = K_t*i - B*w - T_c*sgn(w) - T_load  (static friction holds the shaft while K_t*i <= T_c + T_load)"},
                {"name": "thermal", "text": "C_th dT/dt = P_loss - (T - T_amb)/R_th"},
                {"name": "integration", "text": "exact zero-order-hold discretisation of (i, w) over each 10 ms control period; exact exponential thermal update"},
            ],
            "parameters": params,
            "assumptions": assumptions,
            "fault_catalogue": faults,
            "sensor_catalogue": [{"name": n, "description": sensor_text.get(n, "")} for n in _faults.SENSOR_NAMES]
                                + [{"name": "rc522", "description": "RC522: simulated RFID taps in the existing event format"}],
            "mounts": list(_sensors.MOUNTS),
            "templates": [{"id": k, "name": v.get("name"), "description": v.get("description")} for k, v in TEMPLATES.items()],
            "calibrated_to_physical_rig": False,
            "caveat": "Simulation model. Fitted parameters come from a few recorded operating points; assumed ones have no source. Not a calibration.",
        }

    # ---------------- scenario library (templates are read-only; saved scenarios live in the Store as SIMULATED) ----------------
    def scenarios(self) -> Dict[str, Any]:
        from torqva.simulation.experiments import TEMPLATES
        saved = [d for d in self.store.list("sim_scenario") if not d.get("deleted")]
        for d in saved:
            d.pop("_provenance", None)
        return {"templates": [dict(t, kind="template") for t in TEMPLATES.values()], "saved": [dict(d, kind="saved") for d in saved],
                "provenance": "SIMULATED"}

    def scenario_get(self, sid: str) -> Optional[Dict[str, Any]]:
        from torqva.simulation.experiments import TEMPLATES
        name = sid[4:] if isinstance(sid, str) and sid.startswith("tpl_") else sid     # the library lists a template as id "tpl_<name>"
        if name in TEMPLATES:
            return copy.deepcopy(TEMPLATES[name])
        d = self.store.get("sim_scenario", sid)
        if d is None or d.get("deleted"):
            return None
        d.pop("_provenance", None)
        return d

    def scenario_save(self, spec: Dict[str, Any], user: str) -> Dict[str, Any]:
        from torqva.simulation.experiments import TEMPLATES, validate_scenario
        sc = validate_scenario(spec)
        sid = str(sc.get("id") or "")
        if not sid or sid in TEMPLATES or self.store.get("sim_scenario", sid) is None and not re.fullmatch(r"SC-\d{4,}", sid):
            sid = self._next_scenario_id()                  # a template id, or a foreign id, becomes a new saved scenario
        sc["id"] = sid
        self.store.put("sim_scenario", sid, sc, "SIMULATED")
        return sc

    def _next_scenario_id(self) -> str:
        n = len(self.store.list("sim_scenario")) + 1
        while self.store.get("sim_scenario", f"SC-{n:04d}") is not None:
            n += 1
        return f"SC-{n:04d}"

    def scenario_duplicate(self, sid: str, user: str) -> Dict[str, Any]:
        src = self.scenario_get(sid)
        if src is None:
            raise KeyError(sid)
        src = copy.deepcopy(src)
        src["id"] = None
        src["template"] = src.get("template") or (sid if src.get("kind") == "template" else None)
        src["name"] = f"{src.get('name', sid)} (copy)"
        return self.scenario_save(src, user)

    def scenario_delete(self, sid: str, user: str) -> None:
        from torqva.simulation.experiments import TEMPLATES
        if sid in TEMPLATES:
            raise ValueError("templates cannot be deleted")
        d = self.store.get("sim_scenario", sid)
        if d is None or d.get("deleted"):
            raise KeyError(sid)
        self.store.put("sim_scenario", sid, {"id": sid, "deleted": True, "deleted_by": user}, "SIMULATED")

    # ---------------- background experiments (sweeps, datasets, evaluation): never the live run, never the bridge ----------------
    @property
    def jobs(self):
        if self._jobs is None:
            from torqva.simulation.jobs import JobManager
            self._jobs = JobManager()
        return self._jobs

    @property
    def warehouse(self):
        """The data platform (torqva/warehouse). Creating the object reads and writes nothing; its folder appears with the first job."""
        if self._warehouse is None:
            from torqva import storage_paths
            from torqva.warehouse.platform import Warehouse
            root = Path(self._warehouse_dir) if self._warehouse_dir else storage_paths.scratch_dir("torqva-warehouse-") / "warehouse"

            def evaluations() -> Optional[Path]:
                env = os.environ.get("TORQVA_BENCHMARK_FILE")
                return Path(env) if env else storage_paths.default_store("benchmark_runs.json")
            self._warehouse = Warehouse(root, recordings=recorder.all_dirs, sim_datasets=lambda: self._sim_datasets_dir, evaluations=evaluations,
                                        active=lambda: recorder.active_dir if recorder.is_active() else None)
        return self._warehouse

    def close_warehouse(self) -> None:
        """On shutdown: stop the live feed and close the catalogue. A run in progress ends at its next step; what it had committed stays."""
        try:
            if self._jobs is not None:
                self._jobs.shutdown()
            if self._warehouse is not None:
                self._warehouse.close()
        except Exception as e:                                            # shutdown must never raise
            logging.getLogger(__name__).warning("warehouse shutdown: %s", e)

    def submit_warehouse_job(self, kind: str, spec: Dict[str, Any], user: str) -> str:
        wh = self.warehouse
        if kind == "warehouse_dataset":
            from torqva.warehouse.datasets import normalise
            normalise(spec)                                           # a wrong specification is refused now, not failed later inside the job
            fn = lambda cancel, progress: wh.export(spec, user=user, cancel=cancel, progress=progress)
        else:
            def fn(cancel, progress):
                r = wh.update(only=spec.get("sources"), reprocess=spec["action"] == "reprocess", user=user, cancel=cancel, progress=progress)
                if r["status"] == "FAILED":
                    raise RuntimeError(r["error"] or "the run failed")
                return r
        return self.jobs.submit(kind, fn, spec)

    def submit_job(self, kind: str, spec: Dict[str, Any], user: str) -> Dict[str, Any]:
        from torqva.simulation import experiments as _exp
        k = str(kind).lower()
        if k == "sweep":
            if isinstance(spec, dict) and isinstance(spec.get("base"), str):     # a template id or a saved scenario id (SC-nnnn) from the library
                base = self.scenario_get(spec["base"])
                if base is None:
                    raise KeyError(f"no scenario {spec['base']!r}")
                spec = {**spec, "base": base}
            job_fn = lambda cancel, progress: _exp.run_sweep(spec, cancel=cancel, progress=progress)
        elif k == "dataset":
            from torqva.simulation import datasets as _ds
            ds_spec = _ds.DatasetSpec.from_dict(spec)                   # a wrong spec is refused now (422), not accepted and failed later inside the job
            out_dir = self.sim_datasets_dir
            job_fn = lambda cancel, progress: _ds.generate_dataset(ds_spec,
                                                                 out_dir, cancel=cancel, progress=progress, forbidden=self._recordings_dirs())
        elif k == "evaluation":
            from torqva.analysis import sim_evaluation as _ev
            out_dir = self.sim_datasets_dir
            job_fn = lambda cancel, progress: _ev.run_evaluation(spec, datasets_dir=out_dir, cancel=cancel, progress=progress,
                                                                 forbidden=self._recordings_dirs())
        else:
            raise ValueError("kind must be sweep, dataset or evaluation")
        jid = self.jobs.submit(k, job_fn, spec)
        self.store.audit("simulation_job", user, {"job": jid, "kind": k})
        return {"job_id": jid}

    @staticmethod
    def _recordings_dirs() -> List[Path]:
        """Physical (and simulated) session recordings: a synthetic dataset is never written into or over them."""
        return [Path(recorder.base_dir).resolve()]

    def clock_status(self) -> Dict[str, Any]:
        st = self.clock.status()
        with self.lock:
            st["t"] = self.orch.now if self.orch is not None else None
            st["duration_s"] = self.scenario_spec.get("duration_s") if self.scenario_spec else None
        return st

    def _start_locked(self, det, tt, hm, dm, pred, fault, severity, clears_below_rpm, seed, setpoint_rpm,
                      inject_after_s, hardware_like_approval, ambient_c: Optional[float] = None,
                      load_torque_nm: float = 0.0, cooling_factor: Optional[float] = None,
                      noise_scale: float = 1.0, params_override: Optional[Dict[str, Any]] = None):
        self._n += 1
        params = build_sim_params(params_override)
        if ambient_c is not None:
            params.ambient_c = float(ambient_c)
        if load_torque_nm:
            params.load_torque_nm = max(0.0, float(load_torque_nm))
        if cooling_factor is not None:
            params.cooling_factor = max(0.05, float(cooling_factor))
        if noise_scale != 1.0:
            params.noise_scale = max(0.0, float(noise_scale))
        sim = MotorSim(seed, params=params)
        dev = SimDevice(sim)                                # the bench device evaluates no threshold, as the deployed firmware
        lim = DEFAULT_LIMITS
        if params.bus_voltage_mode == "bench_12v":
            lim = _bench_supervisor_limits(lim)
        if hardware_like_approval:
            lim = replace(lim, auto_approve_in_simulation=False)    # exercise the human-approval path in the UI
        dom = operating_domain(engine=params.bus_voltage_mode, load_torque_nm=load_torque_nm, noise_scale=noise_scale, cooling_factor=cooling_factor,
                               params_override={k: v for k, v in (params_override or {}).items() if k != "bus_voltage_mode"}, setpoint_rpm=setpoint_rpm)   # the engine choice itself is not a parameter change
        self._domain = dom
        lim = replace(lim, domain_validated=dom["validated"])
        self.orch = Orchestrator(dev, copy.deepcopy(det), copy.deepcopy(tt), copy.deepcopy(hm), dm, copy.deepcopy(pred),
                                 SafetySupervisor(lim), self.store, PipelineConfig(), mode=Mode.SIMULATION, role=Role.OPERATOR,
                                 session=f"S{self._n}")
        dev.send_line('{"id":9999,"type":"SET_SPEED","p":%g,"p2":0,"p3":0,"ttl":5000,"age":0,"seq":0,"k":"%s"}'
                      % (setpoint_rpm, dev.key))
        dev.poll_lines()
        self.scenario = {
            "fault": fault, "severity": severity, "clears_below_rpm": clears_below_rpm, "seed": seed,
            "setpoint_rpm": setpoint_rpm, "inject_after_s": inject_after_s,
            "human_approval_required": hardware_like_approval,
            "ambient_c": params.ambient_c, "load_torque_nm": sim.load_torque_nm,
            "cooling_factor": sim.cooling_factor, "noise_scale": sim.noise_scale,
            "bus_voltage_mode": params.bus_voltage_mode,
        }
        self._injected = False
        self.running = True
        recorder.notify_drive_command("SIMULATION", "SET_SPEED", {"target_rpm": setpoint_rpm}, config=self.scenario)
        return self.scenario

    # Every live run ends: a scenario at its duration_s (at most experiments.MAX_DURATION_S), a run without one at MAX_RUN_S. The orchestrator
    # and the simulated device keep every window of the run (their indices are used by the incident pipeline), so this cap bounds their memory.
    MAX_RUN_S = 6 * 3600

    def step(self, n: int = 1, generation: Optional[int] = None) -> int:
        """Advance `n` windows. The clock passes the run `generation` it scheduled for: checked under the same lock that start/load take to
        attach a new run, so time scheduled for an earlier run is never spent on a newly loaded one."""
        if self.orch is None:
            raise RuntimeError("no simulation")
        done = 0
        for _ in range(max(0, min(n, 600))):
            with self.lock:                                           # one simulated second at a time (see __init__)
                if self.orch is None or (generation is not None and generation != self.clock.generation):
                    break
                sim = self.orch.dev.sim
                if self.timeline is not None:
                    if self.timeline.done(sim):
                        break                                         # the scenario's duration is reached: the run stays loaded, time stops
                    self.timeline.apply_due(sim, self.orch.dev, send=self._send_sim_command)
                elif self.orch.now >= self.MAX_RUN_S:
                    break                                             # a run without a scenario stops at the same 6 h cap (bounded history)
                if not self._injected and self.scenario.get("fault") and self.orch.now >= self.scenario["inject_after_s"]:
                    sim.inject(Hypothesis(self.scenario["fault"]), self.scenario["severity"],
                               self.scenario["clears_below_rpm"])
                    self._injected = True
                self.orch.step()
                done += 1
                if sim.p.bus_voltage_mode == "bench_12v":
                    gt = sim.ground_truth()                           # hidden from every model: stored only in this channel
                    self._gt.append({**gt, "t": sim.t, "hidden_from_ai": True, "provenance": "SIMULATED"})
                    self._samples = sim.samples()
                if self.orch.buf and recorder.active_mode == "SIMULATION":      # simulator rows go only into a simulation recording, never a physical one
                    w = self.orch.buf[-1]
                    sim = self.orch.dev.sim
                    sc = self.orch.scores[-1] if self.orch.scores else None
                    accel_ok = bool(w.valid and not sim.dropouts.get("accel", False))
                    recorder.record_reading({
                        "t": w.t,
                        "rpm": w.rpm,
                        "rpm_valid": w.valid and not sim.dropouts.get("hall", False),
                        "current": w.current,
                        "current_valid": w.valid and not sim.dropouts.get("ina", False),
                        "voltage": w.voltage,
                        "voltage_valid": w.valid and not sim.dropouts.get("ina", False),
                        "power": w.power,
                        "power_valid": w.valid and not sim.dropouts.get("ina", False),
                        "housing": w.housing,
                        "housing_valid": w.valid and not sim.dropouts.get("temp", False),
                        "duty": w.duty,
                        "duty_valid": w.valid,
                        "vib_rms": w.vib_rms,
                        "vib_rms_valid": accel_ok,
                        "score": (sc.value / sc.threshold) if (sc and sc.value is not None and sc.threshold) else None,
                        "score_status": sc.status if sc else "",
                        "sound_dbfs": w.sound_dbfs,
                        "sound_rms": w.sound_rms,
                        "sound_dom_freq": w.sound_dom_freq,
                        "sound_centroid": w.sound_centroid,
                        "sound_valid": w.sound_valid,
                        "accel": {
                            "x_g": w.accel_x, "y_g": w.accel_y, "z_g": w.accel_z,
                            "magnitude_g": w.accel_mag, "valid": accel_ok,
                        },
                        "dynamic_acceleration": {"value": w.dyn_accel, "valid": accel_ok},
                        "vib_peak": w.vib_peak,
                        "vib_crest": w.vib_crest,
                        "vib_dom_freq": w.vib_dom_freq,
                        "vib_o1": w.v1x,
                        "vib_o2": w.v2x,
                        "vib_o3": w.v3x,
                        "vib_fs": w.vib_fs,
                    })
        return done

    # ---------------- mid-run interactive simulation controls & virtual hardware (SIMULATED only) ----------------
    def sim_config(self) -> Dict[str, Any]:
        """Return physics/thermal/noise assumptions, active parameters, and scenario presets."""
        with self.lock:
            if self.orch is not None:
                sim = self.orch.dev.sim
                params = asdict(sim.p)
                params["ambient_c"] = sim.ambient_c
                params["load_torque_nm"] = sim.load_torque_nm
                params["cooling_factor"] = sim.cooling_factor
                params["noise_scale"] = sim.noise_scale
            else:
                params = asdict(SimParams())
            return {
                "mode": "SIMULATION",
                "provenance": "SIMULATED",
                "assumptions": SimParams.assumptions(),
                "active_params": params,
                "presets": SCENARIO_PRESETS,
            }

    def apply_controls(
        self,
        *,
        setpoint_rpm: Optional[float] = None,
        load_torque_nm: Optional[float] = None,
        ambient_c: Optional[float] = None,
        cooling_factor: Optional[float] = None,
        noise_scale: Optional[float] = None,
        fault: Optional[str] = None,
        severity: Optional[float] = None,
        clears_below_rpm: Optional[float] = None,
        clear_fault: bool = False,
        sensor_dropouts: Optional[Dict[str, bool]] = None,
        sound_clipping_test: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Apply mid-run adjustments to the active simulation (never touches physical hardware)."""
        with self.lock:
            if self.orch is None:
                raise RuntimeError("no simulation running")
            dev = self.orch.dev
            sim = dev.sim
            applied: Dict[str, Any] = {}
            if setpoint_rpm is not None:
                sp = max(0.0, float(setpoint_rpm))
                if sp > 0.0:
                    sim.set_setpoint(sp)
                    dev._mode = "CLOSED"
                else:
                    sim.stop()
                    dev._mode = "IDLE"
                self.scenario["setpoint_rpm"] = sp
                applied["setpoint_rpm"] = sp
            if load_torque_nm is not None:
                sim.set_load_torque(load_torque_nm)
                self.scenario["load_torque_nm"] = sim.load_torque_nm
                applied["load_torque_nm"] = sim.load_torque_nm
            if ambient_c is not None:
                sim.set_ambient(ambient_c)
                self.scenario["ambient_c"] = sim.ambient_c
                applied["ambient_c"] = sim.ambient_c
            if cooling_factor is not None:
                sim.set_cooling(cooling_factor)
                self.scenario["cooling_factor"] = sim.cooling_factor
                applied["cooling_factor"] = sim.cooling_factor
            if noise_scale is not None:
                sim.set_noise_scale(noise_scale)
                self.scenario["noise_scale"] = sim.noise_scale
                applied["noise_scale"] = sim.noise_scale
            if clear_fault:
                sim.inject(None, 0.0, None)
                self.scenario["fault"] = None
                self.scenario["severity"] = 0.0
                self.scenario["clears_below_rpm"] = None
                self._injected = True
                applied["fault"] = None
            elif fault is not None or severity is not None or clears_below_rpm is not None:
                cur_fault = Hypothesis(fault) if fault is not None else sim.truth.fault
                cur_sev = float(severity) if severity is not None else (sim.truth.severity or float(self.scenario.get("severity") or 0.5))
                cur_clr = clears_below_rpm if clears_below_rpm is not None else sim.truth.clears_below_rpm
                if cur_fault is not None:
                    sim.inject(cur_fault, cur_sev, cur_clr)
                    self.scenario["fault"] = cur_fault.value
                    self.scenario["severity"] = cur_sev
                    self.scenario["clears_below_rpm"] = cur_clr
                    self._injected = True
                    applied["fault"] = cur_fault.value
                    applied["severity"] = cur_sev
            if sensor_dropouts is not None or sound_clipping_test is not None:
                d = sensor_dropouts or {}
                sim.set_sensor_dropouts(
                    hall=d.get("hall"),
                    accel=d.get("accel"),
                    acoustic=d.get("acoustic"),
                    temp=d.get("temp"),
                    ina=d.get("ina"),
                    sound_clipping_test=sound_clipping_test,
                )
                applied["dropouts"] = dict(sim.dropouts)
                applied["sound_clipping_test"] = sim.sound_clipping_test
            if recorder.is_active():
                recorder.record_event("SIMULATION_CONTROLS", "INFO", f"SIMULATED controls updated: {applied}")
            return applied

    def tap_rfid(self, tag_id: str = SimPeripherals.DEFAULT_TAG_ID, authorized: Optional[bool] = None) -> Dict[str, Any]:
        """Trigger an isolated virtual RC522 RFID tap (1500 RPM toggle or DENIED) in Simulation mode only."""
        with self.lock:
            if self.orch is None:
                raise RuntimeError("no simulation running")
            ev = self.orch.dev.tap_rfid(tag_id=tag_id, authorized=authorized)
            if ev.get("action") in ("START", "STOP"):
                self.scenario["setpoint_rpm"] = self.orch.dev.sim.setpoint
            if recorder.is_active():
                recorder.record_event(
                    "SIMULATED_RFID_TAP",
                    "WARN" if ev.get("action") == "DENIED" else "INFO",
                    f"SIMULATED RFID {ev.get('action')} tag={ev.get('tag_hash')} auth={ev.get('authorized')} rpm={ev.get('target_rpm')}",
                )
            return ev

    # ---------------- views (all tagged SIMULATED) ----------------
    def state(self) -> Dict[str, Any]:
        with self.lock:
            return self._state_locked()

    def _state_locked(self) -> Dict[str, Any]:
        o = self.orch
        if o is None:
            return {
                "mode": "SIMULATION",
                "provenance": "SIMULATED",
                "simulation": None,
                "model_status": self.model_status(),
                "domain": None,
                "sim_config": {
                    "provenance": "SIMULATED",
                    "assumptions": SimParams.assumptions(),
                    "active_params": asdict(SimParams()),
                    "presets": SCENARIO_PRESETS,
                },
            }
        w = o.buf[-1] if o.buf else None
        sim = o.dev.sim
        last_win = None
        if w is not None:
            # Every measured Window field (new sensor fields included). Ground truth is not a Window field and is served in its own block below;
            # the configured load torque is an experiment input with no sensor on the rig, so it lives there and in `scenario`, never here.
            last_win = {f.name: getattr(w, f.name) for f in _dc_fields(Window) if f.name not in _NOT_MEASURED}
            last_win["vib_spectrum"] = list(w.vib_spectrum)
            last_win["provenance"] = "SIMULATED"
        params = asdict(sim.p)
        params["ambient_c"] = sim.ambient_c
        params["load_torque_nm"] = sim.load_torque_nm
        params["cooling_factor"] = sim.cooling_factor
        params["noise_scale"] = sim.noise_scale
        return {
            "mode": "SIMULATION", "provenance": "SIMULATED", "t": o.now, "scenario": self.scenario,
            "device": {
                "estop": o.dev.estop, "estop_reason": o.dev.estop_reason,
                "setpoint_rpm": sim.setpoint, "dropouts": dict(sim.dropouts),
                "sound_clipping_test": sim.sound_clipping_test,
            },
            "incident": ({"id": o.inc.id, "state": o.inc.state.value, "data_requests": o.inc.data_requests,
                          "tests_run": o.inc.tests_run} if o.inc else None),
            "pending_approval": ({"action": o.pending.action.value, "params": o.pending.params,
                                  "rationale": o.pending.rationale} if o.pending else None),
            "last_window": last_win,
            "sim_hardware": o.dev.hardware_snapshot(),
            "sim_config": {
                "provenance": "SIMULATED",
                "assumptions": SimParams.assumptions(),
                "active_params": params,
                "presets": SCENARIO_PRESETS,
            },
            "models": {"c2_variant": self.c2_variant, "c2_validated_by_intervention_experiments": o.pred.validated_by_experiments,
                       "c2_label": "Intervention Outcome Prediction (unvalidated)"
                       if not o.pred.validated_by_experiments else "Counterfactual (validated)"},
            "closed_incidents": len(o.incidents_done),
            "engine": {"mode": sim.p.bus_voltage_mode, "version": _engine_version() if sim.p.bus_voltage_mode == "bench_12v" else None,
                       "label": "Physics engine (12 V bench)" if sim.p.bus_voltage_mode == "bench_12v" else "Research baseline (24 V kinematic)"},
            "clock": {**self.clock.status(), "t": o.now, "duration_s": self.scenario_spec.get("duration_s") if self.scenario_spec else None},
            "drive": self._drive_state(sim),
            "drive_log": list(self._drive_log)[-10:],
            "faults": self._faults_locked(),
            "ground_truth": ({**self._gt[-1], "label": "Ground truth (hidden from AI)"} if self._gt else None),
            "model_set": getattr(self, "_model_info", None),
            "model_status": self.model_status(),
            "domain": self._domain,
        }

    def telemetry(self, last: int = 300) -> List[Dict[str, Any]]:
        with self.lock:
            return self._telemetry_locked(last)

    def _telemetry_locked(self, last: int) -> List[Dict[str, Any]]:
        if self.orch is None:
            return []
        out = []
        for w, s in zip(self.orch.buf[-last:], self.orch.scores[-last:]):
            out.append({
                "t": w.t, "rpm": w.rpm, "setpoint": w.setpoint, "duty": w.duty, "voltage": w.voltage,
                "current": w.current, "power": w.power, "housing": w.housing, "ambient": w.ambient,
                "vib_rms": w.vib_rms, "v1x": w.v1x, "v2x": w.v2x, "v3x": w.v3x, "vhf": w.vhf,
                "vib_peak": w.vib_peak, "vib_crest": w.vib_crest, "vib_dom_freq": w.vib_dom_freq,
                "sound_dbfs": w.sound_dbfs, "sound_rms": w.sound_rms, "sound_dom_freq": w.sound_dom_freq,
                "sound_centroid": w.sound_centroid, "sound_clipping": w.sound_clipping, "sound_valid": w.sound_valid,
                "score": None if s.value is None else s.value / s.threshold, "score_status": s.status,
                "provenance": "SIMULATED",
            })
        return out


    # ---------------- lab ----------------
    def lab_create(self, user: str, **kw) -> Dict[str, Any]:
        s = _lab.new_session(operator=user, **kw)
        sid = f"L-{len(self.store.list('lab_session')) + 1:04d}"
        s["id"] = sid
        self.store.put("lab_session", sid, s, "SIMULATED")
        return s

    def lab_get(self, sid: str) -> Optional[Dict[str, Any]]:
        d = self.store.get("lab_session", sid)
        if d is not None:
            d.pop("_provenance", None)
        return d

    def lab_save(self, s: Dict[str, Any]) -> None:
        self.store.put("lab_session", s["id"], s, "SIMULATED")

    def lab_run(self, s: Dict[str, Any]) -> Dict[str, Any]:
        det, tt, hm, dm, pred, sizes = self._ensure_models()
        r = _lab.run_session(s, det, tt, hm)
        self.lab_save(s)
        return r

    def lab_reproduce(self, s: Dict[str, Any]) -> Dict[str, Any]:
        det, tt, hm, dm, pred, sizes = self._ensure_models()
        return _lab.reproduce(s, det, tt, hm)

    def lab_experiment(self, user: str, **kw) -> Dict[str, Any]:
        det, tt, hm, dm, pred, sizes = self._ensure_models()
        res = _lab.run_experiment(det=det, tt=tt, hm=hm, pred=pred, **kw)
        eid = f"X-{len(self.store.list('experiment')) + 1:04d}"
        res["id"], res["operator"] = eid, user
        self.store.put("experiment", eid, res, "SIMULATED")
        return res
