"""The laptop's half of a coordinated network switch (board on Wi-Fi network X, operator asks for network Y).

The board dials back to ``https://<this computer's address>:8443``. After the switch that address is the one this computer has ON Y, which is not known until this
computer is on Y. So the switch is coordinated in four laptop-side steps around the board-side staged trial that ``network_switch.py`` already runs:

1. PREPARE   choose the adapter that carries the board's link, check Y is usable (visible, 2.4 GHz, WPA2/WPA3-Personal), add our own Windows profile for Y.
2. PROBE     this computer joins Y for a moment (the board is idle and keeps its link on X, which drops while this computer is away), learns its address on Y,
             checks Windows would let the board in (network category and firewall rule) and that the gateway really serves that address with a certificate that
             names it. A wrong password, an out-of-range network, a Public profile and a gateway that does not follow its certificate are therefore found BEFORE the
             board is touched. Then this computer returns to X and the board relinks.
3. FOLLOW    after the board accepts the staged trial it leaves X; this computer joins Y and must get the SAME address the board was told to dial.
4. COMMIT    only after the board is authenticated on Y with fresh telemetry (network_switch.py) the profile for Y becomes this computer's automatic one.

On any failure after step 1 this computer goes back to X BEFORE anything waits for the board, so the board's own return to X (when its trial ends) finds a gateway.
The previous network is never forgotten on either side: its Windows profile is not touched, and the board keeps it until the commit.

Not done here, by design: changing a network category or a firewall rule (needs administrator rights; it is checked and the exact change is reported), reading or
changing anything on a network this computer was not asked to join, and touching any adapter other than the one carrying the board's link.
"""
from __future__ import annotations

import ipaddress
import socket
import ssl
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from torqva.device import pki
from torqva.device.laptop_wifi import LaptopWifi, LaptopWifiError, profile_name
from torqva.device.provisioning import ProvisioningError

JOIN_TIMEOUT_S = 30.0
RETURN_TIMEOUT_S = 40.0
GATEWAY_WAIT_S = 14.0
BOARD_RELINK_S = 75.0
CATEGORY_WAIT_S = 12.0


def tls_probe(host: str, port: int, ca_file: Path, timeout: float = 3.0) -> Tuple[bool, str]:
    """Does a TLS server at host:port present a certificate that chains to our CA and names ``host`` (what the board checks)? Sends no application data."""
    try:
        ctx = ssl.create_default_context(cafile=str(ca_file))
        with socket.create_connection((host, port), timeout=timeout) as raw:
            with ctx.wrap_socket(raw, server_hostname=host):
                return True, ""
    except ssl.SSLCertVerificationError as e:
        return False, f"the gateway's certificate does not satisfy the board's check ({e.verify_message})"
    except (OSError, ssl.SSLError) as e:
        return False, f"nothing answered on {host}:{port} ({type(e).__name__})"


@dataclass
class FollowPlan:
    follow: bool                                   # False: the laptop is left alone (manual mode)
    reason: str = ""                               # why not, or a one-line summary
    adapter: str = ""
    previous_ssid: str = ""
    previous_profile: str = ""
    previous_ip: str = ""
    target_ssid: str = ""
    target_profile: str = ""
    target_ip: str = ""
    created_profile: bool = False
    moved: bool = False                            # this computer is (or may be) away from the previous network
    target_category: str = ""                      # the Windows network category of the target as seen during the probe
    target_auth: str = ""                          # WPA2PSK / WPA3SAE as the latest scan reported it ("" = not seen)
    notes: List[str] = field(default_factory=list)
    steps: List[Dict[str, str]] = field(default_factory=list)

    def public(self) -> Dict[str, Any]:
        return {"ok": True, "mode": "follow" if self.follow else "manual", "reason": self.reason, "adapter": self.adapter, "previous_ssid": self.previous_ssid,
                "previous_address": self.previous_ip, "target_address": self.target_ip, "notes": list(self.notes), "steps": [dict(s) for s in self.steps],
                "away_from_previous": self.moved}


class LaptopFollower:
    def __init__(self, wifi: LaptopWifi, secrets_dir: Path, gateway_port: int = 8443, *, tls_check: Callable[[str, int, Path], Tuple[bool, str]] = tls_probe,
                 add_host: Callable[[Path, str], List[str]] = pki.add_gateway_host, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep, on_commit: Optional[Callable[[str], None]] = None,
                 preferred_adapter: Callable[[], str] = lambda: ""):
        self.wifi, self.secrets_dir, self.port, self.tls_check = wifi, Path(secrets_dir), gateway_port, tls_check
        self.add_host, self.clock, self.sleep, self.on_commit = add_host, clock, sleep, on_commit
        self.preferred_adapter = preferred_adapter          # the operator's saved choice (lan_address.py): only breaks a tie, never overrides a request or a filter

    # ------------------------------------------------------------------ read-only assessment (also behind the "Check" button)
    def assess(self, snap: Dict[str, Any], target_ssid: str, adapter_hint: str = "") -> FollowPlan:
        """Decide how this computer takes part. Reads only; raises ProvisioningError for a target that cannot work (so nothing is touched)."""
        w = self.wifi
        if not w.supported:
            return FollowPlan(False, "Automatic following needs Windows; this computer is left alone: join the board's new network yourself.")
        adapters = w.adapters()
        if not adapters:
            return FollowPlan(False, "This computer's Wi-Fi could not be read (no Wi-Fi adapter, it is switched off, or Windows is not set to English). It is left alone: "
                                     "join the board's new network yourself.")
        ni = snap.get("net_info") or {}
        board_ip = ni.get("ip") or ""
        hosts = pki.gateway_cert_hosts(self.secrets_dir)
        cands = [a for a in adapters if a["connected"] and a.get("ipv4") and a["ipv4"] in hosts]
        if board_ip:
            same = []
            for a in cands:
                try:
                    if ipaddress.IPv4Address(board_ip) in ipaddress.IPv4Network(f"{a['ipv4']}/{a.get('prefix') or 24}", strict=False):
                        same.append(a)
                except ValueError:
                    continue
            cands = same or cands
        if adapter_hint:
            cands = [a for a in adapters if a["name"] == adapter_hint]
            if not cands:
                raise ProvisioningError("ADAPTER_UNKNOWN", f"this computer has no Wi-Fi adapter named {adapter_hint!r}", 409)
        if len(cands) > 1 and not adapter_hint:                                   # several adapters qualify: the saved choice decides, but only among those that qualify
            chosen = [a for a in cands if a["name"] == self.preferred_adapter()]
            if len(chosen) == 1:
                cands = chosen
        if not cands:
            return FollowPlan(False, "No Wi-Fi adapter of this computer carries an address the HTTPS gateway certificate names, so the board does not reach this computer "
                                     "over Wi-Fi from here (for example it is wired). This computer is left alone: make sure it can reach the board's new network.")
        if len(cands) > 1:
            raise ProvisioningError("ADAPTER_AMBIGUOUS", "More than one Wi-Fi adapter of this computer is on the board's network (" + ", ".join(a["name"] for a in cands)
                                    + "). Choose the one the board uses under Advanced.", 409)
        a = cands[0]
        plan = FollowPlan(True, (f"This computer follows the board with its Wi-Fi adapter {a['name']!r}: it joins {target_ssid!r}, and returns to {a.get('ssid')!r} if the change fails."
                                 if target_ssid else f"This computer follows the board with its Wi-Fi adapter {a['name']!r} (now on {a.get('ssid')!r}) when the board changes network."),
                          adapter=a["name"], previous_ssid=a.get("ssid") or "", previous_profile=a.get("profile") or "", previous_ip=a["ipv4"], target_ssid=target_ssid,
                          target_profile=profile_name(target_ssid))
        if not target_ssid:                                                      # "what would happen" with no target chosen yet
            return plan
        if a.get("ssid") == target_ssid:
            raise ProvisioningError("ALREADY_ON_TARGET", f"this computer is already on {target_ssid!r}; the board's current network is the one named in the request", 409)
        seen = next((n for n in w.scan(a["name"]) if n["ssid"] == target_ssid), None)
        if seen is None:
            plan.notes.append(f"{target_ssid!r} is not in this adapter's latest scan (Windows lists it up to a minute late, or it is hidden or out of range); joining it is the real test.")
        else:
            if seen["only_5ghz"]:
                raise ProvisioningError("TARGET_5GHZ_ONLY", f"{target_ssid!r} is visible on 5 GHz only. The ESP32-S3 supports 2.4 GHz Wi-Fi; enable the router's 2.4 GHz radio.", 409)
            plan.target_auth = seen["authentication"]
            try:
                w.security_for(plan.target_auth)                                       # refuse an unsupported security type before anything is touched
            except LaptopWifiError as e:
                raise ProvisioningError(e.code, e.message, 409) from e
        return plan

    # ------------------------------------------------------------------ 1 + 2: prepare and probe
    def _step(self, plan: FollowPlan, name: str, state: str, detail: str) -> None:
        for s in plan.steps:
            if s["name"] == name:
                s.update(state=state, detail=detail)
                return
        plan.steps.append({"name": name, "state": state, "detail": detail})

    def prepare(self, plan: FollowPlan, password: str) -> None:
        try:
            plan.target_profile = self.wifi.add_profile(plan.target_ssid, password, plan.target_auth)
        except LaptopWifiError as e:
            raise ProvisioningError(e.code, e.message, 409) from e
        plan.created_profile = True
        self._step(plan, "prepare", "done", f"Windows profile for {plan.target_ssid!r} added for this user")

    def probe(self, plan: FollowPlan) -> None:
        """Join the target for a moment: proves the password and range, learns this computer's address there, and checks the board will be let in."""
        w = self.wifi
        plan.moved = True
        ok, why = w.connect(plan.target_profile, plan.target_ssid, plan.adapter)
        if not ok:
            raise ProvisioningError("LAPTOP_JOIN_FAILED", f"this computer could not start joining {plan.target_ssid!r}: {why}", 409)
        ok, why, a = w.wait_joined(plan.adapter, plan.target_ssid, JOIN_TIMEOUT_S)
        if not ok or not a:
            raise ProvisioningError("LAPTOP_JOIN_FAILED", f"this computer could not join {plan.target_ssid!r} ({why}). Check the password and that the network is in range; "
                                    "the board has not been touched.", 409)
        plan.target_ip = a["ipv4"]
        self._step(plan, "probe", "running", f"joined {plan.target_ssid!r}; this computer's address there is {plan.target_ip}")
        # The category appears a little after the address. A Public network blocks the board's inbound connection unless a rule allows the port on Public.
        deadline = self.clock() + CATEGORY_WAIT_S
        cat = a.get("category")
        while cat is None and self.clock() < deadline:
            self.sleep(1.0)
            cat = (w.adapter(plan.adapter) or {}).get("category")
        plan.target_category = cat or ""
        allowed, rule = w.firewall_allows(self.port, cat)
        if allowed is False:
            raise ProvisioningError("FIREWALL_BLOCKS_GATEWAY",
                                    f"Windows treats {plan.target_ssid!r} as a {cat or 'new'} network, and no enabled inbound rule allows TCP {self.port} on it, so the board could not reach "
                                    f"this computer there. Set the network to Private (Windows Settings → Network & internet → Wi-Fi → {plan.target_ssid} → Network profile type; this needs "
                                    f"your confirmation in Windows, TORQVA cannot do it) or allow TCP {self.port} for Public networks, then try again. The board has not been touched.", 409)
        if allowed is None:
            plan.notes.append("The firewall rules could not be read; Windows may still block the board on this network.")
        # The gateway must serve this address with a certificate that names it. Add the address (same CA and key) and wait for the gateway to follow.
        try:
            self.add_host(self.secrets_dir, plan.target_ip)
        except (OSError, ValueError) as e:
            raise ProvisioningError("GATEWAY_CERT_FAILED", f"the gateway certificate could not be extended for {plan.target_ip} ({type(e).__name__}); the bench CA key may be missing", 409) from e
        ca = self.secrets_dir / "tls" / "bench_ca.pem"
        deadline = self.clock() + GATEWAY_WAIT_S
        last = ""
        while True:
            good, last = self.tls_check(plan.target_ip, self.port, ca)
            if good:
                break
            if self.clock() >= deadline:
                raise ProvisioningError("GATEWAY_NOT_FOLLOWING", f"The HTTPS gateway is not serving {plan.target_ip} yet ({last}). Restart the gateway (npm run dev:lan: the launcher "
                                        "starts it with --follow-cert, which serves every address its certificate names) and try again. The board has not been touched.", 409)
            self.sleep(1.0)
        self._step(plan, "probe", "done", f"{plan.target_ip} is reachable here, allowed by Windows, and the gateway certificate names it")

    def return_to_previous(self, plan: FollowPlan) -> None:
        """Back to the network the board is on (probe finished, or a failure): joined, with the address it had."""
        ok, why = self._rejoin(plan)
        if not ok:
            raise ProvisioningError("LAPTOP_RETURN_FAILED", f"this computer could not return to {plan.previous_ssid!r} ({why}). Join it from the Windows Wi-Fi list; "
                                    "the board stays on that network until a change is committed.", 409)
        self._step(plan, "return", "done", f"back on {plan.previous_ssid!r} at {plan.previous_ip}")

    def _rejoin(self, plan: FollowPlan) -> Tuple[bool, str]:
        w = self.wifi
        a = w.adapter(plan.adapter)
        if a and a["connected"] and a.get("ssid") == plan.previous_ssid and a.get("ipv4"):
            plan.moved = False
            return True, ""
        prof = plan.previous_profile or plan.previous_ssid
        ok, why = w.connect(prof, plan.previous_ssid, plan.adapter)
        if not ok:
            return False, why
        ok, why, a = w.wait_joined(plan.adapter, plan.previous_ssid, RETURN_TIMEOUT_S)
        if ok and a and a.get("ipv4") != plan.previous_ip:
            plan.previous_ip = a["ipv4"]                                       # a different lease: the board's address for this computer on that network is stale
            plan.notes.append(f"This computer's address on {plan.previous_ssid!r} changed to {a['ipv4']}.")
            try:
                self.add_host(self.secrets_dir, a["ipv4"])
            except (OSError, ValueError):
                pass
        if ok:
            plan.moved = False
        return ok, why

    # ------------------------------------------------------------------ 3: follow the board
    def follow(self, plan: FollowPlan) -> None:
        w = self.wifi
        plan.moved = True
        ok, why = w.connect(plan.target_profile, plan.target_ssid, plan.adapter)
        if not ok:
            raise ProvisioningError("LAPTOP_JOIN_FAILED", f"this computer could not join {plan.target_ssid!r} after the board left ({why})", 409)
        ok, why, a = w.wait_joined(plan.adapter, plan.target_ssid, JOIN_TIMEOUT_S, want_ip=plan.target_ip)
        if not ok:
            code = "LAPTOP_ADDRESS_CHANGED" if a and a.get("ipv4") and a["ipv4"] != plan.target_ip else "LAPTOP_JOIN_FAILED"
            raise ProvisioningError(code, f"this computer is not on {plan.target_ssid!r} at {plan.target_ip} ({why}); the board was told to dial that address, so the change is abandoned", 409)
        self._step(plan, "follow", "done", f"this computer is on {plan.target_ssid!r} at {plan.target_ip}")

    # ------------------------------------------------------------------ failure and success
    def restore(self, plan: FollowPlan) -> Tuple[bool, str]:
        """Failure path: this computer back on the previous network, our profile for the target removed if we created it. Never raises."""
        ok, why = True, ""
        if plan.moved:
            ok, why = self._rejoin(plan)
        if plan.created_profile:
            try:
                self.wifi.delete_profile(plan.target_profile)
                plan.created_profile = False
            except LaptopWifiError:
                pass
        self._step(plan, "restore", "done" if ok else "failed", f"back on {plan.previous_ssid!r}" if ok else f"could not return to {plan.previous_ssid!r}: {why}")
        return ok, why

    def commit(self, plan: FollowPlan) -> None:
        """The board is committed on the target: this computer keeps it, and joins it by itself from now on. The previous network's profile is left as it was."""
        if plan.created_profile:
            self.wifi.set_auto_connect(plan.target_profile, True)
        if self.on_commit and plan.target_ip:
            try:
                self.on_commit(plan.target_ip)
            except Exception:                                                  # noqa: BLE001 - a callback must never undo a committed switch
                pass
        self._step(plan, "commit", "done", f"{plan.target_ssid!r} is this computer's network for the board; {plan.previous_ssid!r} was kept")
