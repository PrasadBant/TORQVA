"""Phase 3 reliability: Copilot failures that must end in a communicated, never a successful or truncated, answer. A local stub HTTP server stands in for the language
model (real client code, no model, no device). The stub speaks HTTP/1.1 chunked transfer like the real runtime does, which the older close-delimited stub did not."""
from __future__ import annotations

import hashlib
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from torqva.intelligence import copilot as C
from test_torqva_copilot_reliability import Full

ROOT = Path(__file__).resolve().parents[2]
Q = "Why is the vibration elevated?"
S = {"mode": "ok", "alive": 0, "release": threading.Event()}


def _line(obj) -> bytes:
    return json.dumps(obj).encode() + b"\n"


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_GET(self):
        b = json.dumps({"models": [{"name": "llama3.2:3b", "size": 1000}]} if self.path.startswith("/api/tags") else {"models": []}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _chunk(self, data: bytes) -> None:
        self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
        self.wfile.flush()

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.close_connection = True
        self.send_response(200)
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        mode = S["mode"]
        S["alive"] += 1
        try:
            tok = _line({"message": {"content": "vibration elevated "}})
            done = _line({"message": {"content": ""}, "done": True})
            if mode == "truncated_chunk":                                   # the runtime died inside a chunk
                self._chunk(tok)
                self.wfile.write(b"40\r\n{\"mess")
                return
            if mode.startswith("line:"):
                self._chunk(tok)
                self._chunk(mode[5:].encode() + b"\n")
                self._chunk(done)
            elif mode == "slow":                                            # about one second per answer
                for _ in range(10):
                    time.sleep(0.1)
                    self._chunk(tok)
                self._chunk(done)
            elif mode == "stall":                                           # one word, then silence (a paging or stuck model)
                self._chunk(tok)
                S["release"].wait(20)
                return
            else:
                self._chunk(tok)
                self._chunk(done)
            self.wfile.write(b"0\r\n\r\n")
        except OSError:
            pass
        finally:
            S["alive"] -= 1


@pytest.fixture()
def rig():
    S.update(mode="ok", alive=0, release=threading.Event())
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    cl = C.Ollama(url=f"http://127.0.0.1:{srv.server_address[1]}", timeout_s=30)
    cl.enabled = True
    cp = C.Copilot(Full(), ROOT, client=cl)
    cp.manager.fit = lambda m: {"level": "ok", "reason": "test"}
    cp.manager.state_path = None
    yield cp
    S["release"].set()
    srv.shutdown()


def chat(cp, q=Q):
    return list(cp.chat(mode="SIMULATION", page="overview", question=q, include=["measurements"]))


def assert_failed_and_slot_free(cp, ev):
    assert ev and ev[-1]["type"] == "final", ev
    assert ev[-1]["fallback"] is True and ev[-1]["reason"] and not ev[-1]["text"].startswith("vibration elevated")
    assert cp.client.busy.acquire(blocking=False)
    cp.client.busy.release()


def test_a_chunked_stream_cut_inside_a_chunk_ends_in_a_communicated_fallback(rig):
    S["mode"] = "truncated_chunk"
    assert_failed_and_slot_free(rig, chat(rig))


@pytest.mark.parametrize("line", ["[1, 2]", "5", '{"message": "text"}', '{"message": {"content": 7}}'])
def test_a_wrongly_shaped_stream_line_ends_in_a_communicated_fallback(rig, line):
    S["mode"] = "line:" + line
    assert_failed_and_slot_free(rig, chat(rig))


@pytest.mark.parametrize("where", ["retrieval", "context"])
def test_an_internal_failure_is_a_final_error_answer_not_an_aborted_stream(rig, monkeypatch, where):
    def boom(*a, **k):
        raise KeyError("secret internal detail")
    if where == "retrieval":
        monkeypatch.setattr(rig.docs, "search", boom)
    else:
        monkeypatch.setattr(C, "build_context", boom)
    ev = list(rig.chat(mode="SIMULATION", page="overview", question=Q, include=["measurements", "documents"]))
    assert ev[-1]["type"] == "final" and ev[-1]["fallback"] is True and ev[-1]["reason"]
    assert "secret internal detail" not in json.dumps(ev)


def test_unavailable_telemetry_still_ends_the_stream_with_one_final_answer(rig, monkeypatch):
    def boom(*a, **k):
        raise KeyError("secret internal detail")
    monkeypatch.setattr(rig.diag, "measurements", boom)
    ev = chat(rig)
    assert [e["type"] for e in ev].count("final") == 1 and ev[-1]["type"] == "final" and ev[-1]["text"]
    assert "secret internal detail" not in json.dumps(ev)


@pytest.mark.parametrize("url", ["http://127.0.0.1:notaport", "not a url"])
def test_an_invalid_model_address_is_reported_as_unavailable_not_a_crash(url):
    cl = C.Ollama(url=url)
    cl.enabled = True
    st = cl.status(max_age_s=0)
    assert st["available"] is False and st["reason"]
    cp = C.Copilot(Full(), ROOT, client=cl)
    cp.manager.state_path = None
    ev = chat(cp)
    assert ev[-1]["type"] == "final" and ev[-1]["fallback"] is True


def _app(rig):
    from fastapi import FastAPI
    from torqva.access.auth import TokenAuth
    from torqva.api.routes import create_router
    from torqva.service import SimulationService

    service = SimulationService()
    service.copilot.client, service.copilot.real_client = rig.client, True
    rig.client.manager = service.copilot.manager
    service.copilot.manager.url = rig.client.url
    service.copilot.manager.fit = lambda m: {"level": "ok", "reason": "test"}
    service.copilot.manager.state_path = None
    app = FastAPI()
    app.include_router(create_router(service, TokenAuth([{"sha256": hashlib.sha256(b"v").hexdigest(), "user": "v", "role": "viewer"}])))
    return service, app


def test_twenty_questions_at_once_all_get_a_final_answer_served_or_told_the_model_is_busy(rig):
    from fastapi.testclient import TestClient
    S["mode"] = "slow"
    service, app = _app(rig)
    out, errors = [], []

    def one(i):
        try:
            r = TestClient(app).post("/api/torqva/copilot/chat", json={"mode": "SIMULATION", "page": "diagnostics", "question": f"{Q} {i}", "use_model": True},
                                     headers={"Authorization": "Bearer v"})
            out.append(json.loads(r.text.splitlines()[-1]))
        except Exception as e:                                                  # noqa: BLE001
            errors.append(repr(e))
    th = [threading.Thread(target=one, args=(i,)) for i in range(20)]
    t0 = time.time()
    for t in th:
        t.start()
    for t in th:
        t.join(90)
    served = [f for f in out if not f["fallback"]]
    busy = [f for f in out if f["fallback"] and "busy" in (f["reason"] or "")]
    print(f"QUEUE served={len(served)} busy={len(busy)} seconds={time.time() - t0:.1f}")
    assert errors == [] and len(out) == 20 and served and len(served) + len(busy) == 20 and all(f["type"] == "final" for f in out)
    assert rig.client.busy.acquire(blocking=False)
    rig.client.busy.release()


def test_a_client_that_disconnects_from_a_stalled_answer_frees_the_model_slot_and_the_model_request(rig):
    """Real server and socket: the in-process test client cannot disconnect. The answer stalls after one word; the user presses Stop."""
    uvicorn = pytest.importorskip("uvicorn")
    service, app = _app(rig)
    sk = socket.socket()
    sk.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, log_level="critical", lifespan="off"))
    th = threading.Thread(target=server.run, kwargs={"sockets": [sk]}, daemon=True)
    th.start()
    try:
        S["mode"] = "stall"
        body = json.dumps({"mode": "SIMULATION", "page": "diagnostics", "question": Q, "use_model": True}).encode()
        c = socket.create_connection(sk.getsockname(), timeout=30)
        c.sendall(b"POST /api/torqva/copilot/chat HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer v\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n" % len(body) + body)
        got = b""
        while b'"token"' not in got:
            data = c.recv(4096)
            assert data, got
            got += data
        c.close()                                                                       # Stop
        deadline = time.time() + 6
        free = False
        while time.time() < deadline and not free:
            free = rig.client.busy.acquire(blocking=False)
            time.sleep(0.05)
        assert free, "the departed client's answer still holds the only model slot"
        rig.client.busy.release()
    finally:
        S["release"].set()
        server.should_exit = True
        th.join(10)
        if service.bridge.autoconnect is not None:
            service.bridge.autoconnect.stop()


# ------------------------------------------------------------------ the persisted model choice
def _manager(tmp_path, state: str | None):
    p = tmp_path / "copilot_selection.json"
    if state is not None:
        p.write_text(state, encoding="utf-8")
    return C.ModelManager("http://127.0.0.1:9", tmp_path / "cfg" / "copilot_models.json", p)


@pytest.mark.parametrize("state", ["[1, 2]", '"llama"', "null", "7", '{"mode": "fa'])
def test_a_damaged_selection_file_means_automatic_selection_not_a_crash(tmp_path, state):
    m = _manager(tmp_path, state)
    assert m.selection() == {"model": None, "mode": "balanced", "auto": True, "forced": False}
    assert m.resolve()["available"] is False
    m.select(None, "fast")
    assert _manager(tmp_path, None).selection()["mode"] == "fast"


def test_a_selection_save_that_dies_part_way_keeps_the_previous_choice(tmp_path, monkeypatch):
    m = _manager(tmp_path, '{"mode": "deep"}')
    real = Path.write_text

    def dies(self, data, *a, **k):                                   # a kill or full disk half way through a plain write
        if self.name.startswith("copilot_selection"):
            real(self, data[:4], *a, **k)
            raise OSError("disk full")
        return real(self, data, *a, **k)

    def no_replace(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(Path, "write_text", dies)
    monkeypatch.setattr("os.replace", no_replace)
    out = m.select(None, "fast")
    monkeypatch.undo()
    assert out["warning"] and "not be saved" in out["warning"]
    assert _manager(tmp_path, None).selection()["mode"] == "deep"
    assert not list(tmp_path.glob("*.tmp"))
