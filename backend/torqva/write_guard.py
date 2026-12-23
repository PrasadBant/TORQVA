"""Refuses file writes below the operator's real data, whatever the code decides about paths. For tests, probes and isolated runs; the application never installs it.

`storage_paths.py` decides where a store lives by default. That is a convention: on 23 Dec 2026 a pytest plugin ran between two tests, the convention did not apply, and four
real stores received fixture rows. This module is the barrier behind it: a Python audit hook that sees the operation itself (open for writing, rename, delete, copy, SQLite).

* `install()` protects this process. It cannot be removed again while the process lives.
* `arm()` also protects every child Python process that imports `torqva`: they inherit ENV_LOG and `storage_paths` installs the guard on import.
* Every refusal is written to a log, because the engines catch a failed save. A run whose log is not empty has failed.

Not covered: a program that is not Python, or a Python child that never imports `torqva`.
"""
from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path
from typing import Iterable, List, Optional

ENV_LOG = "TORQVA_WRITE_GUARD_LOG"
REPO = Path(__file__).resolve().parents[2]
REAL_FOLDERS = ("backend/data", "backend/sessions", "backend/torqva/data", "sessions")

_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
_FIRST = {"os.mkdir", "os.remove", "os.rmdir", "os.truncate", "shutil.rmtree", "sqlite3.connect"}
_SECOND = {"os.link", "os.symlink", "shutil.copyfile", "shutil.copytree", "_winapi.CopyFile2"}      # the source is only read
_BOTH = {"os.rename", "shutil.move"}
_protected: List[str] = []
_log: Optional[str] = None
_hooked = False
_busy = threading.local()


def _norm(p) -> Optional[str]:
    if not isinstance(p, (str, bytes, os.PathLike)):
        return None                                                  # an open file descriptor: it was checked when it was opened
    return os.path.normcase(os.path.realpath(os.fsdecode(p)))        # realpath: a link into the real data is the real data


def is_protected(path) -> bool:
    a = _norm(path)
    return a is not None and any(a == d or a.startswith(d + os.sep) for d in _protected)


def _targets(event: str, args) -> tuple:
    if event == "open":
        mode, flags = args[1], (args[2] if len(args) > 2 else 0) or 0
        write = any(c in mode for c in "wax+") if isinstance(mode, str) else bool(flags & _WRITE_FLAGS)
        return (args[0],) if write else ()
    if event == "sqlite3.connect":
        name = os.fsdecode(args[0]) if isinstance(args[0], (str, bytes, os.PathLike)) else ""
        if name.startswith("file:"):
            return () if "mode=ro" in name else (name[5:].split("?")[0],)
        return (name,) if name and name != ":memory:" else ()
    if event == "os.mkdir":
        return () if os.path.isdir(args[0]) else (args[0],)          # mkdir(exist_ok=True) on an existing folder changes nothing
    if event in _FIRST:
        return (args[0],)
    if event in _SECOND:
        return (args[1],)
    return (args[0], args[1]) if event in _BOTH else ()


def _hook(event: str, args) -> None:
    if event != "open" and event not in _FIRST and event not in _SECOND and event not in _BOTH:
        return
    if getattr(_busy, "on", False):
        return
    _busy.on = True
    try:
        for t in _targets(event, args):
            if is_protected(t):
                if _log:
                    with open(_log, "a", encoding="utf-8") as fh:
                        fh.write(f"{time.time():.3f} pid {os.getpid()} {event} {os.fsdecode(t)}\n")
                raise PermissionError(f"write to real data refused ({event}): {os.fsdecode(t)}")
    finally:
        _busy.on = False


def install(log, repos: Iterable[Path] = (REPO,)) -> None:
    global _log, _hooked
    _log = str(log)
    for r in repos:
        for d in REAL_FOLDERS:
            p = _norm(Path(r) / d)
            if p not in _protected:
                _protected.append(p)
    if not _hooked:
        _hooked = True
        sys.addaudithook(_hook)


def arm(log) -> None:
    os.environ[ENV_LOG] = str(log)
    install(log)


def install_if_armed() -> None:
    if os.environ.get(ENV_LOG):
        install(os.environ[ENV_LOG])


def refusals(log) -> List[str]:
    try:
        return Path(log).read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
