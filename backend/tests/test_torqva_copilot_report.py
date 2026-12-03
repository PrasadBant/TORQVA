"""Copilot report generation: deterministic, provenance-labelled, honest about limits. No model, no device."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from torqva.intelligence import copilot_report as R  # noqa: E402
from torqva.intelligence.diagnostics import DiagnosticsService  # noqa: E402
from torqva.intelligence.incidents import IncidentRegistry  # noqa: E402


class Svc:
    bridge = None
    orch = None
    running = False


@pytest.fixture(scope="module")
def diag(tmp_path_factory):
    d = DiagnosticsService(Svc(), IncidentRegistry(None), sessions_dir=tmp_path_factory.mktemp("s"))
    d.continuous.sessions_dir = tmp_path_factory.mktemp("c")
    return d


@pytest.mark.parametrize("kind", sorted(R.KINDS))
def test_every_report_kind_builds_with_all_required_sections(diag, kind):
    rep = R.build(diag, "PHYSICAL", kind)
    heads = [h for h, _ in rep["sections"]]
    assert any("Executive summary" in h for h in heads) and any("Limitations" in h for h in heads) and any("Further validation" in h for h in heads)
    assert any("Uncertainty" in h for h in heads) and any("Recommendations" in h for h in heads) and any("Measurements" in h for h in heads)
    assert rep["markdown"].startswith("# ")


def test_disconnected_physical_report_has_no_fabricated_readings_and_says_so(diag):
    rep = R.build(diag, "PHYSICAL", "health")
    md = rep["markdown"]
    assert rep["meta"]["live_measurements"] is False
    assert "No live physical measurement is available" in md and "SIMULATED" not in md.split("## 3.")[0].replace("Data source", "")
    assert "No live physical measurements existed" in md


def test_simulation_report_is_labelled_simulated_not_physical_validation(diag):
    md = R.build(diag, "SIMULATION", "anomaly")["markdown"]
    assert "Data source: SIMULATED" in md and "not physical validation" in md and "Verified physical findings: none (simulation)" in md


def test_report_is_advisory_and_claims_no_accuracy_or_action(diag):
    md = R.build(diag, "SIMULATION", "recommendations")["markdown"]
    assert "do not operate the motor" in md and "not evidence that an action was taken" in md
    assert "% accurate" not in md and "certified" in md.lower()


def test_pdf_export_is_a_valid_pdf(diag):
    pdf = R.pdf(R.build(diag, "SIMULATION", "health"))
    assert pdf.startswith(b"%PDF-1.4") and pdf.rstrip().endswith(b"%%EOF")
