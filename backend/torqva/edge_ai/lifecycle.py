"""Future physical neural-learning workflow: qualification, readiness, champion-challenger, ledger/rollback and acoustic drift.

    record real motor data -> qualify -> prepare features -> train candidate -> validate independently -> compare with the champion -> quantise
    -> generate the embedded artifact -> build compatible firmware -> deploy through the EXISTING authorised OTA workflow -> evaluate physically -> roll back

This module implements the decision logic and the audit trail for those steps. It deliberately has NO deploy, activate or flash function:
a candidate is only ever recommended, and moving a model to a device remains an explicit human action in the existing Firmware Manager.
It never reads or writes a motor command, and none of its checks depends on the motor being operated.
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np

from . import schema as S
from torqva.intelligence.snapshots import dict_rows, keep_original, write_json_atomic
from torqva import storage_paths

CATEGORIES = ("verified_healthy", "confirmed_fault", "unverified_physical", "simulation", "synthetic", "rejected")
READINESS_RULES = {"min_verified_healthy_sessions": 20, "min_verified_healthy_windows": 3000, "min_distinct_speed_regimes": 3,
                   "needs_independent_test_sessions": 6}


def qualify_session(meta: Dict[str, Any], evidence: Optional[Dict[str, Any]] = None) -> str:
    """Category of a session for neural training/evaluation. Synthetic and simulated origins can never become physical categories."""
    origin = str(meta.get("origin", "")).lower()
    ctx = meta.get("context") if isinstance(meta.get("context"), dict) else {}          # a capture manifest records how it was made under "context"
    if origin in ("synthetic",) or meta.get("synthetic") is True or ctx.get("synthetic") is True or ctx.get("fixture") is True:
        return "synthetic"
    if origin in ("simulation", "simulator") or meta.get("simulated") is True or ctx.get("simulated") is True:
        return "simulation"
    if origin != "physical_capture":
        return "rejected"
    ev = evidence or {}
    if not meta.get("sha256") or not meta.get("operator"):
        return "rejected"
    if ev.get("condition") == "healthy" and ev.get("operator_confirmed") and ev.get("sensors_ok") and ev.get("driven_at_speed"):
        return "verified_healthy"
    if ev.get("condition") == "fault" and ev.get("operator_confirmed") and ev.get("independent_confirmation"):
        return "confirmed_fault"
    return "unverified_physical"


def readiness(sessions: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Can a motor-specific candidate be trained yet? `sessions` carry `category`, `windows` and `rpm_mean`."""
    healthy = [s for s in sessions if s.get("category") == "verified_healthy"]
    windows = sum(int(s.get("windows", 0)) for s in healthy)
    regimes = {S.speed_bin(float(s["rpm_mean"])) for s in healthy if s.get("rpm_mean") and s["rpm_mean"] >= S.MIN_RUNNING_RPM}
    missing = []
    if len(healthy) < READINESS_RULES["min_verified_healthy_sessions"]:
        missing.append(f"{READINESS_RULES['min_verified_healthy_sessions'] - len(healthy)} more verified healthy sessions")
    if windows < READINESS_RULES["min_verified_healthy_windows"]:
        missing.append(f"{READINESS_RULES['min_verified_healthy_windows'] - windows} more verified healthy windows")
    if len(regimes) < READINESS_RULES["min_distinct_speed_regimes"]:
        missing.append(f"healthy data in {READINESS_RULES['min_distinct_speed_regimes'] - len(regimes)} more speed regimes")
    return {"ready": not missing, "missing": missing, "have": {"verified_healthy_sessions": len(healthy), "windows": windows, "speed_regimes": len(regimes)},
            "rules": READINESS_RULES, "independent_of_motor_operation": True,
            "note": "A candidate must be validated on sessions never used for training or threshold calibration."}


def compare_champion_challenger(champion: Dict[str, Any], challenger: Dict[str, Any], margin: float = 0.02) -> Dict[str, Any]:
    """Both arguments are `methods[...]['overall']`-style dicts on the SAME frozen evaluation split. Returns a recommendation, never an action."""
    reasons, ok = [], True
    if challenger["auroc"] < champion["auroc"] + margin:
        ok = False
        reasons.append(f"AUROC {challenger['auroc']:.3f} does not beat the champion {champion['auroc']:.3f} by the required margin {margin:.2f}")
    if challenger["false_positive_rate"] > champion["false_positive_rate"] * 1.25 + 0.002:
        ok = False
        reasons.append("false-positive rate is materially worse than the champion's")
    if challenger["recall"] < champion["recall"] - 0.02:
        ok = False
        reasons.append("recall is lower than the champion's")
    return {"recommend_promotion": ok, "reasons": reasons or ["better AUROC without a worse false-alarm rate or recall"], "auto_deploy": False,
            "next_step": "a human reviews the evidence and, if satisfied, deploys through the authorised Firmware Manager OTA flow"}


class ModelLedger:
    """Append-only audit trail of candidates, validations and decisions. Rollback target = the last version recorded as `deployed` before the current one."""

    def __init__(self, path: Optional[Path] = None):
        self.path = Path(path) if path else storage_paths.store_or_scratch("edge_ai/ledger.json")

    _mu = threading.Lock()                                   # shared by every instance: several places open the same ledger file

    def _read(self) -> List[Dict[str, Any]]:
        if not self.path.exists():
            return []
        try:
            rows = json.loads(self.path.read_text(encoding="utf-8"))
        except ValueError:
            return []                                        # damaged: append() keeps the original before it writes
        return dict_rows(rows)

    def append(self, kind: str, version: str, by: str, detail: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        if kind not in ("candidate", "validated", "compared", "approved", "deployed", "rolled_back", "rejected"):
            raise ValueError(f"unknown ledger event {kind!r}")
        if kind in ("approved", "deployed", "rolled_back") and not by:
            raise ValueError("this event needs a named human")
        ev = {"at": time.time(), "kind": kind, "version": version, "by": by, "detail": detail or {}}
        with self._mu:
            rows = self._read()
            if not rows and self.path.exists() and self.path.read_text(encoding="utf-8").strip() not in ("", "[]") and keep_original(self.path) is None:
                raise OSError(f"the damaged ledger {self.path.name} could not be set aside; the event was not recorded")
            rows.append(ev)
            if not write_json_atomic(self.path, rows, prefix="ledger.", indent=1):
                raise OSError(f"the ledger {self.path.name} could not be written; the event was not recorded")
        return ev

    def events(self) -> List[Dict[str, Any]]:
        return self._read()

    def rollback_target(self) -> Optional[str]:
        deployed = [e["version"] for e in self._read() if e["kind"] == "deployed"]
        rolled = [e["version"] for e in self._read() if e["kind"] == "rolled_back"]
        live = [v for v in deployed if v not in rolled]
        return live[-2] if len(live) >= 2 else None

    def summary(self) -> Dict[str, Any]:
        events = self._read()
        versions: Dict[str, List[str]] = {}
        for e in events:
            versions.setdefault(str(e.get("version")), []).append(str(e.get("kind")))
        return {
            "event_count": len(events),
            "versions": versions,
            "rollback_target": self.rollback_target(),
            "auto_deploy": False,
        }


def save_session_evidence(session_dir: Path, evidence: Dict[str, Any]) -> str:
    """Persist operator evidence alongside a capture manifest and return its resulting qualification category.

    Synthetic and simulated captures remain categorised as such regardless of evidence.
    """
    d = Path(session_dir)
    manifest_path = d / "manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(f"missing manifest.json in {d}")
    meta = json.loads(manifest_path.read_text(encoding="utf-8"))
    cat = qualify_session(meta, evidence)
    (d / "evidence.json").write_text(json.dumps(dict(evidence), indent=1), encoding="utf-8")
    return cat


def acoustic_drift(healthy_mean: List[float], healthy_std: List[float], recent_band_db: np.ndarray, z_limit: float = 3.0, min_windows: int = 30) -> Dict[str, Any]:
    """Compare recent per-band levels (N, 14) with the healthy signature of the same speed regime. Drift is a prompt to investigate or recalibrate,
    never a fault."""
    r = np.asarray(recent_band_db, dtype=float)
    if r.ndim != 2 or len(r) < min_windows:
        return {"available": False, "reason": f"needs at least {min_windows} windows from one speed regime"}
    mean, std = np.asarray(healthy_mean), np.maximum(np.asarray(healthy_std), 0.5)
    z = (r.mean(axis=0) - mean) / (std / np.sqrt(len(r)) + std * 0.25)       # a standard error plus a floor, so tiny shifts in a large sample are not "drift"
    return {"available": True, "windows": int(len(r)), "band_z": [round(float(v), 2) for v in z], "max_abs_z": round(float(np.abs(z).max()), 2),
            "drifted": bool(np.abs(z).max() > z_limit), "meaning": "the average sound differs from the healthy reference; it can be a new microphone position, a changed environment or a real change"}
