"""Copilot reliability against a FAKE Ollama HTTP server (real client, real streaming code, no model, no device): crash and restart, load failure, malformed and interrupted
streams, cancellation, concurrency and back-pressure, mode switching during generation, invalid model, missing evidence. AI failure must never affect anything else."""
from __future__ import annotations

import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from torqva.intelligence import copilot as C  # noqa: E402
from test_torqva_copilot_router import FakeDiag, VALS  # noqa: E402

S = {"mode": "ok", "delay": 0.0, "chats": 0, "alive_streams": 0}


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def log_message(self, *a):
        pass

    def _json(self, obj):
        b = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path.startswith("/api/tags"):
            self._json({"models": [{"name": "llama3.2:3b", "size": 1926 * 2**20, "details": {"family": "llama", "parameter_size": "3.2B", "quantization_level": "Q4_K_M"}},
                                   {"name": "qwen3:4b", "size": 2382 * 2**20, "details": {}}]})
        elif self.path.startswith("/api/ps"):
            self._json({"models": []})
        elif self.path.startswith("/api/version"):
            self._json({"version": "fake"})
        else:
            self.send_error(404)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(n)
        if not self.path.startswith("/api/chat"):
            return self._json({})
        S["chats"] += 1
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.end_headers()
        mode = S["mode"]
        S["alive_streams"] += 1
        try:
            if mode == "load_error":
                self.wfile.write((json.dumps({"error": "failed to load model: out of memory"}) + "\n").encode())
                return
            if mode == "malformed":
                self.wfile.write(b'{"message":{"content":"The vibr"}}\n{not json at all\n')
                return
            for i in range(30):
                if S["delay"]:
                    time.sleep(S["delay"])
                self.wfile.write((json.dumps({"message": {"content": ("vibration elevated " if i % 2 == 0 else "score high ")}}) + "\n").encode())
                self.wfile.flush()
                if mode == "drop" and i == 2:
                    return                                                                       # connection closes without the final message: a crash mid-answer
            self.wfile.write((json.dumps({"message": {"content": ""}, "done": True, "eval_count": 30, "eval_duration": 10**9, "prompt_eval_count": 100}) + "\n").encode())
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            S["alive_streams"] -= 1


class Full(FakeDiag):
    def overview(self, mode):
        return {"generated_at": 1.0, "condition": {"state": "WARNING", "label": "Vibration elevated"}, "situation": {"what": "Vibration elevated", "why": "score high", "next": "inspect"},
                "active_incidents": 0, "measurements": {"values": VALS}, "readiness": [], "findings": []}

    def sessions(self, mode, include_excluded=False):
        return []


@pytest.fixture()
def rig():
    S.update(mode="ok", delay=0.0, chats=0, alive_streams=0)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    cl = C.Ollama(url=url, timeout_s=10)
    cl.enabled = True
    cp = C.Copilot(Full(), ROOT, client=cl)
    cp.manager.fit = lambda m: {"level": "ok", "reason": "test"}                                # machine-independent
    cp.manager.state_path = None
    yield cp, srv, url
    srv.shutdown()


def chat(cp, q="Why is the vibration elevated?", mode="SIMULATION", **kw):
    return list(cp.chat(mode=mode, page="overview", question=q, include=["measurements"], **kw))


def final(ev):
    return [e for e in ev if e["type"] == "final"][-1]


def test_baseline_streaming_answer_through_the_real_client(rig):
    cp, _, _ = rig
    ev = chat(cp)
    f = final(ev)
    assert [e["type"] for e in ev][0] == "meta" and sum(1 for e in ev if e["type"] == "token") == 30 and f["fallback"] is False and f["text"].startswith("vibration elevated")
    assert f["timing_ms"]["first_token"] is not None and f["route"]["route"] in ("DIAG", "RAG")


def test_model_load_failure_gives_the_evidence_answer_and_frees_the_slot(rig):
    cp, _, _ = rig
    S["mode"] = "load_error"
    f = final(chat(cp))
    assert f["fallback"] is True and "failed to load model" in f["reason"] and "Vibration elevated" in f["text"]
    assert cp.client.busy.acquire(blocking=False)                                              # the slot was released, the next request is not stuck
    cp.client.busy.release()
    S["mode"] = "ok"
    assert final(chat(cp))["fallback"] is False


def test_a_connection_that_drops_mid_answer_is_a_failure_not_a_short_answer(rig):
    cp, _, _ = rig
    S["mode"] = "drop"
    ev = chat(cp)
    f = final(ev)
    assert any(e["type"] == "token" for e in ev)                                               # some words were streamed before the crash
    assert f["fallback"] is True and "ended before the answer was complete" in f["reason"] and not f["text"].startswith("vibration elevated")


def test_malformed_model_output_is_survived(rig):
    cp, _, _ = rig
    S["mode"] = "malformed"
    f = final(chat(cp))
    assert f["fallback"] is True and "the local model failed" in f["reason"]


def test_ollama_crash_and_restart(rig):
    cp, srv, url = rig
    assert final(chat(cp))["fallback"] is False
    port = srv.server_address[1]
    srv.shutdown()
    srv.server_close()                                                                          # "crash": nothing listens any more
    cp.client._status = (0.0, {})
    cp.manager._disc = (0.0, {})
    f = final(chat(cp))
    assert f["fallback"] is True and ("not reachable" in f["reason"] or "failed" in f["reason"]) and "Vibration elevated" in f["text"]
    assert cp.manager.discover(max_age_s=0)["connected"] is False
    srv2 = ThreadingHTTPServer(("127.0.0.1", port), H)                                          # "restart" on the same port
    threading.Thread(target=srv2.serve_forever, daemon=True).start()
    try:
        cp.client._status = (0.0, {})
        cp.manager._disc = (0.0, {})
        assert final(chat(cp))["fallback"] is False and cp.manager.discover(max_age_s=0)["connected"] is True
    finally:
        srv2.shutdown()


def test_cancellation_closes_the_model_request_and_frees_the_slot(rig):
    cp, _, _ = rig
    S["delay"] = 0.05
    gen = cp.chat(mode="SIMULATION", page="overview", question="Why is the vibration elevated?", include=["measurements"])
    seen = 0
    for ev in gen:
        if ev["type"] == "token":
            seen += 1
            if seen == 3:
                break
    gen.close()                                                                                  # the user pressed Stop
    deadline = time.time() + 5
    while S["alive_streams"] and time.time() < deadline:
        time.sleep(0.05)
    assert S["alive_streams"] == 0                                                               # the HTTP request to the model really was closed
    assert cp.client.busy.acquire(blocking=False)
    cp.client.busy.release()


def test_concurrent_requests_are_bounded_and_every_one_gets_an_answer(rig):
    cp, _, _ = rig
    S["delay"] = 0.03
    out, errs = [], []

    def one(i):
        try:
            out.append(final(chat(cp, f"Why is the vibration elevated? {i}")))
        except Exception as e:                                                                   # noqa: BLE001
            errs.append(repr(e))

    cp.client.acquire_slot = lambda wait_s=8.0, max_waiting=2, _orig=cp.client.acquire_slot: _orig(wait_s=0.5, max_waiting=max_waiting)       # shorter patience for the test
    th = [threading.Thread(target=one, args=(i,)) for i in range(7)]
    for t in th:
        t.start()
    for t in th:
        t.join(timeout=60)
    assert errs == [] and len(out) == 7
    served = [f for f in out if not f["fallback"]]
    busy = [f for f in out if f["fallback"] and "busy" in (f["reason"] or "")]
    assert served and busy and len(served) + len(busy) == 7                                      # some served, the rest told the model is busy (back-pressure), none hung or crashed
    assert S["alive_streams"] == 0


def test_mode_switch_during_generation_never_mixes_the_two_conversations(rig):
    cp, _, _ = rig
    S["delay"] = 0.03
    res = {}

    def run(mode):
        res[mode] = chat(cp, "Why is the vibration elevated?", mode=mode)

    a = threading.Thread(target=run, args=("PHYSICAL",))
    a.start()
    time.sleep(0.2)
    b = threading.Thread(target=run, args=("SIMULATION",))                                       # the operator switched mode while the first answer was streaming
    b.start()
    a.join(30)
    b.join(30)
    for mode in ("PHYSICAL", "SIMULATION"):
        meta = res[mode][0]
        labels = " ".join(c["label"] for c in meta["context"]).lower()
        assert mode.lower() in labels and ("simulation" not in labels if mode == "PHYSICAL" else "physical" not in labels), (mode, labels)


def test_an_invalid_or_uninstalled_model_request_falls_back_to_an_installed_model(rig):
    cp, _, _ = rig
    ev = chat(cp, model="ghost-model:99b")
    meta = ev[0]
    assert meta["model"] == "llama3.2:3b" and final(ev)["fallback"] is False


def test_nothing_installed_means_evidence_answers_only(rig):
    cp, srv, _ = rig
    cp.manager._disc = (1e18, {"connected": True, "models": [], "loaded": [], "ollama_version": "fake", "reason": None})
    f = final(chat(cp))
    assert f["fallback"] is True and "no model is installed" in f["reason"]


def test_missing_or_invalid_evidence_is_reported_not_invented(rig):
    cp, _, _ = rig
    ev = chat(cp, selection={"kind": "recording", "session": "20990101_000000_simulation"}, page="lab") if False else list(
        cp.chat(mode="SIMULATION", page="lab", question="Explain this recording", include=["measurements", "evidence"], selection={"kind": "recording", "session": "20990101_000000_simulation"}))
    assert final(ev)["text"]                                                                      # answered, no exception
    ctx, _ = C.build_context(cp.diag, "SIMULATION", "lab", ["measurements", "evidence"], None, None, {"kind": "recording", "session": "20990101_000000_simulation"})
    assert ctx["selected_recording"]["found"] is False
