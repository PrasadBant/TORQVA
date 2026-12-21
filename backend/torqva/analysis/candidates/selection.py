"""Factories for the Phase 2 pre-registered selections (`docs/reports/ai-intelligence-v2/selection/*.json`, schema torqva.p2.selection/1).
Each is `callable(selection: dict) -> sim_evaluation.Candidate`; the constructor parameters come from the selection's `factory_kwargs`.
Nothing here is wired into a service: the shipped default stays the existing model in both modes."""
from __future__ import annotations

from torqva.analysis import sim_evaluation as se
from torqva.analysis.candidates.anomaly import RobustRegimeCandidate
from torqva.analysis.candidates.diagnosis import DiagnosisCandidate
from torqva.analysis.candidates.forecast import ForecastCandidate


def anomaly_factory(selection: dict) -> se.Candidate:
    return RobustRegimeCandidate(**(selection.get("factory_kwargs") or {}))


def diagnosis_factory(selection: dict) -> se.Candidate:
    return DiagnosisCandidate(**(selection.get("factory_kwargs") or {}))


def prediction_factory(selection: dict) -> se.Candidate:
    return ForecastCandidate(**(selection.get("factory_kwargs") or {}))
