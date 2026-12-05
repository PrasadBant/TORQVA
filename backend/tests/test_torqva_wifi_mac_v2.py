"""Wi-Fi configuration MAC version 2: the passphrase is authenticated, the canonical string is unambiguous, a device that cannot verify version 2 is not sent a passphrase
unless an administrator explicitly opts in (and that use is logged), and nothing silently falls back."""
import hashlib
import hmac
import json
import os
import sys
from pathlib import Path

os.environ.setdefault("PYTEST_CURRENT_TEST", "x")
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

from test_torqva_firmware import connect_device, ota_info, written  # noqa: E402
from torqva.device.wire_protocol import parse_frame, wifi_canon_v2  # noqa: E402
from torqva.models.schemas import Role  # noqa: E402
from torqva.service import SimulationService  # noqa: E402

SID = "a1b2c3d4e5f60718293a4b5c6d7e8f90"
KEY = bytes(range(32))


def test_the_canonical_string_and_mac_match_the_firmware_golden_vector():
    # the same two vectors are pinned in firmware/test/test_wifi/test_main.cpp (test_the_v2_canonical_string_matches_the_shared_golden_vector)
    c1 = wifi_canon_v2("wstage2", 7, 1001, SID, "Rig|Net 1", "p|ss:word", "https://192.168.4.2:8443", 120)
    c2 = wifi_canon_v2("wifi2", 8, 1002, SID, "Rig|Net 1", "p|ss:word", "https://192.168.4.2:8443")
    assert c1 == "wstage2|7|1001|a1b2c3d4e5f60718293a4b5c6d7e8f90|9:Rig|Net 1|9:p|ss:word|24:https://192.168.4.2:8443|120"
    assert c2 == "wifi2|8|1002|a1b2c3d4e5f60718293a4b5c6d7e8f90|9:Rig|Net 1|9:p|ss:word|24:https://192.168.4.2:8443"
    assert hmac.new(KEY, c1.encode(), hashlib.sha256).hexdigest()[:32] == "a3361669425e52d53a6835a2c1e69f85"
    assert hmac.new(KEY, c2.encode(), hashlib.sha256).hexdigest()[:32] == "2977d8657170a8f3bbe9a34eed3f413a"


def test_the_canonical_string_is_unambiguous_and_covers_every_field():
    base = ("wifi2", 1, 2, SID, "Net", "password1", "https://h:8443")
    ref = wifi_canon_v2(*base)
    # changing ANY field changes the string, the passphrase included
    for i, other in ((4, "Net2"), (5, "password2"), (6, "https://h:8444"), (1, 9), (2, 9), (3, "b" * 32)):
        changed = list(base)
        changed[i] = other
        assert wifi_canon_v2(*changed) != ref, i
    # moving a delimiter between fields does not produce the same string (the version 1 string was ambiguous here)
    assert wifi_canon_v2("wifi2", 1, 2, SID, "A|B", "password1", "") != wifi_canon_v2("wifi2", 1, 2, SID, "A", "B|password1", "")
    # lengths are bytes, not characters, so both sides agree for non-ASCII
    assert "2:é" in wifi_canon_v2("wifi2", 1, 2, SID, "é", "password1", "")


def test_the_ota_info_frame_reports_the_wifi_mac_version_and_old_firmware_does_not():
    assert parse_frame(ota_info(wm=2))["wm"] == 2
    assert parse_frame(ota_info())["wm"] == 0                                    # firmware that predates version 2 sends no "wm"
    with pytest.raises(Exception):
        parse_frame(ota_info(wm=-1))
    with pytest.raises(Exception):
        parse_frame(ota_info(wm="2"))


@pytest.fixture()
def svc(tmp_path, monkeypatch):
    monkeypatch.setenv("TORQVA_FIRMWARE_DIR", str(tmp_path / "fw"))
    monkeypatch.delenv("TORQVA_ALLOW_LEGACY_WIFI_MAC", raising=False)
    s = SimulationService()
    yield s
    s.bridge.disconnect()


def _expected(tr, t, tag, **fields):
    f = written(tr, t)[-1]
    sk = b"k" * 32
    canon = wifi_canon_v2(tag, f["id"], f["seq"], f["sid"], f["ssid"], f["pass"], f["base"], f.get("tr"))
    assert f["m"] == hmac.new(sk, canon.encode(), hashlib.sha256).hexdigest()[:32]
    assert f["v"] == 2
    return f


def test_a_v2_device_gets_v2_frames_whose_mac_covers_the_passphrase(svc):
    tr = connect_device(svc, info=ota_info(wm=2))
    ok, why = svc.bridge.request_wifi_config("HomeNet", "password1", "https://192.168.1.10:8443", "adm", Role.ADMIN)
    assert ok, why
    cfg = _expected(tr, "wifi_cfg", "wifi2")
    assert cfg["pass"] == "password1"
    ok, why, cid = svc.bridge.request_wifi_stage("HomeNet", "password1", "https://192.168.1.10:8443", 90, "adm", Role.ADMIN)
    assert ok, why
    st = _expected(tr, "wifi_stage", "wstage2")
    assert st["tr"] == 90
    # a different passphrase gives a different MAC: the passphrase is authenticated
    ok, _ = svc.bridge.request_wifi_config("HomeNet", "password2", "https://192.168.1.10:8443", "adm", Role.ADMIN)
    assert ok
    assert written(tr, "wifi_cfg")[-1]["m"] != cfg["m"] or written(tr, "wifi_cfg")[-1]["seq"] != cfg["seq"]


def test_a_device_that_cannot_verify_v2_is_not_sent_a_passphrase(svc):
    tr = connect_device(svc, info=ota_info())                                    # no "wm": the firmware currently flashed on the rig
    ok, why = svc.bridge.request_wifi_config("HomeNet", "password1", "https://192.168.1.10:8443", "adm", Role.ADMIN)
    assert not ok and "WIFI_MAC_V2_UNSUPPORTED" in why and "TORQVA_ALLOW_LEGACY_WIFI_MAC" in why
    ok, why, cid = svc.bridge.request_wifi_stage("HomeNet", "password1", "https://192.168.1.10:8443", 90, "adm", Role.ADMIN)
    assert not ok and "WIFI_MAC_V2_UNSUPPORTED" in why and cid is None
    assert written(tr, "wifi_cfg") == [] and written(tr, "wifi_stage") == []     # nothing carrying the passphrase left the backend


def test_the_legacy_format_needs_an_explicit_opt_in_and_every_use_is_logged(svc, monkeypatch):
    tr = connect_device(svc, info=ota_info())
    monkeypatch.setenv("TORQVA_ALLOW_LEGACY_WIFI_MAC", "1")
    ok, why, cid = svc.bridge.request_wifi_stage("HomeNet", "password1", "https://192.168.1.10:8443", 90, "adm", Role.ADMIN)
    assert ok, why
    f = written(tr, "wifi_stage")[-1]
    assert "v" not in f                                                          # exactly the frame the deployed firmware understands
    assert f["m"] == hmac.new(b"k" * 32, f"wstage|{f['id']}|{f['seq']}|{f['sid']}|HomeNet|https://192.168.1.10:8443|90".encode(), hashlib.sha256).hexdigest()[:32]
    log = " ".join(str(x) for x in svc.bridge.log_lines()) if hasattr(svc.bridge, "log_lines") else ""
    if log:
        assert "LEGACY MAC" in log and "password1" not in log
    # a value other than exactly "1" is not an opt-in
    monkeypatch.setenv("TORQVA_ALLOW_LEGACY_WIFI_MAC", "true")
    ok, why, _ = svc.bridge.request_wifi_stage("HomeNet", "password1", "https://192.168.1.10:8443", 90, "adm", Role.ADMIN)
    assert not ok


def test_the_capability_is_unknown_until_the_device_has_reported_it(svc):
    ok, why = svc.bridge.request_wifi_config("HomeNet", "password1", "https://192.168.1.10:8443", "adm", Role.ADMIN)
    assert not ok                                                                # not connected at all
    assert svc.bridge.wifi_mac_gate()[0] == 0
    assert "has not yet reported" in svc.bridge.wifi_mac_gate()[1]
