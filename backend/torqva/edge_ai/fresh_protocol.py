"""FROZEN protocol of the fresh independent synthetic evaluation (`test_fresh`).

Written and hashed BEFORE any model or baseline was scored on this data (see artifacts/fresh_eval_protocol.json). Nothing in the model, the thresholds, the baselines or the
operating rule may be changed in response to what this set shows; a change to anything below changes `protocol_hash()` and the tests fail.

What is new relative to test_main / test_shift: new seeds, severities that were never used (0.35, 0.60, 0.85), faults during speed ramps, a gradual-degradation
scenario, and a larger nuisance share. Everything is SYNTHETIC from the same generator as training, so in-distribution optimism still applies; the shifted scenario
(unseen microphone gain, noise floor and resonances) is the honest stress on that.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List

FAULTS = ("imbalance", "misalignment", "bearing", "looseness", "electrical")
NUISANCE = ("ambient_noise", "clipping", "mic_dropout")
SEED_BASE = 60000

PROTOCOL: Dict[str, Any] = {
    "id": "fresh-2026-12-01",
    "split": "test_fresh",
    "origin": "synthetic",
    "seed_base": SEED_BASE,
    "windows_per_session": 50,
    "scenarios": [
        {"name": "healthy_steady", "sessions": 120, "kind": "healthy", "rpm_mode": "steady"},
        {"name": "healthy_speed_ramps", "sessions": 30, "kind": "healthy", "rpm_mode": "ramp"},
        {"name": "faults_unseen_severities", "kinds": list(FAULTS), "severities": [0.35, 0.6, 0.85], "sessions_per_cell": 10, "rpm_mode": "steady"},
        {"name": "faults_during_speed_ramps", "kinds": list(FAULTS), "severities": [0.6], "sessions_per_cell": 6, "rpm_mode": "ramp"},
        {"name": "shifted_conditions", "healthy_sessions": 40, "kinds": list(FAULTS), "severities": [0.6], "sessions_per_cell": 6, "shift": True},
        {"name": "nuisance", "kinds": list(NUISANCE), "sessions_per_kind": 15},
        {"name": "fault_onset", "kinds": list(FAULTS), "severity": 0.6, "sessions_per_kind": 10, "windows": 80, "onset_window": 30},
        {"name": "gradual_degradation", "kinds": list(FAULTS), "final_severity": 1.0, "sessions_per_kind": 6, "windows": 80, "onset_window": 20},
    ],
    "models_under_test": {"neural": "ea-0.1.0 exactly as registered (INT8 and the FP32 ONNX), no retraining, thresholds from the healthy validation split of the original pipeline"},
    "baselines": ["fixed_threshold", "regime_level_crest", "statistical_acoustic", "vibration_statistical", "context_electrical_thermal", "fusion_acoustic_vibration", "fusion_multisensor"],
    "baseline_fitting": "refitted on the original healthy training split with the same code and the same inputs as the original evaluation; nothing is fitted or calibrated on test_fresh",
    "operating_rule": "alarm threshold = 99.5th percentile of each method's own scores on the original healthy validation split, per speed regime; never derived from test_fresh",
    "metrics": ["auroc", "average_precision", "precision", "recall", "f1", "specificity", "false_positive_rate", "false_negative_rate", "confusion"],
    "breakdowns": ["by_fault", "by_severity", "scenario"],
    "session_metrics": ["healthy_session_false_alarms", "nuisance_session_alarms", "onset_detection_rate_and_delay_windows", "gradual_detection_severity_at_alarm"],
    "persistence": {"enter_windows": 4, "exit_windows": 6, "exit_level": 0.85},
    "reporting_rules": [
        "every method is reported, including ones that beat the neural model",
        "no result is dropped, re-run with different settings or re-labelled after it was seen",
        "the neural model is not required to outperform any baseline; if it does not, that is reported as is",
        "the result is compared with the earlier test_main/test_shift numbers and any drop is reported",
        "sample counts and the synthetic origin accompany every number",
    ],
    "disclosure": "test_main was inspected once during early exploration (see the model metadata integrity_notes). test_fresh and this protocol did not exist then and were not looked at before being frozen.",
}


def canonical() -> str:
    return json.dumps(PROTOCOL, sort_keys=True, separators=(",", ":"))


def protocol_hash() -> str:
    return hashlib.sha256(canonical().encode()).hexdigest()


def _iter():
    """(scenario name, session spec) in the frozen order; seeds are assigned sequentially from SEED_BASE."""
    nxt = [SEED_BASE]

    def mk(name, **kw):
        d = (name, dict(seed=nxt[0], **kw))
        nxt[0] += 1
        return d
    for sc in PROTOCOL["scenarios"]:
        n = sc["name"]
        if n == "healthy_steady" or n == "healthy_speed_ramps":
            for _ in range(sc["sessions"]):
                yield mk(n, kind="healthy", severity=0.0, rpm_mode=sc["rpm_mode"], shift=False)
        elif n in ("faults_unseen_severities", "faults_during_speed_ramps"):
            for k in sc["kinds"]:
                for s in sc["severities"]:
                    for _ in range(sc["sessions_per_cell"]):
                        yield mk(n, kind=k, severity=s, rpm_mode=sc["rpm_mode"], shift=False)
        elif n == "shifted_conditions":
            for _ in range(sc["healthy_sessions"]):
                yield mk("shifted_healthy", kind="healthy", severity=0.0, rpm_mode="steady", shift=True)
            for k in sc["kinds"]:
                for s in sc["severities"]:
                    for _ in range(sc["sessions_per_cell"]):
                        yield mk("shifted_faults", kind=k, severity=s, rpm_mode="steady", shift=True)
        elif n == "nuisance":
            for k in sc["kinds"]:
                for _ in range(sc["sessions_per_kind"]):
                    yield mk(n, kind=k, severity=0.0, rpm_mode="steady", shift=False)
        elif n == "fault_onset":
            for k in sc["kinds"]:
                for _ in range(sc["sessions_per_kind"]):
                    yield mk(n, kind=k, severity=sc["severity"], rpm_mode="steady", shift=False, onset=sc["onset_window"], n_windows=sc["windows"])
        elif n == "gradual_degradation":
            for k in sc["kinds"]:
                for _ in range(sc["sessions_per_kind"]):
                    yield mk(n, kind=k, severity=sc["final_severity"], rpm_mode="steady", shift=False, onset=sc["onset_window"], n_windows=sc["windows"], ramp=True)


def specs() -> List[dict]:
    """The session specifications of `test_fresh`, in a fixed order with seeds assigned sequentially from SEED_BASE."""
    return [spec for _, spec in _iter()]


def scenario_labels() -> List[str]:
    """Scenario name of every session in specs() order (the shifted scenario is split into shifted_healthy / shifted_faults)."""
    return [name for name, _ in _iter()]
