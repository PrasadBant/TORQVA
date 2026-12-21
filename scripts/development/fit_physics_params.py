"""Least-squares fit of the bench_12v motor/supply parameters to the rig observations recorded in
docs/reports/physical_validation/MOTOR_CALIBRATION_AND_20V_PROFILE_REPORT.md (sections 3, 6 and finding ZX-039).

This is a fit to a handful of steady-state operating points. It is NOT a calibration of the rig. Run: python scripts/development/fit_physics_params.py
Pure analysis: no hardware, no backend data written. Dev-time only (uses scipy; the simulator itself does not).

Model (steady state, Kt = Ke in SI):  i = (Tc + B w) / Ke ;  V_term = D * V_bus = Ke w + Ra i ;  V_bus = Vs - Rp * D * i
"""
from __future__ import annotations

import json
import math

import numpy as np
from scipy.optimize import brentq, least_squares

VS_OPEN_CIRCUIT = 13.4        # report ZX-039: bus "peaks near 13.4 V unloaded" (fixed, not fitted)
RPM2W = math.pi / 30.0

# MEASURED bands (report section 3 table, post-fix 12 V runs): (rpm, applied duty fraction, V_bus)
BANDS = [(1171.0, 0.343, 12.77), (1481.0, 0.419, 12.37), (1769.0, 0.528, 12.12), (2152.0, 0.700, 11.54), (2358.0, 0.978, 9.38)]
# ZX-039 supply sag pairs (I_bus A, V_bus V); also (0, 13.4) which defines Vs
SAG = [(0.8, 11.5), (1.6, 9.4)]
# FF table (firmware/src/main.cpp): duty at v_nom 12 V -> required terminal voltage 0.12*duty. 1182..2400 were exercised on the rig; 3000 was never demonstrated (extrapolated).
FF_MEASURED = [(1182.0, 34.13), (1514.0, 42.89), (1802.0, 55.27), (1908.0, 58.81), (2400.0, 75.50)]
FF_EXTRAPOLATED = [(3000.0, 95.50)]


def vterm_required(p, rpm):
    ke, ra, tc, b, _rp = p
    w = rpm * RPM2W
    return ke * w + ra * (tc + b * w) / ke


def steady_rpm(p, duty):
    ke, ra, tc, b, rp = p

    def f(w):
        i = (tc + b * w) / ke
        return duty * (VS_OPEN_CIRCUIT - rp * duty * i) - ke * w - ra * i
    return brentq(f, 0.0, 600.0) / RPM2W


def bus_voltage(p, rpm, duty):
    ke, _ra, tc, b, rp = p
    w = rpm * RPM2W
    return VS_OPEN_CIRCUIT - rp * duty * (tc + b * w) / ke


def residuals(p):
    ke, ra, tc, b, rp = p
    r = []
    for rpm, d, vb in BANDS:
        r.append((steady_rpm(p, d) - rpm) / 40.0)                 # speed at the measured duty, 40 rpm scale
        r.append((bus_voltage(p, rpm, d) - vb) / 0.15)            # bus voltage, 0.15 V scale
    for ib, vb in SAG:
        r.append((VS_OPEN_CIRCUIT - rp * ib - vb) / 0.15)
    for rpm, duty in FF_MEASURED:
        r.append((vterm_required(p, rpm) - 0.12 * duty) / 0.3)    # looser: table duty includes PI trim history
    return np.array(r)


def main():
    # Ra is NOT identifiable from steady-state points (it only enters as Ra*Tc/Ke and Ra*B/Ke, so it trades off against Tc and B and ran to its
    # bound in a free fit). Coulomb torque likewise ran to its lower bound (steady points at speed barely constrain it; it matters at breakaway only).
    # Both are held at their repository defaults (0.65 ohm, 0.015 N*m); Ke, B and the supply-path resistance are fitted.
    RA_FIXED, TC_FIXED = 0.65, 0.015
    def wrap(q):
        return residuals(np.array([q[0], RA_FIXED, TC_FIXED, q[1], q[2]]))
    x0 = np.array([0.0306, 0.00025, 2.4])
    lo = np.array([0.020, 0.0, 1.5])
    hi = np.array([0.045, 5e-4, 3.5])
    sol = least_squares(wrap, x0, bounds=(lo, hi), x_scale=[0.01, 1e-4, 1.0])
    p = np.array([sol.x[0], RA_FIXED, TC_FIXED, sol.x[1], sol.x[2]])
    out = {"ke_si_v_s_per_rad": p[0], "ke_v_per_krpm": p[0] * 1000.0 * RPM2W, "ra_ohm": p[1], "coulomb_nm": p[2], "viscous_b": p[3], "supply_path_ohm": p[4],
           "supply_open_circuit_v_fixed": VS_OPEN_CIRCUIT, "cost": sol.cost, "rms_scaled_residual": float(np.sqrt(np.mean(sol.fun ** 2)))}
    res = []
    for rpm, d, vb in BANDS:
        res.append({"point": f"band {rpm:.0f} rpm @ {d*100:.1f} %", "rpm_pred": steady_rpm(p, d), "rpm_meas": rpm, "vbus_pred": bus_voltage(p, rpm, d), "vbus_meas": vb})
    for ib, vb in SAG:
        res.append({"point": f"sag I_bus={ib} A", "vbus_pred": VS_OPEN_CIRCUIT - p[4] * ib, "vbus_meas": vb})
    for rpm, duty in FF_MEASURED + FF_EXTRAPOLATED:
        res.append({"point": f"FF table {rpm:.0f} rpm", "vterm_pred": vterm_required(p, rpm), "vterm_table": 0.12 * duty,
                    "extrapolated": (rpm, duty) in FF_EXTRAPOLATED})
    out["points"] = res
    print(json.dumps(out, indent=2, default=float))


if __name__ == "__main__":
    main()
