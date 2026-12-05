"""The numeric kernels of the intelligence engines against independent ground truth: closed-form signals, scipy / numpy, and systems with KNOWN parameters that the estimators
must recover. Every expected value here comes from mathematics or a known generating process, never from the code's own earlier output."""
import math
import os
import re
import sys
from pathlib import Path

os.environ.setdefault("PYTEST_CURRENT_TEST", "x")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np  # noqa: E402
import pytest  # noqa: E402

scipy_stats = pytest.importorskip("scipy.stats")

from torqva.intelligence import anomaly as A  # noqa: E402
from torqva.intelligence import measurements as M  # noqa: E402
from torqva.intelligence import prediction as P  # noqa: E402
from torqva.safety import operating_policy as OP  # noqa: E402

REPO = Path(__file__).resolve().parents[2]


# ------------------------------------------------------------------------------------------------ measurements
def test_energy_is_the_trapezoid_integral_and_never_bridges_a_gap():
    t = np.arange(0, 21.0)
    e = M.integrate_energy(list(zip(t.tolist(), (100.0 + 10.0 * t).tolist())))            # P = 100 + 10 t over 0..20 s -> 100*20 + 5*20^2 = 4000 J
    assert e["energy_j"] == pytest.approx(4000.0, rel=1e-12) and e["covered_s"] == 20.0 and e["gaps"] == 0
    gapped = [(0.0, 100.0), (1.0, 100.0), (50.0, 100.0), (51.0, 100.0)]                  # a 49 s hole is not interpolated across
    g = M.integrate_energy(gapped, max_gap_s=5.0)
    assert g["energy_j"] == pytest.approx(200.0) and g["gaps"] == 1
    missing = M.integrate_energy([(0.0, 100.0), (1.0, None), (2.0, 100.0), (3.0, 100.0)])  # a missing sample restarts the integral
    assert missing["energy_j"] == pytest.approx(100.0)


def test_linear_slope_matches_scipy_linregress_including_the_standard_error():
    rng = np.random.default_rng(5)
    x = np.sort(rng.uniform(0, 100, 60))
    y = 3.2 * x + 7.0 + rng.normal(0, 4.0, 60)
    ref = scipy_stats.linregress(x, y)
    mine = M.linear_slope(list(zip(x.tolist(), y.tolist())))
    assert mine["slope"] == pytest.approx(ref.slope, rel=1e-9)
    assert mine["stderr"] == pytest.approx(ref.stderr, rel=1e-9)
    assert M.linear_slope([(0.0, 1.0), (1.0, 2.0)]) is None and M.linear_slope([(1.0, 1.0)] * 5) is None


def test_heating_rate_recovers_a_known_ramp_in_degrees_per_minute():
    pts = [(float(t), 25.0 + 0.05 * t) for t in range(0, 130)]                           # 0.05 C/s = 3.0 C/min
    h = M.heating_rate(pts)
    assert h["available"] and h["value"] == pytest.approx(3.0, rel=1e-9) and h["stderr"] < 1e-9
    assert not M.heating_rate(pts[:5])["available"]


# ------------------------------------------------------------------------------------------------ anomaly
def test_robust_scale_is_the_normal_consistent_mad():
    rng = np.random.default_rng(1)
    a = rng.normal(10.0, 2.0, 2000)
    s = A._robust_stats(a.tolist(), 0.0)
    assert s["mad"] * 1.4826 == pytest.approx(scipy_stats.median_abs_deviation(a, scale="normal"), rel=1e-5)      # the code rounds the constant to 1.4826 (exact 1.482602...)
    assert s["mad"] * 1.4826 == pytest.approx(2.0, rel=0.05)                              # consistent for a normal sample
    assert s["scale"] >= s["mad"] * 1.4826 and s["median"] == pytest.approx(float(np.median(a)))
    with_outliers = np.concatenate([a, np.full(100, 500.0)])
    assert A._robust_stats(with_outliers.tolist(), 0.0)["mad"] * 1.4826 < 3.0              # 5% gross outliers barely move a robust scale


def test_pairwise_correlation_matches_numpy_and_refuses_thin_or_constant_data():
    rng = np.random.default_rng(9)
    x = rng.normal(0, 1, 80)
    rows = [{"rpm": float(a), "current": float(0.7 * a + rng.normal(0, 0.5)), "voltage": 24.0} for a in x]
    out = A._correlation_matrix(rows, ["rpm", "current", "voltage"])
    keys = [s["key"] for s in out["signals"]]
    i, j = keys.index("rpm"), keys.index("current")
    ref = float(np.corrcoef([r["rpm"] for r in rows], [r["current"] for r in rows])[0, 1])
    assert out["matrix"][i][j] == pytest.approx(round(ref, 3), abs=1e-9)
    assert out["matrix"][i][keys.index("voltage")] is None                                # a constant signal has no defined correlation
    thin = A._correlation_matrix(rows[:4], ["rpm", "current"])
    assert thin["matrix"][0][1] is None and thin["notes"]


def test_operating_zones_follow_the_policy_boundaries_exactly():
    z = A._operating_zone_for_rpm
    assert z(None, online=False) == "OFFLINE"
    assert z(0.0, driven=False) == "IDLE" and z(39.9, driven=False) == "IDLE"
    assert z(None, driven=True) == "UNKNOWN" and z(float("nan"), driven=True) == "UNKNOWN"
    assert z(OP.REGULAR_RPM_MAX) == "REGULAR" and z(OP.REGULAR_RPM_MAX + 0.1) == "EXTENDED"
    assert z(OP.NOMINAL_RPM_MAX) == "EXTENDED" and z(OP.NOMINAL_RPM_MAX + 0.1) == "OVERSPEED_WARNING"
    assert z(OP.OVERSPEED_PROTECT_RPM - 0.1) == "OVERSPEED_WARNING" and z(OP.OVERSPEED_PROTECT_RPM) == "OVERSPEED_CRITICAL"


def test_the_backend_overspeed_figure_is_the_firmware_trip_speed():
    """The firmware trips at kOverspeedFactor x the approved maximum; the backend reports OVERSPEED_PROTECT_RPM. They must be the same number, or the page and the board disagree."""
    h = (REPO / "firmware" / "lib" / "torqva_core" / "safety" / "safety.h").read_text(encoding="utf-8")
    factor = float(re.search(r"kOverspeedFactor\s*=\s*([0-9.]+)f", h).group(1))
    fallback = float(re.search(r"kOverspeedFallbackRpm\s*=\s*([0-9.]+)f", h).group(1))
    assert factor * OP.NOMINAL_RPM_MAX == pytest.approx(OP.OVERSPEED_PROTECT_RPM)
    assert factor * fallback == pytest.approx(OP.OVERSPEED_PROTECT_RPM)


# ------------------------------------------------------------------------------------------------ prediction
def test_damped_trend_forecast_follows_its_closed_form_on_a_clean_ramp():
    times = np.arange(0, 60.0)
    vals = 30.0 + 0.04 * times                                                            # +0.04 C/s
    grid = [5, 10, 30, 60]
    out = P._damped_holt_forecast(times.tolist(), vals.tolist(), grid)
    tau = -10.0 / math.log(0.78)
    assert out["method"].startswith("Damped")
    for h, m in zip(grid, out["mean"]):
        assert m == pytest.approx(vals[-1] + 0.04 * tau * (1 - math.exp(-h / tau)), rel=1e-6)
    assert all(lo <= m <= hi for lo, m, hi in zip(out["lo"], out["mean"], out["hi"]))
    assert out["mean"][-1] < vals[-1] + 0.04 * 60                                         # damped: it does not extrapolate the line to the horizon


def test_a_flat_noisy_signal_is_forecast_by_persistence_not_a_phantom_trend():
    rng = np.random.default_rng(2)
    times = np.arange(0, 60.0)
    vals = 40.0 + rng.normal(0, 0.1, 60)
    out = P._damped_holt_forecast(times.tolist(), vals.tolist(), [10, 30])
    assert out["method"].startswith("Persistence") and out["slope_per_s"] == 0.0
    assert out["mean"] == [float(vals[-1])] * 2


def test_interval_coverage_is_not_below_nominal_on_a_noisy_trend():
    """Empirical check of the stated 90% two-sided interval (1.645 sigma) for a trend with Gaussian observation noise, over 300 simulated series."""
    rng = np.random.default_rng(21)
    times = np.arange(0, 60.0)
    grid = [5, 10, 20]
    hit = {h: 0 for h in grid}
    n_trials = 300
    for _ in range(n_trials):
        y = 30.0 + 0.03 * times + rng.normal(0, 0.15, times.size)
        out = P._damped_holt_forecast(times.tolist(), y.tolist(), grid)
        tau = -10.0 / math.log(0.78)
        for k, h in enumerate(grid):
            truth = 30.0 + 0.03 * (times[-1] + h) + rng.normal(0, 0.15)                   # a FUTURE noisy observation of the true line
            if out["lo"][k] <= truth <= out["hi"][k]:
                hit[h] += 1
    cover = {h: hit[h] / n_trials for h in grid}
    print("interval coverage (nominal 0.90):", cover)
    assert all(c >= 0.88 for c in cover.values()), cover                                  # never narrower than stated: the protective direction


def _rc_rows(alpha, beta, gamma, seconds=900, quant=0.0625):
    """Housing temperature of a first-order system with KNOWN parameters, exact per-second integration, DS18B20-like quantisation, stepped current."""
    rows, T = [], gamma / beta
    for k in range(seconds):
        I = 1.0 if (k // 90) % 2 == 0 else 4.0
        rows.append({"t": float(k), "housing": round(T / quant) * quant, "current": I})
        T_eq = (alpha * I * I + gamma) / beta
        T = T_eq + (T - T_eq) * math.exp(-beta)
    return rows


def test_thermal_rc_identification_recovers_the_known_parameters():
    alpha, beta, base = 0.004, 0.005, 25.0
    fit = P._fit_thermal_rc(_rc_rows(alpha, beta, beta * base))
    assert fit is not None
    err = {"alpha": abs(fit["alpha"] - alpha) / alpha, "beta": abs(fit["beta"] - beta) / beta, "base_c": abs(fit["base_c"] - base)}
    print("thermal RC recovery error:", err)
    assert err["alpha"] < 0.15 and err["beta"] < 0.15 and err["base_c"] < 3.0            # a 10 s forward-Euler lag and quantisation bias it by a few percent


def test_thermal_rc_identification_abstains_on_data_that_cannot_identify_it():
    flat = [{"t": float(k), "housing": 30.0, "current": 2.0} for k in range(300)]
    assert P._fit_thermal_rc(flat) is None                                                # no excitation: no model, not a made-up one
    assert P._fit_thermal_rc(flat[:20]) is None
