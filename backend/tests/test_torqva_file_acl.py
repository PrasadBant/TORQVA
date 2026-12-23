"""Owner-only secret files. On Windows these tests apply and READ BACK real NTFS ACLs (icacls) on files in a temporary folder; nothing here touches the real secrets."""
import os
import subprocess
import sys
from pathlib import Path

os.environ.setdefault("PYTEST_CURRENT_TEST", "x")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

from torqva.access import file_acl as fa  # noqa: E402

WIN = os.name == "nt"


@pytest.fixture
def tmp_path(tmp_path):
    """A folder with ordinary inherited permissions, as the folders that hold real secrets have. pytest's own folder is mode 0o700, which Python 3.13 turns
    into a protected ACL; a Low integrity process (the test sandbox) gets those entries on its files without the inherited mark, so they cannot be removed."""
    if not WIN:
        return tmp_path
    folder = tmp_path / "inheriting"
    folder.mkdir()
    subprocess.run(["icacls", str(folder), "/reset"], check=True, capture_output=True)
    return folder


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


@pytest.mark.skipif(not WIN, reason="integrity labels are a Windows property")
def test_an_inherited_integrity_label_is_not_read_as_an_inherited_permission(tmp_path):
    subprocess.run(["icacls", str(tmp_path), "/setintegritylevel", "(OI)(CI)L"], capture_output=True)       # this test's own folder
    p = tmp_path / "labelled.key"
    fa.write_private(p, b"x")
    assert "LW" not in fa.acl_report(p)["trustees"] and fa.is_owner_only(p)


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


# ---------------------------------------------------------------- entries granted on the file itself
def _grant(path, *entries):
    subprocess.run(["icacls", str(path), "/grant", *entries], check=True, capture_output=True)


def _grant_unknown(path, sid):
    """An entry of an account that was deleted. icacls does not grant to one, so the list is set directly."""
    import ctypes
    from ctypes import wintypes
    adv, k32 = ctypes.WinDLL("advapi32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    adv.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
    adv.SetFileSecurityW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p]
    k32.LocalFree.argtypes = [ctypes.c_void_p]
    sd = ctypes.c_void_p()
    assert adv.ConvertStringSecurityDescriptorToSecurityDescriptorW(f"D:(A;;FR;;;{sid})(A;;FA;;;{fa.current_user_sid()})", 1, ctypes.byref(sd), None), ctypes.get_last_error()
    try:
        assert adv.SetFileSecurityW(str(path), 4, sd), ctypes.get_last_error()          # 4: the DACL only
    finally:
        k32.LocalFree(sd)
    assert sid in fa.acl_report(path)["trustees"]


def _open_without_the_owner(path):
    """Open the file as somebody else: this process's token with the user's own SID disabled, so only what other accounts were granted counts. True: it could be read."""
    import ctypes
    from ctypes import wintypes
    adv, k32 = ctypes.WinDLL("advapi32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)

    class Attr(ctypes.Structure):
        _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wintypes.DWORD)]
    H = wintypes.HANDLE
    k32.GetCurrentProcess.restype = H
    adv.OpenProcessToken.argtypes = [H, wintypes.DWORD, ctypes.POINTER(H)]
    adv.ConvertStringSidToSidW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]
    adv.CreateRestrictedToken.argtypes = [H, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(H)]
    adv.ImpersonateLoggedOnUser.argtypes = [H]
    k32.CloseHandle.argtypes = [H]
    k32.LocalFree.argtypes = [ctypes.c_void_p]
    tok, low, sid = H(), H(), ctypes.c_void_p()
    assert adv.OpenProcessToken(k32.GetCurrentProcess(), 0x000F01FF, ctypes.byref(tok)), ctypes.get_last_error()
    try:
        assert adv.ConvertStringSidToSidW(fa.current_user_sid(), ctypes.byref(sid))
        off = (Attr * 1)(Attr(sid.value, 0))
        assert adv.CreateRestrictedToken(tok, 0, 1, off, 0, None, 0, None, ctypes.byref(low)), ctypes.get_last_error()
        assert adv.ImpersonateLoggedOnUser(low), ctypes.get_last_error()
        try:
            with open(path, "rb") as fh:
                return bool(fh.read(1))
        except PermissionError:
            return False
        finally:
            assert adv.RevertToSelf()
    finally:
        for h in (tok, low):
            if h.value:
                k32.CloseHandle(h)
        if sid.value:
            k32.LocalFree(sid)


@pytest.mark.skipif(not WIN, reason="explicit ACL entries are a Windows property; POSIX modes are covered below")
@pytest.mark.parametrize("who", ["*S-1-1-0", "*S-1-5-11", "*S-1-5-32-545", "*S-1-5-32-544", "*S-1-5-21-1-2-3-1005"])
def test_an_entry_granted_on_the_file_itself_is_removed(tmp_path, who):
    """Everyone, Authenticated Users, Users, Administrators, and an account that no longer exists. /inheritance:r and /grant:r leave such an entry in place."""
    p = tmp_path / "explicit.key"
    p.write_bytes(b"x")
    if who.endswith("-1005"):
        _grant_unknown(p, who[1:])
    else:
        _grant(p, f"{who}:R")
    fa.restrict_to_owner(p)
    assert set(fa.acl_report(p)["trustees"]) <= {fa.current_user_sid(), "SY", "S-1-5-18"} and fa.is_owner_only(p)
    assert p.read_bytes() == b"x"                                            # the owner keeps access and the content is untouched


@pytest.mark.skipif(not WIN, reason="Windows ACL")
def test_another_account_is_really_refused(tmp_path):
    p = tmp_path / "shared.key"
    p.write_bytes(b"x")
    _grant(p, "*S-1-1-0:R")
    assert _open_without_the_owner(p) is True                                # control: the probe can read what Everyone may read
    fa.restrict_to_owner(p)
    assert _open_without_the_owner(p) is False
    fa.write_private(p, b"new")
    assert _open_without_the_owner(p) is False and p.read_bytes() == b"new"


@pytest.mark.skipif(not WIN, reason="Windows ACL")
def test_a_folder_loses_entries_of_others_and_its_new_files_do_too(tmp_path):
    d = tmp_path / "secrets"
    d.mkdir()
    _grant(d, "*S-1-1-0:(OI)(CI)R")
    fa.restrict_to_owner(d)
    (d / "later.txt").write_bytes(b"x")
    assert fa.is_owner_only(d) and _open_without_the_owner(d / "later.txt") is False


@pytest.mark.skipif(not WIN, reason="Windows ACL")
def test_an_entry_that_cannot_be_removed_is_an_error_and_no_secret_is_written(tmp_path, monkeypatch):
    p = tmp_path / "stuck.key"
    p.write_bytes(b"old")
    _grant(p, "*S-1-1-0:R")
    monkeypatch.setattr(fa, "_set_only", lambda path, sid: None)              # Windows reports success and changes nothing
    with pytest.raises(fa.AclError):
        fa.write_private(p, b"SECRET")
    assert p.read_bytes() == b""


@pytest.mark.skipif(WIN, reason="POSIX modes")
def test_group_and_others_lose_every_permission(tmp_path):
    p, d = tmp_path / "k", tmp_path / "d"
    p.write_bytes(b"x")
    d.mkdir()
    os.chmod(p, 0o666)
    os.chmod(d, 0o777)
    fa.restrict_to_owner(p)
    fa.restrict_to_owner(d)
    assert p.stat().st_mode & 0o777 == 0o600 and d.stat().st_mode & 0o777 == 0o700
