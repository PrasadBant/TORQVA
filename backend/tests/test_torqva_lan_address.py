"""The address the board dials and the adapter that carries it (torqva/device/lan_address.py).

The launcher (for the HTTPS gateway) and the backend (for its default URL and the coordinated network switch) call the same resolver, so they cannot name different
addresses. Nothing here reads a real adapter: the Wi-Fi surface and the default route are fakes, and the preference lives in a temporary folder."""
import json

import pytest

from torqva.device import lan_address as la
from torqva.device.laptop_follow import LaptopFollower
from torqva.device.provisioning import ProvisioningError
from test_torqva_laptop_follow import HOME, build


class FakeWifi:
    supported = True

    def __init__(self, addresses):
        self._addresses, self.reads = dict(addresses), 0

    def addresses(self):
        self.reads += 1
        return {k: dict(v) for k, v in self._addresses.items()}


def addr(ip):
    return {"ip": ip, "prefix": 24}


def make(tmp_path, *, adapters=None, route="10.71.51.217", env=None, ttl=10.0, clock=None):
    wifi = FakeWifi(adapters if adapters is not None else {"Wi-Fi": addr("10.71.51.217"), "Wi-Fi 3": addr("10.71.51.194")})
    kw = {"clock": clock} if clock else {}
    return la.LanAddress(tmp_path, wifi=wifi, default_route=lambda: route, env={} if env is None else env, ttl_s=ttl, **kw), wifi


# ------------------------------------------------------------------ the saved choice

def test_the_choice_is_saved_atomically_and_read_back_and_can_be_cleared(tmp_path):
    assert la.load_preferred_adapter(tmp_path, {}) == ""
    path = la.save_preferred_adapter(tmp_path, "Wi-Fi 3", {})
    assert json.loads(path.read_text(encoding="utf-8")) == {"adapter": "Wi-Fi 3"}
    assert not list(tmp_path.glob("*.tmp"))                                   # replaced in one step, no temporary file left
    assert la.load_preferred_adapter(tmp_path, {}) == "Wi-Fi 3"
    assert la.clear_preferred_adapter(tmp_path, {}) is True and la.clear_preferred_adapter(tmp_path, {}) is False
    assert la.load_preferred_adapter(tmp_path, {}) == ""


def test_the_environment_names_the_adapter_and_the_file_location_for_one_run(tmp_path):
    la.save_preferred_adapter(tmp_path, "Wi-Fi", {})
    assert la.load_preferred_adapter(tmp_path, {"TORQVA_LAN_ADAPTER": "Wi-Fi 3"}) == "Wi-Fi 3"          # the name wins over the saved file
    elsewhere = tmp_path / "other" / "choice.json"
    assert la.load_preferred_adapter(tmp_path, {"TORQVA_LAN_ADAPTER_FILE": str(elsewhere)}) == ""        # a different file, not written yet
    la.save_preferred_adapter(tmp_path, "Ethernet", {"TORQVA_LAN_ADAPTER_FILE": str(elsewhere)})
    assert la.load_preferred_adapter(tmp_path, {"TORQVA_LAN_ADAPTER_FILE": str(elsewhere)}) == "Ethernet"


@pytest.mark.parametrize("bad", ["", "   ", "x" * 65, "Wi-Fi\n3", "a\x00b", None, 7])
def test_an_unusable_name_is_never_saved_or_read(tmp_path, bad):
    with pytest.raises(ValueError):
        la.save_preferred_adapter(tmp_path, bad, {})                              # type: ignore[arg-type]
    assert la.clean_name(bad) == ""


def test_a_damaged_preference_file_means_no_choice_not_a_crash(tmp_path):
    for text in ("{not json", "[]", '{"adapter": 5}', '{"adapter": ""}'):
        (tmp_path / la.PREFERENCE_FILE).write_text(text, encoding="utf-8")
        assert la.load_preferred_adapter(tmp_path, {}) == ""


# ------------------------------------------------------------------ the resolution order

def test_the_selected_adapters_current_address_is_used_and_nothing_is_stored(tmp_path):
    la.save_preferred_adapter(tmp_path, "Wi-Fi 3", {})
    lan, wifi = make(tmp_path, ttl=0.0)
    r = lan.resolve()
    assert (r.ip, r.source, r.adapter, r.note) == ("10.71.51.194", "adapter", "Wi-Fi 3", "")
    wifi._addresses["Wi-Fi 3"] = addr("10.71.51.77")                           # a DHCP renewal: the next answer follows it, there is no hard-coded address to go stale
    assert lan.ip() == "10.71.51.77"


def test_without_a_choice_the_default_route_is_used_as_before(tmp_path):
    lan, wifi = make(tmp_path)
    r = lan.resolve()
    assert (r.ip, r.source, r.adapter, r.note) == ("10.71.51.217", "default-route", "", "")
    assert wifi.reads == 0                                                    # no PowerShell round trip when nothing was chosen


def test_an_explicit_address_beats_the_adapter_and_is_never_cached(tmp_path):
    la.save_preferred_adapter(tmp_path, "Wi-Fi 3", {})
    env = {"TORQVA_LAN_HOST": "10.71.51.50"}
    lan, wifi = make(tmp_path, env=env)
    assert (lan.resolve().ip, lan.resolve().source) == ("10.71.51.50", "TORQVA_LAN_HOST")
    env["TORQVA_LAN_HOST"] = "10.71.51.51"
    assert lan.ip() == "10.71.51.51" and wifi.reads == 0


@pytest.mark.parametrize("bad", ["127.0.0.1", "0.0.0.0", "169.254.3.4", "224.0.0.1", "not-an-ip", "10.1.2", "10.71.51.1/24"])
def test_an_explicit_address_that_cannot_work_is_ignored_with_a_reason(tmp_path, bad):
    lan, _ = make(tmp_path, env={"TORQVA_LAN_HOST": bad})
    r = lan.resolve()
    assert r.ip == "10.71.51.217" and r.source == "default-route" and "TORQVA_LAN_HOST" in r.note


def test_a_selected_adapter_that_is_gone_falls_back_visibly_never_silently(tmp_path):
    la.save_preferred_adapter(tmp_path, "Wi-Fi 3", {})
    lan, _ = make(tmp_path, adapters={"Wi-Fi": addr("10.71.51.217")})            # the dongle is unplugged
    r = lan.resolve()
    assert r.ip == "10.71.51.217" and r.source == "default-route" and r.adapter == "Wi-Fi 3"
    assert "Wi-Fi 3" in r.note and "10.71.51.217" in r.note                       # says which adapter was wanted and which address is used instead


def test_a_link_local_address_is_not_an_address_the_board_can_dial(tmp_path):
    la.save_preferred_adapter(tmp_path, "Wi-Fi 3", {})
    lan, _ = make(tmp_path, adapters={"Wi-Fi 3": addr("169.254.8.8")})
    r = lan.resolve()
    assert r.source == "default-route" and r.ip == "10.71.51.217" and "Wi-Fi 3" in r.note


def test_where_adapters_cannot_be_read_the_default_route_is_used_and_it_says_so(tmp_path):
    la.save_preferred_adapter(tmp_path, "Wi-Fi 3", {})
    lan, wifi = make(tmp_path)
    wifi.supported = False
    r = lan.resolve()
    assert r.source == "default-route" and "Windows" in r.note


def test_no_address_at_all_is_an_empty_answer_with_a_failing_exit_code(tmp_path, monkeypatch, capsys):
    lan, _ = make(tmp_path, route="")
    assert lan.resolve().ip == ""
    monkeypatch.setenv("TORQVA_SECRETS_DIR", str(tmp_path))
    monkeypatch.delenv("TORQVA_LAN_HOST", raising=False)
    monkeypatch.setattr("torqva.device.provisioning.detect_lan_ip", lambda: "")
    assert la.main(["resolve", "--json"]) == 1
    assert json.loads(capsys.readouterr().out.strip().splitlines()[-1])["ip"] == ""


def test_the_lookup_is_cached_briefly_and_follows_a_change_of_choice_at_once(tmp_path):
    t = {"now": 0.0}
    la.save_preferred_adapter(tmp_path, "Wi-Fi 3", {})
    lan, wifi = make(tmp_path, ttl=10.0, clock=lambda: t["now"])
    assert lan.ip() == "10.71.51.194" and lan.ip() == "10.71.51.194" and wifi.reads == 1     # the status route is polled: one lookup, not one per poll
    t["now"] = 11.0
    assert lan.ip() == "10.71.51.194" and wifi.reads == 2                                    # expired: looked up again
    la.save_preferred_adapter(tmp_path, "Wi-Fi", {})
    assert lan.ip() == "10.71.51.217"                                                        # another choice is not served from the old cache


def test_the_command_line_refuses_an_adapter_that_has_no_address_unless_forced(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("TORQVA_SECRETS_DIR", str(tmp_path))
    monkeypatch.delenv("TORQVA_LAN_ADAPTER", raising=False)
    monkeypatch.delenv("TORQVA_LAN_ADAPTER_FILE", raising=False)
    monkeypatch.delenv("TORQVA_LAN_HOST", raising=False)
    monkeypatch.setattr("torqva.device.laptop_wifi.LaptopWifi.addresses", lambda self: {"Wi-Fi 3": addr("10.71.51.194")})
    monkeypatch.setattr("torqva.device.laptop_wifi.LaptopWifi.supported", property(lambda self: True))
    assert la.main(["set", "Nope"]) == 2 and la.load_preferred_adapter(tmp_path, {}) == ""      # nothing saved
    assert la.main(["set", "Wi-Fi 3"]) == 0 and la.load_preferred_adapter(tmp_path, {}) == "Wi-Fi 3"
    assert la.main(["set", "Dongle", "--force"]) == 0 and la.load_preferred_adapter(tmp_path, {}) == "Dongle"
    assert la.main(["clear"]) == 0 and la.load_preferred_adapter(tmp_path, {}) == ""
    capsys.readouterr()


# ------------------------------------------------------------------ the backend uses the same answer as the gateway

def test_the_provisioning_status_names_the_address_and_how_it_was_chosen(tmp_path):
    la.save_preferred_adapter(tmp_path / "pref", "Wi-Fi 3", {})
    rig = build(tmp_path)
    lan, _ = make(tmp_path / "pref")
    rig["prov"].lan_ip, rig["prov"].lan_info = lan.ip, lan.public
    s = rig["prov"].status()
    assert s["default_backend_url"] == "https://10.71.51.194:8443"
    assert s["lan_address"] == {"ip": "10.71.51.194", "source": "adapter", "adapter": "Wi-Fi 3", "note": ""}


def test_the_service_gives_the_gateways_address_to_the_provisioner_and_the_follower(tmp_path, monkeypatch):
    from torqva.service import SimulationService
    monkeypatch.setenv("TORQVA_SECRETS_DIR", str(tmp_path))
    monkeypatch.setenv("TORQVA_LAN_HOST", "10.71.51.194")
    monkeypatch.delenv("TORQVA_LAN_ADAPTER", raising=False)
    monkeypatch.setenv("TORQVA_LAN_ADAPTER_FILE", str(tmp_path / "choice.json"))
    la.save_preferred_adapter(tmp_path, "Wi-Fi 3")                              # saved where the service will read it
    svc = SimulationService()
    assert svc.provisioner.lan_ip() == svc.lan_address.ip() == "10.71.51.194"
    assert svc.provisioner.status()["lan_address"]["source"] == "TORQVA_LAN_HOST"
    assert svc.laptop_follower.preferred_adapter() == "Wi-Fi 3"


# ------------------------------------------------------------------ the saved choice breaks a tie between adapters, and only that

def two_adapters(tmp_path, preferred):
    other = {"name": "Wi-Fi", "description": "x", "state": "connected", "ssid": "HomeNet", "profile": "HomeNet", "connected": True, "ipv4": "192.168.1.60", "prefix": 24,
             "category": "Private"}
    rig = build(tmp_path, extra_adapters=[other])
    from torqva.device import pki
    pki.add_gateway_host(rig["secrets"], "192.168.1.60")                        # the certificate names both addresses
    fol = LaptopFollower(rig["laptop"], rig["secrets"], 8443, preferred_adapter=lambda: preferred)
    return rig, fol


SNAP = {"net_info": {"ip": "192.168.1.77"}}                                    # the board, on the same network as both adapters


@pytest.mark.parametrize("chosen", ["Wi-Fi 3", "Wi-Fi"])
def test_two_qualifying_adapters_are_decided_by_the_saved_choice(tmp_path, chosen):
    _, fol = two_adapters(tmp_path, chosen)
    plan = fol.assess(SNAP, "")
    assert plan.follow and plan.adapter == chosen


def test_without_a_saved_choice_two_qualifying_adapters_still_need_a_choice(tmp_path):
    _, fol = two_adapters(tmp_path, "")
    with pytest.raises(ProvisioningError) as e:
        fol.assess(SNAP, "")
    assert e.value.code == "ADAPTER_AMBIGUOUS"


def test_a_saved_choice_that_is_unplugged_does_not_block_a_switch_or_hide_the_ambiguity(tmp_path):
    _, fol = two_adapters(tmp_path, "Gone")
    with pytest.raises(ProvisioningError) as e:
        fol.assess(SNAP, "")
    assert e.value.code == "ADAPTER_AMBIGUOUS"                                   # not ADAPTER_UNKNOWN: the choice is only a tie-breaker
    rig = build(tmp_path / "single")
    single = LaptopFollower(rig["laptop"], rig["secrets"], 8443, preferred_adapter=lambda: "Gone")
    assert single.assess(SNAP, "").adapter == "Wi-Fi 3"                          # one qualifying adapter: used although the saved one is absent


def test_a_request_for_a_named_adapter_beats_the_saved_choice(tmp_path):
    _, fol = two_adapters(tmp_path, "Wi-Fi 3")
    assert fol.assess(SNAP, "", "Wi-Fi").adapter == "Wi-Fi"


def test_the_saved_choice_never_admits_an_adapter_the_certificate_does_not_name(tmp_path):
    rig = build(tmp_path)
    unnamed = {"name": "Wi-Fi", "description": "x", "state": "connected", "ssid": "HomeNet", "profile": "HomeNet", "connected": True, "ipv4": "192.168.1.60", "prefix": 24,
               "category": "Private"}
    rig["laptop"].extra_adapters = [unnamed]                                      # connected and on the board's network, but its address is not on the certificate
    fol = LaptopFollower(rig["laptop"], rig["secrets"], 8443, preferred_adapter=lambda: "Wi-Fi")
    assert fol.assess(SNAP, "").adapter == "Wi-Fi 3"
