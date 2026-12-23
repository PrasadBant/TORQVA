"""Every /api/torqva route of the application main.py builds, read from the application itself: none may answer without a token, and a role below the route's own is
refused. A new route without authentication fails here without anyone listing it. No body that could change anything is sent with a sufficient role."""
import re

import pytest
from fastapi.routing import APIRoute, APIWebSocketRoute
from fastapi.testclient import TestClient

from torqva.models.schemas import Role

from test_torqva_p7_web_edge import H, P, load_main

# Without a bearer token by design. The OTA downloads take a one-time token in the query string; the two sockets authenticate inside the connection.
DOWNLOAD_TOKEN_ROUTES = {("GET", P + "/firmware/ota/{rid}/manifest"), ("GET", P + "/firmware/ota/{rid}/image")}
SOCKETS = {P + "/ws", P + "/device/link"}
RANK = {Role.VIEWER: 0, Role.OPERATOR: 1, Role.ADMIN: 2}


def walk(routes, prefix=""):
    """(route, full path) for every route, also inside routers FastAPI mounts without flattening them."""
    for r in routes:
        inner = getattr(r, "original_router", None)
        if inner is not None:
            yield from walk(inner.routes, prefix + getattr(r.include_context, "prefix", ""))
        else:
            yield r, prefix + getattr(r, "path", "")


def declared_role(dependant):
    """The highest Role closed over by any dependency of the route (the need(role) pattern of every router)."""
    found = []
    for d in dependant.dependencies:
        for cell in getattr(d.call, "__closure__", None) or ():
            if isinstance(cell.cell_contents, Role):
                found.append(cell.cell_contents)
        inner = declared_role(d)
        found += [inner] if inner else []
    return max(found, key=RANK.get) if found else None


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    mp = pytest.MonkeyPatch()
    mod = load_main(mp, tmp_path_factory.mktemp("matrix"))
    http, sockets = [], set()
    for route, path in walk(mod.app.routes):
        if not path.startswith(P):
            continue
        if isinstance(route, APIWebSocketRoute):
            sockets.add(path)
        else:
            assert isinstance(route, APIRoute), f"{path}: a {type(route).__name__} under {P} is not covered by this test"
            http += [(m, path, declared_role(route.dependant)) for m in route.methods]
    yield TestClient(mod.app), http, sockets
    mp.undo()


def url(path):
    return re.sub(r"\{[^}]+\}", "1", path)


def test_the_walk_sees_the_whole_api(built):
    _, http, sockets = built
    assert len(http) > 200 and sockets == SOCKETS
    assert DOWNLOAD_TOKEN_ROUTES <= {(m, p) for m, p, _ in http}


def test_no_route_answers_without_a_token(built):
    c, http, _ = built
    wrong = []
    for method, path, _ in http:
        want = 403 if (method, path) in DOWNLOAD_TOKEN_ROUTES else 401
        for headers in ({}, H("not-a-token")):
            got = c.request(method, url(path), headers=headers).status_code
            if got != want:
                wrong.append((method, path, got))
    assert not wrong


def test_a_role_below_the_route_is_refused(built):
    c, http, _ = built
    wrong, checked = [], 0
    for method, path, need in http:
        for token, have in (("v-tok", Role.VIEWER), ("o-tok", Role.OPERATOR)):
            if need and RANK[have] < RANK[need]:
                checked += 1
                got = c.request(method, url(path), headers=H(token), json=None if method == "GET" else {}).status_code
                if got != 403:
                    wrong.append((method, path, have.value, got))
    assert not wrong and checked > 60


def test_every_route_declares_a_role(built):
    _, http, _ = built
    # edge_ai_routes checks "viewer" inside its own principal(); everything else names its role in the dependency.
    missing = [(m, p) for m, p, need in http if need is None and not p.startswith(P + "/edge-ai/") and (m, p) not in DOWNLOAD_TOKEN_ROUTES]
    assert not missing
