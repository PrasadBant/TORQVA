"""Raw acoustic capture, host side: strict wire parsing, reassembly with CRC validation against the REAL firmware capture engine (edge_host harness),
fault injection, bounds, the bridge hook and the admin-only API. No hardware: the device side is the C++ engine running on the host.

Build the harness first:  cd firmware && pio run -e edge_host
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from torqva.access.auth import TokenAuth
from torqva.api.edge_ai_routes import create_edge_ai_router
from torqva.device import wire_protocol as WP
from torqva.edge_ai import lifecycle as L
from torqva.edge_ai import parity as P
from torqva.edge_ai import synth
from torqva.edge_ai.capture import CaptureError, CaptureStore
from torqva.edge_ai.capture_link import CaptureAssembler

pytestmark = pytest.mark.skipif(not P.available(), reason="edge_host harness not built (cd firmware && pio run -e edge_host)")


# ------------------------------------------------------------------------------------------------------------------------------ device side = the real C++ engine
def device_lines(windows_words, rpm, cid="cx1", n=None, every=2, extra=None, offer_between=None):
    """Arm the firmware capture engine, offer windows, drain every line it would put on the wire. Returns (start_reply, [lines])."""
    n = n if n is not None else len(windows_words)
    cmds = [f"S {cid} {n} {every}", "D"]                          # the device emits its "started" line within a step, long before the next window arrives
    for i, w in enumerate(windows_words):
        for _ in range(every):                                   # the platform acquires `every` windows per captured one
            cmds.append(f"O {rpm[i]:.3f} 1 " + " ".join(str(int(v)) for v in w))
        cmds.append("D")
        if offer_between:
            cmds.extend(offer_between(i))
    cmds += (extra or []) + ["D"]
    out = subprocess.run([str(P.EXE)], input="\n".join(cmds) + "\n", capture_output=True, text=True, timeout=120).stdout.splitlines()
    return out[0], [l[2:] for l in out if l.startswith("L ")]


def _session(n=3, seed=71):
    s = synth.make_session(seed, "healthy", n_windows=n)
    return s.words, s.rpm


def _assemble(lines, tmp_path, cid="cx1", windows=3, every=2, mutate=None):
    store = CaptureStore(tmp_path)
    asm = CaptureAssembler(store)
    asm.arm(cid, windows, every, "olga")
    for l in (mutate(lines) if mutate else lines):
        asm.on_frame(WP.parse_frame(l))
    return asm, store


# ------------------------------------------------------------------------------------------------------------------------------ happy path
def test_every_sample_round_trips_through_the_real_firmware_engine_the_parser_and_the_assembler(tmp_path):
    words, rpm = _session(3)
    reply, lines = device_lines(words, rpm)
    assert reply == "OK"
    asm, store = _assemble(lines, tmp_path)
    st = asm.status()
    assert st["state"] == "done" and st["counters"]["windows_ok"] == 3 and st["counters"]["crc_failed"] == st["counters"]["incomplete"] == 0
    assert st["device"] == {"sample_rate_hz": 16000, "bits": 24, "window_samples": 1024, "device_windows": 3, "device_every": 2}
    m = store.list_sessions()[0]
    d = Path(tmp_path) / m["session_id"]
    got = np.frombuffer((d / "windows.i32").read_bytes(), dtype="<i4").reshape(-1, 1024)
    assert np.array_equal(got, words)                                    # exact: every 24-bit sample, including the sign
    assert np.allclose(np.load(d / "rpm.npy"), rpm, atol=0.051)             # the wire format carries one decimal
    assert (np.load(d / "device_ts_ms.npy") > 0).all()                   # device timestamps are kept per window
    assert m["qualification"] == "unverified" and m["origin"] == "physical_capture"
    assert m["context"]["integrity"]["complete"] is True and m["context"]["end_state"] == "done"
    assert m["context"]["device"]["sample_rate_hz"] == 16000 and m["sha256"] == hashlib.sha256((d / "windows.i32").read_bytes()).hexdigest()
    assert L.qualify_session(m) == "unverified_physical"                  # a finished capture is never trusted by itself


def test_line_lengths_and_frame_kinds_match_the_documented_wire_format():
    words, rpm = _session(1)
    _, lines = device_lines(words, rpm, n=1)
    kinds = [json.loads(l)["t"] for l in lines]
    assert kinds[0] == "caps" and kinds.count("capc") == 64 and kinds.count("capw") == 1 and kinds[-1] == "caps"
    assert all(len(l) < 320 for l in lines)
    seqs = [json.loads(l)["seq"] for l in lines]
    assert seqs == list(range(seqs[0], seqs[0] + len(seqs)))             # the harness numbers them consecutively; the real device shares its sequence with telemetry


# ------------------------------------------------------------------------------------------------------------------------------ fault injection
def _chunk_index(lines, kind="capc"):
    return [i for i, l in enumerate(lines) if json.loads(l)["t"] == kind]


def test_a_lost_chunk_line_drops_that_window_and_keeps_the_others(tmp_path):
    words, rpm = _session(3)
    _, lines = device_lines(words, rpm)
    victim = _chunk_index(lines)[70]                                      # a chunk inside the second window
    asm, store = _assemble(lines, tmp_path, mutate=lambda ls: ls[:victim] + ls[victim + 1:])
    c = asm.status()["counters"]
    assert c["windows_ok"] == 2 and c["out_of_order_chunks"] >= 1 and c["incomplete"] == 1
    assert store.list_sessions()[0]["windows"] == 2                       # nothing half-delivered


def test_a_corrupted_payload_is_caught_by_the_crc_and_never_stored(tmp_path):
    words, rpm = _session(3)
    _, lines = device_lines(words, rpm)
    i = _chunk_index(lines)[5]
    o = json.loads(lines[i])
    o["d"] = ("0" if o["d"][0] != "0" else "1") + o["d"][1:]
    asm, store = _assemble(lines, tmp_path, mutate=lambda ls: ls[:i] + [json.dumps(o)] + ls[i + 1:])
    c = asm.status()["counters"]
    assert c["windows_ok"] == 2 and c["crc_failed"] == 1
    got = np.frombuffer((Path(tmp_path) / store.list_sessions()[0]["session_id"] / "windows.i32").read_bytes(), dtype="<i4").reshape(-1, 1024)
    assert np.array_equal(got, words[1:])                                 # only the two intact windows


def test_a_lost_window_end_line_is_counted_and_the_next_window_is_still_accepted(tmp_path):
    words, rpm = _session(3)
    _, lines = device_lines(words, rpm)
    end0 = _chunk_index(lines, "capw")[0]
    asm, store = _assemble(lines, tmp_path, mutate=lambda ls: ls[:end0] + ls[end0 + 1:])
    c = asm.status()["counters"]
    assert c["windows_ok"] == 2 and c["incomplete"] == 1


def test_foreign_duplicate_and_reordered_frames_are_never_turned_into_data(tmp_path):
    words, rpm = _session(2)
    _, lines = device_lines(words, rpm)
    foreign = json.dumps({**json.loads(lines[1]), "cid": "other"})
    asm, store = _assemble(lines, tmp_path, windows=2, mutate=lambda ls: [ls[0], foreign] + ls[1:])
    assert asm.status()["counters"]["foreign_frames"] == 1 and asm.status()["counters"]["windows_ok"] == 2
    asm2, _ = _assemble(lines, tmp_path / "b", windows=2, mutate=lambda ls: ls[:3] + [ls[4], ls[3]] + ls[5:])     # two chunks swapped
    assert asm2.status()["counters"]["out_of_order_chunks"] >= 1 and asm2.status()["counters"]["windows_ok"] == 1
    asm3, _ = _assemble(lines, tmp_path / "c", windows=2)
    asm3.on_frame(WP.parse_frame(lines[1]))                                # frames after the capture ended are foreign, not appended
    assert asm3.status()["counters"]["windows_ok"] == 2 and asm3.status()["counters"]["foreign_frames"] >= 1


def test_frames_are_ignored_when_no_capture_was_armed_on_the_host(tmp_path):
    words, rpm = _session(1)
    _, lines = device_lines(words, rpm, n=1)
    store = CaptureStore(tmp_path)
    asm = CaptureAssembler(store)
    for l in lines:
        asm.on_frame(WP.parse_frame(l))
    assert asm.status()["state"] == "idle" and store.list_sessions() == []


# ------------------------------------------------------------------------------------------------------------------------------ cancellation, dropped frames, abort
def test_cancel_mid_window_ends_cleanly_with_only_complete_windows_saved(tmp_path):
    words, rpm = _session(3)
    cmds_after = lambda i: ["Y"] if i == 0 else []                       # cancel right after the first window was drained
    _, lines = device_lines(words, rpm, offer_between=cmds_after)
    asm, store = _assemble(lines, tmp_path)
    st = asm.status()
    assert st["state"] == "cancelled" and st["why"] == "OPERATOR_CANCEL" and st["counters"]["windows_ok"] == 1
    assert store.list_sessions()[0]["context"]["end_state"] == "cancelled"


def test_device_busy_drops_are_reported_in_the_manifest(tmp_path):
    words, rpm = _session(2)
    n = 2
    # offer without draining so the buffer is still busy when the next wanted window arrives
    cmds = [f"S cx1 {n} 2", "D"] + [f"O {rpm[0]:.3f} 1 " + " ".join(str(int(v)) for v in words[0])] * 6 + ["D"]
    out = subprocess.run([str(P.EXE)], input="\n".join(cmds) + "\n", capture_output=True, text=True, timeout=60).stdout.splitlines()
    lines = [l[2:] for l in out if l.startswith("L ")]
    asm, _ = _assemble(lines, tmp_path, windows=n)
    assert asm.status()["counters"]["device_skipped_busy"] >= 1 and asm.status()["counters"]["windows_ok"] == 1


def test_a_device_abort_is_recorded_with_its_reason(tmp_path):
    words, rpm = _session(2)
    _, lines = device_lines(words, rpm, n=5, offer_between=lambda i: ["Z SESSION_LOST"] if i == 0 else [])
    asm, store = _assemble(lines, tmp_path, windows=5)
    assert asm.status()["state"] == "aborted" and asm.status()["why"] == "SESSION_LOST"


def test_a_device_that_never_reports_an_end_is_abandoned_keeping_only_verified_windows(tmp_path):
    words, rpm = _session(2)
    _, lines = device_lines(words, rpm, n=5)
    lines = [l for l in lines if json.loads(l)["t"] != "caps" or json.loads(l)["st"] == "started"]
    clock = [1000.0]
    store = CaptureStore(tmp_path, clock=lambda: clock[0])
    asm = CaptureAssembler(store, clock=lambda: clock[0])
    asm.arm("cx1", 5, 2, "olga")
    for l in lines:
        asm.on_frame(WP.parse_frame(l))
    clock[0] += 10_000
    st = asm.status()
    assert st["state"] == "abandoned" and st["why"] == "NO_END_FROM_DEVICE" and st["counters"]["windows_ok"] == 2
    assert store.list_sessions()[0]["context"]["integrity"]["complete"] is False


# ------------------------------------------------------------------------------------------------------------------------------ bounds on both sides
def test_the_host_refuses_a_second_capture_and_unbounded_requests(tmp_path):
    asm = CaptureAssembler(CaptureStore(tmp_path))
    asm.arm("cx1", 10, 2, "olga")
    with pytest.raises(CaptureError):
        asm.arm("cx2", 10, 2, "olga")
    with pytest.raises(CaptureError):
        CaptureStore(tmp_path / "x").enable("olga", "bad id", 10)
    with pytest.raises(CaptureError):
        CaptureStore(tmp_path / "y").enable("olga", "ok1", 10_000)


def test_the_device_refuses_unbounded_requests():
    words, rpm = _session(1)
    for args in ("cx1 0 2", "cx1 121 2", "cx1 10 1", "cx1 10 21", "bad.id 10 2"):
        out = subprocess.run([str(P.EXE)], input=f"S {args}\n", capture_output=True, text=True, timeout=30).stdout.strip()
        assert out == "BAD_CAP_PARAMS", args


# ------------------------------------------------------------------------------------------------------------------------------ wire parsing
GOOD_C = {"t": "capc", "seq": 5, "ts": 100, "cid": "cx1", "w": 0, "c": 3, "nc": 64, "d": "ab" * 48}
GOOD_W = {"t": "capw", "seq": 6, "ts": 101, "cid": "cx1", "w": 0, "ws": 99, "rpm": 1500.0, "rv": 1, "n": 1024, "nc": 64, "crc": "deadbeef", "fs": 16000, "sk": 0}
GOOD_S = {"t": "caps", "seq": 7, "ts": 102, "cid": "cx1", "st": "started", "n": 3, "ev": 2, "fs": 16000, "bits": 24, "win": 1024, "sent": 0, "skip": 0, "why": ""}


def test_capture_frames_parse_strictly():
    for f in (GOOD_C, GOOD_W, GOOD_S):
        assert WP.parse_frame(json.dumps(f))["t"] == f["t"]
    bad = [{**GOOD_C, "d": "ab" * 47}, {**GOOD_C, "d": "zz" * 48}, {**GOOD_C, "c": 64}, {**GOOD_C, "nc": 32}, {**GOOD_C, "cid": "bad id"}, {**GOOD_C, "cid": ""},
           {**GOOD_W, "n": 512}, {**GOOD_W, "crc": "xyz"}, {**GOOD_W, "rv": 2}, {**GOOD_S, "st": "paused"}, {**GOOD_S, "why": "bad why!"}, {**GOOD_S, "n": 999}]
    for f in bad:
        with pytest.raises(WP.FrameError):
            WP.parse_frame(json.dumps(f))


# ------------------------------------------------------------------------------------------------------------------------------ bridge and API
def test_the_bridge_hands_capture_frames_to_the_sink_and_survives_a_failing_consumer():
    from torqva.service import SimulationService
    svc = SimulationService()
    seen = []
    svc.bridge.capture_sink = seen.append
    svc.bridge._on_line(json.dumps(GOOD_S).encode(), 1.0)
    assert seen and seen[0]["t"] == "caps" and seen[0]["st"] == "started"
    svc.bridge.capture_sink = lambda f: (_ for _ in ()).throw(RuntimeError("consumer bug"))
    svc.bridge._on_line(json.dumps({**GOOD_S, "seq": 8}).encode(), 1.1)       # must not raise into the reader thread


def test_the_bridge_needs_a_connected_authenticated_admin_and_valid_bounds():
    from torqva.models.schemas import Role
    from torqva.service import SimulationService
    b = SimulationService().bridge
    assert b.request_capture_start("cx1", 10, 2, "olga", Role.ADMIN)[1] == "device not connected"
    assert b.request_capture_start("cx1", 10, 2, "vera", Role.VIEWER)[1] == "ADMIN_REQUIRED"
    for args in (("bad id", 10, 2), ("cx1", 0, 2), ("cx1", 121, 2), ("cx1", 10, 1), ("cx1", 10, 21)):
        assert b.request_capture_start(*args, "olga", Role.ADMIN) == (False, "invalid capture parameters", None)
    assert b.request_capture_stop("vera", Role.OPERATOR)[1] == "ADMIN_REQUIRED"


class _Bridge:
    capture_sink = None
    sent = []
    ack = None

    @classmethod
    def request_capture_start(cls, cid, n, ev, user, role):
        cls.sent.append(("start", cid, n, ev, user))
        return True, "", 77

    @classmethod
    def request_capture_stop(cls, user, role):
        cls.sent.append(("stop", user))
        return True, "", 78

    @classmethod
    def sys_ack(cls, rid):
        return cls.ack

    @staticmethod
    def snapshot():
        return {"handshake": True}

    class model:
        edge_history = []


class _Svc:
    bridge = _Bridge

    @staticmethod
    def state():
        return {"last_window": None}


TOKENS = [{"sha256": hashlib.sha256(b"v").hexdigest(), "user": "vera", "role": "viewer"}, {"sha256": hashlib.sha256(b"a").hexdigest(), "user": "adam", "role": "admin"}]
H = lambda t: {"Authorization": f"Bearer {t}"}


@pytest.fixture()
def api(tmp_path, monkeypatch):
    import torqva.edge_ai.service as svc_mod
    monkeypatch.setattr(svc_mod, "CaptureStore", lambda: CaptureStore(tmp_path))
    _Bridge.sent, _Bridge.ack = [], None
    app = FastAPI()
    router = create_edge_ai_router(_Svc, TokenAuth(TOKENS))
    app.include_router(router)
    return TestClient(app), router.edge_service


def test_capture_control_is_admin_only_and_bounded(api):
    c, edge = api
    assert c.post("/api/torqva/edge-ai/capture/start", json={}).status_code == 401
    assert c.post("/api/torqva/edge-ai/capture/start", json={}, headers=H("v")).status_code == 403
    assert c.post("/api/torqva/edge-ai/capture/stop", headers=H("v")).status_code == 403
    for bad in ({"windows": 0}, {"windows": 121}, {"every": 1}, {"every": 21}, {"capture_id": "bad id"}):
        assert c.post("/api/torqva/edge-ai/capture/start", json=bad, headers=H("a")).status_code == 422
    assert _Bridge.sent == []
    r = c.post("/api/torqva/edge-ai/capture/start", json={"windows": 5, "every": 4, "capture_id": "abc1"}, headers=H("a")).json()
    assert r["ok"] is True and _Bridge.sent == [("start", "abc1", 5, 4, "adam")]
    assert c.post("/api/torqva/edge-ai/capture/start", json={"windows": 5}, headers=H("a")).json()["ok"] is False      # one capture at a time


def test_a_device_rejection_cancels_the_host_side_and_leaves_nothing_behind(api):
    c, edge = api
    assert c.post("/api/torqva/edge-ai/capture/start", json={"capture_id": "rej1"}, headers=H("a")).json()["ok"]
    _Bridge.ack = {"status": "REJECTED", "reason": "WRONG_SESSION"}
    s = c.get("/api/torqva/edge-ai/capture/status", headers=H("v")).json()
    assert s["state"] == "refused" and s["why"] == "WRONG_SESSION" and s["device_ack"]["reason"] == "WRONG_SESSION"
    assert c.get("/api/torqva/edge-ai/capture/sessions", headers=H("v")).json()["sessions"] == []
    assert c.post("/api/torqva/edge-ai/capture/start", json={"capture_id": "rej2"}, headers=H("a")).json()["ok"]        # free again


def test_the_router_registers_itself_as_the_bridge_capture_sink_and_a_stop_is_forwarded(api):
    c, edge = api
    assert _Bridge.capture_sink == edge.capture.on_frame
    assert c.post("/api/torqva/edge-ai/capture/stop", headers=H("a")).json()["ok"] is True and _Bridge.sent[-1] == ("stop", "adam")
