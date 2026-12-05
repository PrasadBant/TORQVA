"""Owner-only secret files. On Windows these tests apply and READ BACK real NTFS ACLs (icacls) on files in a temporary folder; nothing here touches the real secrets."""
import os
import sys
from pathlib import Path

os.environ.setdefault("PYTEST_CURRENT_TEST", "x")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

from torqva.access import file_acl as fa  # noqa: E402

WIN = os.name == "nt"


def test_a_secret_written_with_write_private_is_owner_only_and_readable_by_its_owner(tmp_path):
    p = tmp_path / "k.pem"
    secret = b"not-a-real-key-just-opaque-test-bytes\n" * 3                  # the content is irrelevant to the ACL; no key-shaped text in the repository
    fa.write_private(p, secret)
    assert p.read_bytes() == secret
    assert fa.is_owner_only(p)
    rep = fa.acl_report(p)
    assert rep["protected"] is True
    if WIN:
        assert set(rep["trustees"]) <= {fa.current_user_sid(), "S-1-5-18", "SY"} and fa.current_user_sid() in rep["trustees"]
        for broad in ("WD", "BU", "AU", "S-1-1-0", "S-1-5-32-545", "S-1-5-11", "BA", "S-1-5-32-544"):
            assert broad not in rep["trustees"], broad                     # Everyone, Users, Authenticated Users, Administrators


@pytest.mark.skipif(not WIN, reason="the inherited-ACL baseline is a Windows property")
def test_the_checker_can_tell_an_inheriting_file_from_a_restricted_one(tmp_path):
    p = tmp_path / "plain.pem"
    p.write_bytes(b"x")                                                     # created with the folder's inherited ACL
    assert fa.is_owner_only(p) is False                                     # negative control: the check is not vacuous
    fa.restrict_to_owner(p)
    assert fa.is_owner_only(p) is True


def test_replacing_an_existing_world_readable_secret_restricts_it(tmp_path):
    p = tmp_path / "old.key"
    p.write_bytes(b"old")
    if not WIN:
        os.chmod(p, 0o644)
    fa.write_private(p, b"new")
    assert p.read_bytes() == b"new" and fa.is_owner_only(p)


@pytest.mark.skipif(not WIN, reason="Windows ACL failure path")
def test_a_failure_to_apply_the_acl_is_an_error_and_writes_no_secret(tmp_path, monkeypatch):
    monkeypatch.setattr(fa, "_icacls", lambda *a: type("R", (), {"returncode": 5, "stdout": "", "stderr": "Access is denied."})())
    p = tmp_path / "k.pem"
    with pytest.raises(fa.AclError):
        fa.write_private(p, b"SECRET")
    assert p.read_bytes() == b""                                           # the file was created empty and restricted before any secret went in


def test_every_private_key_the_pki_generates_is_owner_only(tmp_path):
    from torqva.device import pki
    out = pki.ensure_tls_certs(tmp_path / "tls", "192.168.1.10")
    sk = pki.ensure_signing_keys(tmp_path / "tls", None)
    keys = sorted(p for p in (tmp_path / "tls").rglob("*.pem") if "key" in p.name and "public" not in p.name)
    assert {p.name for p in keys} >= {"gateway_key.pem", "bench_ca_key.pem"} and len(keys) >= 3, [p.name for p in keys]       # the gateway, CA and release-signing private keys
    for k in keys:
        assert fa.is_owner_only(k), k


def test_pki_write_private_uses_the_owner_only_writer(tmp_path):
    from torqva.device import pki
    k = tmp_path / "ca_key.pem"
    pki._write_private(k, b"KEY")
    assert k.read_bytes() == b"KEY" and fa.is_owner_only(k)


def test_the_device_key_store_file_is_owner_only(tmp_path):
    from torqva.access.device_keys import KeyStore
    ks = KeyStore(str(tmp_path / "device_keys.json"))
    ks.provision("RIG-T")
    assert fa.is_owner_only(tmp_path / "device_keys.json")
    ks.provision("RIG-T", rotate=True)                                       # the replacement is restricted too
    assert fa.is_owner_only(tmp_path / "device_keys.json") and [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []


def test_the_network_vault_key_is_owner_only(tmp_path):
    from torqva.device.saved_networks import SavedNetworks
    sn = SavedNetworks(str(tmp_path / "nets.json"), tmp_path)
    sn.save("HomeNet", "password1")                                          # creates the vault key
    kp = tmp_path / "network_vault.key"
    assert kp.exists() and fa.is_owner_only(kp)
