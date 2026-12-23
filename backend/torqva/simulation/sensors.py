"""Virtual sensors for the bench_12v physics engine (SIMULATED).

Every sensor samples the shared plant state recorded for the 1 s window and owns a seeded `numpy.random.Generator` stream derived from the
simulation seed, so a fault, dropout or noise change on one sensor never perturbs another sensor's noise sequence. Window vibration and
acoustic features are computed FROM the synthesised samples, not from rpm formulas. All parameters that are not in the repository are ASSUMED
(see SimParams.assumptions()); none is a manufacturer specification.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

TWO_PI = 2.0 * math.pi
W2RPM = 30.0 / math.pi
SENSOR_SALT = {"hall": 11, "ina219": 23, "adxl345": 37, "ds18b20": 41, "inmp441": 53, "misc": 67}
MOUNTS = {"z_up": (0.0, 0.0, 1.0), "z_down": (0.0, 0.0, -1.0), "x_up": (1.0, 0.0, 0.0), "x_down": (-1.0, 0.0, 0.0),
          "y_up": (0.0, 1.0, 0.0), "y_down": (0.0, -1.0, 0.0)}
SPEC_EDGES_HZ = tuple(range(0, 401, 50))        # 8 bands of 50 Hz (ADXL345 at 800 Hz sampling: Nyquist 400 Hz)
AUDIO_BANDS_HZ = ((50.0, 400.0), (400.0, 2000.0), (2000.0, 8000.0))
_KERNEL = np.exp(-np.arange(8) / 2.0) * np.cos(TWO_PI * 0.2 * np.arange(8))      # ~160 Hz ring-down at 800 Hz sampling


def make_rng(seed: int, sensor: str) -> np.random.Generator:
    return np.random.default_rng([int(seed) & 0xFFFFFFFF, SENSOR_SALT[sensor]])


@dataclass
class WindowRec:
    """Plant state at the control-step boundaries of one window (n+1 points) plus window context."""
    t0: float
    h: float
    n: int
    i: np.ndarray
    w: np.ndarray
    th: np.ndarray
    T: np.ndarray
    vbus: np.ndarray
    ibus: np.ndarray
    duty: np.ndarray     # applied duty in % at each step (index 0 = previous step's)


def hermite_theta(rec: WindowRec, ts: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """Shaft angle (cubic Hermite through theta and w at the step boundaries) and linear-interpolated w at times `ts`."""
    h, n = rec.h, rec.n
    u = (ts - rec.t0) / h
    k = np.clip(np.floor(u).astype(np.int64), 0, n - 1)
    s = u - k
    th0, th1 = rec.th[k], rec.th[k + 1]
    w0, w1 = rec.w[k], rec.w[k + 1]
    s2 = s * s
    s3 = s2 * s
    th = (2 * s3 - 3 * s2 + 1) * th0 + (s3 - 2 * s2 + s) * h * w0 + (-2 * s3 + 3 * s2) * th1 + (s3 - s2) * h * w1
    return th, w0 + (w1 - w0) * s


@lru_cache(maxsize=8)
def _accel_axis(n: int, fs: float) -> Tuple[np.ndarray, float, np.ndarray, Tuple[slice, ...], slice]:
    """What the vibration spectrum of an n-sample window needs and no window changes: Hann window, its power, frequencies, band slices, the >= 150 Hz slice."""
    win = np.hanning(n)
    freqs = np.fft.rfftfreq(n, 1.0 / fs)
    cut = [int(np.searchsorted(freqs, e, side="left")) for e in SPEC_EDGES_HZ]
    bands = tuple(slice(a, b) for a, b in zip(cut, cut[1:]))
    hf = slice(int(np.searchsorted(freqs, 150.0, side="left")), int(np.searchsorted(freqs, fs / 2.0, side="right")))
    for a in (win, freqs):
        a.setflags(write=False)
    return win, float((win * win).sum()), freqs, bands, hf


# ---------------------------------------------------------------------------------------------------------------------------------
class HallSensor:
    """A3144 + firmware pulse timing (main.cpp hall_timer_isr / control task): 41 us ISR tick, 2.5 ms debounce, median of the last 5 periods,
    0.55/0.45 EMA filter, coast estimate after 350 ms, stall after 1 s without a pulse. Mirrors the firmware logic in simplified form."""
    TICK_S = 41e-6
    MIN_PERIOD_S = 2.5e-3
    STALL_S = 1.0

    def __init__(self, ppr: int, rng: np.random.Generator, jitter_s: float, miss_prob: float):
        self.ppr = max(1, int(ppr))
        self.rng = rng
        self.jitter_s = jitter_s
        self.miss_prob = miss_prob
        self.pulses: List[Tuple[float, int]] = []     # (time, absolute pulse index) kept for ~2 s
        self.last_t: Optional[float] = None
        self.periods: List[float] = []
        self._med = 0.0                                # median of `periods`
        self.filt = 0.0
        self.new_pulse = False
        self.count_total = 0

    @property
    def rpm(self) -> float:
        return self.filt if self.filt >= 1.0 else 0.0

    def step(self, t0: float, t1: float, th0: float, th1: float, w0: float, w1: float) -> None:
        """Detect pulses of the shaft angle crossing multiples of 2*pi/ppr inside (t0, t1] and update the firmware-style rpm estimate."""
        ppr = self.ppr
        k0 = math.floor(th0 * ppr / TWO_PI)
        k1 = math.floor(th1 * ppr / TWO_PI)
        new = False
        if k1 > k0:
            h = t1 - t0
            for k in range(k0 + 1, k1 + 1):
                target = k * TWO_PI / ppr
                # solve the cubic Hermite theta(s) = target on s in [0, 1]
                s = (target - th0) / max(th1 - th0, 1e-18)
                for _ in range(4):
                    s2 = s * s; s3 = s2 * s
                    f = (2 * s3 - 3 * s2 + 1) * th0 + (s3 - 2 * s2 + s) * h * w0 + (-2 * s3 + 3 * s2) * th1 + (s3 - s2) * h * w1 - target
                    d = (6 * s2 - 6 * s) * th0 + (3 * s2 - 4 * s + 1) * h * w0 + (-6 * s2 + 6 * s) * th1 + (3 * s2 - 2 * s) * h * w1
                    if abs(d) < 1e-12:
                        break
                    s -= f / d
                    s = min(max(s, 0.0), 1.0)
                tp = t0 + s * h
                if self.miss_prob > 0.0 and self.rng.random() < self.miss_prob:
                    continue
                # ISR quantisation (41 us tick) and edge jitter
                tp = math.ceil(tp / self.TICK_S) * self.TICK_S
                if self.jitter_s > 0.0:
                    tp += self.rng.normal(0.0, self.jitter_s)
                if self.last_t is not None and tp - self.last_t < self.MIN_PERIOD_S:
                    continue
                if self.last_t is not None:
                    self.periods.append(tp - self.last_t)
                    if len(self.periods) > 5:
                        self.periods.pop(0)
                self.last_t = tp
                self.pulses.append((tp, k))
                self.count_total += 1
                new = True
        self.new_pulse = new
        now = t1
        if self.last_t is None:
            return
        elapsed = now - self.last_t
        if elapsed > self.STALL_S:
            self.filt = 0.0
            self.periods.clear()
            return
        if not self.periods:
            return
        if new:                                                   # the periods change only with a pulse
            srt = sorted(self.periods)
            self._med = srt[len(srt) // 2]
        med = self._med
        if elapsed >= 0.35 and elapsed > 2.0 * med:
            coast = 60.0 / (elapsed * self.ppr)
            self.filt = 0.0 if coast < 60.0 else self.filt * 0.7 + coast * 0.3
            self.new_pulse = True
        elif new or self.filt <= 0.0:
            inst = 60.0 / (med * self.ppr)
            self.filt = inst if self.filt <= 0.0 else self.filt * 0.55 + inst * 0.45

    def window_pulses(self, t0: float, t1: float) -> List[Tuple[float, int]]:
        self.pulses = [p for p in self.pulses if p[0] > t0 - 2.0]
        return [p for p in self.pulses if t0 < p[0] <= t1]

    def count_rpm(self, t0: float, t1: float) -> float:
        """Counts-over-window rpm (N intervals between the first and last pulse of the window), as the firmware's rpm_win."""
        ps = [p for p in self.pulses if t0 < p[0] <= t1]
        if len(ps) < 2:
            return 0.0
        return 60.0 * (ps[-1][1] - ps[0][1]) / ((ps[-1][0] - ps[0][0]) * self.ppr)

    def angle_estimate(self, ts: np.ndarray, t0: float, t1: float) -> Optional[np.ndarray]:
        """Shaft angle at `ts` interpolated between Hall pulses (tach-based order tracking); None with fewer than 2 pulses."""
        ps = [p for p in self.pulses if t0 - 2.0 < p[0] <= t1 + 1e-9]
        if len(ps) < 2:
            return None
        tp = np.array([p[0] for p in ps])
        ang = np.array([p[1] for p in ps], dtype=float) * TWO_PI / self.ppr
        est = np.interp(ts, tp, ang)
        lo = ts < tp[0]
        hi = ts > tp[-1]
        if lo.any():
            est[lo] = ang[0] + (ang[1] - ang[0]) / (tp[1] - tp[0]) * (ts[lo] - tp[0])
        if hi.any():
            est[hi] = ang[-1] + (ang[-1] - ang[-2]) / (tp[-1] - tp[-2]) * (ts[hi] - tp[-1])
        return est


# ---------------------------------------------------------------------------------------------------------------------------------
@dataclass
class FaultCtx:
    """Fault levels relevant to the sensors for one window (evaluated at the window mid time)."""
    imbalance: float = 0.0
    looseness: float = 0.0
    bearing: float = 0.0
    misalign: float = 0.0
    overload: float = 0.0
    sensor: Optional[Dict[str, List[Tuple[str, float, float, Dict[str, float]]]]] = None   # sensor -> [(kind, level, elapsed_s, params)]


class SensorBank:
    def __init__(self, seed: int, p, regime, vib_gain: float, current_off: float, ambient0: float):
        self.p = p
        self.regime = regime
        self.seed = int(seed)
        self.rng = {k: make_rng(seed, k) for k in SENSOR_SALT}
        self.hall = HallSensor(p.hall_ppr, self.rng["hall"], p.hall_jitter_us * 1e-6, 0.0)
        self.vib_gain = vib_gain
        self.current_off = current_off
        self.ds_T = float(ambient0)
        self.ds_read = float(ambient0)
        self.ds_conv_idx = 0
        self.ds_init = False
        self._last: Dict[str, Dict[str, Any]] = {}
        ph = self.rng["adxl345"].uniform(0.0, TWO_PI, 8)
        self._ph = ph
        self._audio_shapes: Optional[Dict[str, np.ndarray]] = None
        self.samples: Dict[str, Any] = {}

    # ------------------------------------------------------------------ fault helpers
    @staticmethod
    def _sf(fc: FaultCtx, sensor: str):
        if not fc.sensor:
            return None, None, 0.0
        drift = 0.0
        frozen = None
        dropout = False
        for kind, lv, el, prm in fc.sensor.get(sensor, ()):
            if kind == "sensor_dropout":
                dropout = True
            elif kind == "sensor_frozen":
                frozen = True
            elif kind == "sensor_drift":
                drift += lv * prm.get("drift_per_s", 0.0) * el
        return dropout, frozen, drift

    def _noisy_harm(self, fc: FaultCtx) -> float:
        if not fc.sensor:
            return 0.0
        lv = 0.0
        for kind, l, el, prm in fc.sensor.get("adxl345", ()):
            if kind == "sensor_drift" and prm.get("noisy_harmonics", 0.0) > 0:
                lv = max(lv, l)
        return lv

    # ------------------------------------------------------------------ INA219
    def ina219(self, rec: WindowRec, nm: float, fc: FaultCtx, drop: bool) -> Dict[str, Any]:
        p = self.p
        n = rec.n
        rng = self.rng["ina219"]
        z = rng.standard_normal(2 * n)
        dropout, frozen, drift = self._sf(fc, "ina219")
        v = rec.vbus[1:] + z[:n] * p.ina_v_noise_v * nm
        i = rec.ibus[1:] + z[n:] * p.ina_i_noise_a * nm + self.current_off
        v = np.round(v / p.ina_bus_lsb_v) * p.ina_bus_lsb_v
        i = np.round(i / p.ina_cur_lsb_a) * p.ina_cur_lsb_a
        out = {"voltage": float(v.mean()) + drift * 0.01, "current": float(i.mean()) + drift, "power": float((v * i).mean()) + drift * float(v.mean())}
        out["valid"] = not (drop or dropout)
        if frozen and "ina219" in self._last:
            out = dict(self._last["ina219"])
        else:
            self._last["ina219"] = dict(out)
        self.samples["ina219"] = {"fs": 1.0 / rec.h, "voltage_v": v, "current_a": i}
        return out

    # ------------------------------------------------------------------ DS18B20
    def ds18b20(self, rec: WindowRec, nm: float, fc: FaultCtx, drop: bool) -> Dict[str, Any]:
        p = self.p
        rng = self.rng["ds18b20"]
        t0, t1 = rec.t0, rec.t0 + rec.h * rec.n
        T0, T1 = float(rec.T[0]), float(rec.T[-1])
        if not self.ds_init:
            self.ds_T = T0
            self.ds_read = round(T0 / p.ds_res_c) * p.ds_res_c
            self.ds_conv_idx = math.floor(t0 / p.ds_conv_s)
            self.ds_init = True
        tau = max(p.ds_tau_s, 1e-3)
        # sensor-body lag (first order) integrated at the conversion boundaries inside the window
        k_now = math.floor(t1 / p.ds_conv_s)
        t_prev = t0
        while self.ds_conv_idx < k_now:
            self.ds_conv_idx += 1
            tc = self.ds_conv_idx * p.ds_conv_s
            Tc = T0 + (T1 - T0) * (tc - t0) / max(t1 - t0, 1e-12)
            self.ds_T = Tc + (self.ds_T - Tc) * math.exp(-(tc - t_prev) / tau)
            t_prev = tc
            val = self.ds_T + rng.normal(0.0, p.ds_noise_c * nm)
            self.ds_read = round(val / p.ds_res_c) * p.ds_res_c
        Tc = T1
        self.ds_T = Tc + (self.ds_T - Tc) * math.exp(-(t1 - t_prev) / tau)
        dropout, frozen, drift = self._sf(fc, "ds18b20")
        out = {"housing": self.ds_read + drift, "valid": not (drop or dropout)}
        if frozen and "ds18b20" in self._last:
            out = dict(self._last["ds18b20"])
        else:
            self._last["ds18b20"] = dict(out)
        self.samples["ds18b20"] = {"reading_c": self.ds_read, "sensor_body_c": self.ds_T}
        return out

    # ------------------------------------------------------------------ ADXL345
    def adxl345(self, rec: WindowRec, nm: float, fc: FaultCtx, drop: bool, rpm_true: float) -> Dict[str, Any]:
        p = self.p
        rng = self.rng["adxl345"]
        fs = p.adxl_fs_hz
        n = int(round(fs * rec.h * rec.n))
        t0 = rec.t0
        ts = t0 + (np.arange(1, n + 1)) / fs
        th, w = hermite_theta(rec, ts)
        rpm_s = np.maximum(w, 0.0) * W2RPM
        base1 = p.a1x * rpm_s * rpm_s
        imb, loose, bear, mis, over = fc.imbalance, fc.looseness, fc.bearing, fc.misalign, fc.overload
        gain = self.vib_gain
        if loose > 0.0 and self.regime.looseness_mode == "intermittent" and rng.random() < 0.5:
            loose = 0.0
        u = rng.random(2)
        a1 = base1 * (1.0 + 6.0 * imb)
        a2 = p.a2x_ratio * base1 + loose * 1.2e-4 * rpm_s * (0.6 + 0.8 * u[0]) + over * 0.012 + mis * 0.06 * (rpm_s / 1800.0)
        a3 = p.a3x_ratio * base1 + loose * 0.8e-4 * rpm_s * (0.6 + 0.8 * u[1])
        ph = self._ph
        ang = [th + ph[0], 2.0 * th + ph[1], 3.0 * th + ph[2]]
        if loose > 0.0:                                         # the half-order line exists only with looseness: without it the term is exactly zero
            ang.append(0.5 * th + ph[3])
        ang = np.stack(ang)
        c = np.cos(ang)
        sn = np.sin(ang)
        s2 = 0.70710678
        x = s2 * a1 * c[0] + 0.7 * a2 * c[1] + 0.5 * a3 * c[2]
        y = s2 * a1 * sn[0] + 0.5 * a2 * sn[1] + 0.6 * a3 * c[2]
        z = 0.5099 * a2 * c[1] + 0.6245 * a3 * sn[2]
        if loose > 0.0:
            ah = loose * 0.6e-4 * rpm_s
            x = x + 0.6 * ah * c[3]
            y = y + 0.5 * ah * sn[3]
            z = z + 0.5 * ah * c[3]
        # impacts: once per revolution (looseness) and at BPFO / BPFI (bearing)
        imp = np.zeros(n)
        if loose > 0.0:
            rev = np.floor(th / TWO_PI)
            idx = np.nonzero(np.diff(rev) > 0)[0] + 1
            np.add.at(imp, idx, 0.5 * loose * (1.0 + 0.2 * rng.standard_normal(len(idx))))
        if bear > 0.0:
            dd = p.bearing_dd_ratio
            nb = p.bearing_balls
            for ratio, amp in ((0.5 * nb * (1.0 - dd), 0.25 * bear), (0.5 * nb * (1.0 + dd), 0.12 * bear)):
                cnt = np.floor(th * ratio / TWO_PI)
                idx = np.nonzero(np.diff(cnt) > 0)[0] + 1
                np.add.at(imp, idx, amp * (1.0 + 0.2 * rng.standard_normal(len(idx))))
        if imp.any():
            ring = np.convolve(imp, _KERNEL)[:n]
            z = z + ring
            x = x + 0.5 * ring
        # broadband noise
        run = rpm_true > 50.0
        sig_bb = (p.vhf_floor / 1.1) if run else 0.0
        sig = math.sqrt((p.noise_abs * nm) ** 2 + (sig_bb * math.sqrt(nm)) ** 2)
        extra = 0.0146 * (loose + 0.7 * over) + 0.02 * bear
        if extra > 0.0:
            sig = math.sqrt(sig * sig + extra * extra)
        nh = self._noisy_harm(fc)
        noise = rng.standard_normal((3, n)) * sig
        dyn = np.stack([x, y, z]) * gain + noise
        if nh > 0.0:
            tt = ts - t0
            dyn[0] += nh * 0.18 * np.cos(TWO_PI * 50.0 * tt)
            dyn[1] += nh * 0.12 * np.cos(TWO_PI * 75.0 * tt + 1.0)
            dyn[2] += nh * 0.0146 * 3.0 * rng.standard_normal(n)
        grav = np.array(MOUNTS.get(p.mount, MOUNTS["z_up"]))[:, None]
        raw = dyn + grav
        dropout, frozen, drift = self._sf(fc, "adxl345")
        if drift:
            raw = raw + drift
        lsb = p.adxl_lsb_g
        rng_g = p.adxl_range_g
        q = np.clip(np.round(raw / lsb) * lsb, -rng_g, rng_g)
        self.samples["adxl345"] = {"fs": fs, "t0": t0, "x": q[0], "y": q[1], "z": q[2]}
        out: Dict[str, Any]
        if drop or dropout:
            out = self._accel_zero()
            out["valid"] = False
        else:
            out = self._accel_features(q, ts, rec, rpm_true)
            out["valid"] = True
        if frozen and "adxl345" in self._last:
            out = dict(self._last["adxl345"])
        else:
            self._last["adxl345"] = dict(out)
        return out

    @staticmethod
    def _accel_zero() -> Dict[str, Any]:
        return {"vib_rms": 0.0, "v1x": 0.0, "v2x": 0.0, "v3x": 0.0, "vhf": 0.0, "vib_peak": 0.0, "vib_crest": 1.0, "vib_dom_freq": 0.0,
                "vib_spectrum": (), "accel_x": 0.0, "accel_y": 0.0, "accel_z": 0.0, "accel_mag": 0.0, "dyn_accel": 0.0}

    def _accel_features(self, q: np.ndarray, ts: np.ndarray, rec: WindowRec, rpm_true: float) -> Dict[str, Any]:
        p = self.p
        n = q.shape[1]
        fs = p.adxl_fs_hz
        mean = q.mean(axis=1)
        dyn = q - mean[:, None]
        msq = (dyn * dyn).sum(axis=0)
        rms = math.sqrt(float(msq.mean()))
        peak = math.sqrt(float(msq.max()))
        # order tracking against the Hall-pulse angle (tach)
        t1 = rec.t0 + rec.h * rec.n
        est = self.hall.angle_estimate(ts, rec.t0, t1)
        if est is None:
            f = self.hall.rpm / 60.0
            est = TWO_PI * f * (ts - rec.t0) if f > 0.0 else None
        if est is None:
            v1 = v2 = v3 = 0.0
        else:
            z = np.exp(-1j * np.outer(est, np.array([1.0, 2.0, 3.0])))
            m = (dyn @ z) * (2.0 / n)
            amp = np.sqrt((np.abs(m) ** 2).sum(axis=0))
            v1, v2, v3 = float(amp[0]), float(amp[1]), float(amp[2])
        # spectrum (Hann), band RMS summed over the three axes
        win, sw, freqs, band_slices, hf = _accel_axis(n, fs)
        X = np.fft.rfft(dyn * win, axis=1)
        P = (2.0 * (np.abs(X) ** 2) / (n * sw)).sum(axis=0)
        P[0] = 0.0
        bands = [math.sqrt(float(P[b].sum())) for b in band_slices]
        vhf = math.sqrt(float(P[hf].sum()))
        if rpm_true <= 5.0:
            dom = 0.0
        else:
            kmax = int(np.argmax(P[3:])) + 3
            dom = float(freqs[kmax])
            if 1 <= kmax < len(P) - 1:
                a, b, c = P[kmax - 1], P[kmax], P[kmax + 1]
                den = a - 2 * b + c
                if den != 0:
                    dom += 0.5 * (a - c) / den * (freqs[1] - freqs[0])
        mag = float(np.linalg.norm(mean))
        return {"vib_rms": rms, "v1x": v1, "v2x": v2, "v3x": v3, "vhf": vhf, "vib_peak": peak, "vib_crest": peak / rms if rms > 1e-9 else 1.0,
                "vib_dom_freq": dom, "vib_spectrum": tuple(bands), "accel_x": float(mean[0]), "accel_y": float(mean[1]), "accel_z": float(mean[2]),
                "accel_mag": mag, "dyn_accel": rms}

    # ------------------------------------------------------------------ INMP441
    def _shapes(self, nf: int, df: float) -> Dict[str, np.ndarray]:
        if self._audio_shapes is None:
            f = np.arange(nf) * df
            fl = np.maximum(f, 1.0)
            bg = (1.0 + fl / 130.0) ** -1.1
            bg[0] = 0.0
            aero = ((f >= 300.0) & (f <= 8000.0)).astype(float) * (1.0 + f / 3000.0) ** -0.5
            loose = ((f >= 400.0) & (f <= 6000.0)).astype(float) * np.exp(-0.5 * ((f - 2000.0) / 1500.0) ** 2)
            over = ((f >= 200.0) & (f <= 2500.0)).astype(float)
            shapes = {"bg": bg, "aero": aero, "loose": loose, "over": over}
            at = lambda hz: int(np.searchsorted(f, hz, side="left"))
            self._audio_shapes = {**shapes, "f": f, "power": {k: float((v * v).sum()) for k, v in shapes.items()},
                                  "bands": [slice(at(lo), at(hi)) for lo, hi in AUDIO_BANDS_HZ], "k30": at(30.0)}
        return self._audio_shapes

    def inmp441(self, rec: WindowRec, nm: float, fc: FaultCtx, drop: bool, rpm_true: float, ibus_mean: float, driven: bool,
                clipping_test: bool) -> Dict[str, Any]:
        p = self.p
        rng = self.rng["inmp441"]
        fs = p.audio_fs_hz
        n = int(round(fs * rec.h * rec.n))
        nf = n // 2 + 1
        df = fs / n
        sh = self._shapes(nf, df)
        dropout, frozen, drift = self._sf(fc, "inmp441")
        if drop or dropout:
            return {"sound_dbfs": -120.0, "sound_rms": 0.0, "sound_peak": 0.0, "sound_crest": 1.0, "sound_dom_freq": 0.0, "sound_centroid": 0.0,
                    "sound_band_low_pct": 0.0, "sound_band_mid_pct": 0.0, "sound_band_high_pct": 0.0, "sound_clipping": False, "sound_valid": False,
                    "sound_quality": "SIMULATED_SENSOR_DROPOUT"}
        sr = rpm_true / 1800.0
        fr = rpm_true / 60.0
        loose, over, imb, bear = fc.looseness, fc.overload, fc.imbalance, fc.bearing
        sig = {"bg": 0.000631 * nm_floor(nm), "aero": (0.0045 * sr ** 1.6 if rpm_true > 20.0 else 0.0),
               "loose": 0.014 * loose + 0.008 * bear, "over": 0.010 * over}
        if clipping_test:
            sig["aero"] = max(sig["aero"], 0.42)
        # amplitude per bin: (N/2) sqrt(sum_j sigma_j^2 s_j^2 / sum_k s_j^2)
        tot = np.zeros(nf)
        for key, s in sig.items():
            if s <= 0.0:
                continue
            shp = sh[key]
            tot += s * s * shp * shp / sh["power"][key]
        g = rng.standard_normal((2, nf))
        X = (n / 2.0) * np.sqrt(tot) * (g[0] + 1j * g[1])
        # tonal lines (exact at 1 Hz resolution): rotational orders, commutation, imbalance, looseness tone
        tones: List[Tuple[float, float]] = []
        if rpm_true > 20.0:
            tones += [(fr, 0.0012 * sr), (2 * fr, 0.0008 * sr), (3 * fr, 0.0005 * sr)]
            cf = p.commutator_segments * fr
            tones += [(cf, 0.0025 * max(ibus_mean, 0.0) * 0.7 + 0.0004 * sr), (2 * cf, 0.0010 * max(ibus_mean, 0.0) * 0.7)]
            if imb > 0.0:
                tones.append((fr, 0.008 * math.sqrt(2.0) * imb * sr))
            if loose > 0.0:
                tones.append((480.0 + 40.0 * loose, 0.018 * math.sqrt(2.0) * loose))
        for f0, a in tones:
            k = int(round(f0 / df))
            if 0 < k < nf - 1 and a > 0.0:
                X[k] += (n / 2.0) * a * np.exp(1j * rng.uniform(0, TWO_PI))
        x = np.fft.irfft(X, n=n)
        if loose > 0.0 and rpm_true > 20.0:                       # once-per-revolution impacts
            nimp = max(1, int(fr))
            idx = rng.integers(0, n, nimp)
            x[idx] += 0.05 * loose * rng.choice([-1.0, 1.0], nimp)
        if clipping_test:
            x[rng.integers(0, n, 3)] += 2.6 * float(x.std())
        if drift:
            x = x * (10.0 ** (drift / 20.0))
        peak_raw = float(np.abs(x).max())
        clipping = peak_raw >= 1.0
        xc = np.clip(x, -1.0, 1.0) if clipping else x
        rms = max(1e-5, float(np.sqrt((xc * xc).mean())))
        peak = 1.0 if clipping else peak_raw
        Pw = np.abs(np.fft.rfft(xc)) ** 2
        Pw[0] = 0.0
        f = sh["f"]
        bands = [float(Pw[b].sum()) for b in sh["bands"]]
        tb = max(sum(bands), 1e-30)
        pv = Pw
        pv[: sh["k30"]] = 0.0                                   # the dominant tone and the centroid start at 30 Hz (the bands above are already summed)
        dom = float(f[int(np.argmax(pv))])
        cent = float((f * pv).sum() / max(float(pv.sum()), 1e-30))
        dbfs = max(-120.0, min(0.0, 20.0 * math.log10(max(rms, 1e-6))))
        out = {"sound_dbfs": dbfs, "sound_rms": rms, "sound_peak": peak, "sound_crest": peak / rms, "sound_dom_freq": dom, "sound_centroid": cent,
               "sound_band_low_pct": 100.0 * bands[0] / tb, "sound_band_mid_pct": 100.0 * bands[1] / tb, "sound_band_high_pct": 100.0 * bands[2] / tb,
               "sound_clipping": clipping, "sound_valid": True, "sound_quality": "SIMULATED_CLIPPING" if clipping else "SIMULATED_NOMINAL"}
        step = max(1, n // 4000)
        self.samples["inmp441"] = {"fs": fs / step, "x": xc[: (n // step) * step].reshape(-1, step).mean(axis=1), "note": "decimated for transport"}
        if frozen and "inmp441" in self._last:
            return dict(self._last["inmp441"])
        self._last["inmp441"] = dict(out)
        return out

    # ------------------------------------------------------------------ Hall window summary
    def hall_window(self, rec: WindowRec, fc: FaultCtx, drop: bool) -> Dict[str, Any]:
        t1 = rec.t0 + rec.h * rec.n
        dropout, frozen, drift = self._sf(fc, "hall")
        npulse = len(self.hall.window_pulses(rec.t0, t1))
        rpm = self.hall.rpm
        out = {"rpm": rpm * (1.0 + drift), "valid": not (drop or dropout), "pulses": npulse, "rpm_count": self.hall.count_rpm(rec.t0, t1)}
        if frozen and "hall" in self._last:
            out = dict(self._last["hall"])
        else:
            self._last["hall"] = dict(out)
        self.samples["hall"] = {"pulse_times": [p[0] for p in self.hall.pulses if rec.t0 < p[0] <= t1], "ppr": self.hall.ppr}
        return out


def nm_floor(nm: float) -> float:
    """Microphone self-noise scales with the noise multiplier like the old model (1 + 0.08 z nm is replaced by a mild gain)."""
    return 1.0 + 0.08 * max(nm - 1.0, 0.0)
