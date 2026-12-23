"""The data platform: raw to validated to analytical, checked against values worked out by hand or in plain Python."""
import json
import math
import sqlite3
import threading

import pyarrow.parquet as pq
import pytest

from warehouse_fixtures import HEADER, T0, row, steady, write_recording
from torqva.warehouse import pipeline as P
from torqva.warehouse import schema as S
from torqva.warehouse import sources as src
from torqva.warehouse import store as store_mod
from torqva.warehouse import transforms as T
from torqva.warehouse.catalog import Catalog, CatalogError, WriterBusy
from torqva.warehouse.live import LiveFeed
from torqva.warehouse.platform import Warehouse


@pytest.fixture
def rec(tmp_path):
    d = tmp_path / "sessions"
    d.mkdir()
    return d


@pytest.fixture
def wh(tmp_path, rec):
    w = Warehouse(tmp_path / "warehouse", recordings=lambda: [rec])
    yield w
    w.close()


def table(w, name, sid=None, order="source_id, row_no"):
    import duckdb
    paths = w.pipe.store.paths(name)
    if not paths:
        return []
    q = f"SELECT * FROM read_parquet({P.file_list(paths)}, union_by_name=true, hive_partitioning=false)" + (f" WHERE source_id = {T.lit(sid)}" if sid else "") + (f" ORDER BY {order}" if order else "")
    with duckdb.connect() as c:
        return c.execute(q).to_arrow_table().to_pylist()


def values(w, *names):
    """Everything a table says, without what differs between two runs."""
    return {n: sorted((json.dumps({k: v for k, v in r.items() if k not in ("run_id", "ingested_at")}, default=str, sort_keys=True) for r in table(w, n, order=None))) for n in names}


# ---------------------------------------------------------------- schema
def test_every_unit_is_converted_or_refused():
    m = S.resolve(["time_s", "current[mA]", "housing_temp[K]", "accel_x[m/s2]", "rpm[Hz]"])
    c = {x.signal.name: x for x in m.columns}
    assert 1500 * c["current_a"].factor + c["current_a"].offset == pytest.approx(1.5)
    assert 298.15 * c["housing_c"].factor + c["housing_c"].offset == pytest.approx(25.0)
    assert 9.80665 * c["accel_x_g"].factor == pytest.approx(1.0)
    assert 25 * c["rpm"].factor == pytest.approx(1500.0)
    assert S.conversion("F", "degC", "x")[0] * 212 + S.conversion("F", "degC", "x")[1] == pytest.approx(100.0)
    with pytest.raises(S.SchemaError, match="INCOMPATIBLE_UNIT"):
        S.resolve(["time_s", "current[furlong]"])


@pytest.mark.parametrize("header,why", [(["rpm[rpm]"], "MISSING_TIME"), (["time_s", "rpm", "rpm"], "DUPLICATE_COLUMN"), (["time_s", "rpm[rpm]", "rpm[Hz]"], "DUPLICATE_COLUMN"),
                                        (["time_s", "foo"], "NO_SIGNALS"), (["time_s", "v1x", "vib_o1"], "DUPLICATE_COLUMN")])
def test_a_header_that_cannot_be_read_is_refused_before_processing(header, why):
    with pytest.raises(S.SchemaError, match=why):
        S.resolve(header)


def test_unknown_columns_and_assumed_units_are_reported_not_guessed():
    m = S.resolve(["time_s", "rpm", "new_sensor[Pa]"])
    assert m.unmapped == ("new_sensor[Pa]",) and m.assumed_units == ("rpm",) and "current_a" in m.absent


def test_the_recorder_and_the_synthetic_datasets_map_completely():
    from torqva.simulation.datasets import UNITS
    from torqva.simulation.experiments import FEATURE_COLUMNS
    from torqva.telemetry.recording import READINGS_HEADER
    assert S.resolve(READINGS_HEADER).unmapped == ()
    assert S.resolve(["experiment_id", *FEATURE_COLUMNS], UNITS).unmapped == ()


# ---------------------------------------------------------------- validation
def test_values_flags_and_rejects_of_one_recording(wh, rec):
    rows = steady(10)
    rows[2] = row(T0 + 2, rpm=None)                        # a missing reading
    rows[3][1] = "abc"                                       # malformed
    rows[4][3] = "nan"
    rows[5][9] = "900.0"                                     # more than the sensor can report
    rows[6] = row(T0 + 6, rpm=9000.0, cur=30.0, temp=110.0)  # abnormal but possible: a fault looks like this
    rows.append(rows[9])                                     # exact repeat
    rows.append(row(None))
    rows.append(["later", *row(0)[1:]])
    rows.append(row(T0 + 8.5))                               # arrived late
    write_recording(rec, "20261201_000000_physical", rows, raw_lines=["1,2,3"])
    r = wh.update()
    assert r["status"] == "SUCCEEDED", r
    sid = "rec:20261201_000000_physical"
    t = {x["row_no"]: x for x in table(wh, "silver.telemetry", sid)}
    assert len(t) == 11
    assert t[2]["rpm"] is None and t[2]["quality"] == "PARTIAL" and t[2]["flags"] == []
    assert t[3]["rpm"] is None and t[3]["flags"] == ["malformed:rpm"] and t[3]["current_a"] == 0.5
    assert t[4]["current_a"] is None and t[4]["flags"] == ["non_finite:current_a"]
    assert t[5]["housing_c"] is None and t[5]["flags"] == ["out_of_sensor_range:housing_c"]
    assert (t[6]["rpm"], t[6]["current_a"], t[6]["housing_c"], t[6]["quality"], t[6]["flags"]) == (9000.0, 30.0, 110.0, "GOOD", [])
    assert t[13]["flags"] == ["out_of_order"] and t[13]["elapsed_s"] == pytest.approx(8.5)
    rej = {x["row_no"]: x["reason"] for x in table(wh, "silver.rejected", sid)}
    assert rej == {10: "DUPLICATE", 11: "MISSING_TIME", 12: "INVALID_TIME", 14: "MALFORMED"}
    q = wh.quality(sid)
    assert (q["rows"], q["accepted"], q["rejected"], q["duplicates"], q["unusable_values"], q["out_of_order"]) == (15, 11, 4, 1, 3, 1)
    assert q["dimensions"]["uniqueness"] == pytest.approx(14 / 15) and q["dimensions"]["conformity"] == pytest.approx(12 / 15)
    raw = table(wh, "bronze.telemetry", sid)
    assert len(raw) == 14 and raw[3]["rpm[rpm]"] == "abc" and raw[5]["housing_temp[C]"] == "900.0"      # the original text stays


def test_a_frozen_sensor_is_flagged_and_a_steady_motor_is_not(wh, rec):
    moving = [row(T0 + i, vib=0.02 + 0.001 * (i % 7)) for i in range(60)]
    frozen = [row(T0 + i, vib=0.021) for i in range(60)]
    write_recording(rec, "20261201_000001_physical", moving)
    write_recording(rec, "20261201_000002_physical", frozen)
    wh.update()
    assert wh.quality("rec:20261201_000001_physical")["frozen_values"] == 0
    assert wh.quality("rec:20261201_000002_physical")["frozen_values"] == 60
    assert all(r["vib_rms_g"] == 0.021 for r in table(wh, "silver.telemetry", "rec:20261201_000002_physical"))      # flagged, not removed


def test_rows_of_another_clock_are_kept_out_and_the_warning_stays(wh, rec):
    """The contamination this project has seen: simulator rows inside a physical recording, and device rows inside a simulation."""
    write_recording(rec, "20261201_000003_physical", steady(20) + [row(float(i), rpm=777.0) for i in range(1, 6)])
    write_recording(rec, "20261201_000004_simulation", [row(float(i)) for i in range(1, 11)] + steady(7), mode="SIMULATION")
    wh.update()
    for sid, kept, foreign in (("rec:20261201_000003_physical", 20, 5), ("rec:20261201_000004_simulation", 10, 7)):
        assert len(table(wh, "silver.telemetry", sid)) == kept
        assert [x["reason"] for x in table(wh, "silver.rejected", sid)] == ["FOREIGN_CLOCK"] * foreign
        assert wh.quality(sid)["status"] == "FAIL"
    s = {x["source_id"]: x for x in table(wh, "gold.session_summary", order="source_id")}["rec:20261201_000003_physical"]
    assert s["excluded"] is True and s["origin_class"] == "TEST_GENERATED_PHYSICAL" and s["rpm_max"] == 1500.0
    from pathlib import Path
    for f in wh.pipe.catalog.all("SELECT path FROM files WHERE removed IS NULL AND tbl LIKE 'silver.%'"):
        modes = set(pq.read_table(Path(wh.root) / f["path"], columns=["mode"]).column("mode").to_pylist())
        assert modes == {f["path"].split("mode=")[1].split("/")[0]}                   # one file never holds both


def test_every_source_row_is_accounted_for(wh, rec):
    ev = [["0.1", "2026-12-01T00:00:00+00:00", "SESSION_START", "INFO", "x"], ["0.2", "2026-12-01T00:00:01+00:00", "", "INFO", "no type"]]
    edge = [["1.0", "NORMAL", "0.1", "0.5", "0", "OK", "1500", "ea-1", "esp32s3"], ["", "NORMAL", "", "", "", "", "", "ea-1", "esp32s3"]]
    write_recording(rec, "20261201_000005_physical", steady(5) + [row(T0)], events=ev, edge=edge, raw_lines=["only,two"])
    wh.update()
    n = lambda t, p=None: len([x for x in table(wh, t, order=None) if p is None or x["part"] == p])      # noqa: E731
    assert (n("bronze.telemetry") + n("bronze.rejected"), n("silver.telemetry") + n("silver.rejected", "telemetry")) == (7, 7)
    assert n("silver.events") + n("silver.rejected", "events") == 2 and n("silver.edge") + n("silver.rejected", "edge") == 2
    e = table(wh, "silver.edge")[0]
    assert e["elapsed_s"] == 1.0 and e["event_time"].timestamp() is not None and e["score"] == 0.1


def test_numbering_survives_block_borders_and_malformed_lines(tmp_path, monkeypatch):
    monkeypatch.setattr(src, "CSV_BLOCK", 512)
    p = tmp_path / "r.csv"
    lines = [f"{i},{i * 2}" if i % 17 else f"{i}" for i in range(1, 2001)]
    p.write_text("a,b\n" + "\n".join(lines) + "\n5,6,7\n", encoding="utf-8")
    rd = src.RawReader(p)
    got = [(r["row_no"], r["a"]) for b in rd.batches() for r in b.to_pylist()]
    assert got == [(i - 1, str(i)) for i in range(1, 2001) if i % 17]
    assert [r[0] for r in rd.rejected] == [i - 1 for i in range(1, 2001) if i % 17 == 0] + [2000] and rd.next_row == 2001


# ---------------------------------------------------------------- analytics against references
def test_aggregates_match_hand_calculation(wh, rec):
    rows = [row(T0 + i, rpm=0.0 if i < 5 else 1000.0 if i < 15 else 2000.0, cur=0.1 if i < 5 else 1.0 if i < 15 else 2.0, temp=20.0 + i) for i in range(25)]
    del rows[18:22]                                          # a hole of 5 s
    write_recording(rec, "20261201_000006_physical", rows)
    wh.update()
    s = table(wh, "gold.session_summary", order=None)[0]
    kept = [r for r in rows]
    t = [float(r[0]) - T0 for r in kept]
    p = [float(r[7]) for r in kept]
    joules = sum((p[i] + p[i - 1]) / 2 * (t[i] - t[i - 1]) for i in range(1, len(t)) if t[i] - t[i - 1] <= 5.0)       # 5 usual intervals
    assert s["energy_wh"] == pytest.approx(joules / 3600, rel=1e-12)
    rpm = [float(r[1]) for r in kept]
    assert s["rpm_mean"] == pytest.approx(sum(rpm) / len(rpm)) and s["starts"] == 1 and s["housing_max_c"] == 44.0
    assert s["rpm_mean_running"] == pytest.approx(sum(x for x in rpm if x >= 60) / sum(x >= 60 for x in rpm))
    assert s["housing_trend_c_per_min"] == pytest.approx(60.0)
    b = {x["band_from_rpm"]: x for x in table(wh, "gold.speed_bands", order=None)}
    assert set(b) == {1000, 2000} and b[1000]["current_mean_a"] == pytest.approx(1.0) and b[2000]["rows"] == 6


def test_a_gap_adds_no_energy_or_running_time(wh, rec):
    write_recording(rec, "20261201_000007_physical", steady(11) + steady(11, t0=T0 + 1000))
    wh.update()
    s = table(wh, "gold.session_summary", order=None)[0]
    assert s["duration_s"] == 1010.0 and s["observed_s"] == 20.0 and s["running_s"] == 20.0 and s["energy_wh"] == pytest.approx(6.0 * 20 / 3600)
    q = wh.quality("rec:20261201_000007_physical")
    assert q["gaps"] == 1 and q["gap_s"] == 990.0


def test_windows_look_back_only(wh, rec):
    rows = [row(T0 + i, cur=1.0 if i < 60 else 5.0) for i in range(120)]
    write_recording(rec, "20261201_000008_physical", rows)
    wh.update()
    w = sorted(table(wh, "gold.telemetry_windows", order=None), key=lambda r: r["window_no"])
    assert [x["current_a_mean"] for x in w] == [1.0] * 6 + [5.0] * 6
    assert w[5]["current_a_mean_60s"] == 1.0 and w[6]["current_a_mean_60s"] == pytest.approx((5 * 1 + 5) / 6) and w[6]["current_a_change"] == 4.0 and w[0]["current_a_change"] is None


# ---------------------------------------------------------------- precision, units, provenance
def test_parquet_keeps_every_digit_the_unit_and_the_origin(wh, rec):
    vals = [0.1, 1 / 3, 1e-17, 123456.789012345, 5e-324, 0.30000000000000004]
    write_recording(rec, "20261201_000009_physical", [row(T0 + i, vib=v if v < 28 else 1.0, rpm=v if v < 60000 else 59999.99999999999) for i, v in enumerate(vals)])
    wh.update()
    t = table(wh, "silver.telemetry")
    assert [r["rpm"] for r in t] == [v if v < 60000 else 59999.99999999999 for v in vals]
    from pathlib import Path
    f = pq.read_schema(Path(wh.pipe.store.paths("silver.telemetry")[0]))
    assert f.field("current_a").metadata == {b"unit": b"A", b"kind": b"measured", b"sensor": b"ina219"} and f.metadata[b"torqva_schema"] == S.SCHEMA_VERSION.encode()
    assert {(r["source_id"], r["mode"], r["device_id"], r["schema_version"]) for r in t} == {("rec:20261201_000009_physical", "PHYSICAL", "RIG-T", S.SCHEMA_VERSION)}


# ---------------------------------------------------------------- incremental, idempotent, recoverable
LAYERS = ("bronze.telemetry", "silver.telemetry", "silver.rejected", "gold.session_summary", "gold.telemetry_windows", "gold.speed_bands", "gold.event_summary")


def test_a_second_run_changes_nothing_and_a_new_source_is_the_only_one_read(wh, rec):
    for i in range(3):
        write_recording(rec, f"20261201_00001{i}_physical", steady(20, cur=0.5 + i))
    wh.update()
    before = values(wh, *LAYERS)
    r = wh.update()
    assert (r["rows_in"], r["sources_done"], r["sources_skipped"]) == (0, 0, 3) and values(wh, *LAYERS) == before
    write_recording(rec, "20261201_000019_physical", steady(20))
    r = wh.update()
    assert (r["rows_in"], r["sources_done"], r["sources_skipped"]) == (20, 1, 3)


def test_a_changed_recording_replaces_its_rows_and_only_those(wh, rec):
    write_recording(rec, "20261201_000020_physical", steady(20))
    write_recording(rec, "20261201_000021_physical", steady(20, cur=0.9))
    wh.update()
    other = [x for x in values(wh, *LAYERS)["silver.telemetry"] if "000021" in x]
    write_recording(rec, "20261201_000020_physical", steady(33))
    wh.update()
    assert len(table(wh, "silver.telemetry", "rec:20261201_000020_physical")) == 33 and [x for x in values(wh, *LAYERS)["silver.telemetry"] if "000021" in x] == other
    assert len(wh.lineage("rec:20261201_000020_physical")["steps"][0]["replaced"]) == 1            # the change is on record


def test_a_new_transformation_version_reprocesses_from_the_stored_raw_rows(wh, rec, monkeypatch):
    d = write_recording(rec, "20261201_000022_physical", steady(20))
    wh.update()
    before = values(wh, "silver.telemetry", "gold.session_summary")
    raw = wh.pipe.store.live("bronze.telemetry")
    monkeypatch.setattr(T, "SILVER_VERSION", "silver/test")
    r = wh.update()
    assert r["rows_in"] == 0 and r["rows_out"] == 20 and wh.pipe.store.live("bronze.telemetry") == raw
    assert values(wh, "silver.telemetry", "gold.session_summary") == before
    assert wh.pipe.catalog.state("gold")["rec:" + d.name]["input_fp"].endswith("|silver/test")


def test_a_backfill_gives_the_same_rows(wh, rec):
    write_recording(rec, "20261201_000023_physical", steady(20))
    wh.update()
    before = values(wh, *LAYERS)
    assert wh.update(reprocess=True)["kind"] == "backfill" and values(wh, *LAYERS) == before


def test_one_reading_has_no_trend(wh, rec):
    """Found by comparing every aggregate with plain Python: the slope of one point was NaN, which spoils an average and sorts above every number."""
    write_recording(rec, "20261202_000000_physical", steady(1))
    wh.update()
    assert table(wh, "gold.session_summary", order="source_id")[0]["housing_trend_c_per_min"] is None
    w = table(wh, "gold.telemetry_windows", order="source_id")[0]
    assert w["housing_trend_c_per_min"] is None and w["vib_trend_g_per_min"] is None


def test_the_analytical_step_has_one_order(tmp_path, rec, monkeypatch):
    """Found on the real recordings: averages added by several threads differ in the last digits, and `first by time` was arbitrary when two rows share a time."""
    import torqva.warehouse.pipeline as P
    used, real = [], P.connect
    monkeypatch.setattr(P, "connect", lambda *a, **k: used.append(k.get("threads")) or real(*a, **k))
    hot, cold = row(T0), row(T0)
    hot[HEADER.index("housing_temp[C]")], cold[HEADER.index("housing_temp[C]")] = 50.0, 20.0
    write_recording(rec, "20261202_000000_physical", [hot, cold] + steady(50, t0=T0 + 1))
    w = Warehouse(tmp_path / "ties", recordings=lambda: [rec])
    w.update()
    s = table(w, "gold.session_summary", order="source_id")[0]
    assert s["housing_rise_c"] == s["housing_max_c"] - 50.0       # the row that comes first in the file
    assert used[-1] == 1                                          # the analytical step adds in one order
    w.close()


@pytest.mark.parametrize("stop_at", [1, 2, 3])
def test_a_process_that_dies_before_a_commit_loses_nothing_and_repeats_nothing(wh, rec, monkeypatch, stop_at):
    for i in range(2):
        write_recording(rec, f"20261201_00003{i}_physical", steady(20, cur=0.5 + i))
    calls = []
    real = store_mod.Store.commit

    def dies(self, *a, **k):
        calls.append(1)
        if len(calls) == stop_at:
            raise SystemExit("killed")
        return real(self, *a, **k)
    monkeypatch.setattr(store_mod.Store, "commit", dies)
    monkeypatch.setattr(P.Pipeline, "_drop", lambda self, files: None)              # a killed process cleans nothing up
    monkeypatch.setattr(Catalog, "finish_run", lambda *a, **k: {})
    with pytest.raises(SystemExit):
        wh.update()
    monkeypatch.undo()
    assert wh.pipe.store.verify() == []
    r = wh.update()
    assert r["status"] == "SUCCEEDED" and "INTERRUPTED" in {x["status"] for x in wh.pipe.catalog.runs()}
    assert len(table(wh, "silver.telemetry")) == 40 and len(table(wh, "gold.session_summary", order=None)) == 2 and len(table(wh, "bronze.telemetry")) == 40
    assert wh.pipe.store.vacuum(keep_s=-1)["orphaned"] >= 1 and wh.pipe.store.verify() == []
    assert len(table(wh, "silver.telemetry")) == 40


def test_cancelling_keeps_what_was_finished(wh, rec, monkeypatch):
    monkeypatch.setattr(P, "BATCH_SOURCES", 1)
    for i in range(4):
        write_recording(rec, f"20261201_00004{i}_physical", steady(20))
    stop = threading.Event()
    r = wh.update(cancel=stop, progress=lambda f, m="": stop.set() if f >= 0.2 else None)
    assert r["status"] == "CANCELLED" and 1 <= len(wh.pipe.catalog.state("bronze")) < 4
    assert wh.update()["status"] == "SUCCEEDED" and len(table(wh, "silver.telemetry")) == 80


def test_one_bad_source_does_not_stop_the_others_and_is_reported(wh, rec):
    write_recording(rec, "20261201_000050_physical", steady(20))
    bad = [h.replace("current[A]", "current[parsec]") for h in HEADER]
    write_recording(rec, "20261201_000051_physical", steady(20), header=bad)
    d = write_recording(rec, "20261201_000052_physical", steady(20), meta={"mode": "SOMETHING"})
    r = wh.update()
    assert r["status"] == "PARTIAL" and {(e["source_id"][-17:], e["error"].split(":")[0]) for e in r["errors"]} == {("1201_000051_physical"[-17:], "SchemaError"), (d.name[-17:], "SourceError")}
    assert {x["source_id"] for x in table(wh, "silver.telemetry")} == {"rec:20261201_000050_physical"}
    assert [h["compatible"] for h in wh.schemas()["headers"]] == [True, False]


def test_compaction_and_vacuum_change_no_value(wh, rec):
    for i in range(10):
        write_recording(rec, f"20261201_00006{i}_physical", steady(20, cur=0.1 * (i + 1)))
        wh.update(only=[f"rec:20261201_00006{i}_physical"])
    assert len(wh.pipe.store.live("silver.telemetry")) < 10                          # merged on the way
    before = values(wh, *LAYERS)
    wh.pipe.store.compact("test", force=True)
    wh.pipe.store.vacuum(keep_s=-1)
    assert values(wh, *LAYERS) == before and wh.pipe.store.verify() == [] and len(wh.pipe.store.live("silver.telemetry")) == 1
    assert len(list((wh.root / "silver" / "telemetry").rglob("*.parquet"))) == 1


def test_a_damaged_file_is_found(wh, rec):
    write_recording(rec, "20261201_000070_physical", steady(20))
    wh.update()
    from pathlib import Path
    p = Path(wh.pipe.store.paths("silver.telemetry")[0])
    b = bytearray(p.read_bytes())
    b[len(b) // 2] ^= 1
    p.write_bytes(bytes(b))
    assert "differs" in wh.pipe.store.verify()[0]


def test_forgetting_a_source_removes_its_rows_and_not_the_recording(wh, rec):
    d = write_recording(rec, "20261201_000071_physical", steady(20))
    write_recording(rec, "20261201_000072_physical", steady(20))
    wh.update()
    wh.pipe.forget("rec:" + d.name, "t")
    assert {r["source_id"] for t in LAYERS[:4] for r in table(wh, t, order=None)} == {"rec:20261201_000072_physical"} and (d / "readings.csv").is_file()


def test_two_processes_cannot_write_at_the_same_time(wh, rec):
    write_recording(rec, "20261201_000073_physical", steady(20))
    wh.update()
    other = sqlite3.connect(str(wh.root / "writer.lock"), isolation_level=None)
    other.execute("BEGIN EXCLUSIVE")
    with pytest.raises(WriterBusy):
        wh.update()
    other.close()
    assert wh.update()["status"] == "SUCCEEDED"


def test_a_catalogue_of_another_version_is_not_touched(tmp_path):
    p = tmp_path / "catalog.db"
    Catalog(p).close()
    with sqlite3.connect(p) as c:
        c.execute("PRAGMA user_version=99")
    c.close()
    with pytest.raises(CatalogError, match="version 99"):
        Catalog(p)


# ---------------------------------------------------------------- live
@pytest.mark.parametrize("chunk", [700, 5000, 1 << 20])
def test_the_stream_ends_with_the_same_rows_as_a_batch(tmp_path, rec, monkeypatch, chunk):
    from torqva.warehouse import live as L
    monkeypatch.setattr(L, "LIVE_CHUNK", chunk)
    rows = steady(150) + [row(T0 + 149)] + [["x", *row(0)[1:]]] + steady(20, t0=T0 + 170)
    final = write_recording(tmp_path / "ref", "20261202_000000_physical", rows, raw_lines=["1,2"])
    ref = Warehouse(tmp_path / "refwh", recordings=lambda: [tmp_path / "ref"])
    ref.update()
    d = write_recording(rec, "20261202_000000_physical", [], close=False)
    active = [d]
    w = Warehouse(tmp_path / "livewh", recordings=lambda: [rec], active=lambda: active[0])
    text = (final / "readings.csv").read_bytes()
    pos = len((d / "readings.csv").read_bytes())
    step = len(text) // 7
    while pos < len(text):                                    # the file grows by pieces that end in the middle of a line
        with open(d / "readings.csv", "ab") as fh:
            fh.write(text[pos:pos + step])
        pos += step
        w.live_tick()
        assert w.update()["rows_in"] == 0                       # a batch leaves the recording that is being written alone
    f = w._feed
    f.refresh(force=True)
    keep = ("source_id", "row_no", "event_time", "elapsed_s", "rpm", "current_a", "quality", "flags")
    pick = lambda x: [{k: r[k] for k in keep} for r in table(x, "silver.telemetry")]       # noqa: E731
    assert pick(w) == pick(ref) and {r["qualification"] for r in table(w, "silver.telemetry")} == {"PROVISIONAL"}
    assert f.status()["lag_bytes"] == 0 and w.pipe.catalog.run(f._run)["rows_in"] == 173
    for n in ("readings.csv", "events.csv", "session.json"):
        (d / n).write_bytes((final / n).read_bytes())
    active[0] = None
    w.live_tick()
    assert values(w, *LAYERS) == values(ref, *LAYERS) and w.pipe.catalog.state("live") == {}
    w.close()
    ref.close()


def test_the_stream_continues_after_a_restart_without_a_gap_or_a_repeat(tmp_path, rec):
    d = write_recording(rec, "20261202_000001_simulation", [row(float(i)) for i in range(1, 51)], mode="SIMULATION", close=False)
    w = Warehouse(tmp_path / "wh", recordings=lambda: [rec], active=lambda: d)
    w.live_tick()
    w._feed = None                                            # the process ends without a word
    w.close()
    with open(d / "readings.csv", "a", newline="", encoding="utf-8") as fh:
        fh.writelines(",".join(row(float(i))) + "\r\n" for i in range(51, 81))
    w = Warehouse(tmp_path / "wh", recordings=lambda: [rec], active=lambda: d)
    assert w.live_tick() == 30
    assert [r["row_no"] for r in table(w, "bronze.telemetry")] == list(range(80))
    w.close()


def test_a_failed_step_of_the_stream_is_taken_again(tmp_path, rec, monkeypatch):
    d = write_recording(rec, "20261202_000002_simulation", [row(float(i)) for i in range(1, 51)], mode="SIMULATION", close=False)
    pipe = P.Pipeline(tmp_path / "wh")
    feed = LiveFeed(pipe, d)
    real = store_mod.Store.commit
    monkeypatch.setattr(store_mod.Store, "commit", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        feed.step()
    monkeypatch.setattr(store_mod.Store, "commit", real)
    assert feed.step() == 50 and pipe.store.vacuum(keep_s=-1)["orphaned"] == 0
    pipe.close()


# ---------------------------------------------------------------- isolation, lineage
def test_nothing_is_created_by_looking(wh, rec):
    write_recording(rec, "20261203_000000_physical", steady(5))
    o = wh.overview()
    assert o["exists"] is False and o["backlog"]["new"] == 1 and wh.sources() == [] and wh.tables()["tables"] == [] and not wh.root.exists()


def test_a_warehouse_inside_the_real_data_is_refused_in_a_test_run():
    from torqva import write_guard
    real = write_guard.REPO / "backend" / "data" / "warehouse-test-must-not-exist"
    with pytest.raises(PermissionError, match="refused"):
        P.Pipeline(real)
    with pytest.raises(PermissionError, match="refused"):
        store_mod.Store.check_writable(real / "x.parquet")
    assert not real.exists()


def test_sources_are_only_read(wh, rec):
    d = write_recording(rec, "20261203_000001_physical", steady(20), events=[["0.1", "2026-12-01T00:00:00+00:00", "SESSION_START", "INFO", "x"]])
    before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in d.iterdir()}
    wh.update()
    wh.update(reprocess=True)
    assert {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in d.iterdir()} == before


def test_lineage_names_every_step_with_checksums_that_hold(wh, rec):
    from pathlib import Path
    d = write_recording(rec, "20261203_000002_physical", steady(20), meta={"provenance": None})
    wh.update()
    m = wh.export({"name": "one", "sources": ["rec:" + d.name]})
    g = wh.lineage("rec:" + d.name)
    assert [s["step"] for s in g["steps"]] == ["source", "raw", "validated", "analytical"]
    assert g["steps"][0]["files"]["readings.csv"] == store_mod.file_sha(d / "readings.csv")
    for s in g["steps"][1:]:
        assert s["run_id"] and s["version"] and s["files"]
        assert all(store_mod.file_sha(Path(wh.root) / f["path"]) == f["sha256"] for f in s["files"])
    assert g["steps"][2]["input"].startswith(g["steps"][0]["content_sha256"])
    assert [(x["name"], x["version"], x["current"], x["content_hash"]) for x in g["datasets"]] == [("one", 1, True, m["content_hash"])]
    assert "the device or simulator that produced it is not recorded" in g["not_available"]


def test_evaluation_metrics_carry_the_data_they_were_measured_on(tmp_path, rec):
    f = tmp_path / "benchmark_runs.json"
    f.write_text(json.dumps({"runs": [{"id": "BM-1", "mode": "PHYSICAL", "status": "COMPLETED", "created_at": T0, "finished_at": T0, "seed": 3, "environment": {"engine": "e1"},
                                       "results": {"a": {"scope": "SYNTHETIC", "accuracy": {"value": 0.75, "n": 4}, "cases": [1, 2]}, "b": {"ok": True}}},
                                      {"id": "BM-2", "status": "RUNNING"}]}), encoding="utf-8")
    w = Warehouse(tmp_path / "wh", recordings=lambda: [rec], evaluations=lambda: f)
    w.update()
    got = {(r["evaluation_id"], r["suite"], r["metric"]): (r["value"], r["data_scope"]) for r in table(w, "silver.model_metrics", order=None)}
    assert got == {("BM-1", "a", "accuracy.value"): (0.75, "SYNTHETIC"), ("BM-1", "a", "accuracy.n"): (4.0, "SYNTHETIC"), ("BM-1", "b", "ok"): (1.0, "NOT_RECORDED")}
    assert w.update()["sources_done"] == 0
    w.close()


def test_infinite_values_in_a_run_do_not_reach_an_average(wh, rec):
    write_recording(rec, "20261203_000003_physical", [*steady(5), row(T0 + 5, rpm=math.inf)])
    wh.update()
    assert table(wh, "gold.session_summary", order=None)[0]["rpm_mean"] == 1500.0


