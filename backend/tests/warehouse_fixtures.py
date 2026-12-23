"""Recordings and warehouses for the data platform tests. Everything lives below the test's own temporary directory."""
import csv
import hashlib
import json
from pathlib import Path

HEADER = ["time_s", "rpm[rpm]", "rpm_valid", "current[A]", "current_valid", "voltage[V]", "voltage_valid", "power[W]", "power_valid", "housing_temp[C]", "housing_temp_valid", "duty[%]", "duty_valid",
          "vib_rms[g]", "vib_rms_valid", "setpoint[rpm]", "setpoint_valid"]
T0 = 1796000000.0


def row(t, rpm=1500.0, cur=0.5, vol=12.0, temp=25.0, duty=40.0, vib=0.02, sp=1500.0, power=None):
    f = lambda v: "" if v is None else repr(v)          # noqa: E731
    p = (cur * vol) if power is None and cur is not None and vol is not None else power
    out = [f(t)]
    for v in (rpm, cur, vol, p, temp, duty, vib, sp):
        out += [f(v), "0" if v is None else "1"]
    return out


def write_recording(base, name, rows, *, mode="PHYSICAL", header=HEADER, events=(), edge=None, close=True, meta=None, started=T0, raw_lines=None):
    d = Path(base) / name
    d.mkdir(parents=True, exist_ok=True)
    with open(d / "readings.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        w.writerows(rows)
        for x in raw_lines or ():
            fh.write(x + "\r\n")
    with open(d / "events.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["time_s", "timestamp_iso", "event_type", "level", "details"])
        w.writerows(events)
    if edge is not None:
        with open(d / "edge.csv", "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["time_s", "edge_state", "edge_score", "edge_threshold", "edge_severity", "edge_quality", "edge_rpm", "edge_model_version", "edge_execution_source"])
            w.writerows(edge)
    m = {"session_id": name, "mode": mode, "started_at_unix": started, "stopped_at_unix": None, "trigger": "drive_command", "provenance": {"origin": "simulator" if mode == "SIMULATION" else "physical_device",
         "device_id": None if mode == "SIMULATION" else "RIG-T", "handshake": mode != "SIMULATION"}, "config_snapshot": {}, "checksums": {}, **(meta or {})}
    if close:
        sha = lambda n: hashlib.sha256((d / n).read_bytes()).hexdigest()          # noqa: E731
        m.update(stopped_at_unix=started + 100, checksums={"readings_sha256": sha("readings.csv"), "events_sha256": sha("events.csv"), **({"edge_sha256": sha("edge.csv")} if edge is not None else {})})
    (d / "session.json").write_text(json.dumps(m), encoding="utf-8")
    return d


def steady(n=60, t0=T0, dt=1.0, **kw):
    return [row(t0 + i * dt, **kw) for i in range(n)]
