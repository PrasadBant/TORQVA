"""Phase 5: an application built with the shared request-field adapters (app_build_cache.py) behaves exactly like one built without them."""
import pytest
from fastapi import Depends, FastAPI, Header, Query
from fastapi.testclient import TestClient
from pydantic import BaseModel, Field

import app_build_cache as cache
from torqva.access.auth import TokenAuth
from torqva.api.routes import create_router
from torqva.service import SimulationService


@pytest.fixture
def both():
    """Build something without and with the shared adapters."""
    def build(make):
        cache.uninstall()
        try:
            plain = make()
        finally:
            cache.install()
        return plain, make()
    yield build
    cache.install()


def test_the_complete_application_has_the_same_openapi_document(both):
    def make():
        app = FastAPI()
        app.include_router(create_router(SimulationService(), TokenAuth([])))
        return app
    a, b = both(make)
    assert len(a.routes) == len(b.routes) > 200 and a.openapi() == b.openapi()


def test_validation_and_its_error_messages_are_identical(both):
    def make():
        app = FastAPI()

        class Body(BaseModel):
            rpm: float = Field(ge=0, le=3000)

        @app.get("/a/{n}")
        def a(n: int, limit: int = Query(5, ge=1, le=9), flag: bool = False, x: float = 1.0, authorization: str | None = Header(None)):
            return [n, limit, flag, x, type(x).__name__, authorization]

        @app.get("/b/{n}")
        def b(n: str, limit: int = Query(7, ge=1, le=90), one: int = 1, dep: int = Depends(lambda limit: int(limit))):
            return [n, limit, one, type(one).__name__, dep]

        @app.post("/c")
        def c(body: Body):
            return body
        return TestClient(app)
    plain, shared = both(make)
    for path in ("/a/3", "/a/x", "/a/3?limit=0", "/a/3?limit=9&flag=yes", "/a/3?limit=10", "/a/3?x=q", "/b/x?limit=80", "/b/3?limit=91", "/b/3", "/b/3?one=true&limit=2"):
        r, s = plain.get(path, headers={"authorization": "k"}), shared.get(path, headers={"authorization": "k"})
        assert (r.status_code, r.json()) == (s.status_code, s.json()), path
    for body in ({"rpm": 5}, {"rpm": -1}, {"rpm": "x"}, {}):
        r, s = plain.post("/c", json=body), shared.post("/c", json=body)
        assert (r.status_code, r.json()) == (s.status_code, s.json()), body


def test_equal_looking_defaults_of_different_types_do_not_share_an_adapter():
    keys = {cache._exact(v) for v in (1, 1.0, True, "1", None)}
    assert len(keys) == 5
    with pytest.raises(TypeError):
        cache._exact(["rpm"])                                      # a mutable default is never part of a key
