"""GET /evaluation/applied serves the Phase 2 applied-intelligence results file read-only: null when absent, the file when its schema matches,
and a refusal for any other JSON, so the route can never be pointed at an arbitrary file and serve it."""
import hashlib
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient

from torqva.access.auth import TokenAuth
from torqva.api.routes import create_router
from torqva.service import SimulationService

TOK = "tok-viewer-p2"


def _client(monkeypatch):
    monkeypatch.setenv("TORQVA_TOKENS", json.dumps([{"sha256": hashlib.sha256(TOK.encode()).hexdigest(), "user": "v", "role": "viewer"}]))
    app = FastAPI()
    app.include_router(create_router(SimulationService(), TokenAuth.from_env()))
    return TestClient(app, raise_server_exceptions=False)


def test_applied_results_route(monkeypatch, tmp_path):
    c = _client(monkeypatch)
    H = {"Authorization": f"Bearer {TOK}"}
    url = "/api/torqva/evaluation/applied"
    assert c.get(url).status_code in (401, 403)
    monkeypatch.setenv("TORQVA_P2_APPLIED_RESULTS", str(tmp_path / "absent.json"))
    r = c.get(url, headers=H)
    assert r.status_code == 200 and r.json() is None
    good = tmp_path / "good.json"
    good.write_text(json.dumps({"schema": "torqva.p2.applied.results/1", "label": "SIMULATION", "benchmarks": []}), encoding="utf-8")
    monkeypatch.setenv("TORQVA_P2_APPLIED_RESULTS", str(good))
    r = c.get(url, headers=H)
    assert r.status_code == 200 and r.json()["schema"] == "torqva.p2.applied.results/1"
    other = tmp_path / "other.json"
    other.write_text(json.dumps({"secret": "x"}), encoding="utf-8")
    monkeypatch.setenv("TORQVA_P2_APPLIED_RESULTS", str(other))
    r = c.get(url, headers=H)
    assert r.status_code == 500 and "secret" not in r.text
