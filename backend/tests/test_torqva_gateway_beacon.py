"""Gateway beacon: the certificate and the mDNS name follow the laptop's current address. No sockets are bound; packets are built and parsed directly."""
import socket
import struct
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from torqva.device import gateway_beacon as gb  # noqa: E402
from torqva.device import pki                   # noqa: E402


def query(name, qtype=1, unicast=False, qid=7):
    return struct.pack(">HHHHHH", qid, 0, 1, 0, 0, 0) + gb._name_bytes(name) + struct.pack(">HH", qtype, 1 | (0x8000 if unicast else 0))


def test_a_query_for_the_gateway_name_gets_an_authoritative_a_record():
    ans = gb.answer_for(query("torqva-gw.local"), "10.71.51.194")
    qid, flags, qd, an, _, _ = struct.unpack(">HHHHHH", ans[:12])
    assert (qid, flags, qd, an) == (7, 0x8400, 0, 1)
    assert ans.endswith(socket.inet_aton("10.71.51.194")) and gb._name_bytes("torqva-gw.local") in ans
    assert struct.unpack(">HHIH", ans[ans.index(gb._name_bytes("torqva-gw.local")) + len(gb._name_bytes("torqva-gw.local")):][:10])[2] == gb.TTL_S


def test_names_are_case_insensitive_and_any_is_answered():
    assert gb.answer_for(query("TORQVA-GW.Local", qtype=255), "10.0.0.5") is not None


@pytest.mark.parametrize("pkt", [query("someone-else.local"), query("torqva-gw.local", qtype=28), query("torqva-gw.local", qtype=12), b"", b"\x00" * 5,
                                  struct.pack(">HHHHHH", 1, 0x8400, 1, 0, 0, 0) + gb._name_bytes("torqva-gw.local") + struct.pack(">HH", 1, 1)])      # a response is never answered
def test_other_questions_and_responses_get_no_answer(pkt):
    assert gb.answer_for(pkt, "10.0.0.5") is None


def test_no_known_address_means_no_answer():
    assert gb.answer_for(query("torqva-gw.local"), "") is None


def test_hostile_packets_never_raise():
    loop = struct.pack(">HHHHHH", 1, 0, 1, 0, 0, 0) + b"\xc0\x0c" + struct.pack(">HH", 1, 1)           # a pointer to itself
    for pkt in (loop, struct.pack(">HHHHHH", 1, 0, 9999, 0, 0, 0) + b"\x3fabc", b"\xff" * 64, struct.pack(">HHHHHH", 1, 0, 1, 0, 0, 0) + b"\x05ab"):
        assert gb.answer_for(pkt, "10.0.0.5") is None


def test_a_one_shot_resolver_is_answered_by_unicast_and_a_normal_query_to_the_group():
    b = gb.GatewayBeacon(lambda: "10.71.51.194", Path("."), add_host=lambda *a: [], covers=lambda *a: True)
    b.step()
    reply, dest = b.handle(query("torqva-gw.local"), ("10.71.51.41", 49152))
    assert dest == ("10.71.51.41", 49152) and reply
    reply, dest = b.handle(query("torqva-gw.local"), ("10.71.51.41", 5353))
    assert dest == (gb.MDNS_GROUP, 5353)
    assert b.handle(query("other.local"), ("10.71.51.41", 5353)) is None


def test_the_certificate_follows_a_new_address_with_the_same_ca_and_key(tmp_path):
    pki.ensure_tls_certs(tmp_path, "10.71.51.194")
    cert_before = (tmp_path / "tls" / "gateway_cert.pem").read_bytes()
    key_before = (tmp_path / "tls" / "gateway_key.pem").read_bytes()
    ca_before = (tmp_path / "tls" / "bench_ca.pem").read_bytes()
    ip = ["10.71.51.194"]
    b = gb.GatewayBeacon(lambda: ip[0], tmp_path)
    assert b.step()["address"] == "10.71.51.194" and b.cert_updates == []                 # already named: nothing is reissued
    assert (tmp_path / "tls" / "gateway_cert.pem").read_bytes() == cert_before
    ip[0] = "10.71.51.77"                                                                 # a new DHCP lease
    st = b.step()
    assert st["address"] == "10.71.51.77" and b.cert_updates == ["10.71.51.77"]
    assert pki.gateway_cert_covers(tmp_path, "10.71.51.77") and pki.gateway_cert_covers(tmp_path, "10.71.51.194")
    assert (tmp_path / "tls" / "gateway_key.pem").read_bytes() == key_before and (tmp_path / "tls" / "bench_ca.pem").read_bytes() == ca_before     # same identity and trust anchor
    ans = b.handle(query("torqva-gw.local"), ("10.71.51.41", 5353))[0]
    assert ans.endswith(socket.inet_aton("10.71.51.77"))                                  # the name now points at the new address
    b.step()
    assert b.cert_updates == ["10.71.51.77"]                                              # unchanged address: no further reissue


def test_a_missing_ca_is_reported_and_the_address_is_still_announced(tmp_path):
    b = gb.GatewayBeacon(lambda: "10.71.51.77", tmp_path)
    st = b.step()
    assert st["address"] == "10.71.51.77" and "certificate not updated" in st["error"]


def test_a_failing_resolver_keeps_the_last_address():
    calls = [0]

    def resolve():
        calls[0] += 1
        if calls[0] > 1:
            raise RuntimeError("powershell timed out")
        return "10.71.51.194"
    b = gb.GatewayBeacon(resolve, Path("."), add_host=lambda *a: [], covers=lambda *a: True)
    b.step()
    st = b.step()
    assert st["address"] == "10.71.51.194" and "resolution failed" in st["error"]
