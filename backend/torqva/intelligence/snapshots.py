"""Fast, safe copies of cached analysis snapshots.

Every specialist engine caches its last result and hands a private copy to each caller, so a page, the Copilot or a downstream engine can never
alter the cached evidence or another caller's view. ``copy.deepcopy`` did that correctly but was the largest single CPU cost under load
(the same ~300 kB payloads copied by every request and by every downstream engine). A pickle round-trip produces the same independent copy of
plain JSON-like data about four times faster. Anything pickle cannot handle falls back to ``copy.deepcopy``, so behaviour never changes.
"""
from __future__ import annotations

import copy
import pickle
from typing import Any, TypeVar

T = TypeVar("T")


def clone(obj: T) -> T:
    """An independent copy of ``obj`` (nothing is shared with the original)."""
    try:
        return pickle.loads(pickle.dumps(obj, protocol=pickle.HIGHEST_PROTOCOL))
    except Exception:                                                    # noqa: BLE001 - unpicklable content: take the slow, general path
        return copy.deepcopy(obj)


def write_json_atomic(path: Any, data: Any, *, prefix: str = "torqva_", indent: Any = None, retries: int = 4) -> bool:
    """Write ``data`` as JSON next to ``path`` and replace it in one step; returns False when the write could not be completed.

    The store files are rewritten while pages poll and while Windows antivirus or a second process may briefly hold the target, which makes
    ``os.replace`` fail with PermissionError. The earlier per-engine code swallowed that error and left the temporary file behind (23 copies of a
    1.6 MB recommendation store had accumulated). This retries briefly and always removes its temporary file, so a failed save leaves nothing."""
    import json
    import os
    import tempfile
    import time
    from pathlib import Path
    p = Path(path)
    tmp = None
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=prefix, suffix=".tmp", dir=str(p.parent))
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=indent, separators=None if indent else (",", ":"), default=str)
        for attempt in range(retries):
            try:
                os.replace(tmp, p)
                tmp = None
                return True
            except PermissionError:
                time.sleep(0.05 * (attempt + 1))
        return False
    except OSError:
        return False
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass
