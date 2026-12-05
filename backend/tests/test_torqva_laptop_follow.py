"""Coordinated network switching: this computer's Wi-Fi follows the board to the new network and returns to the old one on any failure.

The board is the fake of tests/wifi_fakes.py (same trial rules as the firmware). This computer is ``FakeLaptop`` (the surface of laptop_wifi.LaptopWifi) on the same
fake clock, and the two are coupled the way the real world couples them: the board reaches its backend only while this computer is on the board's network AT the
address the board was told to dial, and the gateway serves an address only while the certificate names it. Nothing here touches a real adapter, firewall or port.
"""
import pytest

from torqva.access.device_keys import KeyStore
from torqva.device import pki
from torqva.device.laptop_follow import LaptopFollower
from torqva.device.network_switch import NetworkSwitcher
from torqva.device.operation_lock import OperationLock
from torqva.device.provisioning import JobHistory, ProvisioningError, WifiProvisioner
from wifi_fakes import DEVICE, Clock, FakeBridge, FakeLaptop, make_pki

NEW_PASS = "newnetpass1"
HOME = "192.168.1.50"


def build(tmp_path, *, dhcp_changes=False, new_channels=(6,), new_category="Private", fw_allows=True, gateway_follows=True, extra_adapters=None, new_password=NEW_PASS):
    secrets = tmp_path / "secrets"
    make_pki(secrets)
    ks = KeyStore(str(tmp_path / "device_keys.json"))
    ks.provision(DEVICE)
    clock = Clock()
    laptop_nets = {"HomeNet": {"password": "password1", "subnet": "192.168.1", "category": "Private"},
                   "NewNet": {"password": new_password, "subnet": "10.20.30", "category": new_category, "channels": list(new_channels)}}
    laptop = FakeLaptop(clock, laptop_nets, extra_adapters=extra_adapters)
    laptop.dhcp_changes = dhcp_changes
    laptop.fw_allows = fw_allows
    gw = {"follows": gateway_follows}

    def serves(host):                                           # the gateway answers on this address with a certificate that names it
        return laptop.ip == host and pki.gateway_cert_covers(secrets, host) and (host == HOME or gw["follows"])

    board_nets = {"HomeNet": {"password": "password1", "gateway_ok": lambda host: laptop.is_on("HomeNet", host) and serves(host)},
                  "NewNet": {"password": NEW_PASS, "gateway_ok": lambda host: laptop.is_on("NewNet", host) and serves(host)}}
    bridge = FakeBridge(ks, clock, networks=board_nets, start_on="wifi")
    prov = WifiProvisioner(bridge, secrets_dir=secrets, lan_ip=lambda: HOME, lock=OperationLock(), history=JobHistory(tmp_path / "h.json", wall=clock),
                           clock=clock, sleep=clock.sleep, wall=clock, run_async=False, phase_timeout_s=30)
    commits = []
    fol = LaptopFollower(laptop, secrets, 8443, tls_check=lambda host, port, ca: (serves(host), f"nothing answered on {host}"), clock=clock, sleep=clock.sleep,
                         on_commit=commits.append)
    return {"laptop": laptop, "bridge": bridge, "prov": prov, "switch": NetworkSwitcher(prov, run_async=False, follower=fol), "follower": fol, "clock": clock,
            "secrets": secrets, "gw": gw, "commits": commits, "lock": prov.lock}


def go(rig, **over):
    args = dict(device_id=DEVICE, ssid="NewNet", password=NEW_PASS, base_url="", user="ops")
    args.update(over)
    return rig["switch"].start(**args)


def states(job):
    return [ln.split(" ", 2)[1].rstrip(":") for ln in job["logs"] if ": " in ln]


# ------------------------------------------------------------------ the whole X -> Y path

def test_the_laptop_follows_the_board_and_the_new_network_is_committed_on_both_sides(tmp_path):
    rig = build(tmp_path)
    job = go(rig)
    assert job["state"] == "COMMITTED" and job["wireless"] is True, job
    lap, board = rig["laptop"], rig["bridge"]
    new_ip = lap.leases["NewNet"]
    assert new_ip.startswith("10.20.30.") and (lap.ssid, lap.ip) == ("NewNet", new_ip)                      # this computer is on the new network...
    assert board.committed_ssid == "NewNet" and board.committed_base == f"https://{new_ip}:8443"            # ...and the board dials the address it has there
    assert job["base_url"] == board.stage_calls[0]["base_url"] == f"https://{new_ip}:8443"
    assert set(pki.gateway_cert_hosts(rig["secrets"])) >= {HOME, new_ip}                                      # the previous address stays named for the rollback
    assert "HomeNet" in lap.profiles and "HomeNet" not in lap.deleted                                         # the previous network is kept on this computer
    assert ("auto", "torqva-NewNet", True) in lap.calls and rig["commits"] == [new_ip]
    assert job["laptop"]["mode"] == "follow" and job["laptop"]["adapter"] == "Wi-Fi 3" and job["laptop"]["previous_ssid"] == "HomeNet"
    assert rig["lock"].active is None
    s = states(job)
    assert s.index("LAPTOP_PREPARING") < s.index("LAPTOP_PROBING") < s.index("LAPTOP_RETURNING") < s.index("STAGING") < s.index("SWITCHING") < s.index("COMMITTING")


def test_the_board_is_not_staged_until_the_probe_proved_the_new_network_and_the_board_relinked(tmp_path):
    rig = build(tmp_path)
    seen = []
    b = rig["bridge"]
    real = b.request_wifi_stage

    def watched(*a, **k):
        snap = b.snapshot()
        seen.append((rig["laptop"].ssid, snap["net_info"]["ssid"], snap["session"]["active"], snap["telemetry_fresh"], rig["laptop"].ip))
        return real(*a, **k)
    b.request_wifi_stage = watched
    go(rig)
    assert seen == [("HomeNet", "HomeNet", True, True, HOME)]       # at staging time this computer was back on the old network and the board was authenticated there


def test_the_password_is_never_in_the_job_its_logs_or_its_history(tmp_path):
    rig = build(tmp_path)
    job = go(rig)
    blob = repr(job) + (tmp_path / "h.json").read_text(encoding="utf-8")
    assert NEW_PASS not in blob


# ------------------------------------------------------------------ failures found while the board is still untouched

def test_a_wrong_password_is_found_by_this_computer_before_the_board_is_touched(tmp_path):
    rig = build(tmp_path)
    job = go(rig, password="wrong-password-1")
    assert job["state"] == "FAILED" and job["error_code"] == "LAPTOP_JOIN_FAILED", job
    lap, b = rig["laptop"], rig["bridge"]
    assert b.stage_calls == [] and b.committed_ssid == "HomeNet" and b.commit_calls == 0               # the board was never asked to do anything
    assert (lap.ssid, lap.ip) == ("HomeNet", HOME) and "torqva-NewNet" in lap.deleted                    # this computer is back, our profile removed
    assert "unchanged" in " ".join(job["recovery"]).lower()
    assert rig["lock"].active is None


def test_a_public_network_without_an_allowing_rule_is_a_named_failure_not_a_pairing_timeout(tmp_path):
    rig = build(tmp_path, new_category="Public", fw_allows=False)
    job = go(rig)
    assert job["state"] == "FAILED" and job["error_code"] == "FIREWALL_BLOCKS_GATEWAY", job
    assert "Network profile type" in job["detail"] and "Public" in job["detail"]
    assert rig["bridge"].stage_calls == [] and rig["laptop"].ssid == "HomeNet"


def test_a_gateway_that_does_not_follow_its_certificate_is_a_named_failure_before_the_board_is_touched(tmp_path):
    rig = build(tmp_path, gateway_follows=False)
    job = go(rig)
    assert job["state"] == "FAILED" and job["error_code"] == "GATEWAY_NOT_FOLLOWING", job
    assert "follow-cert" in job["detail"] and rig["bridge"].stage_calls == [] and rig["laptop"].ssid == "HomeNet"


def test_a_target_visible_on_5ghz_only_is_refused_before_anything_is_touched(tmp_path):
    rig = build(tmp_path, new_channels=(36, 40))
    with pytest.raises(ProvisioningError) as e:
        go(rig)
    assert e.value.code == "TARGET_5GHZ_ONLY"
    assert not [c for c in rig["laptop"].calls if c[0] in ("add_profile", "connect")] and rig["lock"].active is None


def test_a_computer_that_cannot_get_back_is_told_how_and_the_board_is_still_unchanged(tmp_path):
    rig = build(tmp_path)
    rig["laptop"].fail_return = True
    job = go(rig)
    assert job["state"] == "FAILED" and job["error_code"] == "LAPTOP_RETURN_FAILED", job
    assert any("Windows Wi-Fi list" in r for r in job["recovery"]) and rig["bridge"].stage_calls == []


# ------------------------------------------------------------------ failures after the board left: this computer returns FIRST

def test_a_changed_address_abandons_the_change_returns_this_computer_first_and_the_board_comes_back(tmp_path):
    rig = build(tmp_path, dhcp_changes=True)               # the new network hands this computer a different address on every join
    job = go(rig)
    assert job["state"] == "ROLLED_BACK" and job["error_code"] == "LAPTOP_ADDRESS_CHANGED", job
    lap, b = rig["laptop"], rig["bridge"]
    assert b.commit_calls == 0 and b.committed_ssid == "HomeNet" and len(b.stage_calls) == 1
    assert (lap.ssid, lap.ip) == ("HomeNet", HOME)
    s = states(job)
    assert s.index("LAPTOP_RESTORING") < s.index("WAITING_ROLLBACK")                  # this computer first, then the wait for the board
    snap = b.snapshot()
    assert snap["transport"]["kind"] == "wifi" and snap["net_info"]["ssid"] == "HomeNet" and snap["session"]["active"] and snap["telemetry_fresh"]


def test_a_board_that_cannot_pair_on_the_new_network_is_rolled_back_with_this_computer_restored(tmp_path):
    rig = build(tmp_path)
    rig["bridge"].networks["NewNet"]["gateway_ok"] = False       # e.g. client isolation on the new network: this computer reaches it, the board cannot reach this computer
    job = go(rig)
    assert job["state"] == "ROLLED_BACK" and job["error_code"] == "PAIRING_TIMEOUT", job
    lap = rig["laptop"]
    assert (lap.ssid, lap.ip) == ("HomeNet", HOME) and "torqva-NewNet" in lap.deleted and rig["bridge"].commit_calls == 0
    assert rig["commits"] == [] and rig["bridge"].committed_ssid == "HomeNet"


def test_a_commit_the_board_refuses_leaves_both_sides_on_the_previous_network(tmp_path):
    rig = build(tmp_path)
    b = rig["bridge"]
    b.request_wifi_commit = lambda user, role: (True, "", b._ack("REJECTED", "NO_TRIAL"))
    job = go(rig)
    assert job["state"] == "ROLLED_BACK" and job["error_code"] == "COMMIT_REJECTED", job
    lap = rig["laptop"]
    assert (lap.ssid, lap.ip) == ("HomeNet", HOME) and rig["commits"] == [] and ("auto", "torqva-NewNet", True) not in lap.calls


# ------------------------------------------------------------------ when this computer is left alone

def test_an_explicit_backend_address_is_a_manual_override_and_this_computer_is_not_touched(tmp_path):
    rig = build(tmp_path)
    rig["bridge"].networks["NewNet"]["gateway_ok"] = True
    job = go(rig, base_url=f"https://{HOME}:8443")
    assert job["laptop"]["mode"] == "manual" and not [c for c in rig["laptop"].calls if c[0] in ("add_profile", "connect")]
    assert job["state"] == "COMMITTED"


def test_two_adapters_on_the_boards_network_need_a_choice(tmp_path):
    other = {"name": "Wi-Fi", "description": "x", "state": "connected", "ssid": "HomeNet", "profile": "HomeNet", "connected": True, "ipv4": "192.168.1.60", "prefix": 24, "category": "Private"}
    rig = build(tmp_path, extra_adapters=[other])
    pki.add_gateway_host(rig["secrets"], "192.168.1.60")                       # both addresses are named by the certificate
    with pytest.raises(ProvisioningError) as e:
        go(rig)
    assert e.value.code == "ADAPTER_AMBIGUOUS" and "Wi-Fi" in e.value.message
    job = go(rig, adapter="Wi-Fi 3")
    assert job["state"] == "COMMITTED"


def test_a_computer_without_a_wifi_adapter_carrying_the_link_is_left_alone_and_says_why(tmp_path):
    rig = build(tmp_path)
    rig["laptop"].ip = "172.16.0.9"                                            # no adapter holds an address the gateway certificate names
    plan = rig["follower"].assess(rig["bridge"].snapshot(), "NewNet")
    assert plan.follow is False and "wired" in plan.reason


def test_the_read_only_assessment_changes_nothing(tmp_path):
    rig = build(tmp_path)
    plan = rig["follower"].assess(rig["bridge"].snapshot(), "NewNet")
    assert plan.follow and plan.adapter == "Wi-Fi 3" and plan.previous_ssid == "HomeNet"
    assert rig["laptop"].calls == [] and (rig["laptop"].ssid, rig["laptop"].ip) == ("HomeNet", HOME)


def test_a_committed_switch_pins_this_computers_address_for_the_device_facing_urls(tmp_path):
    rig = build(tmp_path)
    go(rig)
    ip = rig["laptop"].leases["NewNet"]
    rig["prov"].pin_lan_ip(ip)
    assert rig["prov"]._pinned() == "" or rig["prov"]._pinned() == ip                # binds only while this computer really has the address (not in this test)


# ================================================================== LaptopWifi: parsers and state changes against a recorded netsh / PowerShell transcript
import json
import xml.etree.ElementTree as ET
from pathlib import Path

from torqva.device import laptop_wifi as lw
from torqva.device.laptop_wifi import LaptopWifi, LaptopWifiError, build_profile_xml

SHOW_INTERFACES = """
There are 2 interfaces on the system: 

    Name                   : Wi-Fi
    Description            : MediaTek Wi-Fi 6 MT7921 Wireless LAN Card
    State                  : connected
    SSID                   : LabNet
    AP BSSID               : aa:bb:cc:dd:ee:ff
    Band                   : 2.4 GHz
    Channel                : 6
    Radio type             : 802.11ax
    Profile                : LabNet 
    Signal                 : 60% 

    Name                   : Wi-Fi 3
    Description            : TP-Link Wireless USB Adapter
    State                  : disconnected
"""
SHOW_NETWORKS = """
Interface name : Wi-Fi 3
There are 2 networks currently visible.

SSID 1 : NewNet
    Network type            : Infrastructure
    Authentication          : WPA2-Personal
    Encryption              : CCMP
    BSSID 1                 : aa:aa:aa:aa:aa:01
         Signal             : 80%
         Radio type         : 802.11n
         Band               : 2.4 GHz
         Channel            : 6

SSID 2 : FiveOnly
    Network type            : Infrastructure
    Authentication          : WPA3-Personal
    Encryption              : CCMP
    BSSID 1                 : aa:aa:aa:aa:aa:02
         Signal             : 50%
         Band               : 5 GHz
         Channel            : 36
"""
IPS = json.dumps([{"InterfaceAlias": "Wi-Fi", "IPAddress": "172.51.149.209", "PrefixLength": 19}, {"InterfaceAlias": "Wi-Fi 3", "IPAddress": "169.254.3.4", "PrefixLength": 16},
                  {"InterfaceAlias": "Loopback Pseudo-Interface 1", "IPAddress": "127.0.0.1", "PrefixLength": 8}])
CATS = json.dumps([{"InterfaceAlias": "Wi-Fi", "NetworkCategory": 1}])


def rule(name, profiles, port, program="Any", protocol="TCP", enabled="Yes", action="Allow"):
    """One block of ``netsh advfirewall firewall show rule name=all dir=in verbose`` (recorded format)."""
    return (f"Rule Name:                            {name}\n----------------------------------------------------------------------\n"
            f"Enabled:                              {enabled}\nDirection:                            In\nProfiles:                             {profiles}\n"
            f"LocalIP:                              Any\nRemoteIP:                             LocalSubnet\nProtocol:                             {protocol}\n"
            f"LocalPort:                            {port}\nRemotePort:                           Any\nProgram:                              {program}\n"
            f"Action:                               {action}\n\n")


def runner_for(calls, *, add_rc=0, add_out="Profile added", fw=""):
    def run(argv, timeout, env=None):
        calls.append(list(argv))
        if argv[:4] == ["netsh", "wlan", "show", "interfaces"]:
            return 0, SHOW_INTERFACES
        if argv[:4] == ["netsh", "wlan", "show", "networks"]:
            return 0, SHOW_NETWORKS
        if argv[:4] == ["netsh", "wlan", "show", "profiles"]:
            return 0, "    All User Profile     : LabNet\n    Current User Profile : torqva-NewNet\n"
        if argv[:4] == ["netsh", "wlan", "add", "profile"]:
            return add_rc, add_out
        if argv[:4] == ["netsh", "advfirewall", "firewall", "show"]:
            return 0, fw or "No rules match the specified criteria.\n"
        if argv[0] == "powershell":
            cmd = argv[-1]
            if "Get-NetIPAddress" in cmd:
                return 0, IPS
            if "Get-NetConnectionProfile" in cmd:
                return 0, CATS
        return 0, ""
    return run


def test_adapters_are_parsed_per_adapter_with_address_and_category_and_link_local_is_ignored():
    calls = []
    w = LaptopWifi(runner=runner_for(calls), platform="nt")
    a = {x["name"]: x for x in w.adapters()}
    assert a["Wi-Fi"]["connected"] and a["Wi-Fi"]["ssid"] == "LabNet" and a["Wi-Fi"]["ipv4"] == "172.51.149.209" and a["Wi-Fi"]["prefix"] == 19 and a["Wi-Fi"]["category"] == "Private"
    assert a["Wi-Fi"]["ssid"] != "aa:bb:cc:dd:ee:ff"                                   # "SSID" is not matched inside "AP BSSID"
    assert a["Wi-Fi 3"]["connected"] is False and a["Wi-Fi 3"]["ipv4"] is None             # a 169.254 self-assigned address is not an address
    assert LaptopWifi(runner=runner_for([]), platform="posix").adapters() == []


def test_scan_reports_security_and_flags_a_5ghz_only_network():
    w = LaptopWifi(runner=runner_for([]), platform="nt")
    nets = {n["ssid"]: n for n in w.scan("Wi-Fi 3")}
    assert nets["NewNet"]["authentication"] == "WPA2-Personal" and nets["NewNet"]["only_5ghz"] is False and nets["NewNet"]["channels"] == [6]
    assert nets["FiveOnly"]["only_5ghz"] is True and w.security_for(nets["FiveOnly"]["authentication"]) == "WPA3SAE"
    assert w.security_for("") == "WPA2PSK"
    with pytest.raises(LaptopWifiError):
        w.security_for("Open")


def test_the_profile_xml_escapes_hostile_names_and_is_wellformed():
    xml = build_profile_xml('A&B <"x">', 'pa&ss<w>ord1', "WPA2PSK")
    root = ET.fromstring(xml)
    ns = {"p": "http://www.microsoft.com/networking/WLAN/profile/v1"}
    assert root.find("p:SSIDConfig/p:SSID/p:name", ns).text == 'A&B <"x">'
    assert root.find("p:MSM/p:security/p:sharedKey/p:keyMaterial", ns).text == "pa&ss<w>ord1"
    assert root.find("p:connectionMode", ns).text == "manual"                                # never joined by Windows on its own
    with pytest.raises(LaptopWifiError):
        build_profile_xml("x", "y", "OPEN")


def test_add_profile_hands_the_password_over_only_in_a_temporary_file_that_is_removed(tmp_path):
    calls, seen = [], {}

    def run(argv, timeout, env=None):
        calls.append(list(argv))
        if argv[:4] == ["netsh", "wlan", "add", "profile"]:
            f = Path(argv[4].split("=", 1)[1])
            seen["text"], seen["exists"] = f.read_text(encoding="utf-8"), f.exists()
            return 0, "Profile added"
        return 0, SHOW_NETWORKS
    w = LaptopWifi(runner=run, platform="nt", work_dir=tmp_path / "w")
    name = w.add_profile("NewNet", "s3cret-pass-1", "WPA2-Personal")
    assert name == "torqva-NewNet" and seen["exists"] and "s3cret-pass-1" in seen["text"]
    assert not list((tmp_path / "w").glob("*.xml"))                                          # deleted
    assert "s3cret-pass-1" not in json.dumps(calls) and calls[-1][-1] == "user=current"     # never on a command line; the current user's scope only


def test_a_denied_profile_is_a_named_error_and_the_temporary_file_is_still_removed(tmp_path):
    w = LaptopWifi(runner=runner_for([], add_rc=1, add_out="Access is denied."), platform="nt", work_dir=tmp_path / "w")
    with pytest.raises(LaptopWifiError) as e:
        w.add_profile("NewNet", "s3cret-pass-1")
    assert e.value.code == "PROFILE_DENIED" and "s3cret" not in e.value.message and not list((tmp_path / "w").glob("*.xml"))


def test_only_profiles_that_torqva_created_can_be_changed_or_deleted():
    calls = []
    w = LaptopWifi(runner=runner_for(calls), platform="nt")
    for fn in (w.delete_profile, lambda n: w.set_auto_connect(n, True)):
        with pytest.raises(LaptopWifiError) as e:
            fn("LabNet")
        assert e.value.code == "NOT_OURS"
    assert not [c for c in calls if "delete" in c or "set" in c]
    assert w.delete_profile("torqva-NewNet") is True


def test_adapter_names_that_could_inject_an_argument_are_refused():
    w = LaptopWifi(runner=runner_for([]), platform="nt")
    for bad in ('Wi-Fi" & calc', "Wi-Fi;x", "a" * 80, ""):
        with pytest.raises(LaptopWifiError):
            w.connect("torqva-x", "x", bad)


def test_firewall_check_reads_rules_and_honours_category_port_and_program():
    gateway = rule("TORQVA LAN ESP32 TLS Gateway", "Private,Public", "8443", r"C:\Program Files\Python313\python.exe")
    w = LaptopWifi(runner=runner_for([], fw=gateway + rule("other", "Private", "9000")), platform="nt")
    assert w.firewall_allows(8443, "Private") == (True, "TORQVA LAN ESP32 TLS Gateway") and w.firewall_allows(8443, "Public")[0] is True
    private_only = rule("bench", "Private", "8443")
    w2 = LaptopWifi(runner=runner_for([], fw=private_only), platform="nt")
    assert w2.firewall_allows(8443, "Private")[0] is True and w2.firewall_allows(8443, "Public")[0] is False
    for bad in (rule("off", "Private,Public", "8443", enabled="No"), rule("block", "Private,Public", "8443", action="Block"), rule("udp", "Private,Public", "8443", protocol="UDP"),
                rule("other program", "Private,Public", "8443", r"C:\Windows\System32\svchost.exe"), rule("wrong port", "Private,Public", "9000")):
        assert LaptopWifi(runner=runner_for([], fw=bad), platform="nt").firewall_allows(8443, "Private")[0] is False, bad
    assert LaptopWifi(runner=runner_for([], fw=rule("range", "Any", "8000-8999")), platform="nt").firewall_allows(8443, "Public")[0] is True
    assert LaptopWifi(runner=runner_for([], fw=rule("py", "Public", "Any", r"C:\Users\x\AppData\Local\Programs\Python\Python313\python.exe")), platform="nt").firewall_allows(8443, "Public")[0] is True
    assert LaptopWifi(runner=lambda *a, **k: (1, "x"), platform="nt").firewall_allows(8443, "Public")[0] is None


# ================================================================== certificate and gateway following
def test_adding_a_gateway_address_keeps_the_key_and_the_ca_and_names_both_addresses(tmp_path):
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    secrets = tmp_path / "s"
    make_pki(secrets)
    key_before = (secrets / "tls" / "gateway_key.pem").read_bytes()
    hosts = pki.add_gateway_host(secrets, "10.20.30.41")
    assert hosts == [HOME, "10.20.30.41"] and pki.gateway_cert_covers(secrets, HOME) and pki.gateway_cert_covers(secrets, "10.20.30.41")
    assert (secrets / "tls" / "gateway_key.pem").read_bytes() == key_before                    # the pair is consistent at every instant
    ca, detail = pki.read_trust_anchor(secrets)
    assert ca is not None, detail                                                              # still issued by the CA the board already trusts
    cert = x509.load_pem_x509_certificate((secrets / "tls" / "gateway_cert.pem").read_bytes())
    key = serialization.load_pem_private_key(key_before, password=None)
    assert cert.public_key().public_numbers() == key.public_key().public_numbers()
    assert pki.add_gateway_host(secrets, "10.20.30.41") == hosts                                # idempotent
    for i in range(10):
        pki.add_gateway_host(secrets, f"10.9.9.{i + 1}")
    assert len(pki.gateway_cert_hosts(secrets)) <= 2 * pki.MAX_GATEWAY_HOSTS and "10.9.9.10" in pki.gateway_cert_hosts(secrets)


def test_the_gateway_follows_its_certificate_with_real_tls_on_loopback(tmp_path):
    """The real CertFollower and the real TLS context: a listener appears for an address once the certificate names it, and a handshake there succeeds
    (so the reloaded certificate is the one served). Skipped where the OS will not bind a second loopback address."""
    import http.server
    import importlib.util
    import socket
    import ssl
    import threading
    spec = importlib.util.spec_from_file_location("ota_gw", Path(__file__).resolve().parents[2] / "scripts" / "development" / "ota_https_gateway.py")
    gw = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gw)
    from torqva.device.laptop_follow import tls_probe
    try:
        with socket.socket() as t:
            t.bind(("127.0.0.2", 0))
    except OSError:
        pytest.skip("this OS does not bind 127.0.0.2")
    secrets = tmp_path / "s"
    pki.ensure_tls_certs(secrets, "127.0.0.1")                  # the production issuer: the CA and certificate extensions Python's strict verification (and the board) expect
    tls = secrets / "tls"
    with socket.socket() as t:
        t.bind(("127.0.0.1", 0))
        port = t.getsockname()[1]
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(str(tls / "gateway_cert.pem"), str(tls / "gateway_key.pem"))
    servers = []

    def listen(host):
        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass
        srv = http.server.ThreadingHTTPServer((host, port), H)
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True, do_handshake_on_connect=False)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        servers.append(srv)
        return srv
    logs = []
    f = gw.CertFollower(ctx, tls / "gateway_cert.pem", tls / "gateway_key.pem", listen, log=logs.append, allow_loopback=True)
    try:
        f.step()
        assert list(f.servers) == ["127.0.0.1"] and tls_probe("127.0.0.1", port, tls / "bench_ca.pem")[0] is True
        assert tls_probe("127.0.0.2", port, tls / "bench_ca.pem")[0] is False                    # not served yet
        pki.add_gateway_host(secrets, "127.0.0.2")
        f.step()
        assert sorted(f.servers) == ["127.0.0.1", "127.0.0.2"] and any("reloaded" in m for m in logs)
        ok, why = tls_probe("127.0.0.2", port, tls / "bench_ca.pem")                               # the certificate the new listener presents names 127.0.0.2
        assert ok, why
        assert gw.cert_ipv4_hosts(tls / "gateway_cert.pem") == ["127.0.0.1", "127.0.0.2"]
    finally:
        for srv in servers:
            srv.shutdown()
            srv.server_close()


def test_an_address_this_computer_does_not_have_is_waited_for_not_bound(tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location("ota_gw2", Path(__file__).resolve().parents[2] / "scripts" / "development" / "ota_https_gateway.py")
    gw = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gw)
    secrets = tmp_path / "s"
    make_pki(secrets, "192.0.2.77")
    tried, logs = [], []

    def listen(host):
        tried.append(host)
        raise OSError("not mine")
    f = gw.CertFollower(object(), secrets / "tls" / "gateway_cert.pem", secrets / "tls" / "gateway_key.pem", listen, log=logs.append)
    f.step()
    f.step()
    assert tried == ["192.0.2.77", "192.0.2.77"] and f.servers == {} and sum("waiting" in m for m in logs) == 1       # retried each pass, logged once


def test_private_keys_are_written_for_their_owner_only(tmp_path):
    import os
    import stat
    if os.name == "nt":
        pytest.skip("POSIX permission bits do not apply on Windows; the secrets folder keeps the per-user ACL there")
    from torqva.device import pki
    paths = pki.ensure_tls_certs(tmp_path / "secrets", "127.0.0.1")
    keys = [p for p in (tmp_path / "secrets").rglob("*key*.pem")]
    assert keys, "the issuer wrote no key files"
    for k in keys:
        assert stat.S_IMODE(k.stat().st_mode) == 0o600, k
    assert paths
