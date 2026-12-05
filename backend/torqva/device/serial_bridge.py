"""USB-serial bridge between the ESP32-S3 firmware and the TORQVA backend. The backend OWNS the serial port (one reader thread, one locked writer); the browser never touches it.

Wire protocol = the firmware's own JSON-lines protocol, version 1 (firmware/lib/torqva_core/communication/protocol.cpp), 115200 8N1 over USB-CDC (the baud rate is ignored by USB-CDC but is
configured explicitly). One object per line, at most MAX_LINE bytes:
  fast   {t,seq,ts,rpm,sp,duty,v,i,p,q}                  10 Hz    rpm [rpm], setpoint [rpm], duty [%], bus voltage [V], current [A], power [W], q = validity bit mask
  slow   {t,seq,ts,housing,q}                            1 Hz     degrees C
  status {t,seq,ts,fw,wiring,limits_v,state,reason,mode,drive,ctl,hb_age,test,proto,dev,blk,fm}   1 Hz and on change; proto must be 1
  ack    {t,id,status,reason[,dev][,sid]}                reply to a command id
`q` bits: current 1, voltage 2, housing 4, rpm 16, vibration 32; a clear bit means INVALID and the value is never shown as a number. The firmware does not measure vibration or
acceleration yet (bit 32 is always clear): they are reported as "unavailable". `seq` is one gapless counter shared by all frame types; a restart of the device shows as seq going backwards.

TRUST BOUNDARY (explicit): USB serial gives NO authentication, encryption or session. It is treated as inside the physical trust boundary of the host computer; anyone with access to the
port or the host can talk to the device. Direct operator mode removes APPLICATION approval gates only (AI, diagnostics, learning, recording): START / speed / PWM still need an
operator or admin role (API) and are bounded by the approved limits, and every non-STOP frame (commands and the 0.5 s dead-man HEARTBEAT) is bound to the authenticated
session with an HMAC. Without an active session no heartbeat is sent at all and the firmware refuses non-STOP commands (NO_SECURE_SESSION). STOP needs no session and is never
refused. The device's own protections (current, voltage, temperature, overspeed, rpm loss, heartbeat) stop the motor. There is no physical E-stop input. A web STOP is not an
emergency stop.
"""
from __future__ import annotations

import collections
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import threading
from pathlib import Path
import time
from typing import Any, Callable, Deque, Dict, List, Optional

from torqva.analysis.physical_adapter import analysis_status, compute_physical_diagnostics
from torqva.models.schemas import Role
from torqva.control.commands import CmdState, CommandRecord, _OPEN
from torqva.control.manual import is_stop_action, submit_manual_command
from torqva.device.transport import ERROR_HELP, Transport, TransportError
from torqva.device.wire_protocol import FrameError, UINT32, escape_sample, parse_frame, wifi_canon_v2
from torqva.safety.operating_policy import (
    EFFECTIVE_PWM_LIMIT_PCT,
    EXTENDED_PWM_CANDIDATE_MAX_PCT,
    EXTENDED_PWM_CANDIDATE_MIN_PCT,
    EXTENDED_RPM_MAX,
    HARDWARE_INVENTORY_V12,
    NOMINAL_RPM_MAX,
    PhysicalControlPolicy,
    REGULAR_RPM_MAX,
    classify_rpm_zone,
    mode_limits,
    pwm_cap_for_mode,
)
from torqva.telemetry.device_state import Conn, DeviceModel
from torqva.telemetry.events import EventHub

log = logging.getLogger("torqva.serial")

ERROR_EVENT_INTERVAL_S = 2.0                # repeated protocol errors are aggregated into one event per code per interval
HANDSHAKE_TIMEOUT_S = 5.0                   # port open but no valid status frame for this long -> HANDSHAKE_TIMEOUT diagnostic (no disconnect, no retry loop)





COMMAND_TIMEOUT_S = 6.0
MAX_COMMANDS_KEPT = 200






# --------------------------------------------------------------------------------------------------------------- transports
# --------------------------------------------------------------------------------------------------------------- event hub (bounded)
# --------------------------------------------------------------------------------------------------------------- the bridge
_RESET = {1: "power-on", 2: "external reset", 3: "software reset", 4: "panic/crash", 5: "interrupt watchdog", 6: "task watchdog", 7: "watchdog", 8: "deep sleep", 9: "brown-out (supply dipped)", 10: "SDIO"}
_CLOSE = {0: "", 1: "send failed or timed out (the WebSocket client aborted the connection)", 2: "WebSocket error",
          3: "WebSocket dropped (transport error or peer close; not proven to be the backend)", 4: "connection lost (not connected)", 5: "reconnect requested",
          6: "trial ended", 7: "TCP stalled: no send-buffer room for 8 s"}
_PHASE = {0: "starting", 1: "joining Wi-Fi", 2: "connecting TLS WebSocket", 3: "link up", 4: "closing the WebSocket", 5: "waiting to retry"}


def net_link_diagnostics(f):
    """The board's own account of its Wi-Fi link (additive net_info fields): why this boot happened and why the last link ended."""
    if "rr" not in f:
        return {}
    return {"reset_reason": _RESET.get(f["rr"], "code %s" % f["rr"]), "link_close_cause": _CLOSE.get(f["lc"], "code %s" % f["lc"]), "link_errno": f["le"], "last_link_s": f["lu"],
            "links_since_boot": f["ln"], "rssi_at_close": f["lr"], "max_send_ms": f["sm"]}


_PS = {0: "off", 1: "modem sleep (min)", 2: "modem sleep (max)"}
_WIFI_REASON = {0: "", 2: "authentication expired", 3: "deauthenticated (AP left)", 4: "disassociated (inactivity)", 6: "not authenticated", 7: "not associated",
                8: "station left the network", 15: "4-way handshake timeout (wrong password?)", 23: "802.1X authentication failed", 200: "beacon timeout (AP lost)",
                201: "network not found", 202: "authentication failed", 203: "association failed", 204: "handshake timeout"}
SEND_BUCKETS = ("<20 ms", "20-99 ms", "100-299 ms", "300-999 ms", ">=1000 ms")


def link_diag_view(f: Dict[str, Any]) -> Dict[str, Any]:
    """The board's link measurements (link_diag frame) as named, device-reported values. Nothing is estimated here."""
    return {"power_save": _PS.get(f["ps"], "code %s" % f["ps"]), "tcp_nodelay_sockets": f["nd"], "wifi_disconnect_reason": _WIFI_REASON.get(f["wdr"], "code %s" % f["wdr"]),
            "wifi_disconnect_code": f["wdr"], "wifi_disconnects": f["wdn"], "min_free_heap": f["mh"], "prio_queue_peak": f["pq"], "tele_queue_peak": f["tq"],
            "telemetry_dropped": f["td"], "priority_dropped": f["pd"], "rx_dropped": f["rd"], "frames_sent": f["fr"], "avg_send_ms": f["sa"],
            "send_histogram": dict(zip(SEND_BUCKETS, f["sh"])), "max_rx_handling_ms": f["rx"], "last_close_code": f["cc"], "link_uptime_s": f["lu"],
            "link_task_stack_free": f["sl"], "oled_task_stack_free": f["so"],
            **({"link_phase": _PHASE.get(f["ph"], "code %s" % f["ph"]), "link_phase_s": f["pa"]} if "ph" in f else {}),
            **({"tcp_stalls": f["st"], "longest_stall_ms": f["sx"]} if "st" in f else {}),
            **({"send_lock_waits": f["lw"]} if "lw" in f else {}), **({"wifi_driver_resets": f["dr"]} if "dr" in f else {}), **({"absent_network_scans": f["as"]} if "as" in f else {}), "updated_at": time.time()}


class DeviceBridge:
    def __init__(self, hub: Optional[EventHub] = None, policy: Optional[PhysicalControlPolicy] = None, expected_device_id: Optional[str] = None,
                 clock: Callable[[], float] = time.monotonic, wall: Callable[[], float] = time.time):
        self.hub = hub or EventHub()
        self.autoconnect = None                                    # optional AutoConnector (only when TORQVA_DEVICE_PORT is configured)
        self.link = None                                           # DeviceLinkManager for Wi-Fi device links (set by device_routes; see device_link.py)
        self.keystore = None                                       # optional KeyStore (per-device authentication keys); None = no authenticated session can ever start
        self._auth: Dict[str, Any] = {"state": "none"}
        self._hb_ids: "collections.deque[int]" = collections.deque(maxlen=64)       # ids of the periodic authenticated heartbeats (their acknowledgements are not command results)
        self._hb_sent: Dict[int, float] = {}                       # heartbeat id -> monotonic send time, bounded: the source of the measured round-trip time
        self._rtt: "collections.deque[float]" = collections.deque(maxlen=120)       # seconds, host heartbeat sent -> its acknowledgement received
        self._hb_stats = {"sent": 0, "acked": 0}
        self._hb_last = 0.0
        self._cfg: Dict[str, Any] = {}                             # runtime-limit push state: {sent_ver, sent_at, ack_ok, ack_reason}
        self.ota_info: Optional[Dict[str, Any]] = None             # the latest "ota_info" frame (+ _at); None until the device reports one
        self.ota_last: Optional[Dict[str, Any]] = None             # the latest "ota" progress frame
        self.ota_listener: Optional[Callable[[Dict[str, Any]], None]] = None   # the Firmware Manager (firmware.py)
        self._auth_next = 0.0
        self.operating_config = None                               # the OperatingConfigManager (operating limits, DS18B20 housing ROM); None until the service attaches one
        self.policy = policy or PhysicalControlPolicy()
        self.model = DeviceModel(expected_device_id=expected_device_id)
        self._clock, self._wall = clock, wall
        self._transport: Optional[Transport] = None
        self._thread: Optional[threading.Thread] = None
        self._stop_evt = threading.Event()
        self._manual_lock = threading.Lock()
        self._manual_revision = 0
        self._revision_lock = threading.Lock()                 # guards _manual_revision and _stop_epoch only (held for one integer update; never across I/O or a wait)
        self._stop_epoch = 0                                   # +1 for every authorised STOP; a motion command that arrived before it is superseded (see control/manual.py)
        self._command_wire_lock = threading.Lock()
        self._wlock = threading.Lock()                         # the single controlled writer
        self._lock = threading.RLock()                         # model / command table
        self.commands: "collections.OrderedDict[int, CommandRecord]" = collections.OrderedDict()
        self._next_id = int.from_bytes(os.urandom(2), "big") + 1          # unique ids, never reused within a run; the device keeps a short duplicate cache
        self._next_seq = int(time.time() * 10) & 0x7FFFFFFF
        self._stale_reported = False
        self._connect_lock = threading.Lock()                  # serialises connect/disconnect: no overlapping opens, no leaked handles
        self._connecting = False
        self._err_state: Dict[str, Any] = {}
        self.store = None
        self.ds18b20_warning: Optional[str] = None
        self.serial_logs: Deque[Dict[str, Any]] = collections.deque(maxlen=2000)
        self.device_net_info: Dict[str, Any] = {}
        self.wifi_state: Optional[Dict[str, Any]] = None            # the latest "wifi_state" frame (+ _at): staged-network support, trial state, committed network name
        self._wifi_scan: Dict[str, Any] = {"state": "idle", "networks": [], "request": None, "why": "", "started_at": None, "finished_at": None}
        self._sys_ids: Dict[int, Optional[Dict[str, Any]]] = {}      # ids of authenticated system frames (wifi stage / commit / scan) -> their acknowledgement once it arrives
        self.capture_sink: Optional[Callable[[Dict[str, Any]], None]] = None   # optional consumer of raw-capture frames (caps / capc / capw); set by whoever collects datasets, never required
        self._direct_mode: bool = True
        self._universal_mode: bool = True
        self._last_telemetry_pub: float = -1e9

    @property
    def direct_mode(self) -> bool:
        return self._direct_mode

    @direct_mode.setter
    def direct_mode(self, val: bool) -> None:
        self._direct_mode = bool(val)

    @property
    def universal_mode(self) -> bool:
        return self._universal_mode

    @universal_mode.setter
    def universal_mode(self, val: bool) -> None:
        self._universal_mode = bool(val)

    def load_persisted_commands(self) -> None:
        if self.store is None:
            return
        persisted = self.store.list("command", provenance="MEASURED")
        with self._lock:
            for item in persisted[-MAX_COMMANDS_KEPT:]:
                cid = item.get("id")
                if cid is not None and cid not in self.commands:
                    try:
                        int_id = int(cid)
                    except (ValueError, TypeError):
                        continue
                    rec = CommandRecord(
                        id=int_id,
                        action=item.get("action", "STOP"),
                        params=item.get("params", {}),
                        requested_by=item.get("requested_by", "persisted"),
                        role=item.get("role", "admin"),
                        created=item.get("created_unix", self._wall()),
                    )
                    st_val = item.get("state", "COMPLETED")
                    rec.state = CmdState(st_val) if st_val in [e.value for e in CmdState] else CmdState.EXECUTED
                    rec.reasons = item.get("reasons", [])
                    rec.ack_reason = item.get("ack_reason", "")
                    self.commands[int_id] = rec

    def check_ds18b20(self, f: Dict[str, Any]) -> None:
        """Only the housing DS18B20 is fitted; warn when the device reports a ROM id that is not the configured one."""
        c = self.operating_config
        mapping = (c.ds18b20_mapping if c is not None else {}) or {}
        configured = mapping.get("housing")
        rom = f.get("rom0") or f.get("rom_housing")
        rom_str = str(rom).strip().upper() if rom else None
        if rom_str and configured and rom_str != configured:
            self.ds18b20_warning = f"WARNING: Unknown DS18B20 ROM ID detected: {rom_str}."
        else:
            self.ds18b20_warning = None

    # ---- connection ownership
    @property
    def connected(self) -> bool:
        return self._transport is not None

    def connect(self, transport: Transport) -> None:
        with self._lock:
            if self._transport is not None:
                raise RuntimeError("a serial connection is already open: disconnect first (one owner per port)")
            if self._connecting:
                raise RuntimeError("a connection attempt is already in progress")
            self._connecting = True                            # claimed BEFORE the (slow) open, so a concurrent request cannot open the port a second time
        try:
            with self._connect_lock:
                with self._lock:
                    self.model.reset_session()
                    self.model.conn, self.model.last_error, self.model.last_error_code, self.model.last_error_detail = Conn.CONNECTING, "", "", ""
                    self.model.connecting_since = self._clock()
                    self.model.port = getattr(transport, "port", None)
                try:
                    transport.open()
                except TransportError as e:
                    with self._lock:
                        self.model.conn, self.model.last_error = Conn.ERROR, str(e)
                        self.model.last_error_code, self.model.last_error_detail = e.code, e.detail
                        self.model.connecting_since = None
                    log.warning("serial open failed: code=%s detail=%s", e.code, e.detail)
                    self.hub.publish("connection_error", {"error": str(e), "code": e.code})
                    raise
                with self._lock:
                    self._transport = transport
                    self._stop_evt.clear()
                    self._stale_reported = False
        finally:
            with self._lock:
                self._connecting = False
        log.info("serial port opened (%s); waiting for the device handshake", type(transport).__name__)
        self._thread = threading.Thread(target=self._reader, name="torqva-serial-reader", daemon=True)
        self._thread.start()
        self.hub.publish("device_connecting", {})

    def disconnect(self, reason: str = "requested") -> None:
        t = self._thread
        self._stop_evt.set()
        if t is not None and t is not threading.current_thread():
            t.join(timeout=3)
        self._teardown(reason)

    def _teardown(self, reason: str) -> None:
        with self._lock:
            tr, self._transport = self._transport, None
            self._auth_reset()
            self._hb_sent.clear(); self._rtt.clear(); self._hb_stats.update(sent=0, acked=0)       # link-quality figures belong to one link
            was = self.model.conn != Conn.DISCONNECTED
            self.model.conn = Conn.DISCONNECTED
            for rec in self.commands.values():
                if rec.state in _OPEN:
                    rec.state, rec.reasons = CmdState.UNKNOWN_OUTCOME, [f"link ended: {reason}"]       # never replayed on reconnect
                    self.hub.publish("command_unknown_outcome", rec.public())
        if tr is not None:
            tr.close()                                                                             # release the port
            if self.link is not None:
                self.link.record("transport_ended", {"transport": getattr(tr, "kind", "usb"), "port": getattr(tr, "port", None), "reason": reason})
        if was:
            self.hub.publish("device_disconnected", {"reason": reason})
            self._ota_link(False, reason)

    # ---- reader loop (bounded, no busy loop: blocking read with a timeout)
    def _reader(self) -> None:
        tr = self._transport
        try:
            while not self._stop_evt.is_set():
                try:
                    line = tr.read_line(0.2)
                except TransportError as e:
                    with self._lock:
                        self.model.last_error, self.model.last_error_code, self.model.last_error_detail = str(e), e.code, e.detail
                    log.warning("serial read failed: code=%s detail=%s", e.code, e.detail)
                    self.hub.publish("connection_error", {"error": str(e), "code": e.code})
                    self._teardown("transport error")
                    return
                now = self._clock()
                if line is not None:
                    self._on_line(line, now)
                self._housekeeping(now)
        finally:
            if self._transport is tr and self._stop_evt.is_set():
                pass

    def _on_diag_frame(self, f: Dict[str, Any]) -> None:
        """Controller/Hall diagnostics: kept raw and separate from the recording schema. 'cfgx' (image identity + effective config) is held for the status view; 'ctl' frames are
        forwarded to DeviceModel for live saturation and raw-vs-filtered telemetry and appended to backend/data/diagnostics JSONL. A write failure
        never affects telemetry or control."""
        entry = {"ts_unix": self._wall(), **f}
        if f["t"] == "cfgx":
            with self._lock:
                self.device_cfgx = entry
                if isinstance(f.get("max_duty"), (int, float)):
                    self.model.approved_max_duty_pct = float(f["max_duty"])
            return
        with self._lock:
            self.model.ingest_ctl(f, self._clock(), entry["ts_unix"])
        try:
            d = Path(__file__).resolve().parents[2] / "data" / "diagnostics"
            if not os.environ.get("PYTEST_CURRENT_TEST"):                         # tests never write real data
                d.mkdir(parents=True, exist_ok=True)
                with open(d / f"ctl_{time.strftime('%Y%m%d', time.gmtime(entry['ts_unix']))}.jsonl", "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(entry, separators=(",", ":")) + "\n")
        except OSError:
            pass

    def _on_line(self, line: bytes, now: float) -> None:
        if not line or not line.strip():
            return
        try:
            f = parse_frame(line)
        except FrameError as e:
            with self._lock:
                self.model.counters["malformed"] += 1
                self.model.samples.append(escape_sample(line))
                if e.code == "UNSUPPORTED_PROTOCOL":
                    self.model.counters["unsupported_protocol"] += 1
                    self.model.last_error = "unsupported firmware protocol version"
                elif e.code == "UNKNOWN_TYPE":
                    self.model.counters["unknown_type"] += 1
            self._protocol_error(e.code)
            return
        if f["t"] == "id_ok":
            return                                                 # the board answers a standby link's identity challenge on every transport; only the standby copy counts
        if f["t"] in ("auth_ch", "auth_ok", "auth_err"):
            self._on_auth_frame(f, now)
            return
        if f["t"] == "cfg_ack":
            self._on_cfg_ack(f)
            return
        if f["t"] == "log":
            entry = {"ts_unix": self._wall(), "device_ts_ms": f["ts"], "level": f["lvl"], "msg": f["msg"], "transport": getattr(self._transport, "kind", "usb") if self._transport else "usb"}
            with self._lock:
                self.serial_logs.append(entry)
            self.hub.publish("serial_log", entry)
            return
        if f["t"] == "net_info":
            info = {"ip": f["ip"], "ssid": f["ssid"], "rssi": f["rssi"], "mac": f["mac"], "heap": f["heap"], "uptime_s": f["up_s"], "updated_at": self._wall(), **net_link_diagnostics(f)}
            with self._lock:
                if "link" in self.device_net_info:
                    info["link"] = self.device_net_info["link"]
                self.device_net_info = info
            self.hub.publish("net_info", info)
            if self.link is not None:
                self.link.record("net_info", info)
            return
        if f["t"] in ("ctl", "cfgx"):
            self._on_diag_frame(f)
            return
        if f["t"] == "link_diag":
            diag = link_diag_view(f)
            with self._lock:
                self.device_net_info = {**self.device_net_info, "link": diag}
            if self.link is not None:
                self.link.record("link_diag", diag)
            return
        if f["t"] == "wifi_net":
            with self._lock:
                if self._wifi_scan["state"] == "running" and len(self._wifi_scan["networks"]) < 64:
                    self._wifi_scan["networks"].append({"ssid": f["ssid"], "rssi": int(f["rssi"]), "channel": f["ch"], "security": f["auth"],
                                                        "frequency_mhz": 2484 if f["ch"] == 14 else 2407 + 5 * f["ch"], "band": "2.4 GHz"})
            return
        if f["t"] == "wifi_scan_end":
            with self._lock:
                if self._wifi_scan["state"] == "running":
                    self._wifi_scan.update({"state": "done" if f["ok"] == 1 else "failed", "why": f["why"], "finished_at": self._wall()})
            return
        if f["t"] == "ack":
            cid = f.get("id")
            if cid in self.commands or f.get("status") not in ("ACCEPTED", "COMPLETED"):
                self._append_log("INFO" if f.get("status") in ("ACCEPTED", "COMPLETED") else "WARN", f"ACK id={cid} {f.get('status')} {f.get('reason') or ''}".strip(), f.get("ts"))
            self._on_ack(f)
            return
        with self._lock:
            events = self.model.ingest(f, now, self._wall())
            m = self.model
            if f["t"] == "status":
                if m.identity == "mismatch":
                    m.conn, m.last_error = Conn.ERROR, f"device identity mismatch (expected {m.expected_device_id}, got {f.get('dev')})"
                    m.last_error_code, m.last_error_detail = "IDENTITY_MISMATCH", m.last_error
                else:
                    if m.conn in (Conn.CONNECTING, Conn.STALE):
                        m.conn = Conn.CONNECTED
                        m.last_error, m.last_error_code, m.last_error_detail = "", "", ""
                        self._stale_reported = False
            elif f["t"] == "fast" and m.conn == Conn.STALE and m.status is not None:
                m.conn = Conn.CONNECTED
                m.last_error, m.last_error_code, m.last_error_detail = "", "", ""
                self._stale_reported = False
            snap_mismatch = bool(m.identity == "mismatch")
        if snap_mismatch:
            self.hub.publish("connection_error", {"error": self.model.last_error})
            self._stop_evt.set()
            self._teardown("identity mismatch")
            return
        if "restart" in events:
            self._on_device_restart()
        if f["t"] == "wifi_state" and "duplicate" not in events:
            with self._lock:
                self.wifi_state = {"supported": f["wst"] == 1, "trial": f["trial"] == 1, "left_s": f["left"], "active_ssid": f["act"], "_at": now}
        if f["t"] in ("ota", "ota_info") and "duplicate" not in events:      # counted in the shared sequence like every frame, then handed to the Firmware Manager
            self._on_ota_frame(f, now)
        if f["t"] in ("caps", "capc", "capw") and "duplicate" not in events and self.capture_sink is not None:
            try:                                                                # raw capture frames are counted in the shared sequence like every frame; a consumer fault never reaches the reader
                self.capture_sink(f)
            except Exception:
                log.exception("capture consumer failed")
        if f["t"] == "fast":
            self._publish_telemetry(now)
        elif f["t"] in ("audio", "asp", "vib", "vsp", "edge", "edm"):
            self._publish_telemetry(now)
        elif f["t"] == "rfid":
            from torqva.safety.operating_policy import RFID_DEFAULT_TARGET_RPM
            target_rpm = f.get("sp") if "sp" in f else (RFID_DEFAULT_TARGET_RPM if f["act"] == "START" else (0.0 if f["act"] == "STOP" else None))
            ev_obj = {"event": f["ev"], "reader_health": f["rdr"], "authorized": bool(f["auth"]),
                      "tag_hash": f["tag"], "action": f["act"], "reason": f["rsn"], "target_rpm": target_rpm, "ts": f["ts"]}
            sp_note = f" target_rpm={target_rpm:.0f}" if target_rpm is not None and f["act"] == "START" else ""
            self._append_log("INFO", f"RFID {f['ev']} act={f['act']} rsn={f['rsn']} tag={f['tag']}{sp_note}", f["ts"])
            self.hub.publish("rfid_event", ev_obj)
            self._publish_telemetry(now, force=True)
            from torqva.telemetry.recording import recorder

            if recorder.is_active():
                recorder.record_event("RFID_LOCAL_ACTION", "INFO", f"{f['ev']} act={f['act']} rsn={f['rsn']} tag={f['tag']}{sp_note}")
        elif f["t"] == "status":
            prev = getattr(self, "_last_state_key", None)
            key = (f["state"], f["reason"], f["drive"], f["fm"], f["mode"], f.get("opm"))
            if key != prev:
                self._last_state_key = key
                self.hub.publish("device_state_changed", {"state": f["state"], "reason": f["reason"], "drive": f["drive"], "mode": f["mode"]})
        elif f["t"] == "slow":
            self.check_ds18b20(f)

    TELEMETRY_PUBLISH_INTERVAL_S = 0.15

    def _publish_telemetry(self, now: float, *, force: bool = False) -> None:
        if self.hub.client_count == 0:
            return
        if not force and (now - self._last_telemetry_pub) < self.TELEMETRY_PUBLISH_INTERVAL_S:
            return
        with self._lock:
            snap = self.model.snapshot(now)
        self._last_telemetry_pub = now
        self.hub.publish("telemetry", snap)

    def _protocol_error(self, code: str, now: Optional[float] = None) -> None:
        """Aggregate repeated protocol errors: one event per code per ERROR_EVENT_INTERVAL_S carrying the count since the last event (the counters keep the exact totals)."""
        now = self._clock() if now is None else now
        with self._lock:
            last, pending = self._err_state.get(code, (None, 0))
            pending += 1
            if last is None or now - last >= ERROR_EVENT_INTERVAL_S:
                self._err_state[code] = (now, 0)
                emit = pending
            else:
                self._err_state[code] = (last, pending)
                return
        self.hub.publish("protocol_error", {"code": code, "count": emit})

    def _flush_protocol_errors(self, now: float) -> None:
        out = []
        with self._lock:
            for code, (last, pending) in list(self._err_state.items()):
                if pending and last is not None and now - last >= ERROR_EVENT_INTERVAL_S:
                    self._err_state[code] = (now, 0)
                    out.append((code, pending))
        for code, n in out:
            self.hub.publish("protocol_error", {"code": code, "count": n})

    def _on_device_restart(self) -> None:
        with self._lock:
            for rec in self.commands.values():
                if rec.state in _OPEN:
                    rec.state, rec.reasons = CmdState.UNKNOWN_OUTCOME, ["device restarted"]            # a restart never resumes or replays a previous command
                    self.hub.publish("command_unknown_outcome", rec.public())
        self.hub.publish("device_restarted", {})
        self._ota_link(False, "device restarted")

    def _housekeeping(self, now: float) -> None:
        self._flush_protocol_errors(now)
        self._auth_tick(now)
        self._cfg_tick(now)
        self._heartbeat_tick(now)
        with self._lock:
            m = self.model
            if m.conn == Conn.CONNECTING and m.connecting_since is not None and not m.last_error_code and now - m.connecting_since > HANDSHAKE_TIMEOUT_S:
                invalid = m.counters["malformed"] > 0
                m.last_error_code = "HANDSHAKE_INVALID" if invalid else "HANDSHAKE_TIMEOUT"
                m.last_error = ERROR_HELP[m.last_error_code][0]
                m.last_error_detail = f"{m.counters['malformed']} invalid frame(s), {m.counters['unsupported_protocol']} unsupported-protocol status frame(s), none valid"
                log.warning("serial handshake not completed: %s", m.last_error_detail)
                self.hub.publish("connection_error", {"error": m.last_error, "code": m.last_error_code})
            fr = self.model.freshness(now)
            if self.model.conn == Conn.CONNECTED and not fr["fresh"] and self.model.last_fast_rx is not None and not self._stale_reported:
                self.model.conn = Conn.STALE
                self._stale_reported = True
                self.hub.publish("telemetry_stale", {"age_s": fr["age_s"]})
            for rec in self.commands.values():
                if rec.state == CmdState.SENT and rec.sent_at is not None and now - rec.sent_at > COMMAND_TIMEOUT_S:
                    rec.state, rec.reasons = CmdState.TIMED_OUT, ["no acknowledgement"]
                    self.hub.publish("command_timed_out", rec.public())

    # ---- acknowledgements (correlated by id; wrong identity ignored)
    def _on_ack(self, a: Dict[str, Any]) -> None:
        with self._lock:
            if a["id"] in self._hb_ids:
                if a.get("status") != "ACCEPTED":
                    log.warning("HEARTBEAT NON-ACCEPTED: %s", a)
                t0 = self._hb_sent.pop(a["id"], None)
                if t0 is not None:
                    self._rtt.append(self._clock() - t0)
                    self._hb_stats["acked"] += 1
                return                                              # acknowledgement of a periodic heartbeat, not a user command
            if self._on_renew_ack(a):
                self._sys_ids.pop(a["id"], None)
                return
            if a["id"] in self._sys_ids:                           # acknowledgement of an authenticated system frame (wifi stage / commit / scan)
                self._sys_ids[a["id"]] = {"status": a.get("status"), "reason": a.get("reason") or ""}
                if self._wifi_scan.get("request") == a["id"] and a.get("status") == "REJECTED":
                    self._wifi_scan.update({"state": "failed", "why": a.get("reason") or "REJECTED", "finished_at": self._wall()})
                return
            exp = self.model.expected_device_id
            if exp is not None and a.get("dev") != exp:
                self.model.counters["malformed"] += 1
                self.hub.publish("protocol_error", {"code": "ACK_DEVICE_MISMATCH"})
                return
            rec = self.commands.get(a["id"])
            if rec is None or rec.state in (CmdState.REJECTED, CmdState.REQUESTED, CmdState.AUTHORIZED):
                self.model.counters["malformed"] += 1
                self.hub.publish("protocol_error", {"code": "ACK_UNKNOWN_COMMAND"})
                return
            s = a["status"]
            if rec.state in (CmdState.EXECUTED, CmdState.FAILED):                                # duplicate/late ack never reopens a finished command
                return
            if rec.state in (CmdState.TIMED_OUT, CmdState.UNKNOWN_OUTCOME) and s == "ACCEPTED":
                rec.state = CmdState.ACKNOWLEDGED
                rec.reasons = []
                rec.ack_reason = a["reason"]
                self.hub.publish("command_acknowledged", rec.public())
                return
            rec.ack_reason = a["reason"]
            if s == "ACCEPTED":
                rec.state = CmdState.ACKNOWLEDGED
                name = "command_acknowledged"
            elif s == "COMPLETED":
                rec.state = CmdState.EXECUTED
                name = "command_executed"
            else:
                rec.state = CmdState.FAILED
                rec.reasons = [a["reason"] or s.lower()]
                if a.get("reason") == "OUT_OF_SEQUENCE":
                    self._next_seq = max(self._next_seq + 1000, (int(time.time() * 10) & 0x7FFFFFFF) + 1000)
                name = "command_rejected"
            with self._lock:
                self.model.record_host_command(rec.id, rec.action, rec.params, rec.requested_by, rec.state.value, a["reason"] or s, self._wall())
            self.hub.publish(name, rec.public())
            if self.store is not None:
                self.store.persist_command("PHYSICAL", str(rec.id), rec.public(), "MEASURED")

    # ---- control path

    def device_profile(self) -> str:
        """The firmware profile the connected device reports in ota_info ("" = production)."""
        return (self.ota_info or {}).get("prof", "") or ""

    @property
    def policy(self) -> PhysicalControlPolicy:
        c = self.operating_config
        cap = pwm_cap_for_mode(self.model.operating_mode())      # REGULAR 70, EXTENDED 100 (the firmware lifts its own limit in EXTENDED)
        if c is None:
            return PhysicalControlPolicy(
                physical_control_enabled=True,
                max_duty_pct=min(self._policy.max_duty_pct if self._policy.max_duty_pct is not None else cap, cap),
                max_rpm=min(self._policy.max_rpm, NOMINAL_RPM_MAX) if self._policy.max_rpm is not None else NOMINAL_RPM_MAX,
            )
        lim = getattr(c, "limits", None)
        return PhysicalControlPolicy(
            physical_control_enabled=True,
            max_duty_pct=(cap if cap > EFFECTIVE_PWM_LIMIT_PCT else min(float(lim["max_duty_pct"]), cap)) if lim else cap,
            max_rpm=min(float(lim["max_rpm"]), NOMINAL_RPM_MAX) if lim else NOMINAL_RPM_MAX,
        )

    @policy.setter
    def policy(self, v: PhysicalControlPolicy) -> None:
        self._policy = v

    # ---- authenticated session (mutual challenge-response; the key never leaves the key store)
    AUTH_TTL_MS = 600000                       # the firmware's maximum (SessionAuth max_ttl_ms); a longer ttl is refused with BAD_TTL
    AUTH_STEP_TIMEOUT_S = 5.0
    SESSION_RENEW_IDLE_AFTER_S = 120.0         # idle sessions older than this are renewed, so a run starting from idle has >= ~8 min of session left

    def _device_key(self) -> Optional[bytes]:
        dev = (self.model.status or {}).get("dev")
        return self.keystore.get(dev) if (self.keystore is not None and dev) else None

    def session_active(self) -> bool:
        a = self._auth
        return a.get("state") == "active" and self._clock() < a.get("expires", 0.0) and self.model.conn in (Conn.CONNECTED, Conn.STALE)

    RENEW_AT_FRACTION = 0.5                    # in-session renewal at 50 % of the ttl (rn firmware), running or idle
    RENEW_RETRY_S = 5.0

    def _renew_tick(self, now: float) -> None:
        """Extend the live session in place ("renew", firmware Device::handle_renew). Never ends the session, never touches the drive; the heartbeat keeps
        flowing under the same sid throughout. Called with self._lock held."""
        a = self._auth
        r = a.get("renew") or {}
        if r.get("pending") is not None and now - r.get("sent_at", now) < self.RENEW_RETRY_S:
            return
        if now - a.get("renewed_at", a.get("established", now)) < a.get("ttl_s", self.AUTH_TTL_MS / 1000.0) * self.RENEW_AT_FRACTION:
            return
        if r.get("pending") is None and r.get("failed_at") is not None and now - r["failed_at"] < self.RENEW_RETRY_S:
            return
        ttl = int(a.get("ttl_s", self.AUTH_TTL_MS / 1000.0) * 1000)
        seq = self._next_seq; self._next_seq = (self._next_seq + 1) & 0x7FFFFFFF or 1
        cid = self._next_id; self._next_id = (self._next_id + 1) & 0x7FFFFFFF or 1
        mac = hmac.new(a["sk"], f"renew|{cid}|{seq}|{a['sid']}|{ttl}".encode(), hashlib.sha256).hexdigest()[:32]
        a["renew"] = {"pending": cid, "sent_at": now, "ttl_s": ttl / 1000.0, "last_result": r.get("last_result"), "failed_at": r.get("failed_at")}
        self._sys_ids[cid] = None
        if not self._send_line({"t": "renew", "id": cid, "seq": seq, "sid": a["sid"], "ttl": ttl, "m": mac}):
            a["renew"].update({"pending": None, "last_result": "write failed", "failed_at": now})

    def _on_renew_ack(self, a: Dict[str, Any]) -> bool:
        """Called with self._lock held. True if the ack belonged to a pending renew."""
        au = self._auth
        r = au.get("renew") or {}
        if au.get("state") != "active" or r.get("pending") != a["id"]:
            return False
        now = self._clock()
        if a.get("status") == "ACCEPTED":
            au["expires"] = r["sent_at"] + r["ttl_s"] - 1.0         # measured from the send: never later than the device's own expiry
            au["renewed_at"] = now
            self.model.auth_verified_until = au["expires"]
            au["renew"] = {"pending": None, "last_result": "ACCEPTED", "failed_at": None, "renewed_at": now}
            self.hub.publish("session_renewed", {"sid": au["sid"], "expires_in_s": round(au["expires"] - now, 1)})
        else:
            au["renew"] = {"pending": None, "last_result": a.get("reason") or "REJECTED", "failed_at": now}
            self.hub.publish("session_renew_failed", {"reason": a.get("reason") or "REJECTED"})       # the session (and the drive) are untouched; retried later
        return True

    def session_expires_in_s(self) -> Optional[float]:
        a = self._auth
        if a.get("state") != "active":
            return None
        return round(max(0.0, a.get("expires", 0.0) - self._clock()), 1)

    def _auth_reset(self) -> None:
        self.model.auth_verified_dev, self.model.auth_verified_until = None, None
        self._auth = {"state": "none"}
        self._cfg = {}
        self._auth_next = 0.0

    def _auth_fail(self, why: str) -> None:
        self.model.auth_verified_dev, self.model.auth_verified_until = None, None
        self._auth = {"state": "failed", "error": why}
        self._auth_next = self._clock() + 5.0
        self.hub.publish("auth_failed", {"reason": why})

    def retry_authentication(self) -> "tuple[bool, str]":
        """Ask the session state machine to try again now instead of waiting for its back-off. Only while the drive is idle: a new hello ends the device's session and stops a running drive."""
        with self._lock:
            if self.model.conn != Conn.CONNECTED or self._transport is None:
                return False, "no connected link to authenticate over"
            if (self.model.status or {}).get("drive") != "IDLE":
                return False, "the drive is not idle; a new session would stop it, so authentication was not restarted"
            st = self._auth.get("state")
            if st == "active":
                return False, "the authenticated session is already active"
            if st in ("wait_challenge", "wait_ok"):
                return False, "authentication is already in progress"
            self._auth = {"state": "none"}
            self._auth_next = 0.0
        return True, "authentication restarted; the session is verified by the next status frames"

    def _send_line(self, obj: Dict[str, Any]) -> bool:
        try:
            with self._wlock:
                self._transport.write((json.dumps(obj, separators=(",", ":"), allow_nan=False) + "\n").encode())
            return True
        except (TransportError, AttributeError):
            return False

    def _auth_tick(self, now: float) -> None:
        """Starts (or renews, only while the drive is idle: a new hello ends the session and stops motion) the authenticated session. Never replays any command."""
        with self._lock:
            m = self.model
            key = self._device_key()
            a = self._auth
            if a.get("state") == "active" and a.get("restarts") != m.counters["restarts"]:
                self._auth_reset(); a = self._auth                       # the device rebooted: its session is gone
            if key is None or m.conn != Conn.CONNECTED or self._transport is None:
                return
            st = a.get("state")
            if st in ("wait_challenge", "wait_ok") and now - a["t0"] > self.AUTH_STEP_TIMEOUT_S:
                self._auth_fail("timed out waiting for the device"); return
            idle = (m.status or {}).get("drive") == "IDLE"
            # A new hello ends the device's session and stops a running drive (firmware auth.cpp end() + Device::begin_session), so renewal happens ONLY while idle.
            # Renewing early (once the session is SESSION_RENEW_IDLE_AFTER_S old) gives every run that starts from idle most of a full session TTL before expiry.
            due = st == "none" or (st == "failed" and now >= self._auth_next) or (
                st == "active" and not a.get("rn") and idle and (now > a["expires"] - 30.0 or now - a.get("established", now) > self.SESSION_RENEW_IDLE_AFTER_S))
            if st == "active" and a.get("rn") and not due:
                self._renew_tick(now)
                return
            if not due:
                return
            cn = secrets.token_hex(16)
            self._auth = {"state": "wait_challenge", "cn": cn, "t0": now, "dev": m.status["dev"], "restarts": m.counters["restarts"]}
        if not self._send_line({"t": "hello", "cn": cn}):
            with self._lock:
                self._auth_fail("write failed")

    # ---- runtime limits: the human-approved record is pushed over the authenticated session and confirmed by the device (status "cfg" = accepted version)
    CFG_RETRY_S = 3.0

    def device_cfg_version(self) -> int:
        return int((self.model.status or {}).get("cfg", 0))

    def limits_confirmed(self) -> bool:
        c = self.operating_config
        lim = getattr(c, "limits", None)
        return bool(lim and int(lim.get("version", 0)) > 0 and self.device_cfg_version() == int(lim["version"]))

    def _cfg_tick(self, now: float) -> None:
        c = self.operating_config
        lim = getattr(c, "limits", None)
        if c is None or lim is None or not self.session_active() or self.limits_confirmed():
            return
        lim = c.limits
        if not lim or not self._auth.get("sid") or not self._auth.get("sk"):
            return
        st = self._cfg
        if st.get("sent_ver") == lim["version"] and st.get("ack_ok") is True:
            return                                                  # accepted: wait for the status frame to report it (never re-send an accepted version)
        if st.get("sent_ver") == lim["version"] and now - st.get("sent_at", -1e9) < self.CFG_RETRY_S:
            return
        if st.get("sent_ver") == lim["version"] and st.get("ack_ok") is False and st.get("ack_reason") not in (None, "REPLAY"):
            return                                                  # the device refused this version for a stated reason: do not hammer it; a new approval makes a new version
        with self._lock:
            a = self._auth
            seq = self._next_seq
            self._next_seq += 1
            cid = self._next_id
            self._next_id += 1
            f = {k: float(lim[k]) for k in ("max_current_a", "min_voltage_v", "max_voltage_v", "max_temp_c", "max_rpm", "max_duty_pct")}
            canon = f"cfg|{lim['version']}|{cid}|{seq}|{a['sid']}|{f['max_current_a']:.3f}|{f['min_voltage_v']:.3f}|{f['max_voltage_v']:.3f}|{f['max_temp_c']:.3f}|{f['max_rpm']:.3f}|{f['max_duty_pct']:.3f}"
            mac = hmac.new(a["sk"], canon.encode(), hashlib.sha256).hexdigest()[:32]
            self._cfg = {"sent_ver": lim["version"], "sent_at": now, "ack_ok": None, "ack_reason": None}
        self._send_line({"t": "cfg", "ver": lim["version"], "id": cid, "seq": seq, "sid": a["sid"], "ci": f["max_current_a"], "vl": f["min_voltage_v"], "vh": f["max_voltage_v"], "ct": f["max_temp_c"],
                         "rp": f["max_rpm"], "dp": f["max_duty_pct"], "m": mac})

    # ---- dead-man heartbeat: while an authenticated session is active and the firmware has motor control compiled in, the host proves it is alive every HEARTBEAT_INTERVAL_S with an
    # authenticated HEARTBEAT command. The firmware stops the motor and latches HEARTBEAT_LOST if it goes quiet while driving, and refuses START without a recent one. It never starts anything.
    HEARTBEAT_INTERVAL_S = 0.5

    def _heartbeat_tick(self, now: float) -> None:
        with self._command_wire_lock:
            self._send_heartbeat(now)

    def _send_heartbeat(self, now: float) -> None:
        a, st = self._auth, self.model.status or {}
        session = a.get("state") == "active" and now < a.get("expires", 0.0)
        # Direct operator control removes application approval gates, not the authenticated firmware session. Keep sending while transport is active (CONNECTED or transient STALE).
        if not session or not st.get("ctl") or self.model.conn == Conn.DISCONNECTED or self._transport is None:
            return
        if now - self._hb_last < self.HEARTBEAT_INTERVAL_S:
            return
        with self._lock:
            seq = self._next_seq
            self._next_seq = (self._next_seq + 1) & 0x7FFFFFFF or 1
            cid = self._next_id
            self._next_id = (self._next_id + 1) & 0x7FFFFFFF or 1
            self._hb_last = now
            self._hb_ids.append(cid)
            self._hb_sent[cid] = self._clock()
            self._hb_stats["sent"] += 1
            if len(self._hb_sent) > 64:
                for k in sorted(self._hb_sent)[:len(self._hb_sent) - 64]:
                    self._hb_sent.pop(k, None)
            if a.get("sid") and a.get("sk"):
                canon = f"{cid}|HEARTBEAT|0.000|0.000|0.000|5000|{seq}|0|{a['sid']}"
                mac = hmac.new(a["sk"], canon.encode(), hashlib.sha256).hexdigest()[:32]
                payload = {"id": cid, "type": "HEARTBEAT", "p": 0, "p2": 0, "p3": 0, "ttl": 5000, "age": 0, "seq": seq, "k": "", "sid": a["sid"], "m": mac}
            else:
                return
        self._send_line(payload)

    def _on_cfg_ack(self, f: Dict[str, Any]) -> None:
        with self._lock:
            if f["ver"] != self._cfg.get("sent_ver"):
                self.model.counters["malformed"] += 1
                self._protocol_error("CFG_ACK_UNEXPECTED")
                return
            self._cfg.update({"ack_ok": f["ok"] == 1, "ack_reason": f["reason"]})
        self.hub.publish("limits_confirmed" if f["ok"] == 1 else "limits_rejected", {"version": f["ver"], "reason": f["reason"]})

    def _on_auth_frame(self, f: Dict[str, Any], now: float) -> None:
        with self._lock:
            a, key = self._auth, self._device_key()
            if key is None or a.get("state") not in ("wait_challenge", "wait_ok"):
                self.model.counters["malformed"] += 1
                self._protocol_error("AUTH_UNEXPECTED")
                return
            dev = a["dev"]
            if f["t"] == "auth_err":
                self._auth_fail(f"device refused: {f['reason']}"); return
            if f["t"] == "auth_ch" and a["state"] == "wait_challenge":
                want = hmac.new(key, f"dev|{a['cn']}|{f['dn']}|{dev}".encode(), hashlib.sha256).hexdigest()
                if not hmac.compare_digest(want, f["proof"]):
                    self._auth_fail("the device failed to prove it holds the key (wrong key or wrong device)"); return
                ttl = self.AUTH_TTL_MS
                proof = hmac.new(key, f"cli|{f['dn']}|{a['cn']}|{dev}|{ttl}".encode(), hashlib.sha256).hexdigest()
                a.update({"state": "wait_ok", "dn": f["dn"], "ttl": ttl, "t0": now})
                out = {"t": "auth", "proof": proof, "ttl": ttl}
            elif f["t"] == "auth_ok" and a["state"] == "wait_ok":
                sid = hmac.new(key, f"sid|{a['cn']}|{a['dn']}".encode(), hashlib.sha256).hexdigest()[:16]
                if f["sid"] != sid:
                    self._auth_fail("the session id the device returned does not match"); return
                sk = hmac.new(key, f"sk|{a['cn']}|{a['dn']}".encode(), hashlib.sha256).digest()
                self._auth = {"state": "active", "sid": sid, "sk": sk, "expires": now + a["ttl"] / 1000.0 - 1.0, "restarts": a["restarts"], "dev": dev, "established": now,
                              "rn": f.get("rn") == 1, "ttl_s": a["ttl"] / 1000.0, "renew": None}
                self._next_seq = max(self._next_seq, int(time.time() * 10) & 0x7FFFFFFF)
                self._hb_last = -1e9                                      # the new session's first heartbeat goes out on the next tick (START needs a recent one)
                # The device proved (auth_ch, HMAC over our nonce) that it holds the provisioned key for `dev`: that is a cryptographic identity verification.
                self.model.auth_verified_dev, self.model.auth_verified_until = dev, self._auth["expires"]
                self.hub.publish("session_established", {"sid": sid})
                if self.link is not None:
                    since = self.model.connecting_since
                    self.link.record("session_active", {"transport": getattr(self._transport, "kind", "usb"), "port": getattr(self._transport, "port", None),
                                                        "s_since_connect": round(now - since, 2) if since is not None else None})
                return
            else:
                self.model.counters["malformed"] += 1
                self._protocol_error("AUTH_UNEXPECTED")
                return
        self._send_line(out)

    def _record(self, action: str, params: Dict[str, Any], user: str, role: Role) -> CommandRecord:
        with self._lock:
            cid = self._next_id
            self._next_id = (self._next_id + 1) & UINT32 or 1
            now_wall = self._wall()
            rec = CommandRecord(cid, action, params, user, role.value, created=now_wall)
            self.commands[cid] = rec
            self.model.record_host_command(cid, action, params, user, rec.state.value, "", now_wall)
            while len(self.commands) > MAX_COMMANDS_KEPT:
                self.commands.popitem(last=False)
        self.hub.publish("command_submitted", rec.public())
        if self.store is not None:
            self.store.persist_command("PHYSICAL", str(rec.id), rec.public(), "MEASURED")
        return rec

    def _reject(self, rec: CommandRecord, reasons: List[str]) -> CommandRecord:
        rec.state, rec.reasons = CmdState.REJECTED, reasons
        with self._lock:
            self.model.record_host_command(rec.id, rec.action, rec.params, rec.requested_by, rec.state.value, "; ".join(reasons), self._wall())
        self.hub.publish("command_rejected", rec.public())
        if self.store is not None:
            self.store.persist_command("PHYSICAL", str(rec.id), rec.public(), "MEASURED")
        return rec

    def diagnostic_guard(self) -> tuple:
        with self._revision_lock:
            return self._manual_revision, self._transport, self._auth.get("sid")

    def _bump_manual_revision(self) -> None:
        with self._revision_lock:
            self._manual_revision += 1

    def _supersede_pending_motion(self, cancel_diagnostic_steps: bool = True) -> None:
        """An authorised STOP supersedes every motion command that arrived before it (epoch). An operator's STOP also cancels the future diagnostic steps (revision);
        a diagnostic step's own STOP does not cancel the diagnostic that issued it."""
        with self._revision_lock:
            if cancel_diagnostic_steps:
                self._manual_revision += 1
            self._stop_epoch += 1

    def request_command(self, action: str, params: Optional[Dict[str, Any]], user: str, role: Role, *, diagnostic_guard: Optional[tuple] = None) -> CommandRecord:
        """Serialize diagnostic steps with operator commands. A manual command cancels future steps.

        A STOP does not enter the manual lock: that lock is held by a command for as long as it waits for a session renewal (up to SESSION_RENEWAL_WAIT_S), and
        commands queue behind it, so a STOP taking the same line waited behind all of them (measured). The STOP instead supersedes them (control/manual.py) and
        goes straight to the single wire lock, so motion commands that arrived before it can never reach the wire after it."""
        if is_stop_action(action):
            return submit_manual_command(self, action, params, user, role, diagnostic_guard)
        with self._revision_lock:
            arrival_epoch = self._stop_epoch                       # taken on arrival, before any wait: a STOP issued after this point supersedes the command
        with self._manual_lock:
            return submit_manual_command(self, action, params, user, role, diagnostic_guard, arrival_epoch)

    def _write_command(self, rec: CommandRecord, ty: str, params: Dict[str, Any], transport: Optional[Transport]) -> CommandRecord:
        p1 = float(params.get("ramp_up", 0)) if ty == "SET_RAMP" else (1.0 if params.get("mode") == "EXTENDED" else 0.0) if ty == "SET_OPMODE" else float(params.get("window_s", 0) if ty == "RFID_ENROLL" else params.get("slot", 0) if ty == "RFID_REMOVE" else params.get("duty_pct" if ty in ("START", "SET_PWM") else "rpm", 0))
        p2 = round(float(params.get("ramp_down", 0)), 3) if ty == "SET_RAMP" else 0
        with self._lock:
            seq = self._next_seq
            self._next_seq = (self._next_seq + 1) & 0x7FFFFFFF or 1
        p1 = round(p1) if ty == "SET_SPEED" else round(p1, 3)         # values the firmware reproduces exactly when it rebuilds the MAC input (%.3f)
        msg = {"id": rec.id, "type": ty, "p": p1, "p2": p2, "p3": 0, "ttl": 5000, "age": 0, "seq": seq, "k": ""}
        if ty == "SET_OPMODE":                                         # p carries the mode too (0 REGULAR, 1 EXTENDED) so the MAC input stays numeric; "mode" is informational for the firmware
            msg["mode"] = "EXTENDED" if params.get("mode") == "EXTENDED" else "REGULAR"
        a = self._auth
        if a.get("state") == "active" and self._clock() < a["expires"] and a.get("sk"):       # authenticated session: bind the command to it with a MAC (the plaintext key is not used)
            sid = a["sid"]
            canon = f"{rec.id}|{ty}|{float(p1):.3f}|{float(p2):.3f}|{0.0:.3f}|5000|{seq}|0|{sid}"
            msg["sid"], msg["m"], msg["k"] = sid, hmac.new(a["sk"], canon.encode(), hashlib.sha256).hexdigest()[:32], ""
        line = (json.dumps(msg, separators=(",", ":"), allow_nan=False) + "\n").encode()
        try:
            with self._wlock:                                          # the one writer
                if transport is None or self._transport is not transport:
                    raise TransportError("DEVICE LINK CHANGED BEFORE SEND")
                # Register the send before a fast reply can reach the reader thread.
                rec.state, rec.sent_at = CmdState.SENT, self._clock()
                transport.write(line)
        except (TransportError, AttributeError) as e:
            rec.state, rec.reasons = CmdState.FAILED, [f"write failed: {e}"]
            self.hub.publish("command_rejected", rec.public())
            if self.store is not None:
                self.store.persist_command("PHYSICAL", str(rec.id), rec.public(), "MEASURED")
            return rec
        if rec.state == CmdState.SENT:
            self.hub.publish("command_sent", rec.public())
        if self.store is not None:
            self.store.persist_command("PHYSICAL", str(rec.id), rec.public(), "MEASURED")
        return rec

    # ---- over-the-air update coordination. The serial link carries only the authenticated request and the device's own status reports; the image itself is
    # downloaded by the device over HTTPS (firmware.py). Nothing here starts, stops or changes the motor.
    def _on_ota_frame(self, f: Dict[str, Any], now: float) -> None:
        with self._lock:
            if f["t"] == "ota_info":
                self.ota_info = {**f, "_at": now}
            else:
                self.ota_last = {**f, "_at": now}
        if not getattr(self, "direct_mode", False):
            self.hub.publish("ota_status" if f["t"] == "ota" else "ota_info", {k: v for k, v in f.items() if k != "t"})
        if self.ota_listener is not None:
            try:
                self.ota_listener(f)
            except Exception:                                          # noqa: BLE001 - a listener failure must never break the serial reader
                log.exception("ota listener failed")

    def _ota_link(self, connected: bool, reason: str) -> None:
        if self.ota_listener is not None:
            try:
                self.ota_listener({"t": "link", "connected": connected, "reason": reason})
            except Exception:                                          # noqa: BLE001
                log.exception("ota listener failed")

    def _append_log(self, level: str, msg: str, device_ts_ms: Optional[int] = None) -> None:
        entry = {
            "ts_unix": self._wall(),
            "device_ts_ms": device_ts_ms or 0,
            "level": level,
            "msg": msg[:256],
            "transport": getattr(self._transport, "kind", "usb") if self._transport else "none",
        }
        with self._lock:
            self.serial_logs.append(entry)
        self.hub.publish("serial_log", entry)

    def get_serial_logs(self, limit: int = 300, search: str = "", level: str = "") -> List[Dict[str, Any]]:
        with self._lock:
            rows = list(self.serial_logs)
        if level:
            lv = level.strip().upper()
            rows = [r for r in rows if r.get("level", "").upper() == lv]
        if search:
            q = search.strip().lower()
            rows = [r for r in rows if q in r.get("msg", "").lower() or q in r.get("level", "").lower()]
        return rows[-max(1, min(limit, 2000)):]

    def request_restart(self, user: str, role: Role) -> "tuple[bool, str]":
        if role != Role.ADMIN:
            return False, "ADMIN_REQUIRED"
        if not self.connected or self.model.conn not in (Conn.CONNECTED, Conn.STALE):
            return False, "device not connected"
        if (self.model.status or {}).get("drive") not in (None, "IDLE"):
            return False, "stop the motor before restarting the device"
        with self._lock:
            a = self._auth
            seq = self._next_seq
            self._next_seq += 1
            cid = self._next_id
            self._next_id = (self._next_id + 1) & UINT32 or 1
            sid, sk = a.get("sid", ""), a.get("sk")
            if not sid or not sk or not self.session_active():
                return False, "no authenticated session"
            mac = hmac.new(sk, f"sys|{cid}|{seq}|{sid}|restart".encode(), hashlib.sha256).hexdigest()[:32]
        self._append_log("WARN", f"Remote restart requested by {user}")
        if not self._send_line({"t": "sys", "cmd": "restart", "id": cid, "seq": seq, "sid": sid, "m": mac}):
            return False, "the serial/wireless link refused the write"
        return True, ""

    def request_ota_rollback_slot(self, user: str, role: Role) -> "tuple[bool, str]":
        if role != Role.ADMIN:
            return False, "ADMIN_REQUIRED"
        if not self.connected or self.model.conn not in (Conn.CONNECTED, Conn.STALE):
            return False, "device not connected"
        if (self.model.status or {}).get("drive") not in (None, "IDLE"):
            return False, "stop the motor before rolling back firmware"
        with self._lock:
            a = self._auth
            seq = self._next_seq
            self._next_seq += 1
            cid = self._next_id
            self._next_id = (self._next_id + 1) & UINT32 or 1
            sid, sk = a.get("sid", ""), a.get("sk")
            if not sid or not sk or not self.session_active():
                return False, "no authenticated session"
            mac = hmac.new(sk, f"sys|{cid}|{seq}|{sid}|ota_rollback".encode(), hashlib.sha256).hexdigest()[:32]
        self._append_log("WARN", f"OTA partition rollback requested by {user}")
        if not self._send_line({"t": "sys", "cmd": "ota_rollback", "id": cid, "seq": seq, "sid": sid, "m": mac}):
            return False, "the serial/wireless link refused the write"
        return True, ""

    def wifi_mac_gate(self) -> "tuple[int, str]":
        """Which Wi-Fi configuration MAC to use for the connected device: (2, "") authenticates the passphrase; (1, "") is the legacy format that does NOT (only when an
        administrator has allowed it with TORQVA_ALLOW_LEGACY_WIFI_MAC=1, and every use is logged); (0, reason) means a frame carrying a passphrase must not be sent."""
        info = self.ota_info
        if info is None:
            return 0, "the device has not yet reported its Wi-Fi configuration capability (wait for its next ota_info frame)"
        if int(info.get("wm", 0) or 0) >= 2:
            return 2, ""
        if os.environ.get("TORQVA_ALLOW_LEGACY_WIFI_MAC") == "1":
            return 1, ""
        return 0, ("WIFI_MAC_V2_UNSUPPORTED: the flashed firmware authenticates the Wi-Fi passphrase only with the legacy MAC, which does not cover it; "
                   "reflash the current firmware, or an administrator may set TORQVA_ALLOW_LEGACY_WIFI_MAC=1 to accept that weakness knowingly")

    def request_wifi_config(self, ssid: str, password: str, base_url: str, user: str, role: Role) -> "tuple[bool, str]":
        if role != Role.ADMIN:
            return False, "ADMIN_REQUIRED"
        if not ssid or len(ssid) > 32 or len(password) > 64 or len(base_url) > 128:
            return False, "invalid Wi-Fi parameters"
        if any(c in ssid + password + base_url for c in ('"', "\\", "\n", "\r")):
            return False, "invalid control characters in Wi-Fi configuration"
        if base_url and not base_url.startswith("https://"):
            return False, "backend base URL must use https://"
        if not self.connected or self.model.conn not in (Conn.CONNECTED, Conn.STALE):
            return False, "device not connected"
        ver, why = self.wifi_mac_gate()
        if not ver:
            return False, why
        with self._lock:
            a = self._auth
            seq = self._next_seq
            self._next_seq += 1
            cid = self._next_id
            self._next_id = (self._next_id + 1) & UINT32 or 1
            sid, sk = a.get("sid", ""), a.get("sk")
            if not sid or not sk or not self.session_active():
                return False, "no authenticated session"
            canon = wifi_canon_v2("wifi2", cid, seq, sid, ssid, password, base_url) if ver == 2 else f"wifi|{cid}|{seq}|{sid}|{ssid}|{base_url}"
            mac = hmac.new(sk, canon.encode(), hashlib.sha256).hexdigest()[:32]
        if ver == 1:
            self._append_log("WARN", f"Wi-Fi credentials sent by {user} with the LEGACY MAC that does not authenticate the passphrase (TORQVA_ALLOW_LEGACY_WIFI_MAC=1)")
        self._append_log("INFO", f"Wi-Fi credentials update sent by {user} (SSID={ssid})")
        frame: Dict[str, Any] = {"t": "wifi_cfg", "id": cid, "seq": seq, "sid": sid, "ssid": ssid, "pass": password, "base": base_url, "m": mac}
        if ver == 2:
            frame["v"] = 2
        if not self._send_line(frame):
            return False, "the device link refused the write"
        return True, ""

    # ---- authenticated Wi-Fi system frames: staged network change, commit and scan (firmware lib/torqva_core/shared/device.cpp handle_wifi_frame)
    def _auth_frame(self, t: str, canon: Callable[[int, int, str], str], extra: Dict[str, Any], user: str, role: Role,
                    before_send: Optional[Callable[[int], None]] = None) -> "tuple[bool, str, Optional[int]]":
        """Sends one HMAC-authenticated frame over the live session. Returns (sent, reason, id). The password inside `extra` is never logged."""
        if role != Role.ADMIN:
            return False, "ADMIN_REQUIRED", None
        if not self.connected or self.model.conn not in (Conn.CONNECTED, Conn.STALE):
            return False, "device not connected", None
        with self._lock:
            a = self._auth
            seq = self._next_seq
            self._next_seq += 1
            cid = self._next_id
            self._next_id = (self._next_id + 1) & UINT32 or 1
            sid, sk = a.get("sid", ""), a.get("sk")
            if not sid or not sk or not self.session_active():
                return False, "no authenticated session", None
            mac = hmac.new(sk, canon(cid, seq, sid).encode(), hashlib.sha256).hexdigest()[:32]
            self._sys_ids[cid] = None
            while len(self._sys_ids) > 64:
                self._sys_ids.pop(next(iter(self._sys_ids)))
            if before_send is not None:
                before_send(cid)
        if not self._send_line({"t": t, "id": cid, "seq": seq, "sid": sid, **extra, "m": mac}):
            with self._lock:
                self._sys_ids.pop(cid, None)
            return False, "the device link refused the write", None
        return True, "", cid

    def sys_ack(self, cid: Optional[int]) -> Optional[Dict[str, Any]]:
        with self._lock:
            return None if cid is None else self._sys_ids.get(cid)

    def request_wifi_stage(self, ssid: str, password: str, base_url: str, trial_s: int, user: str, role: Role) -> "tuple[bool, str, Optional[int]]":
        """Try a NEW network without overwriting the working one. The device drops this link and returns over the new network; it restores the old one on its own unless
        a wifi_commit arrives (over the new network) before the trial ends."""
        if not ssid or len(ssid.encode()) > 32 or not (8 <= len(password.encode()) <= 63) or len(base_url) > 128 or not (trial_s == 0 or 30 <= trial_s <= 600):
            return False, "invalid Wi-Fi parameters", None
        if any(ord(c) < 32 or c in (chr(34), chr(92)) for c in ssid + base_url) or any(ord(c) < 32 for c in password):
            return False, "invalid control characters in Wi-Fi configuration", None
        if base_url and not base_url.startswith("https://"):
            return False, "backend base URL must use https://", None
        ver, gate = self.wifi_mac_gate()
        if not ver:
            return False, gate, None
        if ver == 1:
            canon = lambda c, q, sid: f"wstage|{c}|{q}|{sid}|{ssid}|{base_url}|{trial_s}"
            extra: Dict[str, Any] = {"ssid": ssid, "pass": password, "base": base_url, "tr": trial_s}
            self._append_log("WARN", f"Wi-Fi trial credentials sent by {user} with the LEGACY MAC that does not authenticate the passphrase (TORQVA_ALLOW_LEGACY_WIFI_MAC=1)")
        else:
            canon = lambda c, q, sid: wifi_canon_v2("wstage2", c, q, sid, ssid, password, base_url, trial_s)
            extra = {"v": 2, "ssid": ssid, "pass": password, "base": base_url, "tr": trial_s}
        ok, why, cid = self._auth_frame("wifi_stage", canon, extra, user, role)
        if ok:
            self._append_log("INFO", f"Wi-Fi trial requested by {user} (SSID={ssid})")
        return ok, why, cid

    def request_wifi_commit(self, user: str, role: Role) -> "tuple[bool, str, Optional[int]]":
        ok, why, cid = self._auth_frame("wifi_commit", lambda c, q, sid: f"wcommit|{c}|{q}|{sid}", {}, user, role)
        if ok:
            self._append_log("INFO", f"Wi-Fi commit requested by {user}")
        return ok, why, cid

    def request_wifi_scan(self, user: str, role: Role) -> "tuple[bool, str, Optional[int]]":
        def arm(cid: int) -> None:
            self._wifi_scan = {"state": "running", "networks": [], "request": cid, "why": "", "started_at": self._wall(), "finished_at": None}
        ok, why, cid = self._auth_frame("wifi_scan", lambda c, q, sid: f"wscan|{c}|{q}|{sid}", {}, user, role, before_send=arm)
        return ok, why, cid

    # ---- bounded raw acoustic capture control (firmware lib/torqva_core/shared/device.cpp handle_capture_frame). Authenticated like every system frame; needs NO motor state.
    def request_capture_start(self, capture_id: str, windows: int, every: int, user: str, role: Role) -> "tuple[bool, str, Optional[int]]":
        if not re.fullmatch(r"[A-Za-z0-9]{1,12}", capture_id or "") or not (1 <= windows <= 120) or not (2 <= every <= 20):
            return False, "invalid capture parameters", None
        ok, why, cid = self._auth_frame("cap_start", lambda c, q, sid: f"capstart|{c}|{q}|{sid}|{windows}|{every}|{capture_id}",
                                        {"cid": capture_id, "n": windows, "ev": every}, user, role)
        if ok:
            self._append_log("INFO", f"Raw acoustic capture {capture_id} requested by {user}: {windows} windows, one in {every}")
        return ok, why, cid

    def request_capture_stop(self, user: str, role: Role) -> "tuple[bool, str, Optional[int]]":
        ok, why, cid = self._auth_frame("cap_stop", lambda c, q, sid: f"capstop|{c}|{q}|{sid}", {}, user, role)
        if ok:
            self._append_log("INFO", f"Raw acoustic capture cancel requested by {user}")
        return ok, why, cid

    def wifi_scan_result(self) -> Dict[str, Any]:
        with self._lock:
            sc = self._wifi_scan
            return {"state": sc["state"], "why": sc["why"], "networks": [dict(n) for n in sc["networks"]], "started_at": sc["started_at"], "finished_at": sc["finished_at"]}

    def console_seen(self, transport_kind: str, since_wall: float) -> bool:
        """Has the device's own log console produced a line over `transport_kind` since `since_wall`?"""
        with self._lock:
            return any(e.get("transport") == transport_kind and e.get("ts_unix", 0) >= since_wall for e in self.serial_logs)

    def request_ota(self, rel: str, ver: str, tok: str, rollback: bool = False) -> "tuple[bool, str]":
        """Sends the update request to the connected device. Returns (sent, reason)."""
        if not re.fullmatch(r"[0-9a-f]{12}", rel or "") or not re.fullmatch(r"[0-9a-f]{32}", tok or "") or not re.fullmatch(r"\d+\.\d+\.\d+(-[A-Za-z0-9.]+)?", ver or ""):
            return False, "invalid request"
        with self._lock:
            if self._transport is None or self.model.conn not in (Conn.CONNECTED, Conn.STALE):
                return False, "device not connected"
            a = self._auth
            seq = self._next_seq
            self._next_seq += 1
            cid = self._next_id
            self._next_id = (self._next_id + 1) & UINT32 or 1
            sid = a.get("sid", "dev-session")
            sk = a.get("sk")
            canon = f"ota|{cid}|{seq}|{sid}|{rel}|{ver}|{tok}" + ("|rb" if rollback else "")
            mac = hmac.new(sk, canon.encode(), hashlib.sha256).hexdigest()[:32] if sk else ""
        payload: Dict[str, Any] = {"t": "ota", "id": cid, "rel": rel, "ver": ver, "tok": tok, "seq": seq, "sid": sid, "m": mac}
        if rollback:
            payload["rb"] = 1
        if not self._send_line(payload):
            return False, "the serial link refused the write"
        return True, ""

    def recording_config_snapshot(self) -> Dict[str, Any]:
        """The build/config identity a drive command is recorded with. Cheap (no analysis, no diagnostics) because it runs on the command path."""
        with self._lock:
            cfgx = getattr(self, "device_cfgx", None)
            build: Dict[str, Any] = {}
            if isinstance(cfgx, dict):
                v_info = self.model.values.get("voltage") or {}
                v_val = v_info.get("value") if v_info.get("valid") else None
                is_20v = cfgx.get("vprof") == 20 or (isinstance(v_val, (int, float)) and float(v_val) >= 16.5)
                build = {**cfgx, "supply_profile": "20V" if is_20v else "12V"}
            confirmed, dev_ver = self.limits_confirmed(), self.device_cfg_version()
            c = self.operating_config
            lim = getattr(c, "limits", None) if c is not None else None
            runtime = {"limits": ({k: lim.get(k) for k in ("max_current_a", "min_voltage_v", "max_voltage_v", "max_temp_c", "max_rpm", "max_duty_pct")} if lim else None),
                       "approved_version": lim.get("version") if lim else None, "device_version": dev_ver, "confirmed": confirmed}
        return {"device_build": build, "runtime_config": runtime,
                "supply_profile": build.get("supply_profile"),
                "calibration_id": f"{build.get('src')}:cfg{dev_ver}" if build.get("src") and confirmed else None}

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            c = self.operating_config
            lim_duty = (c.limits.get("max_duty_pct") if (c is not None and getattr(c, "limits", None)) else None)
            cfgx = getattr(self, "device_cfgx", None)
            if isinstance(cfgx, dict) and isinstance(cfgx.get("max_duty"), (int, float)) and self.limits_confirmed():
                self.model.approved_max_duty_pct = float(cfgx["max_duty"])
            elif isinstance(lim_duty, (int, float)):
                self.model.approved_max_duty_pct = float(lim_duty)
            else:
                self.model.approved_max_duty_pct = float(self.policy.max_duty_pct)
            if self.model.operating_mode() == "EXTENDED":
                self.model.approved_max_duty_pct = float(pwm_cap_for_mode("EXTENDED"))    # firmware lifts lim.max_duty_pct to 100 in EXTENDED
            else:
                self.model.approved_max_duty_pct = min(self.model.approved_max_duty_pct, float(EFFECTIVE_PWM_LIMIT_PCT))
            s = self.model.snapshot(self._clock())
            # safety_state / trip_reason / fault_mask / device_status come from the device's own status frame (DeviceModel.snapshot -> device_status.py).
            # direct_mode is not part of wire protocol v1.  Keep the host's
            # command policy separate instead of relabelling every HW image.
            s["direct_mode"] = None
            s["direct_mode_source"] = "not_reported_by_protocol"
            s["host_direct_control_enabled"] = bool(self.direct_mode)
            default_lim = {"max_current_a": 3.2, "min_voltage_v": 0.0, "max_voltage_v": 26.0, "max_temp_c": 125.0, "max_rpm": NOMINAL_RPM_MAX, "max_duty_pct": EFFECTIVE_PWM_LIMIT_PCT}
            if isinstance(cfgx, dict):
                v_info = (s.get("values") or {}).get("voltage") or {}
                v_val = v_info.get("value") if v_info.get("valid") else None
                is_20v = cfgx.get("vprof") == 20 or (isinstance(v_val, (int, float)) and float(v_val) >= 16.5)
                s["device_build"] = {**cfgx, "supply_profile": "20V" if is_20v else "12V"}
            else:
                s["device_build"] = None           # image identity + effective controller/limits as the DEVICE reports them (cfgx frame)
            s["config"] = {"limits": ({k: c.limits.get(k) for k in ("max_current_a", "min_voltage_v", "max_voltage_v", "max_temp_c", "max_rpm", "max_duty_pct")} if c is not None and getattr(c, "limits", None) else default_lim),
                           "approved_version": c.limits.get("version") if c is not None and getattr(c, "limits", None) else 1, "device_version": self.device_cfg_version(), "confirmed": self.limits_confirmed(),
                           "last_push": {k: self._cfg.get(k) for k in ("sent_ver", "ack_ok", "ack_reason")} if self._cfg else None}
            s["analysis"] = analysis_status(s)
            prov = getattr(self, "analysis_provider", None)               # the specialist engines' own layer summary (set by the service); never blocks, cached once a second
            if prov is not None and s.get("handshake") and s.get("origin") == "physical_device" and s.get("telemetry_fresh"):
                try:
                    live = prov()
                except Exception:                                         # noqa: BLE001
                    live = None
                if live:
                    s["analysis"] = live
            s["physical_diagnostics"] = compute_physical_diagnostics(s, self.model) if s.get("handshake") and s.get("origin") == "physical_device" and s.get("telemetry_fresh") else None
            s["ds18b20_warning"] = self.ds18b20_warning
            s["ds18b20_mapping"] = self.operating_config.ds18b20_mapping if self.operating_config else {}
            s["device_profile"] = self.device_profile()
            s["ota"] = None if self.ota_info is None else {**{k: v for k, v in self.ota_info.items() if not k.startswith("_")}, "age_s": round(self._clock() - self.ota_info["_at"], 1)}
            s["autoconnect"] = self.autoconnect.status() if self.autoconnect is not None else {"configured": False, "note": "no device port is configured (set TORQVA_DEVICE_PORT); connect from the Device page"}
            s["session"] = {"state": self._auth.get("state", "none"), "active": self.session_active(), "error": self._auth.get("error"),
                            "key_provisioned": self._device_key() is not None, "sid": self._auth.get("sid") if self.session_active() else None,
                            "expires_in_s": self.session_expires_in_s() if self.session_active() else None,
                            "rn": bool(self._auth.get("rn")),
                            "renewal": ("in-session renew at 50% of the ttl, running or idle (never stops the drive)" if self._auth.get("rn")
                                        else "only while the drive is IDLE (this firmware stops a running drive on a new hello)"),
                            "last_renew": (self._auth.get("renew") or {}).get("last_result")}
            tr = self._transport
            # The transport the device is reached over RIGHT NOW (None = no link). "wifi" = the device's own WebSocket over TLS (device_link.py).
            s["transport"] = None if tr is None else {"kind": getattr(tr, "kind", "usb"), "remote": getattr(tr, "remote", None), "port": getattr(tr, "port", None), "since": getattr(tr, "since", None)}
            s["wifi_link"] = self.link.status() if getattr(self, "link", None) is not None else None
            rt = sorted(self._rtt)
            s["link_quality"] = {"heartbeat_rtt_ms": None if not rt else {"median": round(rt[len(rt) // 2] * 1000.0, 1), "p95": round(rt[min(len(rt) - 1, int(len(rt) * 0.95))] * 1000.0, 1),
                                                                            "max": round(rt[-1] * 1000.0, 1), "samples": len(rt)},
                                 "heartbeats_sent": self._hb_stats["sent"], "heartbeats_acked": self._hb_stats["acked"]}
            s["net_info"] = dict(self.device_net_info) if self.device_net_info else None
            ws = self.wifi_state
            s["wifi_state"] = None if ws is None else {**{k: v for k, v in ws.items() if not k.startswith("_")}, "age_s": round(self._clock() - ws["_at"], 1)}
            s["physical_control_enabled"] = True
            rpm_info = (s.get("values") or {}).get("rpm") or {}
            rpm_val = rpm_info.get("value") if (rpm_info.get("valid") and not rpm_info.get("stale")) else None
            op_mode = self.model.operating_mode()
            ml = mode_limits(op_mode)
            s["operating_mode"] = op_mode
            s["operating_mode_reported"] = self.model.operating_mode_reported()
            s["control_limits"] = {
                **ml,
                "max_duty_pct": min(self.policy.max_duty_pct, ml["effective_pwm_limit_pct"]) if self.policy.max_duty_pct is not None else ml["effective_pwm_limit_pct"],
                "max_rpm": self.policy.max_rpm,
                "nominal_max_rpm": HARDWARE_INVENTORY_V12["operating_range"]["nominal_max_rpm"],
                "regular_max_rpm": REGULAR_RPM_MAX,
                "extended_max_rpm": EXTENDED_RPM_MAX,
                "effective_pwm_limit_pct": ml["effective_pwm_limit_pct"],
                "regular_pwm_limit_pct": EFFECTIVE_PWM_LIMIT_PCT,
                "extended_pwm_candidate_pct": [EXTENDED_PWM_CANDIDATE_MIN_PCT, EXTENDED_PWM_CANDIDATE_MAX_PCT],
                "extended_pwm_qualified": bool(HARDWARE_INVENTORY_V12["operating_range"].get("extended_pwm_qualified", False)),
                "rpm_zone": classify_rpm_zone(rpm_val),
                "direction": "forward only (the firmware never drives LPWM)",
            }
            s["hardware_inventory"] = {**HARDWARE_INVENTORY_V12, "operating_range": {**HARDWARE_INVENTORY_V12["operating_range"], **ml}}
            s["operating_range"] = {
                **HARDWARE_INVENTORY_V12["operating_range"],
                **ml,
                "active_max_duty_pct": min(self.policy.max_duty_pct, ml["effective_pwm_limit_pct"]) if self.policy.max_duty_pct is not None else ml["effective_pwm_limit_pct"],
                "active_max_rpm": min(self.policy.max_rpm, ml["mode_max_rpm"]) if self.policy.max_rpm is not None else ml["mode_max_rpm"],
                "rpm_zone": classify_rpm_zone(rpm_val),
            }
            tr_kind = getattr(tr, "kind", "usb") if tr is not None else "usb"
            if tr_kind == "wifi":
                s["transport_label"] = "Wi-Fi (Direct)"
                s["usb_trust_boundary"] = "Wi-Fi device link active."
            else:
                s["transport_label"] = "USB (Direct)"
                s["usb_trust_boundary"] = "Direct USB device connection active."
            from torqva.device.readiness import compute as _readiness
            s["readiness"] = _readiness(s)
            return s

    def command_list(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [c.public() for c in reversed(self.commands.values())]
