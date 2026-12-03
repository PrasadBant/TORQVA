"""Deterministic physics-informed motor simulator with ground truth. Everything produced here is provenance=SIMULATED.

Models an RS-775 brushed DC motor + BTS7960 H-bridge bench rig (electro-mechanical 4-substep dynamics,
PI speed control, supply bus sag, RC thermal heating/cooling, ADXL345 3-axis/order vibration, and
INMP441 uncalibrated dBFS acoustic features). Results obtained here are SIMULATED and must never be
mixed with MEASURED physical device data.
"""
from __future__ import annotations

import copy
import hashlib
import math
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Deque, Dict, List, Optional, Tuple

import numpy as np

from torqva.models.schemas import Hypothesis, Provenance
from torqva.telemetry.device_state import (
    NOMINAL_RPM_MAX,
    OVERSPEED_PROTECT_RPM,
    OVERSPEED_WARN_RPM,
    REGULAR_RPM_MAX,
    classify_operating_severity,
    operating_envelope_dict,
)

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
    nominal_voltage_v: float = 12.0      # Bench DC supply open-circuit nominal (V)
    ra_ohm: float = 0.65                 # Armature winding resistance (ohm)
    ke_v_per_krpm: float = 3.2           # Back-EMF constant (V per 1000 rpm)
    kt_nm_per_a: float = 0.0305          # Torque constant (N*m per A)
    inertia_kg_m2: float = 0.00018       # Rotor inertia (kg*m^2)
    disc_inertia_kg_m2: float = 0.00072  # Bench load/imbalance disc inertia (kg*m^2)
    viscous_b: float = 0.00025           # Viscous bearing damping (N*m*s/rad)
    coulomb_nm: float = 0.015            # Coulomb brush/bearing friction torque (N*m)
    load_torque_nm: float = 0.0          # External shaft load torque (N*m)
    r_th_c_per_w: float = 3.8            # Housing-to-ambient thermal resistance (degC/W)
    c_th_j_per_c: float = 55.0           # Housing lumped thermal capacitance (J/degC)
    cooling_factor: float = 1.0          # Convective cooling multiplier (1.0 = nominal)
    noise_scale: float = 1.0             # Global measurement noise scale multiplier
    pi_kp: float = 0.035                 # Closed-loop PI proportional gain (% duty per rpm error)
    pi_ki: float = 0.018                 # Closed-loop PI integral gain (% duty per rpm*s)
    hall_ppr: int = 4                    # Hall sensor pulses per shaft revolution
    supply_sag_ohm: float = 0.12         # Supply bus internal/wiring sag resistance (ohm)
    bus_voltage_mode: str = "compat_24v" # "compat_24v" (default C1-C6 compat) | "bench_12v" (12V bench)

    @classmethod
    def assumptions(cls) -> Dict[str, Any]:
        """Explicit modelling assumptions & uncalibrated bench constants (always SIMULATED)."""
        d = cls()
        return {
            "provenance": "SIMULATED",
            "motor_model": "RS-775 12V brushed DC motor + BTS7960 H-bridge + bench inertia disc",
            "calibrated_to_physical_rig": False,
            "bus_voltage_mode": d.bus_voltage_mode,
            "electrical": {
                "nominal_voltage_v": d.nominal_voltage_v,
                "compat_supply_v": d.supply_v,
                "ra_ohm": d.ra_ohm,
                "ke_v_per_krpm": d.ke_v_per_krpm,
                "kt_nm_per_a": d.kt_nm_per_a,
                "supply_sag_ohm": d.supply_sag_ohm,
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
                "hall_low_speed_stall_rpm": 30.0,
                "substeps_per_1s_step": 4,
            },
            "thermal": {
                "ambient_c": d.ambient_c,
                "r_th_c_per_w": d.r_th_c_per_w,
                "c_th_j_per_c": d.c_th_j_per_c,
                "cooling_factor": d.cooling_factor,
                "model": "RC network heated by copper (I^2*Ra) + core/friction power",
            },
            "sensors": {
                "adxl345": "800 Hz simulated 3-axis accelerometer (+1g Z gravity) + 1x/2x/3x orders + VHF + crest factor",
                "inmp441": "Uncalibrated digital full-scale (dBFS, NOT dB SPL); idle floor -64 dBFS; clips at peak >= 1.0",
                "hall": "4 PPR speed quantization; <30 rpm stalls/invalid when sensor fault is active",
            },
            "caveat": "Simulation assumptions only; do not treat as calibrated physical measurements.",
        }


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
    load_torque_nm: float = 0.0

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

    def _nominal_bus_v(self) -> float:
        p = self.p
        if p.bus_voltage_mode == "bench_12v":
            return p.nominal_voltage_v
        return p.supply_v

    # ---------- control & mid-run interactive setters ----------
    def set_setpoint(self, rpm: float) -> None:
        self.setpoint = max(0.0, float(rpm))
        self.driven = self.setpoint > 0

    def stop(self) -> None:
        self.setpoint = 0.0
        self.driven = False        # coast; no active braking
        self._pi_integ = 0.0

    def inject(self, fault: Optional[Hypothesis], severity: float = 0.0, clears_below_rpm: Optional[float] = None) -> None:
        self.truth = GroundTruth(fault, severity if fault else 0.0, clears_below_rpm if fault else None)

    def set_load_torque(self, nm: float) -> None:
        """Adjust external shaft load torque (N*m) mid-run."""
        self.load_torque_nm = max(0.0, float(nm))

    def set_ambient(self, temp_c: float) -> None:
        """Adjust ambient temperature (degC) mid-run."""
        self.ambient_c = float(temp_c)

    def set_cooling(self, factor: float) -> None:
        """Adjust convective cooling multiplier mid-run (>= 0.05)."""
        self.cooling_factor = max(0.05, float(factor))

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

    def fork(self) -> "MotorSim":
        """Independent copy (state + RNG) for counterfactual ground-truth rollouts."""
        return copy.deepcopy(self)

    # ---------- physics ----------
    def _fault(self, h: Hypothesis) -> float:
        return self.truth.severity if self.truth.fault == h else 0.0

    def step(self, dt: float = 1.0) -> Window:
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

        # Pre-compute electro-mechanical constants in __init__ or local scope
        ra = p.ra_ohm if p.ra_ohm > 1e-4 else 1e-4
        kt = p.kt_nm_per_a if p.kt_nm_per_a > 1e-6 else 1e-6
        ke_si = p.ke_v_per_krpm / (1000.0 * _TWO_PI_OVER_60)
        j_eff = p.inertia_kg_m2 + p.disc_inertia_kg_m2
        if j_eff < 1e-5:
            j_eff = 1e-5
        inv_j = 1.0 / j_eff
        inv_ra = 1.0 / ra
        v_nom_base = (p.nominal_voltage_v if p.bus_voltage_mode == "bench_12v" else p.supply_v) + self.supply_off
        sag_ohm = p.supply_sag_ohm if p.supply_sag_ohm > 0.0 else 0.0
        t_load_ext = self.load_torque_nm + 0.035 * s_over

        r_th = p.r_th_c_per_w if p.r_th_c_per_w > 0.1 else 0.1
        c_th = p.c_th_j_per_c if p.c_th_j_per_c > 1.0 else 1.0
        cool_eff = self.cooling_factor * (1.0 - 0.7 * s_cool)
        if cool_eff < 0.03:
            cool_eff = 0.03
        cool_over_rth = cool_eff / r_th
        inv_cth = 1.0 / c_th

        h = dt * 0.25
        rpm = self.rpm
        cur_bus = self._last_cur
        duty = self._last_duty
        v_bus = self._last_v_bus
        pi_integ = self._pi_integ
        sp = self.setpoint
        driven = self.driven
        coulomb_nm = p.coulomb_nm
        viscous_b = p.viscous_b
        damp = (viscous_b + kt * ke_si * inv_ra) * inv_j
        b_over_j = viscous_b * inv_j
        damp_den = 1.0 + damp * h
        coast_den = 1.0 + b_over_j * h
        v_drop_fault = 3.0 * s_sup
        housing = self.housing
        ambient_c = self.ambient_c
        pi_kp, pi_ki = p.pi_kp, p.pi_ki
        cur_off = self.current_off

        # 4 internal semi-implicit electro-mechanical + RC thermal substeps for bench_12v,
        # or calibrated legacy electro-mechanical + thermal dynamics in compat_24v mode.
        sp_eff = self._sp_eff
        if p.bus_voltage_mode != "bench_12v":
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
        else:
            v_ff_const = ke_si * (sp * _TWO_PI_OVER_60) + ra * (coulomb_nm + viscous_b * (sp * _TWO_PI_OVER_60) + t_load_ext) / kt
            for _ in range(4):
                omega = rpm * _TWO_PI_OVER_60
                v_bus = v_nom_base - cur_bus * sag_ohm - v_drop_fault
                if v_bus < 0.5:
                    v_bus = 0.5
                if driven and sp > 0.0:
                    if sp_eff < sp:
                        sp_eff = min(sp, sp_eff + 450.0 * h)
                        omega_sp_eff = sp_eff * _TWO_PI_OVER_60
                        v_ff = ke_si * omega_sp_eff + ra * (coulomb_nm + viscous_b * omega_sp_eff + t_load_ext) / kt
                    elif sp_eff > sp:
                        sp_eff = max(sp, sp_eff - 450.0 * h)
                        omega_sp_eff = sp_eff * _TWO_PI_OVER_60
                        v_ff = ke_si * omega_sp_eff + ra * (coulomb_nm + viscous_b * omega_sp_eff + t_load_ext) / kt
                    else:
                        v_ff = v_ff_const
                    err = sp_eff - rpm
                    if abs(sp - sp_eff) < 1.0 and abs(err) < 0.10 * max(sp, 100.0):
                        pi_integ += pi_ki * err * h
                        if pi_integ < -25.0:
                            pi_integ = -25.0
                        elif pi_integ > 40.0:
                            pi_integ = 40.0
                    elif abs(sp - sp_eff) >= 1.0:
                        pi_integ = 0.0
                    else:
                        pi_integ *= 0.75
                    scale_v = 12.0 / (v_bus if v_bus > 1.0 else 1.0)
                    duty = v_ff / (v_bus if v_bus > 1.0 else 1.0) * 100.0 + (pi_kp * err + pi_integ) * scale_v
                    if duty < 0.0:
                        duty = 0.0
                    elif duty > 100.0:
                        duty = 100.0
                    v_term = v_bus * (duty * 0.01)
                    stall_torque = kt * v_term * inv_ra
                    t_coul = coulomb_nm if (omega > 0.05 or stall_torque > coulomb_nm + t_load_ext) else 0.0
                    drive_acc = (stall_torque - t_coul - t_load_ext) * inv_j
                    omega_new = (omega + drive_acc * h) / damp_den
                    if omega_new < 0.0:
                        omega_new = 0.0
                    i_a = (v_term - ke_si * omega_new) * inv_ra
                    if i_a <= 0.0:
                        i_a = 0.0
                        omega_new = (omega - (coulomb_nm + t_load_ext) * inv_j * h) / coast_den
                        if omega_new < 0.0:
                            omega_new = 0.0
                    cur_bus = max(0.0, 0.62 * i_a + cur_off)
                else:
                    duty = 0.0
                    pi_integ = 0.0
                    i_a = 0.0
                    cur_bus = 0.0
                    t_coul = coulomb_nm if omega > 0.05 else 0.0
                    omega_new = (omega - (t_coul + t_load_ext) * inv_j * h) / coast_den
                    if omega_new < 0.0:
                        omega_new = 0.0
                rpm = omega_new * _SIXTY_OVER_TWO_PI
                i_therm = cur_bus / 0.62 if cur_bus > 0.0 else 0.0
                p_heat = i_therm * i_therm * (ra + 0.18)
                housing += ((p_heat - (housing - ambient_c) * cool_over_rth) * inv_cth) * h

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

        if p.bus_voltage_mode != "bench_12v":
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
        else:
            z0, z1, z2, z3, z4, z5, z6, z7, z8, z9, z10, z11, z12, z13, z14, z15 = rng.standard_normal(16).tolist()
            az10, az11, az12, az13 = self._aux_rng.standard_normal(4).tolist()
            u2, u3 = rng.rand(2).tolist()
            v2 = p.a2x_ratio * base1 + s_loose_eff * 1.2e-4 * r * (0.6 + 0.8 * u2) + s_over * 0.012
            v3 = p.a3x_ratio * base1 + s_loose_eff * 0.8e-4 * r * (0.6 + 0.8 * u3)
            vhf = (p.vhf_floor if r > 50.0 else 0.0) + 0.020 * s_loose_eff + 0.008 * s_over
            rel_m = p.noise_rel * nm
            abs_m = 0.2 * p.noise_abs * nm
            if v1 > 0.0:
                v1 = max(0.0, v1 * (1.0 + rel_m * z0) + abs_m * z1)
            if v2 > 0.0:
                v2 = max(0.0, v2 * (1.0 + rel_m * z2) + abs_m * z3)
            if v3 > 0.0:
                v3 = max(0.0, v3 * (1.0 + rel_m * z4) + abs_m * z5)
            if vhf > 0.0:
                vhf = max(0.0, vhf * (1.0 + rel_m * z6) + abs_m * z7)
            if self.vib_gain != 1.0:
                vg = self.vib_gain
                v1 *= vg; v2 *= vg; v3 *= vg; vhf *= vg
            floor = abs(z8) * p.noise_abs * nm
            rms = math.sqrt(v1 * v1 + v2 * v2 + v3 * v3 + vhf * vhf + floor * floor)
            hall_q = 60.0 / max(1, p.hall_ppr) / max(dt, 0.1)
            if 0.0 < r < 30.0:
                if s_sens > 0.0:
                    rpm_meas = 0.0
                    valid = False
                elif hall_q > 0.0:
                    rpm_meas = round(r / hall_q) * hall_q
            if s_sens > 0.0:
                mode = rg.sensor_fault_mode
                if mode == "noisy_harmonics" and r > 50.0:
                    us0, us1 = rng.rand(2).tolist()
                    v2 += s_sens * 1.2e-4 * 1500.0 * (0.6 + 0.8 * us0)
                    v3 += s_sens * 0.8e-4 * 1500.0 * (0.6 + 0.8 * us1)
                    vhf += 0.020 * s_sens
                    rms = math.sqrt(v1 * v1 + v2 * v2 + v3 * v3 + vhf * vhf + floor * floor)
                elif mode == "intermittent":
                    if rng.rand() < 0.4:
                        v1 = v2 = v3 = (0.05 + abs(z9) * 0.05) * (0.5 + s_sens)
                        vhf = 0.03
                        rms = math.sqrt(v1 * v1 * 3.0 + vhf * vhf)
                else:
                    v1 = v2 = v3 = 0.05 * s_sens + abs(z9) * 0.01
                    vhf = 0.02
                    rms = math.sqrt(v1 * v1 * 3.0 + vhf * vhf)
            rpm_raw_noise = z9 * 2.0 * nm if r > 0.0 and valid else 0.0
            duty_raw_noise = z10 * 0.2 * nm if driven else 0.0
            volt_raw_noise = z11 * 0.03 * nm
            cur_raw_noise = z12 * 0.02 * nm if driven else 0.0
            hous_raw_noise = z13 * 0.03 * nm
            pwr_base = None
            z10, z11, z12, z13 = az10, az11, az12, az13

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
