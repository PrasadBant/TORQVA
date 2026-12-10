"""Keeps the HTTPS gateway findable when this computer's address changes.

The board dials the address saved in its own NVS. When the laptop gets a new DHCP address on the hotspot, two things must follow it, automatically:

1. The gateway certificate must name the new address (same CA, same key: ``pki.add_gateway_host``). The running gateway (``--follow-cert``) re-reads the certificate every
   2 s and starts serving the address, so nothing is restarted and the board keeps trusting the same CA.
2. The board must be able to learn the new address. This module answers mDNS queries for ``torqva-gw.local`` with the address the shared resolver
   (``lan_address.LanAddress``, the one the launcher and the Firmware Manager use) currently reports. The firmware asks for that name only after repeated failed link attempts
   while its Wi-Fi is up, accepts only an address on its own subnet, and uses it for an ordinary link: TLS verified against the provisioned CA (the certificate must name
   the address) and the device authentication handshake. The mDNS answer is therefore only a hint; a wrong or forged answer cannot be trusted by the board, it can only fail.

Nothing here touches the motor, a command, a limit or the serial port. The responder uses UDP 5353 on this computer's own IPv4 addresses only.
"""
from __future__ import annotations

import ipaddress
import logging
import socket
import struct
import threading
import time
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Tuple

log = logging.getLogger("torqva.gateway_beacon")

HOSTNAME = "torqva-gw.local"
MDNS_GROUP, MDNS_PORT = "224.0.0.251", 5353
TTL_S = 30                                  # a short lifetime: a stale answer is gone before a new lease is likely to be reused
TYPE_A, TYPE_ANY, CLASS_IN = 1, 255, 1


def _name_bytes(name: str) -> bytes:
    return b"".join(bytes([len(p)]) + p.encode("ascii") for p in name.strip(".").split(".")) + b"\0"


def _read_name(data: bytes, off: int, depth: int = 0) -> Tuple[str, int]:
    """(lowercase name, offset after it in the original position). Handles compression pointers; refuses loops and truncated data."""
    labels: List[str] = []
    end = -1
    while True:
        if off >= len(data) or depth > 8:
            raise ValueError("bad name")
        n = data[off]
        if n == 0:
            off += 1
            break
        if n & 0xC0 == 0xC0:
            if off + 1 >= len(data):
                raise ValueError("bad pointer")
            ptr = ((n & 0x3F) << 8) | data[off + 1]
            if end < 0:
                end = off + 2
            sub, _ = _read_name(data, ptr, depth + 1)
            labels.append(sub)
            off = len(data) + 1                                          # a pointer ends the name
            break
        if n & 0xC0 or off + 1 + n > len(data):
            raise ValueError("bad label")
        labels.append(data[off + 1:off + 1 + n].decode("ascii", "replace").lower())
        off += 1 + n
    return ".".join(l for l in labels if l), (end if end >= 0 else off)


def parse_questions(data: bytes) -> List[Tuple[str, int, int, bool]]:
    """The questions of an mDNS query packet: (name, type, class, unicast-response bit). [] for a response, a malformed packet or anything else."""
    try:
        if len(data) < 12:
            return []
        _id, flags, qd, _an, _ns, _ar = struct.unpack(">HHHHHH", data[:12])
        if flags & 0x8000 or qd == 0 or qd > 16:                         # a response, or nothing asked
            return []
        off, out = 12, []
        for _ in range(qd):
            name, off = _read_name(data, off)
            if off + 4 > len(data):
                return []
            qtype, qclass = struct.unpack(">HH", data[off:off + 4])
            off += 4
            out.append((name, qtype, qclass & 0x7FFF, bool(qclass & 0x8000)))
        return out
    except (ValueError, struct.error):
        return []


def build_answer(name: str, ip: str, query_id: int = 0, ttl: int = TTL_S) -> bytes:
    """An authoritative mDNS response carrying one A record (cache-flush bit set)."""
    rdata = socket.inet_aton(str(ipaddress.IPv4Address(ip)))
    return (struct.pack(">HHHHHH", query_id, 0x8400, 0, 1, 0, 0) + _name_bytes(name)
            + struct.pack(">HHIH", TYPE_A, CLASS_IN | 0x8000, ttl, 4) + rdata)


def answer_for(packet: bytes, ip: Optional[str], hostname: str = HOSTNAME) -> Optional[bytes]:
    """The response to ``packet`` when it asks for this gateway's name (A or ANY) and an address is known; otherwise None."""
    if not ip:
        return None
    for name, qtype, qclass, _unicast in parse_questions(packet):
        if name == hostname and qclass == CLASS_IN and qtype in (TYPE_A, TYPE_ANY):
            qid = struct.unpack(">H", packet[:2])[0]
            return build_answer(hostname, ip, query_id=qid)
    return None


def local_ipv4_addresses() -> List[str]:
    """This computer's own unicast IPv4 addresses (no loopback, no link-local)."""
    out: List[str] = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            a = ipaddress.IPv4Address(ip)
            if not (a.is_loopback or a.is_link_local or a.is_unspecified) and ip not in out:
                out.append(ip)
    except OSError:
        pass
    return out


class GatewayBeacon:
    """``step()`` is one pass of the keeper (testable without threads); ``start()`` runs it every ``interval`` seconds together with the mDNS responder."""

    def __init__(self, resolve_ip: Callable[[], str], secrets_dir: Path, *, add_host: Optional[Callable[[Path, str], List[str]]] = None,
                 covers: Optional[Callable[[Path, str], bool]] = None, interfaces: Callable[[], Iterable[str]] = local_ipv4_addresses,
                 interval: float = 10.0, hostname: str = HOSTNAME):
        from torqva.device import pki
        self._resolve, self.secrets_dir = resolve_ip, Path(secrets_dir)
        self._add = add_host or pki.add_gateway_host
        self._covers = covers or pki.gateway_cert_covers
        self._interfaces, self.interval, self.hostname = interfaces, interval, hostname
        self.address = ""
        self.changed_at = 0.0
        self.cert_updates: List[str] = []
        self.last_error = ""
        self._stop = threading.Event()
        self._threads: List[threading.Thread] = []
        self._sock: Optional[socket.socket] = None
        self._joined: set = set()
        self._mu = threading.Lock()

    # -- the keeper
    def step(self) -> Dict[str, object]:
        """Follow the resolver: when the address changed, make the certificate name it (same CA and key). Never raises."""
        try:
            ip = self._resolve() or ""
        except Exception as exc:                                                 # noqa: BLE001 - the resolver shells out; a failure keeps the last answer
            self.last_error = f"address resolution failed: {type(exc).__name__}"
            return self.status()
        if ip and ip != self.address:
            try:
                if not self._covers(self.secrets_dir, ip):
                    self._add(self.secrets_dir, ip)
                    self.cert_updates.append(ip)
                    log.info("gateway certificate now also names %s (same CA and key)", ip)
                self.last_error = ""
            except (OSError, ValueError) as exc:                                 # the CA or the key is missing: the address is still announced, the board's TLS will refuse it
                self.last_error = f"certificate not updated for {ip}: {type(exc).__name__}"
                log.warning("%s", self.last_error)
            with self._mu:
                self.address, self.changed_at = ip, time.time()
        return self.status()

    def status(self) -> Dict[str, object]:
        return {"hostname": self.hostname, "address": self.address, "changed_at": self.changed_at, "cert_updates": list(self.cert_updates),
                "responder": self._sock is not None, "error": self.last_error}

    # -- the responder
    def _open(self) -> None:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("", MDNS_PORT))
        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
        s.settimeout(1.0)
        self._sock = s

    def _join(self) -> None:
        """Join the mDNS group on every local address (new leases and new adapters are picked up as they appear)."""
        assert self._sock is not None
        for ip in self._interfaces():
            if ip in self._joined:
                continue
            try:
                self._sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, socket.inet_aton(MDNS_GROUP) + socket.inet_aton(ip))
                self._joined.add(ip)
            except OSError:
                pass

    def handle(self, packet: bytes, source: Tuple[str, int]) -> Optional[Tuple[bytes, Tuple[str, int]]]:
        """(response, destination) for a query, else None. A query from another port (a one-shot resolver) is answered by unicast; others to the group."""
        reply = answer_for(packet, self.address, self.hostname)
        if reply is None:
            return None
        return reply, (source if source[1] != MDNS_PORT else (MDNS_GROUP, MDNS_PORT))

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                self._join()
                data, src = self._sock.recvfrom(1500)                             # type: ignore[union-attr]
            except socket.timeout:
                continue
            except OSError:
                if self._stop.is_set():
                    return
                time.sleep(1.0)
                continue
            out = self.handle(data, src)
            if out is not None:
                try:
                    self._sock.sendto(out[0], out[1])                              # type: ignore[union-attr]
                except OSError:
                    pass

    def _keep(self) -> None:
        while not self._stop.is_set():
            self.step()
            self._stop.wait(self.interval)

    def start(self) -> "GatewayBeacon":
        try:
            self._open()
            t = threading.Thread(target=self._serve, name="torqva-gateway-mdns", daemon=True)
            t.start()
            self._threads.append(t)
        except OSError as exc:                                                    # port 5353 held exclusively by another program: the keeper still works
            self._sock = None
            self.last_error = f"mDNS responder not started: {type(exc).__name__}"
            log.warning("%s", self.last_error)
        k = threading.Thread(target=self._keep, name="torqva-gateway-keeper", daemon=True)
        k.start()
        self._threads.append(k)
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        for t in self._threads:
            t.join(timeout=3.0)
