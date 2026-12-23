"""The fitted simulation models the suite reuses: a versioned cache in the OS temp folder, filled once before the parallel workers start.

The product's own store (torqva/sim_model_store.py) decides what is valid: the file name and header carry the engine version, the feature contract, the numpy
version and a SHA-256 of the fitting source, and the payload carries its own SHA-256. An entry made by other code is refitted, never used. Nothing here
records a test result. The uncached path is executed and compared on every complete run by test_torqva_p5_model_cache.py, and tests of the store itself use
their own empty folder.
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

SUPPLIES = (12.0, 13.4)                       # scenario runs, and the bare engine's nominal supply


def folder() -> Path:
    return Path(os.environ.get("TORQVA_TEST_MODEL_CACHE") or Path(tempfile.gettempdir()) / "torqva-test-models")


def warm() -> list:
    """Fit what is missing, in child processes. A failure is not hidden: the tests then fit in their own process and report it."""
    from torqva import sim_model_store as S
    own = os.environ.get("TORQVA_SIM_FIT_PROCESSES")
    os.environ["TORQVA_SIM_FIT_PROCESSES"] = "4"
    try:
        return S.prefit("noise_aware", SUPPLIES)
    finally:
        os.environ.pop("TORQVA_SIM_FIT_PROCESSES") if own is None else os.environ.update(TORQVA_SIM_FIT_PROCESSES=own)
