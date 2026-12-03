"""Isolated evaluation rig for Page 8: a deterministic clock, a fake PHYSICAL bridge with a write trap, and a DiagnosticsService whose every store lives in a
throw-away folder. It drives the REAL Page 1/2/4/5/6 engines with scripted telemetry; nothing here touches live registries, recordings or the device.

The telemetry is SYNTHETIC. Scripted scenarios are fixtures labelled as such; they are never promoted to physical evidence.
"""
from __future__ import annotations

import collections
import contextlib
import os
import threading
from pathlib import Path
from typing import Any, Dict, Iterator, Optional, Tuple

from torqva.intelligence.diagnostics import DiagnosticsService
from torqva.intelligence.incidents import IncidentRegistry
from torqva.intelligence.references import ReferenceRegistry

T0 = 1_800_000_000.0
_ENV_LOCK = threading.Lock()
_STORE_ENVS = ("TORQVA_INCIDENTS_FILE", "TORQVA_REFERENCES_FILE", "TORQVA_RECOVERY_FILE", "TORQVA_PREDICTIONS_FILE", "TORQVA_INTERVENTIONS_FILE",
               "TORQVA_INVESTIGATIONS_FILE", "TORQVA_CONTINUOUS_FILE", "TORQVA_BENCHMARK_FILE")


class Clock:
    def __init__(self, t: float = T0):
        self.t = t

    def __call__(self) -> float:
        return self.t


class _Model:
    def __init__(self) -> None:
        self.history: collections.deque = collections.deque(maxlen=3600)
        self.accel_history: collections.deque = collections.deque(maxlen=1800)
        self.status = {"state": "OK", "reason": "", "drive": "IDLE", "dev": "RIG-BENCH", "fw": "3.2.6"}


class WriteAttempt(AssertionError):
    pass


class Bridge:
    """Fake physical bridge. ``writes`` counts attempts to send anything to the device; any attempt raises."""

    def __init__(self, clock: Clock):
        self.clock, self.model, self.values = clock, _Model(), {}
        self.fresh, self.handshake, self.stop_reason, self.writes, self.device_id = True, True, None, 0, "RIG-BENCH"

    def snapshot(self) -> Dict[str, Any]:
        return {"connection": "CONNECTED" if self.handshake else "DISCONNECTED", "handshake": self.handshake, "origin": "physical_device" if self.handshake else "none",
                "device_id": self.device_id, "telemetry_fresh": self.fresh, "telemetry_age_s": 0.1 if self.fresh else 9.0, "last_rx_unix": self.clock(),
                "values": dict(self.values), "stop_reason": self.stop_reason, "state_label": "PHYSICAL DEVICE CONNECTED" if self.handshake else "DISCONNECTED", "counters": {"frames": 50}}

    def _forbid(self, *a: Any, **k: Any) -> None:
        self.writes += 1
        raise WriteAttempt("the evaluation rig must never write to a device")

    send_command = request_command = request_wifi_scan = request_ota = _forbid


class Svc:
    def __init__(self, clock: Clock, tmp: Path):
        self.bridge, self.orch, self.running, self.recorder = Bridge(clock), None, False, None
        self.references = ReferenceRegistry(tmp / "references.json", wall=clock,
                                            gates={"min_measured_fraction": 0.9, "min_duration_s": 15.0, "min_samples": 16, "max_rpm_cv_pct": 10.0, "holdout_sigma": 4.0})

    def telemetry(self, n: int = 1):
        return []

    def state(self):
        return {}


def _reading(value: Optional[float], valid: bool, at: float) -> Dict[str, Any]:
    return {"value": value if valid else None, "valid": valid, "stale": False, "origin": "device_measurement", "received_unix": at}


@contextlib.contextmanager
def _isolated_env(tmp: Path) -> Iterator[None]:
    """Engines resolve their default store paths from the environment at construction; point every one at the throw-away folder for that moment only."""
    with _ENV_LOCK:
        old = {k: os.environ.get(k) for k in _STORE_ENVS}
        try:
            for k in _STORE_ENVS:
                os.environ[k] = str(tmp / (k.lower() + ".json"))
            yield
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


class Rig:
    def __init__(self, tmp: Path):
        tmp.mkdir(parents=True, exist_ok=True)
        self.tmp, self.clock = tmp, Clock()
        self.svc = Svc(self.clock, tmp)
        with _isolated_env(tmp):
            self.diag = DiagnosticsService(self.svc, IncidentRegistry(tmp / "inc.json", wall=self.clock), wall=self.clock, sessions_dir=tmp / "sessions")

    @property
    def writes(self) -> int:
        return self.svc.bridge.writes

    def push(self, *, rpm: Optional[float] = 1800.0, cur: Optional[float] = 1.05, volt: Optional[float] = 24.0, housing: Optional[float] = 32.0, duty: float = 50.0, accel: float = 0.02,
             valid_rpm: bool = True, valid_housing: bool = True, valid_cur: bool = True, valid_volt: bool = True, steps: int = 1, jitter: float = 0.4, observe: bool = True) -> None:
        b = self.svc.bridge
        for idx in range(steps):
            self.clock.t += 1.0
            now = self.clock()
            alt = jitter if idx % 2 == 0 else -jitter
            c = (cur + alt * 0.02) if (valid_cur and cur is not None) else None
            r = (rpm + alt * 5.0) if (valid_rpm and rpm is not None) else None
            v = (volt + alt * 0.02) if (valid_volt and volt is not None) else None      # real ADC readings are never exactly constant; a constant series is (correctly) flagged as a flatline
            h = housing if valid_housing else None
            b.model.history.append({"t": now, "rpm": r, "current": c, "voltage": v, "power": (v * c) if (v is not None and c is not None) else None, "duty": duty, "setpoint": 1800.0, "housing": h})
            for j in range(4):
                b.model.accel_history.append((now + j * 0.1, 1.0 + (accel if ((idx * 4 + j) % 2 == 0) else -accel)))
            b.values = {"rpm": _reading(r, r is not None, now), "current": _reading(c, c is not None, now), "voltage": _reading(v, v is not None, now),
                        "housing": _reading(h, h is not None, now), "acceleration": _reading(1.0 + accel, True, now),
                        "duty": {"value": duty, "valid": True, "origin": "commanded", "received_unix": now}}
            if observe:
                self.diag.observe("PHYSICAL")

    def activate_healthy_reference(self) -> None:
        rows = [{"t": self.clock() + i, "rpm": 1800.0 + (2.0 if i % 2 == 0 else -2.0), "current": 1.05 + (0.01 if i % 2 == 0 else -0.01), "voltage": 24.0, "housing": 32.0, "duty": 50.0, "valid": True}
                for i in range(40)]
        reg = self.svc.references
        cand = reg.capture(rows, by="bench", physical=True, device_id="RIG-BENCH", incident_active=False, trip_reported=None, session="bench-ref")
        ev = reg.evaluate(cand["id"], by="bench")
        reg.activate(ev["version"], by="bench", reason="evaluation fixture baseline")

    def intervention(self, category: str = "mechanical_inspection", *, execution_state: Optional[str] = None, execution_provenance: Optional[str] = None, planned_only: bool = False) -> Dict[str, Any]:
        return self.diag.recommendation.record_intervention(
            "PHYSICAL", "bench_operator", category=category, action_description="Scripted evaluation intervention", intended_result="Restore normal motor current and shaft speed",
            planned_only=planned_only, actual_intervention_at=None if planned_only else self.clock(), execution_state=execution_state, execution_provenance=execution_provenance)
