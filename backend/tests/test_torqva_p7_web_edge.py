"""The web edge (torqva/access/web_guard.py), token expiry and the telemetry socket's limits, against the application main.py builds."""
import hashlib
import json
import logging
import time
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from torqva.access import auth as auth_module
from torqva.access import security_log
from torqva.access.auth import AuthConfigError, TokenAuth
from torqva.access.hardening import without_paths
from torqva.access.web_guard import HostGuard, allowed_hosts, content_security_policy, script_hashes
from torqva.api import device_routes
from torqva.service import SimulationService

P = "/api/torqva"
TOKENS = {"v-tok": "viewer", "o-tok": "operator", "a-tok": "admin"}


def entry(token, role, **more):
    return {"sha256": hashlib.sha256(token.encode()).hexdigest(), "user": role, "role": role, **more}


def H(token, **more):
    return {"Authorization": f"Bearer {token}", **more}


def load_main(monkeypatch, tmp_path, entries=None, **env):
    """main.py, built anew with this environment. Nothing of it stays imported."""
    import importlib
    import sys

    from torqva import storage_paths
    monkeypatch.setenv("TORQVA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("TORQVA_TOKENS", json.dumps(entries or [entry(t, r) for t, r in TOKENS.items()]))
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(storage_paths, "set_app_data_dir", lambda *_a: None)
    monkeypatch.delitem(sys.modules, "main", raising=False)
    mod = importlib.import_module("main")
    monkeypatch.delitem(sys.modules, "main", raising=False)
    return mod


@pytest.fixture()
def app_main(monkeypatch, tmp_path):
    monkeypatch.setattr(security_log, "note", (log := security_log.SecurityLog()).note)
    mod = load_main(monkeypatch, tmp_path)
    mod.test_log = log
    return mod


# ------------------------------------------------------------------------------------------------ Host names (DNS rebinding)
@pytest.mark.parametrize("host", ["localhost", "localhost:5173", "127.0.0.1:8000", "[::1]:8000", "LocalHost.:8000", "testserver"])
def test_loopback_and_listed_names_are_answered(app_main, host):
    assert TestClient(app_main.app).get(P + "/me", headers=H("a-tok", Host=host)).status_code == 200


@pytest.mark.parametrize("host", ["attacker.example", "attacker.example:8000", "127.0.0.1.attacker.example", "localhost.attacker.example:8000", "192.168.1.9:8000",
                                  "attacker.example@127.0.0.1", "127.0.0.1:8000/x", ""])
def test_a_rebound_name_reaches_nothing(app_main, host):
    c = TestClient(app_main.app)
    for path in (P + "/me", "/api/health", "/"):
        r = c.get(path, headers=H("a-tok", Host=host))
        assert r.status_code == 421 and "detail" in r.json(), (path, host)
    assert c.post(P + "/commands/stop", headers=H("a-tok", Host=host)).status_code == 421
    assert app_main.test_log.snapshot()["totals"]["host_refused"] == 4


def test_a_rebound_name_cannot_open_the_websocket_although_its_origin_matches_its_host(app_main):
    c = TestClient(app_main.app)
    with pytest.raises(WebSocketDisconnect) as refused:
        with c.websocket_connect(P + "/ws", headers={"Host": "attacker.example", "Origin": "http://attacker.example"}) as ws:
            ws.send_json({"type": "auth", "token": "a-tok"})
            ws.receive_json()
    assert refused.value.code == 4403


def test_allowed_hosts_come_from_the_environment_and_a_wildcard_is_ignored():
    names = allowed_hosts({"TORQVA_ALLOWED_HOSTS": " 192.168.1.5 , rig.lan:8000, fe80::2, *, *.lan"})
    assert names == {"localhost", "127.0.0.1", "::1", "192.168.1.5", "rig.lan", "fe80::2"}


def test_two_host_headers_are_refused():
    inner = FastAPI()
    sent = []

    async def run():
        async def send(msg):
            sent.append(msg)
        await HostGuard(inner, {"localhost"})({"type": "http", "headers": [(b"host", b"localhost"), (b"host", b"attacker.example")], "client": ("127.0.0.1", 1)}, None, send)

    import asyncio
    asyncio.run(run())
    assert sent[0]["status"] == 421


# ------------------------------------------------------------------------------------------------ refused requests are recorded, without credentials
def test_refusals_of_every_router_are_noted_without_the_token(app_main, caplog):
    c = TestClient(app_main.app)
    with caplog.at_level(logging.WARNING, logger="torqva.security"):
        for path in ("/me", "/simulation/workbench/plan", "/edge-ai/overview", "/warehouse/overview", "/recording/status"):
            assert c.get(P + path + "?t=s3cret-query", headers=H("s3cret-token")).status_code == 401, path
        assert c.post(P + "/history/reset", headers=H("v-tok")).status_code == 403
        with pytest.raises(WebSocketDisconnect):
            with c.websocket_connect(P + "/ws") as ws:
                ws.send_json({"type": "auth", "token": "s3cret-token"})
                ws.receive_json()
    snap = app_main.test_log.snapshot()
    assert snap["totals"] == {"auth_failed": 6, "forbidden": 1}
    assert len([r for r in caplog.records if "auth_failed" in r.getMessage()]) == 1        # aggregated: one line per source a minute
    assert "s3cret" not in caplog.text + json.dumps(snap)


def test_only_an_administrator_sees_the_security_counts(app_main):
    c = TestClient(app_main.app)
    c.get(P + "/me")
    assert "security" not in c.get(P + "/health/software", headers=H("v-tok")).json()
    assert "security" not in c.get(P + "/health/software", headers=H("o-tok")).json()
    assert "totals" in c.get(P + "/health/software", headers=H("a-tok")).json()["security"]


# ------------------------------------------------------------------------------------------------ browser headers
def test_security_headers_and_no_store(app_main):
    c = TestClient(app_main.app)
    for r in (c.get(P + "/me", headers=H("v-tok")), c.get(P + "/me"), c.get("/api/health"), c.get("/api/health", headers={"Host": "attacker.example"})):
        assert r.headers["x-content-type-options"] == "nosniff" and r.headers["x-frame-options"] == "DENY" and r.headers["referrer-policy"] == "no-referrer"
        assert r.headers["cross-origin-opener-policy"] == "same-origin" and "serial=()" in r.headers["permissions-policy"]
        assert "strict-transport-security" not in r.headers
    assert c.get(P + "/me", headers=H("v-tok")).headers["cache-control"] == "no-store"
    d = c.get(P + "/hardware/descriptor", headers=H("v-tok"))
    assert d.headers["cache-control"] == "private, no-cache"
    again = c.get(P + "/hardware/descriptor", headers=H("v-tok", **{"If-None-Match": d.headers["etag"]}))
    assert again.status_code == 304


def test_the_built_page_gets_a_policy_that_allows_its_inline_script_by_hash_only(monkeypatch, tmp_path):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_bytes(b"<!doctype html><script>\r\n  var t = 1;\r\n</script><script type=\"module\" src=\"/assets/x.js\"></script>")
    mod = load_main(monkeypatch, tmp_path, TORQVA_FRONTEND_DIST=str(dist))
    r = TestClient(mod.app).get("/")
    csp = r.headers["content-security-policy"]
    script = next(p for p in csp.split("; ") if p.startswith("script-src"))
    # the browser hashes the text with LF line ends, whatever the file has
    assert script == "script-src 'self' " + script_hashes("<script>\n  var t = 1;\n</script>")[0]
    assert "unsafe" not in script and "frame-ancestors 'none'" in csp
    assert script == next(p for p in content_security_policy(str(dist / "index.html")).split("; ") if p.startswith("script-src"))


def test_api_documentation_is_off_unless_asked_for(monkeypatch, tmp_path):
    monkeypatch.delenv("TORQVA_API_DOCS", raising=False)
    c = TestClient(load_main(monkeypatch, tmp_path).app)
    assert [c.get(p).status_code for p in ("/docs", "/redoc", "/openapi.json")] == [404, 404, 404]
    c = TestClient(load_main(monkeypatch, tmp_path, TORQVA_API_DOCS="1").app)
    assert [c.get(p).status_code for p in ("/docs", "/redoc", "/openapi.json")] == [200, 200, 200]
    assert "content-security-policy" not in c.get("/docs").headers


# ------------------------------------------------------------------------------------------------ token expiry
@pytest.mark.parametrize("bad", [None, "", "tomorrow", "2027-01-31", "2027-01-31T00:00:00", "2027-01-31T00:00:00+05:30", "1900000000", True, float("nan"), -1, []])
def test_an_unclear_expiry_refuses_the_configuration(bad):
    with pytest.raises(AuthConfigError):
        TokenAuth([entry("a-tok", "admin", expires=bad)])


def test_an_expired_token_is_refused_and_one_without_expiry_is_not():
    auth = TokenAuth([entry("old", "admin", expires="2020-01-01T00:00:00Z"), entry("soon", "operator", expires=time.time() + 3600), entry("iso", "viewer", expires="2999-01-01T00:00:00+00:00"),
                      entry("plain", "viewer")])
    assert auth.authenticate("old") is None
    assert [auth.authenticate(t) is not None for t in ("soon", "iso", "plain")] == [True, True, True]


def test_main_keeps_the_api_closed_on_a_mistyped_expiry(monkeypatch, tmp_path):
    mod = load_main(monkeypatch, tmp_path, entries=[entry("a-tok", "admin", expires="next week")])
    assert TestClient(mod.app).get(P + "/me", headers=H("a-tok")).status_code == 503


# ------------------------------------------------------------------------------------------------ the telemetry socket
def socket_app(auth):
    app = FastAPI()
    app.include_router(__import__("torqva.api.routes", fromlist=["x"]).create_router(SimulationService(), auth))
    return TestClient(app)


def test_the_socket_closes_when_its_token_expires(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(auth_module, "time", SimpleNamespace(time=lambda: now[0]))
    monkeypatch.setattr(device_routes, "WS_PUSH_INTERVAL_S", 0.05)
    c = socket_app(TokenAuth([entry("short", "viewer", expires=2000)]))
    with c.websocket_connect(P + "/ws") as ws:
        ws.send_json({"type": "auth", "token": "short"})
        assert ws.receive_json()["type"] == "snapshot"
        now[0] = 2000.0
        with pytest.raises(WebSocketDisconnect) as closed:
            for _ in range(200):
                ws.receive_json()
    assert closed.value.code == 4401


def test_sockets_waiting_to_sign_in_and_signed_in_sockets_are_bounded(monkeypatch):
    monkeypatch.setattr(device_routes, "WS_MAX_PENDING", 1)
    monkeypatch.setattr(device_routes, "WS_MAX_CLIENTS", 1)
    c = socket_app(TokenAuth([entry("v-tok", "viewer")]))

    def sign_in(ws):
        ws.send_json({"type": "auth", "token": "v-tok"})
        assert ws.receive_json()["type"] == "snapshot"

    def refused(connect_then):
        with pytest.raises(WebSocketDisconnect) as e:
            with c.websocket_connect(P + "/ws") as ws:
                connect_then(ws)
        assert e.value.code == 4429

    with c.websocket_connect(P + "/ws") as first:
        time.sleep(0.2)
        refused(lambda ws: ws.receive_json())                      # the one waiting place is taken
        sign_in(first)
        refused(lambda ws: (ws.send_json({"type": "auth", "token": "v-tok"}), ws.receive_json()))


def test_paths_are_removed_from_exception_text():
    for text in (r"[Errno 13] Permission denied: 'C:\\Users\\someone\\x y\\model.pkl'", "cannot open /home/someone/data/model.pkl: gone", r"\\server\share\f missing"):
        out = without_paths(text)
        assert "<path>" in out and "someone" not in out and "share" not in out
    assert without_paths("fit failed for supply 12 V: ValueError: empty") == "fit failed for supply 12 V: ValueError: empty"


# ------------------------------------------------------------------------------------------------ Another computer (docs/deployment/CONFIGURATION.md)
LAN = "192.168.1.50"


@pytest.fixture()
def lan_main(monkeypatch, tmp_path):
    """The application as another computer reaches it: its address listed, and a connected board that is only a buffer in memory."""
    from torqva.device.transport import MemoryTransport
    from torqva.telemetry.device_state import Conn
    from torqva.device.wire_protocol import parse_frame
    monkeypatch.setenv("TORQVA_AUTOCONNECT", "0")
    mod = load_main(monkeypatch, tmp_path, TORQVA_ALLOWED_HOSTS=LAN, TORQVA_CORS_ORIGINS=f"http://localhost:5173,http://{LAN}:5173")
    b, t = mod._torqva_service.bridge, MemoryTransport()
    t.open()
    b._transport, b.model.conn = t, Conn.CONNECTED
    status = {"t": "status", "seq": 0, "ts": 0, "fw": "3.3.0", "wiring": "W", "limits_v": 1, "state": "OK", "reason": "NONE", "mode": "HW", "drive": "CLOSED_LOOP", "ctl": 1, "hb_age": 10,
              "test": 0, "proto": 1, "dev": "RIG-1", "blk": "", "fm": 0}
    now = time.monotonic()
    b.model.ingest(parse_frame(json.dumps(status)), now, time.time())
    b._auth = {"state": "active", "sid": "a" * 16, "sk": b"s" * 32, "expires": now + 599, "restarts": b.model.counters["restarts"], "dev": "RIG-1", "established": now}
    mod.sent = t.written
    return mod


def commands(sent):
    return [c for c in (json.loads(x).get("type") for x in sent) if c in ("START", "STOP", "SET_SPEED", "SET_PWM")]


def test_a_listed_address_gives_the_same_commands_as_this_computer_and_an_unlisted_one_none(lan_main):
    c, wire = TestClient(lan_main.app), []
    for host in ("127.0.0.1:8000", f"{LAN}:8000"):
        before = len(lan_main.sent)
        for body in ({"action": "START", "duty_pct": 10}, {"action": "STOP"}):
            r = c.post(P + "/device/commands", json=body, headers=H("o-tok", Host=host))
            assert r.status_code == 200 and r.json()["state"] not in ("REJECTED", "FAILED"), (host, r.json())
        wire.append(commands(lan_main.sent[before:]))
    assert wire[0] == wire[1] and wire[0][-1] == "STOP" and "START" in wire[0]
    # An address that is listed is not a permission: the token and the role decide as before.
    n = len(lan_main.sent)
    assert c.post(P + "/device/commands", json={"action": "START", "duty_pct": 10}, headers={"Host": LAN}).status_code == 401
    assert c.post(P + "/device/commands", json={"action": "START", "duty_pct": 10}, headers=H("v-tok", Host=LAN)).status_code == 403
    for action in ("START", "STOP"):
        assert c.post(P + "/device/commands", json={"action": action}, headers=H("a-tok", Host="192.168.1.51:8000")).status_code == 421
    assert commands(lan_main.sent[n:]) == []


@pytest.mark.parametrize("host,origin", [(f"{LAN}:8000", f"http://{LAN}:8000"),                 # the built app, served by the backend itself
                                         ("127.0.0.1:8000", f"http://{LAN}:5173")])             # through the web server of the development setup, which rewrites Host
def test_the_live_socket_opens_from_a_listed_address(lan_main, host, origin):
    with TestClient(lan_main.app).websocket_connect(P + "/ws", headers={"Host": host, "Origin": origin}) as ws:
        ws.send_json({"type": "auth", "token": "v-tok"})
        assert ws.receive_json()["type"] == "snapshot"


@pytest.mark.parametrize("host,origin", [(f"{LAN}:8000", "http://attacker.example"), ("127.0.0.1:8000", "http://192.168.1.51:5173"), ("192.168.1.51:8000", "http://192.168.1.51:8000")])
def test_the_live_socket_stays_closed_to_any_other(lan_main, host, origin):
    with pytest.raises(WebSocketDisconnect) as refused:
        with TestClient(lan_main.app).websocket_connect(P + "/ws", headers={"Host": host, "Origin": origin}) as ws:
            ws.receive_json()
    assert refused.value.code == 4403
