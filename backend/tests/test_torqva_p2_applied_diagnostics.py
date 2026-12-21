"""Phase 2 applied: the C4 variant switches are off by default and change nothing when off; the sticky-OOD variant only ever ADDS the flag."""
import numpy as np

from torqva.analysis.diagnostics import DiagnosticsModel, OutcomeModel, HYPS
from torqva.analysis.hypotheses import Posterior


def _dm():
    dm = DiagnosticsModel()
    mu = {h: np.array([float(i)]) for i, h in enumerate(HYPS)}
    var = {h: np.array([0.05]) for h in HYPS}
    dm.models["T1"] = OutcomeModel(mu, var, ood_thr=-5.0)
    return dm


def _post(ood):
    return Posterior({h: 1.0 / len(HYPS) for h in HYPS}, 10, ood)


def test_defaults_are_the_shipped_behaviour():
    dm = DiagnosticsModel()
    assert dm.ood_sticky is False
    assert dm.fitted_on == "compat_24v"


def test_default_recomputes_ood_from_the_test_outcome_alone():
    dm = _dm()
    obs = np.array([1.0])                                   # a familiar outcome
    assert dm.update(_post(True), "T1", obs).ood is False   # shipped: the evidence-level flag is dropped


def test_sticky_keeps_an_existing_flag_and_never_creates_one():
    dm = _dm(); dm.ood_sticky = True
    familiar = np.array([1.0])
    assert dm.update(_post(True), "T1", familiar).ood is True
    assert dm.update(_post(False), "T1", familiar).ood is False


def test_probabilities_are_identical_with_and_without_the_switch():
    a, b = _dm(), _dm(); b.ood_sticky = True
    obs = np.array([2.2])
    pa, pb = a.update(_post(False), "T1", obs), b.update(_post(False), "T1", obs)
    assert {h: round(p, 12) for h, p in pa.probs.items()} == {h: round(p, 12) for h, p in pb.probs.items()}
