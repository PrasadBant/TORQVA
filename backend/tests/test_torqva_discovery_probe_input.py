"""Input validation of the manual device probe (POST /device/connect-ip): the host and port are placed in a URL, so only a plain host name or address is accepted."""
import os
import sys
from pathlib import Path

os.environ.setdefault("PYTEST_CURRENT_TEST", "x")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

from torqva.device.discovery import DeviceDiscoveryManager  # noqa: E402


@pytest.mark.parametrize("host", ["", "a/b", "host:80", "a b", "evil.com?x=", "evil.com#", "user@evil.com", "..", "-x", "x-", "a" * 300, "224.0.0.1", "0.0.0.0"])
def test_a_host_that_would_change_the_probe_url_is_refused(host):
    with pytest.raises(ValueError):
        DeviceDiscoveryManager().probe_ip(host, 80, None, timeout_s=0.1)


@pytest.mark.parametrize("port", [0, -1, 65536, "80", None, True, 1.5])
def test_a_port_outside_the_tcp_range_is_refused(port):
    with pytest.raises(ValueError):
        DeviceDiscoveryManager().probe_ip("192.0.2.1", port, None, timeout_s=0.1)


def test_plain_hosts_and_addresses_reach_the_probe(monkeypatch):
    import urllib.request
    seen = []

    def fake(req, timeout=None):
        seen.append(req.full_url)
        raise OSError("no route")                                   # nothing is contacted: the probe is replaced
    monkeypatch.setattr(urllib.request, "urlopen", fake)
    monkeypatch.setattr("torqva.device.discovery.socket.create_connection", lambda *a, **k: (_ for _ in ()).throw(OSError("blocked")), raising=False)
    for host in ("192.0.2.1", "torqva-rig-1.local", "rig1"):
        res = DeviceDiscoveryManager().probe_ip(host, 8080, None, timeout_s=0.1)
        assert res["reachable"] is False
    assert seen == ["http://192.0.2.1:8080/torqva/info", "http://torqva-rig-1.local:8080/torqva/info", "http://rig1:8080/torqva/info"]
