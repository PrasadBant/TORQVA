"""The device-facing OTA address: the gateway address the provisioner resolves now, or an operator's explicit TORQVA_OTA_PUBLIC_BASE_URL that is reported when stale.

The board does not take this value: its OTA request carries only the release id, the version and a token, and it downloads from the base address stored in its own NVS.
The backend's address is its statement of where the routes are served, so a wrong one must be said out loud, and must block a deployment when it can only be wrong.
Nothing here reads a real adapter or opens a connection: the adapters and the TLS probe are fakes."""
import json
import threading
import time

import pytest

from torqva.device import lan_address as la
from torqva.device.firmware.firmware import FirmwareManager

STALE = "https://10.177.25.194:8443"          # the address another network once gave this computer


class FakeWifi:
    supported = True

    def __init__(self, addresses):
        self._addresses, self.reads = addresses, 0

    def addresses(self):
        self.reads += 1
        return self._addresses


HOTSPOT = {"Wi-Fi": {"ip": "10.71.51.217", "prefix": 24}, "Wi-Fi 3": {"ip": "10.71.51.194", "prefix": 24}}


def ca_in(tmp_path):
    tls = tmp_path / "tls"
    tls.mkdir(exist_ok=True)
    (tls / "bench_ca.pem").write_text("-----BEGIN CERTIFICATE-----\n-----END CERTIFICATE-----\n")
    return tmp_path


def check(tmp_path, *, adapters=None, probe=None, ttl=30.0, clock=None, background=False):
    calls = []

    def fake(host, port, ca):
        calls.append((host, port))
        return (True, "") if probe is None else probe(host, port, ca)
    kw = {"clock": clock} if clock else {}
    c = la.OverrideCheck(FakeWifi(HOTSPOT if adapters is None else adapters), ca_in(tmp_path), probe=fake, ttl_s=ttl, background=background, **kw)
    c.calls = calls
    return c


def manager(tmp_path, *, override="", provider=None, chk=None):
    return FirmwareManager(None, root=str(tmp_path / "fw"), public_key="", base_url=override, base_url_provider=provider, override_check=chk)


# ------------------------------------------------------------------ the automatic address

def test_without_an_override_the_address_is_the_gateway_address_resolved_now(tmp_path):
    now = {"url": "https://10.71.51.194:8443"}
    fm = manager(tmp_path, provider=lambda: now["url"])
    assert fm.base_url == "https://10.71.51.194:8443" and fm.base_url_source == "gateway"
    now["url"] = "https://192.168.9.20:8443"                                    # the adapter's address changed: the next answer follows it, nothing was written down
    assert fm.base_url == "https://192.168.9.20:8443"
    c = fm.config()
    assert c["device_url"] == "https://192.168.9.20:8443" and c["device_url_source"] == "gateway" and c["device_url_problem"] == ""


def test_an_explicit_override_wins_and_is_reported_as_one(tmp_path):
    fm = manager(tmp_path, override="https://ota.example.org", provider=lambda: "https://10.71.51.194:8443")
    assert fm.base_url == "https://ota.example.org" and fm.base_url_source == "override"
    assert fm.config()["device_url_source"] == "override"
    fm.base_url = ""                                                             # clearing it returns to the automatic address
    assert fm.base_url == "https://10.71.51.194:8443" and fm.base_url_source == "gateway"


def test_when_no_address_can_be_found_the_problem_says_what_to_do(tmp_path):
    fm = manager(tmp_path, provider=lambda: "")
    assert fm.base_url == "" and "TORQVA_OTA_PUBLIC_BASE_URL" in fm.base_url_problem() and fm.config()["device_url"] is None
    assert manager(tmp_path).base_url_source == "none"


@pytest.mark.parametrize("url,why", [("http://10.71.51.194:8443", "https"), ("https://127.0.0.1:8443", "reachable"), ("https://localhost", "reachable")])
def test_the_existing_url_rules_still_apply_to_the_automatic_and_explicit_address(tmp_path, url, why):
    assert why in manager(tmp_path, override=url).base_url_problem()
    assert why in manager(tmp_path, provider=lambda: url).base_url_problem()


# ------------------------------------------------------------------ an override that cannot work is reported

def test_a_private_address_on_none_of_our_networks_is_stale_and_blocks_a_deployment(tmp_path):
    fm = manager(tmp_path, override=STALE, chk=check(tmp_path))
    problem = fm.base_url_problem()
    assert "10.177.25.194" in problem and "10.71.51.0/24" in problem and "TORQVA_OTA_PUBLIC_BASE_URL" in problem
    assert problem in fm.eligibility(None)                                       # the same reasons that already block a missing or localhost address
    c = fm.config()
    assert c["device_url_source"] == "override" and c["device_url_problem"] == problem


@pytest.mark.parametrize("url", ["https://ota.example.org", "https://ota.bench.lan:8443", "https://203.0.113.9:8443", "https://10.71.51.50:8443", "https://10.71.51.194:8443"])
def test_a_host_name_a_public_address_or_an_address_on_one_of_our_networks_is_never_stale(tmp_path, url):
    assert manager(tmp_path, override=url, chk=check(tmp_path)).base_url_problem() == ""


def test_when_our_networks_cannot_be_read_nothing_is_called_stale(tmp_path):
    chk = check(tmp_path)
    chk.wifi.supported = False
    assert manager(tmp_path, override=STALE, chk=chk).base_url_problem() == ""


def test_the_automatic_address_is_never_judged_stale(tmp_path):
    fm = manager(tmp_path, provider=lambda: STALE, chk=check(tmp_path))          # even if it looked foreign, it is this computer's own answer
    assert fm.base_url_problem() == ""


def test_an_unreachable_address_is_a_warning_not_a_block(tmp_path):
    chk = check(tmp_path, probe=lambda h, p, ca: (False, f"nothing answered on {h}:{p} (TimeoutError)"))
    fm = manager(tmp_path, override="https://ota.example.org", chk=chk)
    assert fm.base_url_problem() == ""                                           # an external deployment may be reachable by the board and not by this computer
    c = fm.config()
    assert c["device_url_checked"] is True and "not reachable from this computer" in c["device_url_warning"] and "TimeoutError" in c["device_url_warning"]


def test_the_warning_also_covers_the_automatic_address_so_a_stopped_gateway_is_seen(tmp_path):
    chk = check(tmp_path, probe=lambda h, p, ca: (False, "the gateway's certificate does not satisfy the board's check (x)"))
    c = manager(tmp_path, provider=lambda: "https://10.71.51.194:8443", chk=chk).config()
    assert c["device_url_source"] == "gateway" and "certificate" in c["device_url_warning"]


def test_a_missing_bench_ca_is_reported_instead_of_probing_without_verification(tmp_path):
    chk = la.OverrideCheck(FakeWifi(HOTSPOT), tmp_path / "empty", probe=lambda *a: pytest.fail("never probe without the CA"), background=False)
    assert "bench CA" in chk("https://ota.example.org")["warning"]


def test_the_probe_is_remembered_and_repeated_only_after_its_time(tmp_path):
    t = {"now": 0.0}
    chk = check(tmp_path, ttl=30.0, clock=lambda: t["now"])
    for _ in range(5):
        chk("https://ota.example.org")
    assert len(chk.calls) == 1
    t["now"] = 31.0
    chk("https://ota.example.org")
    assert len(chk.calls) == 2


def test_the_networks_are_looked_up_once_per_window_not_once_per_release(tmp_path):
    chk = check(tmp_path)
    for _ in range(20):
        chk("https://10.177.25.194:8443")
    assert chk.wifi.reads == 1


def test_the_background_probe_never_makes_the_status_wait(tmp_path):
    release = threading.Event()
    chk = check(tmp_path, probe=lambda h, p, ca: (release.wait(10), "slow")[0:1] + ("",), background=True)
    t0 = time.monotonic()
    first = chk("https://ota.example.org")
    assert time.monotonic() - t0 < 1.0 and first["checked"] is False and first["warning"] == ""        # unchecked, answered at once
    release.set()
    deadline = time.monotonic() + 5
    while not chk("https://ota.example.org")["checked"] and time.monotonic() < deadline:
        time.sleep(0.05)
    assert chk("https://ota.example.org")["checked"] is True


def test_the_override_is_judged_by_its_host_and_port(tmp_path):
    chk = check(tmp_path)
    chk("https://ota.example.org:9443/path")
    assert chk.calls == [("ota.example.org", 9443)]
    assert chk("not a url")["checked"] is False and chk("")["stale"] == ""


# ------------------------------------------------------------------ the launcher's start-up report

def test_the_launcher_hears_about_a_stale_override_at_start_up(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("TORQVA_SECRETS_DIR", str(tmp_path))
    monkeypatch.setenv("TORQVA_OTA_PUBLIC_BASE_URL", STALE)
    monkeypatch.setenv("TORQVA_LAN_HOST", "10.71.51.194")
    ca_in(tmp_path)
    monkeypatch.setattr("torqva.device.laptop_wifi.LaptopWifi.addresses", lambda self: HOTSPOT)
    monkeypatch.setattr("torqva.device.laptop_wifi.LaptopWifi.supported", property(lambda self: True))
    monkeypatch.setattr("torqva.device.laptop_follow.tls_probe", lambda h, p, ca, timeout=3.0: (False, "nothing answered"))
    assert la.main(["resolve", "--json"]) == 0
    cap = capsys.readouterr()
    out = json.loads(cap.out.strip().splitlines()[-1])
    assert out["ip"] == "10.71.51.194" and out["ota_override"]["url"] == STALE and "not on" in out["ota_override"]["stale"]
    assert "TORQVA_OTA_PUBLIC_BASE_URL" in cap.err and "10.177.25.194" in cap.err


def test_without_an_override_the_start_up_report_has_nothing_to_say(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("TORQVA_SECRETS_DIR", str(tmp_path))
    monkeypatch.delenv("TORQVA_OTA_PUBLIC_BASE_URL", raising=False)
    monkeypatch.setenv("TORQVA_LAN_HOST", "10.71.51.194")
    assert la.main(["resolve", "--json"]) == 0
    cap = capsys.readouterr()
    assert "ota_override" not in json.loads(cap.out.strip().splitlines()[-1]) and cap.err == ""


def test_the_launcher_no_longer_freezes_the_start_up_address_into_the_override_variable():
    from pathlib import Path
    text = (Path(__file__).resolve().parents[2] / "scripts" / "development" / "dev.mjs").read_text(encoding="utf-8")
    assert "TORQVA_OTA_PUBLIC_BASE_URL" not in text.replace("// ", "").split("backendEnv = {")[1].split("};")[0]
