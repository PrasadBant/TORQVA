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

These are defaults. `write_guard.py` is the barrier behind them for tests, probes and isolated instances: it refuses the write itself, and is active here when a parent
process armed it or when TORQVA_DATA_DIR points away from the real folders.
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Optional

from torqva import write_guard

REAL_DATA_DIR = Path(__file__).resolve().parents[1] / "data"          # backend/data: the operator's real state; only the composition root may name it
_app_data_dir: Optional[Path] = None
_scratch_root: Optional[Path] = None
write_guard.install_if_armed()
write_guard.install_if_isolated(os.environ.get("TORQVA_DATA_DIR"))


def set_app_data_dir(path: Optional[Path]) -> None:
    """Called once by the application composition root (backend/main.py). Nothing else may call it."""
    global _app_data_dir
    _app_data_dir = Path(path) if path is not None else None


def app_data_dir() -> Optional[Path]:
    """The data root for this process, or None when nothing may persist. TORQVA_DATA_DIR wins over the registered directory."""
    env = os.environ.get("TORQVA_DATA_DIR")
    if env:
        return Path(env)
    if _app_data_dir is not None and _under_pytest() and _same_dir(_app_data_dir, REAL_DATA_DIR):
        # A test that executes backend/main.py in-process (test_torqva_request_guard.py does) registers the real directory for the rest of the pytest
        # session; under pytest the real backend/data is never a default, whoever registered it. TORQVA_DATA_DIR (a copy) is still honoured above.
        return None
    return _app_data_dir


def _under_pytest() -> bool:
    """PYTEST_CURRENT_TEST exists only while a test phase runs; PYTEST_VERSION exists for the whole session, so a background thread or a hook that runs between
    two tests is covered as well (found 23 Dec 2026: a session hook wrote fixture rows into backend/data after a test had imported main)."""
    return "PYTEST_CURRENT_TEST" in os.environ or "PYTEST_VERSION" in os.environ


def _same_dir(a: Path, b: Path) -> bool:
    try:
        return Path(a).resolve() == Path(b).resolve()
    except OSError:
        return False


def default_store(filename: str) -> Optional[Path]:
    """The default location of one store file under the data root, or None (no persistence) when no data root is configured."""
    root = app_data_dir()
    return (root / filename) if root is not None else None


def store_or_scratch(relative: str) -> Path:
    """For a store that must be a real path (a release library, a capture folder, a ledger): the data root when one is configured, otherwise a private throw-away directory of
    this process. Never the operator's real data."""
    return default_store(relative) or _process_scratch() / relative


def recording_metadata_store(filename: str) -> Path:
    """The recording index and annotations. The application keeps them in backend/torqva/data (their location since before this module); a relocated root keeps its own copy."""
    root = app_data_dir()
    if root is not None and _same_dir(root, REAL_DATA_DIR):
        return REAL_DATA_DIR.parent / "torqva" / "data" / filename
    return store_or_scratch(filename)


def recordings_dir() -> Optional[Path]:
    """Where a recorder with no directory of its own may write: None = the application's ./sessions; otherwise the relocated root's folder or a throw-away one."""
    root = app_data_dir()
    if root is not None and _same_dir(root, REAL_DATA_DIR):
        return None
    return store_or_scratch("sessions")


def _process_scratch() -> Path:
    global _scratch_root
    if _scratch_root is None:
        _scratch_root = scratch_dir("torqva-unconfigured-")
    return _scratch_root


def scratch_dir(prefix: str = "torqva-scratch-") -> Path:
    """A new private temporary directory for state that must exist on disk but never be shared (keys, device configuration of a throw-away service)."""
    return Path(tempfile.mkdtemp(prefix=prefix))
