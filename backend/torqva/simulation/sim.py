"""Deterministic physics-informed motor simulator with ground truth. Everything produced here is provenance=SIMULATED.

Two modes (SimParams.bus_voltage_mode):

* ``compat_24v`` (default): the original first-order kinematic model, bit-identical to the pre-V2 output (frozen window hashes).
* ``bench_12v``: Physics Engine V2 (see docs/architecture/SIMULATION_ENGINE.md): exact zero-order-hold DC-motor ODEs at a 10 ms control step
  (physics.py), a mirror of the firmware drive controller, sampled virtual sensors (sensors.py) and a fault schedule (faults.py).

Results obtained here are SIMULATED and must never be mixed with MEASURED physical device data.
"""
from __future__ import annotations

import copy
import hashlib
import math
import time
from collections import deque
from dataclasses import dataclass, fields
from typing import Any, Deque, Dict, List, Optional, Tuple

import numpy as np

from torqva.models.schemas import Hypothesis, Provenance
from torqva.simulation.faults import FAULT_KINDS, HYPOTHESIS_TO_KIND, FaultSchedule, FaultSpec
from torqva.simulation.physics import DriveController, Mods, Plant, PlantParams, W2RPM
from torqva.simulation.sensors import FaultCtx, SensorBank, WindowRec
from torqva.telemetry.device_state import NOMINAL_RPM_MAX, OVERSPEED_PROTECT_RPM, classify_operating_severity, operating_envelope_dict

ENGINE_VERSION = "physics-2.1.0"      # identifies the bench_12v engine (compat_24v is the frozen pre-V2 model). 2.1.0: the bench ramp default follows the deployed firmware (300 %/s)

# Duty slew the DEPLOYED motor build applies: firmware/src/main.cpp sets `lim.ramp_pct_per_s = 300.0f` inside `#if !TORQVA_OTA_LED_BENCH` (every motor env),
# overriding torqva_limits.h default_limits() (30 %/s). A parity test parses main.cpp and asserts this equals it (test_torqva_physics_engine.py).
# Up and down are one value: RampLimiter::set_rate(r) sets both rates; only SET_RAMP changes them separately.
FIRMWARE_RAMP_PCT_PER_S = 300.0

FEATURES = ("vib_rms", "v1x", "v2x", "v3x", "vhf", "i_per_krpm", "duty", "thermal_resid", "voltage", "power")

_TWO_PI_OVER_60 = math.pi / 30.0
_SIXTY_OVER_TWO_PI = 30.0 / math.pi


@dataclass
class SimParams:
    """Configurable electro-mechanical, thermal, noise, and sensor parameters for MotorSim.

    Includes realistic RS-775 / BTS7960 / 12V bench defaults (`nominal_voltage_v=12.0`, `ra_ohm=0.65`, ...)
    alongside legacy 24V compatibility defaults (`bus_voltage_mode="compat_24v"`, `supply_v=24.0`) so
    existing C1-C6 models and SafetySupervisor [20.0, 25.5] V windows remain calibrated by default.
    """
    # --- Legacy / C1-C6 compatibility fields (preserved) ---
    rpm_per_pct: float = 45.0
    tau_drive_s: float = 1.0
    tau_coast_s: float = 5.0
    i_idle_a: float = 0.35
    i_per_pct_a: float = 0.025
    supply_v: float = 24.0
    r_supply_ohm: float = 0.3
    ambient_c: float = 22.0
    heat_per_a2: float = 0.012
    cool_per_s: float = 0.0015
    a1x: float = 2.2e-8          # g per rpm^2 (healthy 1x vibration)
    a2x_ratio: float = 0.25
    a3x_ratio: float = 0.12
    vhf_floor: float = 0.010
    noise_rel: float = 0.05
    noise_abs: float = 0.004

    # --- RS-775 / BTS7960 / 12V bench physics parameters ---
    nominal_voltage_v: float = 13.4      # Bench PSU open-circuit bus voltage (V) recorded on the rig (finding ZX-039: ~13.4 V unloaded)
    ra_ohm: float = 0.65                 # Armature winding resistance (ohm)
    ke_v_per_krpm: float = 3.2           # Back-EMF constant (V per 1000 rpm)
    kt_nm_per_a: float = 0.0305          # Torque constant (N*m per A)
    inertia_kg_m2: float = 0.00018       # Rotor inertia (kg*m^2)
    disc_inertia_kg_m2: float = 0.00072  # Bench load/imbalance disc inertia (kg*m^2)
    viscous_b: float = 0.000134          # Viscous damping (N*m*s/rad), FITTED (scripts/development/fit_physics_params.py)
    coulomb_nm: float = 0.015            # Coulomb brush/bearing friction torque (N*m)
    load_torque_nm: float = 0.0          # External shaft load torque (N*m)
    r_th_c_per_w: float = 3.8            # Housing-to-ambient thermal resistance (degC/W)
    c_th_j_per_c: float = 55.0           # Housing lumped thermal capacitance (J/degC)
    cooling_factor: float = 1.0          # Convective cooling multiplier (1.0 = nominal)
    noise_scale: float = 1.0             # Global measurement noise scale multiplier
    pi_kp: float = 0.008                 # Firmware PI proportional gain (% duty per rpm error), firmware/src/main.cpp
    pi_ki: float = 0.024                 # Firmware PI integral gain (% duty per rpm*s), firmware/src/main.cpp
    hall_ppr: int = 1                    # Hall pulses per shaft revolution (firmware/src/drivers/config_pins.h HALL_PULSES_PER_REV)
    bus_voltage_mode: str = "compat_24v" # "compat_24v" (default C1-C6 compat) | "bench_12v" (12V bench)

    # --- Physics Engine V2 (bench_12v only; none of these is read in compat_24v) ---
    supply_path_ohm: float = 2.44        # PSU + wiring path resistance R_path (ohm), FITTED (report: 2.1-2.7 ohm)
    la_h: float = 0.0008                 # Armature inductance (H), ASSUMED
    physics_dt_s: float = 0.010          # Control/physics step (s) = one firmware control update
    ra_temp_coeff: float = 0.0039        # Copper resistance temperature coefficient (1/K)
    ra_ref_c: float = 25.0               # Temperature at which ra_ohm applies (degC)
    ramp_pct_per_s: float = FIRMWARE_RAMP_PCT_PER_S        # Duty ramp up (%/s): the deployed motor build's value (firmware/src/main.cpp)
    ramp_down_pct_per_s: float = FIRMWARE_RAMP_PCT_PER_S   # Duty ramp down (%/s): same value (RampLimiter::set_rate sets both)
    operating_mode: str = "REGULAR"      # "REGULAR" | "EXTENDED"
    regular_duty_cap_pct: float = 70.0   # firmware kRegularDutyCapPct
    extended_duty_cap_pct: float = 100.0
    regular_max_rpm: float = 2400.0
    extended_max_rpm: float = 3000.0
    mount: str = "z_up"                  # ADXL345 mounting orientation (gravity axis): z_up|z_down|x_up|x_down|y_up|y_down
    adxl_fs_hz: float = 800.0
    adxl_lsb_g: float = 0.0039           # FULL_RES 3.9 mg/LSB (firmware kVibLsbG)
    adxl_range_g: float = 16.0
    hall_jitter_us: float = 10.0         # extra edge-timing jitter on top of the 41 us ISR tick
    ina_bus_lsb_v: float = 0.004
    ina_cur_lsb_a: float = 0.0001        # 10 uV shunt LSB / 0.1 ohm shunt
    ina_i_noise_a: float = 0.10          # per-sample current noise (PWM aliasing + shunt noise)
    ina_v_noise_v: float = 0.15          # per-sample bus-voltage noise
    ds_tau_s: float = 6.0                # DS18B20 sensor-body thermal lag
    ds_conv_s: float = 0.75              # 12-bit conversion time
    ds_res_c: float = 0.0625
    ds_noise_c: float = 0.03
    audio_fs_hz: float = 16000.0
    commutator_segments: int = 6
    bearing_balls: int = 7
    bearing_dd_ratio: float = 0.3        # (d/D) cos(contact angle)

    @classmethod
    def assumptions(cls) -> Dict[str, Any]:
        """Explicit modelling assumptions, parameter provenance labels and uncalibrated bench constants (always SIMULATED)."""
        d = cls()
        ke_si = d.ke_v_per_krpm / (1000.0 * _TWO_PI_OVER_60)
        return {
            "provenance": "SIMULATED",
            "engine_version": ENGINE_VERSION,
            "motor_model": "RS-775 12V brushed DC motor + BTS7960 H-bridge + bench inertia disc",
            "calibrated_to_physical_rig": False,
            "bus_voltage_mode": d.bus_voltage_mode,
            "electrical": {
                "nominal_voltage_v": d.nominal_voltage_v,
                "compat_supply_v": d.supply_v,
                "ra_ohm": d.ra_ohm,
                "ke_v_per_krpm": d.ke_v_per_krpm,
                "kt_nm_per_a": d.kt_nm_per_a,
                "kt_effective_bench_nm_per_a": ke_si,
                "kt_note": "bench_12v uses Kt = Ke (SI); kt_nm_per_a is read only by compat_24v",
                "supply_path_ohm": d.supply_path_ohm,
                "la_h": d.la_h,
                "pi_kp": d.pi_kp,
                "pi_ki": d.pi_ki,
                "duty_clamp_pct": [0.0, 100.0],
            },
            "mechanical": {
                "inertia_kg_m2": d.inertia_kg_m2,
                "disc_inertia_kg_m2": d.disc_inertia_kg_m2,
                "viscous_b": d.viscous_b,
                "coulomb_nm": d.coulomb_nm,
                "load_torque_nm": d.load_torque_nm,
                "hall_ppr": d.hall_ppr,
                "hall_low_speed_stall_rpm": 60.0,
                "physics_dt_s": d.physics_dt_s,
            },
            "thermal": {
                "ambient_c": d.ambient_c,
                "r_th_c_per_w": d.r_th_c_per_w,
                "c_th_j_per_c": d.c_th_j_per_c,
                "cooling_factor": d.cooling_factor,
                "model": "single lumped housing node heated by i^2 Ra(T) + viscous + Coulomb friction, exact exponential update",
            },
            "sensors": {
                "adxl345": "800 Hz simulated 3-axis accelerometer synthesised from shaft angle (gravity on the mount axis, 1x/2x/3x orders, "
                           "looseness, bearing impulses, broadband), 3.9 mg/LSB, +-16 g; window features computed from the samples",
                "inmp441": "Uncalibrated digital full-scale (dBFS, NOT dB SPL); idle floor -64 dBFS; clips at peak >= 1.0; synthesised at 16 kHz",
                "hall": "pulse times from shaft-angle crossings, firmware-style median/EMA rpm, 41 us ISR tick, stall after 1 s without a pulse",
                "ina219": "100 Hz samples, 4 mV bus LSB, 0.1 mA current LSB (0.1 ohm shunt), additive noise",
                "ds18b20": "first-order sensor lag, 750 ms conversion, 0.0625 degC resolution",
            },
            "parameters": cls.parameter_provenance(),
            "caveat": "Simulation assumptions only; do not treat as calibrated physical measurements.",
        }

    @classmethod
    def parameter_provenance(cls) -> Dict[str, Dict[str, Any]]:
        """Every bench_12v parameter with its provenance label (FITTED | ASSUMED | CONFIGURABLE | REPO_DEFAULT | FIRMWARE_DERIVED) and a note."""
        d = cls()
        F, A, C, R = "FITTED", "ASSUMED", "CONFIGURABLE", "REPO_DEFAULT"
        D = "FIRMWARE_DERIVED"
        fit = "least-squares fit to MOTOR_CALIBRATION_AND_20V_PROFILE_REPORT.md (scripts/development/fit_physics_params.py); not a calibration"
        spec = {
            "ke_v_per_krpm": (F, fit + "; fit gave 3.1996, equal to the repository default"),
            "viscous_b": (F, fit),
            "supply_path_ohm": (F, fit + "; report range 2.1-2.7 ohm"),
            "nominal_voltage_v": (F, "open-circuit bus voltage recorded on the rig (report finding ZX-039), held fixed in the fit"),
            "ra_ohm": (R, "repository default; not identifiable from steady-state points, held fixed in the fit"),
            "coulomb_nm": (R, "repository default; steady points at speed barely constrain it, held fixed in the fit"),
            "kt_nm_per_a": (R, "compat_24v only; bench_12v sets Kt = Ke (SI)"),
            "inertia_kg_m2": (R, "existing repository value"), "disc_inertia_kg_m2": (R, "existing repository value"),
            "r_th_c_per_w": (R, "existing repository value"), "c_th_j_per_c": (R, "existing repository value"),
            "pi_kp": (R, "firmware/src/main.cpp"), "pi_ki": (R, "firmware/src/main.cpp"),
            "hall_ppr": (R, "firmware/src/drivers/config_pins.h"),
            "ramp_pct_per_s": (D, "firmware/src/main.cpp: lim.ramp_pct_per_s = 300 in every motor build (not the 30 %/s of torqva_limits.h); a scenario's initial ramp or SET_RAMP is an experimental override"),
            "ramp_down_pct_per_s": (D, "firmware/src/main.cpp: the same 300 %/s (RampLimiter::set_rate sets up and down); SET_RAMP is an experimental override"),
            "regular_duty_cap_pct": (R, "kRegularDutyCapPct"), "extended_duty_cap_pct": (R, "firmware"),
            "regular_max_rpm": (R, "torqva_limits.h"), "extended_max_rpm": (R, "torqva_limits.h"),
            "adxl_lsb_g": (R, "firmware kVibLsbG"), "adxl_fs_hz": (R, "firmware ADXL345 ODR"),
            "adxl_range_g": (R, "ADXL345 full-resolution range"),
            "ina_bus_lsb_v": (R, "INA219 datasheet LSB, not a measured value"), "ina_cur_lsb_a": (A, "assumes the 0.1 ohm shunt of the report"),
            "a1x": (R, "existing healthy 1x vibration scale"), "a2x_ratio": (R, "existing"), "a3x_ratio": (R, "existing"), "vhf_floor": (R, "existing"),
            "noise_rel": (R, "existing"), "noise_abs": (R, "existing"),
            "ambient_c": (C, "experiment input"), "load_torque_nm": (C, "experiment input"), "cooling_factor": (C, "experiment input"),
            "noise_scale": (C, "experiment input"), "operating_mode": (C, "experiment input"), "mount": (C, "experiment input"),
            "supply_v": (R, "compat_24v supply"),
        }
        assumed = ("la_h", "physics_dt_s", "ra_temp_coeff", "ra_ref_c", "hall_jitter_us", "ina_i_noise_a", "ina_v_noise_v", "ds_tau_s", "ds_conv_s",
                   "ds_res_c", "ds_noise_c", "audio_fs_hz", "commutator_segments", "bearing_balls", "bearing_dd_ratio")
        out: Dict[str, Dict[str, Any]] = {}
        for f in fields(cls):
            lab, note = spec.get(f.name, (A, "no source in the repository") if f.name in assumed else (R, "legacy compat_24v parameter"))
            out[f.name] = {"value": getattr(d, f.name), "provenance": lab, "note": note}
        return out


@dataclass
class Regime:
    """Simulation regime: how hard/realistic the synthetic world is. Defaults reproduce the baseline simulator."""
    name: str = "baseline"
    noise_mult: float = 1.0            # scales measurement noise
    session_offsets: bool = False      # healthy session-to-session shifts (vibration gain, ambient, supply, current)
    sensor_fault_mode: str = "stuck"   # stuck | noisy_harmonics (speed-independent, looks like looseness at one speed) | intermittent
    looseness_mode: str = "steady"     # steady | intermittent (harmonics present in ~half the windows)
    description: str = "Original simulator."


REGIMES: Dict[str, Regime] = {r.name: r for r in [
    Regime("baseline"),
    Regime("noisy", noise_mult=2.0, description="Twice the measurement noise."),
    Regime("session_shift", session_offsets=True, description="Healthy baselines shift between sessions (gain, ambient, supply, current offset)."),
    Regime("confusable_sensor", sensor_fault_mode="noisy_harmonics",
           description="Sensor fault = speed-independent noise on the harmonic channels: mimics looseness at one speed."),
    Regime("intermittent", sensor_fault_mode="intermittent", looseness_mode="intermittent",
           description="Both looseness and the sensor fault come and go from window to window."),
    Regime("hard", noise_mult=2.0, session_offsets=True, sensor_fault_mode="noisy_harmonics", looseness_mode="intermittent",
           description="All of the above combined."),
]}


@dataclass
class Window:
    """One 1-second feature window. `provenance` is always SIMULATED here."""
    t: float
    rpm: float
    setpoint: float
    driven: bool
    duty: float
    voltage: float
    current: float
    power: float
    housing: float
    ambient: float
    vib_rms: float
    v1x: float
    v2x: float
    v3x: float
    vhf: float
    valid: bool = True
    provenance: Provenance = Provenance.SIMULATED
    thermal_resid: float = 0.0   # measured housing minus thermal-model prediction (set by ThermalTracker)
    # --- Extended ADXL345 & INMP441 simulated telemetry (all optional/defaulted for compatibility) ---
    accel_x: float = 0.0
    accel_y: float = 0.0
    accel_z: float = 1.0
    accel_mag: float = 1.0
    dyn_accel: float = 0.0
    vib_peak: float = 0.0
    vib_crest: float = 1.0
    vib_dom_freq: float = 0.0
    vib_fs: float = 800.0
    vib_spectrum: Tuple[float, ...] = ()
    sound_dbfs: float = -72.0
    sound_rms: float = 0.0
    sound_peak: float = 0.0
    sound_crest: float = 1.0
    sound_dom_freq: float = 0.0
    sound_centroid: float = 0.0
    sound_band_low_pct: float = 0.0
    sound_band_mid_pct: float = 0.0
    sound_band_high_pct: float = 0.0
    sound_clipping: bool = False
    sound_valid: bool = True
    sound_quality: str = "SIMULATED_NOMINAL"
    fault_sensor_dropout: bool = False
    load_torque_nm: float = 0.0     # GROUND TRUTH (the experimenter's own setting); the integrator moves it out of the API
    hall_pulses: int = 0            # Hall pulses counted in the window (bench_12v)

    @property
    def temp_rise(self) -> float:
        return self.housing - self.ambient

    def features(self) -> np.ndarray:
        rpm = max(self.rpm, 1.0)
        return np.array([self.vib_rms, self.v1x, self.v2x, self.v3x, self.vhf,
                         self.current / rpm * 1000.0, self.duty, self.thermal_resid, self.voltage, self.power])

    def severity_classification(self, *, safety_state: Optional[str] = None, stop_reason: Optional[str] = None) -> Dict[str, Any]:
        """Classify this simulated window into NORMAL / WARNING / CRITICAL."""
        return classify_operating_severity(
            rpm=self.rpm if self.valid else None,
            requested_rpm=self.setpoint if self.setpoint > 0 else None,
            drive_on=self.setpoint > 0 or self.duty > 0.5,
            duty_pct=self.duty,
            pwm_saturated=bool(self.duty >= 99.0 and self.setpoint > 0 and self.rpm < self.setpoint - 80.0),
            voltage_v=self.voltage,
            current_a=self.current,
            temp_c=self.housing,
            vib_rms_g=self.vib_rms,
            safety_state=safety_state,
            stop_reason=stop_reason,
            online=True,
            rpm_valid=bool(self.valid),
        )


@dataclass
class GroundTruth:
    fault: Optional[Hypothesis] = None
    severity: float = 0.0
    # Simulation scenario knob: a transient condition (e.g. debris on the rotor) that is shed when the setpoint
    # drops below this value. Models an action that genuinely clears the problem. Documented as a sim scenario.
    clears_below_rpm: Optional[float] = None


def p_bench(p: SimParams) -> bool:
    return p.bus_voltage_mode == "bench_12v"


class MotorSim:
    """Deterministic physics-informed motor simulator (all outputs provenance=SIMULATED)."""

    def __init__(self, seed: int = 0, params: Optional[SimParams] = None, regime: Optional[Regime] = None):
        self.p = copy.deepcopy(params) if params is not None else SimParams()
        self.regime = regime or REGIMES["baseline"]
        self.rng = np.random.RandomState(seed)
        self._aux_rng = np.random.RandomState((seed + 271828) & 0xFFFFFFFF)
        # Session offsets come from a separate stream so enabling them never perturbs the main noise sequence.
        orng = np.random.RandomState(seed + 99991)
        if self.regime.session_offsets:
            self.vib_gain = float(np.clip(1.0 + 0.10 * orng.randn(), 0.7, 1.3))
            self.ambient_c = self.p.ambient_c + float(np.clip(2.0 * orng.randn(), -5, 5))
            self.supply_off = float(np.clip(0.25 * orng.randn(), -0.6, 0.6))
            self.current_off = float(np.clip(0.03 * orng.randn(), -0.08, 0.08))
        else:
            self.vib_gain, self.ambient_c, self.supply_off, self.current_off = 1.0, self.p.ambient_c, 0.0, 0.0
        self.t = 0.0
        self.rpm = 0.0
        self.setpoint = 0.0
        self.driven = False
        self.housing = self.ambient_c
        self.truth = GroundTruth()

        # Interactive mid-run physics & disturbance state
        self.load_torque_nm = float(max(0.0, self.p.load_torque_nm))
        self.cooling_factor = float(max(0.05, self.p.cooling_factor))
        self.noise_scale = float(max(0.0, self.p.noise_scale))
        self._pi_integ = 0.0
        self._sp_eff = 0.0
        self._last_cur = 0.0
        self._last_duty = 0.0
        self._last_v_bus = self._nominal_bus_v()
        self.dropouts: Dict[str, bool] = {
            "hall": False,
            "accel": False,
            "acoustic": False,
            "temp": False,
            "ina": False,
        }
        self._any_dropout = False
        self.sound_clipping_test = False
        self.faults = FaultSchedule()
        self._inject_id: Optional[str] = None
        self._gt: Dict[str, Any] = {}
        self._samples: Dict[str, Any] = {}
        if p_bench(self.p):
            self._build_bench(seed)

    def _nominal_bus_v(self) -> float:
        p = self.p
        if p.bus_voltage_mode == "bench_12v":
            return p.nominal_voltage_v
        return p.supply_v

    # ---------- control & mid-run interactive setters ----------
    @property
    def bench(self) -> bool:
        return self.p.bus_voltage_mode == "bench_12v"

    def _need_bench(self, what: str) -> None:
        if not self.bench:
            raise ValueError(f"{what} is available in bus_voltage_mode='bench_12v' only")

    def set_setpoint(self, rpm: float) -> None:
        """CLOSED-loop speed request (rpm). In bench_12v this is the firmware SET_SPEED path (feed-forward + PI through the ramp limiter)."""
        self.setpoint = max(0.0, float(rpm))
        self.driven = self.setpoint > 0
        if self.bench:
            self._ctl.set_speed(self.setpoint)

    def set_duty(self, pct: float) -> None:
        """OPEN-loop duty request (percent, 0-100), the firmware START / SET_PWM path (bench_12v only). The ramp limiter and the duty cap apply."""
        self._need_bench("set_duty")
        self._ctl.start_open(float(pct))
        self.setpoint = 0.0
        self.driven = True

    def set_ramp(self, up: float, down: float) -> None:
        """Duty ramp limits in %/s (bench_12v only). A value that is not a finite number is refused and the present ramp stays."""
        self._need_bench("set_ramp")
        if not (math.isfinite(float(up)) and math.isfinite(float(down))):
            raise ValueError("ramp rates must be finite numbers")
        self._ctl.set_ramp(max(0.001, float(up)), max(0.001, float(down)))

    def set_supply_voltage(self, volts: float) -> None:
        """Open-circuit bus voltage of the supply (bench_12v only)."""
        self._need_bench("set_supply_voltage")
        self._vs = float(volts)

    def set_operating_mode(self, mode: str) -> None:
        """REGULAR (duty cap 70 %, 2400 rpm) or EXTENDED (duty cap 100 %, 3000 rpm) (bench_12v only)."""
        self._need_bench("set_operating_mode")
        m = str(mode).upper()
        if m not in ("REGULAR", "EXTENDED"):
            raise ValueError("mode must be REGULAR or EXTENDED")
        self.p.operating_mode = m
        self._apply_caps()

    def _apply_caps(self) -> None:
        p = self.p
        ext = p.operating_mode == "EXTENDED"
        self._ctl.set_caps(p.extended_duty_cap_pct if ext else p.regular_duty_cap_pct, p.extended_max_rpm if ext else p.regular_max_rpm)

    def stop(self) -> None:
        self.setpoint = 0.0
        self.driven = False        # coast; no active braking
        self._pi_integ = 0.0
        if self.bench:
            self._ctl.stop()

    def inject(self, fault: Optional[Hypothesis], severity: float = 0.0, clears_below_rpm: Optional[float] = None) -> None:
        """Set the (single) injected hypothesis. In bench_12v it adds the mapped FaultSpec (starting now) and replaces the previous injection."""
        self.truth = GroundTruth(fault, severity if fault else 0.0, clears_below_rpm if fault else None)
        if self.bench:
            if self._inject_id is not None:
                self.faults.remove(self._inject_id)
                self._inject_id = None
            if fault is not None and severity > 0.0:
                kind = HYPOTHESIS_TO_KIND[fault]
                spec = FaultSpec(kind=kind, severity=min(1.0, float(severity)), start_s=self.t, clears_below_rpm=clears_below_rpm)
                if FAULT_KINDS[kind]["layer"] == "sensor":
                    mode = self.regime.sensor_fault_mode
                    spec.sensor, spec.params = "adxl345", {}
                    if mode == "noisy_harmonics":
                        spec.kind, spec.params = "sensor_drift", {"noisy_harmonics": 1.0}
                    elif mode == "intermittent":
                        spec.intermittent_period_s, spec.intermittent_duty = 5.0, 0.6
                self._inject_id = self.faults.add(spec)

    def add_fault(self, spec: FaultSpec) -> str:
        """Add a FaultSpec to the schedule (bench_12v only); returns its id."""
        self._need_bench("add_fault")
        return self.faults.add(spec)

    def remove_fault(self, fid: str) -> bool:
        self._need_bench("remove_fault")
        if fid == self._inject_id:
            self._inject_id = None
        return self.faults.remove(fid)

    def set_load_torque(self, nm: float) -> None:
        """Adjust external shaft load torque (N*m) mid-run."""
        self.load_torque_nm = max(0.0, float(nm))
        if self.bench:
            self._plant.load = self.load_torque_nm

    def set_ambient(self, temp_c: float) -> None:
        """Adjust ambient temperature (degC) mid-run."""
        self.ambient_c = float(temp_c)
        if self.bench:
            self._plant.ambient = self.ambient_c

    def set_cooling(self, factor: float) -> None:
        """Adjust convective cooling multiplier mid-run (>= 0.05)."""
        self.cooling_factor = max(0.05, float(factor))
        if self.bench:
            self._plant.cool = self.cooling_factor

    def set_noise_scale(self, scale: float) -> None:
        """Adjust measurement noise multiplier mid-run (>= 0.0)."""
        self.noise_scale = max(0.0, float(scale))

    def set_sensor_dropouts(
        self,
        hall: Optional[bool] = None,
        accel: Optional[bool] = None,
        acoustic: Optional[bool] = None,
        temp: Optional[bool] = None,
        ina: Optional[bool] = None,
        sound_clipping_test: Optional[bool] = None,
    ) -> None:
        """Enable or clear per-sensor simulated dropouts and optional audio clipping stress test."""
        for k, val in (("hall", hall), ("accel", accel), ("acoustic", acoustic), ("temp", temp), ("ina", ina)):
            if val is not None:
                self.dropouts[k] = bool(val)
        self._any_dropout = any(self.dropouts.values())
        if sound_clipping_test is not None:
            self.sound_clipping_test = bool(sound_clipping_test)

    # ---------- bench_12v: Physics Engine V2 ----------
    def _build_bench(self, seed: int) -> None:
        p = self.p
        ke_si = p.ke_v_per_krpm / (1000.0 * _TWO_PI_OVER_60)
        pp = PlantParams(ra0=max(p.ra_ohm, 1e-4), ra_coeff=p.ra_temp_coeff, ra_ref_c=p.ra_ref_c, ke=max(ke_si, 1e-6), la=max(p.la_h, 1e-6),
                         j=max(p.inertia_kg_m2 + p.disc_inertia_kg_m2, 1e-5), b=max(p.viscous_b, 0.0), tc=max(p.coulomb_nm, 0.0),
                         rp=max(p.supply_path_ohm, 0.0), r_th=max(p.r_th_c_per_w, 0.1), c_th=max(p.c_th_j_per_c, 1.0), ambient=self.ambient_c)
        self._plant = Plant(pp, self.ambient_c)
        self._plant.load = self.load_torque_nm
        self._plant.cool = self.cooling_factor
        self._ctl = DriveController(ramp_up=p.ramp_pct_per_s, ramp_down=p.ramp_down_pct_per_s, kp=p.pi_kp, ki=p.pi_ki)
        self._apply_caps()
        self._sens = SensorBank(seed, p, self.regime, self.vib_gain, self.current_off, self.ambient_c)
        self._vs = p.nominal_voltage_v + self.supply_off
        self._mods = Mods()
        n = max(1, int(round(1.0 / p.physics_dt_s)))
        self._rec_n = n
        self._arr = {k: np.zeros(n + 1) for k in ("i", "w", "th", "T", "vbus", "ibus", "duty")}
        self._last_levels: Dict[str, float] = {}

    def _plant_mods(self, t: float) -> float:
        """Fault-driven plant modifiers at virtual time t; returns the effective open-circuit supply voltage."""
        m = self._mods
        m.b_fac = 1.0; m.tc_fac = 1.0; m.tl_add = 0.0; m.ra_extra = 0.0; m.cool_fac = 1.0
        vs = self._vs
        for spec, lv in self.faults.active(t):
            k = spec.kind
            if k == "bearing_degradation":
                m.b_fac += 1.5 * lv; m.tc_fac += 2.0 * lv
            elif k == "excess_friction":
                m.b_fac += 2.0 * lv; m.tc_fac += 3.0 * lv
            elif k == "mechanical_overload":
                m.tl_add += 0.035 * lv
            elif k == "shaft_misalignment":
                m.tc_fac += 0.5 * lv; m.b_fac += 0.3 * lv
            elif k == "thermal_degradation":
                m.ra_extra += 3.0 * lv * self.p.ra_temp_coeff
            elif k == "cooling_degradation":
                m.cool_fac *= (1.0 - 0.7 * lv)
            elif k == "supply_fluctuation":
                vs -= 3.0 * lv
                vs += 0.5 * lv * math.sin(2.0 * math.pi * 5.3 * t)
        return vs

    def _fault_ctx(self, tmid: float) -> Tuple[FaultCtx, Dict[str, float]]:
        fc = FaultCtx()
        sens: Dict[str, list] = {}
        lv_by_kind: Dict[str, float] = {}
        for spec, lv in self.faults.active(tmid):
            k = spec.kind
            lv_by_kind[k] = max(lv_by_kind.get(k, 0.0), lv)
            if k == "rotor_imbalance":
                fc.imbalance = max(fc.imbalance, lv)
            elif k == "mechanical_looseness":
                fc.looseness = max(fc.looseness, lv)
            elif k == "bearing_degradation":
                fc.bearing = max(fc.bearing, lv)
            elif k == "shaft_misalignment":
                fc.misalign = max(fc.misalign, lv)
            elif k in ("mechanical_overload", "excess_friction"):
                fc.overload = max(fc.overload, lv)
            elif FAULT_KINDS[k]["layer"] == "sensor" and spec.sensor:
                prm = dict(spec.params)
                prm.setdefault("drift_per_s", {"hall": 0.002, "ina219": 0.01, "adxl345": 0.001, "ds18b20": 0.05, "inmp441": 0.1}.get(spec.sensor, 0.0))
                sens.setdefault(spec.sensor, []).append((k, lv, max(0.0, tmid - spec.start_s), prm))
        fc.sensor = sens
        return fc, lv_by_kind

    def _step_bench(self, dt: float) -> Window:
        p = self.p
        pl, ctl, sens = self._plant, self._ctl, self._sens
        hall = sens.hall
        t0 = self.t
        n = max(1, int(round(dt / p.physics_dt_s)))
        h = dt / n
        # injected faults that clear when the speed request drops (the simulator's "recoverable" scenario knob)
        if len(self.faults):
            req = ctl.requested_rpm if ctl.mode == "CLOSED" else (self.rpm if ctl.mode == "OPEN" else 0.0)
            for spec in list(self.faults.specs):
                if spec.clears_below_rpm is not None and req < spec.clears_below_rpm and spec.start_s <= t0:
                    self.faults.remove(spec.id)
                    if spec.id == self._inject_id:
                        self._inject_id = None
        fc, lv_kind = self._fault_ctx(t0 + 0.5 * dt)
        drops = {k: self.dropouts[k] for k in self.dropouts}
        for sname, key in (("hall", "hall"), ("ina219", "ina"), ("adxl345", "accel"), ("ds18b20", "temp"), ("inmp441", "acoustic")):
            for kind, lv, _el, _p in fc.sensor.get(sname, ()):
                if kind == "sensor_dropout":
                    drops[key] = True
        arr = self._arr if n == self._rec_n else {k: np.zeros(n + 1) for k in ("i", "w", "th", "T", "vbus", "ibus", "duty")}
        a_i, a_w, a_th, a_T, a_vb, a_ib, a_du = (arr[k] for k in ("i", "w", "th", "T", "vbus", "ibus", "duty"))
        a_i[0], a_w[0], a_th[0], a_T[0] = pl.i, pl.w, pl.theta, pl.T
        a_vb[0], a_ib[0], a_du[0] = pl.last_vbus, pl.last_ibus, ctl.ramp
        have_faults = len(self.faults) > 0
        mods = self._mods
        if not have_faults:
            mods.b_fac = 1.0; mods.tc_fac = 1.0; mods.tl_add = 0.0; mods.ra_extra = 0.0; mods.cool_fac = 1.0
        vs = self._vs
        rpm_ok = not drops["hall"]
        v_ok = not drops["ina"]
        th_prev, w_prev = pl.theta, pl.w
        rows: List[Tuple[float, ...]] = []                    # collected as plain floats and written to the arrays once
        for k in range(n):
            tk = t0 + k * h
            if have_faults:
                vs = self._plant_mods(tk)
            duty_pct, enable = ctl.update(h, hall.rpm, rpm_ok, hall.new_pulse, pl.last_vbus, v_ok)
            D = round(duty_pct * 0.01 * 1024.0) / 1024.0 if enable else 0.0
            pl.advance(h, D, enable, vs, mods)
            hall.step(tk, tk + h, th_prev, pl.theta, w_prev, pl.w)
            th_prev, w_prev = pl.theta, pl.w
            rows.append((pl.i, w_prev, th_prev, pl.T, pl.last_vbus, pl.last_ibus, D * 100.0))
        a_i[1:], a_w[1:], a_th[1:], a_T[1:], a_vb[1:], a_ib[1:], a_du[1:] = zip(*rows)
        self.t = t0 + dt
        self.rpm = pl.w * W2RPM
        self.housing = pl.T
        self._last_duty = float(a_du[n])
        # ground-truth hypothesis follows the schedule
        self._update_truth(t0 + 0.5 * dt)
        rec = WindowRec(t0, h, n, a_i, a_w, a_th, a_T, a_vb, a_ib, a_du)
        nm = self.regime.noise_mult * self.noise_scale
        rpm_true = self.rpm
        hw = sens.hall_window(rec, fc, drops["hall"])
        ina = sens.ina219(rec, nm, fc, drops["ina"])
        ds = sens.ds18b20(rec, nm, fc, drops["temp"])
        ax = sens.adxl345(rec, nm, fc, drops["accel"], rpm_true)
        mic = sens.inmp441(rec, nm, fc, drops["acoustic"], rpm_true, float(a_ib[1:].mean()), ctl.mode != "IDLE", self.sound_clipping_test)
        valid = bool(hw["valid"] and ina["valid"] and ds["valid"] and ax["valid"])
        driven = ctl.mode != "IDLE"
        sp = ctl.requested_rpm if ctl.mode == "CLOSED" else 0.0
        duty_mean = float(a_du[1:].mean())
        w = Window(
            t=self.t, rpm=(hw["rpm"] if hw["valid"] else 0.0), setpoint=sp, driven=driven, duty=duty_mean if driven else 0.0,
            voltage=ina["voltage"] if ina["valid"] else 0.0, current=ina["current"] if ina["valid"] else 0.0,
            power=ina["power"] if ina["valid"] else 0.0, housing=ds["housing"] if ds["valid"] else 0.0, ambient=self.ambient_c,
            vib_rms=ax["vib_rms"], v1x=ax["v1x"], v2x=ax["v2x"], v3x=ax["v3x"], vhf=ax["vhf"], valid=valid,
            accel_x=ax["accel_x"], accel_y=ax["accel_y"], accel_z=ax["accel_z"], accel_mag=ax["accel_mag"], dyn_accel=ax["dyn_accel"],
            vib_peak=ax["vib_peak"], vib_crest=ax["vib_crest"], vib_dom_freq=ax["vib_dom_freq"], vib_fs=p.adxl_fs_hz, vib_spectrum=ax["vib_spectrum"],
            sound_dbfs=mic["sound_dbfs"], sound_rms=mic["sound_rms"], sound_peak=mic["sound_peak"], sound_crest=mic["sound_crest"],
            sound_dom_freq=mic["sound_dom_freq"], sound_centroid=mic["sound_centroid"], sound_band_low_pct=mic["sound_band_low_pct"],
            sound_band_mid_pct=mic["sound_band_mid_pct"], sound_band_high_pct=mic["sound_band_high_pct"], sound_clipping=mic["sound_clipping"],
            sound_valid=mic["sound_valid"], sound_quality=mic["sound_quality"],
            fault_sensor_dropout=bool((not valid) or (not mic["sound_valid"])), load_torque_nm=self.load_torque_nm, hall_pulses=int(hw["pulses"]))
        # ground truth of this window (never part of Window)
        mean_i = float(a_i[1:].mean())
        tl = pl.last_tl
        self._gt = {
            "t": self.t, "mode": "bench_12v", "engine_version": ENGINE_VERSION,
            "rpm_true": rpm_true, "omega_rad_s": pl.w, "theta_rad": pl.theta, "current_a": pl.i, "current_mean_a": mean_i,
            "i_bus_a": pl.last_ibus, "v_bus_v": pl.last_vbus, "duty_applied_pct": float(a_du[n]),
            "torque_em_nm": pl.kt * pl.i, "load_torque_nm": tl,
            "friction_torque_nm": (pl.pp.tc * (self._mods.tc_fac if have_faults else 1.0) + pl.pp.b * (self._mods.b_fac if have_faults else 1.0) * pl.w) if pl.w > 0 else 0.0,
            "housing_c": pl.T, "ambient_c": self.ambient_c, "stuck": bool(pl.stuck),
            "energy_j": {"E_in": pl.E_in, "E_cu": pl.E_cu, "E_fric": pl.E_fric, "E_load": pl.E_load, "E_freewheel": pl.E_freewheel, "E_path": pl.E_path,
                         "E_kin": pl.e_kin(), "E_mag": pl.e_mag(), "E_th_stored": pl.e_th_stored(), "E_to_ambient": pl.E_to_ambient,
                         "balance_residual": pl.balance_residual(), "thermal_residual": pl.thermal_residual()},
            "hall_rpm_count": hw["rpm_count"],
        }
        self._gt["active_faults"] = [{"id": s.id, "kind": s.kind, "level": lv, "hypothesis": (FAULT_KINDS[s.kind]["hypothesis"].value if FAULT_KINDS[s.kind]["hypothesis"] else None)}
                                     for s, lv in self.faults.active(t0 + 0.5 * dt)]
        self._gt["hypothesis"] = self.truth.fault.value if self.truth.fault else None
        self._samples = {"t0": t0, "window_s": dt, "plant": {"dt_s": h, "i_a": a_i.copy(), "omega_rad_s": a_w.copy(), "theta_rad": a_th.copy(),
                                                              "housing_c": a_T.copy(), "v_bus_v": a_vb.copy(), "i_bus_a": a_ib.copy(), "duty_pct": a_du.copy()},
                         **{k: v for k, v in sens.samples.items()}}
        return w

    def _update_truth(self, t: float) -> None:
        best: Optional[Tuple[FaultSpec, float]] = None
        for s, lv in self.faults.active(t):
            if FAULT_KINDS[s.kind]["hypothesis"] is None:
                continue
            if best is None or lv > best[1]:
                best = (s, lv)
        if best is None:
            if self.truth.fault is not None and self._inject_id is None:
                self.truth = GroundTruth()
            elif self.truth.fault is not None and self.faults.get(self._inject_id) is None:
                self.truth = GroundTruth()
        else:
            s, lv = best
            self.truth = GroundTruth(FAULT_KINDS[s.kind]["hypothesis"], lv, s.clears_below_rpm)

    def samples(self) -> Dict[str, Any]:
        """High-rate samples of the most recent window (bounded: ADXL345 800, audio decimated to <= 4000, plant 101 rows). Empty before the first step."""
        return dict(self._samples)

    def ground_truth(self) -> Dict[str, Any]:
        """True state and active faults for the last window (hidden from every detector / model; never part of Window)."""
        if self.bench:
            return dict(self._gt) if self._gt else {"t": self.t, "mode": "bench_12v", "engine_version": ENGINE_VERSION, "active_faults": [], "hypothesis": None}
        return {"t": self.t, "mode": "compat_24v", "rpm_true": self.rpm, "housing_c": self.housing, "load_torque_nm": self.load_torque_nm,
                "setpoint": self.setpoint, "active_faults": ([{"id": "truth", "kind": self.truth.fault.value, "level": self.truth.severity,
                                                               "hypothesis": self.truth.fault.value}] if self.truth.fault else []),
                "hypothesis": self.truth.fault.value if self.truth.fault else None, "engine_version": "compat_24v"}

    def drive_state(self) -> Dict[str, Any]:
        """Requested vs applied drive values (works in both modes)."""
        p = self.p
        if self.bench:
            c = self._ctl
            return {"mode": c.mode, "requested_rpm": c.requested_rpm, "requested_duty": c.target_duty if c.mode == "OPEN" else 0.0,
                    "applied_duty": c.ramp, "ramp_up": c.up, "ramp_down": c.down, "operating_mode": p.operating_mode, "duty_cap": c.duty_cap,
                    "pwm_saturated": bool(c.saturated), "supply_v": self._vs}
        return {"mode": "CLOSED" if self.driven else "IDLE", "requested_rpm": self.setpoint, "requested_duty": 0.0, "applied_duty": self._last_duty,
                "ramp_up": None, "ramp_down": None, "operating_mode": "REGULAR", "duty_cap": 100.0,
                "pwm_saturated": bool(self._last_duty >= 99.0 and self.setpoint > 0 and self.rpm < self.setpoint - 80.0), "supply_v": p.supply_v + self.supply_off}

    def fork(self) -> "MotorSim":
        """Independent copy (state + RNG) for counterfactual ground-truth rollouts."""
        return copy.deepcopy(self)

    # ---------- physics ----------
    def _fault(self, h: Hypothesis) -> float:
        return self.truth.severity if self.truth.fault == h else 0.0

    def step(self, dt: float = 1.0) -> Window:
        """Advance one window (1 s by default) and return its Window."""
        if self.p.bus_voltage_mode == "bench_12v":
            return self._step_bench(dt)
        return self._step_compat(dt)

    def _step_compat(self, dt: float) -> Window:
        """The frozen compat_24v model: do not change (window hashes of ~31 test files and cited reports depend on it, RNG draw order included)."""
        p, rng = self.p, self.rng
        truth = self.truth
        if truth.clears_below_rpm is not None and self.setpoint < truth.clears_below_rpm:
            truth = GroundTruth()
            self.truth = truth

        tf = truth.fault
        ts = truth.severity if tf is not None else 0.0
        s_over = ts if tf is Hypothesis.OVERLOAD else 0.0
        s_cool = ts if tf is Hypothesis.COOLING_FAILURE else 0.0
        s_sup = ts if tf is Hypothesis.SUPPLY_VOLTAGE else 0.0
        s_imb = ts if tf is Hypothesis.IMBALANCE else 0.0
        s_loose = ts if tf is Hypothesis.LOOSENESS else 0.0
        s_sens = ts if tf is Hypothesis.SENSOR_FAULT else 0.0

        rpm = self.rpm
        cur_bus = self._last_cur
        duty = self._last_duty
        v_bus = self._last_v_bus
        pi_integ = self._pi_integ
        sp = self.setpoint
        driven = self.driven
        housing = self.housing
        ambient_c = self.ambient_c
        cur_off = self.current_off
        sp_eff = self._sp_eff

        tau_coast = p.tau_coast_s * (1.0 - 0.6 * s_over)
        if driven:
            rpm += (sp - rpm) / p.tau_drive_s * dt
        else:
            rpm -= rpm / tau_coast * dt
        if rpm < 0.0:
            rpm = 0.0
        load_cur = (self.load_torque_nm / max(p.kt_nm_per_a, 1e-4)) * 0.25 if self.load_torque_nm > 0.0 else 0.0
        extra_i = 1.2 * s_over + load_cur
        duty = (rpm / p.rpm_per_pct) * (1.0 + 0.25 * s_over + 0.15 * s_sup + 0.8 * self.load_torque_nm) if driven else 0.0
        cur_bus = (p.i_idle_a + p.i_per_pct_a * duty + extra_i + cur_off) if driven else 0.0
        v_bus = p.supply_v + self.supply_off - p.r_supply_ohm * cur_bus - 3.0 * s_sup
        cool = p.cool_per_s * self.cooling_factor * (1.0 - 0.7 * s_cool)
        housing += (p.heat_per_a2 * cur_bus * cur_bus - cool * (housing - ambient_c)) * dt
        sp_eff = sp if driven else rpm

        self.rpm = rpm
        self.housing = housing
        self._last_cur = cur_bus
        self._last_duty = duty
        self._last_v_bus = v_bus
        self._pi_integ = pi_integ
        self._sp_eff = sp_eff if driven else rpm
        self.t += dt

        rg = self.regime
        s_loose_eff = s_loose
        if s_loose_eff > 0.0 and rg.looseness_mode == "intermittent" and rng.rand() < 0.5:
            s_loose_eff = 0.0

        nm = rg.noise_mult * self.noise_scale
        r = rpm
        base1 = p.a1x * r * r
        v1 = base1 * (1.0 + 6.0 * s_imb)
        valid = True
        rpm_meas = r

        # Calibrated compat_24v vibration & electrical noise draws preserve exact C1-C6 baseline & fault distributions
        v2 = p.a2x_ratio * base1 + s_loose_eff * 1.2e-4 * r * (0.6 + 0.8 * rng.rand())
        v3 = p.a3x_ratio * base1 + s_loose_eff * 0.8e-4 * r * (0.6 + 0.8 * rng.rand())
        vhf = (p.vhf_floor if r > 50.0 else 0.0) + 0.020 * s_loose_eff + 0.006 * s_over
        v1 = self._noisy(v1)
        v2 = self._noisy(v2)
        v3 = self._noisy(v3)
        vhf = self._noisy(vhf)
        if self.vib_gain != 1.0:
            vg = self.vib_gain
            v1 *= vg; v2 *= vg; v3 *= vg; vhf *= vg
        floor = abs(rng.randn()) * p.noise_abs * nm
        rms = math.sqrt(v1 * v1 + v2 * v2 + v3 * v3 + vhf * vhf + floor * floor)
        if s_sens > 0.0:
            mode = rg.sensor_fault_mode
            if mode == "noisy_harmonics" and r > 50.0:
                v2 = v2 + s_sens * 1.2e-4 * 1500.0 * (0.6 + 0.8 * rng.rand())
                v3 = v3 + s_sens * 0.8e-4 * 1500.0 * (0.6 + 0.8 * rng.rand())
                vhf = vhf + 0.020 * s_sens
                rms = math.sqrt(v1 * v1 + v2 * v2 + v3 * v3 + vhf * vhf + floor * floor)
            elif mode == "intermittent":
                if rng.rand() < 0.4:
                    v1 = v2 = v3 = (0.05 + abs(rng.randn()) * 0.05) * (0.5 + s_sens)
                    vhf = 0.03
                    rms = math.sqrt(v1 * v1 * 3.0 + vhf * vhf)
            else:
                v1 = v2 = v3 = 0.05 * s_sens + abs(rng.randn()) * 0.01
                vhf = 0.02
                rms = math.sqrt(v1 * v1 * 3.0 + vhf * vhf)
        rpm_raw_noise = rng.randn() * 2.0 * nm if r > 0.0 else 0.0
        duty_raw_noise = rng.randn() * 0.2 * nm if driven else 0.0
        volt_raw_noise = rng.randn() * 0.03 * nm
        cur_raw_noise = rng.randn() * 0.02 * nm if driven else 0.0
        hous_raw_noise = rng.randn() * 0.03 * nm
        pwr_base = v_bus * cur_bus
        z10, z11, z12, z13, z14, z15 = self._aux_rng.standard_normal(6).tolist()
        # ADXL345 derived metrics: crest factor, peak, dominant freq, 3-axis sample with 1g gravity
        f1 = r * (1.0 / 60.0)
        vib_crest = 1.45 + 2.8 * s_loose_eff + 0.6 * s_over + 0.15 * abs(z10) * nm
        if s_sens > 0.0 and rg.sensor_fault_mode == "stuck":
            vib_crest = 1.41
        vib_peak = rms * vib_crest
        if r <= 5.0 and s_sens <= 0.0:
            vib_dom_freq = 0.0
        else:
            if v1 >= v2 and v1 >= v3 and v1 >= vhf:
                vib_dom_freq = f1
            elif v2 >= v3 and v2 >= vhf:
                vib_dom_freq = 2.0 * f1
            elif v3 >= vhf:
                vib_dom_freq = 3.0 * f1
            else:
                vib_dom_freq = 220.0

        sx = 1.0 if z11 >= 0.0 else -1.0
        sy = 1.0 if z12 >= 0.0 else -1.0
        sz = 1.0 if z13 >= 0.0 else -1.0
        ax = (0.65 * v1 + 0.35 * vhf) * sx + z11 * 0.004 * nm
        ay = (0.55 * v2 + 0.45 * v1) * sy + z12 * 0.004 * nm
        az_dyn = (0.45 * v3 + 0.40 * vhf) * sz + z13 * 0.004 * nm
        az = 1.0 + az_dyn
        accel_mag = math.sqrt(ax * ax + ay * ay + az * az)
        dyn_accel = math.sqrt(ax * ax + ay * ay + az_dyn * az_dyn)
        vib_spectrum = (floor, v1, v2, v3, 0.55 * v3, 0.45 * vhf, 0.75 * vhf, vhf)

        if self._any_dropout:
            drop = self.dropouts
            drop_hall = drop["hall"]
            drop_accel = drop["accel"]
            drop_temp = drop["temp"]
            drop_ina = drop["ina"]
            drop_mic = drop["acoustic"]
        else:
            drop_hall = drop_accel = drop_temp = drop_ina = drop_mic = False
        any_crit_drop = drop_hall or drop_accel or drop_temp or drop_ina
        if any_crit_drop:
            valid = False
        if drop_accel:
            v1 = v2 = v3 = vhf = rms = vib_peak = vib_dom_freq = ax = ay = az = accel_mag = dyn_accel = 0.0
            vib_crest = 1.0
            vib_spectrum = ()

        # INMP441 acoustic feature synthesis (uncalibrated dBFS, NEVER dB SPL)
        if drop_mic:
            sound_valid = False
            sound_quality = "SIMULATED_SENSOR_DROPOUT"
            sound_dbfs = -120.0
            sound_rms = 0.0
            sound_peak = 0.0
            sound_crest = 1.0
            sound_dom_freq = 0.0
            sound_centroid = 0.0
            b_low = b_mid = b_high = 0.0
            sound_clipping = False
        else:
            sound_valid = True
            rms_floor = 0.000631 * (1.0 + 0.08 * z14 * nm)
            speed_ratio = r * (1.0 / 1800.0)
            aero_rms = 0.0045 * (speed_ratio ** 1.6) if r > 20.0 else 0.0
            load_rms = 0.0025 * cur_bus if driven else 0.0
            fault_rms = 0.018 * s_loose_eff + 0.010 * s_over + 0.008 * s_imb * speed_ratio
            sound_rms = max(1e-5, abs(rms_floor) + aero_rms + load_rms + fault_rms + abs(z15) * 0.0004 * nm)
            sound_crest = 2.1 + 2.4 * s_loose_eff + 0.8 * s_over + 0.2 * abs(z14) * nm
            if self.sound_clipping_test:
                if sound_rms < 0.45:
                    sound_rms = 0.45
                if sound_crest < 2.6:
                    sound_crest = 2.6
            raw_peak = sound_rms * sound_crest
            sound_clipping = raw_peak >= 1.0
            sound_peak = 1.0 if sound_clipping else raw_peak
            sound_dbfs = max(-120.0, min(0.0, 20.0 * math.log10(sound_rms if sound_rms > 1e-6 else 1e-6)))
            sound_quality = "SIMULATED_CLIPPING" if sound_clipping else "SIMULATED_NOMINAL"
            if r <= 5.0 and not self.sound_clipping_test:
                sound_dom_freq = 95.0 + abs(z15) * 6.0 * nm
                sound_centroid = 340.0 + abs(z14) * 20.0 * nm
                b_low, b_mid, b_high = 65.0, 25.0, 10.0
            else:
                comm_f = 60.0 if f1 * 6.0 < 60.0 else f1 * 6.0
                sound_dom_freq = 480.0 + 40.0 * s_loose_eff if s_loose_eff > 0.25 else comm_f
                sound_centroid = 420.0 + 0.35 * r + 650.0 * s_loose_eff + 280.0 * s_over
                b_high = min(65.0, 12.0 + 0.012 * r + 28.0 * s_loose_eff + 12.0 * s_over)
                b_low = max(10.0, 48.0 - 0.008 * r - 18.0 * s_loose_eff)
                b_mid = max(5.0, 100.0 - b_low - b_high)

        rpm_out = 0.0 if drop_hall else (rpm_meas + rpm_raw_noise if r > 0.0 and valid else (0.0 if r == 0.0 else rpm_meas))
        duty_out = duty + duty_raw_noise if driven else 0.0
        volt_out = 0.0 if drop_ina else (v_bus + volt_raw_noise)
        cur_out = 0.0 if drop_ina else (cur_bus + cur_raw_noise)
        pwr_out = 0.0 if drop_ina else (pwr_base if pwr_base is not None else volt_out * cur_out)
        hous_out = 0.0 if drop_temp else (housing + hous_raw_noise)

        return Window(
            self.t, rpm_out, sp, driven, duty_out, volt_out, cur_out, pwr_out,
            hous_out, ambient_c, rms, v1, v2, v3, vhf, valid,
            Provenance.SIMULATED, 0.0,
            ax, ay, az, accel_mag, dyn_accel,
            vib_peak, vib_crest, vib_dom_freq,
            800.0, vib_spectrum,
            sound_dbfs, sound_rms, sound_peak, sound_crest,
            sound_dom_freq, sound_centroid,
            b_low, b_mid, b_high,
            sound_clipping, sound_valid, sound_quality,
            any_crit_drop or drop_mic, self.load_torque_nm,
        )

    def _noisy(self, x: float, mult: Optional[float] = None) -> float:
        m = (self.regime.noise_mult * self.noise_scale) if mult is None else mult
        randn = self.rng.randn
        return max(0.0, x * (1.0 + self.p.noise_rel * m * randn()) + 0.2 * self.p.noise_abs * m * randn() * (x > 0))

    def run(self, seconds: int) -> List[Window]:
        return [self.step(1.0) for _ in range(int(seconds))]


class SimPeripherals:
    """Strictly software-simulated virtual peripherals (RC522 RFID, 5 LEDs, SH1106 OLED, Buzzer).

    Never touches physical serial ports, firmware, or hardware audio. Every item is tagged SIMULATED.
    """

    DEFAULT_TAG_ID = "SIM-795860dc"
    DEFAULT_RFID_RPM = 1500.0

    def __init__(self, registered_tags: Optional[List[str]] = None) -> None:
        self.registered_tags = set(registered_tags or [self.DEFAULT_TAG_ID])
        self.events: Deque[Dict[str, Any]] = deque(maxlen=25)
        self.enrolling = False

    @staticmethod
    def _tag_hash(tag_id: str) -> str:
        return hashlib.sha256(tag_id.encode("utf-8")).hexdigest()[:12]

    def tap_rfid(
        self,
        sim: MotorSim,
        tag_id: str = DEFAULT_TAG_ID,
        authorized: Optional[bool] = None,
        estop: bool = False,
    ) -> Dict[str, Any]:
        """Simulate an isolated RC522 RFID tap. Registered tags toggle STOP <-> START 1500 RPM."""
        is_auth = (tag_id in self.registered_tags) if authorized is None else bool(authorized)
        now = time.time()
        tag_hash = self._tag_hash(tag_id)
        if estop:
            ev = {
                "event": "TAP",
                "tag_hash": tag_hash,
                "authorized": is_auth,
                "action": "DENIED",
                "reason": "estop_latched",
                "target_rpm": 0.0,
                "sim_t": sim.t,
                "received_unix": now,
                "provenance": "SIMULATED",
            }
            self.events.append(ev)
            return ev
        if not is_auth:
            ev = {
                "event": "TAP",
                "tag_hash": tag_hash,
                "authorized": False,
                "action": "DENIED",
                "reason": "unregistered_key",
                "target_rpm": 0.0,
                "sim_t": sim.t,
                "received_unix": now,
                "provenance": "SIMULATED",
            }
            self.events.append(ev)
            return ev

        if sim.setpoint > 0.0:
            sim.stop()
            action, target_rpm, reason = "STOP", 0.0, "rfid_toggle_stop"
        else:
            sim.set_setpoint(self.DEFAULT_RFID_RPM)
            action, target_rpm, reason = "START", self.DEFAULT_RFID_RPM, "rfid_toggle_start_1500"

        ev = {
            "event": "TAP",
            "tag_hash": tag_hash,
            "authorized": True,
            "action": action,
            "reason": reason,
            "target_rpm": target_rpm,
            "sim_t": sim.t,
            "received_unix": now,
            "provenance": "SIMULATED",
        }
        self.events.append(ev)
        return ev

    def sensor_leds(self, sim: MotorSim, w: Optional[Window]) -> List[int]:
        """Return 5 simulated sensor-health LEDs [Hall, DS18B20, ADXL345, INA219, INMP441] (1=healthy, 0=fault)."""
        d = sim.dropouts
        s_sens = sim._fault(Hypothesis.SENSOR_FAULT) > 0
        hall_ok = 0 if (d["hall"] or (w is not None and not w.valid and sim.rpm < 30.0 and s_sens)) else 1
        temp_ok = 0 if d["temp"] else 1
        accel_ok = 0 if (d["accel"] or s_sens) else 1
        ina_ok = 0 if d["ina"] else 1
        mic_ok = 0 if (d["acoustic"] or (w is not None and not w.sound_valid)) else 1
        return [hall_ok, temp_ok, accel_ok, ina_ok, mic_ok]

    def oled_lines(self, sim: MotorSim, w: Optional[Window], estop: bool, estop_reason: str) -> List[str]:
        """Reconstructed simulated SH1106 128x64 OLED lines (software-only)."""
        leds = self.sensor_leds(sim, w)
        drive = "ESTOP" if estop else ("RUN" if sim.setpoint > 0 else ("COAST" if sim.rpm > 5 else "IDLE"))
        rpm_s = f"{w.rpm:.0f}" if w is not None and w.valid else "n/a"
        t_s = f"{w.housing:.1f}C" if w is not None and not sim.dropouts["temp"] else "n/a"
        v_s = f"{w.voltage:.1f}V" if w is not None and not sim.dropouts["ina"] else "n/a"
        i_s = f"{w.current:.2f}A" if w is not None and not sim.dropouts["ina"] else "n/a"
        line4 = f"TRIP:{estop_reason[:12]}" if estop and estop_reason else f"SNS:{sum(leds)}/5 SIM"
        return [
            f"TORQVA SIM [{drive}]",
            f"RPM:{rpm_s} SP:{sim.setpoint:.0f}",
            f"{t_s} {v_s} {i_s}",
            line4,
        ]

    def buzzer_state(self, sim: MotorSim, w: Optional[Window], estop: bool, estop_reason: str) -> Dict[str, Any]:
        """Virtual buzzer status JSON only (active on simulated fault/trip; never emits browser or host audio)."""
        leds = self.sensor_leds(sim, w)
        if estop or sim.rpm >= OVERSPEED_PROTECT_RPM:
            active, pattern, reason = True, "ESTOP_ALARM", estop_reason or ("OVERSPEED_PROTECT" if sim.rpm >= OVERSPEED_PROTECT_RPM else "ESTOP")
        elif sim.rpm > NOMINAL_RPM_MAX:
            active, pattern, reason = True, "OVERSPEED_WARN", f"rpm_{sim.rpm:.0f}_above_{NOMINAL_RPM_MAX:.0f}"
        elif any(x == 0 for x in leds):
            active, pattern, reason = True, "SENSOR_FAULT_CHIRP", "simulated_sensor_fault"
        elif sim.truth.fault is not None and sim.truth.severity >= 0.7:
            active, pattern, reason = True, "FAULT_WARN", f"simulated_{sim.truth.fault.value}"
        else:
            active, pattern, reason = False, "NONE", "idle"
        return {
            "active": active,
            "pattern": pattern,
            "reason": reason,
            "audio_played": False,
            "provenance": "SIMULATED",
        }

    def snapshot(self, sim: MotorSim, w: Optional[Window], estop: bool = False, estop_reason: str = "") -> Dict[str, Any]:
        leds = self.sensor_leds(sim, w)
        op_class = (
            w.severity_classification(safety_state="EMERGENCY_STOP" if estop else None, stop_reason=estop_reason)
            if w is not None
            else classify_operating_severity(
                rpm=sim.rpm,
                requested_rpm=sim.setpoint if sim.setpoint > 0 else None,
                drive_on=sim.setpoint > 0,
                safety_state="EMERGENCY_STOP" if estop else None,
                stop_reason=estop_reason,
                online=True,
            )
        )
        return {
            "provenance": "SIMULATED",
            "operating_envelope": operating_envelope_dict(),
            "operating_classification": op_class,
            "rfid": {
                "health": 1,
                "reader_status": "SIMULATED_ONLINE",
                "events": list(self.events),
                "keys": {
                    "count": len(self.registered_tags),
                    "enrolling": self.enrolling,
                    "stale": False,
                    "default_tag_id": self.DEFAULT_TAG_ID,
                },
            },
            "sensor_health_leds": leds,
            "sensor_health_map": {
                "hall": bool(leds[0]),
                "ds18b20": bool(leds[1]),
                "adxl345": bool(leds[2]),
                "ina219": bool(leds[3]),
                "inmp441": bool(leds[4]),
            },
            "oled": {
                "reconstructed": True,
                "lines": self.oled_lines(sim, w, estop, estop_reason),
                "provenance": "SIMULATED",
            },
            "buzzer": self.buzzer_state(sim, w, estop, estop_reason),
        }


# ---------- ground-truth action outcomes (the simulator knows what would really happen) ----------
def rollout(sim: MotorSim, action: str, horizon_s: int, target_rpm: float = 0.0) -> List[Window]:
    """Run an independent copy of `sim` under an action and return what would actually be measured."""
    f = sim.fork()
    if action == "STOP":
        f.stop()
    elif action == "REDUCE_SPEED":
        f.set_setpoint(target_rpm)
    elif action != "CONTINUE_MONITORING":
        raise ValueError(action)
    return f.run(horizon_s)
