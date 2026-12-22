"""Phase 3 reliability: a damaged, unreadable or half-valid store never stops the application, never loses the original file and is never silently replaced."""
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest


def _svc(tmp_path):
    return SimpleNamespace(sessions_dir=tmp_path, wall=time.time, registry=None, service=SimpleNamespace(orch=None, bridge=None), anomaly=None, prediction=None)


def _build(name, path, tmp_path):
    d = _svc(tmp_path)
    if name == "incidents":
        from torqva.intelligence.incidents import IncidentRegistry
        return IncidentRegistry(path)
    if name == "references":
        from torqva.intelligence.references import ReferenceRegistry
        return ReferenceRegistry(path)
    if name == "prediction":
        from torqva.intelligence.prediction import PredictionEngine
        return PredictionEngine(d, store_path=path)
    if name == "recommendation":
        from torqva.intelligence.recommendation import RecommendationEngine
        return RecommendationEngine(d, store_path=path)
    if name == "investigation":
        from torqva.intelligence.investigation import InvestigationEngine
        return InvestigationEngine(d, store_path=path)
    if name == "recovery":
        from torqva.intelligence.recovery import RecoveryVerificationEngine
        return RecoveryVerificationEngine(d, store_path=path)
    if name == "learning":
        from torqva.intelligence.learning_hub import ContinuousIntelligenceEngine
        return ContinuousIntelligenceEngine(d, store_path=path)
    if name == "benchmark":
        from torqva.intelligence.benchmark import PerformanceEvaluationEngine
        return PerformanceEvaluationEngine(d, store_path=path)
    if name == "hardware":
        from torqva.device.hardware_watch import HardwareWatch
        return HardwareWatch(path)
    if name == "networks":
        from torqva.device.saved_networks import SavedNetworks
        return SavedNetworks(path, tmp_path / "secrets")
    if name == "provisioning":
        from torqva.device.provisioning import JobHistory
        return JobHistory(path)
    raise AssertionError(name)


ENGINES = ["incidents", "references", "prediction", "recommendation", "investigation", "recovery", "learning", "benchmark"]
DEVICE = ["hardware", "networks", "provisioning"]


def _flush(e):
    fn = getattr(e, "_flush", None)
    if fn is not None:
        try:
            fn(force=True)
        except TypeError:
            fn()
        return
    try:
        e._save(force=True)
    except TypeError:
        e._save()


@pytest.mark.parametrize("name", ENGINES + DEVICE)
@pytest.mark.parametrize("content", ["[]", "null", '"text"', "{", "", '{"modes": [1, 2]}'])
def test_a_store_of_the_wrong_shape_never_stops_the_application_and_the_original_is_kept(name, content, tmp_path):
    p = tmp_path / "store.json"
    p.write_text(content, encoding="utf-8")
    e = _build(name, p, tmp_path)
    _flush(e)
    copies = [f.read_text(encoding="utf-8") for f in tmp_path.glob("store*") if f.name != "store.json"]
    if content == '{"modes": [1, 2]}' and name not in ("prediction", "recommendation", "investigation", "recovery", "learning"):
        return                                               # a store without modes: an object without its lists is simply empty for it
    assert content in copies, "the damaged original must survive the next save"


@pytest.mark.parametrize("name", ENGINES + DEVICE)
def test_a_second_damaged_file_never_replaces_the_first_one_that_was_kept(name, tmp_path):
    p = tmp_path / "store.json"
    for text in ("{first", "{second"):
        p.write_text(text, encoding="utf-8")
        _build(name, p, tmp_path)
    kept = {f.read_text(encoding="utf-8") for f in tmp_path.glob("store*") if f.name != "store.json"}
    assert {"{first", "{second"} <= kept


@pytest.mark.parametrize("name", ENGINES + DEVICE)
def test_a_file_that_cannot_be_read_right_now_is_neither_renamed_nor_overwritten(name, tmp_path, monkeypatch):
    p = tmp_path / "store.json"
    good = json.dumps({"modes": {}, "marker": "the only copy"})
    p.write_text(good, encoding="utf-8")
    real = Path.read_text

    def locked(self, *a, **k):
        if self.name == "store.json":
            raise PermissionError(13, "The process cannot access the file because it is being used by another process")
        return real(self, *a, **k)

    with monkeypatch.context() as m:
        m.setattr(Path, "read_text", locked)
        e = _build(name, p, tmp_path)
    _flush(e)
    assert p.exists() and p.read_text(encoding="utf-8") == good
    from torqva.intelligence.snapshots import store_health
    row = next(r for r in store_health() if r["file"] == "store.json" and r["path"] == str(p))
    assert row["state"] == "NOT_READ" and "not saved" in row["detail"]


def test_a_short_read_lock_is_waited_out(tmp_path, monkeypatch):
    p = tmp_path / "store.json"
    p.write_text(json.dumps({"seq": 7, "runs": [{"id": "BM-0007", "status": "RUNNING"}]}), encoding="utf-8")
    real, n = Path.read_text, [0]

    def flaky(self, *a, **k):
        if self.name == "store.json":
            n[0] += 1
            if n[0] < 3:
                raise PermissionError(13, "locked")
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", flaky)
    e = _build("benchmark", p, tmp_path)
    assert e.seq == 7 and e.runs[0]["status"] == "FAILED"


def test_one_bad_record_does_not_cost_the_valid_ones(tmp_path):
    p = tmp_path / "store.json"
    text = json.dumps({"modes": {"PHYSICAL": {"forecasts": ["junk", None, {"forecast_id": "F1", "signal": "rpm"}], "warnings": {"a": 3, "b": {"id": "b"}}}, "SIMULATION": "broken"}})
    p.write_text(text, encoding="utf-8")
    e = _build("prediction", p, tmp_path)
    assert [f["forecast_id"] for f in e._modes["PHYSICAL"].forecasts] == ["F1"] and list(e._modes["PHYSICAL"].warnings) == ["b"]
    _flush(e)
    assert text in [f.read_text(encoding="utf-8") for f in tmp_path.glob("store*") if f.name != "store.json"]       # the original, with the bad records, is kept too


def test_a_quarantined_model_stays_quarantined_when_a_neighbour_record_is_damaged(tmp_path):
    p = tmp_path / "store.json"
    p.write_text(json.dumps({"modes": {"PHYSICAL": {"models": [17, {"id": "MDL-PHY-0001", "state": "VALIDATED", "quarantine": {"reason": "contaminated"}}], "active_id": "MDL-PHY-0001"}}}), encoding="utf-8")
    e = _build("learning", p, tmp_path)
    st = e._modes["PHYSICAL"]
    assert st.active_id is None and [m["id"] for m in st.models] == ["MDL-PHY-0001"] and st.models[0]["quarantine"]
    assert not any(isinstance(m, int) for m in st.models)


def test_a_save_that_fails_is_visible_and_clears_when_saving_works_again(tmp_path, monkeypatch):
    import os
    from torqva.intelligence import snapshots as S
    p = tmp_path / "s.json"
    assert S.write_json_atomic(p, {"a": 1})
    real = os.replace
    monkeypatch.setattr(os, "replace", lambda *a, **k: (_ for _ in ()).throw(PermissionError(13, "Access is denied")))
    assert S.write_json_atomic(p, {"a": 2}, retries=1) is False
    row = next(r for r in S.store_health() if r["path"] == str(p))
    assert row["state"] == "NOT_SAVED" and row["failed_saves"] == 1 and "denied" in row["detail"]
    assert json.loads(p.read_text()) == {"a": 1} and not list(tmp_path.glob("*.tmp"))
    monkeypatch.setattr(os, "replace", real)
    assert S.write_json_atomic(p, {"a": 3}) and not [r for r in S.store_health() if r["path"] == str(p)]


def test_a_failed_calibration_or_limit_save_is_not_reported_as_saved(tmp_path, monkeypatch):
    import os
    from torqva.device.calibration import CalibrationStore
    from torqva.safety.device_config import OperatingConfigManager
    cal, cfg = CalibrationStore(tmp_path / "cal.json"), OperatingConfigManager(str(tmp_path / "cfg.json"))
    monkeypatch.setattr(os, "replace", lambda *a, **k: (_ for _ in ()).throw(OSError(28, "No space left on device")))
    assert cal._save() is False and cfg._save() is False


def test_a_damaged_device_configuration_or_key_file_is_kept_when_a_new_one_is_saved(tmp_path):
    from torqva.access.device_keys import KeyStore
    from torqva.safety.device_config import OperatingConfigManager
    c, k = tmp_path / "cfg.json", tmp_path / "keys.json"
    c.write_text('{"limits": {"max_rpm": ', encoding="utf-8")
    k.write_text('{"keys": {"RIG-1": "ab', encoding="utf-8")
    cfg, keys = OperatingConfigManager(str(c)), KeyStore(str(k))
    assert cfg.load_error and cfg.enabled is False and keys.load_error                # still fails closed, exactly as before
    cfg._save()
    keys.provision("RIG-2")
    kept = [f.read_text(encoding="utf-8") for f in tmp_path.iterdir()]
    assert '{"limits": {"max_rpm": ' in kept and '{"keys": {"RIG-1": "ab' in kept


def test_the_model_ledger_loses_no_event_under_concurrent_appends_and_survives_a_damaged_file(tmp_path):
    from torqva.edge_ai.lifecycle import ModelLedger
    p = tmp_path / "ledger.json"
    ts = [threading.Thread(target=lambda k=k: [ModelLedger(p).append("candidate", f"v{k}.{i}", "tester") for i in range(10)]) for k in range(6)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(60)
    assert len(ModelLedger(p).events()) == 60
    p.write_text('[{"kind": "deployed"', encoding="utf-8")
    led = ModelLedger(p)
    assert led.events() == []
    led.append("candidate", "v9", "tester")
    assert '[{"kind": "deployed"' in [f.read_text(encoding="utf-8") for f in tmp_path.iterdir()]
