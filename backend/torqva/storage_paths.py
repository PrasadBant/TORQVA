"""Where persistent stores live, decided in ONE place.

Policy (Phase 2 Final Corrections, task B): an engine constructed without an explicit path persists NOTHING. Only the application composition root
(`backend/main.py`, the real app) calls `set_app_data_dir()` with the real `backend/data`. Before this module, six engines fell back to the real
`backend/data/*.json` whenever `PYTEST_CURRENT_TEST` was unset, so any scratch script, benchmark helper or subprocess that built an engine without a path
silently loaded and rewrote the operator's real learning state (found 21 Dec 2026: a bench rig clock, 2027-01-15, inside the physical recovery store).

Resolution order for a store, first match wins:
  1. an explicit constructor argument (handled by the engine itself);
  2. the store's own environment variable (for example TORQVA_RECOVERY_FILE; handled by the engine);
  3. `default_store(name)`: `<TORQVA_DATA_DIR or the directory the composition root registered>/<name>`, otherwise None (no persistence).

`TORQVA_DATA_DIR` relocates the whole data root (used by tests and review environments to work on a COPY of backend/data).
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Optional

REAL_DATA_DIR = Path(__file__).resolve().parents[1] / "data"          # backend/data: the operator's real state; only the composition root may name it
_app_data_dir: Optional[Path] = None


def set_app_data_dir(path: Optional[Path]) -> None:
    """Called once by the application composition root (backend/main.py). Nothing else may call it."""
    global _app_data_dir
    _app_data_dir = Path(path) if path is not None else None


def app_data_dir() -> Optional[Path]:
    """The data root for this process, or None when nothing may persist. TORQVA_DATA_DIR wins over the registered directory."""
    env = os.environ.get("TORQVA_DATA_DIR")
    if env:
        return Path(env)
    if _app_data_dir is not None and "PYTEST_CURRENT_TEST" in os.environ and _same_dir(_app_data_dir, REAL_DATA_DIR):
        # A test that executes backend/main.py in-process (test_torqva_request_guard.py does) registers the real directory for the rest of the pytest
        # session; under pytest the real backend/data is never a default, whoever registered it. TORQVA_DATA_DIR (a copy) is still honoured above.
        return None
    return _app_data_dir


def _same_dir(a: Path, b: Path) -> bool:
    try:
        return Path(a).resolve() == Path(b).resolve()
    except OSError:
        return False


def default_store(filename: str) -> Optional[Path]:
    """The default location of one store file under the data root, or None (no persistence) when no data root is configured."""
    root = app_data_dir()
    return (root / filename) if root is not None else None


def scratch_dir(prefix: str = "torqva-scratch-") -> Path:
    """A new private temporary directory for state that must exist on disk but never be shared (keys, device configuration of a throw-away service)."""
    return Path(tempfile.mkdtemp(prefix=prefix))
