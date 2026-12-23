"""Software-level measurement: how long does a STOP wait inside the backend's command path, and can a motion line ever follow it on the wire?

No serial port, no hardware, no motor: DeviceBridge with a MemoryTransport (an in-process list of written lines), a scratch data directory and the write
guard armed. The numbers are wall-clock times of Python calls in this process on this machine. They say nothing about the physical STOP latency (USB or Wi-Fi
transport, firmware loop, driver stage, mechanical stop), which remains NOT VERIFIED and needs a bench measurement. The bridge has no command store here, so
the SQLite write that records a command before it is sent is NOT part of the numbers.

The present design (since commit d893acc): no command waits for a session renewal. During a "hello" renewal a motion command is written at once, without
sid or MAC; during an in-place "renew" it is written signed under the live session. The earlier wait (SESSION_RENEWAL_WAIT_S) and the cases that measured a
STOP behind it were removed with it. What can still hold a STOP is the single writer: a write already in progress.

Cases (timed ones are repeated; median, minimum and maximum are reported). A wrong end state, or a motion line after a STOP, raises and exits non-zero.
  1. STOP alone
  2. motion and STOP during a "hello" renewal            motion is sent unsigned at once, the STOP follows it
  3. motion and STOP during an in-place "renew"          motion is sent signed at once, the STOP follows it
  4. STOP while a write is in progress and two motion commands queue behind it: they are superseded and never reach the wire
  5. STOP while a motion command waits for the writer    the same, at the last lock before the transport
  6. STOP behind a slow transport write                  bounded by the writes themselves
  7. STOP when the link fails                            the transport refuses the write; the device is not connected
Run:  PYTHONUTF8=1 python scripts/development/measure_stop_contention.py [--json out.json] [--label text]
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

REPEATS = 7
MOTION = (("SET_SPEED", {"rpm": 1000}), ("START", {"duty_pct": 10}), ("SET_PWM", {"duty_pct": 12}))
MOTION_TYPES = tuple(a for a, _ in MOTION)


def require(cond, what):
    """Not `assert`: the checks must survive python -O."""
    if not cond:
        raise AssertionError(what)


def check_no_motion_after_stop(types):
    require("STOP" in types, f"no STOP on the wire: {types}")
    tail = types[types.index("STOP") + 1:]
    require(not [t for t in tail if t in MOTION_TYPES], f"a motion line followed the STOP: {types}")


def _load():
    """torqva is imported late so that main() can point the data directory at a scratch folder and arm the write guard first."""
    global manual, CmdState, DeviceBridge, MemoryTransport, GatedTransport, SlowTransport, parse_frame, Role, Conn
    from torqva.control import manual
    from torqva.control.commands import CmdState
    from torqva.device.serial_bridge import DeviceBridge
    from torqva.device.transport import MemoryTransport
    from torqva.device.wire_protocol import parse_frame
    from torqva.models.schemas import Role
    from torqva.telemetry.device_state import Conn

    class GatedTransport(MemoryTransport):
        def __init__(self):
            super().__init__()
            self.in_write, self.gate = threading.Event(), threading.Event()

        def write(self, data):
            self.in_write.set()
            require(self.gate.wait(5), "the gate was never opened")
            return super().write(data)

    class SlowTransport(MemoryTransport):
        def __init__(self, delay_s):
            super().__init__()
            self.delay_s, self.in_write = delay_s, threading.Event()

        def write(self, data):
            self.in_write.set()
            time.sleep(self.delay_s)
            return super().write(data)


def _status():
    s = {"t": "status", "seq": 0, "ts": 0, "fw": "3.3.0", "wiring": "W", "limits_v": 1, "state": "OK", "reason": "NONE", "mode": "HW", "drive": "CLOSED_LOOP", "ctl": 1,
         "hb_age": 10, "test": 0, "proto": 1, "dev": "RIG-1", "blk": "", "fm": 0}
    return parse_frame(json.dumps(s))


def make_bridge(transport=None):
    b = DeviceBridge(clock=time.monotonic, wall=lambda: 1.7e9 + time.monotonic())
    t = transport or MemoryTransport()
    t.open()
    b._transport = t
    b.model.conn = Conn.CONNECTED
    b.model.ingest(_status(), 100.0, 1.7e9)
    b.model.status_rx_wall = 1.7e9 + 100.0
    now = time.monotonic()
    b._auth = {"state": "active", "sid": "a" * 16, "sk": b"s" * 32, "expires": now + 599.0, "restarts": b.model.counters["restarts"], "dev": "RIG-1", "established": now}
    return b, t


def send(b, action, params=None):
    return b.request_command(action, params or {}, "measure", Role.OPERATOR)


def timed_stop(b):
    t0 = time.perf_counter()
    rec = send(b, "STOP")
    return (time.perf_counter() - t0) * 1000.0, rec


def summarise(xs):
    return {"n": len(xs), "median_ms": round(statistics.median(xs), 3), "max_ms": round(max(xs), 3), "min_ms": round(min(xs), 3)}


def lines(t):
    return [json.loads(raw) for raw in t.written]


def types_of(t):
    return [m.get("type") for m in lines(t)]


def case_alone():
    out = []
    for _ in range(REPEATS):
        b, t = make_bridge()
        ms, rec = timed_stop(b)
        require(rec.state == CmdState.SENT, f"STOP alone ended {rec.state}")
        require(types_of(t) == ["STOP"], types_of(t))
        out.append(ms)
    return summarise(out)


def case_during_renewal(kind):
    """kind "hello": the session is being replaced (wait_challenge). kind "renew": it is extended in place and stays active."""
    out, motion_ms = [], []
    for _ in range(REPEATS):
        b, t = make_bridge()
        if kind == "hello":
            b._auth["state"] = "wait_challenge"
        else:
            b._auth.update({"rn": True, "ttl_s": 600.0, "renew": {"pending": 1, "sent_at": time.monotonic(), "ttl_s": 600.0}})
        t0 = time.perf_counter()
        results = [send(b, a, p) for a, p in MOTION]
        motion_ms.append((time.perf_counter() - t0) * 1000.0)
        require([r.state for r in results] == [CmdState.SENT] * 3, f"motion during a {kind}: {[r.state for r in results]}")
        ms, rec = timed_stop(b)
        require(rec.state == CmdState.SENT, f"STOP during a {kind} ended {rec.state}")
        require(types_of(t) == [*MOTION_TYPES, "STOP"], types_of(t))
        signed = [bool(m.get("sid") and m.get("m")) for m in lines(t)]
        require(signed == [kind == "renew"] * 4, f"signed lines during a {kind}: {signed}")
        check_no_motion_after_stop(types_of(t))
        out.append(ms)
    return {**summarise(out), "three_motion_commands_together": summarise(motion_ms), "lines_signed_with_the_session": kind == "renew"}


class Tracked:
    """A lock that says how many callers have reached it, so a case knows a command is waiting instead of sleeping and hoping."""
    def __init__(self):
        self.lock, self.reached = threading.Lock(), threading.Semaphore(0)

    def __enter__(self):
        self.reached.release()
        self.lock.acquire()

    def __exit__(self, *exc):
        self.lock.release()


def _thread(fn, sink):
    th = threading.Thread(target=lambda: sink.append(fn()), daemon=True)
    th.start()
    return th


def _wait_epoch(b, before):
    end = time.monotonic() + 2
    while b._stop_epoch == before:
        require(time.monotonic() < end, "the STOP never raised the stop epoch: it is queued behind something")
        time.sleep(0.001)


def case_queued_behind_a_write():
    out = []
    for _ in range(REPEATS):
        b, t = make_bridge(GatedTransport())
        b._manual_lock = Tracked()
        first, queued, stop = [], [], []
        ths = [_thread(lambda: send(b, "SET_SPEED", {"rpm": 1000}), first)]
        try:
            require(t.in_write.wait(2), "the first command never reached the transport")
            b._manual_lock.reached.acquire(timeout=2)
            for action, params in MOTION[1:]:
                ths.append(_thread(lambda a=action, p=params: send(b, a, p), queued))
                require(b._manual_lock.reached.acquire(timeout=2), "a motion command did not queue")
            epoch = b._stop_epoch
            ths.append(_thread(lambda: send(b, "STOP"), stop))
            _wait_epoch(b, epoch)
            t0 = time.perf_counter()
        finally:
            t.gate.set()
        ths[-1].join(5)
        out.append((time.perf_counter() - t0) * 1000.0)
        for th in ths:
            th.join(5)
        require(stop and stop[0].state == CmdState.SENT, "the STOP was not sent")
        require(first and first[0].state == CmdState.SENT, "the command already being written was lost")
        require([(r.state, r.reasons) for r in queued] == [(CmdState.REJECTED, [manual.SUPERSEDED])] * 2, f"queued motion: {[r.state for r in queued]}")
        require(types_of(t) == ["SET_SPEED", "STOP"], types_of(t))
    return {**summarise(out), "measured_from": "the end of the write in progress", "queued_motion_commands_superseded": 2}


def case_waiting_for_the_writer():
    out = []
    for _ in range(REPEATS):
        b, t = make_bridge()
        wire = b._command_wire_lock = Tracked()
        motion, stop = [], []
        wire.lock.acquire()                                       # the single writer is busy (a heartbeat, a slow write)
        try:
            th = _thread(lambda: send(b, "SET_SPEED", {"rpm": 1000}), motion)
            require(wire.reached.acquire(timeout=2), "the motion command never reached the writer")
            epoch = b._stop_epoch
            sth = _thread(lambda: send(b, "STOP"), stop)
            _wait_epoch(b, epoch)
            require(wire.reached.acquire(timeout=2), "the STOP never reached the writer")
            t0 = time.perf_counter()
        finally:
            wire.lock.release()
        sth.join(5)
        out.append((time.perf_counter() - t0) * 1000.0)
        th.join(5)
        require(stop and stop[0].state == CmdState.SENT, "the STOP was not sent")
        require(motion and motion[0].state == CmdState.REJECTED and motion[0].reasons == [manual.SUPERSEDED], "the waiting motion command was not superseded")
        require(types_of(t) == ["STOP"], types_of(t))
    return {**summarise(out), "measured_from": "the release of the writer"}


def case_behind_slow_write(delay_s=0.3):
    out = []
    for _ in range(REPEATS):
        b, t = make_bridge(SlowTransport(delay_s))
        motion = []
        th = _thread(lambda: send(b, "SET_SPEED", {"rpm": 1000}), motion)
        require(t.in_write.wait(2), "the motion command never reached the transport")
        ms, rec = timed_stop(b)
        th.join(5)
        require(rec.state == CmdState.SENT, f"STOP behind a slow write ended {rec.state}")
        check_no_motion_after_stop(types_of(t))
        out.append(ms)
    return {**summarise(out), "injected_write_delay_s": delay_s,
            "note": "the writer is single by design (no concurrent transport writes): the STOP waits for the write in progress and then performs its own, so the injected delay counts twice"}


def case_link_failure():
    refused, disconnected = [], []
    for _ in range(REPEATS):
        b, t = make_bridge()
        t.fail_writes = True
        ms, rec = timed_stop(b)
        require(rec.state == CmdState.FAILED, f"STOP on a refusing link ended {rec.state}")
        refused.append(ms)
    for _ in range(REPEATS):
        b, t = make_bridge()
        b._transport = None                                       # no transport attached: the bridge reports not connected
        ms, rec = timed_stop(b)
        require(rec.state == CmdState.REJECTED, f"STOP without a link ended {rec.state}")
        disconnected.append(ms)
    return {"transport_refuses_the_write": {**summarise(refused), "end_state": "FAILED (reported to the caller, not hidden)"},
            "device_not_connected": {**summarise(disconnected), "end_state": "REJECTED: DEVICE NOT CONNECTED"}}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", default=None)
    ap.add_argument("--label", default="")
    a = ap.parse_args()
    with tempfile.TemporaryDirectory(prefix="torqva_stop_", ignore_cleanup_errors=True) as scratch:
        os.environ["TORQVA_DATA_DIR"] = scratch                   # overrides whatever the shell had: this script never needs real data
        from torqva import write_guard
        log = Path(scratch) / "write_guard.log"
        write_guard.arm(log)
        _load()
        res = {
            "what": "software-level wait of a STOP inside DeviceBridge.request_command (in-process, MemoryTransport, no hardware, no command store)",
            "label": a.label,
            "not_measured": "physical STOP latency (transport, firmware loop, driver stage, mechanical stop): NOT VERIFIED",
            "repeats": REPEATS,
            "stop_alone": case_alone(),
            "stop_during_a_hello_renewal": case_during_renewal("hello"),
            "stop_during_an_in_place_renew": case_during_renewal("renew"),
            "stop_with_motion_queued_behind_a_write": case_queued_behind_a_write(),
            "stop_with_motion_waiting_for_the_writer": case_waiting_for_the_writer(),
            "stop_behind_slow_transport_write": case_behind_slow_write(),
            "stop_when_the_link_fails": case_link_failure(),
        }
        require(not write_guard.refusals(log), "something tried to write real data")
    print(json.dumps(res, indent=1))
    if a.json:
        Path(a.json).write_text(json.dumps(res, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
