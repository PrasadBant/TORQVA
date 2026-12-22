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


ALL_SPLITS = ("train", "val", "test", "cal")        # `cal` exists only when split_fractions has four entries (train, val, test, cal)
PROFILES = ("steady", "speed_steps", "stop_restart", "accel_decel", "load_steps", "start_open_loop")
# Documented multiplicative ranges for the engine parameters a dataset may vary per motor configuration (provenance in SimParams.parameter_provenance:
# FITTED or REPO_DEFAULT values with no calibration; the bounds are the widest this engine was exercised over, not a statement about real motors).
MOTOR_PARAM_BOUNDS: Dict[str, Tuple[float, float]] = {
    "ra_ohm": (0.7, 1.5), "ke_v_per_krpm": (0.8, 1.2), "viscous_b": (0.5, 2.0), "coulomb_nm": (0.5, 2.0), "inertia_kg_m2": (0.7, 1.5),
    "disc_inertia_kg_m2": (0.7, 1.5), "r_th_c_per_w": (0.7, 1.5), "c_th_j_per_c": (0.7, 1.5), "supply_path_ohm": (0.7, 1.4), "la_h": (0.5, 2.0),
    "ds_tau_s": (0.5, 2.0), "a1x": (0.5, 2.0),
}
_PLAN_NEUTRAL = frozenset({"ramp_pct_per_s", "onset_range", "extra_features"})
_ADDITIVE_DEFAULTS: Dict[str, Any] = {"ramp_pct_per_s": None, "onset_range": [0.25, 0.45], "engine_param_ranges": {}, "n_motor_configs": 0, "config_seed": None,
                                      "operating_profiles": {}, "stratify_conditions": False, "intermittent_fraction": 0.0, "simultaneous_fraction": 0.0,
                                      "progressive_fraction": 0.0, "disturbance_fraction": 0.0, "extra_features": False}


class DatasetProvenanceError(RuntimeError):
    """The directory or manifest is not a SIMULATED simulation dataset (or holds physical recordings)."""


GUARD_MARKER = "ROLE_GUARDED.json"        # written into a frozen held-out dataset directory (test, ood) BEFORE its checksums are taken


class GuardedDatasetError(PermissionError):
    """A frozen held-out dataset (it carries GUARD_MARKER) was read without the harness's final-access path."""


def is_guarded(path: Any) -> bool:
    return (Path(path) / GUARD_MARKER).is_file()


def _check_guard(path: Any, guarded_ok: bool) -> None:
    if not guarded_ok and is_guarded(path):
        raise GuardedDatasetError(f"{path} is a frozen held-out dataset ({GUARD_MARKER}); it can be read only through sim_evaluation.load_split(final=True)")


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
    # ---- additive fields (Phase 2 AI/ML data). Every default reproduces the earlier generator exactly (same plan, same files, same content hash):
    # `to_dict` omits a field that is at its default, so the spec hash, the dataset id and the manifest of an existing spec do not move.
    ramp_pct_per_s: Optional[float] = None                         # duty ramp of the scenario (None: the engine default, the deployed firmware's 300 %/s)
    onset_range: Tuple[float, float] = (0.25, 0.45)                # fault onset as a fraction of duration_s
    engine_param_ranges: Dict[str, Tuple[float, float]] = field(default_factory=dict)   # SimParams field -> multiplicative range, drawn per motor configuration
    n_motor_configs: int = 0                                       # number of distinct motor-parameter configurations (0: the nominal engine for every experiment)
    config_seed: Optional[int] = None                              # seed of the configuration draws (None: base_seed); another value gives unseen configurations
    operating_profiles: Dict[str, float] = field(default_factory=dict)   # profile -> weight (see PROFILES); empty: one steady SET_SPEED, as before
    stratify_conditions: bool = False                              # balance noise profile, operating profile, motor configuration and the fractions below WITHIN each class
    intermittent_fraction: float = 0.0                             # fraction of faulty experiments whose fault comes and goes
    simultaneous_fraction: float = 0.0                             # fraction of faulty experiments with a second, different fault
    progressive_fraction: float = 0.0                              # fraction of faulty experiments whose fault degrades slowly (ramp 25-50 % of the run)
    disturbance_fraction: float = 0.0                              # fraction of ALL experiments with a transient link disturbance (packet loss or latency)
    extra_features: bool = False                                   # also write features_ext.csv (features that need the raw sensor streams)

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
        if len(sf) not in (3, 4) or any(not ex._is_num(x) or x < 0 for x in sf) or abs(sum(sf) - 1.0) > 1e-9 or sf[0] <= 0:
            errs.append("split_fractions must be (train, val, test) or (train, val, test, cal), non-negative, train > 0, summing to 1")
        errs += self._validate_additive()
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

    def _validate_additive(self) -> List[str]:
        errs: List[str] = []
        if self.ramp_pct_per_s is not None and not (ex._is_num(self.ramp_pct_per_s) and ex.RAMP_RANGE[0] <= self.ramp_pct_per_s <= ex.RAMP_RANGE[1]):
            errs.append(f"ramp_pct_per_s must be within {ex.RAMP_RANGE}")
        o = self.onset_range
        if len(o) != 2 or not all(ex._is_num(x) for x in o) or not (0.0 <= o[0] <= o[1] <= 0.9):
            errs.append("onset_range must be (low, high) fractions within 0..0.9")
        if not isinstance(self.n_motor_configs, int) or isinstance(self.n_motor_configs, bool) or not (0 <= self.n_motor_configs <= 1000):
            errs.append("n_motor_configs must be an integer 0..1000")
        if self.engine_param_ranges and self.n_motor_configs < 1:
            errs.append("engine_param_ranges needs n_motor_configs >= 1")
        if self.n_motor_configs and not self.engine_param_ranges:
            errs.append("n_motor_configs needs engine_param_ranges")
        for k, rg in self.engine_param_ranges.items():
            if k not in MOTOR_PARAM_BOUNDS:
                errs.append(f"engine_param_ranges.{k}: not a documented motor parameter (allowed: {', '.join(sorted(MOTOR_PARAM_BOUNDS))})")
                continue
            lo_b, hi_b = MOTOR_PARAM_BOUNDS[k]
            if len(rg) != 2 or not all(ex._is_num(x) for x in rg) or not (lo_b <= rg[0] <= rg[1] <= hi_b):
                errs.append(f"engine_param_ranges.{k} must be (low, high) multipliers within {lo_b}..{hi_b}, got {tuple(rg)}")
        if self.config_seed is not None and not (isinstance(self.config_seed, int) and 0 <= self.config_seed <= ex.SEED_MAX):
            errs.append("config_seed must be an integer in 0..2^32-1")
        bad = [p for p in self.operating_profiles if p not in PROFILES]
        if bad or any((not ex._is_num(w)) or w < 0 for w in self.operating_profiles.values()) or (self.operating_profiles and sum(self.operating_profiles.values()) <= 0):
            errs.append(f"operating_profiles: names from {PROFILES}, weights >= 0 with a positive sum (got {dict(self.operating_profiles)})")
        for name in ("intermittent_fraction", "simultaneous_fraction", "progressive_fraction", "disturbance_fraction"):
            v = getattr(self, name)
            if not (ex._is_num(v) and 0 <= v <= 1):
                errs.append(f"{name} must be 0..1")
        if self.simultaneous_fraction > 0 and len([c for c in self.fault_classes if ex.kind_layer(c) != "link"]) < 2:
            errs.append("simultaneous_fraction needs at least two non-link fault classes")
        return errs

    def to_dict(self) -> Dict[str, Any]:
        d = dataclasses.asdict(self)
        for k in ("speed_range", "load_range", "severity_range", "ambient_range", "split_fractions", "fault_classes"):
            d[k] = list(d[k])
        d["seeds"] = list(self.seeds) if self.seeds is not None else None
        d["noise_profiles"] = dict(sorted(self.noise_profiles.items()))
        d["onset_range"] = list(self.onset_range)
        d["engine_param_ranges"] = {k: list(v) for k, v in sorted(self.engine_param_ranges.items())}
        d["operating_profiles"] = dict(sorted(self.operating_profiles.items()))
        for k, default in _ADDITIVE_DEFAULTS.items():          # a field at its default is not written: existing specs keep their hash
            if d[k] == default:
                del d[k]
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
            for k in ("speed_range", "load_range", "severity_range", "ambient_range", "split_fractions", "fault_classes", "seeds", "onset_range"):
                if kw.get(k) is not None:
                    kw[k] = tuple(kw[k])
            if kw.get("engine_param_ranges") is not None:
                kw["engine_param_ranges"] = {k: tuple(v) for k, v in kw["engine_param_ranges"].items()}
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
    four = len(fractions) == 4                                       # (train, val, test, cal): the calibration split exists only then
    out: Dict[str, List[str]] = {s: [] for s in (ALL_SPLITS if four else SPLITS)}
    for cls in sorted(ids_by_class):
        ids = list(ids_by_class[cls])
        rng.shuffle(ids)
        n = len(ids)
        n_val = int(round(fractions[1] * n))
        n_test = int(round(fractions[2] * n))
        n_cal = int(round(fractions[3] * n)) if four else 0
        if n >= 3:
            n_val = max(n_val, 1) if fractions[1] > 0 else 0
            n_test = max(n_test, 1) if fractions[2] > 0 else 0
        if four and n >= 4 and fractions[3] > 0:
            n_cal = max(n_cal, 1)
        while n_val + n_test + n_cal >= n:
            if n_val >= n_test and n_val >= n_cal and n_val > 0:
                n_val -= 1
            elif n_test >= n_cal and n_test > 0:
                n_test -= 1
            elif n_cal > 0:
                n_cal -= 1
            else:
                break
        out["test"] += ids[:n_test]
        out["val"] += ids[n_test:n_test + n_val]
        if four:
            out["cal"] += ids[n_test + n_val:n_test + n_val + n_cal]
        out["train"] += ids[n_test + n_val + n_cal:]
    return {s: sorted(v) for s, v in out.items()}


class _Conditions:
    """Per-experiment conditions of the additive spec fields (noise, operating profile, motor configuration, fault-shape fractions).

    With `stratify_conditions` every attribute is balanced WITHIN each class: the k-th experiment of a class takes its value from a per-class random
    permutation of 0..n_class-1, so each class gets the same marginal mix (to within one experiment) and the pairing between attributes is random. Without it
    the attributes are independent draws from the experiment's own random stream (which can, by chance, favour one class). Attribute ids:
    0 noise, 1 profile, 2 motor configuration, 3 intermittent, 4 simultaneous, 5 progressive, 6 disturbance."""

    def __init__(self, spec: DatasetSpec, labels: Sequence[str]):
        self.spec = spec
        seen: Dict[str, int] = {}
        self.k_of: Dict[int, int] = {}
        for i, c in enumerate(labels):
            self.k_of[i] = seen.get(c, 0)
            seen[c] = self.k_of[i] + 1
        self.n_of = seen
        self.perm: Dict[Tuple[str, int], np.ndarray] = {}
        for ci, c in enumerate(sorted(seen)):
            for a in range(7):
                r = np.random.RandomState((spec.base_seed * 2654435761 + ci * 40503 + a * 9973 + 17) & _MASK)
                self.perm[(c, a)] = r.permutation(seen[c])
        prof = {p: w for p, w in spec.operating_profiles.items() if w > 0}
        tot = sum(prof.values())
        self.prof_names = sorted(prof)
        self.prof_cum = np.cumsum([prof[p] / tot for p in self.prof_names]) if prof else np.array([])

    def rank(self, cls: str, i: int, attr: int) -> int:
        return int(self.perm[(cls, attr)][self.k_of[i]])

    def pick(self, cls: str, i: int, attr: int, frac: float, rx: np.random.RandomState) -> bool:
        if self.spec.stratify_conditions:
            r = self.rank(cls, i, attr)
            return int((r + 1) * frac + 1e-9) > int(r * frac + 1e-9)
        return bool(rx.uniform() < frac)

    def profile(self, cls: str, i: int, rx: np.random.RandomState) -> str:
        if not self.prof_names:
            return "steady"
        if self.spec.stratify_conditions:
            u = (self.rank(cls, i, 1) + 0.5) / self.n_of[cls]
        else:
            u = float(rx.uniform())
        return self.prof_names[min(int(np.searchsorted(self.prof_cum, u, side="right")), len(self.prof_names) - 1)]

    def config(self, cls: str, i: int, rx: np.random.RandomState) -> int:
        n = self.spec.n_motor_configs
        if n <= 0:
            return -1
        return self.rank(cls, i, 2) % n if self.spec.stratify_conditions else int(rx.randint(n))


def _motor_configs(spec: DatasetSpec) -> List[Dict[str, float]]:
    """Absolute engine-parameter overrides of every motor configuration: default x a uniform factor from the spec's range, drawn from `config_seed`."""
    from torqva.simulation.sim import SimParams
    base = SimParams()
    seed = spec.base_seed if spec.config_seed is None else spec.config_seed
    out: List[Dict[str, float]] = []
    for k in range(spec.n_motor_configs):
        r = np.random.RandomState((seed * 1299709 + k * 7907 + 3) & _MASK)
        out.append({p: float(f"{getattr(base, p) * r.uniform(*spec.engine_param_ranges[p]):.6g}") for p in sorted(spec.engine_param_ranges)})
    return out


def _profile_stages(profile: str, rpm: float, D: int, spec: DatasetSpec, rx: np.random.RandomState) -> List[Dict[str, Any]]:
    """Stage list of an operating profile. The timing draws do not depend on the class, so profiles are distributed alike across classes. Every profile
    keeps the fault-onset window (default 25-45 % of the run) free of commands: the stage changes come after it and the faults act through them."""
    lo, hi = spec.speed_range

    def other_speed(f_lo: float, f_hi: float) -> float:
        r2 = float(round(np.clip(rpm * rx.uniform(f_lo, f_hi), lo, hi) / 10.0) * 10.0)
        return r2 if abs(r2 - rpm) >= 100.0 else float(np.clip(rpm + (150.0 if rpm + 150.0 <= hi else -150.0), lo, hi))

    st: List[Dict[str, Any]] = [{"at_s": 0.0, "command": "SET_SPEED", "rpm": rpm}]
    if profile == "steady":
        return st
    if profile == "speed_steps":
        a = float(int(rx.uniform(0.5, 0.65) * D))
        st.append({"at_s": a, "command": "SET_SPEED", "rpm": other_speed(0.7, 1.3)})
        if rx.uniform() < 0.5:
            st.append({"at_s": float(min(int(a + rx.uniform(0.1, 0.2) * D), D - 1)), "command": "SET_SPEED", "rpm": rpm})
    elif profile == "stop_restart":
        a = float(int(rx.uniform(0.5, 0.6) * D))
        st += [{"at_s": a, "command": "STOP"}, {"at_s": float(min(int(a + rx.uniform(15, 30)), D - 1)), "command": "SET_SPEED", "rpm": rpm}]
    elif profile == "accel_decel":                              # slow duty ramps: long acceleration and deceleration phases
        r_up = float(round(rx.uniform(15.0, 60.0), 1))
        st = [{"at_s": 0.0, "command": "SET_RAMP", "ramp_up": r_up, "ramp_down": float(round(rx.uniform(15.0, 60.0), 1))},
              {"at_s": 0.0, "command": "SET_SPEED", "rpm": rpm}]
        a = float(int(rx.uniform(0.5, 0.6) * D))
        st.append({"at_s": a, "command": "SET_SPEED", "rpm": other_speed(0.6, 1.4)})
        st.append({"at_s": float(min(int(a + rx.uniform(0.15, 0.25) * D), D - 1)), "command": "SET_SPEED", "rpm": rpm})
    elif profile == "load_steps":
        l_hi = float(spec.load_range[1])
        a = float(int(rx.uniform(0.5, 0.65) * D))
        st.append({"at_s": a, "load_torque_nm": round(float(rx.uniform(0.5 * l_hi, l_hi)), 4)})
        st.append({"at_s": float(min(int(a + rx.uniform(0.1, 0.2) * D), D - 1)), "load_torque_nm": 0.0})
    elif profile == "start_open_loop":                          # open-loop START (no setpoint) and a later closed-loop takeover
        st = [{"at_s": 0.0, "command": "START", "duty_pct": float(round(rx.uniform(20.0, 45.0), 1))},
              {"at_s": float(int(rx.uniform(0.5, 0.6) * D)), "command": "SET_SPEED", "rpm": rpm}]
    else:
        raise ex.ScenarioError([f"unknown operating profile {profile!r}"])
    return st


def plan_experiments(spec: DatasetSpec) -> List[Dict[str, Any]]:
    """Deterministic experiment plan: [{experiment_id, class, noise_profile, scenario, split}]. Depends only on the spec."""
    spec.validate()
    labels = _class_labels(spec)
    names = sorted(spec.noise_profiles)
    additive = bool(spec.to_dict().keys() & (_ADDITIVE_DEFAULTS.keys() - _PLAN_NEUTRAL))     # ramp, onset range and extra_features do not need the conditions machinery
    cond = _Conditions(spec, labels) if additive else None
    configs = _motor_configs(spec) if spec.n_motor_configs else []
    plan: List[Dict[str, Any]] = []
    for i, cls in enumerate(labels):
        rng = np.random.RandomState((spec.base_seed * 7919 + i * 104729 + 13) & _MASK)
        seed = spec.seeds[i] if spec.seeds is not None else (spec.base_seed * 1_000_003 + i * 7_919 + 1) & _MASK
        rpm = float(round(rng.uniform(*spec.speed_range) / 10.0) * 10.0)
        load = round(float(rng.uniform(*spec.load_range)), 4)
        amb = round(float(rng.uniform(*spec.ambient_range)), 2)
        noise_name = names[i % len(names)]
        D = int(spec.duration_s)
        extra: Dict[str, Any] = {}
        stages: List[Dict[str, Any]] = [{"at_s": 0.0, "command": "SET_SPEED", "rpm": rpm}]
        if cond is not None:                                    # additive fields: separate random streams, the legacy draws above/below are untouched
            rx = np.random.RandomState((spec.base_seed * 6700417 + i * 15485863 + 29) & _MASK)
            if spec.stratify_conditions:
                noise_name = names[cond.rank(cls, i, 0) % len(names)]
            profile = cond.profile(cls, i, rx)
            stages = _profile_stages(profile, rpm, D, spec, rx)
            cfg = cond.config(cls, i, rx)
            extra = {"profile": profile, "motor_config": cfg, "engine_params": dict(configs[cfg]) if configs else None, "secondary_class": None}
        faults: List[Dict[str, Any]] = []
        if cls != "healthy":
            sev = round(float(rng.uniform(*spec.severity_range)), 3)
            onset = float(int(rng.uniform(spec.onset_range[0] * D, spec.onset_range[1] * D)))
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
            if cond is not None:
                if cond.pick(cls, i, 3, spec.intermittent_fraction, rx):
                    f["intermittent_period_s"] = float(int(rx.uniform(8, 25)))
                    f["intermittent_duty"] = round(float(rx.uniform(0.3, 0.6)), 2)
                if cond.pick(cls, i, 5, spec.progressive_fraction, rx) and ex.kind_layer(cls) != "link":
                    f["ramp_s"] = float(int(rx.uniform(0.25, 0.5) * D))
            faults.append(f)
            if cond is not None and cond.pick(cls, i, 4, spec.simultaneous_fraction, rx):
                pool = [c for c in spec.fault_classes if c != cls and ex.kind_layer(c) != "link"]
                cls2 = pool[int(rx.randint(len(pool)))]
                f2: Dict[str, Any] = {"kind": cls2, "severity": round(float(rx.uniform(*spec.severity_range)), 3), "ramp_s": float(spec.fault_ramp_s),
                                      "start_s": float(min(int(onset + rx.uniform(10, max(11.0, 0.2 * D))), max(0, D - 30)))}
                if ex.kind_layer(cls2) == "sensor":
                    f2["sensor"] = ex.SENSORS[int(rx.randint(len(ex.SENSORS)))]
                faults.append(f2)
                extra["secondary_class"] = cls2
        if cond is not None and cond.pick(cls, i, 6, spec.disturbance_fraction, rx):
            kind = "packet_loss" if rx.uniform() < 0.5 else "comm_latency"
            fd: Dict[str, Any] = {"kind": kind, "severity": 0.5, "ramp_s": 0.0, "start_s": float(int(rx.uniform(0.1 * D, 0.7 * D))),
                                  "duration_s": float(int(rx.uniform(10, 40)))}
            fd["params"] = {"loss_rate": round(float(rx.uniform(0.2, 0.5)), 3)} if kind == "packet_loss" else {"latency_s": round(float(rx.uniform(1.0, 3.0)), 2)}
            faults.append(fd)
            extra["disturbance"] = kind
        eid = f"exp_{i:05d}"
        desc = f"generated: class={cls} noise={noise_name}" + (f" profile={extra['profile']}" if extra else "")
        ini: Dict[str, Any] = {"supply_v": spec.supply_v, "ambient_c": amb, "load_torque_nm": load, "noise_scale": float(spec.noise_profiles[noise_name])}
        if spec.ramp_pct_per_s is not None:
            ini["ramp_pct_per_s"] = float(spec.ramp_pct_per_s)
        scenario = {"schema": ex.SCHEMA, "id": eid, "name": f"{cls} {eid}", "description": desc, "template": None,
                    "engine": ex.ENGINE, "seed": int(seed), "duration_s": D, "initial": ini,
                    "stages": stages, "faults": faults, "comms": {"latency_s": 0.0, "loss_rate": 0.0}}
        plan.append({"experiment_id": eid, "class": cls, "noise_profile": noise_name, "scenario": ex.validate_scenario(scenario), **extra})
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
_WORK_DIR = re.compile(r"\.tmp_simds_[0-9a-f]+_(\d+)_\d+")
ABANDONED_AFTER_S = 3600.0


def remove_abandoned_work(root: Path) -> List[str]:
    """Delete the partial output of generations whose process was killed (a normal end, a failure and a cancel all remove their own). Only directories with the
    generator's own work name, made by another process, in which nothing was written for an hour: a running generation writes every few seconds."""
    gone = []
    for d in root.iterdir():
        m = _WORK_DIR.fullmatch(d.name)
        if m is None or int(m.group(1)) == os.getpid() or not d.is_dir():
            continue
        try:
            if time.time() - max(f.stat().st_mtime for f in (d, *d.iterdir())) > ABANDONED_AFTER_S:
                shutil.rmtree(d)
                gone.append(d.name)
        except OSError:                                                  # still open elsewhere, or already gone: leave it
            continue
    return gone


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
    remove_abandoned_work(root)
    tmp = root / f".tmp_{dataset_id}_{os.getpid()}_{threading.get_ident()}"
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir()
    t_wall = time.perf_counter()
    missing_cells: Dict[str, int] = {c: 0 for c in ex.FEATURE_COLUMNS}
    q = {"telemetry_rows": 0, "label_rows": 0, "invalid_rows": 0, "expected_windows": 0, "missing_windows": 0}
    exps: List[Dict[str, Any]] = []
    fx = None
    try:
        fx = open(tmp / "features_ext.csv", "w", encoding="utf-8", newline="") if spec.extra_features else None
        with open(tmp / "telemetry.csv", "w", encoding="utf-8", newline="") as ft, open(tmp / "labels.csv", "w", encoding="utf-8", newline="") as fl:
            wt = csv.writer(ft, lineterminator="\n")
            wl = csv.writer(fl, lineterminator="\n")
            wt.writerow(("experiment_id",) + ex.FEATURE_COLUMNS)
            wl.writerow(("experiment_id",) + ex.LABEL_COLUMNS)
            wx = None
            if fx is not None:
                from torqva.simulation import feature_contract as fc
                wx = csv.writer(fx, lineterminator="\n")
                wx.writerow(("experiment_id",) + fc.EXTRA_COLUMNS)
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
                hook = None
                if wx is not None:
                    def hook(sim: Any, w: Any, step: int, eid: str = eid) -> None:
                        row = fc.extra_features(sim, w)
                        wx.writerow([eid] + [_cell(row[c]) for c in fc.EXTRA_COLUMNS])
                kw: Dict[str, Any] = {"step_hook": hook} if hook is not None else {}          # only passed when needed (a test double may not take it)
                r = ex.run_scenario(p["scenario"], cancel=cancel, progress=sub, sink=sink, params=p.get("engine_params") or None, **kw)
                if r["cancelled"]:
                    raise Cancelled()
                q["expected_windows"] += r["n_windows_expected"]
                q["missing_windows"] += r["n_windows_expected"] - r["n_windows_delivered"]
                exps.append({"experiment_id": eid, "class": p["class"], "noise_profile": p["noise_profile"], "split": p["split"],
                             "scenario_id": p["scenario"]["id"], "scenario_hash": r["scenario_hash"], "seed": p["scenario"]["seed"],
                             "n_windows": counts["w"], "n_labels": counts["g"], "virtual_time_s": [0.0, float(r["virtual_s"])],
                             "window_hash": r["window_hash"],
                             **{k: p[k] for k in ("profile", "motor_config", "engine_params", "secondary_class", "disturbance") if k in p}})
                if progress:
                    progress((n_done + 1) / len(plan), f"{eid} done")
        if fx is not None:
            fx.close()
        split_names = ALL_SPLITS if len(spec.split_fractions) == 4 else SPLITS
        splits: Dict[str, List[str]] = {s: [] for s in split_names}
        for e in exps:
            splits[e["split"]].append(e["experiment_id"])
        splits = {s: sorted(v) for s, v in splits.items()}
        assert_disjoint_splits(splits)
        (tmp / "scenarios.json").write_text(json.dumps({p["experiment_id"]: p["scenario"] for p in plan}, sort_keys=True, indent=1), encoding="utf-8")
        (tmp / "splits.json").write_text(json.dumps(splits, sort_keys=True, indent=1), encoding="utf-8")
        data_files = DATA_FILES + (("features_ext.csv",) if spec.extra_features else ())
        files = {n: {"sha256": _sha256_file(tmp / n), "bytes": (tmp / n).stat().st_size,
                     **({"rows": _count_lines(tmp / n)} if n.endswith(".csv") else {})} for n in data_files}
        per_sensor: Dict[str, int] = {}
        for c, n in missing_cells.items():
            sname = ex.SENSOR_OF_COLUMN.get(c, "host")
            per_sensor[sname] = per_sensor.get(sname, 0) + n
        class_counts: Dict[str, Dict[str, int]] = {}
        for e in exps:
            class_counts.setdefault(e["class"], {s: 0 for s in split_names})[e["split"]] += 1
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
        if fx is not None and not fx.closed:
            fx.close()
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
    if not isinstance(m, dict):
        raise DatasetProvenanceError(f"{d}: the manifest is not a JSON object")
    if m.get("provenance") != ex.PROVENANCE or m.get("origin") != "simulation" or m.get("schema") != DATASET_SCHEMA:
        raise DatasetProvenanceError(f"{d}: manifest provenance is {m.get('provenance')!r}/{m.get('origin')!r}, expected SIMULATED/simulation")
    if verify:
        if m.get("content_hash") != manifest_content_hash(m):
            raise DatasetProvenanceError(f"{d}: manifest content hash mismatch")
        try:
            for n, meta in m["files"].items():
                if _sha256_file(d / n) != meta["sha256"]:
                    raise DatasetProvenanceError(f"{d}: {n} does not match its recorded SHA-256")
        except (OSError, KeyError, TypeError, AttributeError) as e:
            raise DatasetProvenanceError(f"{d}: a data file recorded in the manifest cannot be read ({type(e).__name__})") from e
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
                if m["id"] != d.name:                       # a `.tmp_` work directory left by a killed generation is not a dataset
                    continue
                summary = {"id": m["id"], "dataset_id": m["dataset_id"], "provenance": m["provenance"], "origin": m["origin"],
                           "n_experiments": len(m["experiments"]), "rows": m["quality"]["telemetry_rows"], "engine_version": m["engine"]["engine_version"],
                           "class_counts": m["class_counts"], "splits": {s: len(v) for s, v in m["splits"].items()},
                           "generated_at_unix": m.get("wall_clock", {}).get("generated_at_unix")}
            except (DatasetProvenanceError, OSError, ValueError, KeyError, TypeError, AttributeError):
                continue                                    # one damaged directory never hides the others
            out.append(summary)
    return out


def read_telemetry(path: Any, *, guarded_ok: bool = False) -> Iterator[Dict[str, Any]]:
    _check_guard(path, guarded_ok)
    return read_csv(Path(path) / "telemetry.csv")


def read_labels(path: Any, *, guarded_ok: bool = False) -> Iterator[Dict[str, Any]]:
    _check_guard(path, guarded_ok)
    return read_csv(Path(path) / "labels.csv")


def export_dataset(root: Any, dataset_id: str, fmt: str, *, part: str = "telemetry") -> Tuple[bytes, str, str]:
    """Export a stored dataset: (bytes, media_type, filename). KeyError for an unknown dataset, ValueError for a bad format.
    csv: ONE file, `part` = telemetry | labels (never merged). json: manifest + both row sets under separate keys. zip: every file + checksums.sha256
    (the layout idea of the recording session zip in telemetry/recording.py, whose helper is bound to a recording session)."""
    if fmt not in ("csv", "json", "zip"):
        raise ValueError("format must be csv, json or zip")
    d = dataset_dir(root, dataset_id)
    _check_guard(d, False)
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
