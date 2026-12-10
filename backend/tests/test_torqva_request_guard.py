"""Authenticate before reading a body, and bound the body: the handler must not run (and the body must not be read) for an anonymous or oversized request."""
import asyncio
import hashlib
import os
import re
import sys
from pathlib import Path

os.environ.setdefault("PYTEST_CURRENT_TEST", "x")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx  # noqa: E402
import pytest  # noqa: E402
from fastapi import Depends, FastAPI, File, Header, HTTPException, UploadFile  # noqa: E402

from torqva.access.auth import TokenAuth  # noqa: E402
from torqva.api.request_guard import DEFAULT_LIMIT, MiB, RequestGuard, default_rules  # noqa: E402

TOKEN = "guard-test-token"
AUTH = TokenAuth([{"sha256": hashlib.sha256(TOKEN.encode()).hexdigest(), "user": "t", "role": "viewer"}])
H = {"Authorization": f"Bearer {TOKEN}"}
UP = "/api/torqva/firmware/releases"
IMPORT = "/api/torqva/recording/import"


def build(auth=AUTH):
    calls = {"n": 0, "bytes": 0}
    app = FastAPI()

    def principal(authorization: str = Header(default=None)):
        t = authorization[7:].strip() if authorization and authorization.lower().startswith("bearer ") else None
        if auth.authenticate(t) is None:
            raise HTTPException(401, "invalid or missing bearer token", headers={"WWW-Authenticate": "Bearer"})
        return True

    @app.post(UP)
    async def up(file: UploadFile = File(...), _=Depends(principal)):
        calls["n"] += 1
        calls["bytes"] += len(await file.read())
        return {"ok": True}

    @app.post(IMPORT)
    async def imp(body: dict, _=Depends(principal)):
        calls["n"] += 1
        return {"ok": True}

    @app.post("/api/torqva/limits")
    async def lim(body: dict, _=Depends(principal)):
        calls["n"] += 1
        return {"ok": True}

    @app.get("/api/torqva/thing")
    async def thing(_=Depends(principal)):
        calls["n"] += 1
        return {"ok": True}

    @app.get("/api/health")
    async def health():
        return {"status": "ok"}

    app.add_middleware(RequestGuard, auth=auth)
    return app, calls


def client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


def run(coro):
    return asyncio.run(coro)


async def _chunks(total, size=64 * 1024):
    sent = 0
    while sent < total:
        n = min(size, total - sent)
        sent += n
        yield b"x" * n


def test_an_anonymous_upload_is_refused_before_its_body_is_read():
    app, calls = build()

    async def go():
        async with client(app) as c:
            big = {"file": ("fw.bin", b"\0" * (3 * MiB), "application/octet-stream")}
            r = await c.post(UP, files=big)                                                       # no token
            r2 = await c.post(UP, files=big, headers={"Authorization": "Bearer wrong"})
            r3 = await c.post(UP, content=_chunks(10 * MiB), headers={"content-type": "application/octet-stream"})      # chunked, no token
            return r, r2, r3
    r, r2, r3 = run(go())
    assert (r.status_code, r2.status_code, r3.status_code) == (401, 401, 401)
    assert r.json() == {"detail": "invalid or missing bearer token"} and r.headers["www-authenticate"] == "Bearer"
    assert calls["n"] == 0                                                                   # the handler never ran


def test_an_unconfigured_backend_answers_503_without_reading_the_body():
    app, calls = build(TokenAuth([]))
    r = run(_post(app, "/api/torqva/limits", json={"a": 1}))
    assert r.status_code == 503 and "disabled" in r.json()["detail"] and calls["n"] == 0


async def _post(app, path, **kw):
    async with client(app) as c:
        return await c.post(path, **kw)


def test_a_declared_oversize_body_is_refused_with_413_and_never_reaches_the_handler():
    app, calls = build()
    r = run(_post(app, "/api/torqva/limits", content=b"{" + b" " * (DEFAULT_LIMIT + 10) + b"}", headers={**H, "content-type": "application/json"}))
    assert r.status_code == 413 and r.json()["detail"]["code"] == "TOO_LARGE" and calls["n"] == 0
    up_limit = dict((rx.pattern, n) for rx, n in default_rules())[r"^/api/torqva/firmware/releases$"]
    r = run(_post(app, UP, files={"file": ("fw.bin", b"\0" * (up_limit + 10), "application/octet-stream")}, headers=H))
    assert r.status_code == 413 and calls["n"] == 0


def test_a_chunked_body_without_content_length_is_counted_and_cut_off():
    app, calls = build()
    r = run(_post(app, "/api/torqva/limits", content=_chunks(DEFAULT_LIMIT + 256 * 1024), headers={**H, "content-type": "application/json"}))
    assert r.status_code == 413 and calls["n"] == 0
    async def multipart(total):                                                              # a VALID chunked multipart upload, so the cut-off is by size and not by a parse error
        yield b'--BND\r\nContent-Disposition: form-data; name="file"; filename="a.bin"\r\nContent-Type: application/octet-stream\r\n\r\n'
        async for part in _chunks(total):
            yield part
        yield b"\r\n--BND--\r\n"
    r = run(_post(app, UP, content=multipart(6 * MiB), headers={**H, "content-type": "multipart/form-data; boundary=BND"}))
    assert r.status_code == 413 and calls["n"] == 0
    r = run(_post(app, UP, content=multipart(1 * MiB), headers={**H, "content-type": "multipart/form-data; boundary=BND"}))      # the same stream under the cap is accepted
    assert r.status_code == 200 and calls["bytes"] == 1 * MiB


def test_legitimate_bodies_near_their_cap_pass():
    app, calls = build()
    fw = 3264 * 1024                                                                       # a full-size image for the default inactive OTA partition
    r = run(_post(app, UP, files={"file": ("fw.bin", b"\1" * fw, "application/octet-stream")}, headers=H))
    assert r.status_code == 200 and calls["bytes"] == fw
    r = run(_post(app, IMPORT, json={"x": "y" * (20 * MiB)}, headers=H))                   # a large historical dataset import (the application's own cap is 25 MiB)
    assert r.status_code == 200
    r = run(_post(app, "/api/torqva/limits", json={"v": "z" * (1 * MiB)}, headers=H))
    assert r.status_code == 200


def test_reads_options_health_and_other_scopes_are_not_touched():
    app, calls = build()

    async def go():
        async with client(app) as c:
            return (await c.get("/api/health"), await c.get("/api/torqva/thing"), await c.get("/api/torqva/thing", headers=H),
                    await c.options("/api/torqva/limits"))
    health, anon_get, get, opt = run(go())
    assert health.status_code == 200
    assert anon_get.status_code == 401 and get.status_code == 200                           # a GET is still decided by the route's own dependency
    assert opt.status_code in (200, 405) and calls["n"] == 1


def test_a_path_outside_the_authenticated_api_still_gets_the_routers_404():
    app, calls = build()
    r = run(_post(app, "/api/motor", json={"a": 1}))
    assert r.status_code in (404, 405) and calls["n"] == 0                                  # retired routes keep answering "not found", not 401/503


def test_a_malformed_content_length_is_a_400_not_a_crash():
    app, _ = build()
    r = run(_post(app, "/api/torqva/limits", content=b"{}", headers={**H, "content-length": "abc", "content-type": "application/json"}))
    assert r.status_code in (400, 413)                                                      # h11 may reject it first; the guard never raises


def test_the_main_application_installs_the_guard_inside_cors(monkeypatch):
    import hashlib as _h
    import json as _j
    monkeypatch.setenv("TORQVA_TOKENS", _j.dumps([{"sha256": _h.sha256(b"main-guard-token").hexdigest(), "user": "t", "role": "admin"}]))
    monkeypatch.setenv("TORQVA_AUTOCONNECT", "0")
    import importlib.util
    spec = importlib.util.spec_from_file_location("torqva_main_under_test", Path(__file__).resolve().parents[1] / "main.py")     # this file's own backend, whatever `main` other tests bound
    main = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(main)
    names = [m.cls.__name__ for m in main.app.user_middleware]                              # outermost first
    assert "RequestGuard" in names and names.index("CORSMiddleware") < names.index("RequestGuard")
    from fastapi.testclient import TestClient
    c = TestClient(main.app)
    r = c.post("/api/torqva/firmware/releases", files={"file": ("a.bin", b"x", "application/octet-stream")}, headers={"Origin": "http://localhost:5173"})
    assert r.status_code == 401 and r.headers.get("access-control-allow-origin") == "http://localhost:5173"      # the early answer still carries CORS headers
