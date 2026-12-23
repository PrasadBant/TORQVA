"""The telemetry schema of the analytical tables: one definition per signal, and the mapping from any known source header to it.

A source is never reinterpreted silently: a column is recognised by its base name, its unit comes from the header (or from the source's manifest), a known unit is converted
and an unknown unit stops the source before anything is processed. Columns that are not part of this schema stay available in the raw table and are listed as unmapped.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

SCHEMA_VERSION = "torqva.telemetry/1"

MEASURED, COMMANDED, DERIVED, ESTIMATED = "measured", "commanded", "derived", "estimated"


class SchemaError(ValueError):
    """The source cannot be read with this schema. Raised before processing."""


@dataclass(frozen=True)
class Signal:
    name: str
    unit: str
    kind: str                                   # how the value came about at the source; a simulated source is marked by `mode`, not here
    sensor: str
    names: Tuple[str, ...]                      # base names used by the known sources
    valid: Tuple[str, ...] = ()                 # columns that carry the source's own validity flag
    low: Optional[float] = None                 # what the sensor can report at all. An abnormal but possible value is never outside these limits
    high: Optional[float] = None
    noisy: bool = False                         # a live sensor of this kind never repeats one value for long: a repeated value is a frozen measurement


SIGNALS: Tuple[Signal, ...] = (
    Signal("rpm", "rpm", MEASURED, "hall", ("rpm",), ("rpm_valid",), 0.0, 60000.0),
    Signal("setpoint_rpm", "rpm", COMMANDED, "host", ("setpoint",), ("setpoint_valid",)),
    Signal("duty_pct", "%", COMMANDED, "firmware", ("duty",), ("duty_valid",), -100.0, 100.0),
    Signal("voltage_v", "V", MEASURED, "ina219", ("voltage",), ("voltage_valid",), -0.5, 32.0),
    Signal("current_a", "A", MEASURED, "ina219", ("current",), ("current_valid",), -100.0, 100.0),
    Signal("power_w", "W", DERIVED, "ina219", ("power",), ("power_valid",), -3200.0, 3200.0),
    Signal("housing_c", "degC", MEASURED, "ds18b20", ("housing_temp", "housing"), ("housing_temp_valid",), -55.0, 125.0),
    Signal("ambient_c", "degC", MEASURED, "ds18b20", ("ambient_temp", "ambient"), ("ambient_temp_valid",), -55.0, 125.0),
    Signal("vib_rms_g", "g", DERIVED, "adxl345", ("vib_rms",), ("vib_rms_valid",), 0.0, 28.0, True),
    Signal("vib_peak_g", "g", DERIVED, "adxl345", ("vib_peak",), (), 0.0, 28.0),
    Signal("vib_crest", "ratio", DERIVED, "adxl345", ("vib_crest",), (), 0.0),
    Signal("vib_dom_hz", "Hz", DERIVED, "adxl345", ("vib_dom_freq",), (), 0.0),
    Signal("vib_1x_g", "g", DERIVED, "adxl345", ("vib_o1", "v1x"), (), 0.0, 28.0),
    Signal("vib_2x_g", "g", DERIVED, "adxl345", ("vib_o2", "v2x"), (), 0.0, 28.0),
    Signal("vib_3x_g", "g", DERIVED, "adxl345", ("vib_o3", "v3x"), (), 0.0, 28.0),
    Signal("vib_hf_g", "g", DERIVED, "adxl345", ("vhf",), (), 0.0, 28.0),
    Signal("accel_x_g", "g", MEASURED, "adxl345", ("accel_x",), ("accel_valid",), -16.1, 16.1),
    Signal("accel_y_g", "g", MEASURED, "adxl345", ("accel_y",), ("accel_valid",), -16.1, 16.1),
    Signal("accel_z_g", "g", MEASURED, "adxl345", ("accel_z",), ("accel_valid",), -16.1, 16.1),
    Signal("accel_mag_g", "g", DERIVED, "adxl345", ("accel_mag",), ("accel_valid",), 0.0, 28.0, True),
    Signal("accel_dyn_g", "g", DERIVED, "adxl345", ("dyn_accel",), (), 0.0, 28.0),
    Signal("sound_dbfs", "dBFS", DERIVED, "inmp441", ("sound_dbfs",), ("sound_valid",), -200.0, 6.0, True),
    Signal("sound_rms", "ratio", DERIVED, "inmp441", ("sound_rms",), ("sound_valid",), 0.0),
    Signal("sound_peak", "ratio", DERIVED, "inmp441", ("sound_peak",), ("sound_valid",), 0.0),
    Signal("sound_crest", "ratio", DERIVED, "inmp441", ("sound_crest",), ("sound_valid",), 0.0),
    Signal("sound_dom_hz", "Hz", DERIVED, "inmp441", ("sound_dom_freq",), ("sound_valid",), 0.0),
    Signal("sound_centroid_hz", "Hz", DERIVED, "inmp441", ("sound_centroid",), ("sound_valid",), 0.0),
    Signal("sound_low_pct", "%", DERIVED, "inmp441", ("sound_band_low",), ("sound_valid",), 0.0, 100.5),
    Signal("sound_mid_pct", "%", DERIVED, "inmp441", ("sound_band_mid",), ("sound_valid",), 0.0, 100.5),
    Signal("sound_high_pct", "%", DERIVED, "inmp441", ("sound_band_high",), ("sound_valid",), 0.0, 100.5),
    Signal("anomaly_score", "score", ESTIMATED, "host", ("score",)),
)
BY_NAME: Dict[str, Signal] = {s.name: s for s in SIGNALS}
CORE = ("rpm", "current_a", "voltage_v", "housing_c", "vib_rms_g")        # completeness is judged on what every rig and every engine version reports
_BASE: Dict[str, Signal] = {n: s for s in SIGNALS for n in s.names}
_KNOWN_EXTRA = {"time_s", "t", "experiment_id", "score_status", "comm_interruptions", "vib_fs", "sound_clipping", "sound_quality", "driven", "valid"}
_ROW_VALID = "valid"                            # synthetic datasets flag a whole window

# (unit in the source, unit in the schema) -> factor, offset
_CONVERT: Dict[Tuple[str, str], Tuple[float, float]] = {
    ("ma", "A"): (1e-3, 0.0), ("mv", "V"): (1e-3, 0.0), ("mw", "W"): (1e-3, 0.0), ("kw", "W"): (1e3, 0.0), ("k", "degC"): (1.0, -273.15), ("f", "degC"): (5.0 / 9.0, -160.0 / 9.0),
    ("rad/s", "rpm"): (9.549296585513721, 0.0), ("hz", "rpm"): (60.0, 0.0), ("mg", "g"): (1e-3, 0.0), ("m/s2", "g"): (1.0 / 9.80665, 0.0), ("khz", "Hz"): (1e3, 0.0),
    ("fraction", "%"): (100.0, 0.0),
}
_SAME = {"degC": {"c", "degc", "°c"}, "%": {"%", "percent", "pct"}, "dBFS": {"dbfs"}, "ratio": {"ratio", "1", ""}, "Hz": {"hz"}, "score": {"score", ""}}
_HEADER = re.compile(r"^\s*(?P<base>[^\[\]]+?)\s*(?:\[(?P<unit>[^\]]*)\])?\s*$")


def conversion(source_unit: Optional[str], unit: str, column: str) -> Tuple[float, float]:
    """Factor and offset into the schema's unit. A header without a unit means the unit this project has always written there."""
    if source_unit is None:
        return 1.0, 0.0
    u = source_unit.strip().split(" (")[0].strip().lower()
    if u == unit.lower() or u in _SAME.get(unit, ()):
        return 1.0, 0.0
    if (u, unit) in _CONVERT:
        return _CONVERT[(u, unit)]
    raise SchemaError(f"INCOMPATIBLE_UNIT: column {column!r} is in {source_unit!r}, which cannot be converted to {unit}")


@dataclass(frozen=True)
class Column:
    signal: Signal
    raw: str
    factor: float
    offset: float
    valid: Optional[str]


@dataclass(frozen=True)
class Mapping:
    """How one source header maps to the schema."""
    time: str
    experiment: Optional[str]
    row_valid: Optional[str]
    driven: Optional[str]
    columns: Tuple[Column, ...]
    unmapped: Tuple[str, ...]
    assumed_units: Tuple[str, ...]
    fingerprint: str = field(default="")

    @property
    def recorded(self) -> List[str]:
        return [c.signal.name for c in self.columns]

    @property
    def absent(self) -> List[str]:
        have = set(self.recorded)
        return [s.name for s in SIGNALS if s.name not in have]


def resolve(header: Sequence[str], units: Optional[Dict[str, Any]] = None) -> Mapping:
    """Map a header. Raises SchemaError for a header without a time column, with a repeated column, or with a unit that cannot be converted."""
    if len(set(header)) != len(header):
        raise SchemaError(f"DUPLICATE_COLUMN: {sorted({h for h in header if list(header).count(h) > 1})}")
    parsed: Dict[str, Tuple[str, Optional[str]]] = {}
    for h in header:
        m = _HEADER.match(h)
        if m is None:
            raise SchemaError(f"MALFORMED_HEADER: {h!r}")
        base = m.group("base").strip()
        if base in parsed:
            raise SchemaError(f"DUPLICATE_COLUMN: {base!r} appears as {parsed[base][0]!r} and {h!r}")
        parsed[base] = (h, m.group("unit"))
    time_col = next((parsed[n][0] for n in ("time_s", "t") if n in parsed), None)
    if time_col is None:
        raise SchemaError("MISSING_TIME_COLUMN: the source has neither 'time_s' nor 't'")
    cols: List[Column] = []
    unmapped: List[str] = []
    assumed: List[str] = []
    for base, (raw, unit) in parsed.items():
        s = _BASE.get(base)
        if s is None:
            if base not in _KNOWN_EXTRA and not base.endswith("_valid"):
                unmapped.append(raw)
            continue
        if any(c.signal is s for c in cols):
            raise SchemaError(f"DUPLICATE_COLUMN: two columns describe {s.name}")
        if unit is None:
            unit = (units or {}).get(base)
        if unit is None:
            assumed.append(s.name)
        factor, offset = conversion(unit, s.unit, raw)
        cols.append(Column(s, raw, factor, offset, next((parsed[v][0] for v in s.valid if v in parsed), None)))
    if not cols:
        raise SchemaError("NO_SIGNALS: no column of the source is a known signal")
    cols.sort(key=lambda c: SIGNALS.index(c.signal))
    exp = parsed["experiment_id"][0] if "experiment_id" in parsed else None
    rv = parsed[_ROW_VALID][0] if _ROW_VALID in parsed else None
    drv = parsed["driven"][0] if "driven" in parsed else None
    ident = json.dumps([SCHEMA_VERSION, time_col, exp, rv, drv, [(c.signal.name, c.raw, c.factor, c.offset, c.valid) for c in cols]])
    return Mapping(time_col, exp, rv, drv, tuple(cols), tuple(unmapped), tuple(assumed), hashlib.sha256(ident.encode()).hexdigest()[:16])


def annotate(arrow_schema: Any) -> Any:
    """The same Arrow schema with unit, kind and sensor on every signal column, so a Parquet file explains itself without this program."""
    import pyarrow as pa
    return pa.schema([f.with_metadata({"unit": s.unit, "kind": s.kind, "sensor": s.sensor}) if (s := BY_NAME.get(f.name)) else f for f in arrow_schema], metadata={"torqva_schema": SCHEMA_VERSION})


def describe() -> List[Dict[str, Any]]:
    return [{"name": s.name, "unit": s.unit, "kind": s.kind, "sensor": s.sensor, "low": s.low, "high": s.high, "source_names": list(s.names)} for s in SIGNALS]
