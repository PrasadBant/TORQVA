"""Shared set-up for the Phase 2 AI/ML data scripts (SIMULATED data only; nothing here opens a port or touches a device).

Importing this module (before any torqva import) isolates the process the way the test suite does (backend/tests/conftest.py is loaded as a module,
PYTEST_CURRENT_TEST is set) and points TORQVA_SIM_DATASETS_DIR at a directory OUTSIDE the repository, so a scratch job can never write backend/data.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
BACKEND = REPO / "backend"
DATA_ROOT = Path(os.environ.get("TORQVA_P2_DATA", r"C:\Users\vishu\Downloads\Torqva-data\phase2"))

sys.path.insert(0, str(BACKEND))
os.environ.setdefault("PYTEST_CURRENT_TEST", "p2_script")
os.environ.setdefault("PYTHONUTF8", "1")
if not os.environ.get("TORQVA_SIM_DATASETS_DIR"):
    os.environ["TORQVA_SIM_DATASETS_DIR"] = tempfile.mkdtemp(prefix="torqva-p2-simds-")
_spec = importlib.util.spec_from_file_location("torqva_conftest_env", BACKEND / "tests" / "conftest.py")
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)


def strip_wall(o: Any) -> Any:
    """Remove every wall-clock key (they differ between runs) so two evaluation results can be compared for equality."""
    if isinstance(o, dict):
        return {k: strip_wall(v) for k, v in o.items() if k not in ("wall_s", "wall_clock", "generation_s")}
    if isinstance(o, list):
        return [strip_wall(v) for v in o]
    return o


def digest(o: Any) -> str:
    return hashlib.sha256(json.dumps(strip_wall(o), sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")).hexdigest()


def diff(a: Any, b: Any, path: str = "", out: Any = None, limit: int = 40) -> list:
    """First `limit` differences between two JSON-like trees (exact equality, floats included)."""
    out = [] if out is None else out
    if len(out) >= limit:
        return out
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            if k not in a or k not in b:
                out.append(f"{path}/{k}: only in {'a' if k in a else 'b'}")
            else:
                diff(a[k], b[k], f"{path}/{k}", out, limit)
    elif isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            out.append(f"{path}: length {len(a)} != {len(b)}")
        for i, (x, y) in enumerate(zip(a, b)):
            diff(x, y, f"{path}[{i}]", out, limit)
    elif a != b:
        out.append(f"{path}: {a!r} != {b!r}")
    return out
