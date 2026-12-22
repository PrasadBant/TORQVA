"""Lazy, cached, observable fitting of the live Simulation detector (bench_12v).

Why this module exists (Phase 2 final corrections, task A): the backend used to fit the research set and two live detectors on a background thread at EVERY
boot, including Physical mode (measured before the change: 52.5 CPU-seconds and 418 MB peak in the first 90 s of an idle Physical boot, p95 latency 138 ms
of a cheap authenticated route; docs/reports/ai-intelligence-v2/evidence/startup_measurements.json). Now nothing is fitted until Simulation needs it.

* One fit per (fit configuration) key, held under a per-key lock, so concurrent first requests never train twice.
* A versioned on-disk cache (env TORQVA_SIM_MODEL_CACHE, else <data root>/sim_model_cache; none when neither exists, for example in a test process).
  A cache entry is valid only when every part of its key matches: the cache schema, the feature-contract version, the physics-engine version, the fit
  configuration (supply, speeds, seeds, duration, thermal mode) and a SHA-256 of the fitting source code. Anything else (a different key, a failed payload
  checksum, a malformed header, an unpickling error, a result of the wrong shape) is refitted and overwritten, never used.
* The file is self-written: a JSON header line, then a pickle whose SHA-256 the header carries. The pickle is read only after that hash matches, by an
  unpickler that accepts nothing outside numpy, collections and torqva classes.
* `status()` reports not_initialised / fitting / ready / failed, with the version, the supply, whether the model came from the cache or a fit, and the error.
* A failed fit raises ModelUnavailable. Callers must not substitute another model: a Simulation start reports "model unavailable" instead.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import pickle
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from torqva.shared.interpreter import short_turns

CACHE_SCHEMA = "torqva.sim.model_cache/1"
MAX_HELD = 8                 # fitted supplies kept in memory and listed in status(): a scenario may ask for any supply in its range; a dropped one reloads from disk
_FIT_SOURCES = ("analysis/sim_evaluation.py", "analysis/detection.py", "research/c1_robust.py", "simulation/sim.py", "simulation/experiments.py",
                "simulation/faults.py", "simulation/sensors.py", "simulation/feature_contract.py", "simulation/simdevice.py", "simulation/scenarios.py")


class ModelUnavailable(RuntimeError):
    """The simulation model needed for this run could not be initialised. The run must not start (and no incident pipeline decision may be made)."""


def fit_code_hash() -> str:
    """SHA-256 over the source files that determine a fit, so any change to them invalidates every cache entry."""
    root = Path(__file__).resolve().parent
    h = hashlib.sha256()
    for rel in _FIT_SOURCES:
        p = root / rel
        h.update(rel.encode())
        h.update(p.read_bytes().replace(b"\r\n", b"\n") if p.exists() else b"<missing>")        # line endings do not change behaviour
    return h.hexdigest()


def _versions() -> Dict[str, str]:
    from torqva.simulation import sim as _sim
    from torqva.simulation.feature_contract import FEATURE_SCHEMA_VERSION
    return {"feature_contract": FEATURE_SCHEMA_VERSION, "engine": str(getattr(_sim, "ENGINE_VERSION", "unknown"))}


def fit_key(supply_v: float, speeds: Sequence[float], seeds: Sequence[int], duration_s: int, thermal: str) -> Dict[str, Any]:
    return {"schema": CACHE_SCHEMA, **_versions(), "supply_v": round(float(supply_v), 3), "speeds_rpm": [float(x) for x in speeds], "seeds": [int(x) for x in seeds],
            "duration_s": int(duration_s), "thermal": str(thermal), "fit_code_sha256": fit_code_hash()}


def key_digest(key: Dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()


def cache_dir() -> Optional[Path]:
    env = os.environ.get("TORQVA_SIM_MODEL_CACHE")
    if env:
        return Path(env)
    from torqva.storage_paths import app_data_dir
    root = app_data_dir()
    return (root / "sim_model_cache") if root is not None else None


class _SafeUnpickler(pickle.Unpickler):
    _OK_PREFIX = ("numpy", "torqva.", "collections")
    _OK_BUILTINS = {"dict", "list", "set", "frozenset", "tuple", "float", "int", "str", "bool", "complex", "bytes", "bytearray", "slice", "range", "object"}

    def find_class(self, module: str, name: str):
        if (module == "builtins" and name in self._OK_BUILTINS) or module in ("copyreg", "_codecs") or module.startswith(self._OK_PREFIX):
            return super().find_class(module, name)
        raise pickle.UnpicklingError(f"cache refuses {module}.{name}")


def _valid_result(res: Any) -> bool:
    try:
        det, tt, info = res
        return hasattr(det, "score") and hasattr(det, "coverage") and hasattr(tt, "update") and isinstance(info, dict) and "supply_v" in info
    except Exception:                                              # noqa: BLE001
        return False


def write_cache(path: Path, key: Dict[str, Any], result: Tuple[Any, Any, Dict[str, Any]]) -> None:
    payload = pickle.dumps(result, protocol=4)
    header = {"schema": CACHE_SCHEMA, "key": key, "payload_sha256": hashlib.sha256(payload).hexdigest(), "payload_bytes": len(payload), "written_at": time.time()}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_bytes(json.dumps(header, sort_keys=True).encode() + b"\n" + payload)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)                                   # gone after a successful replace; removed when the write failed


def read_cache(path: Path, key: Dict[str, Any]) -> Optional[Tuple[Any, Any, Dict[str, Any]]]:
    """The cached result when the file is valid for exactly this key; None for anything else (the caller refits)."""
    try:
        raw = path.read_bytes()
        head, _, payload = raw.partition(b"\n")
        header = json.loads(head.decode("utf-8"))
        if header.get("schema") != CACHE_SCHEMA or header.get("key") != key:
            return None
        if len(payload) != header.get("payload_bytes") or hashlib.sha256(payload).hexdigest() != header.get("payload_sha256"):
            return None
        res = _SafeUnpickler(io.BytesIO(payload)).load()
        return res if _valid_result(res) else None
    except Exception:                                              # noqa: BLE001 - a corrupt or foreign file is a miss, never a model
        return None


class LiveFitManager:
    def __init__(self) -> None:
        self._mu = threading.Lock()
        self._locks: Dict[str, threading.Lock] = {}
        self._mem: Dict[str, Tuple[Any, Any, Dict[str, Any]]] = {}
        self._status: Dict[str, Dict[str, Any]] = {}
        self._warm_thread: Optional[threading.Thread] = None

    # ------------------------------------------------------------------ fitting
    def get(self, supply_v: float, *, speeds: Optional[Sequence[float]] = None, seeds: Optional[Sequence[int]] = None, duration_s: Optional[int] = None,
            thermal: str = "fit") -> Tuple[Any, Any, Dict[str, Any]]:
        from torqva.analysis import sim_evaluation as se
        speeds = tuple(se.LIVE_FIT_SPEEDS_RPM if speeds is None else speeds)
        seeds = tuple(se.LIVE_FIT_SEEDS if seeds is None else seeds)
        duration_s = int(se.LIVE_FIT_DURATION_S if duration_s is None else duration_s)
        try:
            key = fit_key(supply_v, speeds, seeds, duration_s, thermal)
        except Exception as e:                                     # noqa: BLE001
            raise ModelUnavailable(f"cannot identify the model version: {type(e).__name__}: {e}") from e
        kid = key_digest(key)
        with self._mu:
            lock = self._locks.setdefault(kid, threading.Lock())
            hit = self._held(kid)
        if hit is not None:
            return hit
        with lock:                                                 # the per-key lock is held across the whole fit: no duplicate concurrent training
            with self._mu:
                hit = self._held(kid)
            if hit is not None:
                return hit
            t0 = time.time()
            self._set(kid, state="fitting", supply_v=key["supply_v"], started_at=t0, error=None)
            try:
                res, source = None, "fit"
                cdir = cache_dir()
                path = (cdir / f"live_fit_{kid[:24]}.bin") if cdir is not None else None
                if path is not None and path.exists():
                    res = read_cache(path, key)
                    if res is not None:
                        source = "cache"
                if res is None:
                    with short_turns():
                        res = se.fit_live_bench_models(supply_v=supply_v, speeds=speeds, seeds=seeds, duration_s=duration_s, thermal=thermal)
                    if not _valid_result(res):
                        raise ModelUnavailable("the fit returned an unexpected result")
                    if path is not None:
                        try:
                            write_cache(path, key, res)
                        except Exception:                          # noqa: BLE001 - a cache that cannot be written costs time next boot, never correctness
                            pass
                with self._mu:
                    self._mem[kid] = res
                    while len(self._mem) > MAX_HELD:                  # least recently used first
                        old = next(iter(self._mem))
                        del self._mem[old]
                        self._status.pop(old, None)
                self._set(kid, state="ready", source=source, finished_at=time.time(), elapsed_s=round(time.time() - t0, 2), fitted_on=res[2].get("fitted_on"),
                          versions={k: key[k] for k in ("feature_contract", "engine")}, fit_code_sha256=key["fit_code_sha256"][:12], cache_file=(path.name if path else None))
                return res
            except Exception as e:                                 # noqa: BLE001
                self._set(kid, state="failed", error=f"{type(e).__name__}: {e}"[:300], finished_at=time.time())
                if isinstance(e, ModelUnavailable):
                    raise
                raise ModelUnavailable(f"live detector fit failed for supply {key['supply_v']} V: {type(e).__name__}: {e}") from e

    def _held(self, kid: str) -> Optional[Tuple[Any, Any, Dict[str, Any]]]:
        """The fitted result in memory, marked most recently used. The caller holds self._mu."""
        hit = self._mem.pop(kid, None)
        if hit is not None:
            self._mem[kid] = hit
        return hit

    def _set(self, kid: str, **kw: Any) -> None:
        with self._mu:
            self._status.setdefault(kid, {"id": kid[:12]}).update(kw)
            failed = [k for k, v in self._status.items() if v.get("state") == "failed"]
            for old in failed[:-MAX_HELD]:                            # failures hold no model but must not pile up either
                del self._status[old]

    # ------------------------------------------------------------------ status
    def status(self) -> Dict[str, Any]:
        with self._mu:
            items = [dict(v) for v in self._status.values()]
        items.sort(key=lambda x: x.get("supply_v") or 0.0)
        states = {i["state"] for i in items}
        state = "fitting" if "fitting" in states else ("failed" if "failed" in states else ("ready" if states else "not_initialised"))
        cdir = cache_dir()
        return {"state": state, "models": items, "cache_dir_configured": cdir is not None,
                "note": {"not_initialised": "no simulation model has been fitted in this process; the first Simulation start (or a warm request) fits or loads one",
                         "fitting": "a simulation model is being fitted or loaded; a Simulation start waits for it and makes no pipeline decision before it is ready",
                         "ready": "the live detector for the listed supply is available", "failed": "the live detector could not be initialised; a Simulation start reports 'model unavailable'"}[state]}

    def is_ready(self, supply_v: float) -> bool:
        s = round(float(supply_v), 3)
        with self._mu:
            return any(v.get("state") == "ready" and v.get("supply_v") == s for v in self._status.values())

    # ------------------------------------------------------------------ explicit warm request
    def warm(self, supplies: Sequence[float], on_done: Any = None) -> bool:
        """Fit (or load) the listed supplies on a background thread. False when a warm run is already in progress (no second thread, no duplicate work)."""
        with self._mu:
            if self._warm_thread is not None and self._warm_thread.is_alive():
                return False

            def run() -> None:
                for s in supplies:
                    try:
                        self.get(s)
                    except ModelUnavailable:
                        pass                                       # recorded in the status; the next start reports it
                if on_done is not None:
                    try:
                        on_done()
                    except Exception:                              # noqa: BLE001
                        pass
            self._warm_thread = threading.Thread(target=run, name="torqva-sim-model-warm", daemon=True)
            self._warm_thread.start()
            return True


LIVE = LiveFitManager()
