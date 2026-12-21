"""Phase 2 core candidates: contract checks that need no suite (synthetic rows only)."""
import numpy as np
import pytest

from torqva.analysis import sim_evaluation as se
from torqva.analysis.candidates import selection as sel
from torqva.analysis.candidates.anomaly import RobustRegimeCandidate, noise_series
from torqva.analysis.candidates.diagnosis import DiagnosisCandidate
from torqva.analysis.candidates.forecast import ForecastCandidate


@pytest.mark.parametrize("factory,kw", [(sel.anomaly_factory, dict(noise=False, gate="transient_aware")), (sel.diagnosis_factory, {}),
                                          (sel.prediction_factory, dict(base="persistence"))])
def test_factories_declare_columns_and_no_forbidden_inputs(factory, kw):
    c = factory({"factory_kwargs": kw})
    use = se.feature_usage(c)
    assert use["declared"] and not use["forbidden_columns"]


def test_forecast_rejects_unknown_base():
    with pytest.raises(ValueError):
        ForecastCandidate("rul")


def test_noise_series_is_causal_and_scales_with_jitter():
    rng = np.random.RandomState(0)
    rows = lambda s: [{"current": 2.0 + s * rng.randn()} for _ in range(200)]
    lo, hi = noise_series(rows(0.01)), noise_series(rows(0.05))
    assert np.nanmedian(hi) > 2 * np.nanmedian(lo)
    a = rows(0.02)
    b = a[:100] + [{"current": 9.0}] * 100
    x, y = noise_series(a), noise_series(b)
    assert np.allclose(x[:100], y[:100], equal_nan=True)      # later rows never change earlier estimates


def test_diagnosis_without_classes_returns_none():
    assert DiagnosisCandidate().classify([], [], [], {}, None) is None
