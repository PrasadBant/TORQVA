"""The attestation routes start a default simulation run when none exists. When the simulation model cannot be initialised they must answer
409 "model unavailable" and start nothing (no run, no incident pipeline), not fail with a 500 or fall back to another model."""
import hashlib
import sys
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent))

from torqva.access.auth import TokenAuth
from torqva.api.routes import create_router
from torqva.service import SimulationService
from torqva.sim_model_store import ModelUnavailable

P = "/api/torqva"
TOK = "o"
ENTRIES = [{"sha256": hashlib.sha256(TOK.encode()).hexdigest(), "user": "olga", "role": "operator"}]


def _client(monkeypatch):
    svc = SimulationService()

    def unavailable(*a, **k):
        raise ModelUnavailable("live detector fit failed for supply 13.4 V: test")
    monkeypatch.setattr(svc, "start", unavailable)
    app = FastAPI()
    app.include_router(create_router(svc, TokenAuth(ENTRIES)))
    return svc, TestClient(app, raise_server_exceptions=False)


def test_capture_without_a_model_is_409_and_starts_nothing(monkeypatch):
    svc, c = _client(monkeypatch)
    r = c.post(f"{P}/attestation/candidates", headers={"Authorization": f"Bearer {TOK}"})
    assert r.status_code == 409, r.text
    assert "model unavailable" in r.json()["detail"]
    assert svc.orch is None


def test_warmup_hold_without_a_model_is_409_and_starts_nothing(monkeypatch):
    svc, c = _client(monkeypatch)
    r = c.post(f"{P}/attestation/warmup/start", json={"seconds": 60, "reason": "Reviewed telemetry summary; motor looked steady and quiet."},
               headers={"Authorization": f"Bearer {TOK}"})
    assert r.status_code == 409, r.text
    assert svc.orch is None
