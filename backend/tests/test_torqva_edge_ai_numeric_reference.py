"""Edge AI feature extraction against INDEPENDENT numerical ground truth (closed-form signals, scipy, known statistics of noise) - not against the firmware port or a stored
golden file. The parity tests prove firmware == reference; these prove the reference itself computes what its names say."""
import math
import os
import sys
from pathlib import Path

os.environ.setdefault("PYTEST_CURRENT_TEST", "x")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np  # noqa: E402
import pytest  # noqa: E402

scipy_signal = pytest.importorskip("scipy.signal")
scipy_stats = pytest.importorskip("scipy.stats")

from torqva.edge_ai import features as F  # noqa: E402
from torqva.edge_ai import schema as S  # noqa: E402

N, FS = S.WINDOW, S.SAMPLE_RATE_HZ
IDX = {n: i for i, n in enumerate(S.FEATURE_NAMES)}
T = np.arange(N) / FS


def sine(amp, f_hz, phase=0.0):
    return amp * np.sin(2 * np.pi * f_hz * T + phase)


def feats(x):
    f, q = F.extract(F.words_from_float(np.asarray(x)))
    return f[0], int(q[0])


def test_the_level_of_a_sine_is_its_rms_in_dbfs():
    for amp in (0.9, 0.5, 0.1, 0.01):
        f, q = feats(sine(amp, 1000.0))
        assert q == S.Q_OK
        assert f[IDX["dbfs"]] == pytest.approx(20 * math.log10(amp / math.sqrt(2)), abs=0.02), amp      # -3.92, -9.03, -23.0, -43.0 dBFS


def test_a_tone_in_the_centre_of_a_bin_puts_a_quarter_of_its_amplitude_squared_in_that_bin_and_the_right_band_wins():
    f, _ = feats(sine(0.8, 1000.0))                                                # 1000 Hz / 15.625 Hz = bin 64 exactly
    w = scipy_signal.get_window("hann", N, fftbins=False)                          # symmetric Hann, as specified
    x = F.float_from_words(F.words_from_float(sine(0.8, 1000.0)))
    x = x - x.mean()
    spec = np.fft.rfft(x * w)
    p = np.abs(spec) ** 2 / w.sum() ** 2
    assert p[64] == pytest.approx(0.8 ** 2 / 4, rel=0.02)                          # amplitude-squared scaling: A^2/4 in the centre bin
    band = int(np.argmax([f[IDX[f"band{i}_db"]] for i in range(S.N_BANDS)]))
    assert S.BAND_EDGES_BINS[band] <= 64 < S.BAND_EDGES_BINS[band + 1]            # the band that contains bin 64
    ref_db = 10 * math.log10(p[S.BAND_EDGES_BINS[band]:S.BAND_EDGES_BINS[band + 1]].sum() + S.EPS_POWER)
    assert f[IDX[f"band{band}_db"]] == pytest.approx(ref_db, abs=0.05)


def test_zero_crossing_rate_crest_factor_and_kurtosis_of_a_sine_are_the_closed_form_values():
    f, _ = feats(sine(0.7, 1000.0, phase=0.3))
    assert f[IDX["zcr"]] == pytest.approx(2 * 1000.0 / FS, abs=0.003)             # two crossings per period
    assert f[IDX["crest"]] == pytest.approx(math.sqrt(2), rel=0.02)
    assert f[IDX["kurtosis"]] == pytest.approx(-1.5, abs=0.03)                    # excess kurtosis of a sine


def test_kurtosis_and_flatness_of_white_noise_match_theory():
    rng = np.random.default_rng(7)
    ks, fl, ent, cen = [], [], [], []
    for _ in range(300):
        f, q = feats(rng.normal(0, 0.05, N))
        assert q == S.Q_OK
        ks.append(f[IDX["kurtosis"]])
        fl.append(f[IDX["flatness"]])
        ent.append(f[IDX["entropy"]])
        cen.append(f[IDX["centroid_hz"]])
    assert np.mean(ks) == pytest.approx(0.0, abs=0.1)                             # Gaussian: excess kurtosis 0
    assert np.mean(fl) == pytest.approx(math.exp(-0.5772156649), abs=0.03)       # GM/AM of a chi-square(2) periodogram = exp(-Euler gamma) = 0.5615
    assert np.mean(ent) > 0.9                                                      # a flat spectrum has near-maximal normalised entropy
    assert np.mean(cen) == pytest.approx((4 + 511) / 2 * S.BIN_HZ, rel=0.05)      # centre of the analysed bins [4, 512)
    ref_kurt = [scipy_stats.kurtosis(np.random.default_rng(i).normal(0, 1, N), fisher=True, bias=True) for i in range(3)]
    mine = [feats(np.random.default_rng(i).normal(0, 0.1, N))[0][IDX["kurtosis"]] for i in range(3)]
    assert mine == pytest.approx(ref_kurt, abs=0.02)                              # same estimator as scipy's population excess kurtosis (up to 24-bit quantisation)


def test_dc_offset_does_not_change_the_features():
    base, _ = feats(sine(0.4, 700.0))
    offs, q = feats(sine(0.4, 700.0) + 0.3)
    assert q == S.Q_OK
    above_floor = base > -100.0                                                    # bands below -100 dBFS are 24-bit quantisation noise, which a DC shift re-rounds
    assert above_floor.sum() >= 12
    assert offs[above_floor] == pytest.approx(base[above_floor], abs=1e-3)


def test_silence_and_a_constant_are_no_signal_never_a_number():
    for x in (np.zeros(N), np.full(N, 0.25)):
        f, q = feats(x)
        assert q == S.Q_NO_SIGNAL and np.isnan(f).all()


def test_a_full_scale_square_wave_is_flagged_clipped_and_a_normal_sine_is_not():
    sq = np.where(np.sin(2 * np.pi * 500.0 * T) >= 0, 1.0, -1.0)
    assert feats(sq)[1] == S.Q_CLIPPED
    assert feats(sine(0.5, 500.0))[1] == S.Q_OK


def test_spectral_rolloff_of_a_pure_tone_sits_at_the_tone():
    f, _ = feats(sine(0.6, 1000.0))
    assert f[IDX["rolloff_hz"]] == pytest.approx(1000.0, abs=3 * S.BIN_HZ)


def test_parseval_holds_for_the_windowed_spectrum_the_features_are_built_on():
    rng = np.random.default_rng(3)
    x = rng.normal(0, 0.1, N)
    w = scipy_signal.get_window("hann", N, fftbins=False)
    xw = (x - x.mean()) * w
    full = np.fft.fft(xw)
    assert (np.abs(full) ** 2).sum() / N == pytest.approx((xw ** 2).sum(), rel=1e-9)
    spec = np.fft.rfft(xw)
    one_sided = np.abs(spec[0]) ** 2 + 2 * (np.abs(spec[1:-1]) ** 2).sum() + np.abs(spec[-1]) ** 2
    assert one_sided / N == pytest.approx((xw ** 2).sum(), rel=1e-9)


def test_features_are_deterministic_and_batch_equals_single():
    rng = np.random.default_rng(11)
    batch = F.words_from_float(rng.normal(0, 0.05, (5, N)))
    fb, qb = F.extract(batch)
    for i in range(5):
        fi, qi = F.extract(batch[i])
        assert np.array_equal(fi[0], fb[i], equal_nan=True) and int(qi[0]) == int(qb[i])
