"""Direct operator mode preserves authenticated-session heartbeats; it never sends unauthenticated motion-control keepalives."""
import json

from torqva.device.serial_bridge import DeviceBridge
from torqva.device.transport import MemoryTransport
from torqva.telemetry.device_state import Conn


def _bridge(direct: bool):
    b = DeviceBridge()
    b.direct_mode = direct
    t = MemoryTransport(); t.open()
    b._transport = t
    b.model.conn = Conn.CONNECTED
    b.model.status = {"ctl": 1}
    return b, t


def _sent(t):
    return [json.loads(x.decode()) for x in t.written]


def test_direct_mode_without_a_session_never_sends_an_unauthenticated_heartbeat():
    b, t = _bridge(True)
    b._heartbeat_tick(100.0)
    b._heartbeat_tick(100.6)
    assert _sent(t) == []


def test_no_heartbeat_without_a_session_when_direct_mode_is_off_or_control_is_not_compiled_in():
    b, t = _bridge(False)
    b._heartbeat_tick(100.0)
    assert t.written == []
    b, t = _bridge(True)
    b.model.status = {"ctl": 0}
    b._heartbeat_tick(100.0)
    assert t.written == []
