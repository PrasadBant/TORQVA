"""Edge AI dataset layer: frozen split specifications, feature tables, provenance and leakage guards.

* Splits are defined by (seed range, session counts, conditions) and are disjoint by construction: every window of a session lives in
  exactly one split, and normalisation statistics are fitted on the training split only.
* The evaluation specifications (`test_main`, `test_shift`) are FROZEN: their hash is stored in artifacts/dataset_manifest.json and a
  test fails if the specification changes after tuning.
* Everything here is SYNTHETIC. `provenance` says so on every table; nothing is promoted into a verified physical dataset.
* The historical-recording audit only READS the existing sessions; it never modifies or deletes them.
"""
from __future__ import annotations

import csv
import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np

from . import schema as S
from . import fresh_protocol, sim_source, synth
from .features import extract

ROOT = Path(__file__).resolve().parents[3]
CACHE_DIR = ROOT / ".tmp" / "edge_ai"               # regenerable intermediates (AGENTS.md: never committed)
ARTIFACT_DIR = Path(__file__).resolve().parent / "artifacts"
WINDOWS_PER_SESSION = 50
ONSET_WINDOWS = 80
ONSET_AT = 30

# --------------------------------------------------------------------------------------------------------------------------------------
# Split specifications
# --------------------------------------------------------------------------------------------------------------------------------------
SEVERITIES = (0.25, 0.5, 0.75, 1.0)


def _healthy(base: int, n: int, shift: bool = False) -> List[dict]:
    return [dict(seed=base + i, kind="healthy", severity=0.0, rpm_mode="ramp" if i % 5 == 4 else "steady", shift=shift) for i in range(n)]


def _faults(base: int, kinds, sevs, per: int, shift: bool = False) -> List[dict]:
    out, i = [], 0
    for k in kinds:
        for s in sevs:
            for _ in range(per):
                out.append(dict(seed=base + i, kind=k, severity=s, rpm_mode="steady", shift=shift)); i += 1
    return out


def _nuisance(base: int, per: int, shift: bool = False) -> List[dict]:
    out, i = [], 0
    for k in synth.NUISANCE_KINDS:
        for _ in range(per):
            out.append(dict(seed=base + i, kind=k, severity=0.0, rpm_mode="steady", shift=shift)); i += 1
    return out


def _onset(base: int, per: int) -> List[dict]:
    out, i = [], 0
    for k in synth.FAULT_KINDS:
        for _ in range(per):
            out.append(dict(seed=base + i, kind=k, severity=0.75, rpm_mode="steady", shift=False, onset=ONSET_AT, n_windows=ONSET_WINDOWS)); i += 1
    return out


SPLITS: Dict[str, List[dict]] = {
    "train": _healthy(1000, 300),
    "val": _healthy(2000, 60),                      # healthy only: calibrates thresholds, early stopping
    "calib": _healthy(3000, 40),                    # INT8 calibration only; never used for evaluation
    "dev": (_healthy(30000, 40) + _faults(30100, synth.FAULT_KINDS, (0.5, 1.0), 6)),   # design/ablation decisions ONLY; never reported as a result
    "test_main": (_healthy(10000, 100) + _faults(10200, synth.FAULT_KINDS, SEVERITIES, 10) + _nuisance(10500, 20) + _onset(10600, 10)),
    "test_shift": (_healthy(20000, 60, True) + _faults(20100, synth.FAULT_KINDS, (0.5, 1.0), 10, True) + _nuisance(20400, 10, True)),
}
# --- simulator-source splits (host-only simulation reference model; MotorSim windows, never physical) ---
def _sim(spec: dict) -> dict:
    return dict(spec, source="sim")


def _sim_healthy(base: int, n: int) -> List[dict]:
    return [_sim(dict(seed=base + i, kind="healthy", severity=0.0, rpm_mode="ramp" if i % 5 == 4 else "steady", n_windows=60)) for i in range(n)]


def _sim_faults(base: int, kinds, sevs, per: int) -> List[dict]:
    out, i = [], 0
    for k in kinds:
        for s in sevs:
            for _ in range(per):
                out.append(_sim(dict(seed=base + i, kind=k, severity=s, rpm_mode="steady", n_windows=60))); i += 1
    return out


def _sim_nuisance(base: int, per: int) -> List[dict]:
    out, i = [], 0
    for k in sim_source.NUISANCE_KINDS:
        for _ in range(per):
            out.append(_sim(dict(seed=base + i, kind=k, severity=0.0, rpm_mode="steady", n_windows=60))); i += 1
    return out


def _sim_onset(base: int, per: int) -> List[dict]:
    out, i = [], 0
    for k in sim_source.ACOUSTIC_FAULTS:
        for _ in range(per):
            out.append(_sim(dict(seed=base + i, kind=k, severity=0.75, rpm_mode="steady", onset=ONSET_AT, n_windows=ONSET_WINDOWS))); i += 1
    return out


SPLITS.update({
    "sim_train": _sim_healthy(40000, 160),
    "sim_val": _sim_healthy(41000, 40),
    "sim_calib": _sim_healthy(42000, 30),
    "sim_dev": _sim_healthy(43000, 30) + _sim_faults(43100, sim_source.ACOUSTIC_FAULTS, (0.5, 1.0), 5),
    "sim_test": (_sim_healthy(50000, 60) + _sim_faults(50100, sim_source.ACOUSTIC_FAULTS, SEVERITIES, 6) + _sim_faults(50300, sim_source.SILENT_FAULTS, (0.5, 1.0), 5)
                 + _sim_nuisance(50400, 10) + _sim_onset(50500, 8)),
})
SPLITS["test_fresh"] = fresh_protocol.specs()          # fresh independent synthetic evaluation, frozen by artifacts/fresh_eval_protocol.json before it was scored
FROZEN = ("test_main", "test_shift", "sim_test", "test_fresh")
DESIGN_ONLY = ("dev", "sim_dev")


def spec_hash(name: str) -> str:
    return hashlib.sha256(json.dumps(SPLITS[name], sort_keys=True).encode()).hexdigest()


def _layout_hash() -> str:
    """Identifies the feature layout so a cached feature table can never be reused after the schema changes."""
    return hashlib.sha256(json.dumps([S.FEATURE_VERSION, S.BAND_EDGES_BINS, S.FEATURE_NAMES, S.WINDOW, S.SAMPLE_RATE_HZ]).encode()).hexdigest()[:8]


@dataclass
class Table:
    name: str
    feats: np.ndarray            # (M, N_FEATURES) float64, NaN where the window carries no signal
    quality: np.ndarray          # (M,) int8 schema Q_*
    rpm: np.ndarray
    vib: np.ndarray
    elec: np.ndarray
    temp: np.ndarray
    fault: np.ndarray            # (M,) bool ground truth (NEVER a model input)
    nuisance: np.ndarray
    severity: np.ndarray
    session: np.ndarray          # (M,) session index
    window: np.ndarray           # (M,) window index within the session
    kinds: List[str] = field(default_factory=list)       # per session
    meta: List[dict] = field(default_factory=list)       # per session
    words_hash: str = ""
    provenance: Dict[str, object] = field(default_factory=dict)

    def __len__(self) -> int:
        return len(self.rpm)

    def running(self) -> np.ndarray:
        return (self.rpm >= S.MIN_RUNNING_RPM)

    def usable(self) -> np.ndarray:
        """Windows a model may score: running, with signal and without clipping."""
        return self.running() & (self.quality == S.Q_OK)


def build_table(name: str, use_cache: bool = True) -> Table:
    cache = CACHE_DIR / f"{name}_{spec_hash(name)[:12]}_{_layout_hash()}.npz"
    if use_cache and cache.exists():
        z = np.load(cache, allow_pickle=True)
        t = Table(name, z["feats"], z["quality"], z["rpm"], z["vib"], z["elec"], z["temp"], z["fault"], z["nuisance"], z["severity"],
                  z["session"], z["window"], list(z["kinds"]), list(z["meta"]), str(z["words_hash"]), {})
        t.provenance = _provenance(name)
        return t
    parts = {k: [] for k in ("feats", "quality", "rpm", "vib", "elec", "temp", "fault", "nuisance", "severity", "session", "window")}
    kinds, metas = [], []
    h = hashlib.sha256()
    for si, spec in enumerate(SPLITS[name]):
        spec = dict(spec)
        nw = spec.pop("n_windows", WINDOWS_PER_SESSION)
        maker = sim_source.make_sim_session if spec.pop("source", "synth") == "sim" else synth.make_session
        s = maker(n_windows=nw, session_id=f"{name}-{si:04d}", **spec)
        f, q = extract(s.words)
        h.update(s.words.tobytes())
        w = len(s.rpm)
        for k, v in (("feats", f), ("quality", q), ("rpm", s.rpm), ("vib", s.vib), ("elec", s.elec), ("temp", s.temp), ("fault", s.fault),
                     ("nuisance", s.nuisance), ("severity", s.severity), ("session", np.full(w, si)), ("window", np.arange(w))):
            parts[k].append(v)
        kinds.append(s.kind); metas.append(s.meta)
    arr = {k: np.concatenate(v) for k, v in parts.items()}
    t = Table(name, arr["feats"], arr["quality"], arr["rpm"], arr["vib"], arr["elec"], arr["temp"], arr["fault"], arr["nuisance"], arr["severity"],
              arr["session"], arr["window"], kinds, metas, h.hexdigest(), _provenance(name))
    if use_cache:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(cache, kinds=np.array(kinds), meta=np.array(metas, dtype=object), words_hash=t.words_hash, **arr)
    return t


def _provenance(name: str) -> Dict[str, object]:
    if name.startswith("sim_"):
        return {"origin": "simulation", "generator": "backend/torqva/simulation/sim.py (MotorSim) via edge_ai/sim_source.py", "feature_version": S.FEATURE_VERSION,
                "split": name, "verified_physical": False, "device": None, "note": "windows derived from the simulator's acoustic summary; never a physical recording"}
    return {"origin": "synthetic", "generator": "backend/torqva/edge_ai/synth.py", "feature_version": S.FEATURE_VERSION, "split": name,
            "verified_physical": False, "device": None, "note": "synthetic acoustic sessions; not a physical recording and never promoted to one"}


# --------------------------------------------------------------------------------------------------------------------------------------
# Normalisation and leakage guards
# --------------------------------------------------------------------------------------------------------------------------------------
@dataclass
class Normalizer:
    mean: np.ndarray
    std: np.ndarray
    rpm_mean: float
    rpm_std: float

    def to_json(self) -> dict:
        return {"mean": self.mean.tolist(), "std": self.std.tolist(), "rpm_mean": self.rpm_mean, "rpm_std": self.rpm_std}

    @staticmethod
    def from_json(d: dict) -> "Normalizer":
        return Normalizer(np.asarray(d["mean"], dtype=np.float64), np.asarray(d["std"], dtype=np.float64), float(d["rpm_mean"]), float(d["rpm_std"]))


def fit_normalizer(train: Table) -> Normalizer:
    """Fitted on the TRAINING split only (healthy, running, valid signal, not clipped)."""
    m = train.usable()
    f = train.feats[m]
    return Normalizer(f.mean(axis=0), np.maximum(f.std(axis=0), 1.0e-6), float(train.rpm[m].mean()), float(max(train.rpm[m].std(), 1.0)))


def assert_no_leakage() -> None:
    """Splits must not share a seed (hence a session), and no frozen split may overlap a training/validation/calibration split."""
    seen: Dict[int, str] = {}
    for name, specs in SPLITS.items():
        for sp in specs:
            sd = sp["seed"]
            if sd in seen:
                raise AssertionError(f"seed {sd} appears in both {seen[sd]} and {name}")
            seen[sd] = name


def freeze_manifest() -> dict:
    """Specification hashes of the frozen evaluation splits and the training splits (words hashes are recorded when a table is built)."""
    return {"feature_version": S.FEATURE_VERSION, "windows_per_session": WINDOWS_PER_SESSION, "onset": {"windows": ONSET_WINDOWS, "at": ONSET_AT},
            "splits": {n: {"sessions": len(SPLITS[n]), "spec_sha256": spec_hash(n), "frozen": n in FROZEN, "origin": "simulation" if n.startswith("sim_") else "synthetic"} for n in SPLITS}}


# --------------------------------------------------------------------------------------------------------------------------------------
# Historical recording audit (read only)
# --------------------------------------------------------------------------------------------------------------------------------------
def audit_recordings(dirs: Optional[List[Path]] = None) -> dict:
    """Which existing recordings could feed a motor-specific acoustic model? Only reads headers and counts rows; never writes."""
    bases = [Path(d) for d in dirs] if dirs else [ROOT / "sessions", ROOT / "backend" / "sessions"]
    bases = [b for b in bases if b.exists()]
    out = {"directories": [str(b) for b in bases], "sessions": 0, "physical": 0, "simulation": 0, "unknown_mode": 0, "with_acoustic_columns": 0, "acoustic_summary_physical": 0, "acoustic_summary_simulation": 0,
           "with_raw_audio": 0, "with_vibration_rms": 0, "rows_total": 0, "driven_physical_rows": 0, "acoustic_column_names": [],
           "raw_audio_files": [], "notes": []}
    if not bases:
        out["notes"].append("recordings directory not found")
        return out
    acoustic_cols = set()
    for sd in sorted(p for b in bases for p in b.iterdir() if p.is_dir()):
        rd = sd / "readings.csv"
        meta = sd / "session.json"
        if not rd.exists():
            continue
        out["sessions"] += 1
        mode = "UNKNOWN"
        try:
            mode = str(json.loads(meta.read_text(encoding="utf-8")).get("mode", "UNKNOWN")).upper()
        except Exception:
            pass
        out["physical" if mode == "PHYSICAL" else "simulation" if mode == "SIMULATION" else "unknown_mode"] += 1
        with open(rd, "r", encoding="utf-8", errors="replace", newline="") as fh:
            rows = csv.reader(fh)
            header = next(rows, [])
            low = [c.lower() for c in header]
            ac = [c for c in header if any(k in c.lower() for k in ("sound", "audio", "acoustic", "dbfs", "mic"))]
            if ac:
                out["with_acoustic_columns"] += 1
                if mode == "PHYSICAL":
                    out["acoustic_summary_physical"] += 1
                elif mode == "SIMULATION":
                    out["acoustic_summary_simulation"] += 1
                acoustic_cols.update(ac)
            if any(c.startswith("vib_rms") for c in low):
                out["with_vibration_rms"] += 1
            n = 0
            driven = 0
            ri = next((i for i, c in enumerate(low) if c.startswith("rpm[")), None)
            for row in rows:
                n += 1
                if mode == "PHYSICAL" and ri is not None and ri < len(row):
                    try:
                        driven += 1 if float(row[ri]) > S.MIN_RUNNING_RPM else 0
                    except ValueError:
                        pass
            out["rows_total"] += n
            out["driven_physical_rows"] += driven
        raw = [p.name for p in sd.iterdir() if p.suffix.lower() in (".wav", ".pcm", ".raw", ".i2s", ".flac")]
        if raw:
            out["with_raw_audio"] += 1
            out["raw_audio_files"].extend(f"{sd.name}/{r}" for r in raw)
    out["acoustic_column_names"] = sorted(acoustic_cols)
    if out["with_raw_audio"] == 0:
        out["notes"].append("no recording contains raw audio; raw-window training needs the explicitly enabled capture (not yet collected)")
    if out["with_acoustic_columns"] == 0:
        out["notes"].append("no recording contains acoustic feature columns")
    else:
        out["notes"].append("acoustic columns are 1 Hz summaries (RMS, dBFS, dominant frequency, centroid); edge_feat_v1 needs 1024-sample windows, so they cannot train it")
    if out["acoustic_summary_physical"] == 0:
        out["notes"].append("no PHYSICAL recording carries acoustic data at all")
    out["suitable_for_acoustic_training"] = bool(out["with_raw_audio"])           # edge_feat_v1 needs raw windows
    return out
