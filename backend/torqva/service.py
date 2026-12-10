"""SimulationService: owns a simulated motor + the TORQVA orchestrator for the API. SIMULATION mode only.

Every datum served from here is provenance SIMULATED; the API adds that tag and the UI must show the banner.
"""
from __future__ import annotations

import copy
from dataclasses import asdict, replace
import os
import re
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from torqva.analysis.attestation import AttestationService
from torqva.device.serial_bridge import DeviceBridge
from torqva.analysis.evaluation import build_models
from torqva.analysis.pipeline import Orchestrator, PipelineConfig
from torqva.telemetry.recording import recorder
from torqva.models.schemas import Hypothesis, Mode, Role
from torqva.simulation.scenarios import SCENARIO_PRESETS, build_sim_params
from torqva.simulation.sim import MotorSim, SimParams, SimPeripherals
from torqva.simulation.simdevice import SimDevice
from torqva.shared.store import Store
from torqva.incident_pipeline.supervisor import SafetySupervisor, SupervisorLimits

DEFAULT_LIMITS = SupervisorLimits(vib_rms_stop_g=2.0, max_rpm=3000.0)

from torqva.analysis import lab as _lab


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
        self.bridge.keystore = KeyStore(os.environ.get("TORQVA_DEVICE_KEYS_FILE") or str(Path(__file__).resolve().parents[1] / "data" / "device_keys.json"))
        self.bridge.operating_config = OperatingConfigManager(
            os.environ.get("TORQVA_DEVICE_CONFIG_FILE") or str(Path(__file__).resolve().parents[1] / "data" / "device_config.json"),
            auto_init=("PYTEST_CURRENT_TEST" not in os.environ),
        )
        from torqva.device.autoconnect import AutoConnector
        self.bridge.autoconnect = AutoConnector(self.bridge, os.environ.get("TORQVA_DEVICE_PORT") or None, scan=os.environ.get("TORQVA_AUTOCONNECT", "1") != "0")
        if os.environ.get("TORQVA_AUTOCONNECT", "1") != "0":
            self.bridge.autoconnect.start()                       # a TORQVA connection is attempted whenever a USB-serial board appears
        from torqva.device.network_switch import NetworkSwitcher
        from torqva.device.provisioning import JobHistory, WifiProvisioner, default_secrets_dir
        _history = JobHistory(Path(os.environ.get("TORQVA_PROVISIONING_HISTORY") or Path(__file__).resolve().parents[1] / "data" / "wifi_provisioning_history.json"))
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
        _data = Path(__file__).resolve().parents[1] / "data"
        _persist = "PYTEST_CURRENT_TEST" not in os.environ
        self.hardware_watch = HardwareWatch(os.environ.get("TORQVA_HARDWARE_FILE") or (str(_data / "hardware_state.json") if _persist else None), publish=self.bridge.hub.publish)
        self.calibration = CalibrationStore(os.environ.get("TORQVA_CALIBRATION_FILE") or (str(_data / "hardware_calibration.json") if _persist else None))
        self.saved_networks = SavedNetworks(os.environ.get("TORQVA_NETWORKS_FILE") or (str(_data / "saved_networks.json") if _persist else None), default_secrets_dir())
        # Shared intelligence foundation (read-only with respect to the device): incident registry, Diagnostic Workflow coordinator and Copilot.
        from torqva.intelligence.copilot import Copilot
        from torqva.intelligence.diagnostics import DiagnosticsService
        from torqva.intelligence.incidents import IncidentRegistry
        _inc_path = os.environ.get("TORQVA_INCIDENTS_FILE") or (None if "PYTEST_CURRENT_TEST" in os.environ else str(Path(__file__).resolve().parents[1] / "data" / "diagnostic_incidents.json"))
        from torqva.intelligence.references import ReferenceRegistry
        _ref_path = os.environ.get("TORQVA_REFERENCES_FILE") or (None if "PYTEST_CURRENT_TEST" in os.environ else str(Path(__file__).resolve().parents[1] / "data" / "physical_references.json"))
        self.references = ReferenceRegistry(Path(_ref_path) if _ref_path else None)          # physical healthy references (intelligence/references.py)
        self.diagnostics = DiagnosticsService(self, IncidentRegistry(Path(_inc_path) if _inc_path else None))
        self.copilot = Copilot(self.diagnostics, Path(__file__).resolve().parents[2])
        self.diagnostics.copilot_status = self.copilot.status
        self.bridge.analysis_provider = self.diagnostics.physical_layers      # device status carries the specialist engines' layer summary
        # Serialises every state change and every read of the live orchestrator (HTTP handlers run in a thread pool). The lock is taken per simulated
        # second inside step(), never for a whole multi-second step, so a STOP is never queued behind a long run.
        self.lock = threading.RLock()
        self._models_lock = threading.Lock()   # separate from `lock`: a model build (~2 s) never delays a STOP or a state read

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
                self._models = build_models(self.c2_variant)
            return self._models

    def warm_up(self) -> threading.Thread:
        """Build the simulation models in the background so the first simulation start does not wait for them."""
        t = threading.Thread(target=self._ensure_models, name="torqva-model-warmup", daemon=True)
        t.start()
        return t

    # ---------------- lifecycle ----------------
    def start(self, fault: Optional[str], severity: float, clears_below_rpm: Optional[float], seed: int,
              setpoint_rpm: float, inject_after_s: int, hardware_like_approval: bool = False,
              ambient_c: Optional[float] = None, load_torque_nm: float = 0.0,
              cooling_factor: Optional[float] = None, noise_scale: float = 1.0,
              params_override: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        det, tt, hm, dm, pred, sizes = self._ensure_models()
        with self.lock:
            return self._start_locked(
                det, tt, hm, dm, pred, fault, severity, clears_below_rpm, seed, setpoint_rpm,
                inject_after_s, hardware_like_approval, ambient_c=ambient_c, load_torque_nm=load_torque_nm,
                cooling_factor=cooling_factor, noise_scale=noise_scale, params_override=params_override,
            )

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
        dev = SimDevice(sim)
        lim = DEFAULT_LIMITS
        if params.bus_voltage_mode == "bench_12v":
            lim = replace(lim, volt_min_v=9.0, volt_max_v=25.5)
        if hardware_like_approval:
            lim = replace(lim, auto_approve_in_simulation=False)    # exercise the human-approval path in the UI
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

    def step(self, n: int = 1) -> int:
        if self.orch is None:
            raise RuntimeError("no simulation")
        done = 0
        for _ in range(max(0, min(n, 600))):
            with self.lock:                                           # one simulated second at a time (see __init__)
                if self.orch is None:
                    break
                if not self._injected and self.scenario.get("fault") and self.orch.now >= self.scenario["inject_after_s"]:
                    self.orch.dev.sim.inject(Hypothesis(self.scenario["fault"]), self.scenario["severity"],
                                             self.scenario["clears_below_rpm"])
                    self._injected = True
                self.orch.step()
                done += 1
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
            last_win = {
                "t": w.t, "rpm": w.rpm, "setpoint": w.setpoint, "driven": w.driven,
                "duty": w.duty, "voltage": w.voltage, "current": w.current, "power": w.power,
                "housing": w.housing, "ambient": w.ambient, "vib_rms": w.vib_rms,
                "v1x": w.v1x, "v2x": w.v2x, "v3x": w.v3x, "vhf": w.vhf, "valid": w.valid,
                "accel_x": w.accel_x, "accel_y": w.accel_y, "accel_z": w.accel_z,
                "accel_mag": w.accel_mag, "dyn_accel": w.dyn_accel,
                "vib_peak": w.vib_peak, "vib_crest": w.vib_crest, "vib_dom_freq": w.vib_dom_freq,
                "vib_fs": w.vib_fs, "vib_spectrum": list(w.vib_spectrum),
                "sound_dbfs": w.sound_dbfs, "sound_rms": w.sound_rms, "sound_peak": w.sound_peak,
                "sound_crest": w.sound_crest, "sound_dom_freq": w.sound_dom_freq,
                "sound_centroid": w.sound_centroid,
                "sound_band_low_pct": w.sound_band_low_pct,
                "sound_band_mid_pct": w.sound_band_mid_pct,
                "sound_band_high_pct": w.sound_band_high_pct,
                "sound_clipping": w.sound_clipping, "sound_valid": w.sound_valid,
                "sound_quality": w.sound_quality, "fault_sensor_dropout": w.fault_sensor_dropout,
                "load_torque_nm": w.load_torque_nm, "provenance": "SIMULATED",
            }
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
                "load_torque_nm": w.load_torque_nm,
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
