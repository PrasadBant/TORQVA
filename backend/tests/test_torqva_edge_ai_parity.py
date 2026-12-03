"""Python <-> firmware parity for Edge Neural AI: the REAL C++ feature extractor, INT8 runtime and state machine (edge_host harness) against the reference.

Build the harness first:  cd firmware && pio run -e edge_host
Host execution only: this proves numerical agreement of the two implementations, not ESP32-S3 timing or physical behaviour.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from torqva.edge_ai import dataset as D
from torqva.edge_ai import model as M
from torqva.edge_ai import parity as P
from torqva.edge_ai import registry as R
from torqva.edge_ai import schema as S
from torqva.edge_ai import synth

pytestmark = pytest.mark.skipif(not (P.available() and R.versions()), reason="edge_host harness not built (cd firmware && pio run -e edge_host)")


@pytest.fixture(scope="module")
def art():
    return R.load("ea-0.1.0")


def _windows():
    words, rpm = [], []
    for k, sev in (("healthy", 0.0), ("imbalance", 0.75), ("bearing", 1.0), ("looseness", 1.0), ("electrical", 0.5), ("ambient_noise", 0.0), ("clipping", 0.0), ("mic_dropout", 0.0)):
        s = synth.make_session(5151, k, sev, n_windows=25)
        words.append(s.words)
        rpm.append(s.rpm)
    return np.concatenate(words), np.concatenate(rpm)


def test_firmware_features_match_the_reference_within_float32_tolerance():
    w, r = _windows()
    res = P.feature_parity(w, r)
    assert res["windows"] > 150
    assert res["quality_agreement"] == 1.0
    for name, v in res["per_feature"].items():
        scale = max(abs(float(np.nanmax(np.abs(P.extract(w)[0][:, S.FEATURE_NAMES.index(name)])))), 1.0)
        assert v["max_abs"] < 2e-5 * scale + 1e-2 * (name == "centroid_hz"), (name, v)
    assert res["max_rel_overall"] < 5e-3                                 # worst case is kurtosis, whose true value is near zero


def test_int32_accumulators_are_bit_identical_to_the_python_int8_reference(art):
    tr = D.build_table("test_main")
    u = tr.usable()
    x = M.model_inputs(tr.feats[u][::7][:1500], tr.rpm[u][::7][:1500], art.norm)
    res = P.model_parity(art, x)
    assert res["accumulators_bit_identical"] == res["vectors"] == len(x)
    assert res["max_rel_mse_diff"] < 1e-5


def test_firmware_state_machine_matches_python_on_a_mixed_stream(art):
    te = D.build_table("test_main")
    idx = np.r_[0:1500, 20000:21500]                                     # healthy start, then fault, nuisance and dropout sessions
    idx = idx[idx < len(te)]
    res = P.state_parity(art, te.feats[idx], te.quality[idx], te.rpm[idx])
    assert res["state_mismatches"] == 0
    assert {S.ST_NORMAL, S.ST_ANOMALY} <= set(res["states_seen"])


def test_firmware_abstains_exactly_like_the_reference_on_unusable_input(art):
    f = np.zeros((6, S.N_FEATURES))
    q = np.array([S.Q_OK, S.Q_NO_SIGNAL, S.Q_CLIPPED, S.Q_OK, S.Q_BAD_FEATURES, S.Q_OK], dtype=np.int8)
    rpm = np.array([1500.0, 1500.0, 1500.0, 0.0, 1500.0, 40.0])
    assert P.state_parity(art, f, q, rpm)["state_mismatches"] == 0


def test_firmware_model_hash_matches_python_compiled_model_hash_bit_for_bit(art):
    res = P.hash_parity(art)
    assert res["match"] is True
    assert res["firmware_model_version"] == art.version
    assert res["firmware_feature_version"] == S.FEATURE_VERSION
    assert res["firmware_model_loaded"] is True
    assert res["firmware_model_hash"] == res["python_model_hash"]
    assert res["firmware_model_hash"] == art.meta["artifacts"]["model_hash"]
    assert res["firmware_model_hash"] != art.meta["artifacts"]["int8_model.npz"][:16]
