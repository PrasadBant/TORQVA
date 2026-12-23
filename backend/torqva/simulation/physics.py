"""Physics Engine V2 plant, drive-controller mirror and energy ledger for the bench_12v mode (SIMULATED).

Equations (docs/architecture/SIMULATION_ENGINE.md section 2), shaft speed w (rad/s) >= 0 always:

    L di/dt = D*Vs - R_eff*i - Ke*w          R_eff = R_a(T) + D^2 * R_path     (averaged synchronous H-bridge, V_bus = Vs - R_path*D*i)
    J dw/dt = Kt*i - B*w - T_c - T_load      while w > 0 (Kt == Ke in SI)
    C_th dT/dt = P_loss - (T - T_amb)/R_th   P_loss = i^2 R_a + B w^2 + T_c w (+ freewheel energy)

Integration: for a held duty the (i, w) system is linear, so each control period is advanced with the EXACT zero-order-hold solution. The 2x2
matrix exponential is closed-form (Cayley-Hamilton: exp(At) = e^{st}[cosh(qt) I + sinh(qt)/q (A - sI)], real-distinct, repeated and complex
eigenvalues are all covered by one formula with the cosh/cos/series branch). Phi, the input responses, the exact shaft-angle advance
(integral of w) and the energy integrals are cached per (quantised duty, temperature bin, friction factors).

Events inside a step: a downward zero crossing of w is located by bisection on the exact solution, after which the shaft is "stuck" (static
friction: it stays stopped while Kt*i <= T_c + T_load) and the locked-rotor current evolves as i(t) = i_ss + (i0 - i_ss) exp(-R t / L); break-away
is detected in closed form. T_load is a dissipative load: it opposes rotation and adds to static friction (it never drives the shaft backwards).

Driver: enabled = averaged synchronous bridge. The current may reverse (regeneration while decelerating under drive); the supply path is
assumed bidirectional (the bus voltage rises above Vs by R_path*|I_bus| and E_in can be negative). Enabled with duty 0 is a dynamic brake.
Disabled (STOP) = freewheel: the inductor current is taken to zero within the step (L/R ~ 1 ms << 10 ms; its energy 0.5 L i^2 is booked as
E_freewheel) and the shaft coasts on friction only (closed-form decay, no impulse from the freewheel current).

Energy: the integrals of i^2, w^2 and i*w over each step follow from three exact identities of the ODEs (electrical energy, mechanical energy
and the d(i*w)/dt balance), solved as a 3x3 linear system whose matrix depends only on the cache key. The ledger therefore needs no
quadrature; tests compare it against an independent fine-step integration.

Not mirrored from the firmware controller: the 20 V profile, hall-unconfirmed qualification, the standstill/stall protections (those live in
SimDevice._check_safety), the 10-point table cap. See `DriveController`.
"""
from __future__ import annotations

import math
from typing import Dict, List, Optional, Tuple

import numpy as np

RPM2W = math.pi / 30.0
W2RPM = 30.0 / math.pi

# ---- firmware constants mirrored from firmware/src/main.cpp and firmware/lib/torqva_core/safety/torqva_limits.h (REPO_DEFAULT) ----
FF_TABLE: Tuple[Tuple[float, float], ...] = ((1182.0, 34.13), (1514.0, 42.89), (1802.0, 55.27), (1908.0, 58.81), (2400.0, 75.50), (3000.0, 95.50))
FW = dict(kp=0.008, ki=0.024, v_nom=12.0, v_comp_min=6.0, vs_min=0.45, vs_max=1.6, max_trim=50.0, db_pct=0.004, db_min=3.0, db_max=12.0,
          db_hyst_frac=0.5, max_pulse_dt=0.35, startup_no_pulse=0.25)
DUTY_LEVELS = 1024.0     # 10-bit PWM resolution (LEDC): applied duty is quantised to 1/1024


# --------------------------------------------------------------------------------------------------------------------------------------
# exact 2x2 zero-order-hold machinery
# --------------------------------------------------------------------------------------------------------------------------------------
def _exp_terms(a11: float, a12: float, a21: float, a22: float, t: float) -> Tuple[float, float]:
    """Return (e^{st} cosh(qt), e^{st} sinh(qt)/q) so that exp(At) = ECH I + ESH (A - sI). Evaluated as sums of the two eigen-exponentials so
    it cannot overflow for stiff systems (both eigenvalues are <= 0)."""
    s = 0.5 * (a11 + a22)
    q2 = (0.5 * (a11 - a22)) ** 2 + a12 * a21
    x = q2 * t * t
    if abs(x) < 1e-8:
        e = math.exp(s * t)
        return e * (1.0 + 0.5 * x), e * t * (1.0 + x / 6.0)
    if q2 > 0.0:
        q = math.sqrt(q2)
        ep = math.exp((s + q) * t)
        em = math.exp((s - q) * t)
        return 0.5 * (ep + em), 0.5 * (ep - em) / q
    k = math.sqrt(-q2)
    e = math.exp(s * t)
    return e * math.cos(k * t), e * math.sin(k * t) / k


def zoh_matrices(R: float, ke: float, kt: float, la: float, j: float, b: float, t: float):
    """Exact ZOH data for A = [[-R/L, -Ke/L], [Kt/J, -B/J]] over duration t.

    Returns (Phi(4), M0(4), M1(4)) as flat row-major tuples with M0 = int_0^t exp(As) ds and M1 = int_0^t M0(s) ds.
    """
    a11, a12, a21, a22 = -R / la, -ke / la, kt / j, -b / j
    ech, esh = _exp_terms(a11, a12, a21, a22, t)
    s = 0.5 * (a11 + a22)
    p11 = ech + esh * (a11 - s); p12 = esh * a12
    p21 = esh * a21;             p22 = ech + esh * (a22 - s)
    det = a11 * a22 - a12 * a21
    i11, i12, i21, i22 = a22 / det, -a12 / det, -a21 / det, a11 / det          # A^-1
    # M0 = A^-1 (Phi - I)
    d11, d12, d21, d22 = p11 - 1.0, p12, p21, p22 - 1.0
    m11 = i11 * d11 + i12 * d21; m12 = i11 * d12 + i12 * d22
    m21 = i21 * d11 + i22 * d21; m22 = i21 * d12 + i22 * d22
    # M1 = A^-1 (M0 - t I)
    e11, e12, e21, e22 = m11 - t, m12, m21, m22 - t
    n11 = i11 * e11 + i12 * e21; n12 = i11 * e12 + i12 * e22
    n21 = i21 * e11 + i22 * e21; n22 = i21 * e12 + i22 * e22
    return (p11, p12, p21, p22), (m11, m12, m21, m22), (n11, n12, n21, n22)


class _Entry:
    """Cached per-key data. Fields are plain floats in a fixed order for the hot path."""
    __slots__ = ("p11", "p12", "p21", "p22", "gv1", "gv2", "gt1", "gt2", "a1", "a2", "av", "at",
                 "c1", "c2", "cv", "ct", "minv", "R", "ra", "b")

    def __init__(self, R, ra, b, ke, kt, la, j, dur):
        P, M0, M1 = zoh_matrices(R, ke, kt, la, j, b, dur)
        self.p11, self.p12, self.p21, self.p22 = P
        # x(t) = Phi x0 + M0 [Vin/L, -Tf/J]
        self.gv1, self.gv2 = M0[0] / la, M0[2] / la
        self.gt1, self.gt2 = -M0[1] / j, -M0[3] / j
        # theta advance = int w = row 2 of (M0 x0 + M1 B u)
        self.a1, self.a2 = M0[2], M0[3]
        self.av, self.at = M1[2] / la, -M1[3] / j
        # int i = row 1
        self.c1, self.c2 = M0[0], M0[1]
        self.cv, self.ct = M1[0] / la, -M1[1] / j
        self.R, self.ra, self.b = R, ra, b
        self.minv = _energy_matrix_inv(R, b, ke, la, j)


def _energy_matrix_inv(R: float, b: float, k: float, la: float, j: float) -> Tuple[float, ...]:
    """Inverse of the 3x3 system for [int i^2, int w^2, int i*w] (identities E1, E2, E3 in the module docstring)."""
    m = np.array([[R, 0.0, k],
                  [0.0, -b, k],
                  [k / j, -k / la, -(R / la + b / j)]], dtype=float)
    return tuple(float(x) for x in np.linalg.inv(m).ravel())


class PlantParams:
    """Resolved scalar parameters for the plant (SI). Built from SimParams by MotorSim."""
    def __init__(self, ra0, ra_coeff, ra_ref_c, ke, la, j, b, tc, rp, r_th, c_th, ambient):
        self.ra0, self.ra_coeff, self.ra_ref_c = ra0, ra_coeff, ra_ref_c
        self.ke, self.la, self.j, self.b, self.tc, self.rp = ke, la, j, b, tc, rp
        self.r_th, self.c_th, self.ambient = r_th, c_th, ambient


class Mods:
    """Fault-driven modifiers applied on top of the plant parameters for one step."""
    __slots__ = ("b_fac", "tc_fac", "tl_add", "ra_extra", "cool_fac", "vs_delta")

    def __init__(self):
        self.b_fac = 1.0; self.tc_fac = 1.0; self.tl_add = 0.0; self.ra_extra = 0.0; self.cool_fac = 1.0; self.vs_delta = 0.0


class Plant:
    """DC motor + supply path + thermal node with exact per-step integration and an energy ledger."""

    def __init__(self, pp: PlantParams, t_init: float):
        self.pp = pp
        self.i = 0.0
        self.w = 0.0
        self.theta = 0.0
        self.T = float(t_init)
        self.stuck = True
        self.load = 0.0                 # external load torque (N m), opposes rotation
        self.cool = 1.0                 # convective cooling multiplier
        self.ambient = pp.ambient
        self._cache: Dict[tuple, _Entry] = {}
        self._decay_key = None
        self._decay = 0.0
        self._b_raw = self._b_q = self._ra_raw = self._ra_q = self._cool_raw = self._cool_q = None      # last fault factors and their rounded cache-key values
        # ledger (J)
        self.E_in = 0.0; self.E_cu = 0.0; self.E_fric = 0.0; self.E_load = 0.0; self.E_path = 0.0; self.E_freewheel = 0.0
        self.E_to_ambient = 0.0
        self._kin0 = 0.0; self._mag0 = 0.0; self._th0 = float(t_init)
        self._heat = 0.0
        self._tb = round(float(t_init))
        # last-step diagnostics (ground truth)
        self.last_vbus = 0.0; self.last_ibus = 0.0; self.last_tl = 0.0; self.last_tfric = 0.0

    # ----- state helpers -----
    @property
    def ke(self) -> float:
        return self.pp.ke

    @property
    def kt(self) -> float:
        return self.pp.ke                      # Kt == Ke in SI (energy conserving DC machine)

    def e_kin(self) -> float:
        return 0.5 * self.pp.j * self.w * self.w

    def e_mag(self) -> float:
        return 0.5 * self.pp.la * self.i * self.i

    def e_th_stored(self) -> float:
        return self.pp.c_th * (self.T - self._th0)

    def balance_residual(self) -> float:
        """E_in - (E_cu + E_fric + E_load + E_freewheel + dE_kin + dE_mag): closes to numerical precision."""
        return self.E_in - (self.E_cu + self.E_fric + self.E_load + self.E_freewheel + (self.e_kin() - self._kin0) + (self.e_mag() - self._mag0))

    def thermal_residual(self) -> float:
        """Heat in (E_cu + E_fric + E_freewheel) - (stored + to ambient)."""
        return (self.E_cu + self.E_fric + self.E_freewheel) - (self.e_th_stored() + self.E_to_ambient)

    def ra_at(self, T: float, extra: float = 0.0) -> float:
        pp = self.pp
        return pp.ra0 * (1.0 + (pp.ra_coeff + extra) * (T - pp.ra_ref_c))

    def _entry(self, key: tuple, R: float, ra: float, b: float, dur: float, cache: bool = True) -> _Entry:
        e = self._cache.get(key) if cache else None
        if e is None:
            pp = self.pp
            e = _Entry(R, ra, b, pp.ke, pp.ke, pp.la, pp.j, dur)
            if cache:
                if len(self._cache) > 40000:
                    self._cache.clear()
                self._cache[key] = e
        return e

    # ----- one control period -----
    def advance(self, h: float, D: float, enabled: bool, vs: float, mods: Mods) -> None:
        """Advance the plant by h seconds with the duty D (0..1, already quantised) held."""
        pp = self.pp
        if mods.b_fac != self._b_raw:                  # quantised factors: they are part of the cache key; rounded again only when they change
            self._b_raw, self._b_q = mods.b_fac, round(mods.b_fac, 2)
        if mods.ra_extra != self._ra_raw:
            self._ra_raw, self._ra_q = mods.ra_extra, round(mods.ra_extra, 4)
        b = pp.b * self._b_q
        tc = pp.tc * mods.tc_fac
        tl = self.load + mods.tl_add
        self._tb = round(self.T)                       # temperature bin (1 K): the cached entry and the ledger use the same R_a
        ra = self.ra_at(self._tb, self._ra_q)
        self.last_tl = tl
        heat0 = self.E_cu + self.E_fric + self.E_freewheel
        rem = h
        guard = 0
        while rem > 1e-13 and guard < 8:
            guard += 1
            if not enabled:
                rem = self._seg_disabled(rem, b, tc, tl)
            elif self.stuck:
                rem = self._seg_stuck(rem, h, D, vs, ra, b, tc, tl)
            else:
                rem = self._seg_moving(rem, h, D, vs, ra, b, tc, tl, mods)
        # thermal: exact exponential with the mean loss of the step
        heat = (self.E_cu + self.E_fric + self.E_freewheel) - heat0
        self._thermal(h, heat / h, mods)
        if enabled:
            self.last_ibus = D * self.i
            self.last_vbus = vs - pp.rp * self.last_ibus
        else:
            self.last_ibus = 0.0
            self.last_vbus = vs

    def _thermal(self, h: float, p_loss: float, mods: Mods) -> None:
        pp = self.pp
        cool = max(0.03, self.cool * mods.cool_fac)
        r_eff = pp.r_th / cool
        if cool != self._cool_raw:
            self._cool_raw, self._cool_q = cool, round(cool, 5)
        key = (self._cool_q, h)
        if key != self._decay_key:
            self._decay_key = key
            self._decay = math.exp(-h / (r_eff * pp.c_th))
        d = self._decay
        th0 = self.T - self.ambient
        th_ss = p_loss * r_eff
        th1 = th_ss + (th0 - th_ss) * d
        tau = r_eff * pp.c_th
        # exact integral of the heat flow to ambient over the step
        self.E_to_ambient += (th_ss * h + (th0 - th_ss) * tau * (1.0 - d)) / r_eff
        self.T = self.ambient + th1

    # ----- segments -----
    def _book(self, Vin: float, D: float, ra: float, b: float, tc: float, tl: float, Ii: float, Sii: float, Sww: float, dth: float) -> None:
        rp = self.pp.rp
        e_path = rp * D * D * Sii
        self.E_in += Vin * Ii - e_path
        self.E_path += e_path
        self.E_cu += ra * Sii
        self.E_fric += b * Sww + tc * dth
        self.E_load += tl * dth

    def _seg_moving(self, rem: float, h: float, D: float, vs: float, ra: float, b: float, tc: float, tl: float, mods: Mods) -> float:
        pp = self.pp
        R = ra + D * D * pp.rp
        Vin = D * vs
        Tf = tc + tl
        cache = abs(rem - h) < 1e-15
        key = (round(D * DUTY_LEVELS), self._tb, self._b_q, self._ra_q, h)
        e = self._entry(key, R, ra, b, rem, cache)
        i0, w0 = self.i, self.w
        i1 = e.p11 * i0 + e.p12 * w0 + e.gv1 * Vin + e.gt1 * Tf
        w1 = e.p21 * i0 + e.p22 * w0 + e.gv2 * Vin + e.gt2 * Tf
        if w1 <= 0.0:
            if w0 <= 1e-12:
                # cannot move: treat the whole remainder as stuck (locked rotor)
                self.w = 0.0
                self.stuck = True
                return rem
            tz = self._zero_crossing(rem, R, ra, b, Vin, Tf, i0, w0)
            if tz < rem - 1e-13:
                self._move_exact(tz, D, Vin, R, ra, b, tc, tl, Tf)
                self.w = 0.0
                self.stuck = True
                return rem - tz
            w1 = 0.0
        dth = e.a1 * i0 + e.a2 * w0 + e.av * Vin + e.at * Tf
        Ii = e.c1 * i0 + e.c2 * w0 + e.cv * Vin + e.ct * Tf
        # energy integrals from the three identities
        la = pp.la; j = pp.j
        r1 = Vin * Ii - 0.5 * la * (i1 * i1 - i0 * i0)
        r2 = 0.5 * j * (w1 * w1 - w0 * w0) + Tf * dth
        r3 = (i1 * w1 - i0 * w0) - Vin * dth / la + Tf * Ii / j
        m = e.minv
        Sii = m[0] * r1 + m[1] * r2 + m[2] * r3
        Sww = m[3] * r1 + m[4] * r2 + m[5] * r3
        self._book(Vin, D, ra, b, tc, tl, Ii, Sii, Sww, dth)
        self.i, self.w = i1, w1
        self.theta += dth
        self.stuck = w1 <= 0.0
        if self.stuck:
            self.w = 0.0
        return 0.0

    def _move_exact(self, dur: float, D: float, Vin: float, R: float, ra: float, b: float, tc: float, tl: float, Tf: float) -> None:
        """Uncached moving segment of arbitrary duration (event handling)."""
        pp = self.pp
        e = _Entry(R, ra, b, pp.ke, pp.ke, pp.la, pp.j, dur)
        i0, w0 = self.i, self.w
        i1 = e.p11 * i0 + e.p12 * w0 + e.gv1 * Vin + e.gt1 * Tf
        w1 = max(0.0, e.p21 * i0 + e.p22 * w0 + e.gv2 * Vin + e.gt2 * Tf)
        dth = e.a1 * i0 + e.a2 * w0 + e.av * Vin + e.at * Tf
        Ii = e.c1 * i0 + e.c2 * w0 + e.cv * Vin + e.ct * Tf
        la, j = pp.la, pp.j
        r1 = Vin * Ii - 0.5 * la * (i1 * i1 - i0 * i0)
        r2 = 0.5 * j * (w1 * w1 - w0 * w0) + Tf * dth
        r3 = (i1 * w1 - i0 * w0) - Vin * dth / la + Tf * Ii / j
        m = e.minv
        Sii = m[0] * r1 + m[1] * r2 + m[2] * r3
        Sww = m[3] * r1 + m[4] * r2 + m[5] * r3
        self._book(Vin, D, ra, b, tc, tl, Ii, Sii, Sww, dth)
        self.i, self.w = i1, w1
        self.theta += dth

    def _zero_crossing(self, dur: float, R: float, ra: float, b: float, Vin: float, Tf: float, i0: float, w0: float) -> float:
        pp = self.pp
        lo, hi = 0.0, dur
        for _ in range(60):
            mid = 0.5 * (lo + hi)
            P, M0, _M1 = zoh_matrices(R, pp.ke, pp.ke, pp.la, pp.j, b, mid)
            w = P[2] * i0 + P[3] * w0 + (M0[2] / pp.la) * Vin - (M0[3] / pp.j) * Tf
            if w > 0.0:
                lo = mid
            else:
                hi = mid
            if hi - lo < 1e-12:
                break
        return 0.5 * (lo + hi)

    def _seg_stuck(self, rem: float, h: float, D: float, vs: float, ra: float, b: float, tc: float, tl: float) -> float:
        """Locked rotor: i(t) = i_ss + (i0 - i_ss) exp(-a t), a = R/L. Break-away when Kt i exceeds static friction."""
        pp = self.pp
        R = ra + D * D * pp.rp
        Vin = D * vs
        a = R / pp.la
        iss = Vin / R
        i0 = self.i
        tf_static = tc + tl
        ib = tf_static / pp.ke
        tb = rem
        if i0 >= ib - 1e-15 and iss > ib:
            tb = 0.0
        elif iss > ib:
            tb = -math.log((iss - ib) / (iss - i0)) / a
            if tb > rem:
                tb = rem
        if tb > 1e-14:
            self._locked(tb, D, Vin, R, ra, b, tc, tl, a, iss)
        if tb >= rem - 1e-14:
            return 0.0
        self.stuck = False
        return rem - tb

    def _locked(self, t: float, D: float, Vin: float, R: float, ra: float, b: float, tc: float, tl: float, a: float, iss: float) -> None:
        i0 = self.i
        dl = i0 - iss
        ex = math.exp(-a * t)
        i1 = iss + dl * ex
        Ii = iss * t + dl * (1.0 - ex) / a
        Sii = iss * iss * t + 2.0 * iss * dl * (1.0 - ex) / a + dl * dl * (1.0 - ex * ex) / (2.0 * a)
        self._book(Vin, D, ra, b, tc, tl, Ii, Sii, 0.0, 0.0)
        self.i = i1

    def _seg_disabled(self, rem: float, b: float, tc: float, tl: float) -> float:
        pp = self.pp
        if self.i != 0.0:
            self.E_freewheel += 0.5 * pp.la * self.i * self.i
            self.i = 0.0
        if self.stuck or self.w <= 0.0:
            self.w = 0.0
            self.stuck = True
            return 0.0
        tf = tc + tl
        w0 = self.w
        j = pp.j
        if b > 1e-12:
            bb = b / j
            a = tf / b
            tz = math.log((w0 + a) / a) / bb if a > 0.0 else float("inf")
            t = min(rem, tz)
            ex = math.exp(-bb * t)
            w1 = (w0 + a) * ex - a
            dth = (w0 + a) * (1.0 - ex) / bb - a * t
            Sww = (w0 + a) ** 2 * (1.0 - ex * ex) / (2.0 * bb) - 2.0 * a * (w0 + a) * (1.0 - ex) / bb + a * a * t
        else:
            acc = tf / j
            tz = w0 / acc if acc > 0.0 else float("inf")
            t = min(rem, tz)
            w1 = w0 - acc * t
            dth = w0 * t - 0.5 * acc * t * t
            Sww = w0 * w0 * t - w0 * acc * t * t + acc * acc * t ** 3 / 3.0
        if t >= tz - 1e-14:
            w1 = 0.0
        self.E_fric += b * Sww + tc * dth
        self.E_load += tl * dth
        self.w = max(w1, 0.0)
        self.theta += dth
        if self.w <= 0.0:
            self.stuck = True
            self.w = 0.0
        return rem - t


# --------------------------------------------------------------------------------------------------------------------------------------
# firmware drive controller mirror
# --------------------------------------------------------------------------------------------------------------------------------------
def _clamp(v: float, lo: float, hi: float) -> float:
    return lo if v < lo else (hi if v > hi else v)


def ff_interpolate(rpm: float) -> float:
    """interpolate_ff_table() of control.cpp over FF_TABLE."""
    t = FF_TABLE
    n = len(t)
    if rpm <= 0.0:
        return 0.0
    if rpm <= t[0][0]:
        return rpm / t[0][0] * t[0][1]
    if rpm >= t[-1][0]:
        r1, r2 = t[n - 2][0], t[n - 1][0]
        slope = (t[n - 1][1] - t[n - 2][1]) / (r2 - r1)
        return t[n - 1][1] + slope * (rpm - r2)
    for k in range(1, n):
        if rpm <= t[k][0]:
            frac = (rpm - t[k - 1][0]) / (t[k][0] - t[k - 1][0])
            return t[k - 1][1] + frac * (t[k][1] - t[k - 1][1])
    return 0.0


class DriveController:
    """Mirror of torqva::DriveController::update (control.cpp) with the firmware defaults of main.cpp.

    Mirrored: OPEN_LOOP demand through the ramp limiter and duty cap; CLOSED_LOOP feed-forward table with voltage compensation, PI trim
    with conditional-integration anti-windup, slew-blocked integral freeze, bumpless OPEN->CLOSED seed, proportional deadband with
    hysteresis, pulse-gated PI with standstill wait, voltage-scaled gains, direct-mode hold of the feed-forward when Hall feedback is invalid.
    Not mirrored: the 20 V profile, the baseline (no feed-forward) PI branch, telemetry diagnostics.
    """

    def __init__(self, duty_cap: float = 70.0, rpm_cap: float = 2400.0, ramp_up: float = 30.0, ramp_down: float = 30.0,
                 kp: float = FW["kp"], ki: float = FW["ki"]):
        self.kp, self.ki = kp, ki
        self.duty_cap, self.rpm_cap = duty_cap, rpm_cap
        self.up, self.down = ramp_up, ramp_down
        self.mode = "IDLE"
        self.target_duty = 0.0
        self.target_rpm = 0.0
        self.requested_rpm = 0.0
        self.ramp = 0.0
        self.integ = 0.0
        self.last_pi = 0.0
        self.dt_acc = 0.0
        self.standstill = 0.0
        self.in_db = False
        self.bumpless = False
        self.demand = 0.0
        self.saturated = False
        self._tgt: Tuple[Optional[float], float, float, float] = (None, 0.0, 0.0, 0.0)      # last target rpm, its table duty, deadband and hysteresis

    def stop(self) -> None:
        self.mode = "IDLE"; self.target_duty = 0.0; self.target_rpm = 0.0; self.requested_rpm = 0.0
        self.integ = 0.0; self.last_pi = 0.0; self.dt_acc = 0.0; self.standstill = 0.0
        self.in_db = False; self.bumpless = False; self.ramp = 0.0; self.demand = 0.0

    def start_open(self, duty_pct: float) -> None:
        self.mode = "OPEN"
        self.target_duty = _clamp(duty_pct, 0.0, 100.0)
        self.target_rpm = 0.0; self.requested_rpm = 0.0
        self.dt_acc = 0.0; self.standstill = 0.0; self.in_db = False; self.bumpless = False

    def set_speed(self, rpm: float) -> None:
        if rpm <= 0.0:
            self.stop()
            return
        if self.mode == "OPEN":
            self.bumpless = True
        elif self.mode != "CLOSED":
            self.integ = 0.0; self.last_pi = 0.0; self.bumpless = False
        self.mode = "CLOSED"
        self.requested_rpm = rpm
        self.target_rpm = min(rpm, self.rpm_cap)        # REGULAR/EXTENDED rpm ceiling (simplified: clamp instead of a safety trip)
        self.dt_acc = 0.0; self.standstill = 0.0; self.in_db = False

    def set_ramp(self, up: float, down: float) -> None:
        self.up, self.down = up, down

    def set_caps(self, duty_cap: float, rpm_cap: float) -> None:
        self.duty_cap, self.rpm_cap = duty_cap, rpm_cap
        if self.mode == "CLOSED":
            self.target_rpm = min(self.requested_rpm, rpm_cap)

    def _target_terms(self, tgt: float) -> Tuple[Optional[float], float, float, float]:
        """(target rpm, feed-forward table duty, deadband, hysteresis): they depend on the target only, which rarely changes between steps."""
        if self._tgt[0] != tgt:
            db = _clamp(tgt * FW["db_pct"], FW["db_min"], FW["db_max"])
            self._tgt = (tgt, ff_interpolate(tgt), db, db * FW["db_hyst_frac"])
        return self._tgt

    def update(self, dt: float, rpm: float, rpm_valid: bool, new_pulse: bool, v: float, v_valid: bool) -> Tuple[float, bool]:
        """One control cycle -> (applied duty %, driver enabled)."""
        cap = self.duty_cap
        demand = 0.0
        if self.mode == "OPEN":
            demand = self.target_duty
        elif self.mode == "CLOSED":
            tgt = self.target_rpm
            _, base, db, hyst = self._target_terms(tgt)
            gain = 1.0                                          # supply compensation, of the feed-forward duty and of both PI gains
            if v_valid and v >= FW["v_comp_min"]:
                gain = _clamp(FW["v_nom"] / v, FW["vs_min"], FW["vs_max"])
            ff = _clamp(base * gain, 0.0, cap)
            if not rpm_valid:
                self.dt_acc = 0.0; self.last_pi = 0.0; self.in_db = False; self.bumpless = False
                demand = ff
            else:
                kp, ki = self.kp * gain, self.ki * gain
                trim = FW["max_trim"]
                lo = _clamp(-ff, -trim, 0.0)
                hi = _clamp(cap - ff, 0.0, trim)
                self.integ = _clamp(self.integ, lo, hi)
                if self.bumpless:
                    self.integ = _clamp(self.ramp - ff - kp * (tgt - rpm), lo, hi)
                    self.bumpless = False
                err_abs = abs(tgt - rpm)
                if self.in_db:
                    if err_abs > db + hyst:
                        self.in_db = False
                elif err_abs <= db:
                    self.in_db = True
                eff = tgt if self.in_db else rpm
                prev_demand = _clamp(ff + self.last_pi, 0.0, cap)
                err_now = tgt - rpm
                slew_blocked = ((prev_demand - self.ramp) > 0.25 and err_now > 0.0) or ((self.ramp - prev_demand) > 0.25 and err_now < 0.0)
                self.dt_acc = _clamp(self.dt_acc + dt, 0.0, FW["max_pulse_dt"])
                if rpm > 0.0 or new_pulse:
                    self.standstill = 0.0
                else:
                    self.standstill = _clamp(self.standstill + dt, 0.0, 10.0)
                wait = rpm <= 0.0 and not new_pulse and self.standstill < FW["startup_no_pulse"]
                if not wait and (new_pulse or rpm <= 0.0):
                    err = tgt - eff
                    unsat = kp * err + self.integ
                    sat_hi = unsat >= hi and err > 0.0
                    sat_lo = unsat <= lo and err < 0.0
                    if not slew_blocked and not sat_hi and not sat_lo:
                        self.integ = _clamp(self.integ + ki * err * self.dt_acc, lo, hi)
                    self.last_pi = _clamp(kp * err + self.integ, lo, hi)
                    self.dt_acc = 0.0
                demand = ff + self.last_pi
        raw = demand
        demand = _clamp(demand, 0.0, cap)
        self.saturated = raw > cap
        self.demand = demand
        d = demand - self.ramp
        step = (self.up if d >= 0.0 else self.down) * dt
        if d > step:
            self.ramp += step
        elif d < -step:
            self.ramp -= step
        else:
            self.ramp = demand
        return self.ramp, self.mode != "IDLE"
