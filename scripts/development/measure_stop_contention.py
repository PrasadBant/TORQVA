"""Software-level measurement: how long does a STOP wait inside the backend's command path when other commands are in flight or the link fails?

No serial port, no hardware, no motor: DeviceBridge with a MemoryTransport (an in-process list of written lines). The numbers are wall-clock times of
Python calls in this process on this machine. They say nothing about the physical STOP latency (USB or Wi-Fi transport, firmware loop, driver stage,
mechanical stop), which remains NOT VERIFIED and needs a bench measurement.

Cases (each repeated; the median, the minimum and the maximum are reported):
  1. STOP alone                                     the cost of the path with nothing else running
  2. STOP while a SET_SPEED waits for a renewal     the SET_SPEED is waiting for an idle session renewal (up to SESSION_RENEWAL_WAIT_S)
  3. STOP behind a queue of motion commands         three SET_SPEED / START / SET_PWM commands are queued, all waiting for the renewal
  4. STOP while a write holds the wire              a slow transport write is in progress (the single writer is shared, so this is bounded by the write itself)
  5. STOP when the link fails                       the transport refuses the write; and the device is not connected
  6. STOP during renewal with a queue: what reached the wire (the ORDER of the motion lines relative to the STOP; a motion line after the STOP restarts the drive)
Run:  PYTHONUTF8=1 python scripts/development/measure_stop_contention.py [--json out.json] [--label before|after]
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from torqva.control import manual                      # noqa: E402
from torqva.control.commands import CmdState           # noqa: E402
from torqva.device.serial_bridge import DeviceBridge   # noqa: E402
from torqva.device.transport import MemoryTransport    # noqa: E402
from torqva.device.wire_protocol import parse_frame    # noqa: E402
from torqva.models.schemas import Role                 # noqa: E402
from torqva.telemetry.device_state import Conn         # noqa: E402

REPEATS = 7
MOTION = (("SET_SPEED", {"rpm": 1000}), ("START", {"duty_pct": 10}), ("SET_PWM", {"duty_pct": 12}))


def _status():
    s = {"t": "status", "seq": 0, "ts": 0, "fw": "3.3.0", "wiring": "W", "limits_v": 1, "state": "OK", "reason": "NONE", "mode": "HW", "drive": "CLOSED_LOOP", "ctl": 1,
         "hb_age": 10, "test": 0, "proto": 1, "dev": "RIG-1", "blk": "", "fm": 0}
    return parse_frame(json.dumps(s))


def make_bridge(transport=None):
    clock = [100.0]
    b = DeviceBridge(clock=lambda: time.monotonic(), wall=lambda: 1.7e9 + time.monotonic())
    t = transport or MemoryTransport()
    t.open()
    b._transport = t
    b.model.conn = Conn.CONNECTED
    b.model.ingest(_status(), clock[0], 1.7e9)
    b.model.status_rx_wall = 1.7e9 + clock[0]
    return b, t


def active(b):
    now = time.monotonic()
    b._auth = {"state": "active", "sid": "a" * 16, "sk": b"s" * 32, "expires": now + 599.0, "restarts": b.model.counters["restarts"], "dev": "RIG-1", "established": now}


def timed_stop(b):
    t0 = time.perf_counter()
    rec = b.request_command("STOP", {}, "measure", Role.OPERATOR)
    return (time.perf_counter() - t0) * 1000.0, rec


def summarise(xs):
    return {"n": len(xs), "median_ms": round(statistics.median(xs), 3), "max_ms": round(max(xs), 3), "min_ms": round(min(xs), 3)}


def wire_types(t):
    out = []
    for raw in t.written:
        try:
            out.append(json.loads(raw).get("type"))
        except ValueError:
            pass
    return out


def case_alone():
    out = []
    for _ in range(REPEATS):
        b, t = make_bridge(); active(b)
        ms, rec = timed_stop(b)
        assert rec.state == CmdState.SENT, rec.state
        out.append(ms)
    return summarise(out)


def _start_queue(b, n):
    """n motion commands from separate threads, all waiting for a renewal that never completes in this process."""
    ths = []
    results = []
    started = threading.Event()

    def run(action, params):
        started.set()
        results.append(b.request_command(action, params, "measure", Role.OPERATOR))

    for i in range(n):
        action, params = MOTION[i % len(MOTION)]
        th = threading.Thread(target=run, args=(action, params), daemon=True); th.start(); ths.append(th)
        started.wait(); started.clear(); time.sleep(0.02)
    time.sleep(0.1)                                           # let the first take the lock and begin to wait
    return ths, results


def case_behind_renewal(queue=1):
    out, order, states = [], [], []
    for _ in range(REPEATS):
        b, t = make_bridge(); active(b)
        b._auth["state"] = "wait_challenge"                       # a renewal is in flight and never completes in this process
        ths, results = _start_queue(b, queue)
        ms, rec = timed_stop(b)
        for th in ths:
            th.join(timeout=10 + queue * 2)
        out.append(ms)
        types = wire_types(t)
        order.append(types)
        states.append(sorted(r.state.value for r in results))
        assert rec.state in (CmdState.SENT, CmdState.REJECTED, CmdState.FAILED), rec.state
    stop_idx = [o.index("STOP") if "STOP" in o else None for o in order]
    after_stop = [sum(1 for ty in o[i + 1:] if ty in ("START", "SET_SPEED", "SET_PWM")) if i is not None else None for o, i in zip(order, stop_idx)]
    return {**summarise(out), "queued_motion_commands": queue, "renewal_wait_bound_s": manual.SESSION_RENEWAL_WAIT_S,
            "motion_lines_on_the_wire_after_the_STOP": after_stop, "lines_on_the_wire_first_repeat": order[0], "queued_command_end_states_first_repeat": states[0]}


class SlowTransport(MemoryTransport):
    def __init__(self, delay_s):
        super().__init__(); self.delay_s = delay_s; self.in_write = threading.Event()

    def write(self, data):
        self.in_write.set(); time.sleep(self.delay_s)
        return super().write(data)


def case_behind_slow_write(delay_s=0.3):
    out = []
    for _ in range(REPEATS):
        b, t = make_bridge(SlowTransport(delay_s)); active(b)
        th = threading.Thread(target=lambda: b.request_command("SET_SPEED", {"rpm": 1000}, "measure", Role.OPERATOR), daemon=True); th.start()
        t.in_write.wait(timeout=2)
        ms, rec = timed_stop(b)
        th.join(timeout=5)
        out.append(ms)
    return {**summarise(out), "injected_write_delay_s": delay_s,
            "note": "the writer is single by design (no concurrent transport writes): the STOP waits for the write in progress and then performs its own, so the injected delay counts twice"}


def case_link_failure():
    refused, disconnected = [], []
    for _ in range(REPEATS):
        b, t = make_bridge(); active(b)
        t.fail_writes = True
        ms, rec = timed_stop(b)
        assert rec.state == CmdState.FAILED, rec.state
        refused.append(ms)
    for _ in range(REPEATS):
        b, t = make_bridge(); active(b)
        b._transport = None                                       # no transport attached: the bridge reports not connected
        ms, rec = timed_stop(b)
        assert rec.state == CmdState.REJECTED, rec.state
        disconnected.append(ms)
    return {"transport_refuses_the_write": {**summarise(refused), "end_state": "FAILED (reported to the caller, not hidden)"},
            "device_not_connected": {**summarise(disconnected), "end_state": "REJECTED: DEVICE NOT CONNECTED"}}


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--json", default=None); ap.add_argument("--label", default="")
    a = ap.parse_args()
    res = {
        "what": "software-level wait of a STOP inside DeviceBridge.request_command (in-process, MemoryTransport, no hardware)",
        "label": a.label,
        "not_measured": "physical STOP latency (transport, firmware loop, driver stage, mechanical stop): NOT VERIFIED",
        "repeats": REPEATS,
        "stop_alone": case_alone(),
        "stop_behind_command_waiting_for_session_renewal": case_behind_renewal(1),
        "stop_behind_three_queued_motion_commands_waiting_for_session_renewal": case_behind_renewal(3),
        "stop_behind_slow_transport_write": case_behind_slow_write(),
        "stop_when_the_link_fails": case_link_failure(),
    }
    print(json.dumps(res, indent=1))
    if a.json:
        Path(a.json).write_text(json.dumps(res, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
