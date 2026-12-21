"""Roles of the simulation model routes (mounted by create_simulation_router, which the feature-audit app does not mount):
GET /simulation/models/status is viewer and read-only (it starts no fit); POST /simulation/models/warm is operator; no token is refused."""
import hashlib
import sys
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent))

from torqva.access.auth import TokenAuth
from torqva.api.simulation_routes import create_simulation_router
from torqva.service import SimulationService

P = "/api/torqva"
H = lambda t: {"Authorization": f"Bearer {t}"}
TOKENS = [{"sha256": hashlib.sha256(b"v").hexdigest(), "user": "vera", "role": "viewer"},
          {"sha256": hashlib.sha256(b"o").hexdigest(), "user": "olga", "role": "operator"}]


def test_model_routes_roles_and_status_starts_no_fit(monkeypatch):
    svc = SimulationService()
    warmed = []
    monkeypatch.setattr(svc, "warm_models", lambda: warmed.append(1) or {"state": "fitting"})
    app = FastAPI()
    app.include_router(create_simulation_router(svc, TokenAuth(TOKENS)))
    c = TestClient(app)
    assert c.get(f"{P}/simulation/models/status").status_code in (401, 403)
    assert c.post(f"{P}/simulation/models/warm").status_code in (401, 403)
    r = c.get(f"{P}/simulation/models/status", headers=H("v"))
    assert r.status_code == 200
    body = r.json()
    assert body["state"] in ("not_initialised", "fitting", "ready", "failed") and body["physical_mode_fits_models"] is False
    assert warmed == []                                                       # reading the status never starts a fit
    assert c.post(f"{P}/simulation/models/warm", headers=H("v")).status_code == 403
    assert warmed == []
    assert c.post(f"{P}/simulation/models/warm", headers=H("o")).status_code == 200
    assert warmed == [1]


def test_under_pytest_the_real_data_dir_is_never_a_default_even_after_main_registers_it(monkeypatch):
    """test_torqva_request_guard.py executes backend/main.py in-process; that must not route later tests' engines to the operator's real backend/data."""
    from torqva import storage_paths as sp
    monkeypatch.delenv("TORQVA_DATA_DIR", raising=False)
    monkeypatch.setattr(sp, "_app_data_dir", None)
    sp.set_app_data_dir(sp.REAL_DATA_DIR)
    try:
        assert sp.default_store("recovery_verifications.json") is None
        monkeypatch.setenv("TORQVA_DATA_DIR", str(Path(__file__).parent))     # an explicit copy is still honoured
        assert sp.default_store("x.json") == Path(__file__).parent / "x.json"
    finally:
        sp.set_app_data_dir(None)
