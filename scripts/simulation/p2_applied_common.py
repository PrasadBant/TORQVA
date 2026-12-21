"""Shared helpers for the Phase 2 applied-intelligence benchmarks (SIMULATION PERFORMANCE, not physical validation).

* applied data root: C:\\Users\\vishu\\Downloads\\Torqva-data\\phase2\\applied (outside the repository)
* seeds are disjoint from suite torqva-ai-bench-v1 (41001-41008 and its avoided list): dev from 51000, frozen test from 52000
* manifests are written and hashed BEFORE any engine is scored; the frozen-test directory carries ROLE_GUARDED.json and is never opened by a dev script
* the models are the ones the live bench_12v simulation uses (service.SimulationService._models_for): the research hypothesis and diagnostics models
  (compat_24v, applied in z-space) with a bench_12v-fitted baseline detector and thermal tracker
"""
from __future__ import annotations

import hashlib
import json
import os
import pickle
import sys
import time
from pathlib import Path

ROOT = Path(os.environ.get("TORQVA_P2_APPLIED", r"C:\Users\vishu\Downloads\Torqva-data\phase2\applied"))
BACKUP = Path(r"C:\Users\vishu\Downloads\Torqva-backups\ai-intelligence-v2\applied")
DEV_SEED0, TEST_SEED0 = 51000, 52000
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    h.update(Path(p).read_bytes())
    return h.hexdigest()


def write_manifest(dirpath: Path, name: str, payload: dict, guarded: bool = False) -> str:
    """Write <name>.json plus its sha256 sidecar; a guarded role also gets ROLE_GUARDED.json. Refuses to overwrite (a manifest is frozen once written)."""
    dirpath.mkdir(parents=True, exist_ok=True)
    f = dirpath / f"{name}.json"
    if f.exists():
        raise FileExistsError(f"{f} already exists; manifests are frozen once written")
    body = json.dumps(payload, sort_keys=True, indent=1)
    with open(f, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(body)
    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
    (dirpath / f"{name}.sha256").write_text(f"{digest}  {name}.json\n", encoding="utf-8")
    if guarded:
        (dirpath / "ROLE_GUARDED.json").write_text(json.dumps({"guarded": True, "reason": "frozen-test episodes: opened only in the final run through the harness access log"}), encoding="utf-8")
    return digest


def scenario_engine(seed: int):
    """A bench_12v engine with the scenario defaults applied exactly as Timeline.install does (12.0 V supply, 22 C ambient, firmware ramp), so a bare-engine rig
    sees the plant the live detector was fitted on. The bare engine's own nominal is 13.4 V (ROOT_CAUSE.md section 7)."""
    from torqva.simulation import experiments as ex
    sim = ex.new_engine(seed)
    ini = ex.INITIAL_DEFAULTS
    sim.set_supply_voltage(ini["supply_v"]); sim.set_ambient(ini["ambient_c"]); sim.set_ramp(ini["ramp_pct_per_s"], ini["ramp_pct_per_s"])
    return sim


def models(force: bool = False):
    """(det, tt, hm, dm) as the live bench_12v run uses them. Cached as a pickle so the minutes-long fit happens once."""
    cache = ROOT / "work" / "models_bench12v_v2.pkl"        # v2: the live bench detector is fitted on healthy scenario runs at 12 V (ROOT_CAUSE.md section 7); v1 (bare engine at 13.4 V) is kept as models_bench12v.pkl
    if cache.exists() and not force:
        return pickle.loads(cache.read_bytes())
    from torqva.analysis.evaluation import build_models
    from torqva.analysis.sim_evaluation import fit_live_bench_models
    t0 = time.time()
    det0, tt0, hm, dm, pred, sizes = build_models("noise_aware")
    bdet, btt, info = fit_live_bench_models(supply_v=12.0)
    out = (bdet, btt, hm, dm, {"build_s": round(time.time() - t0, 1), "fit_info": {k: v for k, v in info.items() if isinstance(v, (int, float, str, bool))},
                                "hypothesis_version": hm.version, "hypothesis_temp": hm.temp})
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_bytes(pickle.dumps(out))
    return out


def dm_variant(name: str):
    """Diagnostics (C4) outcome model variants: shipped | sticky (OOD kept after a test) | bench (outcome signatures fitted on bench_12v) | bench_sticky."""
    import copy
    det, tt, hm, dm, info = models()
    if name == "shipped":
        return dm
    if name == "sticky":
        d = copy.deepcopy(dm); d.ood_sticky = True; return d
    if name in ("bench", "bench_sticky"):
        cache = ROOT / "work" / "dm_bench12v_v2.pkl"
        if cache.exists():
            d = pickle.loads(cache.read_bytes())
        else:
            from torqva.analysis.diagnostics import DiagnosticsModel
            from torqva.simulation import experiments as ex
            d = DiagnosticsModel()
            d.learn(tt, setpoint=1500.0, seeds=(1, 2, 3), sim_factory=scenario_engine)
            d.fitted_on = "bench_12v"
            cache.write_bytes(pickle.dumps(d))
        d = copy.deepcopy(d); d.ood_sticky = (name == "bench_sticky"); return d
    raise ValueError(name)
