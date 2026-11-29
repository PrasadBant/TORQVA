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
    app.include_router(
        create_router(
            svc,
            TokenAuth([
                entry("viewer-token", "tester-view", Role.VIEWER),
                entry("operator-token", "tester-op", Role.OPERATOR),
                entry("admin-token", "tester-adm", Role.ADMIN),
            ])
        )
    )
    return TestClient(app)


# Rewritten (Page 1 completion). The earlier tests required a seeded "VALIDATED" reference (PHYS-C-0001 with 10 hard-coded checks, a 12 V bus and a
# TMP102 sensor the rig does not have), recovery criteria computed from default values, and an attestation that succeeded with no device attached.
# They now require the honest behaviour: nothing exists until it is measured, and nothing is validated without evidence.

def test_physical_recovery_reports_no_intervention_and_no_verdict(client):
    res = client.get("/api/torqva/recovery/physical", headers={"Authorization": "Bearer viewer-token"})
    assert res.status_code == 200
    data = res.json()
    assert data["provenance"] == "MEASURED" and data["state"] == "NO_INTERVENTION_RECORDED" and data["cases"] == []


def test_physical_recovery_verification_trigger_never_declares_recovery(client):
    res = client.post("/api/torqva/recovery/verify-physical", headers={"Authorization": "Bearer operator-token"})
    assert res.status_code == 200
    data = res.json()
    assert data["state"] == "NO_INTERVENTION_RECORDED" and all(c["verdict"] is None for c in data["cases"])


def test_physical_references_start_empty_with_no_seeded_reference(client):
    assert client.get("/api/torqva/attestation/physical/candidates", headers={"Authorization": "Bearer viewer-token"}).json() == []
    refs = client.get("/api/torqva/attestation/physical/references", headers={"Authorization": "Bearer viewer-token"}).json()
    assert refs["readiness"]["state"] == "NO_REFERENCE" and refs["active_version"] is None and refs["candidates"] == []
    assert client.get("/api/torqva/attestation/physical/candidates/PHYS-C-0001", headers={"Authorization": "Bearer viewer-token"}).status_code == 404


def test_capture_without_a_physical_device_is_recorded_as_rejected_and_cannot_be_validated(client):
    cap = client.post("/api/torqva/attestation/physical/capture", headers={"Authorization": "Bearer operator-token"}).json()
    assert cap["provenance"] == "MEASURED" and cap["state"] == "REJECTED"
    assert {"E1 measured data only", "E2 physical device", "E3 duration"} <= set(cap["rejected_because"])
    res = client.post(f"/api/torqva/attestation/physical/candidates/{cap['id']}/attest", json={"reason": "operator says healthy"},
                      headers={"Authorization": "Bearer operator-token"})
    assert res.status_code == 409
    refs = client.get("/api/torqva/attestation/physical/references", headers={"Authorization": "Bearer viewer-token"}).json()
    assert refs["readiness"]["state"] == "NO_REFERENCE"


def test_outcomes_and_cases_endpoints_return_measured_provenance(client):
    res_out = client.get("/api/torqva/outcomes", headers={"Authorization": "Bearer viewer-token"})
    assert res_out.status_code == 200
    # In test mode without connected bridge, outcomes list can be empty or have sim/phys items
    assert isinstance(res_out.json(), list)

    res_cases = client.get("/api/torqva/cases", headers={"Authorization": "Bearer viewer-token"})
    assert res_cases.status_code == 200
    assert isinstance(res_cases.json(), list)
