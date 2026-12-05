"""This computer's Wi-Fi: reading its state and, for the coordinated network switch only, joining a network.

One owner for everything TORQVA does to the laptop's wireless configuration. It uses the Windows tools that every user session already has (``netsh wlan`` and
PowerShell's NetTCPIP/NetSecurity modules); nothing here needs administrator rights, and nothing here changes a firewall rule or a network category (that needs
elevation, so the check only reads them and reports what to change).

State changes, each reversible and each used only by ``laptop_follow.py`` during an operator-started switch:

* ``add_profile``     a Windows WLAN profile named ``torqva-<ssid>`` in the CURRENT USER's scope, connection mode manual. The password reaches ``netsh`` only through a
                      temporary XML file that is created owner-only and overwritten and deleted in ``finally``; it is never put on a command line, in a log or in a result.
                      The user's own profiles (same SSID or not) are never modified: ours has a different name.
* ``connect``         ``netsh wlan connect`` on one named adapter. Other adapters are not touched.
* ``delete_profile``  removes only profiles whose name starts with ``torqva-``.

Parsing: ``netsh wlan`` prints English labels on an English Windows. On another display language the labels differ; ``adapters()`` then returns an empty list and the
caller reports "cannot read this computer's Wi-Fi" instead of guessing.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import subprocess
import tempfile
import time
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

from torqva.access.file_acl import write_private
from typing import Any, Callable, Dict, List, Optional, Tuple

PROFILE_PREFIX = "torqva-"
_IFACE_RE = re.compile(r"^[A-Za-z0-9 _().\-]{1,64}$")              # an adapter name that is safe to pass as a single argv item and as an environment value
_NS = "http://www.microsoft.com/networking/WLAN/profile/v1"
Runner = Callable[[List[str], float, Optional[Dict[str, str]]], Tuple[int, str]]


class LaptopWifiError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def profile_name(ssid: str) -> str:
    return PROFILE_PREFIX + ssid


def build_profile_xml(ssid: str, password: str, auth: str = "WPA2PSK", name: Optional[str] = None) -> bytes:
    """The WLAN profile as UTF-8 XML. ElementTree escapes ``& < > "`` in the SSID and the key (string formatting would not)."""
    if auth not in ("WPA2PSK", "WPA3SAE"):
        raise LaptopWifiError("UNSUPPORTED_SECURITY", f"{auth} networks cannot be prepared (WPA2-Personal and WPA3-Personal are supported)")
    ET.register_namespace("", _NS)
    q = lambda t: "{%s}%s" % (_NS, t)
    root = ET.Element(q("WLANProfile"))
    ET.SubElement(root, q("name")).text = name or profile_name(ssid)
    ssid_cfg = ET.SubElement(root, q("SSIDConfig"))
    ET.SubElement(ET.SubElement(ssid_cfg, q("SSID")), q("name")).text = ssid
    ET.SubElement(root, q("connectionType")).text = "ESS"
    ET.SubElement(root, q("connectionMode")).text = "manual"            # never joined by Windows on its own while the switch is under way
    msm = ET.SubElement(root, q("MSM"))
    sec = ET.SubElement(msm, q("security"))
    ae = ET.SubElement(sec, q("authEncryption"))
    ET.SubElement(ae, q("authentication")).text = auth
    ET.SubElement(ae, q("encryption")).text = "AES"
    ET.SubElement(ae, q("useOneX")).text = "false"
    sk = ET.SubElement(sec, q("sharedKey"))
    ET.SubElement(sk, q("keyType")).text = "passPhrase"
    ET.SubElement(sk, q("protected")).text = "false"                    # Windows encrypts the key when it imports the profile
    ET.SubElement(sk, q("keyMaterial")).text = password
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


class LaptopWifi:
    """Reads this computer's Wi-Fi. ``runner(argv, timeout, env)`` is injectable so every parser and every state change is tested without touching a real adapter."""

    def __init__(self, runner: Optional[Runner] = None, platform: Optional[str] = None, work_dir: Optional[Path] = None,
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep):
        self._run = runner or self._default_run
        self.platform = platform or os.name
        self.work_dir = Path(work_dir) if work_dir else None
        self.clock, self.sleep = clock, sleep

    @staticmethod
    def _default_run(argv: List[str], timeout: float, env: Optional[Dict[str, str]] = None) -> Tuple[int, str]:
        try:
            e = dict(os.environ)
            e.update(env or {})
            p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=e, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return p.returncode, (p.stdout or "") + (p.stderr or "")
        except (OSError, subprocess.SubprocessError) as exc:
            return 1, type(exc).__name__

    @property
    def supported(self) -> bool:
        return self.platform == "nt"

    def _ps(self, script: str, env: Optional[Dict[str, str]] = None, timeout: float = 12.0) -> Tuple[int, str]:
        return self._run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], timeout, env)

    @staticmethod
    def _json(out: str) -> List[Dict[str, Any]]:
        try:
            d = json.loads(out.strip() or "[]")
        except ValueError:
            return []
        return [x for x in (d if isinstance(d, list) else [d]) if isinstance(x, dict)]

    # ------------------------------------------------------------------ reading
    @staticmethod
    def _parse_interfaces(text: str) -> List[Dict[str, Any]]:
        blocks = re.split(r"(?m)^(?=\s*Name\s*:)", text)
        out = []
        for b in blocks:
            def g(key: str) -> Optional[str]:
                m = re.search(r"(?m)^\s*%s\s*:\s*(.*?)\s*$" % re.escape(key), b)
                return (m.group(1) or None) if m else None
            name = g("Name")
            if not name:
                continue
            ssid = None
            m = re.search(r"(?m)^\s*SSID\s*:\s*(.*?)\s*$", b)           # "SSID" must not match "AP BSSID": anchored on the line start
            if m:
                ssid = m.group(1) or None
            sig = g("Signal")
            out.append({"name": name, "description": g("Description"), "state": (g("State") or "").lower() or None, "ssid": ssid, "profile": g("Profile"),
                        "signal_pct": int(sig.rstrip("%").strip()) if sig and sig.rstrip("%").strip().isdigit() else None, "radio": g("Radio type"),
                        "band": g("Band"), "channel": g("Channel"), "connected": (g("State") or "").lower() == "connected"})
        return out

    def adapters(self) -> List[Dict[str, Any]]:
        """Every Wi-Fi adapter with its connection state and IPv4 address ([] when this cannot be read)."""
        if not self.supported:
            return []
        rc, out = self._run(["netsh", "wlan", "show", "interfaces"], 6.0, None)
        if rc != 0 or not out.strip():
            return []
        found = self._parse_interfaces(out)
        addr = self.addresses()
        cats = self.categories()
        for a in found:
            ip = addr.get(a["name"]) or {}
            a["ipv4"], a["prefix"] = ip.get("ip"), ip.get("prefix")
            a["category"] = cats.get(a["name"])
        return found

    def adapter(self, name: str) -> Optional[Dict[str, Any]]:
        return next((a for a in self.adapters() if a["name"] == name), None)

    def addresses(self) -> Dict[str, Dict[str, Any]]:
        """alias -> {ip, prefix} for each adapter's usable IPv4 address (a 169.254 self-assigned address is not one)."""
        rc, out = self._ps("Get-NetIPAddress -AddressFamily IPv4 | Select-Object InterfaceAlias,IPAddress,PrefixLength | ConvertTo-Json -Compress")
        res: Dict[str, Dict[str, Any]] = {}
        if rc != 0:
            return res
        for r in self._json(out):
            try:
                ip = ipaddress.IPv4Address(str(r.get("IPAddress")))
            except ValueError:
                continue
            if ip.is_link_local or ip.is_loopback:
                continue
            res.setdefault(str(r.get("InterfaceAlias")), {"ip": str(ip), "prefix": int(r.get("PrefixLength") or 0)})
        return res

    def categories(self) -> Dict[str, str]:
        """alias -> Windows network category (Public / Private / DomainAuthenticated)."""
        rc, out = self._ps("Get-NetConnectionProfile | Select-Object InterfaceAlias,NetworkCategory | ConvertTo-Json -Compress")
        res: Dict[str, str] = {}
        if rc != 0:
            return res
        for r in self._json(out):
            v = r.get("NetworkCategory")
            res[str(r.get("InterfaceAlias"))] = {0: "Public", 1: "Private", 2: "DomainAuthenticated"}.get(v, str(v)) if not isinstance(v, str) else v
        return res

    def profiles(self) -> List[str]:
        if not self.supported:
            return []
        rc, out = self._run(["netsh", "wlan", "show", "profiles"], 6.0, None)
        if rc != 0:
            return []
        return [m.group(1).strip() for m in re.finditer(r"(?:All|Current) User Profile\s*:\s*(.+)", out)]

    def scan(self, iface: str) -> List[Dict[str, Any]]:
        """Networks this adapter can currently see (Windows' cached scan list, up to about a minute old): ssid, authentication, bands and channels."""
        self._check_iface(iface)
        rc, out = self._run(["netsh", "wlan", "show", "networks", "mode=bssid", f"interface={iface}"], 10.0, None)
        if rc != 0:
            return []
        nets: List[Dict[str, Any]] = []
        for block in re.split(r"(?m)^(?=SSID\s+\d+\s*:)", out):
            m = re.match(r"SSID\s+\d+\s*:\s*(.*)", block)
            if not m:
                continue
            auth = re.search(r"(?m)^\s*Authentication\s*:\s*(.+?)\s*$", block)
            chans = [int(c) for c in re.findall(r"(?m)^\s*Channel\s*:\s*(\d+)", block)]
            bands = sorted({b.strip() for b in re.findall(r"(?m)^\s*Band\s*:\s*(.+?)\s*$", block)})
            sig = [int(s) for s in re.findall(r"(?m)^\s*Signal\s*:\s*(\d+)%", block)]
            nets.append({"ssid": m.group(1).strip(), "authentication": auth.group(1) if auth else "", "channels": chans, "bands": bands,
                         "signal_pct": max(sig) if sig else None, "only_5ghz": bool(chans) and all(c > 14 for c in chans)})
        return nets

    @staticmethod
    def security_for(authentication: str) -> str:
        """The profile authentication to use for what the scan reported. Unknown (network not in the cached scan) defaults to WPA2-Personal."""
        a = (authentication or "").upper()
        if not a or "WPA2" in a:
            return "WPA2PSK"
        if "WPA3" in a:
            return "WPA3SAE"
        raise LaptopWifiError("UNSUPPORTED_SECURITY", f"the network reports {authentication!r}; TORQVA prepares WPA2-Personal and WPA3-Personal networks only")

    def firewall_allows(self, port: int, category: Optional[str]) -> Tuple[Optional[bool], str]:
        """Would an enabled inbound ALLOW rule let TCP ``port`` in on a network of this category? Read-only. (None, why) when the rules cannot be read.

        Source: ``netsh advfirewall firewall show rule``, which a normal user can read in full. (The NetSecurity PowerShell module is denied for rules an administrator
        created, which includes the TORQVA gateway rule, so it cannot answer this.) A rule counts when it is not limited to a program, or is limited to a Python or Node
        program (the gateway and the dev launcher run as one; Windows creates such a rule when the user answers its "Allow access" prompt). A rule for some other program
        does not open the port. The rule's remote scope (for example LocalSubnet) is reported, not judged."""
        rc, out = self._run(["netsh", "advfirewall", "firewall", "show", "rule", "name=all", "dir=in", "verbose"], 30.0, None)
        if rc != 0 or "Rule Name" not in out:
            return None, "the firewall rules could not be read"
        want = {"Domain": "domain", "DomainAuthenticated": "domain", "Private": "private", "Public": "public"}.get(category or "", "")
        for block in re.split(r"(?m)^(?=Rule Name:)", out):
            def g(key: str) -> str:
                m = re.search(r"(?m)^%s:\s*(.*?)\s*$" % re.escape(key), block)
                return m.group(1) if m else ""
            name = g("Rule Name")
            if not name or g("Enabled").lower() != "yes" or g("Action").lower() != "allow":
                continue
            if g("Protocol").upper() not in ("TCP", "6", "ANY"):
                continue
            profiles = g("Profiles").lower()
            if want and profiles != "any" and want not in profiles:
                continue
            if not self._port_in(g("LocalPort"), port):
                continue
            program = g("Program")
            if program.lower() in ("", "any", "*") or re.search(r"(?i)[\\/](python[\w.]*|pythonw[\w.]*|node)\.exe$", program):
                return True, name
        return False, ""

    @staticmethod
    def _port_in(spec: str, port: int) -> bool:
        for part in (spec or "").split(","):
            part = part.strip()
            if part.lower() in ("any", "*"):
                return True
            lo, _, hi = part.partition("-")
            if lo.isdigit() and int(lo) <= port <= int(hi or lo):
                return True
        return False

    # ------------------------------------------------------------------ changing (coordinated switch only)
    def _check_iface(self, iface: str) -> None:
        if not _IFACE_RE.match(iface or ""):
            raise LaptopWifiError("BAD_ADAPTER", "the adapter name has characters TORQVA will not pass to Windows")

    def add_profile(self, ssid: str, password: str, authentication: str = "") -> str:
        """Create (or refresh) our own profile for ``ssid`` in the current user's scope and return its name. The password is only ever in a temporary file."""
        if not self.supported:
            raise LaptopWifiError("UNSUPPORTED_PLATFORM", "preparing this computer's Wi-Fi is implemented for Windows only")
        name = profile_name(ssid)
        data = build_profile_xml(ssid, password, self.security_for(authentication), name)
        d = self.work_dir or Path(tempfile.gettempdir())
        d.mkdir(parents=True, exist_ok=True)
        path = d / f"torqva-wlan-{uuid.uuid4().hex}.xml"
        try:
            write_private(path, data)                                     # owner-only before the profile (it holds the passphrase) is written
            rc, out = self._run(["netsh", "wlan", "add", "profile", f"filename={path}", "user=current"], 10.0, None)
        finally:
            try:
                path.write_bytes(b"\0" * len(data))                        # overwritten, then removed
            except OSError:
                pass
            try:
                path.unlink()
            except OSError:
                pass
        if rc != 0:
            low = out.lower()
            if "denied" in low or "elevat" in low or "administrator" in low:
                raise LaptopWifiError("PROFILE_DENIED", "Windows refused to add a network profile for this user (administrator rights or a policy are required)")
            raise LaptopWifiError("PROFILE_FAILED", "Windows could not add the network profile")
        return name

    def set_auto_connect(self, name: str, auto: bool) -> bool:
        self._own(name)
        rc, _ = self._run(["netsh", "wlan", "set", "profileparameter", f"name={name}", f"connectionmode={'auto' if auto else 'manual'}"], 8.0, None)
        return rc == 0

    def delete_profile(self, name: str) -> bool:
        self._own(name)
        rc, _ = self._run(["netsh", "wlan", "delete", "profile", f"name={name}"], 8.0, None)
        return rc == 0

    @staticmethod
    def _own(name: str) -> None:
        if not name.startswith(PROFILE_PREFIX):
            raise LaptopWifiError("NOT_OURS", "TORQVA only changes profiles it created")

    def connect(self, profile: str, ssid: str, iface: str) -> Tuple[bool, str]:
        """Ask Windows to join ``ssid`` on one adapter using ``profile``. Returns when Windows accepted the request, not when the link is up (see ``wait_joined``)."""
        self._check_iface(iface)
        rc, out = self._run(["netsh", "wlan", "connect", f"name={profile}", f"ssid={ssid}", f"interface={iface}"], 10.0, None)
        if rc != 0:
            return False, "Windows refused the connection request"
        return True, ""

    def wait_joined(self, iface: str, ssid: str, timeout_s: float, want_ip: Optional[str] = None) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        """Poll until the adapter reports ``ssid`` connected with a usable IPv4 address (and ``want_ip`` when given). Returns (ok, why, adapter)."""
        deadline = self.clock() + timeout_s
        why = "not connected yet"
        a: Optional[Dict[str, Any]] = None
        while True:
            a = self.adapter(iface)
            if a is None:
                why = "the adapter is not reported by Windows"
            elif not a["connected"] or a.get("ssid") != ssid:
                why = f"the adapter is on {a.get('ssid')!r}" if a["connected"] else "the adapter is not connected yet"
            elif not a.get("ipv4"):
                why = "connected, waiting for an address from the network (DHCP)"
            elif want_ip and a["ipv4"] != want_ip:
                return False, f"the network gave this computer {a['ipv4']}, not {want_ip}", a
            else:
                return True, "", a
            if self.clock() >= deadline:
                return False, why, a
            self.sleep(1.0)
