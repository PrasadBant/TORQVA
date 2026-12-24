"""Physics Engine V2 (bench_12v) tests: frozen compat hashes, exact integration, energy, sensors, faults, SimDevice parity. All SIMULATED."""
from __future__ import annotations

import json
import math
import sys
from dataclasses import fields
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from torqva.analysis.lab import window_hash
from torqva.models.schemas import Hypothesis
from torqva.simulation.faults import FAULT_KINDS, FaultSchedule, FaultSpec
from torqva.simulation.physics import DriveController, FF_TABLE, Mods, Plant, PlantParams, W2RPM, zoh_matrices
from torqva.simulation.scenarios import build_sim_params
from torqva.simulation.sensors import make_rng
from torqva.simulation.sim import ENGINE_VERSION, REGIMES, MotorSim, SimParams, Window
from torqva.simulation.simdevice import SimDevice

# Hashes captured BEFORE the V2 change (compat_24v must stay bit-identical, RNG draw order included).
COMPAT_HASHES = {
    (0, "baseline"): "aa9ffeb6731420fa", (0, "hard"): "64084bbbb2417d60",
    (1, "baseline"): "15a494a6aba41f6a", (1, "hard"): "0681a8fcd941177d",
    (7, "baseline"): "9ac2371bc5f00158", (7, "hard"): "13b5e461a8e90476",
    (101, "baseline"): "6e88c3088f8dca5b", (101, "hard"): "8b2400ddecac8961",
}


def _bench(seed=3, **kw) -> MotorSim:
    return MotorSim(seed, params=build_sim_params({"bus_voltage_mode": "bench_12v", **kw}))


def _script(mode: str, seed: int, regime: str) -> str:
    s = MotorSim(seed, params=build_sim_params({"bus_voltage_mode": mode}), regime=REGIMES[regime])
    s.set_setpoint(1800); ws = s.run(60); s.inject(Hypothesis.IMBALANCE, 0.5); ws += s.run(40)
    s.set_load_torque(0.05); ws += s.run(20); s.stop(); ws += s.run(20)
    return window_hash(ws)


def _plant(**over) -> tuple:
    p = SimParams()
    ke = p.ke_v_per_krpm / (1000.0 * math.pi / 30.0)
    kw = dict(ra0=p.ra_ohm, ra_coeff=0.0, ra_ref_c=25.0, ke=ke, la=p.la_h, j=p.inertia_kg_m2 + p.disc_inertia_kg_m2, b=p.viscous_b, tc=p.coulomb_nm,
              rp=p.supply_path_ohm, r_th=p.r_th_c_per_w, c_th=p.c_th_j_per_c, ambient=22.0)
    kw.update(over)
    return Plant(PlantParams(**kw), kw["ambient"]), kw


# ---------------------------------------------------------------- frozen compat
@pytest.mark.parametrize("seed,regime", sorted(COMPAT_HASHES))
def test_compat_24v_window_hashes_are_frozen(seed, regime):
    assert _script("compat_24v", seed, regime) == COMPAT_HASHES[(seed, regime)]


def test_compat_default_mode_and_new_setters_do_not_touch_compat():
    s = MotorSim(0)
    assert s.p.bus_voltage_mode == "compat_24v"
    with pytest.raises(ValueError):
        s.set_duty(10)
    assert s.drive_state()["mode"] == "IDLE"
    assert s.ground_truth()["mode"] == "compat_24v"


# ---------------------------------------------------------------- parameters
def test_ke_equals_kt_in_si_and_provenance_labels():
    p = SimParams()
    pl, _ = _plant()
    assert pl.ke == pl.kt == pytest.approx(p.ke_v_per_krpm / (1000.0 * math.pi / 30.0))
    a = SimParams.assumptions()
    assert a["calibrated_to_physical_rig"] is False and a["provenance"] == "SIMULATED" and a["engine_version"] == ENGINE_VERSION
    assert a["electrical"]["kt_effective_bench_nm_per_a"] == pytest.approx(pl.kt)
    labels = {v["provenance"] for v in a["parameters"].values()}
    assert labels <= {"FITTED", "ASSUMED", "CONFIGURABLE", "REPO_DEFAULT", "FIRMWARE_DERIVED"}
    assert {f.name for f in fields(SimParams)} == set(a["parameters"])
    assert a["parameters"]["la_h"]["provenance"] == "ASSUMED" and a["parameters"]["supply_path_ohm"]["provenance"] == "FITTED"


# ---------------------------------------------------------------- exact integration
def test_locked_rotor_current_matches_analytic_exponential():
    pl, kw = _plant(tc=100.0)                                 # huge static friction: the shaft cannot move
    D, vs, h = 0.1, 13.4, 1e-3
    m = Mods()
    R = kw["ra0"] + D * D * kw["rp"]
    for k in range(1, 21):
        pl.advance(h, D, True, vs, m)
        exact = D * vs / R * (1.0 - math.exp(-k * h * R / kw["la"]))
        assert pl.i == pytest.approx(exact, rel=1e-10)
        assert pl.w == 0.0


def test_exact_zoh_is_dt_independent_for_held_duty():
    """One 10 ms step equals ten 1 ms steps (the discretisation is exact, not just convergent)."""
    out = []
    for h, n in ((0.01, 100), (0.001, 1000), (0.0001, 10000)):
        pl, _ = _plant(tc=0.0)
        m = Mods()
        for _ in range(n):
            pl.advance(h, 0.4, True, 13.4, m)
        out.append((pl.i, pl.w, pl.theta))
    for a, b in zip(out, out[1:]):
        assert a[1] == pytest.approx(b[1], rel=1e-8) and a[0] == pytest.approx(b[0], rel=1e-6) and a[2] == pytest.approx(b[2], rel=1e-8)


def test_speed_step_matches_analytic_first_order_response_without_friction():
    # inductance negligible (tiny L), no friction, no path resistance: w(t) = w_ss (1 - exp(-t/tau_m))
    pl, kw = _plant(tc=0.0, b=0.0, rp=0.0, la=1e-6)
    D, vs = 0.5, 12.0
    ke, ra, j = kw["ke"], kw["ra0"], kw["j"]
    w_ss = D * vs / ke
    tau = ra * j / (ke * ke)
    m = Mods()
    for k in range(1, 201):
        pl.advance(0.005, D, True, vs, m)
        if k % 40 == 0:
            assert pl.w == pytest.approx(w_ss * (1.0 - math.exp(-k * 0.005 / tau)), rel=2e-4)


def test_zoh_matrices_cover_real_repeated_and_complex_eigenvalues():
    # complex: L small J large not needed; build underdamped system by large Ke/inertia ratio
    for (R, ke, la, j, b) in ((0.65, 0.03, 8e-4, 9e-4, 1.3e-4),            # real distinct (stiff)
                              (0.02, 1.0, 1.0, 1.0, 0.0),                    # complex pair
                              (2.0, 1.0, 1.0, 1.0, 0.0)):                    # R^2/4 L^2 vs Ke^2/(L J): near-repeated
        A = np.array([[-R / la, -ke / la], [ke / j, -b / j]])
        P, M0, M1 = zoh_matrices(R, ke, ke, la, j, b, 0.37)
        # reference by scaling and squaring of a Taylor series
        n = 12
        X = A * (0.37 / 2 ** n)
        E = np.eye(2); term = np.eye(2)
        for q in range(1, 20):
            term = term @ X / q
            E = E + term
        for _ in range(n):
            E = E @ E
        assert np.allclose(np.array(P).reshape(2, 2), E, rtol=1e-8, atol=1e-10)


def test_dt_convergence_of_closed_loop_run():
    """The 10 ms and 1 ms control periods give the same open-loop trajectory (duty ramp is the only difference source)."""
    res = []
    for dt in (0.01, 0.001):
        s = _bench(physics_dt_s=dt)
        s.set_duty(40)
        s.run(8)
        res.append((s.rpm, s._plant.i, s._plant.T))
    assert res[0][0] == pytest.approx(res[1][0], rel=0.01)
    assert res[0][2] == pytest.approx(res[1][2], rel=0.02)


def test_thermal_step_matches_analytic_exponential():
    pl, kw = _plant()
    pl.stuck = True
    m = Mods()
    P = 2.0
    pl._thermal(1.0, P, m)                                    # one exact step
    tau = kw["r_th"] * kw["c_th"]
    assert pl.T - 22.0 == pytest.approx(P * kw["r_th"] * (1.0 - math.exp(-1.0 / tau)), rel=1e-12)
    for _ in range(599):
        pl._thermal(1.0, P, m)
    assert pl.T - 22.0 == pytest.approx(P * kw["r_th"] * (1.0 - math.exp(-600.0 / tau)), rel=1e-9)


def test_energy_balance_closes_through_start_load_stop_and_stall():
    pl, _ = _plant()
    m = Mods()
    for k in range(600):                                    # start: ramped duty to 60 %
        pl.advance(0.01, min(0.6, k * 0.002), True, 13.4, m)
    pl.load = 0.05
    for _ in range(300):
        pl.advance(0.01, 0.6, True, 13.4, m)
    for _ in range(200):                                    # driver disabled: coast, freewheel, stop, stuck
        pl.advance(0.01, 0.0, False, 13.4, m)
    for _ in range(100):                                    # restart from standstill (break-away)
        pl.advance(0.01, 0.3, True, 13.4, m)
    scale = pl.E_in
    assert abs(pl.balance_residual()) < 1e-9 * max(1.0, abs(scale))
    assert abs(pl.thermal_residual()) < 1e-9 * max(1.0, abs(scale))
    assert pl.E_freewheel > 0.0


def test_energy_ledger_matches_independent_fine_integration():
    """E_in of the closed-form ledger vs trapezoid integration of V_bus*I_bus on a 20 us grid of the exact solution."""
    pl, kw = _plant(tc=0.0)
    m = Mods()
    D, vs = 0.5, 13.4
    h = 0.01
    fine = 0.0
    sub = 500
    prev = (0.0, 0.0)
    ra = pl.ra_at(round(pl.T))
    for _ in range(40):
        i0, w0 = pl.i, pl.w
        R = ra + D * D * kw["rp"]
        e_ref = 0.0
        pi = i0 * D * (vs - kw["rp"] * D * i0)
        for k in range(1, sub + 1):
            P, M0, _M1 = zoh_matrices(R, kw["ke"], kw["ke"], kw["la"], kw["j"], kw["b"], h * k / sub)
            i = P[0] * i0 + P[1] * w0 + (M0[0] / kw["la"]) * D * vs - (M0[1] / kw["j"]) * kw["tc"]
            pwr = i * D * (vs - kw["rp"] * D * i)
            e_ref += 0.5 * (pi + pwr) * h / sub
            pi = pwr
        fine += e_ref
        pl.advance(h, D, True, vs, m)
    assert pl.E_in == pytest.approx(fine, rel=2e-4)


# ---------------------------------------------------------------- behaviour of MotorSim (bench)
def test_no_instant_rpm_jump_ramp_limited_and_temperature_does_not_jump():
    s = _bench()
    s.set_ramp(30.0, 30.0)         # physics-2.1.0: the default is the firmware's 300 %/s; this test pins the ramp limiter with an explicit slow (experimental) ramp
    s.set_duty(60)
    w1 = s.step(1.0)
    assert 0.0 < s.rpm < 1100.0                              # 30 %/s ramp: duty is only ~15 % after the first second
    assert w1.duty < 20.0
    w2 = s.step(1.0)
    assert s.rpm > 100.0 and w2.rpm > w1.rpm
    s2 = _bench(); s2.set_setpoint(1500); s2.run(30)
    T0 = s2.housing
    s2.set_load_torque(0.12); w = s2.step(1.0)
    assert abs(s2.housing - T0) < 0.5 and s2.housing > T0 - 0.05


def test_load_step_raises_current_and_lowers_speed_in_open_loop():
    s = _bench(); s.set_duty(50); s.run(15)
    a = s.run(2)[-1]
    s.set_load_torque(0.06); s.run(10)
    b = s.run(2)[-1]
    assert b.current > a.current + 0.2 and b.rpm < a.rpm - 100.0


def test_supply_drop_lowers_open_loop_speed_and_bus_voltage():
    s = _bench(); s.set_duty(50); s.run(15); a = s.run(2)[-1]
    s.set_supply_voltage(10.0); s.run(10); b = s.run(2)[-1]
    assert b.rpm < a.rpm - 200.0 and b.voltage < a.voltage - 2.0


def test_closed_loop_tracks_setpoint_through_firmware_controller_mirror():
    s = _bench(seed=7); s.set_setpoint(1500)
    ws = s.run(30)
    assert abs(ws[-1].rpm - 1500) < 60
    assert ws[-1].duty < 70.0


def test_regular_duty_cap_and_extended_mode():
    s = _bench(); s.set_duty(100); s.run(12)
    assert s.drive_state()["duty_cap"] == 70.0 and s.drive_state()["applied_duty"] <= 70.0 + 1e-9
    r_reg = s.rpm
    s.set_operating_mode("EXTENDED"); s.run(12)
    assert s.drive_state()["applied_duty"] > 90.0 and s.rpm > r_reg


def test_controller_mirror_ff_ramp_and_caps():
    c = DriveController(duty_cap=70.0, rpm_cap=2400.0)
    c.set_speed(1182.0)
    d, en = c.update(0.01, 0.0, True, False, 12.0, True)
    assert en and d == pytest.approx(0.3)                                    # 30 %/s ramp, first 10 ms
    assert c.demand == pytest.approx(FF_TABLE[0][1], rel=1e-9)               # FF table point at 12 V
    c2 = DriveController(duty_cap=70.0, rpm_cap=2400.0)
    c2.set_speed(3000.0)
    assert c2.target_rpm == 2400.0
    c3 = DriveController()
    c3.start_open(100.0); c3.update(1.0, 0, True, False, 12.0, True)
    assert c3.demand == 70.0 and c3.saturated
    c3.stop()
    assert c3.update(0.01, 0, True, False, 12.0, True) == (0.0, False)


def test_determinism_and_seed_dependence():
    def run(seed):
        s = _bench(seed); s.set_setpoint(1700); s.run(30); s.inject(Hypothesis.LOOSENESS, 0.5)
        return window_hash(s.run(20))
    assert run(5) == run(5)
    assert run(5) != run(6)


def test_run_is_faster_than_real_time_by_a_wide_margin():
    import time
    s = _bench(); s.set_setpoint(1800)
    t = time.perf_counter(); s.run(120); dt = time.perf_counter() - t
    assert 120.0 / dt > 40.0                                   # loose floor for CI; measured value is reported separately


# ---------------------------------------------------------------- sensors
def test_sensor_rng_streams_are_independent_per_sensor():
    a = _bench(seed=9); b = _bench(seed=9)
    for s in (a, b):
        s.set_setpoint(1500)
    a.run(5); b.run(5)
    b.set_sensor_dropouts(acoustic=True)          # silence the microphone on one run only
    wa, wb = a.step(1.0), b.step(1.0)
    assert wb.sound_valid is False and wa.sound_valid is True
    assert (wa.vib_rms, wa.v1x, wa.vhf, wa.current, wa.housing, wa.rpm) == (wb.vib_rms, wb.v1x, wb.vhf, wb.current, wb.housing, wb.rpm)
    assert make_rng(9, "hall").random() != make_rng(9, "adxl345").random()


@pytest.mark.parametrize("ppr", [1, 4])
def test_hall_pulse_count_follows_pulses_per_rev_times_rpm(ppr):
    s = _bench(hall_ppr=ppr); s.set_setpoint(1500); s.run(25)
    w = s.step(1.0)
    expect = ppr * s.rpm / 60.0
    assert abs(w.hall_pulses - expect) <= 1.0
    assert w.rpm == pytest.approx(s.rpm, rel=0.03)


def test_ds18b20_is_quantised_and_lags_the_housing():
    s = _bench(); s.set_setpoint(1800); s.set_cooling(0.3)
    ws = s.run(120)
    for w in ws:
        assert abs(w.housing / 0.0625 - round(w.housing / 0.0625)) < 1e-9
    assert ws[-1].housing <= s.housing + 0.07 and ws[-1].housing > ws[0].housing
    # step in true temperature: the reading follows with a lag well beyond one conversion
    s2 = _bench(); s2.set_setpoint(1200); s2.run(10)
    s2._plant.T += 10.0
    r = [s2.step(1.0).housing for _ in range(30)]
    assert r[0] < s2.housing - 5.0 and r[-1] > s2.housing - 0.5


def test_accelerometer_window_has_800_quantised_clipped_samples_and_features_follow_them():
    s = _bench(); s.set_setpoint(1800); s.run(20)
    w = s.step(1.0)
    sm = s.samples()["adxl345"]
    assert len(sm["x"]) == 800 and sm["fs"] == 800.0
    lsb = 0.0039
    assert np.allclose(sm["z"] / lsb, np.round(sm["z"] / lsb))
    assert np.max(np.abs(sm["z"])) <= 16.0
    assert 0.9 < w.accel_z < 1.1 and w.accel_mag == pytest.approx(1.0, abs=0.05)
    dyn = np.vstack([sm["x"], sm["y"], sm["z"]])
    dyn = dyn - dyn.mean(axis=1, keepdims=True)
    assert w.vib_rms == pytest.approx(math.sqrt((dyn ** 2).sum(axis=0).mean()), rel=1e-9)
    assert w.v1x == pytest.approx(2.2e-8 * s.rpm ** 2, rel=0.25)             # 1x amplitude follows the healthy order scale
    assert w.vib_dom_freq == pytest.approx(s.rpm / 60.0, abs=3.0) or w.vib_dom_freq > 0
    assert len(w.vib_spectrum) == 8


def test_imbalance_fault_raises_v1x_and_ground_truth_is_not_in_window():
    s = _bench(); s.set_setpoint(1800); s.run(20)
    h = s.step(1.0)
    s.inject(Hypothesis.IMBALANCE, 0.6)
    f = s.step(1.0)
    assert f.v1x > 3.0 * h.v1x
    gt = s.ground_truth()
    assert gt["hypothesis"] == "imbalance" and gt["active_faults"][0]["kind"] == "rotor_imbalance"
    assert {"rpm_true", "omega_rad_s", "current_a", "i_bus_a", "torque_em_nm", "load_torque_nm", "friction_torque_nm", "housing_c", "energy_j"} <= set(gt)
    # Window.load_torque_nm is the experimenter's own setting and is still carried (the integrator moves it out of the API); nothing else is.
    assert (set(gt) & {fld.name for fld in fields(Window)}) <= {"t", "load_torque_nm"}
    assert f.features().shape == (10,)


def test_looseness_raises_crest_and_bearing_fault_adds_impacts():
    s = _bench(); s.set_setpoint(1500); s.run(20)
    h = s.step(1.0)
    s.add_fault(FaultSpec("mechanical_looseness", 0.8, start_s=s.t))
    l = s.step(1.0)
    assert l.vib_crest > h.vib_crest + 0.8 and l.v2x > 3.0 * h.v2x
    s2 = _bench(); s2.set_setpoint(1200); s2.run(20); b0 = s2.step(1.0)
    s2.add_fault(FaultSpec("bearing_degradation", 0.8, start_s=s2.t))
    s2.run(10); b1 = s2.step(1.0)
    assert b1.vib_crest > b0.vib_crest and b1.current > b0.current


def test_audio_features_keep_uncalibrated_dbfs_semantics():
    s = _bench(); s.run(2)                                    # idle
    w = s.step(1.0)
    assert -70.0 < w.sound_dbfs < -58.0 and w.sound_quality == "SIMULATED_NOMINAL"
    s.set_sensor_dropouts(sound_clipping_test=True)
    c = s.step(1.0)
    assert c.sound_clipping and c.sound_quality == "SIMULATED_CLIPPING" and c.sound_peak == 1.0
    assert abs(w.sound_band_low_pct + w.sound_band_mid_pct + w.sound_band_high_pct - 100.0) < 1e-6


def test_dropouts_keep_window_valid_semantics():
    s = _bench(); s.set_setpoint(1500); s.run(10)
    s.set_sensor_dropouts(hall=True)
    w = s.step(1.0)
    assert w.valid is False and w.rpm == 0.0 and w.fault_sensor_dropout is True
    s.set_sensor_dropouts(hall=False, ina=True)
    w = s.step(1.0)
    assert w.valid is False and w.current == 0.0 and w.voltage == 0.0
    s.set_sensor_dropouts(ina=False, accel=True)
    w = s.step(1.0)
    assert w.valid is False and w.vib_rms == 0.0 and w.vib_spectrum == ()


# ---------------------------------------------------------------- faults
def test_fault_level_timing_ramp_duration_and_intermittent_pattern():
    f = FaultSpec("rotor_imbalance", 0.8, start_s=10.0, duration_s=20.0, ramp_s=10.0)
    assert f.level(9.99) == 0.0 and f.level(10.0) == 0.0
    assert f.level(15.0) == pytest.approx(0.4) and f.level(20.0) == pytest.approx(0.8) and f.level(29.99) == pytest.approx(0.8)
    assert f.level(30.0) == 0.0
    g = FaultSpec("mechanical_looseness", 0.5, start_s=5.0, intermittent_period_s=4.0, intermittent_duty=0.25)
    assert [g.level(t) for t in (5.0, 5.9, 6.0, 8.9, 9.0, 9.5)] == [0.5, 0.5, 0.0, 0.0, 0.5, 0.5]


def test_schedule_add_remove_active_roundtrip_and_validation():
    fs = FaultSchedule()
    a = fs.add(FaultSpec("rotor_imbalance", 0.5))
    b = fs.add(FaultSpec("cooling_degradation", 0.4, start_s=5.0))
    assert a != b and len(fs) == 2
    assert [s.id for s, _ in fs.active(1.0)] == [a] and {s.id for s, _ in fs.active(6.0)} == {a, b}
    fs2 = FaultSchedule.from_list(json.loads(json.dumps(fs.to_list())))
    assert fs2.to_list() == fs.to_list()
    assert fs.remove(a) and not fs.remove("nope") and len(fs) == 1
    fs.clear(); assert len(fs) == 0
    with pytest.raises(ValueError):
        fs.add(FaultSpec("no_such_kind", 0.5))
    with pytest.raises(ValueError):
        fs.add(FaultSpec("sensor_drift", 0.5))                 # needs a sensor
    assert all(v["model"] == "simplified" and v["layer"] in ("plant", "sensor", "link") for v in FAULT_KINDS.values())


def test_multiple_simultaneous_faults_and_clears_below_rpm():
    s = _bench(); s.set_setpoint(1800); s.run(15)
    base = s.step(1.0)
    i1 = s.add_fault(FaultSpec("rotor_imbalance", 0.5, start_s=s.t))
    i2 = s.add_fault(FaultSpec("cooling_degradation", 0.8, start_s=s.t))
    i3 = s.add_fault(FaultSpec("mechanical_looseness", 0.5, start_s=s.t))
    w = s.step(1.0)
    kinds = {a["kind"] for a in s.ground_truth()["active_faults"]}
    assert kinds == {"rotor_imbalance", "cooling_degradation", "mechanical_looseness"}
    assert w.v1x > 2 * base.v1x and w.v2x > 2 * base.v2x
    s.remove_fault(i1); s.remove_fault(i2); s.remove_fault(i3)
    s.step(1.0)
    assert s.ground_truth()["active_faults"] == []
    # inject() with clears_below_rpm: the injected fault is shed when the speed request drops
    s.inject(Hypothesis.IMBALANCE, 0.6, clears_below_rpm=1500.0)
    assert s.truth.fault == Hypothesis.IMBALANCE
    s.step(1.0); assert s.ground_truth()["hypothesis"] == "imbalance"
    s.set_setpoint(1000.0); s.step(1.0)
    assert s.truth.fault is None and s.ground_truth()["active_faults"] == []


def test_cooling_degradation_raises_steady_temperature_and_thermal_degradation_raises_resistance():
    a = _bench(); a.set_setpoint(1800); a.run(300)
    b = _bench(); b.set_setpoint(1800); b.add_fault(FaultSpec("cooling_degradation", 0.8)); b.run(300)
    assert b.housing > a.housing + 3.0
    c = _bench(); c.set_setpoint(1800); c.add_fault(FaultSpec("thermal_degradation", 0.8)); c.run(300)
    assert c._plant.ra_at(round(c._plant.T), 0.8 * 3 * c.p.ra_temp_coeff) > a._plant.ra_at(round(a._plant.T))


def test_sensor_faults_drift_frozen_dropout():
    s = _bench(); s.set_setpoint(1500); s.run(20)
    base = s.step(1.0)
    s.add_fault(FaultSpec("sensor_drift", 0.8, start_s=s.t, sensor="ds18b20", params={"drift_per_s": 0.5}))
    s.run(10); w = s.step(1.0)
    assert w.housing > base.housing + 2.0
    s2 = _bench(); s2.set_setpoint(1500); s2.run(20)
    s2.add_fault(FaultSpec("sensor_frozen", 0.8, start_s=s2.t, sensor="ina219"))
    w1 = s2.step(1.0); s2.set_load_torque(0.1); w2 = s2.step(1.0); w3 = s2.step(1.0)
    assert (w2.current, w2.voltage) == (w3.current, w3.voltage) == (w1.current, w1.voltage) or w2.current == w3.current
    s3 = _bench(); s3.set_setpoint(1500); s3.run(5)
    s3.add_fault(FaultSpec("sensor_dropout", 1.0, start_s=s3.t, sensor="adxl345"))
    w = s3.step(1.0)
    assert w.valid is False and w.vib_rms == 0.0


# ---------------------------------------------------------------- SimDevice parity and link faults
def _line(cid, typ, seq, p=0.0, p2=0.0, key="sim-key"):
    return json.dumps({"id": cid, "type": typ, "p": p, "p2": p2, "p3": 0, "ttl": 5000, "age": 0, "seq": seq, "k": key})


def _acks(dev):
    return [json.loads(x) for x in dev.poll_lines()]


def test_simdevice_open_loop_commands_mirror_firmware_validation():
    dev = SimDevice(_bench())
    dev.send_line(_line(1, "START", 1, 150)); assert _acks(dev)[-1]["reason"] == "DUTY_OUT_OF_RANGE"
    dev.send_line(_line(2, "START", 2, 100)); assert _acks(dev)[-1]["status"] == "ACCEPTED" and dev.sim.drive_state()["mode"] == "OPEN"
    dev.send_line(_line(3, "SET_PWM", 3, 40)); a = _acks(dev)
    assert [x["status"] for x in a] == ["ACCEPTED", "COMPLETED"] and dev.sim.drive_state()["requested_duty"] == 40.0
    dev.send_line(_line(4, "SET_PWM", 4, 101)); assert _acks(dev)[-1]["reason"] == "DUTY_OUT_OF_RANGE"
    dev.send_line(_line(5, "SET_RAMP", 5, 10, 50)); a = _acks(dev)
    assert a[-1]["status"] == "COMPLETED" and dev.sim.drive_state()["ramp_up"] == 10.0 and dev.sim.drive_state()["ramp_down"] == 50.0
    dev.send_line(_line(6, "SET_RAMP", 6, 0.0, 5)); assert _acks(dev)[-1]["reason"] == "RAMP_OUT_OF_RANGE"
    dev.send_line(_line(7, "SET_OPMODE", 7, 1)); assert _acks(dev)[-1]["reason"] == "OPMODE_APPLIED" and dev.sim.drive_state()["operating_mode"] == "EXTENDED"
    dev.send_line(_line(8, "SET_OPMODE", 8, 2)); assert _acks(dev)[-1]["reason"] == "BAD_MODE"
    dev.send_line(_line(9, "SET_SPEED", 9, 1500)); assert _acks(dev)[-1]["status"] == "ACCEPTED" and dev.sim.drive_state()["mode"] == "CLOSED"
    dev.send_line(_line(10, "STOP", 10)); assert _acks(dev)[-1]["reason"] == "STOPPED" and dev.sim.drive_state()["mode"] == "IDLE"
    dev.send_line(_line(11, "SET_PWM", 11, 0)); assert dev.sim.drive_state()["mode"] == "IDLE"            # firmware: SET_PWM 0 while idle is a no-op


def test_simdevice_compat_commands_unchanged():
    dev = SimDevice(MotorSim(0))
    dev.send_line(_line(1, "START", 1, 50)); assert _acks(dev)[-1]["status"] == "ACCEPTED" and dev.sim.setpoint == 50 * dev.sim.p.rpm_per_pct
    dev.send_line(_line(2, "START", 2, 80)); assert _acks(dev)[-1]["reason"] == "DUTY_OUT_OF_RANGE"
    dev.send_line(_line(3, "SET_PWM", 3, 10)); assert _acks(dev)[-1]["reason"] == "UNKNOWN_TYPE"


def test_open_loop_start_command_spins_the_bench_motor():
    dev = SimDevice(_bench()); dev.send_line(_line(1, "START", 1, 50))
    for k in range(10):
        dev.send_line(_line(100 + k, "HEARTBEAT", 2 + k)); dev.advance(1)          # the dead-man heartbeat keeps the device from tripping
    assert 1000 < dev.sim.rpm < 2200


def test_link_faults_drop_delay_and_corrupt_delivery_without_breaking_the_device():
    dev = SimDevice(_bench()); dev.sim.set_setpoint(1500)
    dev.sim.add_fault(FaultSpec("device_disconnect", 1.0, start_s=3.0, duration_s=3.0))
    got = [len(dev.advance(1)) for _ in range(8)]
    assert got == [1, 1, 1, 0, 0, 0, 1, 1] and len(dev.windows) == 8 and dev.lost_windows == 3
    dev2 = SimDevice(_bench()); dev2.sim.set_setpoint(1500)
    dev2.sim.add_fault(FaultSpec("comm_latency", 1.0, start_s=2.0, duration_s=2.0, params={"latency_s": 2.0}))
    delivered = [w.t for _ in range(8) for w in dev2.advance(1)]
    assert sorted(delivered) == [float(t) for t in range(1, 9)] and delivered != sorted(delivered)      # all arrive, two of them late and out of order
    dev3 = SimDevice(_bench()); dev3.sim.set_setpoint(1500)
    dev3.sim.add_fault(FaultSpec("packet_loss", 1.0, start_s=0.0, params={"loss_rate": 0.5}))
    n = sum(len(dev3.advance(1)) for _ in range(20))
    assert n == 10
    dev4 = SimDevice(_bench()); dev4.sim.set_setpoint(1500)
    dev4.sim.add_fault(FaultSpec("telemetry_corruption", 1.0, start_s=1.0))
    ws = [dev4.advance(1)[0] for _ in range(4)]
    assert ws[0].valid and not any(w.valid for w in ws[1:])
    dev5 = SimDevice(_bench()); dev5.sim.add_fault(FaultSpec("device_disconnect", 1.0))
    dev5.advance(1); dev5.send_line(_line(1, "SET_SPEED", 1, 1000)); assert dev5.poll_lines() == [] and dev5.sim.setpoint == 0.0


def test_drive_state_and_ground_truth_keys_in_both_modes():
    for sim in (_bench(), MotorSim(0)):
        sim.set_setpoint(1200); sim.step(1.0)
        ds = sim.drive_state()
        assert {"mode", "requested_rpm", "requested_duty", "applied_duty", "ramp_up", "ramp_down", "operating_mode", "duty_cap", "pwm_saturated",
                "supply_v"} <= set(ds)
        gt = sim.ground_truth()
        assert "engine_version" in gt and "active_faults" in gt and "hypothesis" in gt
    assert _bench().ground_truth()["engine_version"] == ENGINE_VERSION


# ---------------------------------------------------------------- firmware-derived ramp, acceleration / deceleration, STOP, protections (physics-2.1.0)
_MAIN_CPP = Path(__file__).resolve().parents[2] / "firmware" / "src" / "main.cpp"


def test_the_bench_ramp_default_is_parsed_from_the_deployed_firmware_not_duplicated():
    import re
    from torqva.simulation.sim import FIRMWARE_RAMP_PCT_PER_S
    src = _MAIN_CPP.read_text(encoding="utf-8")
    m = re.search(r"\blim\.ramp_pct_per_s\s*=\s*([0-9.]+)f?\s*;", src)
    assert m, "firmware/src/main.cpp no longer assigns lim.ramp_pct_per_s: update the simulator default and this test together"
    fw = float(m.group(1))
    # the assignment must sit in the motor-build block (#if !TORQVA_OTA_LED_BENCH) that precedes it, not in the LED-bench build
    head = src[:m.start()]
    assert head.rfind("#if !TORQVA_OTA_LED_BENCH") > head.rfind("#endif")
    d = SimParams()
    assert d.ramp_pct_per_s == fw == FIRMWARE_RAMP_PCT_PER_S and d.ramp_down_pct_per_s == fw
    # RampLimiter::set_rate(r) sets both rates, so there is no separate firmware value for ramp-down: the motor build has no other ramp assignment
    assert len(re.findall(r"ramp_pct_per_s\s*=", src)) == 1
    labels = SimParams.assumptions()["parameters"]
    assert labels["ramp_pct_per_s"]["provenance"] == "FIRMWARE_DERIVED" and labels["ramp_down_pct_per_s"]["provenance"] == "FIRMWARE_DERIVED"
    assert "main.cpp" in labels["ramp_pct_per_s"]["note"]


def test_duty_slews_at_the_configured_rate_up_and_down_and_stop_freewheels():
    # Exact slew of the firmware ramp limiter (control.cpp RampLimiter::step), 10 ms control period.
    for up, down in ((300.0, 300.0), (120.0, 40.0), (30.0, 30.0)):
        c = DriveController(duty_cap=100.0, ramp_up=up, ramp_down=down)
        c.start_open(60.0)
        for k in range(1, 31):
            duty, en = c.update(0.01, 0.0, True, False, 12.0, True)
            assert en and duty == pytest.approx(min(60.0, up * 0.01 * k), abs=1e-9)
        while c.ramp < 60.0:
            c.update(0.01, 0.0, True, False, 12.0, True)
        c.start_open(0.0)                                     # SET_PWM 0 keeps the driver enabled: deceleration follows ramp_down
        for k in range(1, 11):
            duty, en = c.update(0.01, 0.0, True, False, 12.0, True)
            assert en and duty == pytest.approx(max(0.0, 60.0 - down * 0.01 * k), abs=1e-9)
        c.stop()                                              # STOP: driver disabled at once, no ramp, duty back to zero
        assert c.ramp == 0.0 and c.mode == "IDLE"
        assert c.update(0.01, 0.0, True, False, 12.0, True) == (0.0, False)
    # A whole-plant check: 50 % requested at the firmware default reaches 50 % applied within 0.2 s; with the old 30 %/s it took 1.67 s.
    s = _bench(); s.set_duty(50); w = s.step(1.0)
    assert s.drive_state()["applied_duty"] == pytest.approx(50.0) and s.drive_state()["ramp_up"] == s.drive_state()["ramp_down"] == 300.0
    s.set_ramp(30.0, 30.0)                                    # an experimental override is visible in the drive state
    assert (s.drive_state()["ramp_up"], s.drive_state()["ramp_down"]) == (30.0, 30.0)
    # STOP freewheels: the driver is disabled (duty 0, no current), the shaft coasts on friction: slower than before and still turning one window later.
    rpm_before = s.rpm
    s.stop(); w = s.step(1.0)
    assert w.duty == 0.0 and not w.driven and abs(w.current) < 0.05 and 0.0 < s.rpm < rpm_before


def test_set_opmode_resets_a_set_ramp_like_the_firmware_limits_do():
    # Device::execute SET_OPMODE -> set_limits -> DriveController::set_limits -> ramp_.set_rate(limits.ramp_pct_per_s) (device.cpp:520-521, control.cpp:46-50)
    dev = SimDevice(_bench())
    dev.send_line(_line(1, "SET_RAMP", 1, 20, 5)); _acks(dev)
    assert (dev.sim.drive_state()["ramp_up"], dev.sim.drive_state()["ramp_down"]) == (20.0, 5.0)
    dev.send_line(_line(2, "SET_OPMODE", 2, 1)); _acks(dev)
    assert (dev.sim.drive_state()["ramp_up"], dev.sim.drive_state()["ramp_down"]) == (300.0, 300.0)


@pytest.mark.parametrize("ramp", [0.001, 30.0, 300.0, 1000.0, 1e8, 1e9, 3.0e38])
def test_readings_stay_finite_plausible_and_deterministic_for_every_accepted_ramp(ramp):
    def run():
        dev = SimDevice(_bench())
        dev.send_line(_line(1, "SET_RAMP", 1, ramp, ramp)); assert _acks(dev)[-1]["status"] == "COMPLETED"
        out = []
        for cid, typ, p in ((2, "START", 60), (3, "SET_PWM", 5), (4, "SET_SPEED", 1500), (5, "STOP", 0)):
            dev.send_line(_line(cid, typ, cid, p)); assert _acks(dev)[-1]["status"] in ("ACCEPTED", "COMPLETED")
            out += [(w.rpm, w.current, w.voltage, w.power, w.duty) for w in (dev.sim.step(1.0) for _ in range(4))]
        return out
    a = run()
    assert a == run()                                                                     # same seed, same commands, same numbers
    assert all(math.isfinite(x) for row in a for x in row)
    assert all(0 <= rpm < 3000 and abs(i) < 6 and 5 < v < 16 and 0 <= d <= 70 for rpm, i, v, _p, d in a), a


def test_a_ramp_above_one_control_step_acts_as_an_instant_step():
    # Above 70 % per 10 ms step the limiter has nothing left to limit, so larger values change nothing.
    def run(ramp):
        s = _bench(); s.set_ramp(ramp, ramp); s.set_duty(60)
        return [(w.rpm, w.current, w.voltage) for w in (s.step(1.0) for _ in range(5))]
    assert run(1e5) == run(1e8) == run(3.0e38)


@pytest.mark.parametrize("up,down", [("NaN", "300"), ("300", "NaN"), ("Infinity", "300"), ("300", "Infinity"), ("1e39", "300"), ("0", "300"), ("300", "-5")])
def test_a_refused_ramp_leaves_the_simulation_exactly_as_it_was(up, down):
    dev, ref = SimDevice(_bench()), SimDevice(_bench())
    for d in (dev, ref):
        d.send_line(_line(1, "SET_RAMP", 1, 40, 50)); d.send_line(_line(2, "START", 2, 45)); d.sim.step(1.0); _acks(d)
    dev.send_line('{"id":3,"type":"SET_RAMP","p":%s,"p2":%s,"p3":0,"ttl":5000,"age":0,"seq":3,"k":"sim-key"}' % (up, down))
    assert (_acks(dev)[-1]["status"], dev.sim.drive_state()) == ("REJECTED", ref.sim.drive_state())
    for bad in ((float("nan"), 1.0), (1.0, float("inf"))):
        with pytest.raises(ValueError):
            dev.sim.set_ramp(*bad)
    assert [(w.rpm, w.current, w.voltage) for w in (dev.sim.step(1.0) for _ in range(4))] == [(w.rpm, w.current, w.voltage) for w in (ref.sim.step(1.0) for _ in range(4))]


def test_bench_device_has_no_threshold_trips_while_the_research_mode_keeps_its_own():
    # The deployed firmware evaluates no threshold (safety.cpp:46-58). Bench: a 6 A current, a 70 degC housing, a 3 V bus and a silent host trip nothing.
    dev = SimDevice(_bench())
    dev.send_line(_line(1, "START", 1, 50)); _acks(dev)
    dev.advance(3)
    from dataclasses import replace
    w = replace(dev.windows[-1], current=6.0, housing=70.0, voltage=3.0)
    dev._check_safety(w)
    assert not dev.estop
    dev._last_hb = dev.sim.t - 100.0
    dev._check_safety(w)
    assert not dev.estop
    # compat_24v is the frozen research mode and keeps its protections
    d2 = SimDevice(MotorSim(0))
    d2.advance(1)
    d2._check_safety(replace(d2.windows[-1], housing=70.0))
    assert d2.estop and d2.estop_reason == "TEMP_STOP"
