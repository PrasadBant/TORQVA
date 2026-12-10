"""Which address of this computer the board dials, and which Wi-Fi adapter carries it.

One resolver, used by the launcher (``scripts/development/dev.mjs`` calls ``python -m torqva.device.lan_address resolve``) and by the backend (the provisioning
status and the coordinated network switch), so the HTTPS gateway and the backend's default URL can never name different addresses.

Order of precedence, first match wins:
1. ``TORQVA_LAN_HOST``   an explicit IPv4 address chosen by the operator for this run;
2. the selected adapter  its CURRENT IPv4 address (looked up each time, never stored: a DHCP renewal or a re-plugged dongle is followed). The adapter is
                         ``TORQVA_LAN_ADAPTER`` or the name saved in ``lan_adapter.json`` beside the gateway certificate (``set`` below);
3. the default route     the address Windows would use to reach the internet (the previous behaviour).

A selected adapter that is missing, down or without an address is never silent: the resolution falls back to the default route and says why in ``note``, which the
provisioning status shows and the launcher prints, because that address is the one a provisioning write would hand to the board.

A coordinated network switch that was committed pins the address it ended on (``WifiProvisioner.pin_lan_ip``); that pin still comes first, in the provisioner.
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
import sys
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional

PREFERENCE_FILE = "lan_adapter.json"
MAX_NAME = 64


@dataclass(frozen=True)
class Resolution:
    ip: str                    # "" when nothing could be determined
    source: str                # "TORQVA_LAN_HOST", "adapter" or "default-route"
    adapter: str = ""          # the selected adapter's name ("" when none is selected)
    note: str = ""             # why a selected adapter or an explicit address was not used

    def public(self) -> Dict[str, Any]:
        return asdict(self)


def clean_name(name: Any) -> str:
    """A usable adapter alias, or ''. Windows aliases are short printable text (for example 'Wi-Fi 3')."""
    if not isinstance(name, str):
        return ""
    name = name.strip()
    return name if 0 < len(name) <= MAX_NAME and name.isprintable() else ""


def preference_path(secrets_dir: Path, env: Optional[Mapping[str, str]] = None) -> Path:
    env = os.environ if env is None else env
    override = (env.get("TORQVA_LAN_ADAPTER_FILE") or "").strip()
    return Path(override) if override else Path(secrets_dir) / PREFERENCE_FILE


def load_preferred_adapter(secrets_dir: Path, env: Optional[Mapping[str, str]] = None) -> str:
    """``TORQVA_LAN_ADAPTER`` first, then the saved file. '' when neither is set or the file cannot be read."""
    env = os.environ if env is None else env
    named = clean_name(env.get("TORQVA_LAN_ADAPTER") or "")
    if named:
        return named
    try:
        data = json.loads(preference_path(secrets_dir, env).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    return clean_name(data.get("adapter")) if isinstance(data, dict) else ""


def save_preferred_adapter(secrets_dir: Path, name: str, env: Optional[Mapping[str, str]] = None) -> Path:
    name = clean_name(name)
    if not name:
        raise ValueError("an adapter name is 1 to 64 printable characters")
    path = preference_path(secrets_dir, env)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps({"adapter": name}), encoding="utf-8")
    os.replace(tmp, path)                                            # never a half-written preference
    return path


def clear_preferred_adapter(secrets_dir: Path, env: Optional[Mapping[str, str]] = None) -> bool:
    try:
        preference_path(secrets_dir, env).unlink()
        return True
    except FileNotFoundError:
        return False


def _usable_ipv4(text: str) -> str:
    try:
        ip = ipaddress.IPv4Address(text.strip())
    except ValueError:
        return ""
    return "" if ip.is_loopback or ip.is_unspecified or ip.is_multicast or ip.is_link_local else str(ip)


class LanAddress:
    """Resolve the address on demand. ``wifi`` (a ``LaptopWifi``) and ``default_route`` are injectable so the policy is tested without a real adapter.

    The adapter lookup runs PowerShell, and the provisioning status is polled, so a result is kept for ``ttl_s`` seconds. An explicit TORQVA_LAN_HOST is never cached."""

    def __init__(self, secrets_dir: Path, *, wifi: Any = None, default_route: Optional[Callable[[], str]] = None, env: Optional[Mapping[str, str]] = None,
                 ttl_s: float = 10.0, clock: Callable[[], float] = time.monotonic):
        if wifi is None:
            from torqva.device.laptop_wifi import LaptopWifi
            wifi = LaptopWifi()
        if default_route is None:
            from torqva.device.provisioning import detect_lan_ip
            default_route = detect_lan_ip
        self.secrets_dir = Path(secrets_dir)
        self.wifi, self.default_route, self.env = wifi, default_route, env
        self.ttl_s, self.clock = ttl_s, clock
        self._cache: Optional[tuple] = None                           # (adapter name, expires, Resolution)
        self._mu = threading.Lock()

    def _env(self) -> Mapping[str, str]:
        return os.environ if self.env is None else self.env

    def adapter(self) -> str:
        """The selected adapter's name, '' when none is selected (a cheap file read)."""
        return load_preferred_adapter(self.secrets_dir, self._env())

    def resolve(self) -> Resolution:
        env = self._env()
        explicit = (env.get("TORQVA_LAN_HOST") or "").strip()
        adapter = self.adapter()
        note = ""
        if explicit:
            ip = _usable_ipv4(explicit)
            if ip:
                return Resolution(ip, "TORQVA_LAN_HOST", adapter)
            note = f"TORQVA_LAN_HOST={explicit!r} is not a usable IPv4 address and is ignored. "
        with self._mu:
            now = self.clock()
            if self._cache and self._cache[0] == adapter and now < self._cache[1] and not note:
                return self._cache[2]
            res = self._lookup(adapter, note)
            if not note:
                self._cache = (adapter, now + self.ttl_s, res)
            return res

    def _lookup(self, adapter: str, note: str) -> Resolution:
        if adapter:
            if not getattr(self.wifi, "supported", False):
                note += f"Adapter selection needs Windows; the adapter {adapter!r} is not used. "
            else:
                found, unreadable = None, ""
                try:
                    found = (self.wifi.addresses() or {}).get(adapter)
                except Exception as exc:                              # noqa: BLE001  (PowerShell missing or failing: fall back visibly)
                    unreadable = type(exc).__name__
                ip = _usable_ipv4(str((found or {}).get("ip") or ""))
                if ip:
                    return Resolution(ip, "adapter", adapter, note.strip())
                note += (f"The adapters could not be read ({unreadable}). " if unreadable
                         else f"The selected adapter {adapter!r} is not connected or has no IPv4 address. ")
        route = ""
        try:
            route = _usable_ipv4(self.default_route() or "")
        except Exception:                                             # noqa: BLE001
            route = ""
        if adapter and route:
            note += f"Using the default route's address {route} instead."
        return Resolution(route, "default-route", adapter, note.strip())

    def ip(self) -> str:
        return self.resolve().ip

    def public(self) -> Dict[str, Any]:
        return self.resolve().public()


# ---- an intentional TORQVA_OTA_PUBLIC_BASE_URL override: report what cannot work, keep what can -----------------------------------------------------

RFC1918 = tuple(ipaddress.IPv4Network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))      # the addresses a home or bench LAN hands out


def local_networks(wifi: Any) -> list:
    """The IPv4 networks this computer is on right now (every adapter with an address), [] when they cannot be read."""
    if not getattr(wifi, "supported", False):
        return []
    nets = []
    try:
        for a in (wifi.addresses() or {}).values():
            try:
                nets.append(ipaddress.IPv4Network(f"{a['ip']}/{int(a.get('prefix') or 24)}", strict=False))
            except (ValueError, KeyError, TypeError):
                continue
    except Exception:                                                  # noqa: BLE001  (PowerShell missing or failing: no judgement is made)
        return []
    return nets


class OverrideCheck:
    """Classify an explicit OTA base URL so a wrong one is reported instead of silently shown.

    * ``stale``   a private IPv4 address that is on none of the networks this computer is on (for example the address the previous Wi-Fi network gave it). The board
                  cannot reach such an address from any network this computer can serve. Blocks a deployment, like a missing or localhost URL.
    * ``warning`` a TLS connection to host:port, verified against the bench CA with the host name checked (what the board does), did not succeed from this computer.
                  Advisory only: an external deployment (a host name, a public address, a reverse proxy) may be reachable by the board and not by this computer.
    Host names and public addresses are never called stale. The probe runs in the background and is remembered for ``ttl_s`` seconds, so a status route that is polled never
    waits for a connection: until the first answer arrives ``checked`` is False. Everything is injectable; nothing is judged unless an instance is given to the manager."""

    def __init__(self, wifi: Any, secrets_dir: Path, *, probe: Optional[Callable[..., tuple]] = None, ttl_s: float = 30.0, clock: Callable[[], float] = time.monotonic,
                 background: bool = True):
        if probe is None:
            from torqva.device.laptop_follow import tls_probe
            probe = tls_probe
        self.wifi, self.secrets_dir, self.probe, self.ttl_s, self.clock, self.background = wifi, Path(secrets_dir), probe, ttl_s, clock, background
        self._seen: Dict[tuple, tuple] = {}                            # (host, port) -> (taken at, ok, why)
        self._running: set = set()
        self._nets: Optional[tuple] = None                             # (taken at, networks)
        self._mu = threading.Lock()

    def _networks(self) -> list:
        """Local networks, looked up at most once per ``ttl_s`` (the page that checks every release asks once per release)."""
        with self._mu:
            if self._nets is not None and self.clock() - self._nets[0] < self.ttl_s:
                return self._nets[1]
        nets = local_networks(self.wifi)
        with self._mu:
            self._nets = (self.clock(), nets)
        return nets

    def stale(self, host: str) -> str:
        try:
            ip = ipaddress.IPv4Address(host)
        except ValueError:
            return ""                                                  # a host name: DNS decides, never judged here
        if not any(ip in n for n in RFC1918):
            return ""                                                  # a public, documentation or special-purpose address: an external deployment, not a LAN leftover
        nets = self._networks()
        if not nets or any(ip in n for n in nets):
            return ""                                                  # nothing readable to judge by, or the address is on one of our networks
        names = ", ".join(sorted({str(n) for n in nets}))
        return (f"{host} is a private address on a network this computer is not on (its networks: {names}), so the board cannot reach it; "
                "it is probably left over from another network. Unset TORQVA_OTA_PUBLIC_BASE_URL to use the gateway address automatically.")

    def _probe_once(self, host: str, port: int) -> None:
        ca = self.secrets_dir / "tls" / "bench_ca.pem"
        if not ca.exists():
            result = (False, "the bench CA is missing, so the certificate cannot be checked")
        else:
            try:
                result = self.probe(host, port, ca)
            except Exception as exc:                                   # noqa: BLE001
                result = (False, f"the check failed ({type(exc).__name__})")
        with self._mu:
            self._seen[(host, port)] = (self.clock(), bool(result[0]), "" if result[0] else str(result[1]))
            self._running.discard((host, port))

    def reachability(self, host: str, port: int) -> tuple:
        """(checked, warning). Starts a probe when the last answer is older than ttl_s."""
        key = (host, port)
        with self._mu:
            seen = self._seen.get(key)
            fresh = seen is not None and self.clock() - seen[0] < self.ttl_s
            start = not fresh and key not in self._running
            if start:
                self._running.add(key)
        if start:
            if self.background:
                threading.Thread(target=self._probe_once, args=(host, port), daemon=True, name="ota-url-probe").start()
            else:
                self._probe_once(host, port)
        with self._mu:
            seen = self._seen.get(key)
        if seen is None:
            return False, ""
        return True, "" if seen[1] else f"not reachable from this computer: {seen[2]}"

    def __call__(self, url: str) -> Dict[str, Any]:
        from urllib.parse import urlsplit
        try:
            parts = urlsplit(url)
            host, port = parts.hostname or "", parts.port or 443
        except ValueError:
            return {"stale": "", "warning": "", "checked": False}
        if not host:
            return {"stale": "", "warning": "", "checked": False}
        checked, warning = self.reachability(host, port)
        return {"stale": self.stale(host), "warning": warning, "checked": checked}


# ---- command line: used by the launcher and by the operator ------------------------------------------------------------------------------------------

def _known_adapters(lan: LanAddress) -> Dict[str, Any]:
    return lan.wifi.addresses() if getattr(lan.wifi, "supported", False) else {}


def main(argv: Optional[list] = None) -> int:
    from torqva.device.provisioning import default_secrets_dir
    ap = argparse.ArgumentParser(prog="python -m torqva.device.lan_address", description="Show or choose the Wi-Fi adapter whose address the board dials.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("show", help="the selected adapter and the address it resolves to now")
    s = sub.add_parser("set", help="select an adapter by its Windows name (for example 'Wi-Fi 3'); saved for every later run")
    s.add_argument("name")
    s.add_argument("--force", action="store_true", help="save it even when no adapter of that name has an address now")
    sub.add_parser("clear", help="forget the saved adapter (the default route is used again)")
    r = sub.add_parser("resolve", help="print the address (used by the launcher); exit 1 when none")
    r.add_argument("--json", action="store_true")
    r.add_argument("--ensure-cert", action="store_true", help="add the address to the gateway certificate when it is not named yet (same CA and key)")
    a = ap.parse_args(argv)
    secrets = default_secrets_dir()
    lan = LanAddress(secrets, ttl_s=0.0)

    if a.cmd == "set":
        known = _known_adapters(lan)
        if a.name not in known and not a.force:
            print(f"no adapter named {a.name!r} has an IPv4 address now. Adapters with one: {', '.join(sorted(known)) or 'none readable'}. Use --force to save it anyway.", file=sys.stderr)
            return 2
        print(f"saved {a.name!r} in {save_preferred_adapter(secrets, a.name)}")
    elif a.cmd == "clear":
        print("cleared" if clear_preferred_adapter(secrets) else "nothing was saved")
        return 0
    res = lan.resolve()
    if a.cmd == "resolve" and getattr(a, "ensure_cert", False) and res.ip:
        from torqva.device import pki
        try:
            if not pki.gateway_cert_covers(secrets, res.ip):
                pki.add_gateway_host(secrets, res.ip)
                print(f"the gateway certificate now also names {res.ip} (same CA and key)", file=sys.stderr)
        except (FileNotFoundError, OSError, ValueError) as exc:
            print(f"the gateway certificate could not be updated for {res.ip}: {exc}", file=sys.stderr)
    out = res.public()
    override = (os.environ.get("TORQVA_OTA_PUBLIC_BASE_URL") or "").strip()
    if a.cmd == "resolve" and override:                                # an intentional override is honoured, but a wrong one is said out loud at start-up
        chk = OverrideCheck(lan.wifi, secrets, background=False)(override)
        out["ota_override"] = {"url": override, **chk}
        for kind in ("stale", "warning"):
            if chk.get(kind):
                print(f"TORQVA_OTA_PUBLIC_BASE_URL={override}: {chk[kind]}", file=sys.stderr)
    if a.cmd == "resolve" and not getattr(a, "json", False):
        print(res.ip)
    else:
        print(json.dumps(out))
    return 0 if res.ip else 1


if __name__ == "__main__":
    sys.exit(main())
