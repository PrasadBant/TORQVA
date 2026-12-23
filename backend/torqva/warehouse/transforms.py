"""Raw text to validated rows to analytical tables, as SQL. One implementation for batch, backfill and the live recording.

Rules that the statements below keep:
* a raw value is never changed: the raw table stays, and every validated row carries `source_id` and `row_no` of its original line;
* a missing or unusable measurement becomes NULL. Nothing is interpolated or carried forward;
* an abnormal value that the sensor can report is a normal value here. Only a value that the sensor cannot report is unusable;
* a row is SUSPECT when one of its values or its time is doubtful, PARTIAL when a core signal is missing. A gap before a row, or a sensor that the source itself marked as not valid,
  is recorded in `flags` but does not make the other values of the row doubtful;
* a row is rejected only when it has no usable time, repeats another row exactly, or is on another clock than its recording (rows of another source). The reason is stored; the line itself stays in the raw table
  under the same source_id, part and row_no.
"""
from __future__ import annotations

import hashlib
from typing import Any, Dict, Tuple

from torqva.warehouse import schema as S

RULES = 1                                         # raise when a rule outside the SQL changes: raw reading, quality dimensions, classification of a source
UNIX = 1e9                                        # a time above this is Unix time, below it seconds since the start (the recorder's own rule)
FROZEN_S = 30.0                                   # a noisy sensor that repeats one value this long is frozen
GAP_FACTOR, GAP_MIN_S = 5.0, 2.0                  # a gap: more than 5 usual intervals and more than 2 s without a row
RUNNING_RPM = 60.0
WINDOW_S = 10
BAND_RPM = 250


def q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def lit(v: Any) -> str:
    return "'" + str(v).replace("'", "''") + "'"


# ------------------------------------------------------------------------------------------------ silver
def work_sql(m: S.Mapping) -> str:
    """`work`: every raw row with its typed values, its flags and, for a rejected row, the reason. Reads `raw` and `src`."""
    typed, value, flags = [], [], []
    rowbad = f"coalesce(lower(trim(r.{q(m.row_valid)})) IN ('0','false'), false)" if m.row_valid else "false"
    for c in m.columns:
        s, n = c.signal, c.signal.name
        typed.append(f"nullif(trim(r.{q(c.raw)}), '') IS NOT NULL AS p_{n}, try_cast(nullif(trim(r.{q(c.raw)}), '') AS DOUBLE) * {c.factor!r} + {c.offset!r} AS n_{n}, "
                     + (f"coalesce(lower(trim(r.{q(c.valid)})) IN ('0','false'), false)" if c.valid else "false") + f" OR {rowbad} AS i_{n}")
        rng = " AND ".join([f"n_{n} >= {s.low!r}"] * (s.low is not None) + [f"n_{n} <= {s.high!r}"] * (s.high is not None)) or "true"
        value.append(f"CASE WHEN p_{n} AND NOT i_{n} AND n_{n} IS NOT NULL AND isfinite(n_{n}) AND {rng} THEN n_{n} END AS {n}")
        flags.append(f"CASE WHEN NOT p_{n} THEN NULL WHEN i_{n} THEN 'marked_invalid:{n}' WHEN n_{n} IS NULL THEN 'malformed:{n}' WHEN NOT isfinite(n_{n}) THEN 'non_finite:{n}' "
                     f"WHEN NOT ({rng}) THEN 'out_of_sensor_range:{n}' END")
    noisy = [c.signal.name for c in m.columns if c.signal.noisy]
    raw_cols = [m.time] + ([m.experiment] if m.experiment else []) + [c.raw for c in m.columns] + [c.valid for c in m.columns if c.valid]
    same = ", ".join(f"r.{q(c)}" for c in dict.fromkeys(raw_cols))
    exp = f"r.{q(m.experiment)}" if m.experiment else "NULL::VARCHAR"
    flag = lambda c: f"lower(trim(r.{q(c)})) IN ('1', 'true')" if c else "NULL::BOOLEAN"      # noqa: E731
    names = [c.signal.name for c in m.columns]
    core = [n for n in S.CORE if n in names]
    partial = " OR ".join(f"{n} IS NULL" for n in core) or "false"
    w = "PARTITION BY source_id, experiment_id ORDER BY row_no"
    wt = "PARTITION BY source_id, experiment_id ORDER BY t, row_no"
    chg = "".join(f", sum(CASE WHEN {n} IS DISTINCT FROM {n}_prev THEN 1 ELSE 0 END) OVER ({w}) AS g_{n}" for n in noisy)
    prev = "".join(f", lag({n}) OVER ({w}) AS {n}_prev" for n in noisy)
    frz = "".join(f", {n} IS NOT NULL AND max(t) OVER (PARTITION BY source_id, experiment_id, g_{n}) - min(t) OVER (PARTITION BY source_id, experiment_id, g_{n}) >= {FROZEN_S} AS f_{n}" for n in noisy)
    all_flags = ", ".join([*(f"fl_{n}" for n in names), *(f"CASE WHEN f_{n} THEN 'frozen:{n}' END" for n in noisy),
                           "CASE WHEN t < t_before THEN 'out_of_order' END", "CASE WHEN n_same_t > 1 THEN 'time_collision' END",
                           f"CASE WHEN dt > greatest({GAP_FACTOR} * dt_usual, {GAP_MIN_S}) THEN 'gap_before' END"])
    return f"""
CREATE OR REPLACE TEMP TABLE work AS
WITH typed AS (
  SELECT r.source_id, r.row_no, {exp} AS experiment_id, r.ingested_at, s.mode, s.kind AS source_kind, s.session_id, s.device_id, s.origin_class, s.qualification, s.excluded, s.started_at,
         nullif(trim(r.{q(m.time)}), '') IS NOT NULL AS has_t, try_cast(nullif(trim(r.{q(m.time)}), '') AS DOUBLE) AS t, hash({same}) AS h, {flag(m.driven)} AS driven, {flag(m.row_valid)} AS window_valid,
         {', '.join(typed)}
  FROM raw r JOIN src s USING (source_id)
), judged AS (
  SELECT * EXCLUDE (reason0), coalesce(reason0,
      CASE WHEN bool_or(reason0 IS NULL AND t >= {UNIX}) OVER (PARTITION BY source_id) AND t < {UNIX} AND mode = 'PHYSICAL' THEN 'FOREIGN_CLOCK'
           WHEN t >= {UNIX} AND mode = 'SIMULATION' THEN 'FOREIGN_CLOCK' END) AS reason1
  FROM (SELECT *, CASE WHEN NOT has_t THEN 'MISSING_TIME' WHEN t IS NULL OR NOT isfinite(t) OR t < 0 THEN 'INVALID_TIME' END AS reason0 FROM typed)
), uniq AS (
  SELECT * EXCLUDE (reason1), coalesce(reason1, CASE WHEN row_number() OVER (PARTITION BY source_id, experiment_id, t, h, reason1 ORDER BY row_no) > 1 THEN 'DUPLICATE' END) AS reason FROM judged
), good AS (
  SELECT source_id, row_no, experiment_id, ingested_at, mode, source_kind, session_id, device_id, origin_class, qualification, excluded, started_at, t, driven, window_valid, {', '.join(value)}, {', '.join(f'{f} AS fl_{n}' for f, n in zip(flags, names))}
  FROM uniq WHERE reason IS NULL
), seq AS (
  SELECT *, min(t) OVER (PARTITION BY source_id) AS t0, max(t) OVER ({w} ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS t_before, count(*) OVER (PARTITION BY source_id, experiment_id, t) AS n_same_t,
         t - lag(t) OVER ({wt}) AS dt{prev} FROM good
), runs AS (SELECT *, median(dt) OVER (PARTITION BY source_id, experiment_id) AS dt_usual{chg} FROM seq
), marked AS (SELECT *{frz} FROM runs
), done AS (SELECT *, list_filter([{all_flags}], lambda x: x IS NOT NULL) AS flags FROM marked)
SELECT source_id, row_no, experiment_id, session_id, device_id, mode, source_kind, origin_class, qualification, excluded,
       CASE WHEN t >= {UNIX} THEN 'unix' WHEN mode = 'SIMULATION' THEN 'virtual' ELSE 'session' END AS clock,
       CASE WHEN t >= {UNIX} THEN make_timestamp((t * 1e6)::BIGINT) WHEN mode = 'PHYSICAL' AND started_at IS NOT NULL THEN make_timestamp(((started_at + t) * 1e6)::BIGINT) END AS event_time,
       CASE WHEN t >= {UNIX} THEN t - t0 ELSE t END AS elapsed_s, dt, driven, window_valid, {', '.join(names)},
       CASE WHEN len(list_filter(flags, lambda x: x <> 'gap_before' AND NOT starts_with(x, 'marked_invalid:'))) > 0 THEN 'SUSPECT' WHEN {partial} THEN 'PARTIAL' ELSE 'GOOD' END AS quality, flags, ingested_at, NULL::VARCHAR AS reason
FROM done
UNION ALL BY NAME
SELECT source_id, row_no, experiment_id, session_id, device_id, mode, source_kind, ingested_at, reason FROM uniq WHERE reason IS NOT NULL
"""


def telemetry_sql(m: S.Mapping, run_id: str) -> str:
    have = set(m.recorded)
    vals = ", ".join(s.name if s.name in have else f"NULL::DOUBLE AS {s.name}" for s in S.SIGNALS)
    return (f"SELECT source_id, row_no, experiment_id, session_id, device_id, mode, source_kind, origin_class, qualification, excluded, clock, event_time, elapsed_s, driven, window_valid, {vals}, quality, flags, ingested_at, "
            f"{lit(S.SCHEMA_VERSION)} AS schema_version, {lit(run_id)} AS run_id FROM work WHERE reason IS NULL ORDER BY source_id, experiment_id, elapsed_s, row_no")


def rejected_sql(run_id: str) -> str:
    return (f"SELECT w.source_id, 'telemetry' AS part, w.row_no, w.mode, w.reason, {lit(run_id)} AS run_id FROM work w "
            "WHERE w.reason IS NOT NULL ORDER BY w.source_id, w.row_no")


def quality_sql(m: S.Mapping) -> str:
    """Counts per source, from which `quality_result` derives the dimensions."""
    names = m.recorded
    bad = " OR ".join(f"starts_with(x, '{k}:')" for k in ("malformed", "non_finite", "out_of_sensor_range"))
    vi = {"power_w", "voltage_v", "current_a"} <= set(names)
    return f"""SELECT source_id, count(*) AS rows, count(*) FILTER (WHERE reason IS NULL) AS accepted,
  {', '.join(f"count(*) FILTER (WHERE reason = '{r}') AS r_{r.lower()}" for r in ('MISSING_TIME', 'INVALID_TIME', 'FOREIGN_CLOCK', 'DUPLICATE'))},
  {', '.join(f'count({n}) AS c_{n}' for n in names)},
  coalesce(sum(len(list_filter(flags, lambda x: {bad}))), 0) AS bad_cells, coalesce(sum(len(list_filter(flags, lambda x: starts_with(x, 'frozen:')))), 0) AS frozen_cells,
  coalesce(sum(len(list_filter(flags, lambda x: starts_with(x, 'marked_invalid:')))), 0) AS marked_invalid_cells,
  count(*) FILTER (WHERE list_contains(flags, 'out_of_order')) AS out_of_order, count(*) FILTER (WHERE list_contains(flags, 'time_collision')) AS time_collisions,
  count(*) FILTER (WHERE list_contains(flags, 'gap_before')) AS gaps, coalesce(sum(dt) FILTER (WHERE list_contains(flags, 'gap_before')), 0) AS gap_s, coalesce(sum(dt), 0) AS covered_s,
  count(*) FILTER (WHERE quality = 'GOOD') AS good, count(*) FILTER (WHERE quality = 'PARTIAL') AS partial, count(*) FILTER (WHERE quality = 'SUSPECT') AS suspect,
  {f'count(*) FILTER (WHERE power_w IS NOT NULL AND voltage_v IS NOT NULL AND current_a IS NOT NULL) AS vi_rows, count(*) FILTER (WHERE abs(power_w - voltage_v * current_a) > greatest(1.0, 0.15 * abs(power_w))) AS vi_off' if vi else '0 AS vi_rows, 0 AS vi_off'}
FROM work GROUP BY source_id ORDER BY source_id"""


def quality_result(c: Dict[str, Any], m: S.Mapping, meta: Dict[str, Any], malformed_rows: int) -> Dict[str, Any]:
    """The quality dimensions of one source, each 0..1 or None when it cannot be judged. `reasons` says in words what lowered them."""
    ok, total = c["accepted"], c["rows"] + malformed_rows
    ratio = lambda a, b: None if not b else round(a / b, 6)                              # noqa: E731
    core = [n for n in S.CORE if n in m.recorded]
    cells = sum(c[f"c_{n}"] for n in m.recorded) + c["bad_cells"]
    dims = {
        "completeness": ratio(sum(c[f"c_{n}"] for n in core), ok * len(core)), "validity": ratio(cells - c["bad_cells"], cells), "uniqueness": ratio(total - c["r_duplicate"], total),
        "consistency": ratio(c["vi_rows"] - c["vi_off"], c["vi_rows"]), "timeliness": None if not c["covered_s"] else round(max(0.0, 1.0 - c["gap_s"] / c["covered_s"]), 6),
        "ordering": ratio(ok - c["out_of_order"], ok), "conformity": ratio(total - malformed_rows - c["r_missing_time"] - c["r_invalid_time"], total),
        "source_integrity": ratio(total - c["r_foreign_clock"], total) if meta.get("checksums_match") is not False else 0.0}
    say = [f"{n} {t}" for n, t in ((malformed_rows, "malformed rows"), (c["r_missing_time"], "rows without a time"), (c["r_invalid_time"], "rows with an unusable time"),
                                   (c["r_foreign_clock"], "rows on another clock (rows of another source)"), (c["r_duplicate"], "duplicate rows"), (c["bad_cells"], "unusable values"),
                                   (c["frozen_cells"], "frozen values"), (c["out_of_order"], "rows out of order"), (c["time_collisions"], "rows that share a time"), (c["gaps"], "gaps"),
                                   (c["vi_off"], "rows where power does not match voltage and current")) if n]
    if meta.get("checksums_match") is False:
        say.append("the files do not match the checksums taken when the recording was closed")
    if not meta.get("finalized"):
        say.append("the recording was never closed, so its files have no reference checksum")
    known = [v for v in dims.values() if v is not None]
    score = round(min(known), 4) if ok and known else 0.0
    status = "FAIL" if not ok or dims["source_integrity"] == 0.0 or c["r_foreign_clock"] else "PASS" if score >= 0.95 else "WARN"
    return {"score": score, "status": status, "dimensions": dims, "reasons": say or ["no problem found"], "rows": total, "accepted": ok, "rejected": total - ok, "malformed_rows": malformed_rows,
            "duplicates": c["r_duplicate"], "rejected_by_reason": {k: n for k, n in (("MALFORMED", malformed_rows), *((r, c[f"r_{r.lower()}"]) for r in ("MISSING_TIME", "INVALID_TIME", "FOREIGN_CLOCK", "DUPLICATE"))) if n},
            "row_quality": {"GOOD": c["good"], "PARTIAL": c["partial"], "SUSPECT": c["suspect"]}, "frozen_values": c["frozen_cells"], "marked_invalid_values": c["marked_invalid_cells"],
            "unusable_values": c["bad_cells"], "out_of_order": c["out_of_order"], "time_collisions": c["time_collisions"], "gaps": c["gaps"], "gap_s": round(c["gap_s"], 3),
            "missing_values": {n: ok - c[f"c_{n}"] for n in m.recorded if ok - c[f"c_{n}"]}, "signals_not_recorded": m.absent, "unmapped_columns": list(m.unmapped),
            "units_assumed": list(m.assumed_units), "schema_version": S.SCHEMA_VERSION}


EVENTS_SQL = """SELECT r.source_id, r.row_no, s.mode, s.session_id, try_cast(r.timestamp_iso AS TIMESTAMP) AS event_time, r.event_type, r.level, regexp_extract(r.details, '^Action: ([A-Z_]+)', 1) AS action,
  {run} AS run_id FROM raw r JOIN src s USING (source_id) WHERE nullif(trim(r.event_type), '') IS NOT NULL ORDER BY r.source_id, r.row_no"""      # free text (tag ids, names) stays in the raw table

EDGE_SQL = """SELECT r.source_id, r.row_no, s.mode, s.session_id, s.device_id, try_cast(r.time_s AS DOUBLE) AS elapsed_s,
  make_timestamp(((s.started_at + try_cast(r.time_s AS DOUBLE)) * 1e6)::BIGINT) AS event_time, nullif(r.edge_state, '') AS state, try_cast(r.edge_score AS DOUBLE) AS score,
  try_cast(r.edge_threshold AS DOUBLE) AS threshold, try_cast(r.edge_severity AS INTEGER) AS severity, nullif(r.edge_quality, '') AS input_quality, try_cast(r.edge_rpm AS DOUBLE) AS rpm,
  nullif(r.edge_model_version, '') AS model_version, nullif(r.edge_execution_source, '') AS execution_source, {run} AS run_id
  FROM raw r JOIN src s USING (source_id) WHERE try_cast(r.time_s AS DOUBLE) IS NOT NULL ORDER BY r.source_id, r.row_no"""

LABELS_SQL = """SELECT r.source_id, r.row_no, r.experiment_id, try_cast(r.t AS DOUBLE) AS elapsed_s, try_cast(r.true_rpm AS DOUBLE) AS true_rpm, r.fault_active IN ('1', 'true', 'True') AS fault_active,
  try_cast(r.n_active_faults AS INTEGER) AS n_active_faults, nullif(r.fault_kinds, '') AS fault_kinds, nullif(r.hypothesis, '') AS hypothesis, try_cast(r.fault_level_max AS DOUBLE) AS fault_level_max,
  {run} AS run_id FROM raw r ORDER BY r.source_id, r.row_no"""

# Rows of the other parts that cannot be used, with the reason. The conditions are the complements of the WHERE clauses above.
PART_REJECTS = {"events": ("nullif(trim(r.event_type), '') IS NULL", "MISSING_TYPE"), "edge": ("try_cast(r.time_s AS DOUBLE) IS NULL", "INVALID_TIME")}


def part_rejected_sql(part: str, run_id: str) -> str:
    cond, reason = PART_REJECTS[part]
    return (f"SELECT r.source_id, {lit(part)} AS part, r.row_no, s.mode, {lit(reason)} AS reason, {lit(run_id)} AS run_id "
            f"FROM raw r JOIN src s USING (source_id) WHERE {cond} ORDER BY r.source_id, r.row_no")


# ------------------------------------------------------------------------------------------------ gold
_KEY = "source_id, experiment_id, mode, source_kind, session_id, device_id, origin_class, qualification, excluded"
_STEP = f"""step AS (SELECT *, elapsed_s - lag(elapsed_s) OVER w AS dt, lag(power_w) OVER w AS power_prev, lag(rpm) OVER w AS rpm_prev FROM silver
  WINDOW w AS (PARTITION BY source_id, experiment_id ORDER BY elapsed_s, row_no)),
usual AS (SELECT source_id, experiment_id, greatest({GAP_FACTOR} * median(dt), {GAP_MIN_S}) AS dt_max FROM step WHERE dt > 0 GROUP BY ALL),
timed AS (SELECT s.*, CASE WHEN s.dt > 0 AND s.dt <= u.dt_max THEN s.dt END AS held_s FROM step s LEFT JOIN usual u ON u.source_id = s.source_id AND u.experiment_id IS NOT DISTINCT FROM s.experiment_id)"""
# held_s: the time a row stands for. A gap counts for nothing, so energy and running time are never invented across missing data.

def _slope(n: str) -> str:
    """Change per minute. With one reading, or several at one time, there is no trend: NULL. DuckDB would give NaN, which sorts above every number and spoils an average."""
    return f"CASE WHEN isfinite(regr_slope({n}, elapsed_s)) THEN regr_slope({n}, elapsed_s) * 60 END"


GOLD: Dict[str, Tuple[str, str]] = {
    "gold.session_summary": ("One row per recording or experiment: operating statistics, energy, temperature and vibration", f"""
WITH {_STEP}
SELECT {_KEY}, count(*) AS rows, min(event_time) AS started_at, max(elapsed_s) - min(elapsed_s) AS duration_s, coalesce(sum(held_s), 0) AS observed_s,
  coalesce(sum(held_s) FILTER (WHERE rpm >= {RUNNING_RPM}), 0) AS running_s, count(*) FILTER (WHERE rpm >= {RUNNING_RPM} AND rpm_prev < {RUNNING_RPM}) AS starts,
  avg(rpm) AS rpm_mean, avg(rpm) FILTER (WHERE rpm >= {RUNNING_RPM}) AS rpm_mean_running, max(rpm) AS rpm_max, avg(abs(rpm - setpoint_rpm)) FILTER (WHERE setpoint_rpm > 0 AND rpm >= {RUNNING_RPM}) AS speed_error_rpm,
  avg(current_a) AS current_mean_a, max(current_a) AS current_max_a, avg(voltage_v) AS voltage_mean_v, min(voltage_v) AS voltage_min_v, avg(power_w) AS power_mean_w, max(power_w) AS power_max_w,
  sum((power_w + power_prev) / 2 * held_s) / 3600 AS energy_wh, coalesce(sum(held_s) FILTER (WHERE power_w IS NOT NULL AND power_prev IS NOT NULL), 0) AS energy_observed_s,
  max(housing_c) AS housing_max_c, max(housing_c) - first(housing_c ORDER BY elapsed_s, row_no) FILTER (WHERE housing_c IS NOT NULL) AS housing_rise_c, {_slope('housing_c')} AS housing_trend_c_per_min,
  avg(vib_rms_g) FILTER (WHERE rpm >= {RUNNING_RPM}) AS vib_rms_mean_running_g, quantile_cont(vib_rms_g, 0.95) AS vib_rms_p95_g, max(vib_peak_g) AS vib_peak_max_g,
  avg(sound_dbfs) AS sound_mean_dbfs, count(*) FILTER (WHERE quality = 'GOOD') AS rows_good, count(*) FILTER (WHERE quality = 'SUSPECT') AS rows_suspect
FROM timed GROUP BY {_KEY}"""),
    "gold.telemetry_windows": (f"{WINDOW_S} s windows with rolling, lag and trend features (each window looks back only)", f"""
WITH win AS (SELECT {_KEY}, floor(elapsed_s / {WINDOW_S})::BIGINT AS window_no, min(event_time) AS started_at, count(*) AS rows,
    {', '.join(f'avg({n}) AS {n}_mean, stddev_pop({n}) AS {n}_std, max({n}) AS {n}_max' for n in ('rpm', 'current_a', 'voltage_v', 'power_w', 'vib_rms_g', 'sound_dbfs'))},
    avg(setpoint_rpm) AS setpoint_rpm_mean, avg(duty_pct) AS duty_pct_mean, avg(housing_c) AS housing_c_mean, max(housing_c) AS housing_c_max,
    {_slope('housing_c')} AS housing_trend_c_per_min, {_slope('vib_rms_g')} AS vib_trend_g_per_min, count(*) FILTER (WHERE quality = 'GOOD') / count(*) AS good_fraction
  FROM silver GROUP BY {_KEY}, window_no)
SELECT * EXCLUDE (window_no), window_no, window_no * {WINDOW_S}.0 AS elapsed_from_s,
  {', '.join(f'avg({n}_mean) OVER back AS {n}_mean_60s, stddev_pop({n}_mean) OVER back AS {n}_std_60s' for n in ('rpm', 'current_a', 'vib_rms_g'))},
  avg(housing_c_mean) OVER back AS housing_c_mean_60s, {', '.join(f'{n}_mean - lag({n}_mean) OVER prior AS {n}_change' for n in ('rpm', 'current_a', 'vib_rms_g', 'housing_c'))}
FROM win WINDOW prior AS (PARTITION BY source_id, experiment_id ORDER BY window_no), back AS (PARTITION BY source_id, experiment_id ORDER BY window_no RANGE BETWEEN 5 PRECEDING AND CURRENT ROW)"""),
    "gold.speed_bands": (f"Load, vibration and temperature by {BAND_RPM} rpm speed band, for running rows", f"""
WITH {_STEP}
SELECT {_KEY}, (floor(rpm / {BAND_RPM}) * {BAND_RPM})::INTEGER AS band_from_rpm, count(*) AS rows, coalesce(sum(held_s), 0) AS observed_s, avg(rpm) AS rpm_mean, avg(current_a) AS current_mean_a,
  avg(voltage_v) AS voltage_mean_v, avg(power_w) AS power_mean_w, avg(duty_pct) AS duty_mean_pct, avg(vib_rms_g) AS vib_rms_mean_g, quantile_cont(vib_rms_g, 0.95) AS vib_rms_p95_g, avg(housing_c) AS housing_mean_c
FROM timed WHERE rpm >= {RUNNING_RPM} GROUP BY {_KEY}, band_from_rpm"""),
}

GOLD_EVENTS = ("Events per recording and type", "SELECT source_id, mode, session_id, event_type, level, action, count(*) AS events, min(event_time) AS first_at, max(event_time) AS last_at FROM events GROUP BY ALL")


def _version(name: str, *sql: str) -> str:
    return f"{name}/1+{hashlib.sha256(''.join(sql).encode()).hexdigest()[:8]}"


def _probe() -> S.Mapping:
    return S.resolve(["experiment_id", "time_s", "valid", "driven", *(f"{s.names[0]}[{s.unit}]" for s in S.SIGNALS), *sorted({v for s in S.SIGNALS for v in s.valid})])


# The version of a transformation changes with its statements, so a changed rule makes the affected rows stale without anyone having to remember a number.
SILVER_VERSION = _version("silver", str(RULES), str(PART_REJECTS), work_sql(_probe()), telemetry_sql(_probe(), ""), rejected_sql(""), EVENTS_SQL, EDGE_SQL, LABELS_SQL, quality_sql(_probe()))
GOLD_VERSION = _version("gold", *(v[1] for v in GOLD.values()), GOLD_EVENTS[1])
