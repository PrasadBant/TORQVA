"""Pre-flight of scripts/simulation/p2_final_run.py: selections and artifacts are verified against recorded SHA256 values before anything is opened.
SIMULATED data only; everything is written under tmp_path."""
import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "simulation" / "p2_final_run.py"
sys.path.insert(0, str(SCRIPT.parent))
_spec = importlib.util.spec_from_file_location("p2_final_run_under_test", SCRIPT)
fr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fr)


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _write(sel_dir: Path, sel: dict, sums=True):
    sel_dir.mkdir(parents=True, exist_ok=True)
    p = sel_dir / f"{sel['candidate_id']}.json"
    b = json.dumps(sel).encode()
    p.write_bytes(b)
    if sums:
        with open(sel_dir / "SHA256SUMS", "a", encoding="utf-8") as f:
            f.write(f"{_sha(b)} *{p.name}\n")
    return p


def test_selection_with_a_changed_byte_is_refused(tmp_path):
    d = tmp_path / "sel"
    p = _write(d, {"schema": fr.SCHEMA, "candidate_id": "a", "factory": "x:y"})
    assert fr.load_selections(d)[0]["candidate_id"] == "a"
    p.write_bytes(p.read_bytes() + b" ")
    with pytest.raises(fr.PreflightError, match="differs"):
        fr.load_selections(d)


def test_selection_without_recorded_hash_or_sums_file_is_refused(tmp_path):
    d = tmp_path / "sel"
    _write(d, {"schema": fr.SCHEMA, "candidate_id": "a", "factory": "x:y"}, sums=False)
    with pytest.raises(fr.PreflightError, match="SHA256SUMS"):
        fr.load_selections(d)
    (d / "SHA256SUMS").write_text("", encoding="utf-8")
    with pytest.raises(fr.PreflightError, match="no recorded"):
        fr.load_selections(d)


def test_artifact_hash_is_verified(tmp_path):
    art = tmp_path / "w.bin"
    art.write_bytes(b"weights")
    d = tmp_path / "sel"
    _write(d, {"schema": fr.SCHEMA, "candidate_id": "a", "factory": "x:y", "artifacts": [{"path": str(art), "sha256": _sha(b"weights")}]})
    assert fr.load_selections(d)[0]["_artifacts"]
    art.write_bytes(b"weights2")
    with pytest.raises(fr.PreflightError, match="artifact"):
        fr.load_selections(d)


def test_candidate_must_declare_columns_and_not_read_forbidden_inputs(tmp_path):
    from torqva.analysis import sim_evaluation as se
    f = tmp_path / "f.py"
    f.write_text("from torqva.analysis import sim_evaluation as se\n"
                 "class C(se.Candidate):\n    feature_columns = None\n"
                 "class D(se.Candidate):\n    feature_columns = ('vib_rms', 'experiment_id')\n"
                 "def undeclared(sel):\n    return C()\n"
                 "def forbidden(sel):\n    return D()\n", encoding="utf-8")
    import hashlib as h
    art = [{"path": str(f), "sha256": h.sha256(f.read_bytes()).hexdigest()}]
    for fn, msg in (("undeclared", "declare"), ("forbidden", "forbidden")):
        d = tmp_path / f"sel_{fn}"
        _write(d, {"schema": fr.SCHEMA, "candidate_id": fn, "factory_file": str(f), "factory": fn, "artifacts": art})
        sel = fr.load_selections(d)[0]
        with pytest.raises(fr.PreflightError, match=msg):
            fr.build_candidate(sel)
