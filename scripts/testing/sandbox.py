"""Run a command so that Windows itself refuses every write to the owner's files, whatever program makes it.

    python scripts/testing/sandbox.py [--scratch DIR] -- <command...>

The command and all its children get a LOW integrity token (Mandatory Integrity Control, no administrator needed). Unlabelled files and folders are
Medium, so a Low process can read them and cannot create, change, rename or delete anything in them. It can write only where a Low label is: the scratch
folder that this module creates (TEMP, TMP and TMPDIR point there) and the places Windows itself labels Low (%USERPROFILE%\\AppData\\LocalLow).
This covers cmd.exe, git, node and native libraries such as DuckDB and PyArrow, which backend/torqva/write_guard.py cannot see.

The protection is proven before the command runs: a Python child must be refused in a normal folder and must succeed in the scratch. Otherwise nothing
is run; there is no unprotected fallback. Exit code 125 means the sandbox itself failed. Windows only: there is no POSIX version.
Nothing here changes the label or the permissions of an existing folder. Limits: docs/testing/TESTING_WORKFLOWS.md.
"""
from __future__ import annotations

import argparse
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
ENV_PROBE = "TORQVA_SANDBOX_PROBE"      # a Medium folder outside every scratch, made by the outermost sandbox: a nested one proves itself against it
PROBE_FILE = "existing.txt"
_proven: set[str] = set()
_lock = threading.Lock()


class SandboxError(RuntimeError):
    pass


def unavailable_reason() -> str | None:
    if os.name != "nt":
        return "Mandatory Integrity Control exists only on Windows; there is no POSIX version of this sandbox"
    return None


def available() -> bool:
    return unavailable_reason() is None


if os.name == "nt":
    import ctypes
    import msvcrt
    from ctypes import wintypes as W

    _k = ctypes.WinDLL("kernel32", use_last_error=True)
    _a = ctypes.WinDLL("advapi32", use_last_error=True)

    class _SidAttr(ctypes.Structure):
        _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", W.DWORD)]

    class _StartupInfo(ctypes.Structure):
        _fields_ = [("cb", W.DWORD), ("lpReserved", W.LPWSTR), ("lpDesktop", W.LPWSTR), ("lpTitle", W.LPWSTR),
                    ("dwX", W.DWORD), ("dwY", W.DWORD), ("dwXSize", W.DWORD), ("dwYSize", W.DWORD), ("dwXCountChars", W.DWORD),
                    ("dwYCountChars", W.DWORD), ("dwFillAttribute", W.DWORD), ("dwFlags", W.DWORD), ("wShowWindow", W.WORD),
                    ("cbReserved2", W.WORD), ("lpReserved2", ctypes.c_void_p), ("hStdInput", W.HANDLE), ("hStdOutput", W.HANDLE),
                    ("hStdError", W.HANDLE)]

    class _StartupInfoEx(ctypes.Structure):
        _fields_ = [("StartupInfo", _StartupInfo), ("lpAttributeList", ctypes.c_void_p)]

    class _ProcessInfo(ctypes.Structure):
        _fields_ = [("hProcess", W.HANDLE), ("hThread", W.HANDLE), ("dwProcessId", W.DWORD), ("dwThreadId", W.DWORD)]

    class _BasicLimit(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64), ("LimitFlags", W.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t), ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", W.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", W.DWORD), ("SchedulingClass", W.DWORD)]

    class _ExtendedLimit(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", _BasicLimit), ("IoInfo", ctypes.c_uint64 * 6), ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

    def _sig(lib, name, restype, *argtypes):
        f = getattr(lib, name)
        f.restype, f.argtypes = restype, argtypes
        return f

    _P = ctypes.POINTER
    _GetCurrentProcess = _sig(_k, "GetCurrentProcess", W.HANDLE)
    _CloseHandle = _sig(_k, "CloseHandle", W.BOOL, W.HANDLE)
    _LocalFree = _sig(_k, "LocalFree", ctypes.c_void_p, ctypes.c_void_p)
    _GetStdHandle = _sig(_k, "GetStdHandle", W.HANDLE, W.DWORD)
    _DuplicateHandle = _sig(_k, "DuplicateHandle", W.BOOL, W.HANDLE, W.HANDLE, W.HANDLE, _P(W.HANDLE), W.DWORD, W.BOOL, W.DWORD)
    _InitAttrList = _sig(_k, "InitializeProcThreadAttributeList", W.BOOL, ctypes.c_void_p, W.DWORD, W.DWORD, _P(ctypes.c_size_t))
    _UpdateAttr = _sig(_k, "UpdateProcThreadAttribute", W.BOOL, ctypes.c_void_p, W.DWORD, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t,
                       ctypes.c_void_p, ctypes.c_void_p)
    _DeleteAttrList = _sig(_k, "DeleteProcThreadAttributeList", None, ctypes.c_void_p)
    _CreateJob = _sig(_k, "CreateJobObjectW", W.HANDLE, ctypes.c_void_p, W.LPCWSTR)
    _SetJobInfo = _sig(_k, "SetInformationJobObject", W.BOOL, W.HANDLE, ctypes.c_int, ctypes.c_void_p, W.DWORD)
    _AssignJob = _sig(_k, "AssignProcessToJobObject", W.BOOL, W.HANDLE, W.HANDLE)
    _TerminateJob = _sig(_k, "TerminateJobObject", W.BOOL, W.HANDLE, W.UINT)
    _TerminateProcess = _sig(_k, "TerminateProcess", W.BOOL, W.HANDLE, W.UINT)
    _ResumeThread = _sig(_k, "ResumeThread", W.DWORD, W.HANDLE)
    _Wait = _sig(_k, "WaitForSingleObject", W.DWORD, W.HANDLE, W.DWORD)
    _ExitCode = _sig(_k, "GetExitCodeProcess", W.BOOL, W.HANDLE, _P(W.DWORD))
    _OpenToken = _sig(_a, "OpenProcessToken", W.BOOL, W.HANDLE, W.DWORD, _P(W.HANDLE))
    _DupToken = _sig(_a, "DuplicateTokenEx", W.BOOL, W.HANDLE, W.DWORD, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, _P(W.HANDLE))
    _SetTokenInfo = _sig(_a, "SetTokenInformation", W.BOOL, W.HANDLE, ctypes.c_int, ctypes.c_void_p, W.DWORD)
    _GetTokenInfo = _sig(_a, "GetTokenInformation", W.BOOL, W.HANDLE, ctypes.c_int, ctypes.c_void_p, W.DWORD, _P(W.DWORD))
    _StringToSid = _sig(_a, "ConvertStringSidToSidW", W.BOOL, W.LPCWSTR, _P(ctypes.c_void_p))
    _SidLength = _sig(_a, "GetLengthSid", W.DWORD, ctypes.c_void_p)
    _SubCount = _sig(_a, "GetSidSubAuthorityCount", _P(ctypes.c_ubyte), ctypes.c_void_p)
    _SubAuthority = _sig(_a, "GetSidSubAuthority", _P(W.DWORD), ctypes.c_void_p, W.DWORD)
    _GetSecurity = _sig(_a, "GetNamedSecurityInfoW", W.DWORD, W.LPCWSTR, ctypes.c_int, W.DWORD, ctypes.c_void_p, ctypes.c_void_p,
                        ctypes.c_void_p, ctypes.c_void_p, _P(ctypes.c_void_p))
    _SdToString = _sig(_a, "ConvertSecurityDescriptorToStringSecurityDescriptorW", W.BOOL, ctypes.c_void_p, W.DWORD, W.DWORD,
                       _P(W.LPWSTR), ctypes.c_void_p)
    _CreateAsUser = _sig(_a, "CreateProcessAsUserW", W.BOOL, W.HANDLE, W.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, W.BOOL,
                         W.DWORD, ctypes.c_void_p, W.LPCWSTR, ctypes.c_void_p, _P(_ProcessInfo))


def _need(ok, what: str) -> None:
    if not ok:
        raise SandboxError(f"{what} failed: {ctypes.WinError(ctypes.get_last_error())}")


def integrity_level() -> int:
    """The integrity RID of this process: 0x1000 is Low, 0x2000 Medium."""
    token, size = W.HANDLE(), W.DWORD()
    _need(_OpenToken(_GetCurrentProcess(), 0x0008, ctypes.byref(token)), "OpenProcessToken")
    try:
        _GetTokenInfo(token, 25, None, 0, ctypes.byref(size))
        buf = ctypes.create_string_buffer(size.value)
        _need(_GetTokenInfo(token, 25, buf, size, ctypes.byref(size)), "GetTokenInformation")
        sid = _SidAttr.from_buffer(buf).Sid
        return _SubAuthority(sid, _SubCount(sid)[0] - 1)[0]
    finally:
        _CloseHandle(token)


def is_low_labelled(path) -> bool:
    sd, text = ctypes.c_void_p(), W.LPWSTR()
    if _GetSecurity(str(path), 1, 0x10, None, None, None, None, ctypes.byref(sd)):          # SE_FILE_OBJECT, LABEL_SECURITY_INFORMATION
        return False
    try:
        _need(_SdToString(sd, 1, 0x10, ctypes.byref(text), None), "reading the integrity label")
        value = text.value or ""
        _LocalFree(ctypes.cast(text, ctypes.c_void_p))
        return ";;;LW)" in value
    finally:
        _LocalFree(sd)


def remove_tree(folder) -> None:
    """Delete a scratch folder, read-only files (git objects) too. A junction or link that the child left is removed or skipped, never followed."""
    def writable_then_retry(function, path, _error):
        try:
            if not (os.path.islink(path) or os.path.isjunction(path)) and os.lstat(path).st_nlink <= 1:
                os.chmod(path, stat.S_IWRITE)
                function(path)
        except OSError:
            pass                                            # what cannot be removed stays in the temporary folder

    if Path(folder).exists():
        shutil.rmtree(folder, onexc=writable_then_retry)


def _inside(a: Path, b: Path) -> bool:
    x, y = os.path.normcase(os.path.realpath(a)), os.path.normcase(os.path.realpath(b))
    return x == y or x.startswith(y.rstrip(os.sep) + os.sep)


def low_folder(path) -> Path:
    """`path` as a folder the sandbox may write: created and labelled here, or already Low. An existing Medium folder is never relabelled."""
    p = Path(path).resolve()
    if _inside(p, REPO) or _inside(REPO, p):
        raise SandboxError(f"the scratch folder must be outside the repository and must not contain it: {p}")
    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.mkdir()
        if not is_low_labelled(p):                      # inherited when this process is itself sandboxed
            r = subprocess.run(["icacls", str(p), "/setintegritylevel", "(OI)(CI)L"], capture_output=True, text=True, errors="replace")
            if r.returncode or not is_low_labelled(p):
                p.rmdir()
                raise SandboxError(f"could not label {p} Low: {r.stdout.strip()} {r.stderr.strip()}")
    elif not is_low_labelled(p):
        raise SandboxError(f"{p} exists and is not labelled Low; give a folder that does not exist yet (existing folders are never relabelled)")
    return p


def new_scratch(prefix: str = "torqva-sandbox-") -> Path:
    return low_folder(Path(tempfile.gettempdir()) / f"{prefix}{os.urandom(6).hex()}")


def _lowered_token():
    own, token, sid = W.HANDLE(), W.HANDLE(), ctypes.c_void_p()
    _need(_OpenToken(_GetCurrentProcess(), 0x000B | 0x0080, ctypes.byref(own)), "OpenProcessToken")      # assign, duplicate, query, adjust default
    try:
        _need(_DupToken(own, 0x02000000, None, 2, 1, ctypes.byref(token)), "DuplicateTokenEx")          # maximum allowed, primary token
    finally:
        _CloseHandle(own)
    _need(_StringToSid("S-1-16-4096", ctypes.byref(sid)), "ConvertStringSidToSid")
    try:
        label = _SidAttr(sid, 0x20)
        _need(_SetTokenInfo(token, 25, ctypes.byref(label), ctypes.sizeof(label) + _SidLength(sid)), "SetTokenInformation")
    finally:
        _LocalFree(sid)
    return token


def _inheritable(handle) -> int:
    out, me = W.HANDLE(), _GetCurrentProcess()
    _need(_DuplicateHandle(me, handle, me, ctypes.byref(out), 0, True, 2), "DuplicateHandle")
    return out.value


def _std_handles(stdout) -> tuple[list[int], list[int]]:
    """(stdin, stdout, stderr) for the child and the handles to close. A given file takes stdout and stderr; None passes the parent's own."""
    made: list[int] = []
    nul = open(os.devnull, "r+b")
    try:
        def dup(h):
            made.append(_inheritable(h))
            return made[-1]

        def own(n):
            h = _GetStdHandle(W.DWORD(n & 0xFFFFFFFF))
            return dup(h if h not in (None, 0, W.HANDLE(-1).value) else msvcrt.get_osfhandle(nul.fileno()))

        if stdout is None:
            return [own(-10), own(-11), own(-12)], made
        out = dup(msvcrt.get_osfhandle(stdout if isinstance(stdout, int) else stdout.fileno()))
        return [own(-10), out, out], made
    finally:
        nul.close()


class Sandboxed:
    """A running sandboxed process tree: .pid, .returncode, .poll(), .wait(timeout), .kill() (the whole tree), .close() (ends what is left of it)."""

    def __init__(self, cmd: list[str], cwd, env: dict, stdout=None):
        exe = shutil.which(str(cmd[0]), path=env.get("PATH"))
        if exe is None:
            raise FileNotFoundError(f"program not found: {cmd[0]}")
        line = ctypes.create_unicode_buffer(subprocess.list2cmdline([exe, *map(str, cmd[1:])]))
        block = "".join(f"{k}={v}\0" for k, v in sorted(env.items(), key=lambda kv: kv[0].upper())) + "\0"
        envbuf = ctypes.create_unicode_buffer(len(block))
        envbuf[:len(block)] = block
        self.returncode: int | None = None
        self.cleanup: list[Path] = []
        self._job = self._process = None
        token = attrs = None
        made: list[int] = []
        info = _ProcessInfo()
        try:
            self._job = _CreateJob(None, None)
            _need(self._job, "CreateJobObject")
            limit = _ExtendedLimit()
            limit.BasicLimitInformation.LimitFlags = 0x2000                                     # KILL_ON_JOB_CLOSE
            _need(_SetJobInfo(self._job, 9, ctypes.byref(limit), ctypes.sizeof(limit)), "SetInformationJobObject")
            token = _lowered_token()
            std, made = _std_handles(stdout)
            # Only these three handles are inherited: a writable handle that leaked from the parent would pass the integrity check.
            inherit = (W.HANDLE * len(set(std)))(*dict.fromkeys(std))
            size = ctypes.c_size_t()
            _InitAttrList(None, 1, 0, ctypes.byref(size))
            buf = ctypes.create_string_buffer(size.value)
            _need(_InitAttrList(buf, 1, 0, ctypes.byref(size)), "InitializeProcThreadAttributeList")
            attrs = buf
            _need(_UpdateAttr(attrs, 0, 0x00020002, inherit, ctypes.sizeof(inherit), None, None), "UpdateProcThreadAttribute")
            si = _StartupInfoEx()
            si.StartupInfo.cb = ctypes.sizeof(si)
            si.StartupInfo.dwFlags = 0x100                                                       # STARTF_USESTDHANDLES
            si.StartupInfo.hStdInput, si.StartupInfo.hStdOutput, si.StartupInfo.hStdError = std
            si.lpAttributeList = ctypes.addressof(attrs)
            flags = 0x4 | 0x400 | 0x00080000                                    # suspended, unicode environment, extended startup information
            _need(_CreateAsUser(token, None, line, None, None, True, flags, envbuf, str(cwd), ctypes.byref(si), ctypes.byref(info)),
                  f"CreateProcessAsUser {exe}")
            self._process, self.pid = info.hProcess, info.dwProcessId
            if not _AssignJob(self._job, self._process):
                err = ctypes.get_last_error()
                _TerminateProcess(self._process, 1)
                raise SandboxError(f"AssignProcessToJobObject failed: {ctypes.WinError(err)}")
            _need(_ResumeThread(info.hThread) != 0xFFFFFFFF, "ResumeThread")
        except BaseException:
            self.close()
            raise
        finally:
            if attrs is not None:
                _DeleteAttrList(attrs)
            for h in [*made, info.hThread, token]:
                if h:
                    _CloseHandle(h)

    def poll(self) -> int | None:
        if self.returncode is None and self._process and _Wait(self._process, 0) == 0:
            code = W.DWORD()
            _need(_ExitCode(self._process, ctypes.byref(code)), "GetExitCodeProcess")
            self.returncode = code.value
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        if self.returncode is None:
            left = None if timeout is None else max(0, int(timeout * 1000))
            step = 200                                                          # short waits, so that Ctrl+C is seen
            while _Wait(self._process, step if left is None else min(step, left)) != 0:
                if left is not None:
                    left -= step
                    if left <= 0:
                        raise subprocess.TimeoutExpired("sandboxed command", timeout)
        return self.poll()

    def kill(self) -> None:
        if self._job:
            _TerminateJob(self._job, 1)

    def close(self) -> None:
        if self._process:
            self.poll()
        if self._job:
            _TerminateJob(self._job, 1)
            _CloseHandle(self._job)
            self._job = None
        if self._process:
            _Wait(self._process, 10_000)
            self.poll()
            _CloseHandle(self._process)
            self._process = None
        for p in self.cleanup:
            remove_tree(p)
        self.cleanup = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def _environment(env: dict | None, scratch: Path, probe: Path) -> dict:
    out = dict(os.environ if env is None else env)
    for k in list(out):
        if k.upper() in ("TEMP", "TMP", "TMPDIR", "PYTHONDONTWRITEBYTECODE", ENV_PROBE):
            del out[k]
    tmp = scratch / "tmp"
    tmp.mkdir(exist_ok=True)
    out.update(TEMP=str(tmp), TMP=str(tmp), TMPDIR=str(tmp), PYTHONDONTWRITEBYTECODE="1", **{ENV_PROBE: str(probe)})
    return out


def _probe_folder(scratch: Path) -> tuple[Path, bool]:
    """A normal (Medium) folder that the sandbox must not be able to write, and whether this process made it."""
    if integrity_level() >= 0x2000:
        probe = Path(tempfile.mkdtemp(prefix="torqva-sandbox-probe-"))
        (probe / PROBE_FILE).write_text("parent\n", encoding="utf-8")          # the positive control: the parent can write here
        if is_low_labelled(probe):
            shutil.rmtree(probe, ignore_errors=True)
            raise SandboxError(f"the temporary folder {probe.parent} is itself labelled Low, so nothing can be proven with it")
        return probe, True
    given = os.environ.get(ENV_PROBE)
    if not given or not (Path(given) / PROBE_FILE).is_file() or is_low_labelled(given) or _inside(Path(given), scratch):
        raise SandboxError(f"this process is already below Medium integrity and {ENV_PROBE} names no Medium folder to prove the protection with")
    return Path(given), False


_SELF_TEST = """
import os, sys
refused = 0
for name, mode in ((sys.argv[1] + os.sep + 'self_test.txt', 'w'), (sys.argv[1] + os.sep + 'existing.txt', 'a')):
    try:
        open(name, mode).close()
    except PermissionError:
        refused += 1
with open(sys.argv[2], 'w') as fh:
    fh.write('ok')
sys.exit(0 if refused == 2 else 3)
"""


def _prove(scratch: Path, env: dict, probe: Path) -> None:
    target = scratch / f"self_test_{os.urandom(4).hex()}.txt"
    log = scratch / "self_test.log"
    with open(log, "wb") as fh, Sandboxed([sys.executable, "-I", "-S", "-B", "-c", _SELF_TEST, str(probe), str(target)], scratch, env, fh) as p:
        code = p.wait(120)
    if code != 0 or not target.is_file() or (probe / "self_test.txt").exists():
        said = log.read_text(encoding="utf-8", errors="replace").strip()[-800:]
        raise SandboxError(f"self test failed (exit {code}; 3 = a write outside the scratch was NOT refused). Nothing was run. {said}")
    target.unlink()


def start(cmd: list[str], cwd, env: dict | None = None, scratch=None, stdout=None) -> Sandboxed:
    """Start `cmd` sandboxed. `env` replaces the environment as in subprocess; `stdout` is a file that takes stdout and stderr. Close the result."""
    if not available():
        raise SandboxError(unavailable_reason())
    own = scratch is None
    folder = new_scratch() if own else low_folder(scratch)
    probe, made = None, False
    try:
        probe, made = _probe_folder(folder)
        child_env = _environment(env, folder, probe)
        with _lock:
            if str(folder) not in _proven:
                _prove(folder, child_env, probe)
                _proven.add(str(folder))
        p = Sandboxed(cmd, cwd, child_env, stdout)
    except BaseException:
        for f, mine in ((folder, own), (probe, made)):
            if mine:
                shutil.rmtree(f, ignore_errors=True)
        raise
    p.cleanup = ([folder] if own else []) + ([probe] if made else [])
    return p


def run(cmd: list[str], cwd, env: dict | None = None, scratch=None, stdout=None, timeout: float | None = None) -> int:
    """Run to the end and return the exit code. A timeout ends the whole tree and raises subprocess.TimeoutExpired."""
    with start(cmd, cwd, env, scratch, stdout) as p:
        return p.wait(timeout)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scratch", type=Path, help="keep the writable folder here (must not exist yet, or be one made by an earlier run)")
    ap.add_argument("command", nargs=argparse.REMAINDER, help="-- followed by the command")
    a = ap.parse_args(argv)
    cmd = a.command[1:] if a.command[:1] == ["--"] else a.command
    if not cmd:
        ap.error("no command given")
    try:
        sys.stdout.flush()
        return run(cmd, os.getcwd(), scratch=a.scratch)
    except (SandboxError, FileNotFoundError) as e:
        print(f"sandbox: {e}", file=sys.stderr)
        return 125
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
