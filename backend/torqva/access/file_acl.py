"""Owner-only files for secrets (private keys, the device key store, the network-vault key).

POSIX: mode 0600 (directories 0700), set when the file is created, so there is no moment at which it is readable by others.

Windows: chmod does nothing useful there, so the file's DACL is replaced: inheritance removed, every entry of another account removed (also one that was granted on
the file itself), and ONLY the current user and SYSTEM granted full control. The result is read back; if anyone else is left, it is an error.
A secret is written in this order, so it is never readable through an inherited ACL: create the file EMPTY, restrict it, then write the secret into it.
`acl_report` reads the DACL back (icacls /save gives it as SDDL) so a test, or an operator, can verify the result instead of trusting that the call worked.

Not covered (and not claimed): administrators and backup operators can always take ownership of a file, and the owner of a file that another account created can change its ACL; a process running as the same user can read the file; the secret is
not encrypted at rest.
"""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Union

_WINDOWS = os.name == "nt"
_SYSTEM_SID = "S-1-5-18"
_current_sid: Optional[str] = None


class AclError(OSError):
    pass


def _system32(exe: str) -> str:
    return str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / exe)


def current_user_sid() -> str:
    """The SID of the user this process runs as (Windows only)."""
    global _current_sid
    if _current_sid is None:
        r = subprocess.run([_system32("whoami.exe"), "/user", "/fo", "csv", "/nh"], capture_output=True, text=True, timeout=15)
        m = re.search(r'"(S-1-[0-9-]+)"\s*$', r.stdout.strip())
        if r.returncode != 0 or not m:
            raise AclError("could not determine the current user's SID")
        _current_sid = m.group(1)
    return _current_sid


def _icacls(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([_system32("icacls.exe"), *args], capture_output=True, text=True, timeout=30)


def _set_only(path: str, sid: str) -> None:
    """Replace the whole DACL: `sid` and SYSTEM, nobody else, nothing inherited. icacls cannot do this: /grant:r replaces only the entries of the accounts it names, and /remove
    does not find the entry of an account that was deleted."""
    import ctypes
    from ctypes import wintypes
    adv, k32 = ctypes.WinDLL("advapi32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    ptr = ctypes.c_void_p
    adv.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ptr), ptr]
    adv.GetSecurityDescriptorDacl.argtypes = [ptr, ctypes.POINTER(wintypes.BOOL), ctypes.POINTER(ptr), ctypes.POINTER(wintypes.BOOL)]
    adv.SetNamedSecurityInfoW.argtypes = [wintypes.LPWSTR, ctypes.c_int, wintypes.DWORD, ptr, ptr, ptr, ptr]
    adv.SetNamedSecurityInfoW.restype = wintypes.DWORD
    k32.LocalFree.argtypes = [ptr]
    inherit = "OICI" if os.path.isdir(path) else ""
    sd, dacl, present, defaulted = ptr(), ptr(), wintypes.BOOL(), wintypes.BOOL()
    if not adv.ConvertStringSecurityDescriptorToSecurityDescriptorW(f"D:P(A;{inherit};FA;;;{sid})(A;{inherit};FA;;;{_SYSTEM_SID})", 1, ctypes.byref(sd), None):
        raise AclError(f"could not build the ACL (Windows error {ctypes.get_last_error()})")
    try:
        if not adv.GetSecurityDescriptorDacl(sd, ctypes.byref(present), ctypes.byref(dacl), ctypes.byref(defaulted)) or not present.value or not dacl.value:
            raise AclError("could not build the ACL")                          # an absent list would mean access for everyone
        err = adv.SetNamedSecurityInfoW(path, 1, 0x80000004, None, None, dacl, None)          # a file object; the DACL, protected from inheritance
    finally:
        k32.LocalFree(sd)
    if err:
        raise AclError(f"could not restrict {Path(path).name} (Windows error {err})")


def restrict_to_owner(path: Union[str, Path]) -> None:
    """Make an existing file or folder owner-only. Raises AclError on Windows when the ACL could not be applied (the caller decides whether that is fatal)."""
    p = str(path)
    if not _WINDOWS:
        os.chmod(p, 0o700 if os.path.isdir(p) else 0o600)
        return
    sid = current_user_sid()
    perm = "(OI)(CI)F" if os.path.isdir(p) else "F"
    r = _icacls(p, "/inheritance:r", "/grant:r", f"*{sid}:{perm}", f"*{_SYSTEM_SID}:{perm}")
    if r.returncode != 0:
        raise AclError(f"icacls could not restrict {Path(p).name}: {(r.stderr or r.stdout).strip()[:200]}")
    if not is_owner_only(p):                                                  # an entry that was granted to somebody else on the file itself survives icacls
        _set_only(p, sid)
        if not is_owner_only(p):
            raise AclError(f"{Path(p).name} is still accessible to another account")


def write_private(path: Union[str, Path], data: bytes) -> None:
    """Create or replace a secret file so that it is never readable by anyone else, not even briefly. Raises AclError if the Windows ACL could not be applied (nothing
    secret has been written at that point)."""
    p = Path(path)
    if not _WINDOWS:
        fd = os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.chmod(p, 0o600)                                                    # a pre-existing file keeps its old mode through O_CREAT
        return
    with open(p, "wb"):                                                       # empty first: an inherited ACL protects nothing worth protecting yet
        pass
    restrict_to_owner(p)
    with open(p, "r+b") as fh:
        fh.write(data)


def acl_report(path: Union[str, Path]) -> Dict[str, object]:
    """What the file's DACL really is (Windows: read back with icacls /save, SDDL). {"protected": no inherited entries, "trustees": [SID or alias, ...], "mode": POSIX mode}."""
    p = Path(path)
    if not _WINDOWS:
        return {"protected": True, "trustees": ["owner"], "mode": p.stat().st_mode & 0o777}
    fd, tmp = tempfile.mkstemp(prefix="acl-", suffix=".txt")
    os.close(fd)
    try:
        r = _icacls(str(p), "/save", tmp, "/c")
        if r.returncode != 0:
            raise AclError(f"icacls could not read the ACL: {(r.stderr or r.stdout).strip()[:200]}")
        raw = Path(tmp).read_bytes()
        # icacls /save writes UTF-16 little-endian, with no byte-order mark on current Windows
        text = raw.decode("utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else raw.decode("utf-16-le", "replace") if raw[1:2] == b"\x00" else raw.decode("utf-8", "replace")
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    m = re.search(r"^D:([^\r\n]*)", text, re.M)
    if not m:
        raise AclError("no DACL in the icacls output")
    dacl = m.group(1).split("S:")[0]                  # the integrity label follows on the same line and is not a permission
    flags = re.match(r"([A-Z]*)\(", dacl)
    aces: List[str] = re.findall(r"\(([^)]*)\)", dacl)
    trustees = [a.split(";")[5] for a in aces if len(a.split(";")) >= 6 and a.split(";")[0].startswith("A")]
    inherited = any("ID" in a.split(";")[1] for a in aces if len(a.split(";")) >= 2)
    return {"protected": bool(flags and "P" in flags.group(1)) and not inherited, "trustees": trustees, "mode": None}


def is_owner_only(path: Union[str, Path]) -> bool:
    """True when only the current user (and SYSTEM, on Windows) can access the file."""
    rep = acl_report(path)
    if not _WINDOWS:
        return (rep["mode"] & 0o077) == 0                                     # type: ignore[operator]
    sid = current_user_sid()
    allowed = {sid, _SYSTEM_SID, "SY"}
    return bool(rep["protected"]) and bool(rep["trustees"]) and all(t in allowed for t in rep["trustees"])      # type: ignore[union-attr]


def _main(argv: List[str]) -> int:
    """python -m torqva.access.file_acl --check|--fix PATH...   (--fix restricts existing secret files; it never changes their contents)"""
    import sys
    if len(argv) < 2 or argv[0] not in ("--check", "--fix"):
        print(_main.__doc__)
        return 2
    bad = 0
    for name in argv[1:]:
        p = Path(name)
        if not p.exists():
            print(f"missing   {p}")
            bad += 1
            continue
        if argv[0] == "--fix":
            restrict_to_owner(p)
        ok = is_owner_only(p)
        bad += 0 if ok else 1
        print(f"{'owner-only' if ok else 'NOT owner-only'}  {p}")
    return 1 if bad else 0


if __name__ == "__main__":
    import sys
    sys.exit(_main(sys.argv[1:]))
