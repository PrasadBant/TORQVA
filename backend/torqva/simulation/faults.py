"""Fault schedule for the bench_12v physics engine (SIMULATED).

A `FaultSpec` is a deterministic function of virtual time (no RNG): onset, linear ramp, optional duration and an optional on/off pattern.
Several specs may be active at once. Every fault model is a simplified, physically motivated model; none is an experimentally validated
fault signature (see docs/architecture/SIMULATION_ENGINE.md section 4).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from torqva.models.schemas import Hypothesis

SENSOR_NAMES = ("hall", "ina219", "adxl345", "ds18b20", "inmp441")

FAULT_KINDS: Dict[str, Dict[str, Any]] = {
    "rotor_imbalance": {"layer": "plant", "hypothesis": Hypothesis.IMBALANCE, "model": "simplified",
                        "description": "Unbalance mass x eccentricity: 1x centrifugal force m e w^2 on the housing."},
    "mechanical_looseness": {"layer": "plant", "hypothesis": Hypothesis.LOOSENESS, "model": "simplified",
                             "description": "1x-3x and half-order harmonics, once-per-revolution impacts, raised crest factor."},
    "bearing_degradation": {"layer": "plant", "hypothesis": None, "model": "simplified",
                            "description": "Raised viscous and Coulomb friction, bearing defect impulses at BPFO/BPFI, broadband noise."},
    "excess_friction": {"layer": "plant", "hypothesis": Hypothesis.OVERLOAD, "model": "simplified",
                        "description": "Raised Coulomb and viscous friction."},
    "mechanical_overload": {"layer": "plant", "hypothesis": Hypothesis.OVERLOAD, "model": "simplified",
                            "description": "Added load torque on the shaft."},
    "shaft_misalignment": {"layer": "plant", "hypothesis": None, "model": "simplified",
                           "description": "2x vibration (radial and axial) and added friction."},
    "thermal_degradation": {"layer": "plant", "hypothesis": None, "model": "simplified",
                            "description": "Armature resistance rises with winding temperature beyond copper's coefficient."},
    "cooling_degradation": {"layer": "plant", "hypothesis": Hypothesis.COOLING_FAILURE, "model": "simplified",
                            "description": "Thermal resistance to ambient rises."},
    "supply_fluctuation": {"layer": "plant", "hypothesis": Hypothesis.SUPPLY_VOLTAGE, "model": "simplified",
                           "description": "Supply sag and ripple on the open-circuit bus voltage."},
    "sensor_drift": {"layer": "sensor", "hypothesis": Hypothesis.SENSOR_FAULT, "model": "simplified",
                     "description": "Additive drift on one sensor (params: drift_per_s)."},
    "sensor_frozen": {"layer": "sensor", "hypothesis": Hypothesis.SENSOR_FAULT, "model": "simplified",
                      "description": "The sensor repeats its last value."},
    "sensor_dropout": {"layer": "sensor", "hypothesis": Hypothesis.SENSOR_FAULT, "model": "simplified",
                       "description": "The sensor returns no valid reading."},
    "telemetry_corruption": {"layer": "link", "hypothesis": None, "model": "simplified",
                             "description": "Corrupted fields in delivered telemetry (rejected as invalid)."},
    "comm_latency": {"layer": "link", "hypothesis": None, "model": "simplified",
                     "description": "Telemetry delivered late (params: latency_s)."},
    "packet_loss": {"layer": "link", "hypothesis": None, "model": "simplified",
                    "description": "Telemetry windows and acks lost (params: loss_rate)."},
    "device_disconnect": {"layer": "link", "hypothesis": None, "model": "simplified",
                          "description": "No telemetry and no acks."},
}

# Hypothesis -> the FaultSpec kind MotorSim.inject() adds in bench_12v mode.
HYPOTHESIS_TO_KIND: Dict[Hypothesis, str] = {
    Hypothesis.IMBALANCE: "rotor_imbalance",
    Hypothesis.LOOSENESS: "mechanical_looseness",
    Hypothesis.OVERLOAD: "mechanical_overload",
    Hypothesis.COOLING_FAILURE: "cooling_degradation",
    Hypothesis.SUPPLY_VOLTAGE: "supply_fluctuation",
    Hypothesis.SENSOR_FAULT: "sensor_frozen",
}


@dataclass
class FaultSpec:
    kind: str
    severity: float
    start_s: float = 0.0
    duration_s: Optional[float] = None
    ramp_s: float = 0.0
    intermittent_period_s: Optional[float] = None
    intermittent_duty: float = 0.5
    sensor: Optional[str] = None
    params: Dict[str, float] = field(default_factory=dict)
    clears_below_rpm: Optional[float] = None
    id: str = ""

    def level(self, t: float) -> float:
        """Effective severity at virtual time `t` (0 when inactive). Deterministic: depends on `t` only."""
        el = t - self.start_s
        if el < 0.0:
            return 0.0
        if self.duration_s is not None and el >= self.duration_s:
            return 0.0
        lvl = self.severity
        if self.ramp_s > 0.0 and el < self.ramp_s:
            lvl *= el / self.ramp_s
        per = self.intermittent_period_s
        if per is not None and per > 0.0:
            if (el % per) >= self.intermittent_duty * per:
                return 0.0
        return lvl

    def validate(self) -> None:
        if self.kind not in FAULT_KINDS:
            raise ValueError(f"unknown fault kind {self.kind!r}")
        if not (0.0 < float(self.severity) <= 1.0):
            raise ValueError("severity must be in (0, 1]")
        if FAULT_KINDS[self.kind]["layer"] == "sensor" and self.sensor not in SENSOR_NAMES:
            raise ValueError(f"sensor fault needs sensor in {SENSOR_NAMES}")

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class FaultSchedule:
    def __init__(self) -> None:
        self._specs: Dict[str, FaultSpec] = {}
        self._n = 0

    def add(self, spec: FaultSpec) -> str:
        spec.validate()
        if not spec.id or spec.id in self._specs:
            self._n += 1
            spec.id = f"F{self._n}"
        self._specs[spec.id] = spec
        return spec.id

    def remove(self, fid: str) -> bool:
        return self._specs.pop(fid, None) is not None

    def clear(self) -> None:
        self._specs.clear()

    def get(self, fid: str) -> Optional[FaultSpec]:
        return self._specs.get(fid)

    @property
    def specs(self) -> List[FaultSpec]:
        return list(self._specs.values())

    def __len__(self) -> int:
        return len(self._specs)

    def active(self, t: float) -> List[Tuple[FaultSpec, float]]:
        out = []
        for s in self._specs.values():
            lv = s.level(t)
            if lv > 0.0:
                out.append((s, lv))
        return out

    def to_list(self) -> List[Dict[str, Any]]:
        return [s.to_dict() for s in self._specs.values()]

    @classmethod
    def from_list(cls, items: List[Dict[str, Any]]) -> "FaultSchedule":
        fs = cls()
        for d in items or []:
            d = dict(d)
            d["params"] = dict(d.get("params") or {})
            fs.add(FaultSpec(**d))
        return fs
