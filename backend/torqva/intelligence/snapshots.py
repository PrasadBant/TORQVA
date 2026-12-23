"""Fast, safe copies of cached analysis snapshots.

Every specialist engine caches its last result and hands a private copy to each caller, so a page, the Copilot or a downstream engine can never
alter the cached evidence or another caller's view. ``copy.deepcopy`` did that correctly but was the largest single CPU cost under load
(the same ~300 kB payloads copied by every request and by every downstream engine). A pickle round-trip produces the same independent copy of
plain JSON-like data about four times faster. Anything pickle cannot handle falls back to ``copy.deepcopy``, so behaviour never changes.
"""
from __future__ import annotations

import copy
import filecmp
import json
import logging
import os
import pickle
import shutil
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, TypeVar

T = TypeVar("T")
log = logging.getLogger("torqva.stores")


def clone(obj: T) -> T:
    """An independent copy of ``obj`` (nothing is shared with the original)."""
    try:
        return pickle.loads(pickle.dumps(obj, protocol=pickle.HIGHEST_PROTOCOL))
    except Exception:                                                    # noqa: BLE001 - unpicklable content: take the slow, general path
        return copy.deepcopy(obj)


class Frozen:
    """An engine's cached result, kept already serialised. ``thaw()`` returns what ``clone()`` of the original would, for about half the work: the
    pickling happens once when the result is stored, not again for every caller that reads it."""

    __slots__ = ("_blob", "_obj")

    def __init__(self, obj: Any):
        try:
            self._blob, self._obj = pickle.dumps(obj, protocol=pickle.HIGHEST_PROTOCOL), None
        except Exception:                                                # noqa: BLE001 - unpicklable content: keep a private copy instead
            self._blob, self._obj = None, copy.deepcopy(obj)

    def thaw(self) -> Any:
        return copy.deepcopy(self._obj) if self._blob is None else pickle.loads(self._blob)


# --------------------------------------------------------------------------------------------------------------------------------------------------
# JSON stores: one way to load, one way to save, one place that knows when either did not work (GET /api/torqva/health/software shows it)
# --------------------------------------------------------------------------------------------------------------------------------------------------
_problems: Dict[str, Dict[str, Any]] = {}         # path -> the store's current problem; a healthy store has no entry
_not_read: set = set()                            # paths whose content could not be read: never overwritten by this process
_problems_mu = threading.Lock()


def _problem(p: Path, state: str, detail: str) -> None:
    with _problems_mu:
        old = _problems.get(str(p)) or {}
        n = old.get("failed_saves", 0) + (state == "NOT_SAVED")
        _problems[str(p)] = {"file": p.name, "path": str(p), "state": state, "detail": detail, "at": time.time(), "failed_saves": n}
    if old.get("state") != state:                 # once per change of state, not once per save attempt
        log.error("store %s: %s: %s", p.name, state, detail)


def store_health() -> List[Dict[str, Any]]:
    """The stores with a problem: DAMAGED (the original was kept aside), PARTLY_DAMAGED, NOT_READ (locked at start-up: not overwritten) or NOT_SAVED."""
    with _problems_mu:
        return [dict(v) for v in _problems.values()]


def keep_original(p: Path, *, move: bool = True) -> Optional[Path]:
    """Keep a damaged file under a name no earlier damaged copy uses. None when it could not be kept."""
    for n in range(1, 1000):
        keep = p.with_suffix(".corrupt" if n == 1 else f".corrupt-{n}")
        if keep.exists():
            if not move and filecmp.cmp(p, keep, shallow=False):
                return keep                       # the same damaged file was already copied at an earlier start
            continue
        try:
            os.rename(p, keep) if move else shutil.copy2(p, keep)
            return keep
        except FileExistsError:
            continue
        except OSError:
            return None
    return None


def read_text_patiently(p: Path, attempts: int = 5) -> str:
    """Read a file that an antivirus or another process may hold for a moment (up to about half a second); then the OSError is the caller's."""
    for attempt in range(attempts):
        try:
            return p.read_text(encoding="utf-8")
        except FileNotFoundError:
            raise
        except OSError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.05 * (attempt + 1))
    raise AssertionError("unreachable")


def dict_rows(value: Any) -> List[Dict[str, Any]]:
    """The records of a stored list; anything that is not a record is left out (load_json_store notices and keeps the original file)."""
    return [r for r in value if isinstance(r, dict)] if isinstance(value, list) else []


def _bad_parts(raw: Dict[str, Any], lists: Sequence[str], maps: Sequence[str]) -> int:
    """How many stored values do not have the shape this program writes (records in lists, objects for the two modes)."""
    modes = raw.get("modes")
    if modes is None:
        scopes = [raw]
    elif not isinstance(modes, dict):
        return 1
    else:
        scopes = [raw] + [m for m in modes.values() if m is not None]
    bad = 0
    for sc in scopes:
        if not isinstance(sc, dict):
            bad += 1
            continue
        for k in lists:
            v = sc.get(k)
            bad += 0 if v is None else 1 if not isinstance(v, list) else sum(not isinstance(r, dict) for r in v)
        for k in maps:
            v = sc.get(k)
            bad += 0 if v is None else int(not isinstance(v, dict))
    return bad


def load_json_store(path: Any, apply: Callable[[Dict[str, Any]], None], *, reset: Optional[Callable[[], None]] = None, lists: Sequence[str] = (),
                    maps: Sequence[str] = ()) -> Optional[str]:
    """Read a JSON object store and hand it to ``apply``. Never raises for the file's content, so a damaged store never stops the application.

    * The file cannot be READ (locked by an antivirus or another process): that is not damage. It is retried briefly; if it stays unreadable the store starts
      empty and this process never writes that path, so the only copy is not replaced by an empty one.
    * The content is not a JSON object, or ``apply`` rejects it: the original is renamed to ``<name>.corrupt`` (or ``.corrupt-2`` ...) and the store starts empty.
    * Some values in ``lists`` / ``maps`` are not records: the valid ones are used and a copy of the original is kept.
    Returns None when the store is fine or absent, otherwise the reason (also listed by store_health())."""
    p = Path(path)
    with _problems_mu:
        _problems.pop(str(p), None)
        _not_read.discard(str(p))
    if not p.exists():
        return None
    try:
        text = read_text_patiently(p)
    except FileNotFoundError:
        return None
    except UnicodeDecodeError:
        text = ""                                 # not text at all: damaged
    except OSError as e:
        with _problems_mu:
            _not_read.add(str(p))
        why = f"could not be read ({e}); it is left untouched and changes are not saved until the backend is restarted with the file readable"
        _problem(p, "NOT_READ", why)
        return why
    try:
        raw = json.loads(text)
        if not isinstance(raw, dict):
            raise ValueError(f"expected a JSON object, found {type(raw).__name__}")
        bad = _bad_parts(raw, lists, maps)
        if isinstance(raw.get("modes"), dict):
            raw["modes"] = {k: v for k, v in raw["modes"].items() if isinstance(v, dict)}
        elif raw.get("modes") is not None:
            raw["modes"] = {}
        for sc in [raw, *((raw.get("modes") or {}).values())]:
            for k in lists:
                if sc.get(k) is not None:
                    sc[k] = dict_rows(sc[k])
            for k in maps:
                if sc.get(k) is not None and not isinstance(sc[k], dict):
                    sc[k] = {}
        apply(raw)
    except Exception as e:                        # noqa: BLE001 - whatever is wrong with the content, the original is kept and the application starts
        if reset is not None:
            reset()
        keep = keep_original(p)
        if keep is None:
            with _problems_mu:
                _not_read.add(str(p))
        why = f"damaged ({type(e).__name__}: {e}); " + (f"the original was kept as {keep.name} and the store starts empty" if keep else "it could not be set aside, so changes are not saved")
        _problem(p, "DAMAGED", why)
        return why
    if bad:
        keep = keep_original(p, move=False)
        why = f"{bad} damaged value(s) were left out, the valid records are used; " + (f"the original was kept as {keep.name}" if keep else "the original could not be copied")
        _problem(p, "PARTLY_DAMAGED", why)
        return why
    return None


def write_json_atomic(path: Any, data: Any, *, prefix: str = "torqva_", indent: Any = None, retries: int = 4) -> bool:
    """Write ``data`` as JSON next to ``path`` and replace it in one step; returns False when the write could not be completed (see store_health()).

    The store files are rewritten while pages poll and while Windows antivirus or a second process may briefly hold the target, which makes
    ``os.replace`` fail with PermissionError. The earlier per-engine code swallowed that error and left the temporary file behind (23 copies of a
    1.6 MB recommendation store had accumulated). This retries briefly and always removes its temporary file, so a failed save leaves nothing.
    The content is flushed to the disk before the rename (1 to 3 ms here), so a power loss leaves the old file or the new one, never an empty one."""
    p = Path(path)
    with _problems_mu:
        blocked = str(p) in _not_read
    if blocked and p.exists():
        return False                              # already reported by load_json_store: replacing it would destroy records this process never read
    tmp = None
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=prefix, suffix=".tmp", dir=str(p.parent))
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            # dumps, not dump: the same text, but encoded by the C encoder. dump walks the data in pure Python and was 5 to 10 times slower here.
            fh.write(json.dumps(data, indent=indent, separators=None if indent else (",", ":"), default=str))
            fh.flush()
            os.fsync(fh.fileno())
        for attempt in range(retries):
            try:
                os.replace(tmp, p)
                tmp = None
                with _problems_mu:
                    if (_problems.get(str(p)) or {}).get("state") == "NOT_SAVED":
                        del _problems[str(p)]
                return True
            except PermissionError:
                if attempt == retries - 1:
                    raise
                time.sleep(0.05 * (attempt + 1))
        return False
    except OSError as e:
        _problem(p, "NOT_SAVED", f"the last save failed ({e}); the file still holds the previous state")
        return False
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass
