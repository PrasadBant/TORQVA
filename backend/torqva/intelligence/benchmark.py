"""Page 8 — Performance Evaluation: reproducible, frozen, independent benchmarking of the existing TORQVA engines.

It does not re-implement any specialist engine. It generates labelled synthetic scenario recordings with an independent generator (this module), runs
the REAL Page 2 (``AnomalyEngine.analyze_session``) and Page 3 (``PredictionEngine.analyze_session``) engines over them in an ISOLATED context (a throw-away
folder and engines that persist nothing), and scores the outputs against ground truth that the generator wrote — never against TORQVA's own output.
Conventional baselines see exactly the same rows.

Scientific rules enforced in code:
  * a suite's definition (scenarios, baseline policy, counting rule, metric list) is frozen and hashed; every run stores the digest and the seed, and the
    same seed reproduces the same metrics (a test checks this);
  * results are append-only; unfavourable results are kept and shown (nothing is deleted or re-run silently);
  * every number carries its sample count and a Wilson 95 % interval where it is a proportion; an undefined metric is ``None`` with a reason, never 100 %;
  * all scenarios are SYNTHETIC. There are zero verified physical recordings, so physical accuracy is UNAVAILABLE and the report says so;
  * these scenarios were NOT used to tune any parameter in this release; if they are ever used for tuning they must be relabelled DEVELOPMENT;
  * no code path here writes to the device, modifies an active model, or edits an original recording.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import platform
import random
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional, Tuple

from torqva.intelligence.snapshots import load_json_store, write_json_atomic
from torqva.shared.interpreter import short_turns
from torqva.telemetry.device_state import operating_envelope_dict

ENGINE_VERSION = "performance-evaluation-v2"
MAX_RUNS = 200

# ---------------------------------------------------------------------------------------------------------------- frozen policies
BASELINE_POLICY = {   # conventional fixed engineering alarms: the same four protections a plain monitor would have; "no data" is never an alarm
    "id": "fixed-thresholds-v1", "current_max_a": 3.0, "voltage_min_v": 21.0, "voltage_max_v": 27.0, "housing_max_c": 60.0, "stall_rpm_below": 300.0,
    "description": "overcurrent, under/over-voltage, over-temperature and no-rotation-while-driven alarms evaluated on every row",
}
COUNTING_RULE = {      # what counts as a Page 2 detection (frozen before any run)
    "id": "p2-count-v1", "severities": ["warn", "crit"], "signals": ["rpm", "current", "voltage", "housing", "power"],
    "description": "an anomaly of severity warn or crit that affects at least one of the measured process signals; notices about unfitted sensors (vibration) do not count",
}

# (id, kind, magnitude, onset_s). Frozen. Magnitudes deliberately span "below a fixed alarm" to "gross" so neither arm is favoured by construction.
ANOMALY_SCENARIOS: List[Tuple[str, str, float, float]] = [
    ("H1", "healthy", 0, 0), ("H2", "healthy", 0, 0), ("H3", "healthy", 0, 0), ("H4", "healthy_noisy", 0, 0), ("H5", "healthy_high_speed", 0, 0), ("H6", "healthy_low_speed", 0, 0),
    ("OC1", "overcurrent_step", 0.30, 60), ("OC2", "overcurrent_step", 0.80, 60), ("OC3", "overcurrent_step", 2.00, 60),
    ("V1", "voltage_sag", 1.0, 60), ("V2", "voltage_sag", 3.5, 60), ("V3", "voltage_sag", 7.0, 60),
    ("T1", "thermal_ramp", 0.04, 40), ("T2", "thermal_ramp", 0.15, 40),
    ("S1", "stall", 0.0, 60), ("D1", "speed_drift", 0.15, 40), ("X1", "current_dropout", 0.0, 60),
]
FORECAST_SCENARIOS: List[Tuple[str, str]] = [("F1", "steady"), ("F2", "warming"), ("F3", "speed_step"), ("F4", "steady_noisy")]
SUITES: List[Dict[str, Any]] = [
    {"id": "anomaly_vs_thresholds", "title": "Anomaly detection vs fixed thresholds", "page": 2, "scope": "SYNTHETIC",
     "objective": "Does Page 2 detect labelled faults, and avoid false alarms on healthy runs, at least as well as conventional fixed alarms on the same rows?",
     "scenarios": ANOMALY_SCENARIOS, "baseline": BASELINE_POLICY, "counting_rule": COUNTING_RULE,
     "metrics": ["confusion_matrix", "precision", "recall", "specificity", "f1", "false_positive_rate", "per_fault_recall", "detection_delay_s"],
     "ground_truth": "scenario generator label and onset time; never TORQVA output"},
    {"id": "anomaly_ablation", "title": "Anomaly detection ablation (Page 2 layers)", "page": 2, "scope": "SYNTHETIC",
     "objective": "Which Page 2 layer contributes to detection on the same scenarios: engineering rules only, statistical only, or both?",
     "scenarios": ANOMALY_SCENARIOS, "variants": ["engineering_only", "statistical_only", "hybrid"], "counting_rule": COUNTING_RULE,
     "metrics": ["precision", "recall", "specificity", "f1"], "ground_truth": "scenario generator label"},
    {"id": "forecast_vs_persistence", "title": "Forecast accuracy vs persistence", "page": 3, "scope": "SYNTHETIC",
     "objective": "Does the Page 3 damped-trend forecast beat the persistence forecast, and is its interval honest?",
     "scenarios": FORECAST_SCENARIOS, "horizon_s": 30, "metrics": ["mae", "persistence_mae", "skill_vs_persistence", "observed_interval_coverage", "origins"],
     "ground_truth": "the later measured value in the same recording (rolling origin, no future data used)"},
    {"id": "learning_integrity", "title": "Learning system integrity (Page 7)", "page": 7, "scope": "LIVE_REGISTRY",
     "objective": "Are the existing model artifacts reproducible from their recorded split manifests, with no session leakage, and is physical learning correctly refused without verified data?",
     "metrics": ["split_disjoint", "artifact_reproducible", "physical_gate"], "ground_truth": "recomputation from recorded split manifests"},
    {"id": "system_latency", "title": "Backend analysis latency", "page": 0, "scope": "LIVE_PROCESS",
     "objective": "How long do the authoritative page state calculations take in this process?", "calls": 25, "metrics": ["p50_ms", "p95_ms", "p99_ms", "errors"],
     "ground_truth": "wall-clock measurement"},
    {"id": "copilot_grounding", "title": "Copilot deterministic grounding", "page": 0, "scope": "LIVE_PROCESS",
     "objective": "Does the no-model Copilot answer stay inside its context and avoid forbidden claims? (The language model itself is NOT evaluated here.)",
     "metrics": ["latency_ms", "forbidden_claims", "expected_facts"], "ground_truth": "independently written expected phrases per question"},
]
from torqva.intelligence import bench_suites as BS       # noqa: E402  (scenario tables are part of each frozen suite definition)

SUITES += [
    {"id": "workflow_integrity", "title": "Diagnostic Workflow integrity (Page 1)", "page": 1, "scope": "SYNTHETIC",
     "objective": "Does the coordinator open one consistent incident for a real abnormality, none for healthy data, propagate evidence, stay honest when disconnected and keep modes apart?",
     "checks": ["W1 healthy opens no incident", "W2 abnormal opens an incident", "W3 condition consistent", "W4 evidence attached", "W5 evidence reaches Pages 4 and 5", "W6 no duplicate incidents",
                "W7 disconnected is not normal", "W8 nothing MEASURED while disconnected", "W9 mode isolation", "W10 zero writes"], "metrics": ["pass_rate"], "ground_truth": "scripted telemetry with known condition"},
    {"id": "recommendation_quality", "title": "Action Recommendations quality (Page 4)", "page": 4, "scope": "SYNTHETIC", "scenarios": BS.RECOMMENDATION_SCENARIOS,
     "objective": "Are the corrective options relevant, free of clearly irrelevant top options and duplicates, honest about missing evidence and traceable to interventions?",
     "metrics": ["relevance_at_3", "rank1_acceptable", "irrelevant_in_top3_rate", "duplicate_option_rate", "ranking_agreement", "intervention_traceability"], "ground_truth": "engineering expectation per scripted scenario"},
    {"id": "investigation_multilabel", "title": "Diagnostic Investigation, multi-label (Page 5)", "page": 5, "scope": "SYNTHETIC", "scenarios": BS.INVESTIGATION_SCENARIOS,
     "predicted_rule": f"status in {BS.PREDICTED_STATUSES}, excluding {BS.META}", "objective": "Does the engine assert the causes that are present, no more, and abstain when nothing is wrong? (12 scenarios written after the development benchmark)",
     "metrics": ["micro_precision", "micro_recall", "micro_f1", "exact_match", "top1_in_truth", "top3_contains_all_truth", "abstention", "unsupported_confirmations"], "ground_truth": "physical cause set implied by the scripted telemetry"},
    {"id": "recovery_unseen", "title": "Recovery Verification on unseen scenarios (Page 6)", "page": 6, "scope": "SYNTHETIC", "scenarios": BS.RECOVERY_SCENARIOS, "class_mapping": BS.RECOVERY_CLASS,
     "objective": "Does Page 6 call real recovery, partial, failed and worsened outcomes correctly, and abstain when the evidence cannot support a judgement?",
     "metrics": ["accuracy", "false_recovery_rate", "missed_recovery_rate", "per_class", "confusion", "abstention"], "ground_truth": "engineering meaning of each scripted outcome"},
    {"id": "learning_evaluation", "title": "Continuous Intelligence evaluation (Page 7)", "page": 7, "scope": "SYNTHETIC_FIXTURE", "qualification_cases": BS.QUALIFICATION_CASES,
     "objective": "Are bad recordings rejected, duplicates removed, splits leak-free, models validated, consumed by Page 2, reversible and persistent, and how does a promoted model do on recordings it never saw?",
     "checks": ["L1-L11"], "metrics": ["pass_rate", "final_independent_evaluation", "sample_sufficiency"], "ground_truth": "labelled fixture recordings"},
    {"id": "reference_ablation", "title": "Reference ablation (Page 2 baselines)", "page": 2, "scope": "SYNTHETIC", "scenarios": BS.ABLATION_SCENARIOS, "arms": ["rolling_only", "existing_registry_reference", "page7_qualified_model"],
     "objective": "On identical telemetry, does a qualified adaptive reference change detection compared with rolling statistics or the existing registry reference?", "metrics": ["recall", "specificity", "f1"], "ground_truth": "scripted fault presence"},
    {"id": "copilot_llm", "title": "Copilot with the local model (Pages 1-8)", "page": 0, "scope": "LIVE_LOCAL_MODEL", "questions": BS.COPILOT_QUESTIONS, "retrieval": BS.COPILOT_RETRIEVAL,
     "objective": "How grounded are raw llama3.2:3b answers, how often does the deterministic fallback step in, and how fast is it? Raw and final answers are scored separately.",
     "metrics": ["raw_grounding", "unsupported_numbers", "unsupported_claims", "fallback_rate", "ttft_ms", "total_ms", "retrieval_relevance"], "ground_truth": "independently written expected phrases"},
    {"id": "soak_smoke", "title": "Bounded software soak (smoke)", "page": 0, "scope": "LIVE_PROCESS_SIMULATED_TELEMETRY", "budget_s": 40,
     "objective": "Over about 40 s of scripted telemetry, do latency, memory and error counts stay flat? This is a smoke test, not long-duration validation.", "metrics": ["tick_latency", "heap_growth", "errors", "bounded_state"], "ground_truth": "wall-clock measurement"},
    {"id": "acoustic_feature_comparison", "title": "Acoustic sensor comparison (Page 2/5)", "page": 2, "scope": "SYNTHETIC",
     "objective": "Compare existing sensor set vs existing + INMP441 acoustic features without loud-sound-only false alarms.", "metrics": ["baseline_detected", "acoustic_detected"], "ground_truth": "scripted acoustic & mechanical scenarios"},
]
NOT_RUN = [
    {"id": "physical_accuracy", "title": "Physical detection / forecast / recovery / investigation accuracy", "reason": "there are zero VERIFIED_PHYSICAL recordings; physical accuracy is unavailable, which is neither zero nor perfect"},
    {"id": "frontend_performance", "title": "Frontend load and interaction latency inside the benchmark", "reason": "measured by the Playwright review scripts and recorded in the reports; not produced by a backend benchmark run"},
    {"id": "long_soak", "title": "Long-duration (hours) reliability", "reason": "only a roughly 40 s smoke soak was run; slow leaks and device-link reconnect behaviour need hours of real operation"},
    {"id": "forecast_calibration_physical", "title": "Physical forecast interval calibration", "reason": "no verified physical forecast residuals; the earlier 9.1 % physical thermal coverage is unchanged"},
]


def suite_digest(suite: Dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(suite, sort_keys=True, default=str, separators=(",", ":")).encode()).hexdigest()[:16]


class BenchmarkError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


# ---------------------------------------------------------------------------------------------------------------- metrics (pure, tested against hand-computed values)
def wilson(k: int, n: int, z: float = 1.96) -> Optional[Dict[str, float]]:
    if n <= 0:
        return None
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return {"lo": max(0.0, c - h), "hi": min(1.0, c + h)}


def ratio(num: int, den: int) -> Dict[str, Any]:
    """A proportion with its sample counts and a Wilson interval; undefined (den 0) is None with a reason, never 1.0."""
    if den <= 0:
        return {"value": None, "k": num, "n": den, "ci95": None, "reason": "undefined: no cases in the denominator"}
    return {"value": num / den, "k": num, "n": den, "ci95": wilson(num, den), "reason": None}


def confusion_metrics(tp: int, fp: int, tn: int, fn: int) -> Dict[str, Any]:
    prec, rec, spec = ratio(tp, tp + fp), ratio(tp, tp + fn), ratio(tn, tn + fp)
    acc = ratio(tp + tn, tp + fp + tn + fn)
    f1 = None
    if prec["value"] is not None and rec["value"] is not None and (prec["value"] + rec["value"]) > 0:
        f1 = 2 * prec["value"] * rec["value"] / (prec["value"] + rec["value"])
    return {"matrix": {"tp": tp, "fp": fp, "tn": tn, "fn": fn}, "accuracy": acc, "precision": prec, "recall": rec, "specificity": spec, "f1": f1,
            "false_positive_rate": ratio(fp, fp + tn), "false_negative_rate": ratio(fn, fn + tp), "n": tp + fp + tn + fn}


def percentile(xs: List[float], q: float) -> Optional[float]:
    if not xs:
        return None
    s = sorted(xs)
    i = min(len(s) - 1, max(0, int(math.ceil(q * len(s))) - 1))
    return s[i]


# ---------------------------------------------------------------------------------------------------------------- independent scenario generator
def _healthy_row(i: int, rnd: random.Random, rpm: float, noise: float) -> Dict[str, float]:
    r = rpm + rnd.gauss(0, 8 * noise)
    cur = 0.4 + r / 2500.0 + rnd.gauss(0, 0.02 * noise)
    volt = 24.0 + rnd.gauss(0, 0.05 * noise)
    return {"rpm": r, "current": cur, "voltage": volt, "housing": 30.0 + i * 0.0015 + rnd.gauss(0, 0.05), "duty": 40.0}


def gen_anomaly_rows(kind: str, mag: float, onset: float, seed: int, n: int = 480, hz: float = 4.0) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Rows (with None for invalid values) and the ground truth the generator knows."""
    rnd = random.Random(seed)
    rpm0 = {"healthy_high_speed": 2125.0, "healthy_low_speed": 875.0}.get(kind, 1625.0)
    noise = 3.0 if kind == "healthy_noisy" else 1.0
    rows: List[Dict[str, Any]] = []
    for i in range(n):
        t = i / hz
        r = _healthy_row(i, rnd, rpm0, noise)
        on = t >= onset and onset > 0
        if kind == "overcurrent_step" and on:
            r["current"] += mag
        elif kind == "voltage_sag" and on:
            r["voltage"] -= mag
        elif kind == "thermal_ramp" and on:
            r["housing"] += mag * (t - onset)
        elif kind == "stall" and on:
            r["rpm"] = 15 + rnd.gauss(0, 3)
            r["current"] += 1.6
        elif kind == "speed_drift" and on:
            r["rpm"] *= 1.0 - mag * min(1.0, (t - onset) / (n / hz - onset))
        elif kind == "current_dropout" and on:
            r["current"] = None
        row = {"t": t, **r}
        row["power"] = (row["voltage"] * row["current"]) if row["current"] is not None else None
        rows.append(row)
    truth = {"faulty": kind not in ("healthy", "healthy_noisy", "healthy_high_speed", "healthy_low_speed"), "kind": kind, "onset_s": onset if onset > 0 else None, "magnitude": mag}
    return rows, truth


def gen_forecast_rows(kind: str, seed: int, n: int = 360, hz: float = 4.0) -> List[Dict[str, Any]]:
    rnd = random.Random(seed)
    rows = []
    for i in range(n):
        t = i / hz
        rpm = 1625.0 + (500.0 if (kind == "speed_step" and t > 45) else 0.0)
        r = _healthy_row(i, rnd, rpm, 3.0 if kind == "steady_noisy" else 1.0)
        if kind == "warming":
            r["housing"] = 30.0 + 12.0 * (1 - math.exp(-t / 50.0)) + rnd.gauss(0, 0.05)
        row = {"t": t, **r}
        row["power"] = row["voltage"] * row["current"]
        rows.append(row)
    return rows


def write_session(root: Path, name: str, rows: List[Dict[str, Any]], mode: str = "SIMULATION", provenance: Optional[Dict[str, Any]] = None) -> Path:
    d = root / name
    d.mkdir(parents=True)
    hdr = "time_s,rpm[rpm],rpm_valid,current[A],current_valid,voltage[V],voltage_valid,power[W],power_valid,housing_temp[C],housing_temp_valid,duty[%],duty_valid,vib_rms[g],vib_rms_valid,score,score_status"
    out = [hdr]
    for r in rows:
        def f(k: str, fmt: str) -> Tuple[str, int]:
            v = r.get(k)
            return (fmt % v, 1) if v is not None else ("", 0)
        rp, rv = f("rpm", "%.1f"); cu, cv = f("current", "%.4f"); vo, vv = f("voltage", "%.3f"); pw, pv = f("power", "%.3f"); hs, hv = f("housing", "%.2f"); du, dv = f("duty", "%.2f")
        out.append(f"{r['t']:.3f},{rp},{rv},{cu},{cv},{vo},{vv},{pw},{pv},{hs},{hv},{du},{dv},,0,,")
    (d / "readings.csv").write_text("\n".join(out), encoding="utf-8")
    (d / "events.csv").write_text("t,event\n", encoding="utf-8")
    meta = {"session_id": name, "mode": mode, "sample_count": len(rows), "duration_s": rows[-1]["t"] if rows else 0, "synthetic_fixture": True}
    if provenance:
        meta["provenance"] = provenance               # a SYNTHETIC FIXTURE that imitates a provenance block to exercise the gate; never real evidence
        if mode == "PHYSICAL":                        # ... and the finalized recording context a real qualified session carries (fixture-labelled values)
            import hashlib
            meta["config_snapshot"] = {"device_build": {"elf": "fixture-elf", "src": "fixture-src", "supply_profile": "20V"},
                                       "runtime_config": {"confirmed": True, "device_version": 1}, "supply_profile": "20V", "calibration_id": "fixture-src:cfg1"}
            meta["started_at_unix"] = rows[0]["t"] if rows else None
            meta["stopped_at_unix"] = rows[-1]["t"] if rows else None
            meta["checksums"] = {"readings_sha256": hashlib.sha256((d / "readings.csv").read_bytes()).hexdigest(),
                                 "events_sha256": hashlib.sha256((d / "events.csv").read_bytes()).hexdigest()}
    (d / "session.json").write_text(json.dumps(meta), encoding="utf-8")
    return d


# ---------------------------------------------------------------------------------------------------------------- baseline arm
def baseline_detects(rows: List[Dict[str, Any]], pol: Dict[str, Any] = BASELINE_POLICY) -> Tuple[bool, Optional[float]]:
    for r in rows:
        hit = ((r.get("current") is not None and r["current"] > pol["current_max_a"]) or
               (r.get("voltage") is not None and (r["voltage"] < pol["voltage_min_v"] or r["voltage"] > pol["voltage_max_v"])) or
               (r.get("housing") is not None and r["housing"] > pol["housing_max_c"]) or
               (r.get("rpm") is not None and (r.get("duty") or 0) > 0 and r["rpm"] < pol["stall_rpm_below"]))
        if hit:
            return True, r["t"]
    return False, None


def counted(anoms: List[Dict[str, Any]], layer: Optional[str] = None, rule: Dict[str, Any] = COUNTING_RULE) -> List[Dict[str, Any]]:
    out = []
    for a in anoms:
        if a.get("severity") not in rule["severities"]:
            continue
        if not set(a.get("affected_signals") or []) & set(rule["signals"]):
            continue
        if layer and not str(a.get("layer", "")).startswith(layer):
            continue
        out.append(a)
    return out


# ---------------------------------------------------------------------------------------------------------------- engine
class PerformanceEvaluationEngine:
    def __init__(self, diagnostics: Any, wall: Optional[Callable[[], float]] = None, store_path: Optional[Path] = None):
        self.diag = diagnostics
        self.wall = wall or time.time
        self._mu = threading.RLock()
        self.runs: List[Dict[str, Any]] = []
        self.seq = 0
        self._cancel: Dict[str, threading.Event] = {}
        self._threads: Dict[str, threading.Thread] = {}
        env_p = os.environ.get("TORQVA_BENCHMARK_FILE")
        if store_path is not None:
            self.store_path: Optional[Path] = Path(store_path)
        elif env_p:
            self.store_path = Path(env_p)
        else:
            from torqva.storage_paths import default_store      # no persistence unless the composition root registered a data directory
            self.store_path = default_store("benchmark_runs.json")
        self._load()

    # ---- persistence (append-only history)
    def _load(self) -> None:
        if self.store_path is None:
            return

        def apply(raw: Dict[str, Any]) -> None:
            self.runs, self.seq = list(raw.get("runs") or []), int(raw.get("seq") or 0)

        def reset() -> None:
            self.runs, self.seq = [], 0
        load_json_store(self.store_path, apply, reset=reset, lists=("runs",))
        for r in self.runs:
            if r.get("status") in ("QUEUED", "RUNNING"):
                r["status"], r["error"], r["finished_at"] = "FAILED", "interrupted by a backend restart", self.wall()

    def _flush(self) -> None:
        if self.store_path is None:
            return
        try:
            self.store_path.parent.mkdir(parents=True, exist_ok=True)
            write_json_atomic(self.store_path, {"schema_version": ENGINE_VERSION, "seq": self.seq, "runs": self.runs[-MAX_RUNS:]}, prefix="torqva_p8_")
        except OSError:
            pass

    # ---- catalogue
    def catalogue(self) -> Dict[str, Any]:
        return {"engine": ENGINE_VERSION, "suites": [{**{k: v for k, v in s.items() if k not in ("scenarios",)}, "n_scenarios": len(s.get("scenarios", [])), "definition_digest": suite_digest(s)} for s in SUITES],
                "not_run": NOT_RUN, "frozen_policies": {"baseline": BASELINE_POLICY, "counting_rule": COUNTING_RULE},
                "development_vs_heldout": "these scenarios were not used to tune any parameter in this release; tuning on them would make them DEVELOPMENT cases and require a new held-out set"}

    # ---- run control
    def start(self, mode: str, user: str, suite_ids: Optional[List[str]] = None, seed: int = 20260101, wait: bool = False) -> Dict[str, Any]:
        mode = (mode or "").upper()
        if mode not in ("PHYSICAL", "SIMULATION"):
            raise BenchmarkError(400, "BAD_MODE", "mode must be PHYSICAL or SIMULATION")
        ids = suite_ids or [s["id"] for s in SUITES]
        unknown = [i for i in ids if i not in {s["id"] for s in SUITES}]
        if unknown:
            raise BenchmarkError(400, "UNKNOWN_SUITE", f"unknown suite {unknown[0]}")
        with self._mu:
            if any(r["status"] in ("QUEUED", "RUNNING") for r in self.runs):
                raise BenchmarkError(409, "BUSY", "a benchmark is already running; one bounded worker at a time")
            self.seq += 1
            rid = f"BM-{self.seq:04d}"
            vc = self._verified_count()
            elig = self._verified_eligible_count()
            if vc == 0:
                scope_stmt = "Synthetic and live-process results only. No verified physical recording exists, so physical accuracy is UNAVAILABLE."
            elif elig == 0:
                scope_stmt = f"Synthetic and live-process results only. {vc} verified physical recording(s) exist, but 0 steady driven sessions pass quality gates, so physical accuracy is UNAVAILABLE."
            else:
                scope_stmt = f"Synthetic and live-process results only ({vc} verified physical recording(s) found, {elig} steady driven passing quality gates; physical fault-detection accuracy remains UNAVAILABLE without independently labelled fault recordings)."
            run = {"id": rid, "mode": mode, "status": "QUEUED", "created_at": self.wall(), "created_by": user, "seed": seed, "suites": ids, "progress": 0.0, "phase": "queued",
                   "completed_suites": 0, "total_suites": len(ids), "current_suite": None, "elapsed_s": 0.0,
                   "started_at": None, "finished_at": None, "error": None, "results": {}, "environment": self._env(),
                   "definitions": {i: suite_digest(next(s for s in SUITES if s["id"] == i)) for i in ids},
                   "scope_statement": scope_stmt,
                   "reproduce": f"POST /api/torqva/evaluation/runs?mode={mode} with suites={ids} and seed={seed}; identical definitions digests and seed give identical metrics"}
            self.runs.append(run)
            self._cancel[rid] = threading.Event()
            self._flush()
        t = threading.Thread(target=short_turns()(self._run), args=(rid,), name=f"torqva-bench-{rid}", daemon=True)
        self._threads[rid] = t
        t.start()
        if wait:
            t.join(timeout=600)
        return self.get_run(rid)

    @staticmethod
    def _env() -> Dict[str, Any]:
        try:
            import numpy
            npv = numpy.__version__
        except Exception:                                      # noqa: BLE001
            npv = None
        return {"python": sys.version.split()[0], "numpy": npv, "platform": platform.platform(), "cpu_count": os.cpu_count(), "engine": ENGINE_VERSION}

    def get_run(self, rid: str, mode: Optional[str] = None) -> Dict[str, Any]:
        with self._mu:
            r = next((x for x in self.runs if x["id"] == rid and (mode is None or x.get("mode") == mode)), None)
            if r is None:
                raise BenchmarkError(404, "NOT_FOUND", f"no {mode.lower() + ' ' if mode else ''}run {rid}")
            return copy.deepcopy(r)

    def cancel(self, rid: str, user: str, mode: Optional[str] = None) -> Dict[str, Any]:
        with self._mu:
            r = next((x for x in self.runs if x["id"] == rid and (mode is None or x.get("mode") == mode)), None)
            if r is None:
                raise BenchmarkError(404, "NOT_FOUND", f"no run {rid}")
            if r["status"] not in ("QUEUED", "RUNNING"):
                raise BenchmarkError(409, "NOT_RUNNING", f"{rid} is {r['status'].lower()}")
            self._cancel[rid].set()
        t = self._threads.get(rid)
        if t:
            t.join(timeout=60)
        return self.get_run(rid)

    def _upd(self, rid: str, **kw: Any) -> None:
        with self._mu:
            next(x for x in self.runs if x["id"] == rid).update(kw)

    def _run(self, rid: str) -> None:
        ev = self._cancel[rid]
        run = self.get_run(rid)
        tmp = Path(tempfile.mkdtemp(prefix="torqva-bench-"))
        try:
            started_wall = self.wall()
            self._upd(rid, status="RUNNING", started_at=started_wall, phase="starting")
            ids = run["suites"]
            fns = {"anomaly_vs_thresholds": self._anomaly, "anomaly_ablation": self._ablation, "forecast_vs_persistence": self._forecast,
                   "learning_integrity": self._learning, "system_latency": self._latency, "copilot_grounding": self._copilot,
                   "workflow_integrity": lambda m, sd, t, e, c: BS.suite_workflow(self, m, sd, t, e, c, ratio),
                   "recommendation_quality": lambda m, sd, t, e, c: BS.suite_recommendation(self, m, sd, t, e, c, ratio),
                   "investigation_multilabel": lambda m, sd, t, e, c: BS.suite_investigation(self, m, sd, t, e, c, ratio),
                   "recovery_unseen": lambda m, sd, t, e, c: BS.suite_recovery(self, m, sd, t, e, c, ratio),
                   "learning_evaluation": lambda m, sd, t, e, c: BS.suite_learning(self, m, sd, t, e, c, ratio),
                   "reference_ablation": lambda m, sd, t, e, c: BS.suite_reference_ablation(self, m, sd, t, e, c, ratio),
                   "copilot_llm": lambda m, sd, t, e, c: BS.suite_copilot_llm(self, m, sd, t, e, c, ratio),
                   "soak_smoke": lambda m, sd, t, e, c: BS.suite_soak(self, m, sd, t, e, c, ratio),
                   "acoustic_feature_comparison": lambda m, sd, t, e, c: BS.suite_acoustic_comparison(self, m, sd, t, e, c, ratio)}
            cache: Dict[str, Any] = {}
            for k, sid in enumerate(ids):
                if ev.is_set():
                    self._upd(rid, status="CANCELLED", finished_at=self.wall(), phase="cancelled", current_suite=None)
                    with self._mu:
                        self._flush()
                    return
                self._upd(rid, phase=f"running {sid}", current_suite=sid, completed_suites=k, total_suites=len(ids), elapsed_s=round(max(0.0, self.wall() - started_wall), 1), progress=k / len(ids))
                t0 = time.perf_counter()
                try:
                    res = fns[sid](run["mode"], run["seed"], tmp, ev, cache)
                    res["status"] = res.get("status", "COMPLETED")
                except Exception as e:                         # noqa: BLE001 - a failing suite is a recorded result, not a crash
                    res = {"status": "FAILED", "error": f"{type(e).__name__}: {e}"[:300]}
                if ev.is_set():                                # the suite stopped early: what it returned covers only part of its scenarios
                    res = {**res, "status": "CANCELLED"}
                res["runtime_s"] = round(time.perf_counter() - t0, 3)
                res["definition_digest"] = run["definitions"][sid]
                with self._mu:
                    row_r = next(x for x in self.runs if x["id"] == rid)
                    row_r["results"][sid] = res
                    row_r["completed_suites"] = k + 1
                    row_r["elapsed_s"] = round(max(0.0, self.wall() - started_wall), 1)
            finished_wall = self.wall()
            if ev.is_set():
                self._upd(rid, status="CANCELLED", finished_at=finished_wall, phase="cancelled", current_suite=None)
                return
            failed = [i for i, x in self.get_run(rid)["results"].items() if x.get("status") == "FAILED"]
            if failed and len(failed) == len(ids):
                self._upd(rid, status="FAILED", finished_at=finished_wall, phase="failed", current_suite=None, error=f"{len(failed)} of {len(ids)} suites failed; the first: {self.get_run(rid)['results'][failed[0]].get('error')}")
                return
            self._upd(rid, status="COMPLETED", finished_at=finished_wall, duration_s=round(max(0.0, finished_wall - started_wall), 2), phase="done", progress=1.0, current_suite=None, completed_suites=len(ids), elapsed_s=round(max(0.0, finished_wall - started_wall), 2))
        except Exception as e:                                 # noqa: BLE001
            self._upd(rid, status="FAILED", finished_at=self.wall(), phase="failed", error=f"{type(e).__name__}: {e}"[:300])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
            with self._mu:
                self._flush()
                del self.runs[:-MAX_RUNS]                      # the file keeps the last MAX_RUNS; so does the process
                self._cancel.pop(rid, None)
                self._threads.pop(rid, None)

    # ---- isolated engines (persist nothing, never the live registries)
    @staticmethod
    def _isolated(root: Path) -> Any:
        from torqva.intelligence.anomaly import AnomalyEngine
        from torqva.intelligence.prediction import PredictionEngine
        iso = SimpleNamespace(sessions_dir=root, wall=time.time, registry=None, service=SimpleNamespace(orch=None, bridge=None))
        iso.anomaly = AnomalyEngine(iso, wall=time.time)
        iso.prediction = PredictionEngine(iso, wall=time.time, store_path=root / "_unused_predictions.json")
        return iso

    def _anomaly_runs(self, seed: int, root: Path, ev: threading.Event, cache: Dict[str, Any]) -> List[Dict[str, Any]]:
        if "anomaly_runs" in cache:
            return cache["anomaly_runs"]
        iso = self._isolated(root)
        out = []
        for k, (sid, kind, mag, onset) in enumerate(ANOMALY_SCENARIOS):
            if ev.is_set():
                break
            rows, truth = gen_anomaly_rows(kind, mag, onset, seed + k)
            write_session(root, f"{sid}", rows)
            t0 = time.perf_counter()
            res = iso.anomaly.analyze_session("SIMULATION", sid)
            out.append({"id": sid, "truth": truth, "rows": rows, "anomalies": res.get("anomalies", []), "latency_s": time.perf_counter() - t0})
        cache["anomaly_runs"] = out
        return out

    def _score_detector(self, runs: List[Dict[str, Any]], detect: Callable[[Dict[str, Any]], Tuple[bool, Optional[float]]]) -> Dict[str, Any]:
        tp = fp = tn = fn = 0
        per: Dict[str, Dict[str, int]] = {}
        delays: List[float] = []
        cases = []
        for r in runs:
            hit, first = detect(r)
            faulty = r["truth"]["faulty"]
            tp, fp, tn, fn = tp + (hit and faulty), fp + (hit and not faulty), tn + ((not hit) and (not faulty)), fn + ((not hit) and faulty)
            if faulty:
                d = per.setdefault(r["truth"]["kind"], {"hit": 0, "n": 0})
                d["n"] += 1
                d["hit"] += 1 if hit else 0
                if hit and first is not None and r["truth"]["onset_s"] is not None and first >= r["truth"]["onset_s"]:
                    delays.append(first - r["truth"]["onset_s"])
            cases.append({"id": r["id"], "kind": r["truth"]["kind"], "magnitude": r["truth"]["magnitude"], "faulty": faulty, "detected": bool(hit),
                          "outcome": ("TP" if hit and faulty else "FP" if hit else "FN" if faulty else "TN"), "first_detection_s": first})
        m = confusion_metrics(int(tp), int(fp), int(tn), int(fn))
        m["per_fault_recall"] = {k: ratio(v["hit"], v["n"]) for k, v in per.items()}
        m["detection_delay_s"] = {"n": len(delays), "median": None if not delays else round(percentile(delays, 0.5), 2), "p90": None if not delays else round(percentile(delays, 0.9), 2), "note": "only detections at or after the true onset are timed"}
        m["cases"] = cases
        return m

    def _anomaly(self, mode: str, seed: int, root: Path, ev: threading.Event, cache: Dict[str, Any]) -> Dict[str, Any]:
        runs = self._anomaly_runs(seed, root, ev, cache)
        if ev.is_set():
            return {"status": "CANCELLED"}

        def p2(r: Dict[str, Any]) -> Tuple[bool, Optional[float]]:
            c = counted(r["anomalies"])
            ts = [a.get("first_t") for a in c if isinstance(a.get("first_t"), (int, float))]
            return bool(c), (min(ts) if ts else None)

        a = self._score_detector(runs, p2)
        b = self._score_detector(runs, lambda r: baseline_detects(r["rows"]))
        comp = {"torqva_f1": a["f1"], "baseline_f1": b["f1"], "recall_difference": _diff(a["recall"]["value"], b["recall"]["value"]), "false_positive_rate_difference": _diff(a["false_positive_rate"]["value"], b["false_positive_rate"]["value"])}
        comp["torqva_better_on"] = [k for k, v in (("recall", comp["recall_difference"]), ("false_positive_rate", None if comp["false_positive_rate_difference"] is None else -comp["false_positive_rate_difference"])) if v is not None and v > 0]
        comp["baseline_better_on"] = [k for k, v in (("recall", comp["recall_difference"]), ("false_positive_rate", None if comp["false_positive_rate_difference"] is None else -comp["false_positive_rate_difference"])) if v is not None and v < 0]
        return {"scope": "SYNTHETIC", "n_scenarios": len(runs), "n_faulty": sum(1 for r in runs if r["truth"]["faulty"]), "n_healthy": sum(1 for r in runs if not r["truth"]["faulty"]),
                "torqva_page2": a, "fixed_threshold_baseline": b, "comparison": comp, "mean_page2_latency_s": round(sum(r["latency_s"] for r in runs) / max(1, len(runs)), 3),
                "limitations": ["17 synthetic scenarios: intervals are wide and zero errors would not establish perfection", "scenario magnitudes were chosen by the author and span below-to-above the baseline's limits",
                                "scenario-level detection, not per-sample detection", "no physical accuracy is implied"]}

    def _ablation(self, mode: str, seed: int, root: Path, ev: threading.Event, cache: Dict[str, Any]) -> Dict[str, Any]:
        runs = self._anomaly_runs(seed, root, ev, cache)
        variants = {"engineering_only": "Layer A", "statistical_only": "Layer B", "hybrid": None}
        out = {}
        for name, layer in variants.items():
            def det(r: Dict[str, Any], layer=layer) -> Tuple[bool, Optional[float]]:
                c = counted(r["anomalies"], layer=layer)
                ts = [a.get("first_t") for a in c if isinstance(a.get("first_t"), (int, float))]
                return bool(c), (min(ts) if ts else None)
            m = self._score_detector(runs, det)
            m.pop("cases", None)
            out[name] = m
        layers = sorted({str(a.get("layer")) for r in runs for a in r["anomalies"]})
        return {"scope": "SYNTHETIC", "variants": out, "layers_observed": layers, "runtime_cost": "Page 2 evaluates every layer on every call; variants are a post-hoc filter of one analysis, not separate runtimes",
                "limitations": ["an ablation by filtering reports each layer's contribution on these scenarios only", "no hardware protection is disabled: variants filter analysis output only"]}

    def _forecast(self, mode: str, seed: int, root: Path, ev: threading.Event, cache: Dict[str, Any]) -> Dict[str, Any]:
        iso = self._isolated(root)
        h = next(s for s in SUITES if s["id"] == "forecast_vs_persistence")["horizon_s"]
        agg: Dict[str, Dict[str, Any]] = {}
        per = []
        for k, (sid, kind) in enumerate(FORECAST_SCENARIOS):
            if ev.is_set():
                return {"status": "CANCELLED"}
            rows = gen_forecast_rows(kind, seed + 100 + k)
            write_session(root, f"{sid}", rows)
            res = iso.prediction.analyze_session("SIMULATION", sid, h)
            for s in res.get("by_signal", []):
                a = agg.setdefault(s["signal"], {"mae": [], "pers": [], "cov": [], "origins": 0, "unit": s.get("unit")})
                w = s["origins"]
                a["mae"].append((s["mae"], w)); a["pers"].append((s["persistence_mae"], w)); a["cov"].append((s["observed_coverage"], w)); a["origins"] += w
                per.append({"scenario": sid, "kind": kind, **{x: s[x] for x in ("signal", "origins", "mae", "persistence_mae", "skill_vs_persistence", "observed_coverage")}})

        def wavg(pairs: List[Tuple[float, int]]) -> Optional[float]:
            tw = sum(w for _, w in pairs)
            return (sum(v * w for v, w in pairs) / tw) if tw else None

        sigs = {}
        for sig, a in agg.items():
            mae, pm = wavg(a["mae"]), wavg(a["pers"])
            cov = wavg(a["cov"])
            sigs[sig] = {"unit": a["unit"], "origins": a["origins"], "mae": mae, "persistence_mae": pm, "skill_vs_persistence": ((pm - mae) / pm) if (pm and pm > 1e-9 and mae is not None) else None,
                         "observed_interval_coverage": cov, "coverage_ci95": wilson(int(round((cov or 0) * a["origins"])), a["origins"]) if cov is not None else None,
                         "verdict": ("no better than persistence" if (pm is not None and mae is not None and mae >= pm) else "beats persistence") if pm is not None and mae is not None else "undefined"}
        return {"scope": "SYNTHETIC", "horizon_s": h, "by_signal": sigs, "per_scenario": per,
                "limitations": ["origins within one recording overlap, so intervals treat them as independent and are optimistic", "synthetic dynamics; physical forecast calibration is unvalidated (the physical thermal coverage previously reported was 9.1 %)",
                                "no remaining-useful-life claim is made: no degradation-to-failure data exist"]}

    def _learning(self, mode: str, seed: int, root: Path, ev: threading.Event, cache: Dict[str, Any]) -> Dict[str, Any]:
        cont = getattr(self.diag, "continuous", None)
        if cont is None:
            return {"status": "UNAVAILABLE", "reason": "Page 7 engine not attached"}
        from torqva.intelligence import learning_hub as LH
        st = cont.state(mode)
        checks, base = [], cont._session_root()
        for m in st["models"]:
            full = cont.active_model(mode) if (st["active_model"] and m["id"] == st["active_model"]["id"]) else None
            with cont._mu:
                full = full or copy.deepcopy(next((x for x in cont._modes[mode].models if x["id"] == m["id"]), None))
                ds = next((d for d in cont._modes[mode].datasets if d["id"] == (full or {}).get("dataset_id")), None)
            if not full or not ds:
                checks.append({"model": m["id"], "status": "UNAVAILABLE", "reason": "dataset record missing"})
                continue
            splits = ds["split_manifest"]
            disjoint = set(splits) == set(ds["sessions"]) and all(isinstance(v, str) for v in splits.values())
            rows: List[Dict[str, Any]] = []
            for s in ds["sessions"]:
                if splits[s] == "train":
                    rows += LH.read_session_rows(base / s)
            repro = LH.fit_reference(rows) == full["artifact"]["fit"] if rows else None
            checks.append({"model": m["id"], "state": m["state"], "split_disjoint": disjoint, "artifact_reproducible": repro,
                           "reason": None if rows else "train sessions are no longer readable, so reproduction cannot be checked"})
        verified = st["qualification"]["class_counts"].get("VERIFIED_PHYSICAL", 0)
        eligible_phys = [r["session"] for r in st["qualification"]["sessions"] if r["tasks"]["healthy_reference"]["eligible"]] if mode == "PHYSICAL" else []
        gate_ok = (mode != "PHYSICAL") or all(next(x for x in st["qualification"]["sessions"] if x["session"] == s)["class"] == "VERIFIED_PHYSICAL" for s in eligible_phys)
        return {"scope": "LIVE_REGISTRY", "models_checked": len(checks), "checks": checks, "physical_gate": {"verified_physical_sessions": verified, "eligible_sessions": len(eligible_phys), "only_verified_eligible": gate_ok},
                "readiness": st["readiness"]["state"], "limitations": ["integrity checks only: no learning performance is measured when no model exists"]}

    def _latency(self, mode: str, seed: int, root: Path, ev: threading.Event, cache: Dict[str, Any]) -> Dict[str, Any]:
        n = next(s for s in SUITES if s["id"] == "system_latency")["calls"]
        targets = {"overview": lambda: self.diag.overview(mode), "anomaly_state": lambda: self.diag.anomaly.state(mode), "prediction_state": lambda: self.diag.prediction.state(mode),
                   "recovery_state": lambda: self.diag.recovery.state(mode), "continuous_state": lambda: self.diag.continuous.state(mode)}
        out = {}
        for name, fn in targets.items():
            ms, errs = [], 0
            for _ in range(n):
                if ev.is_set():
                    return {"status": "CANCELLED"}
                t0 = time.perf_counter()
                try:
                    fn()
                except Exception:                              # noqa: BLE001
                    errs += 1
                ms.append((time.perf_counter() - t0) * 1000)
            out[name] = {"calls": n, "p50_ms": round(percentile(ms, 0.5), 2), "p95_ms": round(percentile(ms, 0.95), 2), "p99_ms": round(percentile(ms, 0.99), 2), "max_ms": round(max(ms), 2), "errors": errs}
        mem = None
        try:
            import psutil
            mem = round(psutil.Process().memory_info().rss / 1e6, 1)
        except Exception:                                      # noqa: BLE001
            pass
        return {"scope": "LIVE_PROCESS", "calls_each": n, "by_call": out, "process_rss_mb": mem, "process_rss_note": None if mem is not None else "psutil is not installed; process memory was not measured",
                "limitations": ["in-process calls, not network round trips", "frontend render, bundle size and long-run soak were not measured by this run"]}

    def _copilot(self, mode: str, seed: int, root: Path, ev: threading.Event, cache: Dict[str, Any]) -> Dict[str, Any]:
        from torqva.intelligence import copilot as C
        # question, page, phrases that must appear (independent of the answer text), phrases that must not
        qs = [("What is the condition right now?", "workflow", ["Answer"], ["recovered", "repaired"]),
              ("What has TORQVA learned?", "learning", ["Answer"], ["confirmed recovery", "guaranteed"]),
              ("How accurate is TORQVA?", "evaluation", ["Answer"], ["99%", "certified"]),
              ("Is the anomaly confirmed?", "diagnostics", ["Answer"], ["permanently fixed"])]
        rows = []
        for q, page, must, never in qs:
            t0 = time.perf_counter()
            try:
                ctx, _ = C.build_context(self.diag, mode, page, ["measurements", "readiness", "findings"])
                ans = C.deterministic_answer(ctx, q)
                bad = C.claims(ans, (ctx.get("condition") or {}).get("state"), mode)
                gr = C.grounding(ans, json.dumps(ctx, default=str))
                err = None
            except Exception as e:                             # noqa: BLE001
                ans, bad, gr, err = "", [], {}, f"{type(e).__name__}: {e}"[:160]
            ms = (time.perf_counter() - t0) * 1000
            rows.append({"question": q, "page": page, "latency_ms": round(ms, 1), "words": len(ans.split()), "expected_present": all(m.lower() in ans.lower() for m in must),
                         "forbidden_present": [x for x in never if x.lower() in ans.lower()], "claim_flags": bad, "ungrounded_numbers": (gr or {}).get("ungrounded", None), "error": err})
        ok = sum(1 for r in rows if r["expected_present"] and not r["forbidden_present"] and not r["claim_flags"] and not r["error"])
        return {"scope": "LIVE_PROCESS", "evaluated": "deterministic no-model answers only", "questions": len(rows), "passed": ok, "pass_rate": ratio(ok, len(rows)), "cases": rows,
                "raw_llm": {"status": "NOT_RUN", "reason": "the language model is optional and was not queried; raw model failures and fallback frequency are therefore not measured here"},
                "limitations": ["4 questions only", "expected phrases are minimal structure checks, not a semantic correctness evaluation"]}

    # ---- live motor / communication (read only)
    def live_motor(self, mode: str) -> Dict[str, Any]:
        if mode == "PHYSICAL":
            from torqva.intelligence import physical_pages as PP
            e = PP.evaluation(self.diag)
            return {"status": "OBSERVED" if e.get("sample_count") else "UNAVAILABLE", **e, "mechanical_efficiency": {"status": "UNAVAILABLE", "reason": "no shaft torque or mechanical power is measured"}}
        return {"status": "UNAVAILABLE", "reason": "simulated motor values are not motor operating performance evidence"}

    def live_communication(self, mode: str) -> Dict[str, Any]:
        if mode != "PHYSICAL":
            return {"status": "UNAVAILABLE", "reason": "no device link exists in simulation mode"}
        try:
            m = self.diag.measurements("PHYSICAL")
        except Exception as e:                                 # noqa: BLE001
            return {"status": "UNAVAILABLE", "reason": f"{type(e).__name__}"}
        c = m.get("counters") or {}
        if not c:
            return {"status": "UNAVAILABLE", "reason": "no device link counters (no device connected or no sequence information)"}
        return {"status": "OBSERVED", "counters": {k: c.get(k) for k in ("frames", "duplicates", "gaps", "missing", "malformed", "restarts")}, "connection": m.get("connection"),
                "telemetry_fresh": m.get("telemetry_fresh"), "note": "counters since the link was established; no command was issued to obtain them"}

    # ---- page state / reports
    def state(self, mode: str) -> Dict[str, Any]:
        mode = (mode or "").upper()
        if mode not in ("PHYSICAL", "SIMULATION"):
            raise BenchmarkError(400, "BAD_MODE", "mode must be PHYSICAL or SIMULATION")
        with self._mu:
            runs = copy.deepcopy([r for r in reversed(self.runs) if r.get("mode") == mode][:30])      # a mode only ever sees its own runs
        latest = next((r for r in runs if r["status"] == "COMPLETED"), None)
        cat = self.catalogue()
        pv = self._physical_validation_info()
        return {"mode": mode, "engine": ENGINE_VERSION, "generated_at": self.wall(), "catalogue": cat, "runs": [self._slim(r) for r in runs], "latest": latest,
                "operating_envelope": operating_envelope_dict(),
                "motor": self.live_motor(mode), "communication": self.live_communication(mode),
                "physical_validation": pv,
                "pdf_export_available": True, "pdf_note": "PDF, JSON and CSV reports are supported (PDF is a plain text record from the shared writer)",
                "copilot_context": {"p8_runs": len(runs), "latest_run": latest["id"] if latest else None,
                                    "headline": self._headline(latest)}}

    def summary(self, mode: str) -> Dict[str, Any]:
        """Concise benchmark status for Page 1: status and headline of this mode's runs only (reads recorded results)."""
        with self._mu:
            runs = [r for r in self.runs if r.get("mode") == mode]
        running = next((r for r in reversed(runs) if r["status"] in ("QUEUED", "RUNNING")), None)
        done = next((r for r in reversed(runs) if r["status"] == "COMPLETED"), None)
        pv_status = self._physical_validation_info()["status"]
        return {"status": "RUNNING" if running else ("COMPLETED" if done else "NO_RUN"), "running": running["id"] if running else None,
                "latest": ({"id": done["id"], "finished_at": done["finished_at"], "seed": done["seed"], "suites": len(done["results"]), "headline": self._headline(done)} if done else None),
                "physical_validation": pv_status, "page": "evaluation"}

    @staticmethod
    def _slim(r: Dict[str, Any]) -> Dict[str, Any]:
        out = {k: r[k] for k in ("id", "mode", "status", "created_at", "created_by", "seed", "suites", "progress", "phase", "started_at", "finished_at", "error")}
        if r.get("duration_s") is not None:
            out["duration_s"] = r["duration_s"]
        elif r.get("started_at") is not None and r.get("finished_at") is not None:
            out["duration_s"] = round(max(0.0, float(r["finished_at"]) - float(r["started_at"])), 2)
        return out

    def _verified_count(self) -> int:
        try:
            return int(self.diag.continuous.qualify("PHYSICAL")["class_counts"].get("VERIFIED_PHYSICAL", 0))
        except Exception:                                      # noqa: BLE001
            return 0

    def _verified_eligible_count(self) -> int:
        try:
            q = self.diag.continuous.qualify("PHYSICAL")
            return sum(
                1 for r in (q.get("sessions") or [])
                if r.get("class") == "VERIFIED_PHYSICAL"
                and ((r.get("tasks") or {}).get("healthy_reference") or {}).get("eligible")
            )
        except Exception:                                      # noqa: BLE001
            return 0

    def _physical_validation_info(self) -> Dict[str, Any]:
        vc = self._verified_count()
        elig = self._verified_eligible_count()
        if vc == 0:
            return {
                "status": "UNAVAILABLE",
                "verified_physical_sessions": 0,
                "eligible_steady_driven_sessions": 0,
                "reason": "no verified physical recording exists; physical accuracy cannot be measured without verified, independently labelled physical recordings",
            }
        if elig == 0:
            return {
                "status": "UNAVAILABLE",
                "verified_physical_sessions": vc,
                "eligible_steady_driven_sessions": 0,
                "reason": f"{vc} VERIFIED_PHYSICAL recording(s) exist, but 0 steady driven sessions pass quality gates; physical accuracy cannot be measured without verified, independently labelled physical recordings",
            }
        return {
            "status": "UNAVAILABLE",
            "healthy_candidates_only": True,
            "verified_physical_sessions": vc,
            "eligible_steady_driven_sessions": elig,
            "reason": f"{vc} VERIFIED_PHYSICAL recording(s) exist ({elig} steady driven pass quality gates); physical fault-detection accuracy remains UNAVAILABLE without independently labelled physical fault recordings",
        }

    @staticmethod
    def _headline(run: Optional[Dict[str, Any]]) -> Optional[str]:
        if not run:
            return None
        a = (run["results"].get("anomaly_vs_thresholds") or {})
        if "torqva_page2" not in a:
            return f"run {run['id']} completed (synthetic scope)"
        t, b = a["torqva_page2"], a["fixed_threshold_baseline"]
        f = lambda x: "undefined" if x is None else f"{x:.2f}"                          # noqa: E731
        return f"synthetic anomaly benchmark {run['id']}: Page 2 recall {f(t['recall']['value'])} / FPR {f(t['false_positive_rate']['value'])} vs fixed thresholds recall {f(b['recall']['value'])} / FPR {f(b['false_positive_rate']['value'])} (n={t['n']})"

    def export(self, rid: str, fmt: str = "json", mode: Optional[str] = None) -> Dict[str, Any]:
        run = self.get_run(rid, mode)
        vc = self._verified_count()
        elig = self._verified_eligible_count()
        phys_lim = (
            "zero verified physical recordings"
            if vc == 0
            else f"{vc} verified physical recording(s) on disk ({elig} steady driven passing quality gates; no independently labelled physical fault benchmark)"
        )
        report = {"report_schema": ENGINE_VERSION, "disclaimer": "Internal TORQVA engineering evaluation. Not an independently certified safety or accuracy document.", "run": run,
                  "not_run": NOT_RUN, "limitations": ["synthetic scenarios only", phys_lim]}
        if fmt == "pdf":
            from torqva.intelligence import pdf_report as PR
            secs = [("RUN", [f"id {run['id']}  mode {run['mode']}  status {run['status']}  seed {run['seed']}", f"scope: {run['scope_statement']}", f"environment: {run['environment']}", f"reproduce: {run['reproduce']}",
                             "definition digests: " + ", ".join(f"{k} {v}" for k, v in run["definitions"].items())])]
            for sid, res in run["results"].items():
                body = [f"status {res.get('status')}  runtime {res.get('runtime_s')} s  scope {res.get('scope')}"]
                skip = ("cases", "checks", "per_scenario", "definition_digest", "limitations", "runtime_s", "status", "scope", "confusion", "classes", "class_mapping")
                body += PR.flatten({k: v for k, v in res.items() if k not in skip}, depth=2)
                if sid == "acoustic_feature_comparison":
                    for c in res.get("cases", []):
                        body.append(
                            f"case {c.get('id')} ({c.get('scenario')}): truth_fault={c.get('truth_fault')} "
                            f"baseline={c.get('baseline_detected')} acoustic={c.get('acoustic_detected')} "
                            f"top_hypothesis={c.get('top_hypothesis')}"
                        )
                for c in res.get("checks", []):
                    body.append(f"{'PASS' if c['passed'] else 'FAIL'} {c['id']} {c['name']}: {c['detail']}")
                for l in res.get("limitations", []):
                    body.append(f"limitation: {l}")
                secs.append((sid.replace("_", " ").upper(), body))
            secs.append(("NOT EVALUATED", [f"{n['title']}: {n['reason']}" for n in NOT_RUN]))
            pdf = PR.render_pdf(f"TORQVA Performance Evaluation {run['id']}", "Internal TORQVA engineering evaluation. Not an independently certified safety or accuracy document.", secs)
            return {**PR.pdf_response(f"torqva-{run['id']}.pdf", pdf), "run_id": rid}
        if fmt == "csv":
            lines = ["suite,metric,detail,value"]
            for sid, res in run["results"].items():
                for case in (res.get("torqva_page2") or {}).get("cases", []):
                    lines.append(f"{sid},torqva_case,{case['id']}:{case['kind']},{case['outcome']}")
                for case in (res.get("fixed_threshold_baseline") or {}).get("cases", []):
                    lines.append(f"{sid},baseline_case,{case['id']}:{case['kind']},{case['outcome']}")
                for sig, v in (res.get("by_signal") or {}).items():
                    lines.append(f"{sid},mae,{sig},{v['mae']}")
                    lines.append(f"{sid},persistence_mae,{sig},{v['persistence_mae']}")
                    lines.append(f"{sid},coverage,{sig},{v['observed_interval_coverage']}")
                if sid == "acoustic_feature_comparison":
                    for case in res.get("cases", []):
                        lines.append(f"{sid},baseline_detected,{case['id']}:{case['scenario']},{case['baseline_detected']}")
                        lines.append(f"{sid},acoustic_detected,{case['id']}:{case['scenario']},{case['acoustic_detected']}")
                        lines.append(f"{sid},top_hypothesis,{case['id']}:{case['scenario']},{case.get('top_hypothesis')}")
            return {"format": "csv", "csv": "\n".join(lines), "run_id": rid}
        return {"format": "json", "report": report, "run_id": rid}


def _diff(a: Optional[float], b: Optional[float]) -> Optional[float]:
    return None if a is None or b is None else a - b
