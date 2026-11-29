import hashlib
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from torqva.api.routes import create_router
from torqva.access.auth import TokenAuth
from torqva.models.schemas import Role
from torqva.service import SimulationService


def entry(token, user, role):
    return {"sha256": hashlib.sha256(token.encode()).hexdigest(), "user": user, "role": role}


@pytest.fixture
def client(tmp_path):
    svc = SimulationService(str(tmp_path / "store.db"))
    app = FastAPI()
    app.include_router(create_router(svc, TokenAuth([entry("viewer-token", "tester", Role.VIEWER)])))
    return TestClient(app)


def test_physical_evaluation_reports_only_measured_statistics_and_says_what_is_unavailable(client):
    # Rewritten (Page 1 completion): the earlier schema required a tracking error, an anomaly "score"/"threshold" and a packet delivery rate that the
    # endpoint produced from default values (0 rpm, 12 V, 25 °C) and an invented detector; with no device every statistic must be absent, with a reason.
    res = client.get("/api/torqva/evaluation/physical", headers={"Authorization": "Bearer viewer-token"})
    assert res.status_code == 200
    data = res.json()
    assert data["provenance"] == "MEASURED" and data["honest"] is True and data["live"] is False and data["sample_count"] == 0
    assert data["speed"]["measured"] is None and data["electrical"]["bus_voltage_v"] is None and data["thermal"]["housing_c"] is None
    assert data["detector"]["status"] == "NOT_AVAILABLE" and data["benchmark"]["status"] == "NOT_AVAILABLE"
    assert data["motion"]["vibration_rms"]["source"] == "UNAVAILABLE" if data["motion"]["vibration_rms"] else True


def test_physical_evaluation_requires_viewer_auth(client):
    res = client.get("/api/torqva/evaluation/physical")
    assert res.status_code in (401, 403)
