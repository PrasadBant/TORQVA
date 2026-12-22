"""Forecast residuals known to be contaminated are reported as unreliable, never as a verified interval, and nothing is deleted (scripts/simulation/p2d_mark_prediction_residuals.py)."""
import collections
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

from torqva.intelligence import prediction as P
from torqva.intelligence.bench_harness import Rig

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "simulation" / "p2d_mark_prediction_residuals.py"
_spec = importlib.util.spec_from_file_location("p2d_mark", SCRIPT)
MARK = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(MARK)


def _store(tmp_path):
    block = lambda: {"forecasts": [], "warnings": [], "residuals_by_target": {"rpm": [1.0, -1.0] * 60}, "residuals_by_bucket": {"rpm:short": [1.0, -1.0] * 60}}
    f = tmp_path / "prediction_history.json"
    f.write_text(json.dumps({"version": 1, "saved_at": 1.0, "modes": {"PHYSICAL": block(), "SIMULATION": block()}}), encoding="utf-8")
    return f


def _run(f, tmp_path, *extra):
    r = subprocess.run([sys.executable, str(SCRIPT), "--store", str(f), "--log-dir", str(tmp_path / "log"), *extra], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    return r.stdout


def test_the_script_is_dry_by_default_and_only_adds_the_marker(tmp_path):
    f = _store(tmp_path)
    raw = f.read_bytes()
    assert "dry run" in _run(f, tmp_path) and f.read_bytes() == raw and not (tmp_path / "log").exists()
    _run(f, tmp_path, "--apply")
    after = json.loads(f.read_text(encoding="utf-8"))
    assert after["modes"]["PHYSICAL"].pop("residual_provenance")["status"] == "UNRELIABLE"
    assert after == json.loads(raw), "nothing else changed"
    assert (tmp_path / "log" / f.name).read_bytes() == raw and (tmp_path / "log" / "mark_log.json").exists()
    assert "nothing to mark" in _run(f, tmp_path, "--apply")


def test_the_engine_reports_marked_series_until_every_value_is_replaced_and_keeps_the_mark_on_disk(tmp_path):
    f = _store(tmp_path)
    d = json.loads(f.read_text(encoding="utf-8"))
    MARK.mark(d, 5.0)
    f.write_text(json.dumps(d), encoding="utf-8")
    e = P.PredictionEngine(Rig(tmp_path / "rig").diag, store_path=f)
    phys, sim = e._modes["PHYSICAL"], e._modes["SIMULATION"]
    assert e._residual_statistics(phys)["residual_statistics"]["unreliable_series"] == ["rpm", "rpm:short"]
    assert e._residual_statistics(sim) == {}
    phys.residual_provenance["replaced"] = {"rpm": 120, "rpm:short": 119}
    assert not e._unreliable(phys, "rpm") and e._unreliable(phys, "rpm:short")
    e._flush(force=True)
    kept = json.loads(f.read_text(encoding="utf-8"))["modes"]["PHYSICAL"]
    assert kept["residual_provenance"]["replaced"]["rpm:short"] == 119 and len(kept["residuals_by_target"]["rpm"]) == 120
    phys.residual_provenance["replaced"]["rpm:short"] = 120
    assert e._residual_statistics(phys) == {}


def test_a_marked_series_never_gives_a_verified_interval(tmp_path):
    def statuses(marked):
        rig = Rig(tmp_path / ("m" if marked else "u"))
        rig.push(steps=40)
        e = rig.diag.prediction
        st = e._modes["PHYSICAL"]
        for sig in ("rpm", "current", "housing", "voltage"):
            for k in (f"{sig}:short", f"{sig}:mid", f"{sig}:long"):
                st.residuals_by_bucket[k] = collections.deque([0.5, -0.5] * 60, maxlen=120)
            st.residuals_by_target[sig] = collections.deque([0.5, -0.5] * 60, maxlen=120)
        st.residual_provenance = {"status": "UNRELIABLE", "reason": "r", "marked_at": 1.0, "replaced": {}} if marked else None
        rig.push(steps=1, observe=False)
        return e.evaluate("PHYSICAL")
    clean, marked = statuses(False), statuses(True)
    pick = lambda r: {k: (v.get("uncertainty_status"), v.get("uncertainty_note")) for k, v in r["forecasts"].items() if k in ("rpm", "current", "housing", "voltage")}
    assert any(str(s).startswith("EMPIRICAL") for s, _ in pick(clean).values()), pick(clean)
    assert not any(str(s).startswith("EMPIRICAL") for s, _ in pick(marked).values()), pick(marked)
    assert any(n == P.UNRELIABLE_RESIDUALS_NOTE for _, n in pick(marked).values())
