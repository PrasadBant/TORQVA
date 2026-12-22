"""Phase 3 reliability: STOP is answered while the server is saturated, a slow WebSocket client is brought back to the current state, and software problems are visible."""
import asyncio
import hashlib
import json
import threading
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from torqva.access.auth import TokenAuth
from torqva.api.routes import create_router, install_error_handlers
from torqva.api.software_health import RequestStats, Stats
from torqva.service import SimulationService
from torqva.shared.loop_health import LoopHealth
from torqva.telemetry.events import EventHub

TOK = "t-p3"
H = {"Authorization": f"Bearer {TOK}"}


@pytest.fixture
def app():
    svc = SimulationService(store=":memory:")
    a = FastAPI()
    a.include_router(create_router(svc, TokenAuth([{"sha256": hashlib.sha256(TOK.encode()).hexdigest(), "user": "u", "role": "admin"}])))
    install_error_handlers(a)
    a.state.svc = svc
    yield a
    svc.clock.shutdown()


def test_a_stop_is_answered_while_every_shared_worker_thread_is_busy(app):
    gate, inside = threading.Event(), threading.Semaphore(0)

    @app.get("/slow")
    def slow():
        inside.release()
        gate.wait(20)
        return {}

    with TestClient(app) as c:
        ts = [threading.Thread(target=c.get, args=("/slow",)) for _ in range(40)]        # the server's shared pool has 40 threads
        for t in ts:
            t.start()
        for _ in ts:
            assert inside.acquire(timeout=10)
        try:
            for path, body in (("/api/torqva/device/commands", {"action": "STOP"}), ("/api/torqva/commands/stop", None)):
                out = []
                t = threading.Thread(target=lambda: out.append(c.post(path, json=body, headers=H)), daemon=True)
                t0 = time.perf_counter()
                t.start()
                t.join(5)
                assert out, f"{path} did not answer while the shared worker threads were busy"
                assert out[0].status_code in (200, 409) and time.perf_counter() - t0 < 2
        finally:
            gate.set()
            for t in ts:
                t.join(20)


def test_stop_still_needs_a_valid_token(app):
    with TestClient(app) as c:
        assert c.post("/api/torqva/device/commands", json={"action": "STOP"}).status_code == 401
        assert c.post("/api/torqva/commands/stop", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_a_client_that_lost_events_gets_the_current_state_again(app):
    hub = app.state.svc.bridge.hub
    with TestClient(app) as c, c.websocket_connect("/api/torqva/ws") as ws:
        ws.send_text(json.dumps({"type": "auth", "token": TOK}))
        assert ws.receive_json()["type"] == "snapshot"
        for i in range(hub.max_queue + 30):                  # a burst larger than the client's bounded queue
            hub.publish("log", {"i": i})
        got = [ws.receive_json() for _ in range(1 + hub.max_queue)]
        assert got[-1]["type"] == "snapshot", "the client was never told that it missed events"       # after the older events, so the state never steps back
    assert hub.client_count == 0 and hub.dropped_total >= 30


def test_the_event_loop_is_not_blocked_while_a_new_client_waits_for_the_bridge(app, monkeypatch):
    b = app.state.svc.bridge
    real, seen = b.snapshot, []

    def snap():
        try:
            asyncio.get_running_loop()
            seen.append("event loop")
        except RuntimeError:
            seen.append("worker thread")
        return real()

    monkeypatch.setattr(b, "snapshot", snap)
    with TestClient(app) as c, c.websocket_connect("/api/torqva/ws") as ws:
        ws.send_text(json.dumps({"type": "auth", "token": TOK}))
        ws.receive_json()
    assert seen and set(seen) == {"worker thread"}


def test_software_health_reports_problems_and_never_the_motor(app, tmp_path, monkeypatch):
    svc = app.state.svc
    with TestClient(app) as c:
        r = c.get("/api/torqva/health/software", headers=H).json()
        assert r["scope"].startswith("software") and {"requests", "websocket", "background", "jobs", "queues", "simulation", "resources", "stores_with_problems"} <= set(r)
        assert c.get("/api/torqva/health/software").status_code == 401
        for _ in range(3):
            svc.diagnostics.loop_health.failed("PHYSICAL", ValueError("boom"))
        r = c.get("/api/torqva/health/software", headers=H).json()
        assert r["state"] == "DEGRADED" and any("diagnostics loop keeps failing" in x for x in r["reasons"])
        assert str(tmp_path) not in json.dumps(r)


def test_the_monitoring_loop_counts_its_failures_and_survives_them(app, monkeypatch, caplog):
    d = app.state.svc.diagnostics
    monkeypatch.setattr(d, "observe", lambda m: (_ for _ in ()).throw(RuntimeError("observe failed")))
    d.start(period_s=0.01)
    end = time.time() + 5
    while d.loop_health.failures < 10 and time.time() < end:
        time.sleep(0.02)
    d.stop()
    assert d.loop_health.failures >= 10 and "observe failed" in d.loop_health.last_error["error"]
    assert sum("diagnostic monitoring failed" in r.message for r in caplog.records) == 1      # logged once a minute, not once a second


def test_request_statistics_are_bounded_and_carry_no_query_string():
    st = Stats()

    async def app500(scope, receive, send):
        raise ValueError("x")

    async def drive():
        mw = RequestStats(app500, st)
        for i in range(50):
            with pytest.raises(ValueError):
                await mw({"type": "http", "method": "GET", "path": f"/a{i}", "query_string": b"token=secret"}, None, None)
    asyncio.run(drive())
    v = st.view()
    assert v["by_status"] == {"5xx": 50} and len(v["recent_server_errors"]) == 10 and "secret" not in json.dumps(v)


def test_loop_health_and_hub_keep_no_growing_state():
    h, hub = LoopHealth("x"), EventHub(5)
    for _ in range(1000):
        h.failed("w", ValueError("e"))
        c = hub.subscribe()
        hub.unsubscribe(c)
    assert hub.client_count == 0 and h.failures == 1000 and isinstance(h.last_error, dict)


def test_the_edge_model_file_is_not_unpacked_again_for_every_page_request(tmp_path, monkeypatch):
    import shutil
    from torqva.edge_ai import registry as R
    v = R.versions()[-1]
    shutil.copytree(R.ARTIFACT_DIR / v, tmp_path / v)
    monkeypatch.setattr(R, "ARTIFACT_DIR", tmp_path)
    real, loads = R.load, []
    monkeypatch.setattr(R, "load", lambda ver=None: loads.append(ver) or real(ver))
    first = R.validation_status(v)
    assert all(R.validation_status(v) == first for _ in range(50)) and len(loads) == 1
    meta = json.loads((tmp_path / v / "metadata.json").read_text(encoding="utf-8"))
    meta["status"] = {**(meta.get("status") or {}), "physically_calibrated": "changed"}
    (tmp_path / v / "metadata.json").write_text(json.dumps(meta), encoding="utf-8")
    assert R.validation_status(v)["physically_calibrated"] == "changed" and len(loads) == 2


def test_long_background_work_shares_the_interpreter_in_short_turns_and_only_while_it_runs():
    """With Python's default of 5 ms a STOP sent during a model fit waited more than a second; a permanent short interval slowed a busy server (stress.py)."""
    import sys
    from torqva.shared.interpreter import SHORT_S, short_turns
    from torqva.simulation.jobs import JobManager
    normal = sys.getswitchinterval()
    seen = {}
    jm = JobManager()
    jid = jm.submit("sweep", lambda cancel, progress: seen.setdefault("job", sys.getswitchinterval()))
    assert jm.wait(jid, 10)["status"] == "DONE"
    jm.shutdown()
    with short_turns():
        with short_turns():
            pass
        assert sys.getswitchinterval() == pytest.approx(SHORT_S)           # the inner one ending does not end the outer one
    with pytest.raises(ValueError):
        with short_turns():
            raise ValueError
    assert seen["job"] == pytest.approx(SHORT_S) and sys.getswitchinterval() == pytest.approx(normal)


def test_a_slow_sign_in_is_not_reported_as_a_rejected_session(app, monkeypatch):
    from starlette.websockets import WebSocketDisconnect
    from torqva.api import device_routes
    monkeypatch.setattr(device_routes, "WS_AUTH_TIMEOUT_S", 0.1)
    with TestClient(app) as c, c.websocket_connect("/api/torqva/ws") as ws:
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_json()
        assert e.value.code == 4408                          # the page reconnects; 4401 means "sign in again"
    with TestClient(app) as c, c.websocket_connect("/api/torqva/ws") as ws:
        ws.send_text(json.dumps({"type": "auth", "token": "wrong"}))
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_json()
        assert e.value.code == 4401


def test_a_blocked_simulation_stop_never_holds_up_the_device_stop(app):
    svc = app.state.svc
    held, release = threading.Event(), threading.Event()

    def hold():
        with svc.lock:                                       # a simulation start or step that takes long
            held.set()
            release.wait(20)
    threading.Thread(target=hold, daemon=True).start()
    assert held.wait(5)
    with TestClient(app) as c:
        ts = [threading.Thread(target=c.post, args=("/api/torqva/commands/stop",), kwargs={"headers": H}, daemon=True) for _ in range(8)]
        for t in ts:
            t.start()
        time.sleep(0.5)
        out = []
        t = threading.Thread(target=lambda: out.append(c.post("/api/torqva/device/commands", json={"action": "STOP"}, headers=H)), daemon=True)
        t.start()
        t.join(3)
        release.set()
        for x in ts:
            x.join(10)
        assert out and out[0].status_code == 200, "the device STOP waited for the simulation"
