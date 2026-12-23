"""Run one command and end its whole process tree when the launcher that started this guard goes away, however it goes away.

    python process_guard.py -- <command> [args...]

The launcher (scripts/development/dev.mjs) starts the backend, the Vite dev server and the HTTPS gateway each through this guard. The guard watches its parent, the
launcher. When the launcher ends for ANY reason, including being killed outright (Task Manager, ``taskkill /F``, a closed terminal) where no signal handler can run, the
guard ends the command and everything the command started. Without it a killed launcher leaves its children running and holding their ports: uvicorn's ``--reload``
parent in particular starts the real server as a child, and once the parent is gone that child is no longer reachable through a process-tree kill.

How the launcher is watched: on Windows the guard opens the launcher's process handle at start (so the process id cannot be reused) and waits on it; elsewhere it notices
the parent id change. In a virtual environment on Windows the parent is only the environment's python.exe, a starter that runs the real interpreter as its child and
outlives the launcher; the guard then watches the starter's own parent. A pipe on stdin was tried first and does not work: Node's stdio pipe handle is inherited by the child, so the write end never closes. No
``os.kill(pid, 0)`` anywhere: on Windows that terminates the target instead of testing it.

The guard exits with the command's exit status (1 when the command was ended by a signal). Ctrl+C reaches the guard too: it ends the command and exits 0. Started by hand
from a shell, the guard watches that shell and ends the command when the shell goes."""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time


def _launcher_pid_windows(k32, parent: int) -> int:
    """The launcher's process id: the parent, or the parent's parent when the parent is the starter of this virtual environment."""
    import ctypes
    if os.path.normcase(sys.executable) == os.path.normcase(getattr(sys, "_base_executable", sys.executable)):
        return parent
    k32.QueryFullProcessImageNameW.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_uint32)]
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    query = ctypes.WinDLL("ntdll").NtQueryInformationProcess
    query.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p]
    h = k32.OpenProcess(0x1000, 0, parent)                  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return parent
    try:
        name, size = ctypes.create_unicode_buffer(32768), ctypes.c_uint32(32768)
        if not k32.QueryFullProcessImageNameW(h, 0, name, ctypes.byref(size)):
            return parent
        try:
            if not os.path.samefile(name.value, sys.executable):
                return parent
        except OSError:
            return parent
        info = (ctypes.c_void_p * 6)()                      # PROCESS_BASIC_INFORMATION; the last field is the id of the parent
        return int(info[5] or parent) if query(h, 0, info, ctypes.sizeof(info), None) == 0 else parent
    finally:
        k32.CloseHandle(h)


def wait_for_parent_exit() -> None:
    """Return when the process that started this guard has ended."""
    parent = os.getppid()
    if os.name == "nt":
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        k32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        h = k32.OpenProcess(0x00100000, 0, _launcher_pid_windows(k32, parent))          # SYNCHRONIZE
        if h:
            k32.WaitForSingleObject(h, 0xFFFFFFFF)          # INFINITE: signalled when the process ends
            return
        return                                              # the parent is already gone
    while os.getppid() == parent:
        time.sleep(0.5)


def end_tree(proc: subprocess.Popen) -> None:
    """End the command and every process it started. Windows: ``taskkill /T`` walks the tree from the command while it is still alive (so this must run before the
    command's own exit); elsewhere the command leads its own process group."""
    if proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
        else:
            os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        proc.kill()


def main(argv: list) -> int:
    if "--" not in argv or argv.index("--") == len(argv) - 1:
        print("usage: process_guard.py -- <command> [args...]", file=sys.stderr)
        return 2
    cmd = argv[argv.index("--") + 1:]
    try:
        child = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, start_new_session=(os.name != "nt"))
    except OSError as exc:
        print(f"process_guard: could not start {cmd[0]!r}: {exc}", file=sys.stderr)
        return 127
    ended_by_guard = threading.Event()

    def watch_launcher() -> None:
        wait_for_parent_exit()
        ended_by_guard.set()
        end_tree(child)

    threading.Thread(target=watch_launcher, daemon=True, name="guard-launcher-watch").start()
    try:
        code = child.wait()
    except KeyboardInterrupt:
        ended_by_guard.set()
        end_tree(child)
        code = child.wait()
    if ended_by_guard.is_set():
        return 0
    return code if code >= 0 else 1


if __name__ == "__main__":
    status = main(sys.argv[1:])
    sys.stdout.flush()
    sys.stderr.flush()
    # Windows reports an NTSTATUS exit (e.g. 0xC000013A, a console Ctrl+C or close) as an unsigned 32-bit value, which overflows the C int that
    # os._exit takes: the same 32 bits as a signed int pass the real status on instead of crashing the guard with an OverflowError.
    if status > 0x7FFFFFFF:
        status -= 1 << 32
    os._exit(status)          # not sys.exit: the watcher thread is still blocked reading the pipe, and normal interpreter shutdown with a thread blocked there crashes on Windows
                              # (exit status 0xC0000005), which would replace the command's real status
