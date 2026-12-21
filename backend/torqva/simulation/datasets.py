"""Synthetic dataset generation on the bench_12v engine. Everything here is provenance SIMULATED, origin `simulation`.

Layout of one dataset directory `<root>/<dataset_id>/`:

    telemetry.csv   experiment_id + FEATURE_COLUMNS            (what a model may see: no fault, hypothesis, severity or split)
    labels.csv      experiment_id + LABEL_COLUMNS              (ground truth, a separate file, never merged into telemetry)
    scenarios.json  the scenario of every experiment           (contains the injected faults: label side)
    splits.json     {"train": [...], "val": [...], "test": [...]}   split BY EXPERIMENT, stratified by class
    manifest.json   provenance, engine version + parameter hash, spec, seeds, units, sampling, label definitions, quality, file hashes

Same spec -> byte-identical data files. Wall-clock values live only under the manifest's `wall_clock` key, which `content_hash` excludes.
Datasets are never written into, or read as, physical recordings: the writer refuses a directory that holds recordings and the loader
refuses a manifest whose provenance is not SIMULATED.
"""
from __future__ import annotations

import csv
import dataclasses
import hashlib
import io
import json
import os
import re
import shutil
import threading
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Tuple

import numpy as np

from torqva.simulation import experiments as ex
from torqva.simulation.jobs import Cancelled

DATASET_SCHEMA = "torqva.sim.dataset/1"
DATASET_VERSION = "1.0"
GENERATOR = "backend/torqva/simulation/datasets.py:generate_dataset"
DATA_FILES = ("telemetry.csv", "labels.csv", "scenarios.json", "splits.json")
SPLITS = ("train", "val", "test")
_MASK = 0xFFFFFFFF
_ID_RE = re.compile(r"^simds_[0-9a-f]{12}$")
# files that mark a directory as holding physical recordings (backend/torqva/telemetry/recording.py layout)
_PHYSICAL_MARKERS = ("readings.csv", "session.json", "recording_manifest.json", "events.csv")

DEFAULT_FAULT_CLASSES = ("rotor_imbalance", "mechanical_looseness", "excess_friction", "cooling_degradation", "supply_fluctuation",
                         "sensor_drift", "bearing_degradation")
UNITS = {"t": "s (virtual simulation time)", "rpm": "rpm", "setpoint": "rpm", "duty": "percent", "voltage": "V", "current": "A", "power": "W",
         "housing": "degC", "ambient": "degC", "vib_rms": "g", "v1x": "g", "v2x": "g", "v3x": "g", "vhf": "g", "vib_crest": "ratio",
         "vib_dom_freq": "Hz", "sound_dbfs": "dBFS (uncalibrated, not dB SPL)"}
SAMPLING = {"window_s": 1.0, "window_hz": 1.0,
            "note": "One feature row per 1 s window. The engine's raw sensor streams (for example the ADXL345 at 800 Hz) are summarised into the window "
                    "features and are not stored in the dataset."}


class DatasetProvenanceError(RuntimeError):
    """The directory or manifest is not a SIMULATED simulation dataset (or holds physical recordings)."""


# --------------------------------------------------------------------------------------------- spec
@dataclass
class DatasetSpec:
    n_experiments: int = 30
    speed_range: Tuple[float, float] = (600.0, 2000.0)
    load_range: Tuple[float, float] = (0.0, 0.03)           # the 12 V bench supply sags below 6 V (a protective trip) under much more load
    fault_classes: Tuple[str, ...] = DEFAULT_FAULT_CLASSES
    severity_range: Tuple[float, float] = (0.3, 0.9)
    duration_s: int = 240
    base_seed: int = 1000
    seeds: Optional[Tuple[int, ...]] = None                       # explicit per-experiment seeds (length n_experiments); overrides base_seed
    noise_profiles: Dict[str, float] = field(default_factory=lambda: {"nominal": 1.0})
    class_distribution: Optional[Dict[str, float]] = None         # class (or "healthy") -> weight; default uniform over healthy + fault_classes
    split_fractions: Tuple[float, float, float] = (0.6, 0.2, 0.2)
    recovery_fraction: float = 0.0                                 # fraction of faulty experiments whose fault is removed at ~onset + 0.3 duration
    supply_v: float = 12.0
    ambient_range: Tuple[float, float] = (20.0, 25.0)
    fault_ramp_s: float = 10.0

    def validate(self) -> "DatasetSpec":
        errs: List[str] = []
        if not isinstance(self.n_experiments, int) or isinstance(self.n_experiments, bool) or not (1 <= self.n_experiments <= 5000):
            errs.append("n_experiments must be an integer 1..5000")
        for name, rng, lo, hi in (("speed_range", self.speed_range, *ex.RPM_RANGE), ("load_range", self.load_range, *ex.LOAD_RANGE),
                                  ("severity_range", self.severity_range, 0.01, 1.0), ("ambient_range", self.ambient_range, *ex.AMBIENT_RANGE)):
            if len(rng) != 2 or not all(ex._is_num(x) for x in rng) or not (lo <= rng[0] <= rng[1] <= hi):
                errs.append(f"{name} must be (low, high) within {lo}..{hi}, got {tuple(rng)}")
        if not ex._is_num(self.duration_s) or not (60 <= self.duration_s <= ex.MAX_DURATION_S) or int(self.duration_s) != self.duration_s:
            errs.append("duration_s must be a whole number of seconds, 60..21600")
        kinds = ex.fault_kinds()
        bad = [k for k in self.fault_classes if k not in kinds]
        if bad:
            errs.append(f"unknown fault classes {bad}")
        if not (isinstance(self.base_seed, int) and 0 <= self.base_seed <= ex.SEED_MAX):
            errs.append("base_seed must be an integer in 0..2^32-1")
        if self.seeds is not None:
            if len(self.seeds) != self.n_experiments or len(set(self.seeds)) != len(self.seeds):
                errs.append("seeds must hold exactly n_experiments distinct values")
            elif not all(isinstance(s, int) and 0 <= s <= ex.SEED_MAX for s in self.seeds):
                errs.append("every seed must be an integer in 0..2^32-1")
        if not self.noise_profiles or not all(ex._is_num(v) and 0 <= v <= 10 for v in self.noise_profiles.values()):
            errs.append("noise_profiles must map names to noise scales 0..10")
        sf = self.split_fractions
        if len(sf) != 3 or any(not ex._is_num(x) or x < 0 for x in sf) or abs(sum(sf) - 1.0) > 1e-9 or sf[0] <= 0:
            errs.append("split_fractions must be (train, val, test), non-negative, train > 0, summing to 1")
        if self.class_distribution is not None:
            allowed = set(self.fault_classes) | {"healthy"}
            if (set(self.class_distribution) - allowed) or any((not ex._is_num(w)) or w < 0 for w in self.class_distribution.values()) \
                    or sum(self.class_distribution.values()) <= 0:
                errs.append("class_distribution keys must be 'healthy' or fault_classes, weights >= 0 with a positive sum")
        if not (ex._is_num(self.recovery_fraction) and 0 <= self.recovery_fraction <= 1):
            errs.append("recovery_fraction must be 0..1")
        if not (ex._is_num(self.supply_v) and ex.SUPPLY_RANGE[0] <= self.supply_v <= ex.SUPPLY_RANGE[1]):
            errs.append("supply_v out of range")
        if errs:
            raise ex.ScenarioError(errs)
        return self

    def to_dict(self) -> Dict[str, Any]:
        d = dataclasses.asdict(self)
        for k in ("speed_range", "load_range", "severity_range", "ambient_range", "split_fractions", "fault_classes"):
            d[k] = list(d[k])
        d["seeds"] = list(self.seeds) if self.seeds is not None else None
        d["noise_profiles"] = dict(sorted(self.noise_profiles.items()))
        return d

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "DatasetSpec":
        """Validating constructor; raises ValueError (ScenarioError) with every problem on bad input."""
        if not isinstance(d, dict):
            raise ex.ScenarioError(["dataset spec must be an object"])
        known = {f.name for f in dataclasses.fields(cls)}
        extra = set(d) - known
        if extra:
            raise ex.ScenarioError([f"unknown dataset spec fields {sorted(extra)}"])
        kw = dict(d)
        try:
            for k in ("speed_range", "load_range", "severity_range", "ambient_range", "split_fractions", "fault_classes", "seeds"):
                if kw.get(k) is not None:
                    kw[k] = tuple(kw[k])
            return cls(**kw).validate()
        except TypeError as exc:
            raise ex.ScenarioError([str(exc)])

    def spec_hash(self) -> str:
        return hashlib.sha256(json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------------------------- planning
def _class_labels(spec: DatasetSpec) -> List[str]:
    classes = ["healthy"] + [c for c in spec.fault_classes if c != "healthy"]
    dist = spec.class_distribution or {c: 1.0 for c in classes}
    classes = [c for c in classes if dist.get(c, 0.0) > 0]
    w = np.array([dist[c] for c in classes], dtype=float)
    w = w / w.sum()
    n = spec.n_experiments
    raw = w * n
    counts = np.floor(raw).astype(int)
    for i in np.argsort(-(raw - counts), kind="stable")[: n - counts.sum()]:      # largest remainder
        counts[i] += 1
    labels = [c for c, k in zip(classes, counts) for _ in range(int(k))]
    np.random.RandomState(spec.base_seed & _MASK).shuffle(labels)
    return labels


def _assign_splits(ids_by_class: Dict[str, List[str]], fractions: Sequence[float], seed: int) -> Dict[str, List[str]]:
    """Stratified by class, whole experiments only. A class with >= 3 experiments gets at least one in val and in test when their fraction is > 0."""
    rng = np.random.RandomState((seed + 7) & _MASK)
    out: Dict[str, List[str]] = {s: [] for s in SPLITS}
    for cls in sorted(ids_by_class):
        ids = list(ids_by_class[cls])
        rng.shuffle(ids)
        n = len(ids)
        n_val = int(round(fractions[1] * n))
        n_test = int(round(fractions[2] * n))
        if n >= 3:
            n_val = max(n_val, 1) if fractions[1] > 0 else 0
            n_test = max(n_test, 1) if fractions[2] > 0 else 0
        while n_val + n_test >= n:
            if n_val >= n_test and n_val > 0:
                n_val -= 1
            elif n_test > 0:
                n_test -= 1
            else:
                break
        out["test"] += ids[:n_test]
        out["val"] += ids[n_test:n_test + n_val]
        out["train"] += ids[n_test + n_val:]
    return {s: sorted(v) for s, v in out.items()}


def plan_experiments(spec: DatasetSpec) -> List[Dict[str, Any]]:
    """Deterministic experiment plan: [{experiment_id, class, noise_profile, scenario, split}]. Depends only on the spec."""
    spec.validate()
    labels = _class_labels(spec)
    names = sorted(spec.noise_profiles)
    plan: List[Dict[str, Any]] = []
    for i, cls in enumerate(labels):
        rng = np.random.RandomState((spec.base_seed * 7919 + i * 104729 + 13) & _MASK)
        seed = spec.seeds[i] if spec.seeds is not None else (spec.base_seed * 1_000_003 + i * 7_919 + 1) & _MASK
        rpm = float(round(rng.uniform(*spec.speed_range) / 10.0) * 10.0)
        load = round(float(rng.uniform(*spec.load_range)), 4)
        amb = round(float(rng.uniform(*spec.ambient_range)), 2)
        noise_name = names[i % len(names)]
        D = int(spec.duration_s)
        faults: List[Dict[str, Any]] = []
        if cls != "healthy":
            sev = round(float(rng.uniform(*spec.severity_range)), 3)
            onset = float(int(rng.uniform(0.25 * D, 0.45 * D)))
            f: Dict[str, Any] = {"kind": cls, "severity": sev, "start_s": onset, "ramp_s": float(spec.fault_ramp_s)}
            if ex.kind_layer(cls) == "sensor":
                f["sensor"] = ex.SENSORS[int(rng.randint(len(ex.SENSORS)))]
            if ex.kind_layer(cls) == "link":
                f["ramp_s"] = 0.0
                if cls == "comm_latency":
                    f["params"] = {"latency_s": round(0.5 + 3.0 * sev, 2)}
                elif cls == "packet_loss":
                    f["params"] = {"loss_rate": round(0.8 * sev, 3)}
            if rng.uniform() < spec.recovery_fraction:
                f["duration_s"] = float(int(0.3 * D))
            faults.append(f)
        eid = f"exp_{i:05d}"
        scenario = {"schema": ex.SCHEMA, "id": eid, "name": f"{cls} {eid}", "description": f"generated: class={cls} noise={noise_name}", "template": None,
                    "engine": ex.ENGINE, "seed": int(seed), "duration_s": D,
                    "initial": {"supply_v": spec.supply_v, "ambient_c": amb, "load_torque_nm": load, "noise_scale": float(spec.noise_profiles[noise_name])},
                    "stages": [{"at_s": 0.0, "command": "SET_SPEED", "rpm": rpm}], "faults": faults, "comms": {"latency_s": 0.0, "loss_rate": 0.0}}
        plan.append({"experiment_id": eid, "class": cls, "noise_profile": noise_name, "scenario": ex.validate_scenario(scenario)})
    by_class: Dict[str, List[str]] = {}
    for p in plan:
        by_class.setdefault(p["class"], []).append(p["experiment_id"])
    splits = _assign_splits(by_class, spec.split_fractions, spec.base_seed)
    of = {eid: s for s, ids in splits.items() for eid in ids}
    for p in plan:
        p["split"] = of[p["experiment_id"]]
    return plan


# --------------------------------------------------------------------------------------------- safety guard
def assert_safe_dataset_root(root: Path, forbidden: Sequence[Path] = ()) -> Path:
    """Refuse a directory that holds (or sits inside, or is) physical recordings. `forbidden` lets the caller pass the recordings directory."""
    root = Path(root).resolve()
    for f in forbidden:
        f = Path(f).resolve()
        if root == f or f in root.parents or root in f.parents:
            raise DatasetProvenanceError(f"{root} overlaps the physical recordings directory {f}; simulated datasets are stored apart")
    scan = [root] + ([p for p in root.iterdir() if p.is_dir()] if root.is_dir() else [])
    for d in scan:
        for m in _PHYSICAL_MARKERS:
            if (d / m).is_file():
                raise DatasetProvenanceError(f"{d} holds physical recording files ({m}); refusing to write a simulated dataset here")
    return root


# --------------------------------------------------------------------------------------------- csv helpers
def _cell(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "1" if v else "0"
    return str(v)


def _parse(v: str) -> Any:
    if v == "":
        return None
    try:
        return int(v) if v.lstrip("-").isdigit() else float(v)
    except ValueError:
        return v


def read_csv(path: Path) -> Iterator[Dict[str, Any]]:
    with open(path, "r", encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            yield {k: _parse(v) for k, v in row.items()}


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 16):
            h.update(chunk)
    return h.hexdigest()


def _count_lines(path: Path) -> int:
    with open(path, "rb") as f:
        return max(0, sum(1 for _ in f) - 1)


def manifest_content_hash(m: Dict[str, Any]) -> str:
    body = {k: v for k, v in m.items() if k not in ("wall_clock", "content_hash")}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


LABEL_DEFINITIONS = {
    "fault_active": "true while at least one injected fault has an effective level above 0 at that virtual second (link faults included)",
    "fault_kinds": "semicolon-separated fault kinds active in that second (the engine's FAULT_KINDS)",
    "hypothesis": "dominant mapped Hypothesis (imbalance, looseness, overload, cooling_failure, supply_voltage, sensor_fault); empty when no mapped fault is active. "
                  "bearing_degradation, shaft_misalignment, thermal_degradation and the link faults are not mapped to a hypothesis.",
    "fault_level_max": "largest effective fault level among the active faults, 0..1",
    "true_rpm": "the plant's true shaft speed, not the Hall measurement",
    "active_faults": "JSON list of {id, kind, level, hypothesis} for that second",
    "scenario": "scenarios.json holds each experiment's scenario, including the fault schedule (onset, ramp, duration)",
}


# --------------------------------------------------------------------------------------------- generation
def generate_dataset(spec: DatasetSpec, out_dir: Any, *, cancel: Optional[threading.Event] = None,
                     progress: Optional[Callable[[float, str], None]] = None, overwrite: bool = False,
                     forbidden: Sequence[Path] = ()) -> Dict[str, Any]:
    """Generate the dataset into `<out_dir>/<dataset_id>/` and return its manifest (`id` and `dataset_id` are the same). Raises Cancelled
    (nothing is left on disk) when `cancel` is set. The caller resolves `out_dir` (backend/data/sim_datasets) and may pass the physical
    recordings directory as `forbidden`."""
    spec = spec if isinstance(spec, DatasetSpec) else DatasetSpec.from_dict(spec)
    spec.validate()
    root = assert_safe_dataset_root(Path(out_dir), forbidden)
    plan = plan_experiments(spec)
    engine = ex.engine_info()
    dataset_id = "simds_" + hashlib.sha256((spec.spec_hash() + "|" + str(engine["engine_version"]) + "|" + str(engine["param_hash"])).encode()).hexdigest()[:12]
    final = root / dataset_id
    if final.exists() and not overwrite:
        raise FileExistsError(f"dataset {dataset_id} already exists in {root}")
    root.mkdir(parents=True, exist_ok=True)
    tmp = root / f".tmp_{dataset_id}_{os.getpid()}_{threading.get_ident()}"
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir()
    t_wall = time.perf_counter()
    missing_cells: Dict[str, int] = {c: 0 for c in ex.FEATURE_COLUMNS}
    q = {"telemetry_rows": 0, "label_rows": 0, "invalid_rows": 0, "expected_windows": 0, "missing_windows": 0}
    exps: List[Dict[str, Any]] = []
    try:
        with open(tmp / "telemetry.csv", "w", encoding="utf-8", newline="") as ft, open(tmp / "labels.csv", "w", encoding="utf-8", newline="") as fl:
            wt = csv.writer(ft, lineterminator="\n")
            wl = csv.writer(fl, lineterminator="\n")
            wt.writerow(("experiment_id",) + ex.FEATURE_COLUMNS)
            wl.writerow(("experiment_id",) + ex.LABEL_COLUMNS)
            for n_done, p in enumerate(plan):
                if cancel is not None and cancel.is_set():
                    raise Cancelled()
                eid = p["experiment_id"]
                counts = {"w": 0, "g": 0}

                def sink(row: Optional[Dict[str, Any]], grow: Optional[Dict[str, Any]], eid: str = eid, counts: Dict[str, int] = counts) -> None:
                    if row is not None:
                        wt.writerow([eid] + [_cell(row[c]) for c in ex.FEATURE_COLUMNS])
                        q["telemetry_rows"] += 1
                        counts["w"] += 1
                        if row.get("valid") is False:
                            q["invalid_rows"] += 1
                        for c in ex.FEATURE_COLUMNS:
                            if row[c] is None:
                                missing_cells[c] += 1
                    if grow is not None:
                        wl.writerow([eid] + [_cell(grow[c]) for c in ex.LABEL_COLUMNS])
                        q["label_rows"] += 1
                        counts["g"] += 1

                base = n_done / len(plan)
                sub = (lambda f, m, base=base, eid=eid: progress(base + f / len(plan), f"{eid}: {m}")) if progress else None
                r = ex.run_scenario(p["scenario"], cancel=cancel, progress=sub, sink=sink)
                if r["cancelled"]:
                    raise Cancelled()
                q["expected_windows"] += r["n_windows_expected"]
                q["missing_windows"] += r["n_windows_expected"] - r["n_windows_delivered"]
                exps.append({"experiment_id": eid, "class": p["class"], "noise_profile": p["noise_profile"], "split": p["split"],
                             "scenario_id": p["scenario"]["id"], "scenario_hash": r["scenario_hash"], "seed": p["scenario"]["seed"],
                             "n_windows": counts["w"], "n_labels": counts["g"], "virtual_time_s": [0.0, float(r["virtual_s"])],
                             "window_hash": r["window_hash"]})
                if progress:
                    progress((n_done + 1) / len(plan), f"{eid} done")
        splits: Dict[str, List[str]] = {s: [] for s in SPLITS}
        for e in exps:
            splits[e["split"]].append(e["experiment_id"])
        splits = {s: sorted(v) for s, v in splits.items()}
        assert_disjoint_splits(splits)
        (tmp / "scenarios.json").write_text(json.dumps({p["experiment_id"]: p["scenario"] for p in plan}, sort_keys=True, indent=1), encoding="utf-8")
        (tmp / "splits.json").write_text(json.dumps(splits, sort_keys=True, indent=1), encoding="utf-8")
        files = {n: {"sha256": _sha256_file(tmp / n), "bytes": (tmp / n).stat().st_size,
                     **({"rows": _count_lines(tmp / n)} if n.endswith(".csv") else {})} for n in DATA_FILES}
        per_sensor: Dict[str, int] = {}
        for c, n in missing_cells.items():
            sname = ex.SENSOR_OF_COLUMN.get(c, "host")
            per_sensor[sname] = per_sensor.get(sname, 0) + n
        class_counts: Dict[str, Dict[str, int]] = {}
        for e in exps:
            class_counts.setdefault(e["class"], {s: 0 for s in SPLITS})[e["split"]] += 1
        manifest: Dict[str, Any] = {
            "schema": DATASET_SCHEMA, "id": dataset_id, "dataset_id": dataset_id, "dataset_version": DATASET_VERSION,
            "provenance": ex.PROVENANCE, "origin": "simulation", "generator": GENERATOR,
            "label": "SIMULATED DATA - generated by the bench_12v physics engine; not physical measurements",
            "engine": engine, "spec": spec.to_dict(), "spec_hash": spec.spec_hash(), "seeds": [e["seed"] for e in exps],
            "units": UNITS, "sampling": SAMPLING, "feature_columns": list(ex.FEATURE_COLUMNS), "label_columns": list(ex.LABEL_COLUMNS),
            "label_definitions": LABEL_DEFINITIONS, "experiments": exps, "splits": splits, "split_unit": "experiment",
            "class_counts": dict(sorted(class_counts.items())),
            "quality": {**q, "missing_cells_per_column": {c: n for c, n in missing_cells.items() if n},
                        "missing_cells_per_sensor": {s: n for s, n in sorted(per_sensor.items()) if n}},
            "files": files,
        }
        manifest["content_hash"] = manifest_content_hash(manifest)
        manifest["wall_clock"] = {"generated_at_unix": round(time.time(), 3), "generation_s": round(time.perf_counter() - t_wall, 3)}
        (tmp / "manifest.json").write_text(json.dumps(manifest, sort_keys=True, indent=1), encoding="utf-8")
        if final.exists():
            shutil.rmtree(final)
        os.replace(tmp, final)
        return manifest
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise


def assert_disjoint_splits(splits: Dict[str, Sequence[str]]) -> None:
    seen: Dict[str, str] = {}
    for s, ids in splits.items():
        for i in ids:
            if i in seen:
                raise AssertionError(f"experiment {i} is in both {seen[i]} and {s}")
            seen[i] = s


# --------------------------------------------------------------------------------------------- loading / listing / export
def dataset_dir(root: Any, dataset_id: str) -> Path:
    """Resolve `<root>/<dataset_id>`; KeyError for an unknown or malformed id (no path traversal)."""
    if not isinstance(dataset_id, str) or not _ID_RE.match(dataset_id):
        raise KeyError(dataset_id)
    d = Path(root) / dataset_id
    if not (d / "manifest.json").is_file():
        raise KeyError(dataset_id)
    return d


def load_manifest(path: Any, *, verify: bool = True) -> Dict[str, Any]:
    """Read a dataset manifest and enforce its provenance. With verify=True the data-file hashes and the manifest content hash are checked."""
    d = Path(path)
    mf = d / "manifest.json"
    if not mf.is_file():
        raise DatasetProvenanceError(f"{d} has no manifest.json: not a simulation dataset")
    m = json.loads(mf.read_text(encoding="utf-8"))
    if m.get("provenance") != ex.PROVENANCE or m.get("origin") != "simulation" or m.get("schema") != DATASET_SCHEMA:
        raise DatasetProvenanceError(f"{d}: manifest provenance is {m.get('provenance')!r}/{m.get('origin')!r}, expected SIMULATED/simulation")
    if verify:
        if m.get("content_hash") != manifest_content_hash(m):
            raise DatasetProvenanceError(f"{d}: manifest content hash mismatch")
        for n, meta in m["files"].items():
            if _sha256_file(d / n) != meta["sha256"]:
                raise DatasetProvenanceError(f"{d}: {n} does not match its recorded SHA-256")
    return m


def list_datasets(root: Any) -> List[Dict[str, Any]]:
    """Summaries of the datasets stored under `root` (no data rows)."""
    root = Path(root)
    out: List[Dict[str, Any]] = []
    if not root.is_dir():
        return out
    for d in sorted(root.iterdir()):
        if d.is_dir() and (d / "manifest.json").is_file():
            try:
                m = load_manifest(d, verify=False)
            except (DatasetProvenanceError, ValueError):
                continue
            out.append({"id": m["id"], "dataset_id": m["dataset_id"], "provenance": m["provenance"], "origin": m["origin"],
                        "n_experiments": len(m["experiments"]), "rows": m["quality"]["telemetry_rows"], "engine_version": m["engine"]["engine_version"],
                        "class_counts": m["class_counts"], "splits": {s: len(v) for s, v in m["splits"].items()},
                        "generated_at_unix": m.get("wall_clock", {}).get("generated_at_unix")})
    return out


def read_telemetry(path: Any) -> Iterator[Dict[str, Any]]:
    return read_csv(Path(path) / "telemetry.csv")


def read_labels(path: Any) -> Iterator[Dict[str, Any]]:
    return read_csv(Path(path) / "labels.csv")


def export_dataset(root: Any, dataset_id: str, fmt: str, *, part: str = "telemetry") -> Tuple[bytes, str, str]:
    """Export a stored dataset: (bytes, media_type, filename). KeyError for an unknown dataset, ValueError for a bad format.
    csv: ONE file, `part` = telemetry | labels (never merged). json: manifest + both row sets under separate keys. zip: every file + checksums.sha256
    (the layout idea of the recording session zip in telemetry/recording.py, whose helper is bound to a recording session)."""
    if fmt not in ("csv", "json", "zip"):
        raise ValueError("format must be csv, json or zip")
    d = dataset_dir(root, dataset_id)
    m = load_manifest(d)
    did = m["dataset_id"]
    if fmt == "csv":
        if part not in ("telemetry", "labels"):
            raise ValueError("part must be 'telemetry' or 'labels'")
        return (d / f"{part}.csv").read_bytes(), "text/csv", f"{did}_{part}.csv"
    if fmt == "json":
        doc = {"manifest": m, "telemetry": list(read_telemetry(d)), "labels": list(read_labels(d)),
               "scenarios": json.loads((d / "scenarios.json").read_text(encoding="utf-8")),
               "splits": json.loads((d / "splits.json").read_text(encoding="utf-8"))}
        return json.dumps(doc, sort_keys=True).encode("utf-8"), "application/json", f"{did}.json"
    buf = io.BytesIO()
    sums = []
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for n in DATA_FILES + ("manifest.json",):
            data = (d / n).read_bytes()
            zi = zipfile.ZipInfo(n, date_time=(1980, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(zi, data)
            sums.append(f"{hashlib.sha256(data).hexdigest()}  {n}")
        z.writestr(zipfile.ZipInfo("checksums.sha256", date_time=(1980, 1, 1, 0, 0, 0)), "\n".join(sums) + "\n")
    return buf.getvalue(), "application/zip", f"{did}.zip"
